//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod ax;
pub mod capture;
pub mod input;
pub mod jpeg;
pub mod launch;
pub mod monitor;
pub mod ocr;
pub mod probe;

use std::sync::Once;

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoIncrementMTAUsage, CoInitializeEx};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};

use crate::winlist;

static MTA_KEEPALIVE: Once = Once::new();

/// Once per process, on the thread that runs the session: per-monitor DPI
/// awareness (every coordinate is a physical pixel) and a COM apartment.
/// Also pins the process MTA with `CoIncrementMTAUsage` so cached WinRT
/// activation factories never dangle when a session or test thread exits.
pub fn init() -> Result<(), String> {
    // SAFETY: process-wide settings, called before any window or COM object.
    unsafe {
        // Fails when already set (by a manifest): fine either way.
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        MTA_KEEPALIVE.call_once(|| {
            let _ = CoIncrementMTAUsage();
        });
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        if hr.is_err() {
            return Err(format!("COM: {}", windows::core::Error::from(hr)));
        }
    }
    Ok(())
}

/// The app instance for `--private NAME`: the process of the topmost visible
/// window whose executable is NAME.exe (a Store app's through its frame).
/// When none matches, the error lists the windows that were considered.
pub fn find_target(name: &str) -> Result<TargetBinding, String> {
    winlist::find_target_in(
        &probe::raw_windows(),
        name,
        &probe::memo_start_time(),
        &probe::image_path,
        &probe::title,
    )
}

/// A running desktop app that can be selected for Private mode.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TargetAppInfo {
    /// Executable stem without `.exe` (e.g., `"Notepad"`).
    pub app: String,
    /// Window title shown to the user.
    pub title: String,
    /// Owning process ID.
    pub pid: u32,
}

/// Visible, non-cloaked, non-shell applications eligible for Private mode.
pub fn list_target_apps() -> Vec<TargetAppInfo> {
    let mut seen = std::collections::HashSet::new();
    let mut out = Vec::new();
    for w in probe::raw_windows() {
        if !w.visible || w.cloaked || w.iconic || w.tool || winlist::is_shell_window(&w.class) {
            continue;
        }
        let (pid, _) = winlist::owner(&w);
        if pid == 0 || !seen.insert(pid) {
            continue;
        }
        let Some(path) = probe::image_path(pid) else {
            continue;
        };
        let file = path.rsplit(['\\', '/']).next().unwrap_or(&path);
        let stem = file
            .strip_suffix(".exe")
            .or_else(|| file.strip_suffix(".EXE"))
            .unwrap_or(file);
        if stem.is_empty()
            || stem.eq_ignore_ascii_case("WindowsTerminal")
            || stem.eq_ignore_ascii_case("ApplicationFrameHost")
        {
            continue;
        }
        let title = probe::title(w.hwnd);
        if title.trim().is_empty() {
            continue;
        }
        out.push(TargetAppInfo {
            app: stem.to_string(),
            title,
            pid,
        });
    }
    out
}

/// Capture, UI Automation, input and the process probe. `target` is the
/// bound instance in Private mode; None for full screen.
pub fn backends(target: Option<TargetBinding>, background: bool) -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCapture::new(target)?),
        ax: Box::new(ax::WinAx::new(background)?),
        input: Box::new(input::WinInput::default()),
        probe: Box::new(probe::WinProbe),
    })
}

/// Send a wheel message to the foreground client without moving the system pointer.
pub fn scroll_wheel_smooth(delta: i32) -> bool {
    input::scroll_wheel_smooth(delta)
}

/// Register a live observer for Flare's independent Skydive-style Ghost Cursor.
pub fn set_ai_pointer_observer(cb: Option<input::PointerObserver>) {
    input::set_ai_pointer_observer(cb);
}

/// Configure Flare's Ghost Cursor glide speed multiplier (`0.65` Slow, `1.0` Default, `1.65` Fast).
pub fn set_cursor_speed(multiplier: f64) {
    input::set_cursor_speed(multiplier);
}

/// Map a user-facing cursor speed preset (`"slow" | "default" | "fast"`) to its multiplier.
pub fn cursor_speed_multiplier(preset: &str) -> f64 {
    match preset.trim().to_ascii_lowercase().as_str() {
        "slow" => 0.65,
        "fast" | "fastest" => 1.65,
        _ => 1.0,
    }
}

/// Monotonic count of real user mouse/keyboard input events (ignores Flare's own SendInput).
pub fn user_input_count() -> u64 {
    monitor::pointer_epoch()
}
