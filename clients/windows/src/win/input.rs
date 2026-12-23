//! Input. Background mode: window messages posted to the bound target only
//! (the window under the point, or the target's focused window), checked
//! against the target's pid and start time; the pointer never moves.
//! Drive mode: foreground-window pointer messages and tagged keyboard records,
//! refused while the user holds a modifier (keys the agent holds aside), kept
//! on the target's window in Private mode; what the agent holds is tracked
//! and released (`keys::drive`, `Input::release_all`).


use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use windows::Win32::Foundation::{CloseHandle, HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::ScreenToClient;
use windows::Win32::Security::{GetTokenInformation, TOKEN_ELEVATION, TOKEN_QUERY, TokenElevation};
use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, GetKeyboardLayout, HKL, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBD_EVENT_FLAGS,
    KEYBDINPUT, MAPVK_VK_TO_VSC, MOUSE_EVENT_FLAGS, MOUSEINPUT, MapVirtualKeyW, SendInput, VIRTUAL_KEY, VkKeyScanExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GUITHREADINFO, GetCursorPos, GetForegroundWindow, GetGUIThreadInfo, GetSystemMetrics, GetWindowThreadProcessId,
    PostMessageW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, WindowFromPoint,
};

use super::{monitor, probe};
use crate::background::{self, Msg};
use crate::keys::{self, EXTRA_INFO, Record};
use crate::winlist;

/// Live observer callback for Flare's independent Skydive-style Ghost Cursor overlay.
/// Receives physical screen coordinates `(x, y)` and whether a click is landing right now.
pub type PointerObserver = Box<dyn Fn(i32, i32, bool) + Send + Sync>;

static AI_POINTER_OBSERVER: Mutex<Option<PointerObserver>> = Mutex::new(None);
/// Persistent screen-pixel location of Flare's own Ghost Cursor so consecutive
/// actions glide fluidly from where Flare last pointed (never snapping to center).
static GHOST_POS: Mutex<Option<(f64, f64)>> = Mutex::new(None);
/// Glide speed multiplier stored as fixed-point thousandths (1000 = 1.0x Default,
/// 650 = Slow, 1650 = Fast / Skydive Fastest).
static CURSOR_SPEED_MILLIS: AtomicU64 = AtomicU64::new(1000);

pub fn set_cursor_speed(multiplier: f64) {
    let clamped = multiplier.clamp(0.4, 2.5);
    CURSOR_SPEED_MILLIS.store((clamped * 1000.0).round() as u64, Ordering::Relaxed);
}

fn cursor_speed() -> f64 {
    (CURSOR_SPEED_MILLIS.load(Ordering::Relaxed) as f64 / 1000.0).clamp(0.4, 2.5)
}

/// RAII guard ensuring the user's physical Windows cursor is ALWAYS restored to its
/// saved `(x, y)` after an atomic hardware click/scroll, even if an error occurs mid-batch.
struct CursorRestoreGuard {
    saved: Option<POINT>,
    screen: keys::VirtualScreen,
    moved: bool,
    wait_before_restore: bool,
    armed: bool,
}

impl Drop for CursorRestoreGuard {
    fn drop(&mut self) {
        if self.armed
            && self.moved
            && let Some(pt) = self.saved
        {
            if self.wait_before_restore {
                // Allow a full compositor frame (~12ms) for Electron/WinUI3/Quick Settings
                // to process MouseUp at the target before restoring the physical cursor.
                std::thread::sleep(Duration::from_millis(12));
            }
            if let Ok(restore) = mouse_move_record(pt.x as f64, pt.y as f64, self.screen) {
                let _ = send(&[restore]);
            }
        }
    }
}

pub fn set_ai_pointer_observer(cb: Option<PointerObserver>) {
    if let Ok(mut guard) = AI_POINTER_OBSERVER.lock() {
        *guard = cb;
    }
    if let Ok(mut pos) = GHOST_POS.lock() {
        *pos = None;
    }
}

fn notify_ai_pointer(x: i32, y: i32, clicking: bool) {
    if let Ok(guard) = AI_POINTER_OBSERVER.lock()
        && let Some(cb) = guard.as_ref()
    {
        cb(x, y, clicking);
    }
}

/// Visually glide Flare's Ghost Cursor to `(tx, ty)` (e.g. a Taskbar app icon
/// when opening/switching apps) without moving the user's physical mouse.
pub(crate) fn glide_ghost_visual(tx: f64, ty: f64, will_click: bool) {
    let _ = glide_ghost_to(tx, ty, will_click);
}

/// Smoothly glide Flare's independent Ghost Cursor overlay from its last position
/// to `(tx, ty)` at ~110 Hz without moving the user's physical Windows mouse.
/// Stops immediately if the user moves their physical mouse or presses a key.
fn glide_ghost_to(tx: f64, ty: f64, will_click: bool) -> Result<(), String> {
    let has_observer = AI_POINTER_OBSERVER
        .lock()
        .map(|g| g.is_some())
        .unwrap_or(false);

    let (sx, sy) = {
        let mut guard = GHOST_POS.lock().unwrap_or_else(|e| e.into_inner());
        let start = guard.unwrap_or_else(|| {
            // First appearance: emerge smoothly from slightly above-center (near Drop Buddy).
            // SAFETY: GetSystemMetrics is a plain read.
            let (vx, vy, vw, vh) = unsafe {
                (
                    GetSystemMetrics(SM_XVIRTUALSCREEN) as f64,
                    GetSystemMetrics(SM_YVIRTUALSCREEN) as f64,
                    GetSystemMetrics(SM_CXVIRTUALSCREEN).max(1) as f64,
                    GetSystemMetrics(SM_CYVIRTUALSCREEN).max(1) as f64,
                )
            };
            (vx + vw * 0.5, vy + (vh * 0.12).min(120.0))
        });
        *guard = Some((tx, ty));
        start
    };

    if !has_observer {
        // Headless CLI / tests without overlay: no need to sleep for visual frames.
        return Ok(());
    }

    let dist = (tx - sx).hypot(ty - sy);
    let speed = cursor_speed();
    let steps: usize = if dist < 10.0 {
        1
    } else {
        // Skydive-crisp responsiveness: Fast (~25-45ms), Default (~50-85ms), Slow (~100-155ms).
        ((5.0 + dist.sqrt() * 0.22) / speed).round().clamp(4.0, 18.0) as usize
    };
    let step_ms = (6.0 / speed).round().clamp(3.0, 11.0) as u64;
    let base_user = monitor::pointer_epoch();

    // Subtle human-like quadratic Bezier arc (like Skydive's organic cursor path
    // instead of a rigid straight line), proportional to distance and capped at 28px.
    let dx = tx - sx;
    let dy = ty - sy;
    let arc = (dist * 0.07).min(28.0);
    let (cx, cy) = if dist > 20.0 {
        // Perpendicular control point slightly curved toward screen center.
        let nx = -dy / dist;
        let ny = dx / dist;
        (sx + dx * 0.5 + nx * arc, sy + dy * 0.5 + ny * arc)
    } else {
        (sx + dx * 0.5, sy + dy * 0.5)
    };

    for i in 1..=steps {
        if base_user != u64::MAX && monitor::pointer_epoch() != base_user {
            return Err("interrupted: user took over the mouse".into());
        }
        let t = (i as f64) / (steps as f64);
        // Smooth cubic ease-out landing (1 - (1 - t)^3) along the Bezier curve.
        let inv = 1.0 - t;
        let u = 1.0 - inv * inv * inv;
        let inv_u = 1.0 - u;
        let px = inv_u * inv_u * sx + 2.0 * inv_u * u * cx + u * u * tx;
        let py = inv_u * inv_u * sy + 2.0 * inv_u * u * cy + u * u * ty;
        notify_ai_pointer(px.round() as i32, py.round() as i32, false);
        if i < steps {
            std::thread::sleep(Duration::from_millis(step_ms));
        }
    }
    if will_click {
        notify_ai_pointer(tx.round() as i32, ty.round() as i32, true);
    }
    Ok(())
}

fn mouse_move_record(x: f64, y: f64, screen: keys::VirtualScreen) -> Result<Record, String> {
    let ax = keys::absolute(x, screen[0], screen[2])?;
    let ay = keys::absolute(y, screen[1], screen[3])?;
    Ok(Record::Mouse {
        dx: ax,
        dy: ay,
        data: 0,
        flags: keys::MOUSEEVENTF_MOVE | keys::MOUSEEVENTF_ABSOLUTE | keys::MOUSEEVENTF_VIRTUALDESK,
    })
}

fn button_flags(button: Button, down: bool) -> u32 {
    match (button, down) {
        (Button::Left, true) => 0x0002,   // MOUSEEVENTF_LEFTDOWN
        (Button::Left, false) => 0x0004,  // MOUSEEVENTF_LEFTUP
        (Button::Right, true) => 0x0008,  // MOUSEEVENTF_RIGHTDOWN
        (Button::Right, false) => 0x0010, // MOUSEEVENTF_RIGHTUP
        (Button::Middle, true) => 0x0020, // MOUSEEVENTF_MIDDLEDOWN
        (Button::Middle, false) => 0x0040,// MOUSEEVENTF_MIDDLEUP
    }
}

/// Read-only check: returns true when `pid` runs with elevated (Administrator)
/// privileges while Flare itself is non-elevated (UIPI will silently drop SendInput).
/// Never attempts to bypass OS security — only allows honest limitation reporting.
fn is_process_elevated(pid: u32) -> Option<bool> {
    if pid == 0 {
        return None;
    }
    // SAFETY: read-only process/token query with immediate CloseHandle cleanup.
    unsafe {
        let proc_h = if pid == std::process::id() {
            GetCurrentProcess()
        } else {
            OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?
        };
        let mut token = windows::Win32::Foundation::HANDLE::default();
        let opened = OpenProcessToken(proc_h, TOKEN_QUERY, &mut token).is_ok();
        if pid != std::process::id() {
            let _ = CloseHandle(proc_h);
        }
        if !opened {
            // Access denied on a higher-privilege/protected process usually means elevated/PPL.
            return Some(true);
        }
        let mut elev = TOKEN_ELEVATION::default();
        let mut ret_len = 0u32;
        let ok = GetTokenInformation(
            token,
            TokenElevation,
            Some((&mut elev as *mut TOKEN_ELEVATION).cast()),
            std::mem::size_of::<TOKEN_ELEVATION>() as u32,
            &mut ret_len,
        )
        .is_ok();
        let _ = CloseHandle(token);
        ok.then_some(elev.TokenIsElevated != 0)
    }
}

fn is_point_protected_uipi(x: f64, y: f64) -> bool {
    let self_elevated = is_process_elevated(std::process::id()).unwrap_or(false);
    if self_elevated {
        return false;
    }
    let pt = POINT {
        x: x.round() as i32,
        y: y.round() as i32,
    };
    // SAFETY: plain read of window under screen point.
    let hwnd = unsafe { WindowFromPoint(pt) };
    if hwnd.0.is_null() {
        return false;
    }
    let mut pid = 0u32;
    unsafe {
        let _ = GetWindowThreadProcessId(hwnd, Some(&mut pid));
    }
    if pid == 0 || pid == std::process::id() {
        return false;
    }
    is_process_elevated(pid).unwrap_or(false)
}

/// Pure policy check: explicit pointer-only moves (e.g. parking the cursor aside
/// during video playback) MUST NOT snap the physical cursor back to its old position.
pub fn should_restore_cursor(events: &[PlannedEvent], held: &Held) -> bool {
    if held.names().iter().any(|n| n.starts_with("mouse")) {
        return false;
    }
    let has_pointer_action = events.iter().any(|e| {
        matches!(
            e,
            PlannedEvent::MouseDown { .. } | PlannedEvent::MouseUp { .. } | PlannedEvent::Scroll { .. }
        )
    });
    has_pointer_action
}

/// Execute pointer events in Drive mode via Flare's independent Ghost Cursor +
/// atomic `SendInput` (move -> click/scroll/drag -> instant restore to the user's
/// physical cursor position, EXCEPT for pure pointer moves where the user explicitly
/// asked to move/park the cursor aside).
///
/// Why this works everywhere (Chrome, Edge, YouTube, WhatsApp, Electron, Taskbar,
/// Start Menu, games) while keeping the user's own mouse cursor in place:
/// - Visually, ONLY Flare's Ghost Cursor glides across the screen.
/// - Hardware-wise, `SendInput` delivers genuine OS input (unlike `PostMessageW`
///   which Chromium/Electron/UWP silently drop), then restores the user's physical
///   cursor to its exact saved `(x, y)` after clicks/scrolls — tagged with `EXTRA_INFO`
///   so our own input monitor ignores it.
fn execute_ghost_pointer(
    events: &[PlannedEvent],
    screen: keys::VirtualScreen,
    held: &mut Held,
) -> Result<&'static str, String> {
    let has_click = events
        .iter()
        .any(|e| matches!(e, PlannedEvent::MouseDown { .. }));
    let first_move = events.iter().find_map(|e| match e {
        PlannedEvent::MouseMove { x, y } => Some((*x, *y)),
        _ => None,
    });

    // Read-only UIPI check before clicking: if the target belongs to an elevated
    // Windows dialog (e.g. UAC/Admin installer), report the limitation honestly
    // instead of gliding there and pretending a silently dropped click succeeded.
    if has_click
        && let Some((tx, ty)) = first_move
        && is_point_protected_uipi(tx, ty)
    {
        return Err(
            "protected_uipi_window: this Windows dialog runs with administrator privileges that Flare cannot click."
                .into(),
        );
    }

    // 1. Visually glide Flare's Ghost Cursor to the target BEFORE clicking.
    if let Some((tx, ty)) = first_move {
        glide_ghost_to(tx, ty, has_click)?;
    }

    // 2. Save the user's physical cursor position in a fail-safe RAII guard so it
    // is restored after clicks/scrolls — but NEVER restored after an explicit pure
    // `move` (e.g. parking the cursor aside while watching a video)!
    let mut saved = POINT::default();
    // SAFETY: GetCursorPos reads current physical cursor coordinates.
    let saved_opt = unsafe { GetCursorPos(&mut saved) }.ok().map(|_| saved);
    let restore_after = should_restore_cursor(events, held);
    let mut restore_guard = CursorRestoreGuard {
        saved: saved_opt,
        screen,
        moved: false,
        wait_before_restore: has_click,
        armed: restore_after,
    };

    let mut cur_x = first_move.map(|(x, _)| x).unwrap_or(saved.x as f64);
    let mut cur_y = first_move.map(|(_, y)| y).unwrap_or(saved.y as f64);
    let mut click_count = 0usize;

    for ev in events {
        match *ev {
            PlannedEvent::MouseMove { x, y } => {
                // If this is a subsequent move inside a drag, glide the Ghost Cursor live too!
                if restore_guard.moved && (x - cur_x).hypot(y - cur_y) >= 8.0 {
                    let steps = 10usize;
                    for i in 1..=steps {
                        let t = (i as f64) / (steps as f64);
                        let px = cur_x + (x - cur_x) * t;
                        let py = cur_y + (y - cur_y) * t;
                        let rec = mouse_move_record(px, py, screen)?;
                        send(&[rec]);
                        notify_ai_pointer(px.round() as i32, py.round() as i32, false);
                        if let Ok(mut g) = GHOST_POS.lock() {
                            *g = Some((px, py));
                        }
                        std::thread::sleep(Duration::from_millis(8));
                    }
                    // Brief endpoint settle (~12ms) so WinUI3 Paint & web canvases
                    // commit the final drag coordinate before MouseUp lands.
                    std::thread::sleep(Duration::from_millis(12));
                } else {
                    let rec = mouse_move_record(x, y, screen)?;
                    if send(&[rec]) == 0 {
                        return Err("input: Windows blocked mouse move".into());
                    }
                    // Hover settle (~12ms) so Chromium/Electron/WinUI3/Quick Settings
                    // reliably update pointer hit-testing before MouseDown lands.
                    if has_click {
                        std::thread::sleep(Duration::from_millis(12));
                    }
                }
                cur_x = x;
                cur_y = y;
                restore_guard.moved = true;
                held.apply(ev);
            }
            PlannedEvent::MouseDown { button } => {
                if click_count > 0 {
                    // Brief inter-click gap for double/triple clicks.
                    std::thread::sleep(Duration::from_millis(24));
                }
                let rec = Record::Mouse {
                    dx: 0,
                    dy: 0,
                    data: 0,
                    flags: button_flags(button, true),
                };
                if send(&[rec]) == 0 {
                    return Err("input: Windows blocked mouse down".into());
                }
                held.apply(ev);
                // Reliable hardware press dwell (~18ms > 1 60Hz frame) so WinUI3/WhatsApp/
                // Electron/Quick Settings never drop fast clicks as hover-only motion!
                std::thread::sleep(Duration::from_millis(18));
            }
            PlannedEvent::MouseUp { button } => {
                let rec = Record::Mouse {
                    dx: 0,
                    dy: 0,
                    data: 0,
                    flags: button_flags(button, false),
                };
                if send(&[rec]) == 0 {
                    return Err("input: Windows blocked mouse up".into());
                }
                held.apply(ev);
                click_count += 1;
            }
            PlannedEvent::Scroll { dx, dy } => {
                // `dx`/`dy` are in wheel lines (3 lines = 1 Windows detent of 120 units).
                // Use `keys::wheel_units` (40 units/line) instead of multiplying by 120
                // so a single scroll step moves a natural human distance rather than 3×!
                let wy = i32::from(keys::wheel_units(dy).unwrap_or(0));
                let wx = i32::from(keys::wheel_units(dx).unwrap_or(0));
                let mut recs = Vec::new();
                if wy != 0 {
                    recs.push(Record::Mouse {
                        dx: 0,
                        dy: 0,
                        data: wy,
                        flags: keys::MOUSEEVENTF_WHEEL,
                    });
                }
                if wx != 0 {
                    recs.push(Record::Mouse {
                        dx: 0,
                        dy: 0,
                        data: wx,
                        flags: keys::MOUSEEVENTF_HWHEEL,
                    });
                }
                if !recs.is_empty() && send(&recs) == 0 {
                    return Err("input: Windows blocked scroll".into());
                }
            }
            PlannedEvent::Sleep { ms } => {
                std::thread::sleep(Duration::from_millis(ms));
            }
            _ => {}
        }
    }

    // 3. Only skip cursor restore if a mouse button is intentionally still held down.
    if held.names().iter().any(|n| n.starts_with("mouse")) {
        restore_guard.armed = false;
    }
    drop(restore_guard);

    Ok("hid-events")
}

/// Holds what the agent holds down in drive mode, so the modifier guard
/// skips it and `release_all` lets go of it.
#[derive(Default)]
pub struct WinInput {
    held: Held,
    /// The layout the keys in `held` went down with (public #1561).
    held_layout: keys::HeldLayout<HKL>,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("input: {what}: {e}")
}

/// The window is the bound instance's (same pid, same start time).
fn owned_by(h: HWND, target: TargetBinding) -> bool {
    !h.0.is_null() && probe::pid_of(h) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
}

/// The target's control that takes keys: the thread's focus window; when
/// that is null (the app is in the background, so Windows reports no
/// focus), the caret's window, then the thread's active window, then the
/// topmost window. Each candidate must belong to the target.
fn focus_window(target: TargetBinding) -> Result<HWND, String> {
    let windows = probe::windows();
    let top = winlist::paint_order(&windows, target)
        .last()
        .map(|(h, _)| probe::hwnd(*h))
        .ok_or("off_target_window")?;
    // A Store app's input thread is its CoreWindow's, not the frame host's.
    let top = probe::hwnd(probe::owner_of(top).1);
    // SAFETY: plain queries on a window of the target.
    unsafe {
        let thread = GetWindowThreadProcessId(top, None);
        let mut gui = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        let candidates = if GetGUIThreadInfo(thread, &mut gui).is_ok() {
            [gui.hwndFocus, gui.hwndCaret, gui.hwndActive].map(|h| h.0 as isize)
        } else {
            [0; 3]
        };
        let h = probe::hwnd(winlist::first_window(&candidates, top.0 as isize));
        if !owned_by(h, target) {
            return Err("off_target_window".into());
        }
        Ok(h)
    }
}

fn post(h: HWND, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    // SAFETY: PostMessageW copies the values; the window was checked to be the target's.
    unsafe { PostMessageW(Some(h), msg, WPARAM(wparam), LPARAM(lparam)) }.map_err(err("post"))
}

fn background(events: &[PlannedEvent], target: TargetBinding) -> Result<&'static str, String> {
    let msgs = background::messages(events)?;
    let mut focus: Option<HWND> = None;
    for m in msgs {
        match m {
            Msg::Mouse { msg, x, y, wparam } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: plain queries; the result is checked before use.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) {
                    return Err("off_target_window".into());
                }
                let mut client = screen;
                // SAFETY: valid window and out pointer.
                unsafe {
                    let _ = ScreenToClient(h, &mut client);
                }
                post(h, msg, wparam, background::point_lparam(client.x, client.y))?;
            }
            Msg::Wheel { msg, x, y, delta } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: as above.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) {
                    return Err("off_target_window".into());
                }
                post(
                    h,
                    msg,
                    ((delta as u16) as usize) << 16,
                    background::point_lparam(screen.x, screen.y),
                )?;
            }
            Msg::Key { msg, vk } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                // SAFETY: a pure mapping call.
                let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) };
                let extended = keys::EXTENDED_VKS.contains(&vk);
                post(h, msg, vk as usize, background::key_lparam(msg, scan, extended))?;
            }
            Msg::Char { unit } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                post(h, background::WM_CHAR, unit as usize, 1)?;
            }
            Msg::Sleep { ms } => std::thread::sleep(Duration::from_millis(ms)),
        }
    }
    Ok("pid-events")
}

fn input(r: &Record) -> Option<INPUT> {
    Some(match *r {
        Record::Mouse { dx, dy, data, flags } => INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data as u32,
                    dwFlags: MOUSE_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Key { vk, scan, flags } => INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: scan,
                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Sleep { .. } => return None,
    })
}

/// One SendInput call; returns how many records Windows accepted.
fn send(records: &[Record]) -> usize {
    let inputs: Vec<INPUT> = records.iter().filter_map(input).collect();
    if inputs.is_empty() {
        return records.len();
    }
    // SAFETY: a slice of fully initialized INPUT records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) as usize }
}

/// The virtual screen and the foreground thread's keyboard layout.
fn screen_and_layout() -> (keys::VirtualScreen, HKL) {
    // SAFETY: system metrics and the foreground thread's layout are plain reads.
    unsafe {
        let screen = [
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        ];
        let thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        (screen, GetKeyboardLayout(thread))
    }
}

fn layout_fn(layout: HKL) -> impl Fn(char) -> Option<i16> {
    move |c| {
        let mut units = [0u16; 2];
        // SAFETY: VkKeyScanExW is a pure lookup in the layout.
        (c.encode_utf16(&mut units).len() == 1).then(|| unsafe { VkKeyScanExW(units[0], layout) })
    }
}

impl WinInput {
    fn drive(&mut self, events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<&'static str, String> {
        // SAFETY: GetAsyncKeyState only reads key state.
        keys::modifier_guard(
            &|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0,
            &keys::held_vks(&self.held),
        )?;
        if let Some(target) = target {
            // Private mode: the pointer and the keys stay on the bound app,
            // as in background mode. Checked before anything is sent.
            let mut cursor = POINT::default();
            // SAFETY: plain reads; results are checked before use.
            let (cursor, front) = unsafe {
                let _ = GetCursorPos(&mut cursor);
                (cursor, GetForegroundWindow())
            };
            let on_target = |x: f64, y: f64| {
                // SAFETY: a plain query; the window is checked against the target.
                owned_by(
                    unsafe {
                        WindowFromPoint(POINT {
                            x: x.floor() as i32,
                            y: y.floor() as i32,
                        })
                    },
                    target,
                )
            };
            keys::require_on_target(
                events,
                (cursor.x as f64, cursor.y as f64),
                &on_target,
                owned_by(front, target),
            )?;
        }
        let (screen, front_layout) = screen_and_layout();
        let has_pointer = events.iter().any(|e| {
            matches!(
                e,
                PlannedEvent::MouseMove { .. }
                    | PlannedEvent::MouseDown { .. }
                    | PlannedEvent::MouseUp { .. }
                    | PlannedEvent::Scroll { .. }
            )
        });
        let has_keys = events.iter().any(|e| {
            matches!(
                e,
                PlannedEvent::KeyDown { .. } | PlannedEvent::KeyUp { .. } | PlannedEvent::Unicode { .. }
            )
        });
        if has_pointer && !has_keys {
            return execute_ghost_pointer(events, screen, &mut self.held);
        }
        let layout = self.held_layout.for_batch(front_layout);
        // Checked again before each typed character after the first (#939
        // review): Esc, a takeover, a held modifier or another window in
        // front stops the line within one pause.
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // SAFETY: a plain read.
        let front = || unsafe { GetForegroundWindow() }.0 as isize;
        let on_target = |w: isize| target.is_none_or(|t| owned_by(HWND(w as *mut _), t));
        let mut watch = keys::TypingWatch::new(&user_input, &modifiers, &front, &on_target);
        let driven = keys::drive(
            events,
            screen,
            &layout_fn(layout),
            &mut self.held,
            &mut send,
            &mut |ms| std::thread::sleep(Duration::from_millis(ms)),
            &mut |ms, held| {
                std::thread::sleep(Duration::from_millis(ms));
                watch.check(held)
            },
        );
        self.held_layout.after_batch(&self.held, layout);
        driven?;
        Ok("hid-events")
    }
}

impl Input for WinInput {
    fn name(&self) -> &'static str {
        "win32"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => background(events, target.ok_or("no_target_app")?),
            Mode::Drive => self.drive(events, target),
            Mode::DryRun | Mode::Guide => Err("bad_command: nothing is posted in this mode".into()),
        }
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::release_records)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::let_go_records)
    }

    fn open(&mut self, name: &str) -> Result<String, String> {
        super::launch::open_target(name)
    }
}

type Records = fn(&Held, keys::VirtualScreen, &dyn Fn(char) -> Option<i16>) -> Vec<keys::Record>;

impl WinInput {
    fn release_with(&mut self, records_for: Records) -> Result<Vec<String>, String> {
        if self.held.is_empty() {
            return Ok(Vec::new());
        }
        let names = self.held.names();
        let (screen, front_layout) = screen_and_layout();
        let layout = self.held_layout.for_release(front_layout);
        let records = records_for(&self.held, screen, &layout_fn(layout));
        // Forget them either way: retrying a blocked release would only repeat.
        self.held.clear();
        if send(&records) < records.len() {
            return Err(format!("input: Windows blocked releasing {}", names.join(", ")));
        }
        Ok(names)
    }
}

fn foreground_at(point: POINT) -> Result<TargetBinding, String> {
    use windows::Win32::UI::WindowsAndMessaging::{GetAncestor, GA_ROOT};
    // SAFETY: read-only window queries. Reject occluded or unrelated targets.
    let (window, front) = unsafe { (WindowFromPoint(point), GetForegroundWindow()) };
    if window.0.is_null() || front.0.is_null() || unsafe { GetAncestor(window, GA_ROOT) } != front {
        return Err("off_target_window".into());
    }
    let pid = probe::pid_of(window);
    let start_time = probe::start_time(pid).ok_or("unknown target process")?;
    Ok(TargetBinding { pid, start_time })
}

pub fn scroll_wheel_smooth(delta: i32) -> bool {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::Graphics::Gdi::ClientToScreen;
    use windows::Win32::UI::WindowsAndMessaging::GetClientRect;
    let mut rect = RECT::default();
    // SAFETY: only query bounds and map coordinates for the foreground client.
    let front = unsafe { GetForegroundWindow() };
    if unsafe { GetClientRect(front, &mut rect) }.is_err() { return false; }
    let mut point = POINT { x: rect.right / 2, y: rect.bottom / 2 };
    if !unsafe { ClientToScreen(front, &mut point) }.as_bool() { return false; }
    let Ok(binding) = foreground_at(point) else { return false; };
    // SAFETY: read-only lookup at the virtual wheel target.
    let window = unsafe { WindowFromPoint(point) };
    owned_by(window, binding) && post(window, background::WM_MOUSEWHEEL,
        ((delta as u16) as usize) << 16, background::point_lparam(point.x, point.y)).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pure_pointer_move_does_not_snap_cursor_back_while_click_and_scroll_do() {
        let held = Held::default();
        let pure_move = vec![PlannedEvent::MouseMove { x: 40.0, y: 300.0 }];
        assert!(
            !should_restore_cursor(&pure_move, &held),
            "explicit pointer move / cursor park must leave physical cursor at destination"
        );

        let click = vec![
            PlannedEvent::MouseMove { x: 400.0, y: 300.0 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Left },
        ];
        assert!(should_restore_cursor(&click, &held), "clicks should still restore user's physical cursor");

        let scroll = vec![
            PlannedEvent::MouseMove { x: 400.0, y: 300.0 },
            PlannedEvent::Scroll { dx: 0, dy: -3 },
        ];
        assert!(should_restore_cursor(&scroll, &held), "scrolls should still restore user's physical cursor");
    }
}
