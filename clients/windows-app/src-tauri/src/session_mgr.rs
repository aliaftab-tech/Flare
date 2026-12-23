//! Dedicated session worker running [`freefall_client_core::Client`] over loopback WebSocket.
//!
//! Coordinates screen capture, UI Automation, `Esc×2`/takeover hooks,
//! WASAPI microphone capture (`AudioIn`), speaker playback (`VoiceOut`),
//! transparent Guide-mode draw overlay (`ink.draw`), live task timeline +
//! History persistence, interactive `confirm.request` dialogs, and state
//! snapshots pushed to the Tauri React frontend.

use std::collections::VecDeque;
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use freefall_client_core::microphone::{Speech, SpeechGate};
use freefall_client_core::privacy::CaptureScope;
use freefall_client_core::protocol::{InkShape, Mode};
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig, SessionEvent};
use freefall_client_core::transport::WsTransport;
use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};

#[derive(Debug, Clone, Serialize)]
struct AiCursorEvent {
    x: i32,
    y: i32,
    clicking: bool,
    active: bool,
}

#[derive(Debug, Clone, Serialize)]
struct SayOverlayEvent {
    text: String,
    x: Option<i32>,
    y: Option<i32>,
}

use crate::audio::{MicCapture, SpeakerOutput};
use crate::state::{
    AppSettings, CaptureMode, InkDrawDto, PendingConfirm, SessionSnapshot, TaskRecord,
    TaskStepRecord, TranscriptEntry,
};
use crate::store;

pub const CLIENT_NAME: &str = concat!(
    "freefall-windows/",
    env!("CARGO_PKG_VERSION_MAJOR"),
    ".",
    env!("CARGO_PKG_VERSION_MINOR")
);

const MAX_TRANSCRIPT_ITEMS: usize = 24;

pub enum SessionCmd {
    StartLive { provider: Option<String>, speak: bool },
    StartHandsFree,
    StopLive,
    StartPtt,
    EndPtt,
    AudioChunk(Vec<u8>),
    VadAudioChunk(Vec<u8>, f32),
    SendText(String),
    ConfirmReply { confirm_id: String, approved: bool },
    StopAll(String),
    Shutdown,
}

pub struct SessionWorker {
    tx: Sender<SessionCmd>,
    handle: Option<JoinHandle<()>>,
}

impl SessionWorker {
    pub fn send(&self, cmd: SessionCmd) -> Result<(), String> {
        self.tx.send(cmd).map_err(|_| "session worker is not running".into())
    }

    pub fn shutdown(mut self) {
        let _ = self.tx.send(SessionCmd::Shutdown);
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

pub fn spawn_session(
    app: AppHandle,
    snapshot: Arc<Mutex<SessionSnapshot>>,
    url: String,
    owner_token: String,
    settings: AppSettings,
) -> Result<SessionWorker, String> {
    let (tx, rx) = mpsc::channel();
    let tx_audio = tx.clone();

    let handle = thread::Builder::new()
        .name("freefall-session".into())
        .spawn(move || {
            let result = run_loop(
                app.clone(),
                snapshot.clone(),
                &url,
                &owner_token,
                &settings,
                rx,
                tx_audio,
            );
            #[cfg(windows)]
            freefall_windows::win::set_ai_pointer_observer(None);
            let _ = app.emit(
                "freefall:cursor",
                AiCursorEvent {
                    x: -100,
                    y: -100,
                    clicking: false,
                    active: false,
                },
            );
            if let Some(win) = app.get_webview_window("overlay") {
                let _ = win.hide();
            }
            if let Err(err) = result {
                let clean = sanitize_error(&err);
                update_snapshot(&app, &snapshot, |s| {
                    s.active = false;
                    s.live_on = false;
                    s.ptt_active = false;
                    s.agent_speaking = false;
                    s.user_speaking = false;
                    s.buddy_state = "error".into();
                    s.label = clean.clone();
                    s.last_error = Some(clean);
                });
            } else {
                update_snapshot(&app, &snapshot, |s| {
                    s.active = false;
                    s.live_on = false;
                    s.ptt_active = false;
                    s.agent_speaking = false;
                    s.user_speaking = false;
                    s.pending_confirm = None;
                    s.buddy_state = "idle".into();
                    s.label = "Ready".into();
                });
            }
        })
        .map_err(|e| format!("cannot spawn session thread: {e}"))?;

    Ok(SessionWorker {
        tx,
        handle: Some(handle),
    })
}

fn apply_live_ended_snapshot(s: &mut SessionSnapshot) {
    finalize_active_task(s, "done");
    s.live_on = false;
    s.ptt_active = false;
    s.agent_speaking = false;
    s.user_speaking = false;
    s.mic_level = 0.0;
    s.pending_confirm = None;
    s.buddy_state = "idle".into();
    s.label = "Ready".into();
    s.detail = None;
}

fn update_snapshot(app: &AppHandle, snapshot: &Arc<Mutex<SessionSnapshot>>, f: impl FnOnce(&mut SessionSnapshot)) {
    let cloned = {
        let mut s = snapshot.lock().unwrap();
        f(&mut s);
        s.clone()
    };
    let _ = app.emit("freefall:snapshot", cloned);
}

fn finalize_active_task(s: &mut SessionSnapshot, final_state: &str) {
    if let Some(mut task) = s.current_task.take() {
        let now = store::now_ms();
        task.duration_ms = now.saturating_sub(task.started_ms);
        task.state = final_state.into();
        for step in &mut task.steps {
            if step.status == "active" || step.status == "waiting" {
                step.status = if final_state == "done" { "done" } else { "failed" }.into();
            }
        }
        s.recent_tasks = store::append_history(task);
    }
}

fn append_step(s: &mut SessionSnapshot, label: String, status: &str, detail: Option<String>) {
    if let Some(task) = s.current_task.as_mut() {
        if let Some(last) = task.steps.last_mut()
            && last.status == "active"
            && last.label == label
        {
            last.status = status.into();
            last.detail = detail;
            return;
        }
        if let Some(prev) = task.steps.last_mut()
            && prev.status == "active"
        {
            prev.status = "done".into();
        }
        task.steps.push(TaskStepRecord {
            label,
            status: status.into(),
            duration_ms: None,
            detail,
        });
    }
}

fn show_ghost_cursor(app: &AppHandle, last_pointer_xy: &Arc<Mutex<Option<(i32, i32)>>>) {
    let (ox, oy) = ensure_overlay_visible(app);
    let (rx, ry) = if let Some((px, py)) = last_pointer_xy.lock().ok().and_then(|g| *g) {
        (px - ox, py - oy)
    } else if let Some(win) = app.get_webview_window("overlay")
        && let Ok(Some(monitor)) = win.primary_monitor()
    {
        let size = monitor.size();
        let scale = monitor.scale_factor();
        // Skydive-style standby perch: right below the top-center Drop Buddy pill (never blocking center).
        ((size.width as i32) / 2, (124.0 * scale).round() as i32)
    } else {
        (640, 124)
    };
    let _ = app.emit(
        "freefall:cursor",
        AiCursorEvent {
            x: rx,
            y: ry,
            clicking: false,
            active: true,
        },
    );
}

fn ensure_overlay_visible_at(app: &AppHandle, target_xy: Option<(i32, i32)>) -> (i32, i32, f64) {
    if let Some(win) = app.get_webview_window("overlay") {
        let mut chosen = None;
        if let Some((tx, ty)) = target_xy
            && let Ok(monitors) = win.available_monitors()
        {
            chosen = monitors.into_iter().find(|m| {
                let p = m.position();
                let s = m.size();
                tx >= p.x && tx < p.x + (s.width as i32) && ty >= p.y && ty < p.y + (s.height as i32)
            });
        }
        if chosen.is_none() {
            chosen = win.primary_monitor().ok().flatten();
        }
        let mut origin = (0, 0, 1.0);
        if let Some(monitor) = chosen {
            let pos = monitor.position();
            let size = monitor.size();
            origin = (pos.x, pos.y, monitor.scale_factor().max(0.5));
            let _ = win.set_position(*pos);
            let _ = win.set_size(*size);
        }
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.show();
        return origin;
    }
    (0, 0, 1.0)
}

fn ensure_overlay_visible(app: &AppHandle) -> (i32, i32) {
    let (ox, oy, _) = ensure_overlay_visible_at(app, None);
    (ox, oy)
}

fn translate_draw_params_for_monitor(
    params: &mut serde_json::Map<String, serde_json::Value>,
    ox: i32,
    oy: i32,
    scale: f64,
) {
    let shift = |map: &mut serde_json::Map<String, serde_json::Value>, key: &str, delta: i32| {
        if let Some(v) = map.get(key).and_then(|v| v.as_f64()) {
            map.insert(key.to_string(), serde_json::json!((v - delta as f64).round()));
        }
    };
    shift(params, "x", ox);
    shift(params, "y", oy);
    shift(params, "anchor_x", ox);
    shift(params, "anchor_y", oy);
    shift(params, "x1", ox);
    shift(params, "y1", oy);
    shift(params, "x2", ox);
    shift(params, "y2", oy);
    params.insert("scale".to_string(), serde_json::json!(scale));
}

#[cfg(windows)]
fn build_backends(
    settings: &AppSettings,
) -> Result<
    (
        freefall_client_core::backend::Backends,
        CaptureScope,
        Option<freefall_windows::win::monitor::Monitor>,
    ),
    String,
> {
    freefall_windows::win::init()?;
    let (scope, target) = match settings.capture_mode {
        CaptureMode::FullScreen => (CaptureScope::FullScreen { display: 1 }, None),
        CaptureMode::PrivateApp => {
            let name = settings
                .private_app
                .as_deref()
                .filter(|s| !s.trim().is_empty())
                .ok_or("Private mode requires selecting an app first")?;
            let binding = freefall_windows::win::find_target(name)?;
            let scope = CaptureScope::Private {
                display: 1,
                name: name.to_string(),
                binding,
            };
            (scope, Some(binding))
        }
    };
    let is_bg = settings.mode.to_protocol() == Mode::Background;
    let backends = freefall_windows::win::backends(target, is_bg)?;
    let monitor = freefall_windows::win::monitor::Monitor::start()?;
    Ok((backends, scope, Some(monitor)))
}

#[cfg(not(windows))]
fn build_backends(
    settings: &AppSettings,
) -> Result<(freefall_client_core::backend::Backends, CaptureScope, Option<()>), String> {
    let (scope, target) = match settings.capture_mode {
        CaptureMode::FullScreen => (CaptureScope::FullScreen { display: 1 }, None),
        CaptureMode::PrivateApp => {
            let binding = freefall_client_core::runner::FAKE_TARGET;
            let name = settings.private_app.clone().unwrap_or_else(|| "FakeApp".into());
            (
                CaptureScope::Private {
                    display: 1,
                    name,
                    binding,
                },
                Some(binding),
            )
        }
    };
    Ok((freefall_client_core::fakes::backends(target).0, scope, None))
}

fn shape_name(s: InkShape) -> &'static str {
    match s {
        InkShape::Circle => "circle",
        InkShape::Rect => "rect",
        InkShape::Arrow => "arrow",
        InkShape::Line => "line",
        InkShape::Text => "text",
        InkShape::Clear => "clear",
    }
}

fn sanitize_error(raw: &str) -> String {
    let low = raw.to_ascii_lowercase();
    if low.contains("unknown event") || low.contains("bad envelope") || low.contains("closed the session") {
        "Reconnecting...".into()
    } else if low.contains("429") || low.contains("quota") || low.contains("rate") {
        "Quota limit — switching backup".into()
    } else if low.contains("api key") || low.contains("401") || low.contains("403") {
        "Check API key in Settings".into()
    } else {
        raw.chars().take(36).collect()
    }
}

fn label_to_buddy(label: &str) -> &'static str {
    match label.to_ascii_lowercase().as_str() {
        l if l.contains("listen") => "listening",
        l if l.contains("think") || l.contains("plan") => "thinking",
        l if l.contains("work") || l.contains("act") || l.contains("run") => "working",
        l if l.contains("pause") || l.contains("wait") || l.contains("confirm") => "paused",
        l if l.contains("err") || l.contains("fail") || l.contains("stop") => "error",
        l if l.contains("done") || l.contains("land") => "done",
        _ => "idle",
    }
}

fn run_loop(
    app: AppHandle,
    snapshot: Arc<Mutex<SessionSnapshot>>,
    url: &str,
    owner_token: &str,
    settings: &AppSettings,
    rx: Receiver<SessionCmd>,
    tx_audio: Sender<SessionCmd>,
) -> Result<(), String> {
    let (backends, scope, monitor) = build_backends(settings)?;
    let transport = WsTransport::connect(url, Duration::from_secs(10))?;

    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = settings.mode.to_protocol();
    cfg.scope = scope;
    cfg.drive_consent = settings.drive_consent && cfg.mode == Mode::Drive;
    cfg.confirm = ConfirmPolicy::Interactive;
    cfg.confirmations = settings.confirmations;
    cfg.voice_enabled = true;
    cfg.draw_enabled = true;
    cfg.owner_token = Some(owner_token.to_string());

    let last_pointer_xy: Arc<Mutex<Option<(i32, i32)>>> = Arc::new(Mutex::new(None));
    let mut client = Client::new(cfg, transport, backends);
    #[cfg(windows)]
    {
        freefall_windows::win::set_cursor_speed(freefall_windows::win::cursor_speed_multiplier(
            &settings.cursor_speed,
        ));
        if let Some(m) = monitor {
            client.set_user_monitor(Box::new(move || m.drain()));
        }
        // Wire live 100 Hz Skydive-style Ghost Cursor observer to the transparent overlay.
        let app_ptr = app.clone();
        let last_ptr_ref = last_pointer_xy.clone();
        let last_emit = Arc::new(Mutex::new((Instant::now() - Duration::from_secs(1), (0i32, 0i32), false)));
        freefall_windows::win::set_ai_pointer_observer(Some(Box::new(move |x, y, clicking| {
            if let Ok(mut p) = last_ptr_ref.lock() {
                *p = Some((x, y));
            }
            let mut st = last_emit.lock().unwrap_or_else(|e| e.into_inner());
            let now = Instant::now();
            if !clicking && st.2 && now.duration_since(st.0) < Duration::from_millis(9) {
                return;
            }
            if !st.2 || now.duration_since(st.0) > Duration::from_secs(2) {
                st.1 = ensure_overlay_visible(&app_ptr);
                st.2 = true;
            }
            st.0 = now;
            let (ox, oy) = st.1;
            let _ = app_ptr.emit(
                "freefall:cursor",
                AiCursorEvent {
                    x: x - ox,
                    y: y - oy,
                    clicking,
                    active: true,
                },
            );
        })));
    }
    #[cfg(not(windows))]
    let _ = monitor;

    let created = client.start(Duration::from_secs(15))?;

    // Check hosted services disclosure before sending the first frame or audio
    // (reuses the exact helper in freefall_client_core::disclosure).
    let base_url_lookup = |vendor: &str| {
        if vendor == "openai-compatible" && !settings.local_base_url.trim().is_empty() {
            Some(settings.local_base_url.trim().to_string())
        } else {
            freefall_client_core::disclosure::env_base_url(vendor)
        }
    };
    let hosted = freefall_client_core::disclosure::recipients(&created, &base_url_lookup);
    let disclosure_line = (!hosted.is_empty())
        .then(|| freefall_client_core::disclosure::line(&created, &base_url_lookup));
    let needs_disclosure = disclosure_line.is_some()
        && settings.accepted_disclosure.as_deref() != disclosure_line.as_deref();

    update_snapshot(&app, &snapshot, |s| {
        s.active = true;
        s.last_error = None;
        s.buddy_state = if needs_disclosure { "paused" } else { "idle" }.into();
        s.label = if needs_disclosure { "Waiting for you" } else { "Ready" }.into();
        if needs_disclosure {
            s.disclosure_needed = disclosure_line.clone();
        }
        s.brain.state = "running".into();
        s.brain.url = url.to_string();
        s.brain.verified = true;
        s.brain.provider = created.provider.clone();
        s.brain.decider = created.decider.clone();
        s.brain.stt = created.stt.clone();
        s.brain.voice_local = created.voice_local.unwrap_or(false);
    });

    if needs_disclosure {
        if let Some(win) = app.get_webview_window("confirm") {
            let _ = win.set_size(tauri::LogicalSize::new(460.0, 290.0));
            let _ = win.show();
            let _ = win.set_focus();
        }
        // Wait until user accepts or declines disclosure before capturing screen/audio.
        loop {
            if snapshot.lock().unwrap().disclosure_needed.is_none() {
                break;
            }
            if let Ok(SessionCmd::Shutdown) = rx.try_recv() {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(100));
        }
    }

    let speaker = SpeakerOutput::start(settings.speaker_device.as_deref()).ok();
    let mut _mic: Option<MicCapture> = None;
    let mut live_on = false;
    let mut hands_free_on = false;
    let mut speech_gate = SpeechGate::default();
    let mut burst_until = Instant::now();
    let mut vad_preroll: VecDeque<Vec<u8>> = VecDeque::with_capacity(16);
    let mut task_active = false;
    // Real-time Skydive-speed screen streaming: 100 ms (10 FPS) while acting or speaking
    // so the live model sees every UI change & verifies immediately; 350 ms (~3 FPS) idle.
    let active_frame_interval = Duration::from_millis(100);
    let live_idle_frame_interval = Duration::from_millis(350);
    let mut post_action_capture_at: Option<Instant> = None;
    // 60 Hz continuous smooth scrolling state: (direction: -1 down / +1 up, speed multiplier,
    // fractional accumulator, last tick instant, baseline user_input_count for instant stop).
    let mut continuous_scroll: Option<(i8, f64, f64, Instant, u64)> = None;

    show_ghost_cursor(&app, &last_pointer_xy);

    let _ = client.capture_once();
    let mut last_frame = Instant::now();
    loop {
        let _ = client.poll_user();
        while let Ok(cmd) = rx.try_recv() {
            match cmd {
                SessionCmd::StartLive { provider, speak } => {
                    client.resume();
                    show_ghost_cursor(&app, &last_pointer_xy);
                    hands_free_on = false;
                    speech_gate = SpeechGate::default();
                    vad_preroll.clear();
                    live_on = true;
                    let tx_in = tx_audio.clone();
                    let app_lv = app.clone();
                    let snap_lv = snapshot.clone();
                    let mut last_emit = Instant::now();
                    _mic = None;
                    match MicCapture::start(settings.mic_device.as_deref(), move |pcm, level| {
                        if last_emit.elapsed() >= Duration::from_millis(60) {
                            last_emit = Instant::now();
                            let mut s = snap_lv.lock().unwrap();
                            s.mic_level = level;
                            let _ = app_lv.emit("freefall:mic-level", level);
                        }
                        let _ = tx_in.send(SessionCmd::AudioChunk(pcm));
                    }) {
                        Ok(m) => _mic = Some(m),
                        Err(e) => {
                            update_snapshot(&app, &snapshot, |s| {
                                s.last_error = Some(e.clone());
                                s.live_on = false;
                                s.buddy_state = "error".into();
                            });
                            live_on = false;
                            continue;
                        }
                    }
                    let _ = client.send_live_start(provider, speak);
                    update_snapshot(&app, &snapshot, |s| {
                        s.live_on = true;
                        s.buddy_state = "listening".into();
                        s.label = "Listening".into();
                        s.last_error = None;
                    });
                }
                SessionCmd::StartHandsFree => {
                    // Universal hands-free VAD listening: works with ANY provider
                    // (NVIDIA NIM, Groq, OpenRouter, Claude, Ollama, Gemini) with zero
                    // realtime quota dependency!
                    client.resume();
                    show_ghost_cursor(&app, &last_pointer_xy);
                    live_on = true;
                    hands_free_on = true;
                    speech_gate = SpeechGate::default();
                    vad_preroll.clear();
                    let tx_in = tx_audio.clone();
                    let app_lv = app.clone();
                    let snap_lv = snapshot.clone();
                    let mut last_emit = Instant::now();
                    _mic = None;
                    match MicCapture::start(settings.mic_device.as_deref(), move |pcm, level| {
                        if last_emit.elapsed() >= Duration::from_millis(60) {
                            last_emit = Instant::now();
                            let mut s = snap_lv.lock().unwrap();
                            s.mic_level = level;
                            let _ = app_lv.emit("freefall:mic-level", level);
                        }
                        let _ = tx_in.send(SessionCmd::VadAudioChunk(pcm, level));
                    }) {
                        Ok(m) => _mic = Some(m),
                        Err(e) => {
                            update_snapshot(&app, &snapshot, |s| {
                                s.last_error = Some(e.clone());
                                s.live_on = false;
                                s.buddy_state = "error".into();
                            });
                            live_on = false;
                            hands_free_on = false;
                            continue;
                        }
                    }
                    let _ = client.capture_once();
                    last_frame = Instant::now();
                    update_snapshot(&app, &snapshot, |s| {
                        s.live_on = true;
                        s.buddy_state = "listening".into();
                        s.label = "Listening".into();
                        s.last_error = None;
                    });
                }
                SessionCmd::StopLive => {
                    let was_hands_free = hands_free_on;
                    live_on = false;
                    hands_free_on = false;
                    task_active = false;
                    post_action_capture_at = None;
                    continuous_scroll = None;
                    speech_gate = SpeechGate::default();
                    vad_preroll.clear();
                    _mic = None;
                    if let Some(sp) = &speaker {
                        sp.clear();
                    }
                    let _ = app.emit("freefall:mic-level", 0.0f32);
                    let _ = app.emit("freefall:ink-clear", ());
                    let _ = app.emit(
                        "freefall:cursor",
                        AiCursorEvent {
                            x: -100,
                            y: -100,
                            clicking: false,
                            active: false,
                        },
                    );
                    if let Some(win) = app.get_webview_window("confirm") {
                        let _ = win.hide();
                    }
                    if let Some(win) = app.get_webview_window("overlay") {
                        let _ = win.hide();
                    }
                    if !was_hands_free {
                        let _ = client.send_live_stop();
                    }
                    update_snapshot(&app, &snapshot, apply_live_ended_snapshot);
                }
                SessionCmd::StartPtt => {
                    client.resume();
                    show_ghost_cursor(&app, &last_pointer_xy);
                    let tx_in = tx_audio.clone();
                    let app_lv = app.clone();
                    let snap_lv = snapshot.clone();
                    let mut last_emit = Instant::now();
                    if _mic.is_none() {
                        match MicCapture::start(settings.mic_device.as_deref(), move |pcm, level| {
                            if last_emit.elapsed() >= Duration::from_millis(60) {
                                last_emit = Instant::now();
                                let mut s = snap_lv.lock().unwrap();
                                s.mic_level = level;
                                let _ = app_lv.emit("freefall:mic-level", level);
                            }
                            let _ = tx_in.send(SessionCmd::AudioChunk(pcm));
                        }) {
                            Ok(m) => _mic = Some(m),
                            Err(e) => {
                                update_snapshot(&app, &snapshot, |s| {
                                    s.last_error = Some(e.clone());
                                    s.ptt_active = false;
                                    s.buddy_state = "error".into();
                                });
                                continue;
                            }
                        }
                    }
                    let _ = client.capture_once();
                    last_frame = Instant::now();
                    update_snapshot(&app, &snapshot, |s| {
                        s.ptt_active = true;
                        s.buddy_state = "listening".into();
                        s.label = "Listening".into();
                        s.last_error = None;
                    });
                }
                SessionCmd::EndPtt => {
                    if !live_on {
                        _mic = None;
                    }
                    let _ = client.send_audio_end();
                    update_snapshot(&app, &snapshot, |s| {
                        s.ptt_active = false;
                        s.mic_level = 0.0;
                        s.buddy_state = "thinking".into();
                        s.label = "Thinking".into();
                    });
                }
                SessionCmd::AudioChunk(pcm) => {
                    let ptt_on = snapshot.lock().map(|s| s.ptt_active).unwrap_or(false);
                    if !live_on && !ptt_on {
                        continue;
                    }
                    let _ = client.send_audio(&pcm);
                }
                SessionCmd::VadAudioChunk(pcm, level) => {
                    if !hands_free_on {
                        continue;
                    }
                    let state = speech_gate.push(level, pcm.len() / 2);
                    if matches!(state, Speech::Waiting | Speech::Start) {
                        vad_preroll.push_back(pcm);
                        // Keep 200 ms of audio regardless of WASAPI buffer size.
                        let mut bytes: usize = vad_preroll.iter().map(Vec::len).sum();
                        while bytes > 9600 && vad_preroll.len() > 1 {
                            bytes -= vad_preroll.pop_front().unwrap().len();
                        }
                        if state == Speech::Start {
                            burst_until = Instant::now() + Duration::from_millis(900);
                            for pre in vad_preroll.drain(..) {
                                let _ = client.send_audio(&pre);
                            }
                            update_snapshot(&app, &snapshot, |s| {
                                s.user_speaking = true;
                                s.buddy_state = "listening".into();
                                s.label = "Listening".into();
                            });
                        }
                    } else {
                        let _ = client.send_audio(&pcm);
                        if state == Speech::End {
                            let _ = client.capture_once();
                            last_frame = Instant::now();
                            task_active = true;
                            let _ = client.send_audio_end();
                            update_snapshot(&app, &snapshot, |s| {
                                s.user_speaking = false;
                                s.buddy_state = "thinking".into();
                                s.label = "Thinking".into();
                            });
                        }
                    }
                }
                SessionCmd::SendText(text) => {
                    client.resume();
                    show_ghost_cursor(&app, &last_pointer_xy);
                    // Make sure the Launcher is hidden before capturing so it never obscures
                    // WhatsApp/Chrome in the screenshot or steals keyboard focus from them.
                    let mut hid_launcher = false;
                    if let Some(pop) = app.get_webview_window("popover")
                        && pop.is_visible().unwrap_or(false)
                    {
                        let _ = pop.hide();
                        hid_launcher = true;
                    }
                    if hid_launcher {
                        thread::sleep(Duration::from_millis(55));
                    }
                    let _ = client.capture_once();
                    last_frame = Instant::now();
                    task_active = true;
                    let _ = client.send_text(&text);
                    let mode_name = settings.mode.to_protocol().as_str().to_string();
                    update_snapshot(&app, &snapshot, |s| {
                        finalize_active_task(s, "stopped");
                        s.current_task = Some(TaskRecord {
                            id: store::gen_id("task"),
                            title: text.clone(),
                            state: "active".into(),
                            mode: mode_name,
                            started_ms: store::now_ms(),
                            duration_ms: 0,
                            steps: vec![TaskStepRecord {
                                label: format!("Heard \"{text}\""),
                                status: "done".into(),
                                duration_ms: Some(100),
                                detail: None,
                            }],
                            notes: Vec::new(),
                        });
                        s.buddy_state = "thinking".into();
                        s.label = "Thinking".into();
                        s.detail = Some(text.clone());
                        s.transcript.push(TranscriptEntry {
                            role: "user".into(),
                            text,
                            is_final: true,
                        });
                        if s.transcript.len() > MAX_TRANSCRIPT_ITEMS {
                            s.transcript.remove(0);
                        }
                    });
                }
                SessionCmd::ConfirmReply { confirm_id, approved } => {
                    // Hide the confirm dialog FIRST and let Windows restore keyboard focus
                    // to the target app (e.g. Chrome/WhatsApp) BEFORE sending the reply,
                    // otherwise shortcuts like ctrl+w would fire at the confirm window!
                    if let Some(win) = app.get_webview_window("confirm") {
                        let _ = win.hide();
                    }
                    if approved {
                        thread::sleep(Duration::from_millis(90));
                    }
                    let _ = client.send_confirm_reply(&confirm_id, approved);
                    update_snapshot(&app, &snapshot, |s| {
                        s.pending_confirm = None;
                        s.buddy_state = if approved { "working" } else { "paused" }.into();
                        s.label = if approved { "Working" } else { "Cancelled" }.into();
                    });
                }
                SessionCmd::StopAll(reason) => {
                    live_on = false;
                    hands_free_on = false;
                    speech_gate = SpeechGate::default();
                    vad_preroll.clear();
                    task_active = false;
                    post_action_capture_at = None;
                    continuous_scroll = None;
                    _mic = None;
                    if let Some(sp) = &speaker {
                        sp.clear();
                    }
                    let _ = app.emit("freefall:ink-clear", ());
                    let _ = app.emit(
                        "freefall:cursor",
                        AiCursorEvent {
                            x: -100,
                            y: -100,
                            clicking: false,
                            active: false,
                        },
                    );
                    if let Some(win) = app.get_webview_window("overlay") {
                        let _ = win.hide();
                    }
                    let _ = client.send_live_stop();
                    let _ = client.force_stop(&reason);
                    update_snapshot(&app, &snapshot, |s| {
                        finalize_active_task(s, "stopped");
                        s.live_on = false;
                        s.ptt_active = false;
                        s.agent_speaking = false;
                        s.user_speaking = false;
                        s.mic_level = 0.0;
                        s.pending_confirm = None;
                        s.buddy_state = "paused".into();
                        s.label = "Paused".into();
                        s.detail = Some(reason.clone());
                    });
                }
                SessionCmd::Shutdown => {
                    _mic = None;
                    if let Some(sp) = &speaker {
                        sp.clear();
                    }
                    let _ = app.emit("freefall:ink-clear", ());
                    if let Some(win) = app.get_webview_window("overlay") {
                        let _ = win.hide();
                    }
                    let _ = client.send_live_stop();
                    let _ = client.force_stop("app closed");
                    update_snapshot(&app, &snapshot, |s| {
                        finalize_active_task(s, "stopped");
                    });
                    return Ok(());
                }
            }
        }

        // Immediate post-action screenshot so brain `_settle()` wakes in ~80 ms
        // instead of stalling for 1.5–5.0 s waiting for a fresh frame.
        if let Some(due) = post_action_capture_at
            && Instant::now() >= due
            && !client.stopped()
        {
            post_action_capture_at = None;
            let _ = client.capture_once();
            last_frame = Instant::now();
        } else if !client.stopped() {
            let interval = if live_on && Instant::now() < burst_until {
                Some(Duration::from_millis(100))
            } else if task_active {
                Some(active_frame_interval)
            } else if live_on {
                Some(live_idle_frame_interval)
            } else {
                None
            };
            if let Some(iv) = interval
                && last_frame.elapsed() >= iv
            {
                let _ = client.capture_once();
                last_frame = Instant::now();
            }
        }

        // 60 Hz continuous smooth scrolling engine (e.g. "0.8 speed continuous scroll").
        // Instantly stops if the user moves the mouse or taps any key!
        if let Some((dir, speed, mut accum, last_tick, base_input)) = continuous_scroll {
            #[cfg(windows)]
            let user_touched = freefall_windows::win::user_input_count() != base_input;
            #[cfg(not(windows))]
            let user_touched = false;

            if user_touched || client.stopped() {
                continuous_scroll = None;
                update_snapshot(&app, &snapshot, |s| {
                    s.buddy_state = if live_on { "listening" } else { "idle" }.into();
                    s.label = if live_on { "Listening" } else { "Ready" }.into();
                });
            } else {
                let dt = last_tick.elapsed().as_secs_f64();
                if dt >= 0.016 {
                    // Controlled, comfortable reading scroll speed:
                    // speed=1.0 -> ~380 wheel units/sec (~3.1 notches/sec)
                    // speed=0.8 -> ~304 wheel units/sec (~2.5 notches/sec, smooth & readable)
                    accum += dt.min(0.05) * speed * 380.0;
                    let step = accum.trunc() as i32;
                    if step > 0 {
                        accum -= step as f64;
                        #[cfg(windows)]
                        if !freefall_windows::win::scroll_wheel_smooth(step * (dir as i32)) {
                            continuous_scroll = None;
                            continue;
                        }
                    }
                    continuous_scroll = Some((dir, speed, accum, Instant::now(), base_input));
                }
            }
        }

        // Low-latency 8 ms WebSocket pump for instant audio & command turnaround.
        if let Err(e) = client.pump(Duration::from_millis(8)) {
            return Err(e);
        }

        let events = client.drain_events();
        if !events.is_empty() {
            let mut changed = false;
            for ev in events {
                match ev {
                    SessionEvent::VoiceOut(bytes) => {
                        if let Some(sp) = &speaker {
                            sp.push_pcm24k(&bytes);
                        }
                    }
                    SessionEvent::InkDraw(mut draw) => {
                        if draw.shape == InkShape::Clear {
                            let _ = app.emit("freefall:ink-clear", ());
                        } else {
                            let target_xy = draw
                                .params
                                .get("anchor_x")
                                .and_then(|v| v.as_f64())
                                .zip(draw.params.get("anchor_y").and_then(|v| v.as_f64()))
                                .or_else(|| {
                                    draw.params
                                        .get("x")
                                        .and_then(|v| v.as_f64())
                                        .zip(draw.params.get("y").and_then(|v| v.as_f64()))
                                })
                                .map(|(x, y)| (x.round() as i32, y.round() as i32));
                            let (ox, oy, scale) = ensure_overlay_visible_at(&app, target_xy);
                            translate_draw_params_for_monitor(&mut draw.params, ox, oy, scale);
                            let dto = InkDrawDto {
                                shape: shape_name(draw.shape).into(),
                                params: draw.params,
                                color: draw.color,
                                ttl_ms: draw.ttl_ms,
                            };
                            let _ = app.emit("freefall:ink-draw", dto);
                        }
                    }
                    SessionEvent::LiveState(ls) => {
                        // If native Gemini/OpenAI Live fails (e.g. quota exhausted) while the user
                        // turned Live Voice on, transparently fall back to Hands-Free VAD so
                        // voice listening keeps working on Groq/NVIDIA/OpenRouter/Windows SAPI!
                        if !ls.on && ls.error.is_some() && live_on && !hands_free_on {
                            let _ = tx_audio.send(SessionCmd::StartHandsFree);
                            continue;
                        }
                        if !ls.on && ls.error.is_none() {
                            // Clean voice-initiated or server-confirmed session end:
                            // release WASAPI mic immediately, stop audio playback/scroll,
                            // clear overlays, reset listening indicator, and keep desktop app alive!
                            live_on = false;
                            hands_free_on = false;
                            task_active = false;
                            post_action_capture_at = None;
                            continuous_scroll = None;
                            speech_gate = SpeechGate::default();
                            vad_preroll.clear();
                            _mic = None;
                            if let Some(sp) = &speaker {
                                sp.clear();
                            }
                            let _ = app.emit("freefall:mic-level", 0.0f32);
                            let _ = app.emit("freefall:ink-clear", ());
                            let _ = app.emit(
                                "freefall:cursor",
                                AiCursorEvent {
                                    x: -100,
                                    y: -100,
                                    clicking: false,
                                    active: false,
                                },
                            );
                            if let Some(win) = app.get_webview_window("confirm") {
                                let _ = win.hide();
                            }
                            if let Some(win) = app.get_webview_window("overlay") {
                                let _ = win.hide();
                            }
                            let mut s = snapshot.lock().unwrap();
                            apply_live_ended_snapshot(&mut s);
                            changed = true;
                            continue;
                        }
                        let mut s = snapshot.lock().unwrap();
                        s.live_on = ls.on || hands_free_on;
                        if let Some(err) = ls.error {
                            s.last_error = Some(err);
                            s.buddy_state = "error".into();
                        }
                        if !ls.on && !hands_free_on {
                            s.agent_speaking = false;
                            s.user_speaking = false;
                            if s.buddy_state == "listening" {
                                s.buddy_state = "idle".into();
                            }
                        }
                        changed = true;
                    }
                    SessionEvent::LiveTranscript(t) => {
                        let role = match t.role {
                            freefall_protocol::Speaker::User => "user",
                            freefall_protocol::Speaker::Agent => "agent",
                        };
                        let is_final = t.is_final.unwrap_or(true);
                        let mut s = snapshot.lock().unwrap();
                        if let Some(last) = s.transcript.last_mut()
                            && last.role == role
                            && !last.is_final
                        {
                            last.text = t.text;
                            last.is_final = is_final;
                        } else {
                            s.transcript.push(TranscriptEntry {
                                role: role.into(),
                                text: t.text,
                                is_final,
                            });
                            if s.transcript.len() > MAX_TRANSCRIPT_ITEMS {
                                s.transcript.remove(0);
                            }
                        }
                        changed = true;
                    }
                    SessionEvent::LiveActivity(act) => {
                        let mut s = snapshot.lock().unwrap();
                        match act.who {
                            freefall_protocol::Speaker::User => {
                                s.user_speaking = act.active;
                                if act.active {
                                    burst_until = Instant::now() + Duration::from_millis(900);
                                }
                            }
                            freefall_protocol::Speaker::Agent => {
                                s.agent_speaking = act.active;
                                if act.interrupted == Some(true)
                                    && let Some(sp) = &speaker
                                {
                                    sp.clear();
                                }
                            }
                        }
                        changed = true;
                    }
                    SessionEvent::Say(text) => {
                        let _ = ensure_overlay_visible(&app);
                        // Place concise Skydive-style replies cleanly centered slightly below
                        // Flare's top indicator rather than near an arbitrary cursor corner.
                        let _ = app.emit(
                            "freefall:say",
                            SayOverlayEvent {
                                text: text.clone(),
                                x: None,
                                y: None,
                            },
                        );
                        let mut s = snapshot.lock().unwrap();
                        s.last_say = Some(text.clone());
                        if let Some(t) = s.current_task.as_mut() {
                            t.notes.push(text.clone());
                        }
                        s.transcript.push(TranscriptEntry {
                            role: "agent".into(),
                            text,
                            is_final: true,
                        });
                        if s.transcript.len() > MAX_TRANSCRIPT_ITEMS {
                            s.transcript.remove(0);
                        }
                        changed = true;
                    }
                    SessionEvent::Label { label, detail } => {
                        let mut s = snapshot.lock().unwrap();
                        s.buddy_state = label_to_buddy(&label).into();
                        if let Some(ref d) = detail
                            && !d.trim().is_empty()
                            && matches!(s.buddy_state.as_str(), "working" | "thinking")
                        {
                            s.label = d.clone();
                        } else {
                            s.label = label.clone();
                        }
                        s.detail = detail.clone();
                        if !matches!(label.as_str(), "Ready" | "Idle" | "Paused") {
                            append_step(&mut s, detail.unwrap_or(label), "active", None);
                        }
                        changed = true;
                    }
                    SessionEvent::TaskUpdated(t) => {
                        let mut s = snapshot.lock().unwrap();
                        match t.state.as_str() {
                            "done" => {
                                if s.current_task.is_none() {
                                    s.current_task = Some(TaskRecord {
                                        id: t.task_id.to_string(),
                                        title: t.title.clone(),
                                        state: "done".into(),
                                        mode: settings.mode.to_protocol().as_str().into(),
                                        started_ms: store::now_ms(),
                                        duration_ms: 0,
                                        steps: Vec::new(),
                                        notes: Vec::new(),
                                    });
                                }
                                finalize_active_task(&mut s, "done");
                                task_active = false;
                                if hands_free_on {
                                    s.buddy_state = "listening".into();
                                    s.label = "Listening".into();
                                } else {
                                    s.buddy_state = "done".into();
                                    s.label = "Done".into();
                                }
                            }
                            "stopped" => {
                                finalize_active_task(&mut s, "stopped");
                                task_active = false;
                                s.buddy_state = "paused".into();
                                s.label = "Paused".into();
                            }
                            _ => {
                                task_active = true;
                                if s.current_task.is_none() {
                                    s.current_task = Some(TaskRecord {
                                        id: t.task_id.to_string(),
                                        title: t.title.clone(),
                                        state: "active".into(),
                                        mode: settings.mode.to_protocol().as_str().into(),
                                        started_ms: store::now_ms(),
                                        duration_ms: 0,
                                        steps: Vec::new(),
                                        notes: Vec::new(),
                                    });
                                }
                                s.buddy_state = "working".into();
                                if matches!(s.label.as_str(), "Ready" | "Idle" | "Thinking" | "Listening" | "Done" | "Paused") {
                                    s.label = format!("Running: {}", t.title.chars().take(22).collect::<String>());
                                }
                            }
                        }
                        s.detail = Some(t.title);
                        if !client.stopped() && last_frame.elapsed() >= Duration::from_millis(200) {
                            let _ = client.capture_once();
                            last_frame = Instant::now();
                        }
                        changed = true;
                    }
                    SessionEvent::ConfirmRequest(req) => {
                        let last_pt = last_pointer_xy.lock().ok().and_then(|g| *g);
                        {
                            let mut s = snapshot.lock().unwrap();
                            append_step(&mut s, req.summary.clone(), "waiting", Some(format!("in {:.0} s", req.countdown_s)));
                            s.buddy_state = "paused".into();
                            s.label = "Review action".into();
                            s.pending_confirm = Some(PendingConfirm {
                                confirm_id: req.confirm_id,
                                summary: req.summary,
                                countdown_s: req.countdown_s,
                                target_x: last_pt.map(|(px, _)| px),
                                target_y: last_pt.map(|(_, py)| py),
                            });
                        }
                        if let Some(win) = app.get_webview_window("confirm") {
                            // Skydive-style compact inline confirmation pill anchored right above the target button!
                            let pill_w = 372.0;
                            let pill_h = 62.0;
                            let _ = win.set_size(tauri::LogicalSize::new(pill_w, pill_h));
                            if let Ok(Some(monitor)) = win.primary_monitor() {
                                let scale = monitor.scale_factor();
                                let m_pos = monitor.position();
                                let m_size = monitor.size();
                                let w_px = (pill_w * scale) as i32;
                                let h_px = (pill_h * scale) as i32;
                                let pad = (16.0 * scale) as i32;
                                let (x, y) = if let Some((tx, ty)) = last_pt {
                                    let raw_x = tx - w_px / 2;
                                    let raw_y = ty - h_px - (18.0 * scale) as i32;
                                    let clamped_x = raw_x.clamp(m_pos.x + pad, m_pos.x + m_size.width as i32 - w_px - pad);
                                    let clamped_y = if raw_y < m_pos.y + pad {
                                        (ty + (24.0 * scale) as i32).min(m_pos.y + m_size.height as i32 - h_px - pad)
                                    } else {
                                        raw_y.min(m_pos.y + m_size.height as i32 - h_px - pad)
                                    };
                                    (clamped_x, clamped_y)
                                } else {
                                    (
                                        m_pos.x + (m_size.width as i32 - w_px) / 2,
                                        m_pos.y + (108.0 * scale) as i32,
                                    )
                                };
                                let _ = win.set_position(tauri::PhysicalPosition::new(x, y));
                            }
                            let _ = win.show();
                            let _ = win.set_focus();
                        }
                        changed = true;
                    }
                    SessionEvent::BrainError { message, .. } => {
                        let clean = sanitize_error(&message);
                        let mut s = snapshot.lock().unwrap();
                        s.buddy_state = "error".into();
                        s.label = clean.clone();
                        s.last_error = Some(clean);
                        changed = true;
                    }
                    SessionEvent::Stopped(reason) => {
                        live_on = false;
                        hands_free_on = false;
                        speech_gate = SpeechGate::default();
                        vad_preroll.clear();
                        task_active = false;
                        post_action_capture_at = None;
                        continuous_scroll = None;
                        _mic = None;
                        if let Some(sp) = &speaker {
                            sp.clear();
                        }
                        let _ = app.emit("freefall:ink-clear", ());
                        let _ = app.emit(
                            "freefall:cursor",
                            AiCursorEvent {
                                x: -100,
                                y: -100,
                                clicking: false,
                                active: false,
                            },
                        );
                        let mut s = snapshot.lock().unwrap();
                        finalize_active_task(&mut s, "stopped");
                        s.live_on = false;
                        s.agent_speaking = false;
                        s.user_speaking = false;
                        s.buddy_state = "paused".into();
                        s.label = "Paused".into();
                        s.detail = Some(reason);
                        changed = true;
                    }
                    SessionEvent::PointerTarget { x, y, clicking } => {
                        let ix = x.round() as i32;
                        let iy = y.round() as i32;
                        if let Ok(mut p) = last_pointer_xy.lock() {
                            *p = Some((ix, iy));
                        }
                        let (ox, oy) = ensure_overlay_visible(&app);
                        let _ = app.emit(
                            "freefall:cursor",
                            AiCursorEvent {
                                x: ix - ox,
                                y: iy - oy,
                                clicking,
                                active: true,
                            },
                        );
                    }
                    SessionEvent::ActionStatus(msg) => {
                        let mut s = snapshot.lock().unwrap();
                        s.buddy_state = "working".into();
                        s.label = msg.clone();
                        append_step(&mut s, msg, "active", None);
                        changed = true;
                    }
                    SessionEvent::CommandExecuted => {
                        // Capture fresh frame in ~25 ms so `_fresh_view()` verifies in real time.
                        burst_until = Instant::now() + Duration::from_millis(1200);
                        post_action_capture_at.get_or_insert_with(|| Instant::now() + Duration::from_millis(25));
                    }
                    SessionEvent::ContinuousScroll { active, direction, speed } => {
                        if active {
                            #[cfg(windows)]
                            let base_input = freefall_windows::win::user_input_count();
                            #[cfg(not(windows))]
                            let base_input = 0u64;
                            continuous_scroll = Some((direction, speed, 0.0, Instant::now(), base_input));
                            let mut s = snapshot.lock().unwrap();
                            s.buddy_state = "working".into();
                            s.label = format!("Scrolling {:.1}×", speed);
                            changed = true;
                        } else {
                            continuous_scroll = None;
                            let mut s = snapshot.lock().unwrap();
                            s.buddy_state = if live_on { "listening" } else { "idle" }.into();
                            s.label = if live_on { "Listening" } else { "Ready" }.into();
                            changed = true;
                        }
                    }
                }
            }
            if changed {
                let snap = snapshot.lock().unwrap().clone();
                let _ = app.emit("freefall:snapshot", snap);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn translates_overlay_draw_coords_for_secondary_monitor_and_dpi() {
        let mut params = serde_json::Map::new();
        params.insert("x".into(), serde_json::json!(-1200));
        params.insert("y".into(), serde_json::json!(450));
        params.insert("anchor_x".into(), serde_json::json!(-1200));
        params.insert("anchor_y".into(), serde_json::json!(450));
        translate_draw_params_for_monitor(&mut params, -1920, 0, 1.5);
        assert_eq!(params.get("x").and_then(|v| v.as_f64()), Some(720.0));
        assert_eq!(params.get("y").and_then(|v| v.as_f64()), Some(450.0));
        assert_eq!(params.get("anchor_x").and_then(|v| v.as_f64()), Some(720.0));
        assert_eq!(params.get("scale").and_then(|v| v.as_f64()), Some(1.5));
    }

    #[test]
    fn live_ended_snapshot_resets_listening_indicator_while_keeping_app_available() {
        let mut snap = SessionSnapshot::default();
        snap.active = true;
        snap.live_on = true;
        snap.ptt_active = true;
        snap.agent_speaking = true;
        snap.user_speaking = true;
        snap.mic_level = 0.72;
        snap.buddy_state = "listening".into();
        snap.label = "Listening".into();
        snap.detail = Some("Working".into());
        snap.pending_confirm = Some(PendingConfirm {
            confirm_id: "c1".into(),
            summary: "Send?".into(),
            countdown_s: 30.0,
            target_x: None,
            target_y: None,
        });

        apply_live_ended_snapshot(&mut snap);

        assert!(snap.active, "desktop app session must remain available for a fresh voice session");
        assert!(!snap.live_on);
        assert!(!snap.ptt_active);
        assert!(!snap.agent_speaking);
        assert!(!snap.user_speaking);
        assert_eq!(snap.mic_level, 0.0);
        assert!(snap.pending_confirm.is_none());
        assert_eq!(snap.buddy_state, "idle");
        assert_eq!(snap.label, "Ready");
        assert!(snap.detail.is_none());
    }
}
