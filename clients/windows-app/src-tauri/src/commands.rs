//! Tauri IPC commands exposed to the React UI.

use std::sync::{Arc, Mutex};

use tauri::{AppHandle, Emitter, Manager, State};

use crate::AppController;
use crate::audio;
use crate::hotkeys;
use crate::secrets;
use crate::state::{
    AppSettings, AudioDevicesDto, ProviderKeyStatus, ProviderModelDto, RoutineRecord,
    SessionSnapshot, TargetAppDto, TaskRecord,
};
use crate::store;

type SharedCtrl<'a> = State<'a, Arc<Mutex<AppController>>>;

#[tauri::command]
pub fn get_snapshot(ctrl: SharedCtrl<'_>) -> SessionSnapshot {
    ctrl.lock().unwrap().snapshot()
}

#[tauri::command]
pub fn get_settings(ctrl: SharedCtrl<'_>) -> AppSettings {
    ctrl.lock().unwrap().settings.clone()
}

#[tauri::command]
pub fn save_settings(
    app: AppHandle,
    ctrl: SharedCtrl<'_>,
    settings: AppSettings,
) -> Result<(), String> {
    let (hotkey_changed, cursor_speed) = {
        let mut c = ctrl.lock().unwrap();
        let changed = c.settings.live_hotkey != settings.live_hotkey
            || c.settings.ptt_hotkey != settings.ptt_hotkey;
        let spd = settings.cursor_speed.clone();
        c.update_settings(settings)?;
        (changed, spd)
    };
    #[cfg(windows)]
    freefall_windows::win::set_cursor_speed(freefall_windows::win::cursor_speed_multiplier(&cursor_speed));
    if hotkey_changed {
        let latest = ctrl.lock().unwrap().settings.clone();
        let _ = hotkeys::register_shortcuts(&app, &latest);
    }
    let snap = ctrl.lock().unwrap().snapshot();
    let _ = app.emit("freefall:snapshot", snap);
    Ok(())
}

#[tauri::command]
pub fn list_provider_keys() -> Vec<ProviderKeyStatus> {
    secrets::list_status()
}

#[tauri::command]
pub fn set_provider_key(
    ctrl: SharedCtrl<'_>,
    provider_id: String,
    api_key: String,
) -> Result<Vec<ProviderKeyStatus>, String> {
    secrets::set_key(&provider_id, &api_key)?;
    // Restart the brain only if one is already running so it picks up the new key.
    if ctrl.lock().unwrap().brain_running() {
        let _ = ctrl.lock().unwrap().restart_brain();
    }
    Ok(secrets::list_status())
}

#[tauri::command]
pub fn clear_provider_key(provider_id: String) -> Result<Vec<ProviderKeyStatus>, String> {
    secrets::clear_key(&provider_id)?;
    Ok(secrets::list_status())
}

/// Securely GET JSON from a provider's `/models` endpoint using Windows built-in
/// `curl.exe`, passing auth headers through stdin (`-K -`) so keys never appear in argv.
fn fetch_json_with_header(url: &str, header_line: &str) -> Result<serde_json::Value, String> {
    use std::io::Write;
    use std::process::{Command, Stdio};

    let mut cmd = Command::new("curl.exe");
    cmd.args(["-sS", "--fail-with-body", "--max-time", "8", "-K", "-", url])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to launch curl.exe: {e}"))?;
    if let Some(mut stdin) = child.stdin.take() {
        let escaped = header_line.replace('\\', "\\\\").replace('"', "\\\"");
        let _ = writeln!(stdin, "header = \"{escaped}\"");
    }
    let out = child
        .wait_with_output()
        .map_err(|e| format!("failed waiting for response: {e}"))?;
    if !out.status.success() {
        let body = String::from_utf8_lossy(&out.stdout);
        let err = String::from_utf8_lossy(&out.stderr);
        let msg = if !body.trim().is_empty() {
            body.trim().chars().take(180).collect::<String>()
        } else {
            err.trim().chars().take(180).collect::<String>()
        };
        return Err(if msg.is_empty() {
            "Provider returned an error — check your API key.".into()
        } else {
            msg
        });
    }
    serde_json::from_slice(&out.stdout).map_err(|e| format!("invalid JSON from provider: {e}"))
}

fn friendly_model_label(id: &str) -> String {
    let short = id.rsplit('/').next().unwrap_or(id);
    short
        .split(['-', '_'])
        .filter(|s| !s.is_empty())
        .map(|part| {
            let mut ch = part.chars();
            match ch.next() {
                None => String::new(),
                Some(first) => first.to_uppercase().collect::<String>() + ch.as_str(),
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

/// Score & filter ONLY vision/multimodal models suitable for Flare screen + GUI control.
/// Returns `None` for text-only, embedding, audio, diffusion, or dated snapshot clutter.
fn computer_use_rank(provider_id: &str, id: &str, modality: &str) -> Option<u8> {
    let lower = id.to_ascii_lowercase();
    // Always exclude non-vision / utility / noisy snapshot models
    for bad in [
        "embed",
        "rerank",
        "whisper",
        "tts",
        "audio",
        "transcribe",
        "guard",
        "moderation",
        "parse",
        "ocr",
        "diffusion",
        "flux",
        "sdxl",
        "imagen",
        "veo",
        "lyria",
        "aqa",
        "search",
        "realtime",
        "bison",
        "gecko",
        "paligemma",
        "kosmos",
        "fuyu",
        "deplot",
        "vila",
    ] {
        if lower.contains(bad) {
            return None;
        }
    }

    match provider_id {
        "gemini" => {
            if !lower.starts_with("gemini-") || lower.contains("1.0") || lower.contains("1.5") {
                return None;
            }
            if lower == "gemini-live-1" {
                return Some(1);
            }
            if lower.contains("3.5-flash-lite") {
                return Some(2);
            }
            if lower.contains("3.5-flash") || lower.contains("4-flash") || lower.contains("flash-lite") {
                return Some(3);
            }
            if lower.contains("flash") || lower.contains("2.5-pro") || lower.contains("3.5-pro") {
                return Some(4);
            }
            None
        }
        "nvidia" => {
            // ONLY true vision/multimodal models from NVIDIA NIM
            let is_vision = lower.contains("vision")
                || lower.contains("-vl")
                || lower.contains("vlm")
                || lower.contains("llama-4-scout")
                || lower.contains("llama-4-maverick")
                || lower.contains("gemma-3-27b")
                || lower.contains("gemma-3-12b")
                || lower.contains("pixtral")
                || lower.contains("phi-4-multimodal")
                || lower.contains("multimodal");
            if !is_vision {
                return None;
            }
            if lower.contains("llama-3.2-90b-vision") || lower.contains("llama-4-scout") {
                return Some(1);
            }
            if lower.contains("qwen2.5-vl") || lower.contains("llama-4-maverick") || lower.contains("nemotron") {
                return Some(2);
            }
            Some(3)
        }
        "groq" => {
            // ONLY vision-capable Llama 4 / vision models on Groq
            if lower.contains("llama-4-scout") {
                return Some(1);
            }
            if lower.contains("llama-4-maverick") || lower.contains("vision") {
                return Some(2);
            }
            None
        }
        "openrouter" => {
            // ONLY :free vision/multimodal models on OpenRouter
            if !lower.ends_with(":free") {
                return None;
            }
            let is_vision = modality.contains("image")
                || lower.contains("-vl")
                || lower.contains("vision")
                || lower.contains("llama-4")
                || lower.contains("gemma-3")
                || lower.contains("pixtral");
            if !is_vision {
                return None;
            }
            if lower.contains("qwen2.5-vl-72b") || lower.contains("llama-4-scout") {
                return Some(1);
            }
            if lower.contains("vl") || lower.contains("vision") || lower.contains("gemma-3-27b") {
                return Some(2);
            }
            Some(3)
        }
        "openai" => {
            // Skip noisy dated snapshots (e.g. gpt-4o-2024-08-06)
            if lower.contains("-202") || lower.contains("-preview") {
                return None;
            }
            if lower == "gpt-4.1-mini" || lower == "gpt-4.1" {
                return Some(1);
            }
            if lower == "gpt-4o-mini" || lower == "gpt-4o" || lower.starts_with("gpt-5") {
                return Some(2);
            }
            None
        }
        "anthropic" => {
            if lower.contains("claude-sonnet-4") || lower.contains("claude-haiku-4") {
                return Some(1);
            }
            if lower.contains("claude-3-7-sonnet") || lower.contains("claude-3-5-sonnet") {
                return Some(2);
            }
            None
        }
        "qwen" => {
            if lower.contains("qwen2.5-vl") || lower.contains("qwen-vl") || lower.contains("qwen-omni") {
                return Some(1);
            }
            None
        }
        _ => None,
    }
}

fn fetch_models_live(provider_id: &str) -> Result<Vec<ProviderModelDto>, String> {
    let spec = secrets::spec_for(provider_id)
        .ok_or_else(|| format!("Unknown provider: {provider_id}"))?;
    let Some(key) = secrets::get_key(spec.env_var) else {
        return Err(format!("No {} stored yet.", spec.env_var));
    };
    let key = key.trim().to_string();
    if key.len() < 8 {
        return Err("Stored key looks too short to be valid.".into());
    }

    let mut raw_ids: Vec<(u8, String, String)> = Vec::new();
    match provider_id {
        "nvidia" => {
            let json = fetch_json_with_header(
                "https://integrate.api.nvidia.com/v1/models",
                &format!("Authorization: Bearer {key}"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str())
                        && let Some(rank) = computer_use_rank("nvidia", id, "")
                    {
                        raw_ids.push((rank, id.to_string(), friendly_model_label(id)));
                    }
                }
            }
        }
        "groq" => {
            let json = fetch_json_with_header(
                "https://api.groq.com/openai/v1/models",
                &format!("Authorization: Bearer {key}"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str())
                        && let Some(rank) = computer_use_rank("groq", id, "")
                    {
                        raw_ids.push((rank, id.to_string(), friendly_model_label(id)));
                    }
                }
            }
        }
        "openrouter" => {
            let json = fetch_json_with_header(
                "https://openrouter.ai/api/v1/models",
                &format!("Authorization: Bearer {key}"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str()) {
                        let modality = item
                            .get("architecture")
                            .and_then(|a| a.get("modality"))
                            .and_then(|m| m.as_str())
                            .unwrap_or("");
                        if let Some(rank) = computer_use_rank("openrouter", id, modality) {
                            let name = item
                                .get("name")
                                .and_then(|v| v.as_str())
                                .unwrap_or(id);
                            raw_ids.push((rank, id.to_string(), name.to_string()));
                        }
                    }
                }
            }
        }
        "openai" => {
            let json = fetch_json_with_header(
                "https://api.openai.com/v1/models",
                &format!("Authorization: Bearer {key}"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str())
                        && let Some(rank) = computer_use_rank("openai", id, "")
                    {
                        raw_ids.push((rank, id.to_string(), friendly_model_label(id)));
                    }
                }
            }
        }
        "gemini" => {
            let json = fetch_json_with_header(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=60",
                &format!("x-goog-api-key: {key}"),
            )?;
            // Always surface Flare's verified realtime voice + vision model at the top
            raw_ids.push((1, "gemini-live-1".into(), "Gemini Live 1 (Realtime Voice)".into()));
            if let Some(arr) = json.get("models").and_then(|v| v.as_array()) {
                for item in arr {
                    let methods = item
                        .get("supportedGenerationMethods")
                        .and_then(|v| v.as_array());
                    let supports_gen = methods.is_some_and(|ms| {
                        ms.iter().any(|m| {
                            matches!(m.as_str(), Some("generateContent") | Some("bidiGenerateContent"))
                        })
                    });
                    if !supports_gen {
                        continue;
                    }
                    if let Some(raw_name) = item.get("name").and_then(|v| v.as_str()) {
                        let id = raw_name.strip_prefix("models/").unwrap_or(raw_name);
                        if let Some(rank) = computer_use_rank("gemini", id, "") {
                            let label = item
                                .get("displayName")
                                .and_then(|v| v.as_str())
                                .map(|s| s.to_string())
                                .unwrap_or_else(|| friendly_model_label(id));
                            raw_ids.push((rank, id.to_string(), label));
                        }
                    }
                }
            }
        }
        "anthropic" => {
            let json = fetch_json_with_header(
                "https://api.anthropic.com/v1/models",
                &format!("x-api-key: {key}\"\nheader = \"anthropic-version: 2023-06-01"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str())
                        && let Some(rank) = computer_use_rank("anthropic", id, "")
                    {
                        let label = item
                            .get("display_name")
                            .and_then(|v| v.as_str())
                            .map(|s| s.to_string())
                            .unwrap_or_else(|| friendly_model_label(id));
                        raw_ids.push((rank, id.to_string(), label));
                    }
                }
            }
        }
        "qwen" => {
            let json = fetch_json_with_header(
                "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models",
                &format!("Authorization: Bearer {key}"),
            )?;
            if let Some(arr) = json.get("data").and_then(|v| v.as_array()) {
                for item in arr {
                    if let Some(id) = item.get("id").and_then(|v| v.as_str())
                        && let Some(rank) = computer_use_rank("qwen", id, "")
                    {
                        raw_ids.push((rank, id.to_string(), friendly_model_label(id)));
                    }
                }
            }
        }
        _ => return Err(format!("Unsupported provider: {provider_id}")),
    }

    raw_ids.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    raw_ids.dedup_by(|a, b| a.1 == b.1);
    raw_ids.truncate(8);

    Ok(raw_ids
        .into_iter()
        .map(|(_, id, label)| ProviderModelDto { id, label })
        .collect())
}

#[tauri::command]
pub async fn fetch_provider_models(provider_id: String) -> Result<Vec<ProviderModelDto>, String> {
    tauri::async_runtime::spawn_blocking(move || fetch_models_live(&provider_id))
        .await
        .map_err(|e| format!("model discovery interrupted: {e}"))?
}

#[tauri::command]
pub async fn test_provider_key(provider_id: String) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let models = fetch_models_live(&provider_id)?;
        if models.is_empty() {
            Ok("Key verified — connected to provider.".into())
        } else {
            Ok(format!(
                "Verified — {} models loaded (top: {}).",
                models.len(),
                models[0].label
            ))
        }
    })
    .await
    .map_err(|e| format!("test interrupted: {e}"))?
}

#[tauri::command]
pub fn list_audio_devices() -> AudioDevicesDto {
    audio::list_devices()
}

#[tauri::command]
pub fn list_target_apps() -> Vec<TargetAppDto> {
    #[cfg(windows)]
    {
        freefall_windows::win::list_target_apps()
            .into_iter()
            .map(|a| TargetAppDto {
                app: a.app,
                title: a.title,
                pid: a.pid,
            })
            .collect()
    }
    #[cfg(not(windows))]
    {
        vec![TargetAppDto {
            app: "FakeApp".into(),
            title: "Fake Window".into(),
            pid: 4242,
        }]
    }
}

#[tauri::command]
pub fn restart_brain(ctrl: SharedCtrl<'_>) -> Result<(), String> {
    ctrl.lock().unwrap().restart_brain()
}

#[tauri::command]
pub fn toggle_live_voice(app: AppHandle, ctrl: SharedCtrl<'_>) -> Result<bool, String> {
    let mut c = ctrl.lock().unwrap();
    let on = c.toggle_live_voice_checked()?;
    drop(c);
    if on {
        hotkeys::show_orb(&app);
    }
    Ok(on)
}

#[tauri::command]
pub fn start_ptt(app: AppHandle, ctrl: SharedCtrl<'_>) -> Result<(), String> {
    hotkeys::show_orb(&app);
    ctrl.lock().unwrap().start_ptt()
}

#[tauri::command]
pub fn end_ptt(ctrl: SharedCtrl<'_>) -> Result<(), String> {
    ctrl.lock().unwrap().end_ptt()
}

#[tauri::command]
pub fn send_text_task(ctrl: SharedCtrl<'_>, text: String) -> Result<(), String> {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Err("Enter a request first.".into());
    }
    ctrl.lock().unwrap().send_text(trimmed.to_string())
}

#[tauri::command]
pub fn reply_confirm(
    ctrl: SharedCtrl<'_>,
    confirm_id: String,
    approved: bool,
) -> Result<(), String> {
    ctrl.lock().unwrap().reply_confirm(confirm_id, approved)
}

#[tauri::command]
pub fn request_drive_consent(ctrl: SharedCtrl<'_>) {
    ctrl.lock().unwrap().request_drive_consent();
}

#[tauri::command]
pub fn accept_drive_consent(app: AppHandle, ctrl: SharedCtrl<'_>, accepted: bool) -> Result<(), String> {
    let mut c = ctrl.lock().unwrap();
    c.accept_drive_consent(accepted)?;
    if let Some(win) = app.get_webview_window("confirm") {
        let _ = win.hide();
    }
    Ok(())
}

#[tauri::command]
pub fn accept_disclosure(app: AppHandle, ctrl: SharedCtrl<'_>, accepted: bool) -> Result<(), String> {
    let mut c = ctrl.lock().unwrap();
    c.accept_disclosure(accepted)?;
    if let Some(win) = app.get_webview_window("confirm") {
        let _ = win.hide();
    }
    Ok(())
}

#[tauri::command]
pub fn stop_all(ctrl: SharedCtrl<'_>) -> Result<(), String> {
    ctrl.lock().unwrap().stop_all("Stopped from Flare UI")
}

#[tauri::command]
pub fn open_window(app: AppHandle, label: String) -> Result<(), String> {
    if label == "orb" {
        hotkeys::show_orb(&app);
        return Ok(());
    }
    if let Some(win) = app.get_webview_window(&label) {
        let _ = win.show();
        let _ = win.set_focus();
        Ok(())
    } else {
        Err(format!("unknown window: {label}"))
    }
}

#[tauri::command]
pub fn hide_window(app: AppHandle, label: String) {
    if let Some(win) = app.get_webview_window(&label) {
        let _ = win.hide();
    }
}

#[tauri::command]
pub fn quit_app(app: AppHandle, ctrl: SharedCtrl<'_>) {
    ctrl.lock().unwrap().shutdown();
    app.exit(0);
}

#[tauri::command]
pub fn list_history() -> Vec<TaskRecord> {
    store::load_history()
}

#[tauri::command]
pub fn clear_history(app: AppHandle, ctrl: SharedCtrl<'_>) -> Result<(), String> {
    store::clear_history()?;
    let snap = ctrl.lock().unwrap().refresh_recent();
    let _ = app.emit("freefall:snapshot", snap);
    Ok(())
}

#[tauri::command]
pub fn list_routines() -> Vec<RoutineRecord> {
    store::load_routines()
}

#[tauri::command]
pub fn save_routine(
    name: String,
    prompt: String,
    app: Option<String>,
) -> Result<Vec<RoutineRecord>, String> {
    store::save_routine(name, prompt, app)
}

#[tauri::command]
pub fn delete_routine(id: String) -> Result<Vec<RoutineRecord>, String> {
    store::delete_routine(&id)
}

#[tauri::command]
pub fn run_routine(ctrl: SharedCtrl<'_>, id: String) -> Result<(), String> {
    let routines = store::load_routines();
    let rt = routines
        .into_iter()
        .find(|r| r.id == id)
        .ok_or("Routine not found.")?;
    ctrl.lock().unwrap().send_text(rt.prompt)
}

#[tauri::command]
pub fn clear_overlay(app: AppHandle) {
    let _ = app.emit("freefall:ink-clear", ());
    if let Some(win) = app.get_webview_window("overlay") {
        let _ = win.hide();
    }
}

/// Tightly fit the floating `orb` window to its visible pill width while keeping
/// its horizontal center fixed so invisible transparent margins never intercept
/// clicks on adjacent browser tabs.
#[tauri::command]
pub fn resize_orb(app: AppHandle, width: f64, height: f64) {
    let Some(win) = app.get_webview_window("orb") else {
        return;
    };
    let clamped_w = width.clamp(132.0, 256.0).round();
    let clamped_h = height.clamp(94.0, 108.0).round();
    let scale = win.scale_factor().unwrap_or(1.0).max(0.5);
    let old_pos = win.outer_position().ok();
    let old_size = win.outer_size().ok();
    let new_w_px = (clamped_w * scale).round() as i32;
    let new_h_px = (clamped_h * scale).round() as i32;
    if let Some(sz) = old_size {
        if (sz.width as i32 - new_w_px).abs() <= 6 && (sz.height as i32 - new_h_px).abs() <= 4 {
            return;
        }
    }
    let _ = win.set_size(tauri::LogicalSize::new(clamped_w, clamped_h));
    if let (Some(pos), Some(sz)) = (old_pos, old_size) {
        let center_x = pos.x + (sz.width as i32) / 2;
        let next_x = center_x - new_w_px / 2;
        if (next_x - pos.x).abs() >= 3 {
            let _ = win.set_position(tauri::PhysicalPosition::new(next_x, pos.y));
        }
    }
}
