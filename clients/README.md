# Flare Rust Workspace (Windows)

This workspace builds the native Windows components of **Flare**:

- `windows-app/src-tauri` — Tauri v2 desktop shell (Launcher, Settings, Drop Buddy, History, Confirm, Overlay, WASAPI audio, global shortcuts, Windows Credential Manager).
- `windows` — Win32 screen capture, Windows UI Automation (UIA), `SendInput` keyboard/mouse/60 Hz smooth scroll, user takeover monitor, and app/OS launcher.
- `core` — Loopback WebSocket session client, privacy framing, and confirmation policy.
- `protocol` — Shared wire protocol definitions.
- `brain/` — Rust safety gate, line parser, and Python-compatibility regex engine.

## Build & Test

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
cargo test --manifest-path clients\Cargo.toml
```
