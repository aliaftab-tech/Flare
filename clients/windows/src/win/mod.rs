//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod ax;
pub mod capture;
pub mod input;
pub mod jpeg;
pub mod launch;
pub mod monitor;
pub mod probe;

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};

use crate::winlist;

/// Once per process, on the thread that runs the session: per-monitor DPI
/// awareness (every coordinate is a physical pixel) and a COM apartment.
pub fn init() -> Result<(), String> {
    // SAFETY: process-wide settings, called before any window or COM object.
    unsafe {
        // Fails when already set (by a manifest): fine either way.
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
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

/// Post a tagged mouse wheel tick for 60 Hz continuous smooth scrolling.
/// Tagged with `EXTRA_INFO` so our own user-input hook ignores it while any
/// real user mouse move or keypress still stops scrolling immediately.
pub fn scroll_wheel_smooth(delta: i32) {
    input::scroll_wheel_smooth(delta);
}

/// Monotonic count of real user mouse/keyboard input events (ignores Flare's own SendInput).
pub fn user_input_count() -> u64 {
    monitor::user_input_count()
}

/// Register a live callback invoked on every AI mouse glide step (`(x, y, clicking)` in physical pixels).
pub fn set_ai_pointer_observer(cb: Option<Box<dyn Fn(i32, i32, bool) + Send + Sync>>) {
    input::set_ai_pointer_observer(cb);
}
