# Contributing to Flare for Windows

Thank you for your interest in contributing to **Flare**!

## Development Setup (Windows 10/11)

1. Install **Python 3.11+**, **Node.js 20+**, and **Rust 1.85+** (MSVC toolchain).
2. Set up the local Python environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -e ".[dev]"
   ```
3. Run tests before opening a pull request:
   ```powershell
   $env:CARGO_TARGET_DIR = "C:\ft"
   cargo test --manifest-path clients\Cargo.toml
   .\.venv\Scripts\pytest.exe
   cd clients\windows-app; npm run build
   ```

## Guidelines

- Keep all platform code clean and native to Windows 10/11 (Win32 / UIA / WASAPI / Tauri v2).
- Never store API keys in plaintext files or pass secrets through command-line arguments.
- Preserve hard safety invariants: deny rules, password-field exclusion, HMAC owner-token auth, and `Esc × 2` emergency stop.
- Verify UI changes in both **Dark Mode** and **Light Mode** across DPI scales.
