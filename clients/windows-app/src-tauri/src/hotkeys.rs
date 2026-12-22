//! Global shortcut registration (`Alt+Space` for Live Voice + Orb, customizable Push-to-Talk).
//!
//! `Esc×2` and user takeover continue to live in `freefall_windows::win::monitor`
//! low-level hooks so emergency stop always fires regardless of window focus.

use std::sync::{Arc, Mutex};

use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

use crate::AppController;
use crate::state::AppSettings;

pub fn register_shortcuts(app: &AppHandle, settings: &AppSettings) -> Result<(), String> {
    let gs = app.global_shortcut();
    let _ = gs.unregister_all();

    let live_str = settings.live_hotkey.trim().to_string();
    let ptt_str = settings.ptt_hotkey.trim().to_string();

    if !live_str.is_empty()
        && let Ok(sc) = live_str.parse::<Shortcut>()
    {
        let app_clone = app.clone();
        gs.on_shortcut(sc, move |_, _, event| {
            if event.state == ShortcutState::Pressed {
                toggle_live_and_orb(&app_clone);
            }
        })
        .map_err(|e| format!("cannot register live shortcut '{live_str}': {e}"))?;
    }

    if !ptt_str.is_empty()
        && ptt_str != live_str
        && let Ok(sc) = ptt_str.parse::<Shortcut>()
    {
        let app_clone = app.clone();
        gs.on_shortcut(sc, move |_, _, event| match event.state {
            ShortcutState::Pressed => start_ptt_from_hotkey(&app_clone),
            ShortcutState::Released => end_ptt_from_hotkey(&app_clone),
        })
        .map_err(|e| format!("cannot register push-to-talk shortcut '{ptt_str}': {e}"))?;
    }

    Ok(())
}

pub fn show_orb(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("orb") {
        // Position compact Drop Buddy + status pill cleanly at top-center of the primary monitor
        // using its tight actual window width so transparent margins never block adjacent tabs.
        if let Ok(Some(monitor)) = win.primary_monitor() {
            let size = monitor.size();
            let scale = monitor.scale_factor();
            let w_px = win
                .outer_size()
                .map(|s| s.width as i32)
                .unwrap_or_else(|_| (156.0 * scale).round() as i32);
            let x = (size.width as i32 - w_px) / 2;
            let y = (8.0 * scale).round() as i32;
            let _ = win.set_position(tauri::PhysicalPosition::new(x, y));
        }
        let _ = win.show();
    }
}

pub fn toggle_live_and_orb(app: &AppHandle) {
    let ctrl = app.state::<Arc<Mutex<AppController>>>();
    let live_now = {
        let mut c = ctrl.lock().unwrap();
        c.toggle_live_voice()
    };
    show_orb(app);
    let _ = app.emit("freefall:live-toggled", live_now);
}

fn start_ptt_from_hotkey(app: &AppHandle) {
    let ctrl = app.state::<Arc<Mutex<AppController>>>();
    show_orb(app);
    if let Ok(mut c) = ctrl.lock() {
        let _ = c.start_ptt();
    }
}

fn end_ptt_from_hotkey(app: &AppHandle) {
    let ctrl = app.state::<Arc<Mutex<AppController>>>();
    if let Ok(mut c) = ctrl.lock() {
        let _ = c.end_ptt();
    }
}
