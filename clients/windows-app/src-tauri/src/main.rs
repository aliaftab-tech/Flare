#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod audio;
mod autostart;
mod brain_mgr;
mod commands;
mod hotkeys;
mod secrets;
mod session_mgr;
mod state;
mod store;
mod updates;

use std::sync::{Arc, Mutex};

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition};

use crate::brain_mgr::BrainHandle;
use crate::session_mgr::{SessionCmd, SessionWorker};
use crate::state::{AppMode, AppSettings, SessionSnapshot};

pub struct AppController {
    app: AppHandle,
    pub settings: AppSettings,
    snapshot: Arc<Mutex<SessionSnapshot>>,
    brain: Option<BrainHandle>,
    session: Option<SessionWorker>,
}

impl AppController {
    pub fn new(app: AppHandle, settings: AppSettings) -> Self {
        let mut snap = SessionSnapshot::default();
        snap.recent_tasks = store::load_history();
        Self {
            app,
            settings,
            snapshot: Arc::new(Mutex::new(snap)),
            brain: None,
            session: None,
        }
    }

    pub fn refresh_recent(&mut self) -> SessionSnapshot {
        let mut s = self.snapshot.lock().unwrap();
        s.recent_tasks = store::load_history();
        s.clone()
    }

    pub fn snapshot(&self) -> SessionSnapshot {
        self.snapshot.lock().unwrap().clone()
    }

    pub fn brain_running(&self) -> bool {
        self.brain.is_some()
    }

    fn emit_snapshot(&self) {
        let snap = self.snapshot();
        let _ = self.app.emit("freefall:snapshot", snap);
    }

    pub fn update_settings(&mut self, next: AppSettings) -> Result<(), String> {
        state::save_settings(&next)?;
        let need_session_restart = self.settings.mode != next.mode
            || self.settings.capture_mode != next.capture_mode
            || self.settings.private_app != next.private_app
            || self.settings.mic_device != next.mic_device
            || self.settings.speaker_device != next.speaker_device
            || self.settings.confirmations != next.confirmations;
        let need_brain_restart = self.settings.provider != next.provider
            || self.settings.model != next.model
            || self.settings.local_base_url != next.local_base_url
            || self.settings.brain_port != next.brain_port;
        if self.settings.autostart != next.autostart {
            autostart::set_enabled(next.autostart)?;
        }
        self.settings = next;
        if self.brain.is_some() && need_brain_restart {
            let _ = self.restart_brain();
        } else if self.session.is_some() && need_session_restart {
            self.stop_session();
        }
        Ok(())
    }

    pub fn ensure_brain(&mut self) -> Result<(String, String), String> {
        if let Some(b) = &self.brain {
            return Ok((b.url.clone(), b.owner_token.clone()));
        }
        {
            let mut s = self.snapshot.lock().unwrap();
            s.brain.state = "starting".into();
            s.brain.error = None;
            s.label = "Starting brain".into();
        }
        self.emit_snapshot();

        match brain_mgr::start_owned_brain(&self.settings) {
            Ok(handle) => {
                let url = handle.url.clone();
                let token = handle.owner_token.clone();
                let notes = handle.started.notes();
                {
                    let mut s = self.snapshot.lock().unwrap();
                    s.brain.state = "running".into();
                    s.brain.url = url.clone();
                    s.brain.verified = true;
                    s.brain.error = None;
                    s.brain.notes = notes;
                    s.label = "Ready".into();
                }
                self.brain = Some(handle);
                self.emit_snapshot();
                Ok((url, token))
            }
            Err(err) => {
                {
                    let mut s = self.snapshot.lock().unwrap();
                    s.brain.state = "error".into();
                    s.brain.error = Some(err.clone());
                    s.last_error = Some(err.clone());
                    s.label = "Brain error".into();
                }
                self.emit_snapshot();
                Err(err)
            }
        }
    }

    pub fn restart_brain(&mut self) -> Result<(), String> {
        self.stop_session();
        self.brain = None; // Dropping StartedBrain terminates the child process.
        self.ensure_brain().map(|_| ())
    }

    fn stop_session(&mut self) {
        if let Some(worker) = self.session.take() {
            worker.shutdown();
        }
    }

    fn ensure_session(&mut self) -> Result<(), String> {
        if self.settings.mode == AppMode::Drive && !self.settings.drive_consent {
            {
                let mut s = self.snapshot.lock().unwrap();
                s.drive_consent_needed = true;
            }
            self.emit_snapshot();
            if let Some(win) = self.app.get_webview_window("confirm") {
                let _ = win.set_size(tauri::LogicalSize::new(460.0, 290.0));
                let _ = win.show();
                let _ = win.set_focus();
            }
            return Err("Drive mode needs your consent first.".into());
        }
        let (url, token) = self.ensure_brain()?;
        if self.session.is_some() {
            return Ok(());
        }
        let worker = session_mgr::spawn_session(
            self.app.clone(),
            self.snapshot.clone(),
            url,
            token,
            self.settings.clone(),
        )?;
        self.session = Some(worker);
        Ok(())
    }

    pub fn toggle_live_voice(&mut self) -> bool {
        self.toggle_live_voice_checked().unwrap_or(false)
    }

    pub fn toggle_live_voice_checked(&mut self) -> Result<bool, String> {
        let currently_live = self.snapshot.lock().unwrap().live_on;
        if currently_live {
            if let Some(s) = &self.session {
                let _ = s.send(SessionCmd::StopLive);
            }
            return Ok(false);
        }
        self.ensure_session()?;
        let live_pref = self.settings.live_provider.trim().to_ascii_lowercase();
        let active_p = self.settings.provider.trim().to_ascii_lowercase();
        let has_realtime_key = match live_pref.as_str() {
            "gemini" | "gemini-live:gemini-live-1" | "gemini-interactions:gemini-live-duplex-1" => {
                secrets::get_key("GEMINI_API_KEY").is_some()
            }
            "openai" => secrets::get_key("OPENAI_API_KEY").is_some(),
            "qwen" => secrets::get_key("DASHSCOPE_API_KEY").is_some(),
            "hands-free" => false,
            _ => match active_p.as_str() {
                "gemini" => secrets::get_key("GEMINI_API_KEY").is_some(),
                "openai" => secrets::get_key("OPENAI_API_KEY").is_some(),
                "qwen" => secrets::get_key("DASHSCOPE_API_KEY").is_some(),
                _ => false,
            },
        };
        if let Some(s) = &self.session {
            if !has_realtime_key {
                // Works seamlessly with NVIDIA NIM, Groq, OpenRouter, Claude, Ollama!
                s.send(SessionCmd::StartHandsFree)?;
            } else {
                let provider = match live_pref.as_str() {
                    "" | "auto" => {
                        if active_p == "gemini" {
                            Some("gemini-live:gemini-live-1".to_string())
                        } else {
                            None
                        }
                    }
                    "gemini" => Some("gemini-live:gemini-live-1".to_string()),
                    other => Some(other.to_string()),
                };
                let speak = self.settings.speak_replies;
                s.send(SessionCmd::StartLive { provider, speak })?;
            }
        }
        Ok(true)
    }

    pub fn start_ptt(&mut self) -> Result<(), String> {
        self.ensure_session()?;
        if let Some(s) = &self.session {
            s.send(SessionCmd::StartPtt)?;
        }
        Ok(())
    }

    pub fn end_ptt(&mut self) -> Result<(), String> {
        if let Some(s) = &self.session {
            s.send(SessionCmd::EndPtt)?;
        }
        Ok(())
    }

    pub fn send_text(&mut self, text: String) -> Result<(), String> {
        self.ensure_session()?;
        if let Some(s) = &self.session {
            s.send(SessionCmd::SendText(text))?;
        }
        Ok(())
    }

    pub fn reply_confirm(&mut self, confirm_id: String, approved: bool) -> Result<(), String> {
        if let Some(s) = &self.session {
            s.send(SessionCmd::ConfirmReply { confirm_id, approved })?;
        }
        Ok(())
    }

    pub fn request_drive_consent(&mut self) {
        if self.settings.drive_consent {
            return;
        }
        {
            let mut s = self.snapshot.lock().unwrap();
            s.drive_consent_needed = true;
        }
        self.emit_snapshot();
        if let Some(win) = self.app.get_webview_window("confirm") {
            let _ = win.set_size(tauri::LogicalSize::new(460.0, 290.0));
            let _ = win.show();
            let _ = win.set_focus();
        }
    }

    pub fn accept_drive_consent(&mut self, accepted: bool) -> Result<(), String> {
        self.settings.drive_consent = accepted;
        if !accepted && self.settings.mode == AppMode::Drive {
            self.settings.mode = AppMode::DryRun;
        }
        state::save_settings(&self.settings)?;
        {
            let mut s = self.snapshot.lock().unwrap();
            s.drive_consent_needed = false;
        }
        self.emit_snapshot();
        Ok(())
    }

    pub fn accept_disclosure(&mut self, accepted: bool) -> Result<(), String> {
        let pending = {
            let mut s = self.snapshot.lock().unwrap();
            s.disclosure_needed.take()
        };
        if accepted {
            if let Some(summary) = pending {
                self.settings.accepted_disclosure = Some(summary);
                state::save_settings(&self.settings)?;
            }
        } else {
            self.stop_session();
        }
        self.emit_snapshot();
        Ok(())
    }

    pub fn stop_all(&mut self, reason: &str) -> Result<(), String> {
        if let Some(s) = &self.session {
            let _ = s.send(SessionCmd::StopAll(reason.to_string()));
        }
        Ok(())
    }

    pub fn shutdown(&mut self) {
        self.stop_session();
        self.brain = None;
    }
}

/// Apply crisp Windows 11 native rounded corners (`DWMWCP_ROUND`) without
/// liquid-glass Acrylic transparency so UI surfaces remain solid and sharp.
#[cfg(windows)]
fn apply_rounded_corners(win: &tauri::WebviewWindow) {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Dwm::{
        DWM_WINDOW_CORNER_PREFERENCE, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND, DwmSetWindowAttribute,
    };

    if let Ok(hwnd) = win.hwnd() {
        let pref: DWM_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND;
        // SAFETY: valid HWND and stack-allocated enum attribute matching Win32 size.
        unsafe {
            let _ = DwmSetWindowAttribute(
                HWND(hwnd.0),
                DWMWA_WINDOW_CORNER_PREFERENCE,
                &pref as *const _ as *const core::ffi::c_void,
                size_of::<DWM_WINDOW_CORNER_PREFERENCE>() as u32,
            );
        }
    }
}

#[cfg(not(windows))]
fn apply_rounded_corners(_win: &tauri::WebviewWindow) {}

fn toggle_popover(app: &AppHandle, _anchor: Option<PhysicalPosition<i32>>) {
    let Some(win) = app.get_webview_window("popover") else {
        return;
    };
    if win.is_visible().unwrap_or(false) {
        let _ = win.emit("freefall:launcher-closing", ());
        let _ = win.hide();
        return;
    }
    // Position floating command palette centered in upper-middle third (exact Image 1 placement).
    if let Ok(Some(monitor)) = win.primary_monitor() {
        let scale = monitor.scale_factor();
        let m_pos = monitor.position();
        let m_size = monitor.size();
        let w = (680.0 * scale) as i32;
        let h = (196.0 * scale) as i32;
        let x = m_pos.x + (m_size.width as i32 - w) / 2;
        let y = m_pos.y + ((m_size.height as i32 - h) as f64 * 0.36) as i32;
        let _ = win.set_position(PhysicalPosition::new(x, y));
    }
    let _ = win.show();
    let _ = win.set_focus();
    let _ = win.emit("freefall:launcher-opened", ());
}

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let show_item = MenuItem::with_id(app, "open", "Open Flare", true, None::<&str>)?;
    let live_item = MenuItem::with_id(app, "live", "Toggle Live Voice (Alt+Space)", true, None::<&str>)?;
    let history_item = MenuItem::with_id(app, "history", "Task History...", true, None::<&str>)?;
    let settings_item = MenuItem::with_id(app, "settings", "Settings...", true, None::<&str>)?;
    let stop_item = MenuItem::with_id(app, "stop", "Stop Agent (Esc × 2)", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "Quit Flare", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[&show_item, &live_item, &stop_item, &history_item, &settings_item, &sep, &quit_item],
    )?;

    let mut builder = TrayIconBuilder::new()
        .menu(&menu)
        .tooltip("Flare — AI Voice & Screen Agent")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => toggle_popover(app, None),
            "live" => hotkeys::toggle_live_and_orb(app),
            "stop" => {
                let ctrl = app.state::<Arc<Mutex<AppController>>>();
                let _ = ctrl.lock().unwrap().stop_all("Stopped from tray");
            }
            "history" => {
                if let Some(win) = app.get_webview_window("history") {
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            }
            "settings" => {
                if let Some(win) = app.get_webview_window("settings") {
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            }
            "quit" => {
                let ctrl = app.state::<Arc<Mutex<AppController>>>();
                ctrl.lock().unwrap().shutdown();
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                rect,
                ..
            } = event
            {
                let x = match rect.position {
                    tauri::Position::Physical(p) => p.x,
                    tauri::Position::Logical(p) => p.x as i32,
                };
                toggle_popover(tray.app_handle(), Some(PhysicalPosition::new(x, 0)));
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    builder.build(app)?;
    Ok(())
}

fn main() {
    // Match Freefall's 1280px vision default for fast low-latency screenshots
    // (cuts pixels by 2.25x vs 1920px while preserving exact coordinate mapping).
    if std::env::var_os("FREEFALL_MAX_EDGE").is_none() {
        // SAFETY: called once at process startup before any worker threads spawn.
        unsafe {
            std::env::set_var("FREEFALL_MAX_EDGE", "1280");
        }
    }

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            toggle_popover(app, None);
        }))
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            let settings = state::load_settings();
            let show_onboarding = !settings.onboarding_done && !secrets::has_any_key();
            let ctrl = Arc::new(Mutex::new(AppController::new(
                app.handle().clone(),
                settings.clone(),
            )));
            app.manage(ctrl.clone());

            setup_tray(app.handle())?;
            let _ = hotkeys::register_shortcuts(app.handle(), &settings);

            // Auto-hide popover when focus moves away + native Windows 11 rounded corners.
            if let Some(pop) = app.get_webview_window("popover") {
                apply_rounded_corners(&pop);
                let pop_clone = pop.clone();
                pop.on_window_event(move |event| {
                    if matches!(event, tauri::WindowEvent::Focused(false)) {
                        let _ = pop_clone.hide();
                    }
                });
            }

            // Crisp native rounded corners on Settings & History.
            if let Some(set_win) = app.get_webview_window("settings") {
                apply_rounded_corners(&set_win);
                let set_clone = set_win.clone();
                set_win.on_window_event(move |event| {
                    if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = set_clone.hide();
                    }
                });
            }
            if let Some(hist_win) = app.get_webview_window("history") {
                apply_rounded_corners(&hist_win);
                let hist_clone = hist_win.clone();
                hist_win.on_window_event(move |event| {
                    if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = hist_clone.hide();
                    }
                });
            }
            // Transparent Draw & AI-action cursor overlay never intercepts user clicks.
            if let Some(ov) = app.get_webview_window("overlay") {
                let _ = ov.set_ignore_cursor_events(true);
            }

            // Pre-warm the owned Python brain in the background WITHOUT holding
            // the AppController lock while Python boots, so the UI renders
            // instantly (<50ms) and the brain is already hot before the first command!
            if !show_onboarding && (secrets::has_any_key() || settings.provider == "demo") {
                let ctrl_warm = ctrl.clone();
                let warm_settings = settings.clone();
                std::thread::Builder::new()
                    .name("freefall-brain-warmup".into())
                    .spawn(move || {
                        if let Ok(handle) = brain_mgr::start_owned_brain(&warm_settings)
                            && let Ok(mut c) = ctrl_warm.lock()
                            && c.brain.is_none()
                        {
                            let url = handle.url.clone();
                            let notes = handle.started.notes();
                            {
                                let mut s = c.snapshot.lock().unwrap();
                                s.brain.state = "running".into();
                                s.brain.url = url;
                                s.brain.verified = true;
                                s.brain.error = None;
                                s.brain.notes = notes;
                                if s.label == "Starting brain" {
                                    s.label = "Ready".into();
                                }
                            }
                            c.brain = Some(handle);
                            c.emit_snapshot();
                        }
                    })
                    .ok();
            }

            if show_onboarding {
                if let Some(win) = app.get_webview_window("settings") {
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            } else {
                toggle_popover(app.handle(), None);
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_snapshot,
            updates::desktop_update,
            commands::get_settings,
            commands::save_settings,
            commands::list_provider_keys,
            commands::set_provider_key,
            commands::clear_provider_key,
            commands::fetch_provider_models,
            commands::test_provider_key,
            commands::list_audio_devices,
            commands::list_target_apps,
            commands::restart_brain,
            commands::toggle_live_voice,
            commands::start_ptt,
            commands::end_ptt,
            commands::send_text_task,
            commands::reply_confirm,
            commands::request_drive_consent,
            commands::accept_drive_consent,
            commands::accept_disclosure,
            commands::stop_all,
            commands::open_window,
            commands::hide_window,
            commands::quit_app,
            commands::list_history,
            commands::clear_history,
            commands::list_routines,
            commands::save_routine,
            commands::delete_routine,
            commands::run_routine,
            commands::clear_overlay,
            commands::resize_orb,
        ])
        .run(tauri::generate_context!())
        .expect("error running Flare for Windows");
}
