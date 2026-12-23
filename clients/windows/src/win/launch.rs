//! Fast native Windows launcher for `open "App"`, folders, and URLs.
//!
//! Order (fastest first, zero shell command injection):
//! 1. Safe URLs (`https://`, `http://`, `mailto:`) or existing folders/paths.
//! 2. Already-running window matching executable stem or title -> instant
//!    `SW_RESTORE` + `SetForegroundWindow` (~10 ms).
//! 3. Fast well-known Windows desktop & Store app aliases / protocol URIs
//!    (WhatsApp, Chrome, Edge, Notepad, Calculator, Settings, Spotify, VS Code,
//!    Explorer, Downloads/Desktop/Documents, etc. — ~40 ms).
//! 4. Start Menu `.lnk` shortcut scan (pure Rust, ~15 ms).
//! 5. Microsoft Store / UWP `Get-StartApps` fallback via env var (zero injection)
//!    launching `explorer.exe shell:AppsFolder\<AppID>`.

use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

use windows::Win32::Foundation::{LPARAM, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow};
use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
use windows::Win32::Media::Audio::{IMMDeviceEnumerator, MMDeviceEnumerator, eConsole, eRender};
use windows::Win32::System::Com::{CLSCTX_ALL, CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, TreeScope_Subtree, UIA_BoundingRectanglePropertyId, UIA_NamePropertyId,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VIRTUAL_KEY,
};
use windows::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, FindWindowW, GetForegroundWindow, GetWindowRect, GetWindowThreadProcessId, IsIconic, IsWindow,
    IsWindowVisible, IsZoomed, PostMessageW, SC_CLOSE, SC_MAXIMIZE, SC_MINIMIZE, SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE,
    SW_SHOWNORMAL, SetForegroundWindow, ShowWindow, WM_CLOSE, WM_SYSCOMMAND,
};
use windows::core::PCWSTR;

#[link(name = "shell32")]
unsafe extern "system" {
    fn ShellExecuteW(
        hwnd: isize,
        lp_operation: *const u16,
        lp_file: *const u16,
        lp_parameters: *const u16,
        lp_directory: *const u16,
        n_show_cmd: i32,
    ) -> isize;
}

use super::probe;
use crate::winlist;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn normalize(s: &str) -> String {
    s.trim()
        .to_ascii_lowercase()
        .trim_end_matches(".exe")
        .trim_end_matches(".lnk")
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect()
}

fn to_wide(s: &str) -> Vec<u16> {
    OsStr::new(s).encode_wide().chain(std::iter::once(0)).collect()
}

/// Native Win32 `ShellExecuteW("open", target)` — reliably opens URLs with query
/// strings (`https://www.google.com/search?q=...`), protocol URIs (`whatsapp:`),
/// and `.lnk` shortcuts in the user's default app without ever falling back to
/// File Explorer (`Documents`), and with zero shell command injection.
fn shell_open(arg: &str) -> Result<(), String> {
    let op = to_wide("open");
    let file = to_wide(arg);
    // SAFETY: NUL-terminated UTF-16 strings; ShellExecuteW returns > 32 on success.
    let rc = unsafe { ShellExecuteW(0, op.as_ptr(), file.as_ptr(), std::ptr::null(), std::ptr::null(), SW_SHOWNORMAL.0) };
    if rc > 32 {
        Ok(())
    } else {
        Err(format!("open: ShellExecuteW failed (code {rc})"))
    }
}

fn spawn_explorer(arg: &str) -> Result<(), String> {
    Command::new("explorer.exe")
        .arg(arg)
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("open: cannot launch via explorer: {e}"))
}

fn spawn_exe(program: impl AsRef<Path>) -> Result<(), String> {
    Command::new(program.as_ref())
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("open: cannot launch {}: {e}", program.as_ref().display()))
}

fn is_own_flare_process(pid: u32) -> bool {
    probe::image_path(pid).is_some_and(|p| {
        let low = p.to_ascii_lowercase();
        low.ends_with("freefall-desktop.exe") || low.ends_with("flare.exe")
    })
}

fn is_profile_or_picker_title(title: &str) -> bool {
    let low = title.trim().to_ascii_lowercase();
    low.contains("who's using")
        || low.contains("whos using")
        || low.contains("choose a profile")
        || low.contains("select a profile")
        || low.contains("select profile")
        || low.contains("pick a profile")
        || low.contains("profile picker")
        || low.contains("add profile")
}

pub fn title_suggests_unsaved(title: &str) -> bool {
    let trimmed = title.trim();
    if trimmed.is_empty() {
        return false;
    }
    if trimmed.starts_with('*') || trimmed.starts_with('•') || trimmed.starts_with('●') {
        return true;
    }
    if trimmed.ends_with(" *") || trimmed.ends_with(" •") || trimmed.ends_with(" ●") {
        return true;
    }
    let low = trimmed.to_ascii_lowercase();
    low.contains("unsaved") || low.contains("(modified)") || low.contains("[modified]")
}

/// Score a running window candidate for a natural-language window/app query.
/// Generalizes across any app/window: matches executable stem and/or window title
/// tokens, prefers non-minimized real app windows, and penalizes profile choosers
/// so Flare reuses an already-open Chrome/Edge/app window instead of a profile picker.
fn score_window_candidate(query: &str, stem: &str, title: &str, iconic: bool, is_foreground: bool) -> u16 {
    let q_norm = normalize(query);
    if q_norm.is_empty() {
        return 0;
    }
    let q_low = query.trim().to_ascii_lowercase();
    let stem_norm = normalize(stem);
    let title_low = title.to_ascii_lowercase();
    let title_norm = normalize(title);

    let mut score: u16 = 0;
    if !stem_norm.is_empty() && stem_norm == q_norm {
        score = score.max(300);
    } else if !title_norm.is_empty() && title_norm == q_norm {
        score = score.max(300);
    } else if !stem_norm.is_empty() && (stem_norm.contains(&q_norm) || q_norm.contains(&stem_norm)) {
        score = score.max(220);
    } else if !title_low.is_empty() && title_low.contains(&q_low) {
        score = score.max(180);
    }

    // Multi-word matching across stem + title (e.g. "Chrome Portfolio", "already open Chrome")
    let tokens: Vec<String> = q_low
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|w| {
            w.len() >= 2
                && !matches!(
                    *w,
                    "the" | "open" | "already" | "window" | "app" | "tab" | "existing" | "current" | "active"
                )
        })
        .map(str::to_string)
        .collect();
    if !tokens.is_empty() {
        let mut hits = 0u16;
        let mut title_hits = 0u16;
        for tok in &tokens {
            let in_stem = !stem_norm.is_empty() && stem_norm.contains(tok.as_str());
            let in_title = !title_low.is_empty() && title_low.contains(tok.as_str());
            if in_stem || in_title {
                hits += 1;
                if in_title {
                    title_hits += 1;
                }
            }
        }
        if hits > 0 {
            let ratio = (hits * 100) / (tokens.len() as u16);
            let multi = 120 + ratio + title_hits * 35;
            if hits == tokens.len() as u16 {
                score = score.max(multi + 80);
            } else if score > 0 {
                score += title_hits * 30;
            }
        }
    }

    if score == 0 {
        return 0;
    }
    if !title.trim().is_empty() {
        score += 20;
    }
    if !iconic {
        score += 15;
    }
    // When multiple windows of the same app are open (e.g. 2 browser windows),
    // strongly prefer the currently foreground window for actions like minimize/focus.
    if is_foreground {
        score += 45;
    }
    // Strongly prefer real app windows over profile pickers / chooser dialogs.
    if is_profile_or_picker_title(title) {
        score = score.saturating_sub(180).max(1);
    }
    score
}

fn find_running_window_hwnd(query: &str) -> Option<(isize, String)> {
    let q_norm = normalize(query);
    if q_norm.is_empty() {
        return None;
    }
    // SAFETY: plain read of foreground HWND.
    let fg_raw = unsafe { GetForegroundWindow() }.0 as isize;
    let mut best: Option<(u16, isize, String)> = None;

    for w in probe::raw_windows() {
        if !w.visible || w.cloaked || w.tool || winlist::is_shell_window(&w.class) {
            continue;
        }
        let (pid, _) = winlist::owner(&w);
        if pid == 0 || is_own_flare_process(pid) {
            continue;
        }
        let stem = probe::image_path(pid)
            .and_then(|p| {
                let file = p.rsplit(['\\', '/']).next()?.to_string();
                Some(
                    file.strip_suffix(".exe")
                        .or_else(|| file.strip_suffix(".EXE"))
                        .unwrap_or(&file)
                        .to_string(),
                )
            })
            .unwrap_or_default();
        let title = probe::title(w.hwnd);
        let score = score_window_candidate(query, &stem, &title, w.iconic, w.hwnd == fg_raw);

        if score > 0 && best.as_ref().is_none_or(|(s, _, _)| score > *s) {
            let label = if !title.trim().is_empty() { title } else { stem };
            best = Some((score, w.hwnd, label));
        }
    }

    best.map(|(_, hwnd, label)| (hwnd, label))
}

fn focus_running_window(query: &str) -> Option<String> {
    let (raw_hwnd, label) = find_running_window_hwnd(query)?;
    let hwnd = probe::hwnd(raw_hwnd);
    // SAFETY: valid top-level HWND returned by EnumWindows.
    unsafe {
        if IsIconic(hwnd).as_bool() {
            let _ = ShowWindow(hwnd, SW_RESTORE);
        }
        let fg = GetForegroundWindow();
        let fg_tid = if !fg.0.is_null() {
            GetWindowThreadProcessId(fg, None)
        } else {
            0
        };
        let cur_tid = GetCurrentThreadId();
        let attached = fg_tid != 0 && fg_tid != cur_tid && AttachThreadInput(cur_tid, fg_tid, true).as_bool();
        let _ = BringWindowToTop(hwnd);
        let _ = SetForegroundWindow(hwnd);
        if attached {
            let _ = AttachThreadInput(cur_tid, fg_tid, false);
        }
    }
    Some(label)
}

fn known_folder(key: &str) -> Option<PathBuf> {
    let home = std::env::var_os("USERPROFILE").map(PathBuf::from)?;
    let sub = match key {
        "downloads" => "Downloads",
        "desktop" => "Desktop",
        "documents" | "docs" => "Documents",
        "pictures" | "photos" => "Pictures",
        "music" => "Music",
        "videos" => "Videos",
        _ => return None,
    };
    let p = home.join(sub);
    p.is_dir().then_some(p)
}

/// Pure bounded level calculation for volume (0..100) and brightness (5..100).
/// Never unexpectedly mutes volume on an ordinary decrease unless already <= min,
/// and never blacks out display brightness below `min_val`.
fn compute_target_level(current: i32, action: &str, amount: i32, min_val: i32, max_val: i32) -> i32 {
    match action {
        "get" => current.clamp(min_val, max_val),
        "set" => amount.clamp(min_val, max_val),
        "increase" => (current + amount.max(1)).clamp(min_val, max_val),
        "decrease" => {
            let step = amount.max(1);
            let next = current - step;
            // Avoid unexpectedly muting volume all the way to 0 on an ordinary relative decrease
            // when current > 5 (floor at 2% unless explicitly set to 0 or already tiny).
            if min_val == 0 && current > 5 && next <= 0 {
                2
            } else {
                next.clamp(min_val, max_val)
            }
        }
        _ => current.clamp(min_val, max_val),
    }
}

/// Parse `__sys_volume__ <get|increase|decrease|set> [N]` or `__sys_brightness__ ...`.
fn parse_system_directive(raw: &str) -> Option<(&str, &str, i32)> {
    let (target, rest) = if let Some(r) = raw.strip_prefix("__sys_volume__") {
        ("volume", r.trim())
    } else if let Some(r) = raw.strip_prefix("__sys_brightness__") {
        ("brightness", r.trim())
    } else {
        return None;
    };
    let mut parts = rest.split_whitespace();
    let action = parts.next().unwrap_or("get");
    if !matches!(action, "get" | "increase" | "decrease" | "set") {
        return None;
    }
    let default_amt = if target == "volume" { 12 } else { 15 };
    let amt = parts
        .next()
        .and_then(|s| s.parse::<i32>().ok())
        .unwrap_or(default_amt);
    Some((target, action, amt))
}

/// Native Windows Core Audio (`IAudioEndpointVolume`) master volume read/adjust/verify
/// (~2ms, zero external processes, exact readback verification).
fn apply_volume_control(action: &str, amount: i32) -> Result<String, String> {
    // SAFETY: COM MTA is initialized by win::init; interfaces are valid COM objects.
    unsafe {
        let enumerator: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
            .map_err(|e| format!("volume: audio enumerator unavailable: {e}"))?;
        let device = enumerator
            .GetDefaultAudioEndpoint(eRender, eConsole)
            .map_err(|e| format!("volume: no default audio output device: {e}"))?;
        let endpoint: IAudioEndpointVolume = device
            .Activate(CLSCTX_ALL, None)
            .map_err(|e| format!("volume: endpoint volume interface unavailable: {e}"))?;

        let cur_scalar = endpoint
            .GetMasterVolumeLevelScalar()
            .map_err(|e| format!("volume: cannot read master volume: {e}"))?;
        let prev = (cur_scalar * 100.0).round() as i32;
        let muted = endpoint.GetMute().map(|b| b.as_bool()).unwrap_or(false);

        if action == "get" {
            return Ok(format!("volume: prev={prev} now={prev} delta=0 muted={muted}"));
        }

        let target = compute_target_level(prev, action, amount, 0, 100);
        if muted && (action == "increase" || (action == "set" && target > 0)) {
            let _ = endpoint.SetMute(false, std::ptr::null());
        }
        let target_scalar = (target as f32 / 100.0).clamp(0.0, 1.0);
        endpoint
            .SetMasterVolumeLevelScalar(target_scalar, std::ptr::null())
            .map_err(|e| format!("volume: failed to set master volume: {e}"))?;

        let verified_scalar = endpoint
            .GetMasterVolumeLevelScalar()
            .unwrap_or(target_scalar);
        let now = (verified_scalar * 100.0).round() as i32;
        let now_muted = endpoint.GetMute().map(|b| b.as_bool()).unwrap_or(false);
        let delta = now - prev;
        Ok(format!("volume: prev={prev} now={now} delta={delta:+} muted={now_muted}"))
    }
}

/// Encode a PowerShell script as UTF-16LE Base64 for `-EncodedCommand` so
/// Windows command-line quote stripping NEVER corrupts inline scripts.
fn encode_powershell_utf16le_b64(script: &str) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut bytes = Vec::with_capacity(script.len() * 2);
    for u in script.encode_utf16() {
        bytes.extend_from_slice(&u.to_le_bytes());
    }
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 0x3F) as usize] as char);
        out.push(TABLE[((n >> 12) & 0x3F) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((n >> 6) & 0x3F) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(n & 0x3F) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

/// Verified Windows display brightness adjustment via WMI (`WmiMonitorBrightness`).
/// Uses UTF-16LE `-EncodedCommand` (immune to Windows `-Command` quote stripping!),
/// reads current level, applies clamped adjustment (5..100 so screen never blacks out),
/// reads back resulting brightness, and distinguishes genuine `brightness_unavailable`
/// (display exposes no WMI brightness interface) from runtime execution errors.
fn apply_brightness_control(action: &str, amount: i32) -> Result<String, String> {
    let ps = r#"
$ErrorActionPreference = 'Stop'
try {
    $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | Select-Object -First 1
    $c = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $m -or -not $c) { Write-Output 'UNAVAILABLE'; exit 0 }
    $prev = [int]$m.CurrentBrightness
    $act = $env:FREEFALL_SYS_ACT
    $amt = [int]$env:FREEFALL_SYS_AMT
    if ($act -eq 'get') { Write-Output ('OK:' + $prev + ':' + $prev); exit 0 }
    elseif ($act -eq 'set') { $next = [Math]::Max(5, [Math]::Min(100, $amt)) }
    elseif ($act -eq 'increase') { $next = [Math]::Max(5, [Math]::Min(100, $prev + [Math]::Max(1, $amt))) }
    elseif ($act -eq 'decrease') { $next = [Math]::Max(5, [Math]::Min(100, $prev - [Math]::Max(1, $amt))) }
    else { $next = $prev }
    $c | Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{ Brightness = [byte]$next; Timeout = 1 } | Out-Null
    Start-Sleep -Milliseconds 100
    $m2 = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | Select-Object -First 1
    $now = if ($m2) { [int]$m2.CurrentBrightness } else { $next }
    Write-Output ('OK:' + $prev + ':' + $now)
} catch {
    Write-Output ('ERR:' + $_.Exception.Message)
}
"#;
    let encoded = encode_powershell_utf16le_b64(ps);
    let out = Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-EncodedCommand", &encoded])
        .env("FREEFALL_SYS_ACT", action)
        .env("FREEFALL_SYS_AMT", amount.to_string())
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("brightness: Windows query failed: {e}"))?;
    let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
    if stdout == "UNAVAILABLE" {
        return Err(
            "brightness_unavailable: this display does not expose a controllable Windows WMI brightness interface."
                .into(),
        );
    }
    if let Some(err_msg) = stdout.strip_prefix("ERR:") {
        return Err(format!("brightness_error: {}", err_msg.trim()));
    }
    if let Some(rest) = stdout.strip_prefix("OK:") {
        let mut parts = rest.split(':');
        let prev = parts.next().and_then(|s| s.parse::<i32>().ok()).unwrap_or(0);
        let now = parts.next().and_then(|s| s.parse::<i32>().ok()).unwrap_or(prev);
        let delta = now - prev;
        return Ok(format!("brightness: prev={prev} now={now} delta={delta:+}"));
    }
    Err(format!(
        "brightness_error: unexpected response (stdout='{stdout}', stderr='{stderr}')"
    ))
}

fn adjust_brightness(delta: i32) -> Result<String, String> {
    if delta >= 0 {
        apply_brightness_control("increase", delta)
    } else {
        apply_brightness_control("decrease", -delta)
    }
}

fn is_window_maximized_or_filling_workarea(hwnd: windows::Win32::Foundation::HWND) -> bool {
    // SAFETY: read-only window/monitor queries on a valid HWND.
    unsafe {
        if IsZoomed(hwnd).as_bool() {
            return true;
        }
        let mut wr = RECT::default();
        if GetWindowRect(hwnd, &mut wr).is_err() {
            return false;
        }
        let mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        if mon.is_invalid() {
            return false;
        }
        let mut mi = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(mon, &mut mi).as_bool() {
            return false;
        }
        let work_w = (mi.rcWork.right - mi.rcWork.left).max(1) as f64;
        let work_h = (mi.rcWork.bottom - mi.rcWork.top).max(1) as f64;
        let win_w = (wr.right - wr.left).max(0) as f64;
        let win_h = (wr.bottom - wr.top).max(0) as f64;
        (win_w / work_w) >= 0.90 && (win_h / work_h) >= 0.90
    }
}

fn bring_hwnd_foreground(hwnd: windows::Win32::Foundation::HWND) {
    // SAFETY: valid top-level HWND.
    unsafe {
        let fg = GetForegroundWindow();
        let fg_tid = if !fg.0.is_null() {
            GetWindowThreadProcessId(fg, None)
        } else {
            0
        };
        let cur_tid = GetCurrentThreadId();
        let attached = fg_tid != 0 && fg_tid != cur_tid && AttachThreadInput(cur_tid, fg_tid, true).as_bool();
        let _ = BringWindowToTop(hwnd);
        let _ = SetForegroundWindow(hwnd);
        if attached {
            let _ = AttachThreadInput(cur_tid, fg_tid, false);
        }
    }
}

fn poll_until(timeout: Duration, mut pred: impl FnMut() -> bool) -> bool {
    let start = Instant::now();
    loop {
        if pred() {
            return true;
        }
        if start.elapsed() >= timeout {
            return false;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
}

/// Generic Win32 window state control (`minimize` | `maximize` | `restore` | `close`)
/// with real OS postcondition verification (never assumes ShowWindow/PostMessage succeeded!).
/// Never alters Flare's own windows or shell desktop/taskbar.
fn apply_window_action(action: &str, target: Option<&str>) -> Result<String, String> {
    let target_trim = target.map(str::trim).filter(|s| !s.is_empty());
    let (raw_hwnd, label) = if let Some(q) = target_trim {
        find_running_window_hwnd(q).ok_or_else(|| format!("window: could not find open window \"{q}\""))?
    } else {
        // SAFETY: plain read of foreground HWND.
        let fg = unsafe { GetForegroundWindow() };
        if fg.0.is_null() {
            return Err("window: no active window".into());
        }
        let class = probe::class_name(fg);
        let (pid, _) = probe::owner_of(fg);
        if winlist::is_shell_window(&class) || is_own_flare_process(pid) {
            let fallback = probe::raw_windows().into_iter().find_map(|w| {
                if !w.visible || w.cloaked || w.iconic || w.tool || winlist::is_shell_window(&w.class) {
                    return None;
                }
                let (wpid, _) = winlist::owner(&w);
                if wpid == 0 || is_own_flare_process(wpid) {
                    return None;
                }
                let title = probe::title(w.hwnd);
                (!title.trim().is_empty()).then_some((w.hwnd, title))
            });
            fallback.ok_or_else(|| "window: no non-shell app window to control".to_string())?
        } else {
            let title = probe::title(fg.0 as isize);
            (fg.0 as isize, if title.is_empty() { "active window".into() } else { title })
        }
    };

    let hwnd = probe::hwnd(raw_hwnd);
    match action {
        "focus" => {
            unsafe {
                if IsIconic(hwnd).as_bool() {
                    let _ = ShowWindow(hwnd, SW_RESTORE);
                    std::thread::sleep(Duration::from_millis(35));
                }
            }
            bring_hwnd_foreground(hwnd);
            let focused = poll_until(Duration::from_millis(320), || unsafe {
                GetForegroundWindow() == hwnd
            });
            if !focused {
                return Err(format!("window: could not focus \"{label}\""));
            }
            let live_title = probe::title(raw_hwnd);
            let shown = if live_title.trim().is_empty() { label } else { live_title };
            Ok(format!("focused: {shown}"))
        }
        "minimize" => {
            // SAFETY: validated non-shell, non-Flare HWND.
            unsafe {
                let _ = ShowWindow(hwnd, SW_MINIMIZE);
            }
            let ok = poll_until(Duration::from_millis(320), || unsafe {
                IsIconic(hwnd).as_bool() || !IsWindowVisible(hwnd).as_bool()
            });
            if !ok {
                unsafe {
                    let _ = PostMessageW(Some(hwnd), WM_SYSCOMMAND, WPARAM(SC_MINIMIZE as usize), LPARAM(0));
                }
                let ok2 = poll_until(Duration::from_millis(320), || unsafe {
                    IsIconic(hwnd).as_bool() || !IsWindowVisible(hwnd).as_bool()
                });
                if !ok2 {
                    return Err(format!("window: minimize did not minimize \"{label}\""));
                }
            }
            Ok(format!("minimized: {label}"))
        }
        "maximize" => {
            unsafe {
                if IsIconic(hwnd).as_bool() {
                    let _ = ShowWindow(hwnd, SW_RESTORE);
                    std::thread::sleep(Duration::from_millis(40));
                }
            }
            bring_hwnd_foreground(hwnd);
            unsafe {
                let _ = ShowWindow(hwnd, SW_MAXIMIZE);
            }
            let ok = poll_until(Duration::from_millis(250), || {
                is_window_maximized_or_filling_workarea(hwnd)
            });
            if !ok {
                // UWP/WinUI3 (e.g. ApplicationFrameWindow) and custom-chrome Electron apps
                // often respond cleanly to WM_SYSCOMMAND(SC_MAXIMIZE) when ShowWindow is ignored.
                unsafe {
                    let _ = PostMessageW(Some(hwnd), WM_SYSCOMMAND, WPARAM(SC_MAXIMIZE as usize), LPARAM(0));
                }
                let ok2 = poll_until(Duration::from_millis(350), || {
                    is_window_maximized_or_filling_workarea(hwnd)
                });
                if !ok2 {
                    return Err(format!("window: maximize did not maximize \"{label}\""));
                }
            }
            Ok(format!("maximized: {label}"))
        }
        "restore" => {
            unsafe {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            bring_hwnd_foreground(hwnd);
            let ok = poll_until(Duration::from_millis(320), || unsafe {
                !IsIconic(hwnd).as_bool() && !IsZoomed(hwnd).as_bool()
            });
            if !ok {
                return Err(format!("window: restore did not restore \"{label}\""));
            }
            Ok(format!("restored: {label}"))
        }
        "close" => {
            // Cleanly request window close (handles Spotify, Discord, UWP, Win32, Electron).
            // Never declares success unless the window is actually destroyed or hidden!
            unsafe {
                let _ = PostMessageW(Some(hwnd), WM_CLOSE, WPARAM(0), LPARAM(0));
            }
            let closed = poll_until(Duration::from_millis(380), || unsafe {
                !IsWindow(Some(hwnd)).as_bool() || !IsWindowVisible(hwnd).as_bool()
            });
            if !closed {
                bring_hwnd_foreground(hwnd);
                unsafe {
                    let _ = PostMessageW(Some(hwnd), WM_SYSCOMMAND, WPARAM(SC_CLOSE as usize), LPARAM(0));
                }
                let closed2 = poll_until(Duration::from_millis(450), || unsafe {
                    !IsWindow(Some(hwnd)).as_bool() || !IsWindowVisible(hwnd).as_bool()
                });
                if !closed2 {
                    return Err(format!("window: close did not close \"{label}\""));
                }
            }
            Ok(format!("closed: {label}"))
        }
        _ => Err(format!("window: unsupported action \"{action}\"")),
    }
}

fn is_browser_process(pid: u32) -> bool {
    let Some(path) = probe::image_path(pid) else {
        return false;
    };
    let file = path.rsplit(['\\', '/']).next().unwrap_or(&path).to_ascii_lowercase();
    matches!(
        file.as_str(),
        "chrome.exe"
            | "msedge.exe"
            | "firefox.exe"
            | "brave.exe"
            | "opera.exe"
            | "vivaldi.exe"
            | "arc.exe"
            | "zen.exe"
            | "waterfox.exe"
    )
}

fn send_key_chord(vks: &[u16]) -> bool {
    let mut records: Vec<INPUT> = Vec::with_capacity(vks.len() * 2);
    for &vk in vks {
        records.push(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: 0,
                    dwFlags: KEYBD_EVENT_FLAGS(0),
                    time: 0,
                    dwExtraInfo: crate::keys::EXTRA_INFO,
                },
            },
        });
    }
    for &vk in vks.iter().rev() {
        records.push(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: 0,
                    dwFlags: KEYEVENTF_KEYUP,
                    time: 0,
                    dwExtraInfo: crate::keys::EXTRA_INFO,
                },
            },
        });
    }
    // SAFETY: valid array of INPUT structs.
    unsafe { SendInput(&records, std::mem::size_of::<INPUT>() as i32) as usize == records.len() }
}

/// Generic browser tab action (`new` | `close` | `next` | `previous` | `reopen`)
/// restricted strictly to verified browser foreground windows, with title-change
/// postcondition verification!
fn apply_tab_action(action: &str) -> Result<String, String> {
    // SAFETY: plain read of foreground HWND.
    let fg = unsafe { GetForegroundWindow() };
    if fg.0.is_null() {
        return Err("tab: no active browser window".into());
    }
    let (pid, _) = probe::owner_of(fg);
    if !is_browser_process(pid) {
        return Err("tab: foreground window is not a web browser; focus the browser first".into());
    }
    let before_title = probe::title(fg.0 as isize);
    const VK_CONTROL: u16 = 0x11;
    const VK_SHIFT: u16 = 0x10;
    const VK_TAB: u16 = 0x09;
    const VK_T: u16 = 0x54;
    const VK_W: u16 = 0x57;
    let chord: &[u16] = match action {
        "new" => &[VK_CONTROL, VK_T],
        "close" => &[VK_CONTROL, VK_W],
        "next" => &[VK_CONTROL, VK_TAB],
        "previous" => &[VK_CONTROL, VK_SHIFT, VK_TAB],
        "reopen" => &[VK_CONTROL, VK_SHIFT, VK_T],
        _ => return Err(format!("tab: unsupported action \"{action}\"")),
    };
    if !send_key_chord(chord) {
        return Err("tab: Windows blocked shortcut input".into());
    }
    let mut after_title = before_title.clone();
    let changed = poll_until(Duration::from_millis(550), || {
        // SAFETY: read-only window check.
        if !unsafe { IsWindow(Some(fg)).as_bool() && IsWindowVisible(fg).as_bool() } {
            after_title = "(window closed)".into();
            return true;
        }
        let now_title = probe::title(fg.0 as isize);
        if now_title != before_title {
            after_title = now_title;
            return true;
        }
        false
    });
    if !changed {
        return Ok(format!("tab {action}: title unchanged ({before_title})"));
    }
    Ok(format!("tab {action}: {after_title}"))
}

fn parse_window_directive(raw: &str) -> Option<(&str, Option<&str>)> {
    let (action, rest) = if let Some(r) = raw.strip_prefix("__win_focus__") {
        ("focus", r)
    } else if let Some(r) = raw.strip_prefix("__win_minimize__") {
        ("minimize", r)
    } else if let Some(r) = raw.strip_prefix("__win_maximize__") {
        ("maximize", r)
    } else if let Some(r) = raw.strip_prefix("__win_restore__") {
        ("restore", r)
    } else if let Some(r) = raw.strip_prefix("__win_close__") {
        ("close", r)
    } else {
        return None;
    };
    let target = rest.trim();
    Some((action, (!target.is_empty()).then_some(target)))
}

fn parse_tab_directive(raw: &str) -> Option<&str> {
    match raw {
        "__tab_new__" => Some("new"),
        "__tab_close__" => Some("close"),
        "__tab_next__" => Some("next"),
        "__tab_previous__" => Some("previous"),
        "__tab_reopen__" => Some("reopen"),
        _ => None,
    }
}

fn minimize_foreground() -> Result<String, String> {
    apply_window_action("minimize", None)
}

fn launch_known_alias(key: &str) -> Option<Result<String, String>> {
    if key == "minimize" || key == "minimizewindow" {
        return Some(minimize_foreground());
    }
    if key == "brightnessup" {
        return Some(adjust_brightness(15));
    }
    if key == "brightnessdown" {
        return Some(adjust_brightness(-15));
    }

    // Well-known Windows UWP protocol URIs & system tools (sub-50ms!).
    let uri = match key {
        "whatsapp" => Some(("whatsapp:", "WhatsApp")),
        "settings" | "windowssettings" | "systemsettings" => Some(("ms-settings:", "Settings")),
        "wifi" | "wifisettings" | "network" => Some(("ms-settings:network-wifi", "Wi-Fi Settings")),
        "bluetooth" | "bluetoothsettings" => Some(("ms-settings:bluetooth", "Bluetooth Settings")),
        "display" | "displaysettings" => Some(("ms-settings:display", "Display Settings")),
        "sound" | "soundsettings" | "audiosettings" => Some(("ms-settings:sound", "Sound Settings")),
        "battery" | "power" => Some(("ms-settings:powersleep", "Power & Battery")),
        "storage" => Some(("ms-settings:storagesense", "Storage")),
        "notifications" => Some(("ms-settings:notifications", "Notifications")),
        "spotify" => Some(("spotify:", "Spotify")),
        "store" | "microsoftstore" => Some(("ms-windows-store:", "Microsoft Store")),
        "camera" => Some(("microsoft.windows.camera:", "Camera")),
        "clock" | "alarms" => Some(("ms-clock:", "Clock")),
        "mail" | "outlook" => Some(("outlookmail:", "Mail")),
        "gmail" => Some(("https://mail.google.com", "Gmail")),
        "youtube" | "yt" => Some(("https://www.youtube.com", "YouTube")),
        "google" => Some(("https://www.google.com", "Google")),
        "chatgpt" => Some(("https://chatgpt.com", "ChatGPT")),
        "github" => Some(("https://github.com", "GitHub")),
        "calendar" => Some(("https://calendar.google.com", "Calendar")),
        "googledrive" => Some(("https://drive.google.com", "Google Drive")),
        "snippingtool" | "screenshot" => Some(("ms-screenclip:", "Snipping Tool")),
        "discord" => Some(("discord:", "Discord")),
        "telegram" => Some(("tg:", "Telegram")),
        _ => None,
    };
    if let Some((scheme, label)) = uri {
        return Some(shell_open(scheme).map(|()| label.to_string()));
    }

    let sys_exe = match key {
        "notepad" => Some(("notepad.exe", "Notepad")),
        "calculator" | "calc" => Some(("calc.exe", "Calculator")),
        "paint" | "mspaint" => Some(("mspaint.exe", "Paint")),
        "explorer" | "fileexplorer" | "files" => Some(("explorer.exe", "File Explorer")),
        "terminal" | "windowsterminal" => Some(("wt.exe", "Windows Terminal")),
        "powershell" => Some(("powershell.exe", "PowerShell")),
        "cmd" | "commandprompt" => Some(("cmd.exe", "Command Prompt")),
        "taskmanager" => Some(("taskmgr.exe", "Task Manager")),
        "wordpad" => Some(("wordpad.exe", "WordPad")),
        _ => None,
    };
    if let Some((exe, label)) = sys_exe {
        return Some(spawn_exe(exe).map(|()| label.to_string()));
    }

    // Common installed desktop app paths.
    let local = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let pf = std::env::var_os("ProgramFiles").map(PathBuf::from);
    let pf86 = std::env::var_os("ProgramFiles(x86)").map(PathBuf::from);

    let candidates: Vec<(PathBuf, &str)> = match key {
        "chrome" | "googlechrome" => [
            pf.as_ref().map(|p| p.join(r"Google\Chrome\Application\chrome.exe")),
            pf86.as_ref().map(|p| p.join(r"Google\Chrome\Application\chrome.exe")),
            local.as_ref().map(|p| p.join(r"Google\Chrome\Application\chrome.exe")),
        ]
        .into_iter()
        .flatten()
        .map(|p| (p, "Google Chrome"))
        .collect(),
        "edge" | "microsoftedge" | "msedge" => [
            pf86.as_ref().map(|p| p.join(r"Microsoft\Edge\Application\msedge.exe")),
            pf.as_ref().map(|p| p.join(r"Microsoft\Edge\Application\msedge.exe")),
        ]
        .into_iter()
        .flatten()
        .map(|p| (p, "Microsoft Edge"))
        .collect(),
        "vscode" | "code" | "visualstudiocode" => [
            local.as_ref().map(|p| p.join(r"Programs\Microsoft VS Code\Code.exe")),
            pf.as_ref().map(|p| p.join(r"Microsoft VS Code\Code.exe")),
        ]
        .into_iter()
        .flatten()
        .map(|p| (p, "Visual Studio Code"))
        .collect(),
        "brave" | "bravebrowser" => [
            pf.as_ref().map(|p| p.join(r"BraveSoftware\Brave-Browser\Application\brave.exe")),
            local.as_ref().map(|p| p.join(r"BraveSoftware\Brave-Browser\Application\brave.exe")),
        ]
        .into_iter()
        .flatten()
        .map(|p| (p, "Brave"))
        .collect(),
        "firefox" | "mozillafirefox" => [
            pf.as_ref().map(|p| p.join(r"Mozilla Firefox\firefox.exe")),
            pf86.as_ref().map(|p| p.join(r"Mozilla Firefox\firefox.exe")),
        ]
        .into_iter()
        .flatten()
        .map(|p| (p, "Firefox"))
        .collect(),
        _ => Vec::new(),
    };

    for (path, label) in candidates {
        if path.is_file() {
            return Some(spawn_exe(path).map(|()| label.to_string()));
        }
    }
    None
}

fn find_start_menu_shortcut(query_norm: &str) -> Option<PathBuf> {
    let mut roots = Vec::new();
    if let Some(appdata) = std::env::var_os("APPDATA") {
        roots.push(PathBuf::from(appdata).join(r"Microsoft\Windows\Start Menu\Programs"));
    }
    if let Some(pd) = std::env::var_os("ProgramData") {
        roots.push(PathBuf::from(pd).join(r"Microsoft\Windows\Start Menu\Programs"));
    }

    let mut partial: Option<PathBuf> = None;
    let mut stack: Vec<(PathBuf, u8)> = roots.into_iter().map(|r| (r, 0)).collect();
    while let Some((dir, depth)) = stack.pop() {
        if depth > 3 {
            continue;
        }
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push((path, depth + 1));
                continue;
            }
            if path
                .extension()
                .and_then(|e| e.to_str())
                .is_some_and(|e| e.eq_ignore_ascii_case("lnk"))
            {
                let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
                let sn = normalize(stem);
                if sn == query_norm {
                    return Some(path);
                }
                if partial.is_none() && !sn.is_empty() && sn.contains(query_norm) {
                    partial = Some(path);
                }
            }
        }
    }
    partial
}

fn launch_via_start_apps(name: &str) -> Result<String, String> {
    let out = Command::new("powershell.exe")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$q = $env:FREEFALL_OPEN_NAME; $app = Get-StartApps | Where-Object { $_.Name -like \"*$q*\" } | Sort-Object { $_.Name.Length } | Select-Object -First 1; if ($app) { Write-Output $app.AppID }",
        ])
        .env("FREEFALL_OPEN_NAME", name)
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("open: StartApps lookup failed: {e}"))?;

    let app_id = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if app_id.is_empty() {
        return Err(format!("open: could not find app \"{name}\""));
    }
    spawn_explorer(&format!("shell:AppsFolder\\{app_id}"))?;
    Ok(name.to_string())
}

/// 5-second duplicate-open cooldown so repeated LLM/Live tool calls (`open "YouTube"`)
/// never spawn 8 duplicate browser tabs in a row!
static LAST_OPEN: std::sync::Mutex<Option<(String, std::time::Instant)>> = std::sync::Mutex::new(None);

fn dedup_key(raw: &str) -> String {
    let low = raw.trim().to_ascii_lowercase();
    if low.contains("youtube.com") || low == "youtube" || low == "yt" {
        return "site:youtube".into();
    }
    if low.contains("mail.google.com") || low == "gmail" {
        return "site:gmail".into();
    }
    if low.contains("chatgpt.com") || low == "chatgpt" {
        return "site:chatgpt".into();
    }
    if low.contains("github.com") || low == "github" {
        return "site:github".into();
    }
    if low.contains("whatsapp") {
        return "app:whatsapp".into();
    }
    normalize(&low)
}

fn check_recent_open(key: &str) -> bool {
    if let Ok(mut guard) = LAST_OPEN.lock() {
        if let Some((prev, at)) = guard.as_ref()
            && prev == key
            && at.elapsed() < std::time::Duration::from_secs(5)
        {
            return true;
        }
        *guard = Some((key.to_string(), std::time::Instant::now()));
    }
    false
}

fn score_taskbar_label(query: &str, label: &str) -> u8 {
    let q = normalize(query);
    let n = normalize(label);
    if q.len() < 2 || n.is_empty() {
        return 0;
    }
    if n == q {
        return 3;
    }
    // Word-boundary match (e.g. "WhatsApp - 1 running window" starts with "whatsapp")
    let q_low = query.trim().to_ascii_lowercase();
    let l_low = label.trim().to_ascii_lowercase();
    if l_low.starts_with(&q_low)
        && l_low
            .as_bytes()
            .get(q_low.len())
            .is_none_or(|b| !b.is_ascii_alphanumeric())
    {
        return 2;
    }
    if n.contains(&q) {
        return 1;
    }
    0
}

/// Fast (~12ms) lookup of a pinned or running app icon on the Windows Taskbar
/// (`Shell_TrayWnd`) so Flare's Ghost Cursor visibly glides down and clicks the
/// Taskbar icon just like Skydive when opening WhatsApp, Chrome, VS Code, etc.
fn find_taskbar_icon_center(query: &str) -> Option<(f64, f64)> {
    let q_norm = normalize(query);
    if q_norm.len() < 2 {
        return None;
    }
    let class = to_wide("Shell_TrayWnd");
    // SAFETY: NUL-terminated UTF-16 class name.
    let tray = unsafe { FindWindowW(PCWSTR(class.as_ptr()), PCWSTR::null()) }.ok()?;
    if tray.0.is_null() {
        return None;
    }
    // SAFETY: COM MTA is initialized by win::init.
    unsafe {
        let uia: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).ok()?;
        let cache = uia.CreateCacheRequest().ok()?;
        let _ = cache.AddProperty(UIA_NamePropertyId);
        let _ = cache.AddProperty(UIA_BoundingRectanglePropertyId);
        cache.SetTreeScope(TreeScope_Subtree).ok()?;
        cache.SetTreeFilter(&uia.ControlViewCondition().ok()?).ok()?;
        let root = uia.ElementFromHandleBuildCache(tray, &cache).ok()?;

        let mut stack = vec![root];
        let mut visited = 0usize;
        let mut best: Option<(u8, (f64, f64))> = None;
        while let Some(el) = stack.pop() {
            visited += 1;
            if visited > 140 {
                break;
            }
            if let Ok(name) = el.CachedName() {
                let s = score_taskbar_label(query, &name.to_string());
                if s > 0
                    && best.as_ref().is_none_or(|(bs, _)| s > *bs)
                    && let Ok(r) = el.CachedBoundingRectangle()
                {
                    let w = r.right - r.left;
                    let h = r.bottom - r.top;
                    if w >= 16 && h >= 16 && w <= 260 && h <= 120 {
                        best = Some((s, ((r.left + r.right) as f64 * 0.5, (r.top + r.bottom) as f64 * 0.5)));
                        if s == 3 {
                            break;
                        }
                    }
                }
            }
            if let Ok(children) = el.GetCachedChildren() {
                let len = children.Length().unwrap_or(0).min(48);
                for i in 0..len {
                    if let Ok(c) = children.GetElement(i) {
                        stack.push(c);
                    }
                }
            }
        }
        best.map(|(_, pt)| pt)
    }
}

fn glide_to_taskbar_if_visible(query: &str) {
    if let Some((tx, ty)) = find_taskbar_icon_center(query) {
        super::input::glide_ghost_visual(tx, ty, true);
    }
}

/// Open or bring to front an app, folder, or safe URL on Windows.
pub fn open_target(raw_name: &str) -> Result<String, String> {
    let name = raw_name.trim().trim_matches('"').trim();
    if name.is_empty() || name.chars().any(|c| c.is_control()) {
        return Err("bad_command: invalid open target".into());
    }

    // 0. Generic OS window, browser tab, and system volume/brightness directives —
    //    verified postconditions, never subject to 5s open dedup!
    if let Some((target, action, amount)) = parse_system_directive(name) {
        return match target {
            "volume" => apply_volume_control(action, amount),
            "brightness" => apply_brightness_control(action, amount),
            _ => Err(format!("system: unsupported target \"{target}\"")),
        };
    }
    if let Some((action, target)) = parse_window_directive(name) {
        return apply_window_action(action, target);
    }
    if let Some(tab_act) = parse_tab_directive(name) {
        return apply_tab_action(tab_act);
    }

    let dkey = dedup_key(name);

    // If a known site/app is already the visible title of an open window, bring it
    // straight to the front instead of spawning duplicate browser tabs!
    let focus_hint = match dkey.as_str() {
        "site:youtube" => Some("YouTube"),
        "site:gmail" => Some("Gmail"),
        "site:chatgpt" => Some("ChatGPT"),
        "site:github" => Some("GitHub"),
        "app:whatsapp" => Some("WhatsApp"),
        _ => None,
    };
    if let Some(hint) = focus_hint
        && let Some(focused) = {
            glide_to_taskbar_if_visible(hint);
            focus_running_window(hint)
        }
    {
        let _ = check_recent_open(&dkey);
        return Ok(focused);
    }

    // 1. Safe URLs (`https://`, `http://`, `mailto:`) via native ShellExecuteW
    //    (deduplicated for 5s so repeated model tool calls never spawn duplicate tabs).
    let low = name.to_ascii_lowercase();
    if low.starts_with("https://") || low.starts_with("http://") || low.starts_with("mailto:") {
        if check_recent_open(&dkey) {
            return Ok(name.to_string());
        }
        shell_open(name)?;
        return Ok(name.to_string());
    }

    // 2. Existing local folder path (or `~/...`).
    if let Some(rest) = name.strip_prefix("~/").or_else(|| name.strip_prefix("~\\"))
        && let Some(home) = std::env::var_os("USERPROFILE")
    {
        let p = PathBuf::from(home).join(rest);
        if p.exists() {
            if check_recent_open(&dkey) {
                return Ok(name.to_string());
            }
            spawn_explorer(&p.to_string_lossy())?;
            return Ok(name.to_string());
        }
    } else if Path::new(name).exists() {
        if check_recent_open(&dkey) {
            return Ok(name.to_string());
        }
        spawn_explorer(name)?;
        return Ok(name.to_string());
    }

    let key = normalize(name);
    if let Some(folder) = known_folder(&key) {
        if check_recent_open(&dkey) {
            return Ok(name.to_string());
        }
        spawn_explorer(&folder.to_string_lossy())?;
        return Ok(name.to_string());
    }

    // 3. Instant bring-to-front if the app already has a real window open (~10 ms!),
    //    reusing the open window instead of spawning a new instance/profile chooser
    //    (never blocked by spawn dedup so follow-up corrections refocus immediately).
    if let Some(focused) = {
        glide_to_taskbar_if_visible(name);
        focus_running_window(name)
    } {
        return Ok(format!("focused: {focused}"));
    }

    if check_recent_open(&dkey) {
        return Ok(name.to_string());
    }

    // 4. Fast well-known Windows desktop & Store app aliases (~40 ms!).
    if let Some(res) = launch_known_alias(&key) {
        return res;
    }

    // 5. Fast Start Menu `.lnk` shortcut match (~15 ms pure Rust!).
    if let Some(lnk) = find_start_menu_shortcut(&key) {
        shell_open(&lnk.to_string_lossy())?;
        return Ok(name.to_string());
    }

    // 6. Universal UWP / Microsoft Store app lookup (`Get-StartApps`).
    launch_via_start_apps(name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_generic_window_directives() {
        assert_eq!(parse_window_directive("__win_focus__ Chrome"), Some(("focus", Some("Chrome"))));
        assert_eq!(parse_window_directive("__win_minimize__"), Some(("minimize", None)));
        assert_eq!(
            parse_window_directive("__win_minimize__ WhatsApp"),
            Some(("minimize", Some("WhatsApp")))
        );
        assert_eq!(parse_window_directive("__win_maximize__"), Some(("maximize", None)));
        assert_eq!(parse_window_directive("__win_restore__ Chrome"), Some(("restore", Some("Chrome"))));
        assert_eq!(parse_window_directive("__win_close__ Spotify"), Some(("close", Some("Spotify"))));
        assert_eq!(parse_window_directive("__win_unknown__"), None);
        assert_eq!(parse_window_directive("https://example.com"), None);

        assert_eq!(parse_tab_directive("__tab_new__"), Some("new"));
        assert_eq!(parse_tab_directive("__tab_close__"), Some("close"));
        assert_eq!(parse_tab_directive("__tab_next__"), Some("next"));
        assert_eq!(parse_tab_directive("__tab_previous__"), Some("previous"));
        assert_eq!(parse_tab_directive("__tab_reopen__"), Some("reopen"));
        assert_eq!(parse_tab_directive("__tab_bad__"), None);

        assert_eq!(parse_system_directive("__sys_volume__ increase 12"), Some(("volume", "increase", 12)));
        assert_eq!(parse_system_directive("__sys_volume__ decrease 5"), Some(("volume", "decrease", 5)));
        assert_eq!(parse_system_directive("__sys_volume__ set 60"), Some(("volume", "set", 60)));
        assert_eq!(parse_system_directive("__sys_volume__ get"), Some(("volume", "get", 12)));
        assert_eq!(parse_system_directive("__sys_brightness__ decrease 15"), Some(("brightness", "decrease", 15)));
        assert_eq!(parse_system_directive("__sys_brightness__ bad"), None);

        // Bounded level computation: never unexpectedly mutes volume or blacks out display
        assert_eq!(compute_target_level(40, "increase", 12, 0, 100), 52);
        assert_eq!(compute_target_level(40, "decrease", 5, 0, 100), 35);
        assert_eq!(compute_target_level(10, "decrease", 15, 0, 100), 2);
        assert_eq!(compute_target_level(40, "set", 0, 0, 100), 0);
        assert_eq!(compute_target_level(95, "increase", 15, 0, 100), 100);
        assert_eq!(compute_target_level(12, "decrease", 20, 5, 100), 5);
    }

    #[test]
    fn window_scoring_reuses_real_open_window_over_profile_chooser_and_detects_unsaved() {
        let real_chrome = score_window_candidate("Chrome", "chrome", "Portfolio - Google Chrome", false, false);
        let profile_picker = score_window_candidate("Chrome", "chrome", "Who's using Chrome?", false, false);
        assert!(
            real_chrome > profile_picker,
            "real open Chrome window ({real_chrome}) must outrank profile chooser ({profile_picker})"
        );

        let fg_chrome = score_window_candidate("Chrome", "chrome", "Video - Google Chrome", false, true);
        let bg_chrome = score_window_candidate("Chrome", "chrome", "Docs - Google Chrome", false, false);
        assert!(fg_chrome > bg_chrome, "foreground Chrome window must outrank background Chrome window");

        let portfolio = score_window_candidate(
            "the already open Chrome Portfolio window",
            "chrome",
            "Portfolio Review - Google Chrome",
            false,
            false,
        );
        let other_chrome = score_window_candidate(
            "the already open Chrome Portfolio window",
            "chrome",
            "Weather - Google Chrome",
            false,
            false,
        );
        assert!(portfolio > other_chrome, "title-matched window ({portfolio}) must beat generic window ({other_chrome})");

        let active = score_window_candidate("Code", "Code", "agent.py - Visual Studio Code", false, false);
        let minimized = score_window_candidate("Code", "Code", "agent.py - Visual Studio Code", true, false);
        assert!(active > minimized);

        assert!(title_suggests_unsaved("*Untitled - Notepad"));
        assert!(title_suggests_unsaved("● notes.md - Visual Studio Code"));
        assert!(title_suggests_unsaved("Quarterly Plan (Modified)"));
        assert!(!title_suggests_unsaved("YouTube - Google Chrome"));
        assert!(!title_suggests_unsaved("New Tab - Google Chrome"));

        // Taskbar label scoring prefers exact/word-boundary app matches over unrelated neighbors.
        assert_eq!(score_taskbar_label("WhatsApp", "WhatsApp"), 3);
        assert_eq!(score_taskbar_label("WhatsApp", "WhatsApp - 1 running window"), 2);
        assert_eq!(score_taskbar_label("WhatsApp", "Visual Studio Code"), 0);
        assert!(score_taskbar_label("WhatsApp", "WhatsApp") > score_taskbar_label("WhatsApp", "My WhatsApp Backup"));
    }

    #[test]
    fn encodes_powershell_utf16le_base64_without_quote_corruption() {
        // "Write-Output 'OK'" in UTF-16LE base64
        let enc = encode_powershell_utf16le_b64("OK");
        assert_eq!(enc, "TwBLAA==");
        let enc2 = encode_powershell_utf16le_b64("A");
        assert_eq!(enc2, "QQA=");
        let enc3 = encode_powershell_utf16le_b64("abc");
        assert_eq!(enc3, "YQBiAGMA");
    }

    #[test]
    #[ignore = "mutates and restores real Windows display brightness on local laptop"]
    fn live_brightness_read_decrease_and_restore() {
        let before = open_target("__sys_brightness__ get").expect("WMI brightness get must succeed on this laptop");
        println!("LIVE_BRIGHTNESS_BEFORE: {before}");
        let orig: i32 = before
            .split_whitespace()
            .find_map(|tok| tok.strip_prefix("now=").and_then(|v| v.parse().ok()))
            .expect("must parse now=<N>");
        let action = if orig >= 20 { "decrease" } else { "increase" };
        let changed = open_target(&format!("__sys_brightness__ {action} 10"))
            .expect("WMI brightness change must succeed");
        println!("LIVE_BRIGHTNESS_CHANGED: {changed}");
        let mid: i32 = changed
            .split_whitespace()
            .find_map(|tok| tok.strip_prefix("now=").and_then(|v| v.parse().ok()))
            .expect("must parse mid now=<N>");
        assert_ne!(mid, orig, "real display brightness must actually change");

        let restored = open_target(&format!("__sys_brightness__ set {orig}"))
            .expect("WMI brightness restore must succeed");
        println!("LIVE_BRIGHTNESS_RESTORED: {restored}");
        let end: i32 = restored
            .split_whitespace()
            .find_map(|tok| tok.strip_prefix("now=").and_then(|v| v.parse().ok()))
            .expect("must parse restored now=<N>");
        assert_eq!(end, orig, "real display brightness must restore to original value");
    }
}
