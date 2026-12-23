<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flare-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/flare-logo-light.png">
    <img src="assets/flare-logo-light.png" alt="Flare logo — orange flame-droplet mascot and Flare wordmark" width="320">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/aliaftab-tech/Flare/actions/workflows/ci.yml"><img src="https://github.com/aliaftab-tech/Flare/actions/workflows/ci.yml/badge.svg" alt="Flare Windows CI build status"></a>
  <a href="https://github.com/aliaftab-tech/Flare/actions/workflows/stability.yml"><img src="https://github.com/aliaftab-tech/Flare/actions/workflows/stability.yml/badge.svg" alt="Flare stability test status"></a>
  <a href="https://github.com/aliaftab-tech/Flare/releases/latest"><img src="https://img.shields.io/github/v/release/aliaftab-tech/Flare?color=FF705C&label=release" alt="Latest GitHub Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D4?logo=windows" alt="Windows 10 and 11 64-bit">
</p>

<p align="center">
  <b>Open-source voice and screen AI desktop agent for Windows 10 &amp; 11.</b><br>
  Bring your own API key (Google Gemini, OpenAI, Anthropic, Groq, NVIDIA NIM, OpenRouter, Qwen) or run locally with Ollama.
</p>

<p align="center">
  <img src="assets/flare-launcher-dark.png" alt="Flare floating command palette on Windows showing the borderless text input, voice waveform, execution mode selector, and Drop Buddy toggle." width="680">
</p>

**Flare** is a free, MIT-licensed Windows desktop AI assistant built by **Ali Aftab** ([@aliaftab-tech](https://github.com/aliaftab-tech)) using **Rust**, **Tauri v2**, native **Win32 / WinRT APIs**, and a local **Python** brain. It lets you control your Windows PC by voice or text using generic screen-capture, mouse, keyboard, and window tools — driven by vision-capable AI models rather than per-app hardcoded scripts.

> **Cost & BYOK Notice:** Flare itself is **100% free and open source (MIT)**. There is no Flare subscription or fee. To use cloud AI models, you supply your own API keys (for example Google Gemini, OpenAI, Anthropic, Groq, NVIDIA NIM, OpenRouter, or Qwen). Some providers offer limited free tiers with rate limits, while others are paid or bill beyond free quotas — **you are responsible for any provider-side limits or usage charges on your own keys.** For zero cloud API usage, you can run local vision models via **Ollama** with offline **Windows SAPI** speech-to-text.

---

## Table of Contents

- [Quick Start](#quick-start)
- [How It Works](#how-it-works)
- [Windows Desktop App & Modes](#windows-desktop-app--modes)
- [Supported Models, Voice Pipelines & Auto-Fallback](#supported-models-voice-pipelines--auto-fallback)
- [Measured Performance & Limits](#measured-performance--limits)
- [Comparison & Scope](#comparison--scope)
- [Privacy, Data Recipients & Safety](#privacy-data-recipients--safety)
- [Keyboard Shortcuts](#keyboard-shortcuts)
- [CLI & MCP Integration](#cli--mcp-integration)
- [Troubleshooting](#troubleshooting)
- [Contributing & License](#contributing--license)

---

## Quick Start

### Requirements

- **OS:** Windows 10 or Windows 11 (64-bit / x64).
- **Runtime (Installer):** Microsoft Edge WebView2 Runtime (pre-installed on Windows 11 and most updated Windows 10 systems). Python is bundled inside the standalone installer.
- **For Voice:** Any Windows microphone (WASAPI).
- **For Building from Source:** Python **3.11+**, Node.js **20+**, and Rust **1.85+** (MSVC toolchain via Visual Studio Build Tools).
- **Permissions:** Runs as a standard user (no Administrator privileges required). See [UAC / Elevated Window Limitations](#realistic-privacy--safety-limitations).

### Option 1 — Standalone Windows Installer (Recommended)

<p>
  <a href="https://github.com/aliaftab-tech/Flare/releases/latest"><img src="https://img.shields.io/badge/Download-Latest%20Windows%20Installer-0078D4?style=for-the-badge&logo=windows" alt="Download latest Flare Windows installer from GitHub Releases"></a>
</p>

1. Download `Flare_<version>_x64-setup.exe` and `SHA256SUMS.txt` from the [GitHub Releases page](https://github.com/aliaftab-tech/Flare/releases/latest) (current release: **`v0.7.7`** → `Flare_0.7.7_x64-setup.exe`).
2. *(Recommended)* Verify the installer checksum in PowerShell before running:
   ```powershell
   Get-FileHash .\Flare_0.7.7_x64-setup.exe -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```
3. Run the installer. Because Flare does not yet use a commercial EV code-signing certificate, Windows Defender SmartScreen may display *"Windows protected your PC"* — click **More info → Run anyway** after verifying the SHA-256 hash, or build from source below.
4. **Launch Flare:** Open **Flare** from the Start Menu or Desktop shortcut. It starts in the system tray; press **`Alt + Space`** anywhere to open the floating command palette, or click **Drop Buddy** to start voice mode.

### Option 2 — Build & Run from Source

```powershell
git clone https://github.com/aliaftab-tech/Flare.git
cd Flare

# 1. Install the local Python brain
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"

# 2. Build the frontend UI and Windows NSIS installer
cd clients\windows-app
npm install
npm run build
$env:CARGO_TARGET_DIR = "C:\ft"
npx tauri build --bundles nsis
```

- Built installer output: `C:\ft\release\bundle\nsis\Flare_<version>_x64-setup.exe` (matches `version` in `clients/windows-app/src-tauri/tauri.conf.json`).
- To run the desktop app directly during development: `npx tauri dev` inside `clients\windows-app`.

### Add an API Key (or Choose Local Ollama)

1. Open Flare (`Alt + Space`) and click the **Settings** icon (top right), then open **Providers**.
2. Paste an API key for your preferred provider (e.g., **Google Gemini** for native realtime voice + vision, or **OpenAI**, **Anthropic**, **Groq**, **NVIDIA NIM**, **OpenRouter**, **Qwen**), or select **Local Ollama** (`http://127.0.0.1:11434/v1`).
3. Keys are saved per-user in **Windows Credential Manager** (not plaintext config files) and passed in-memory to the local loopback brain.

### Safe First Example (Dry-Run Mode)

Before letting Flare move your mouse in **Drive** mode, test it safely in **Dry-run** mode:

1. Press **`Alt + Space`** to open the launcher.
2. In the bottom-left mode selector, choose **Dry-run** (plans actions without clicking or typing).
3. Type: `Open Notepad and type hello from Flare` and press **Enter**.
4. Review the planned steps in the UI. When you are comfortable, switch to **Drive** (full desktop) or **Background** (single target app), and remember you can stop Flare anytime by moving your mouse, pressing a key, or tapping **`Esc × 2`**.

---

## How It Works

```mermaid
flowchart LR
    Capture["Windows Screen Capture\n(GDI / WGC + WinRT OCR)"] --> Brain
    Mic["Microphone\n(16 kHz PCM / Hands-Free VAD)"] --> Brain
    Brain["Local Python Brain\n(Loopback + HMAC-SHA256)"] --> Model["Configured Vision/Live Model\n(Gemini Live / Cloud / Ollama)"]
    Model --> Tools["Generic Function Calls\n(click, type, scroll, window, tab)"]
    Tools --> Gate["Safety Gate\n(Deny Rules + Send Confirm)"]
    Gate --> Exec["Rust Win32 Executor\n(SendInput, UIA, ShowWindow)"]
    Exec --> PC["Your Windows PC"]
    PC --> Capture
    User["User Override\n(Esc x2, Mouse, Keyboard)"] -.-> Exec
```

**Accessible architecture summary (text equivalent of the diagram above):**
1. **Capture & Local Perception:** The Rust Windows client captures screen frames (borderless GDI BitBlt with Windows Graphics Capture fallback) and, in Full-Screen Drive mode, runs native Windows **WinRT OCR (`Windows.Media.Ocr`)** locally for fast text-element lookup. In Private mode, it reads only the bound target app's Windows UI Automation (UIA) tree with password fields excluded.
2. **Loopback Brain & Live Model:** The local Python brain communicates with the Rust client over localhost (`127.0.0.1`) authenticated with an **HMAC-SHA256** owner token. In Live mode, it streams 16 kHz mono PCM microphone audio and downscaled 1024px JPEG screen frames (capped at 1 FPS per Gemini Live API limits) to the configured model.
3. **Generic Function Calling:** The model chooses actions dynamically using 14 generic tools (`click`, `type_text`, `press_key`, `manage_window`, `manage_tab`, `scroll`, `scroll_continuous`, `move_mouse`, `drag`, `open_app`, `wait`, `say`, `draw`, `check`) rather than app-specific hardcoded scripts.
4. **Safety Gate & Execution:** Every action passes through the local safety gate (destructive-command deny list, password guard, and mandatory confirmation before sending messages/emails/posts) before the Rust Win32 executor runs it (`SendInput`, `ShowWindow`, `ShellExecuteW`, 60 Hz smooth wheel).
5. **Post-Action Verification & Override:** After each action, Flare captures a fresh non-stale frame, computes a fast pixel diff, verifies OS window/tab postconditions where applicable, and streams the updated screen back to the model. Moving your mouse, pressing a key, or tapping **`Esc × 2`** interrupts execution immediately.

---

## Windows Desktop App & Modes

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flare-settings-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/flare-settings-light.png">
    <img src="assets/flare-settings-light.png" alt="Flare Settings window showing the Providers tab with Google Gemini, OpenAI, Anthropic Claude, Qwen, Groq, OpenRouter, NVIDIA NIM, and local model override controls." width="760">
  </picture>
</p>

- **Floating Command Palette (`Alt + Space`):** Frameless Dark & Light themes, borderless multiline input, live voice waveform, execution mode dropdown, file attachment helper, and Drop Buddy toggle.
- **Drop Buddy Pill:** Compact always-on-top indicator (`Ready`, `Listening`, `Working`, `Scrolling`, `Paused`) with a one-click stop button.
- **Ghost Cursor Overlay:** Independent animated flame-droplet AI cursor with natural Bezier glide, click feedback, and organic idle resting — restores your physical cursor position after atomic clicks so your own pointer is not left stranded.
- **Inline Confirmation Pill:** Appears before sending messages/emails/posts or guarded quit/close shortcuts (`Tab` to approve, `Esc` to cancel).
- **1-Click GitHub Releases Auto-Updater:** Checks GitHub Releases in **Settings → General** and verifies downloads with SHA-256 before launching the installer.
- **Task History & Routines:** Local searchable history and reusable saved routines.

| Execution Mode | Scope & Behavior |
| --- | --- |
| **Drive** | Operates across your Windows desktop using Win32 input, OCR/vision grounding, and verified window/tab controls. Moving your mouse or pressing `Esc × 2` interrupts immediately. |
| **Background** | Scoped to one chosen target app using Windows UI Automation (no pointer takeover). |
| **Dry-run** | Plans and displays intended actions without sending clicks or keystrokes. |
| **Guide** | Explains, points, and draws annotations on screen while you perform the clicks. |

---

## Supported Models, Voice Pipelines & Auto-Fallback

Flare connects directly to provider HTTP/WebSocket APIs using a `vendor:model` spec. **Provider pricing, free-tier availability, and rate limits are controlled by each provider and may change over time.**

| Provider | Billing / Access Model | Example Vision / Live Models | Voice Support |
| --- | --- | --- | --- |
| **Google Gemini** | Free tier (rate-limited) & paid API | `gemini-live-1`, `gemini-live-duplex-1`, `gemini-3.5-flash-lite` | Native Realtime Live API (1 FPS video + 16 kHz audio) + Hands-Free VAD |
| **Groq** | Free tier (rate-limited) & paid API | `meta-llama/llama-4-scout-17b-16e-instruct` | Whisper STT (`whisper-large-v3-turbo`) + Hands-Free VAD |
| **OpenRouter** | Mix of `:free` rate-limited & paid models | `qwen/qwen2.5-vl-72b-instruct:free`, plus paid vision models | Hands-Free VAD |
| **NVIDIA NIM** | Free developer credits (rate-limited) & paid | `meta/llama-3.2-90b-vision-instruct` | Hands-Free VAD |
| **OpenAI** | Paid API | `gpt-4.1-mini`, `gpt-4.1`, `gpt-4o-mini`, `gpt-4o` | Native Realtime + Whisper + Hands-Free VAD |
| **Anthropic Claude** | Paid API | `claude-sonnet-4-20250514`, `claude-haiku-4-5` | Hands-Free VAD |
| **Qwen (DashScope)** | Paid API (varies by region) | `qwen2.5-vl-72b-instruct`, `qwen-omni-turbo` | Realtime + Hands-Free VAD |
| **Local Ollama** | **100% Local** (no cloud API fees) | `qwen2.5-vl` or any OpenAI-compatible local vision server | Offline `windows:sapi` or local Whisper server |

### Voice Pipelines

1. **Native Realtime Voice (`gemini-live:gemini-live-1`, `gemini-interactions:gemini-live-duplex-1`, OpenAI Realtime):** Streams 16 kHz PCM microphone audio and 1 FPS 1024px JPEG screen frames over WebSocket directly to the multimodal Live model with native function calling.
2. **Universal Hands-Free VAD:** Works with any non-realtime vision provider (Ollama, NVIDIA NIM, Groq, OpenRouter, Claude). Uses local WASAPI voice activity detection and routes speech-to-text through the first configured option:
   1. `groq:whisper-large-v3-turbo` (if `GROQ_API_KEY` is set)
   2. `openai:gpt-4o-mini-transcribe` (if `OPENAI_API_KEY` is set)
   3. `gemini:gemini-3.5-flash-lite` (if `GEMINI_API_KEY` is set)
   4. `windows:sapi` (offline built-in Windows Speech Recognition — requires no API key)

### Automatic Provider Fallback

When you configure API keys for multiple providers in **Settings → Providers**, Flare populates `FREEFALL_FALLBACK_PROVIDERS` (for planner/grounder HTTP calls: Groq → OpenRouter → NVIDIA NIM → Gemini, excluding the active primary). If the primary provider returns `429`, rate-limit, quota, or timeout errors before the first token, `FallbackProvider` automatically retries on the next configured provider. Live WebSocket sessions fall back only within the same vendor family (e.g., `gemini-live-1` → `gemini-4-live`) so data is never silently routed to an undisclosed company.

---

## Measured Performance & Limits

The numbers below were measured locally on Windows 11 (x64) during `v0.5.0`–`v0.7.7` development and reflect specific test conditions — real-world end-to-end latency varies with network conditions, provider load, and target app rendering speed:

| Component | Measured Result | Measurement Conditions |
| --- | --- | --- |
| Local `match_ax` OCR/UIA matcher | `~12.9 ms` | 41 text candidates with `hint_px` tie-breaking in Python 3.13 |
| Local 1920×1080 JPEG pixel-diff | `~7.4 ms` | `PIL` libjpeg 1/8 DCT `draft("L", (160, 160))` + `diff_box` |
| Native Windows WinRT OCR (`Windows.Media.Ocr`) | `~217 ms` warm (multi-tile 1920×1080 collage); `0 ms` cached | Windows 11 local CPU; cached per frame sequence |
| Gemini Live 1 tool-call response | `~476–569 ms` (warm socket) | Measured on `gemini-live-1` Bidi WebSocket with 1024×576 frame + text prompt (`Close Spotify`, `Maximize WhatsApp`, `Open a new tab`) |
| Cloud vision grounder fallback (`gemini-3.5-flash-lite`) | `~2.1 s` (1280×720) / `~3.5 s` (1920×1080) | Only invoked when local OCR/UIA and live `[x, y]` coordinates are unavailable |
| Continuous smooth scroll loop | `60 Hz` (~16 ms tick), `380` wheel units/sec at `1.0×` | Native Win32 `WM_MOUSEWHEEL` accumulator in Rust |

### Known Architectural Limits

- **1 FPS Live Video Cap:** Google's Gemini Live API caps video input at **1 frame per second**, so Flare is designed for everyday desktop tasks (browsing, chat, email, window/tab management, reading) rather than high-FPS gaming or rapid video editing.
- **Cold-Launch Render Delay:** Heavy desktop apps (such as WhatsApp or Spotify) may take several seconds to initialize on Windows; Flare polls for window readiness rather than using fixed sleeps, but cannot bypass OS launch time.
- **Live Voice & Network Dependence:** Cloud live voice latency depends on your internet connection and provider availability; for offline operation, use Ollama + `windows:sapi` (higher inference latency on CPU/integrated GPUs).

---

## Comparison & Scope

Flare is inspired by real-time multimodal desktop assistants such as **OpenAI Skydive** (publicly described at [openai.com/index/meet-skydive](https://openai.com/index/meet-skydive/)), while remaining an independent, open-source implementation — not a claim of identical internals or parity with proprietary models.

| Capability | Flare (This Project) | OpenAI Skydive |
| --- | --- | --- |
| **Platform** | Windows 10 & 11 (x64) | Windows & macOS (inside ChatGPT desktop) |
| **License & Source** | Free, Open Source ([MIT](LICENSE)) | Proprietary |
| **Model Choice** | BYOK: Gemini Live, OpenAI, Claude, Groq, NVIDIA NIM, OpenRouter, Qwen, or local **Ollama** | OpenAI models (GPT-6.1 Terra family) |
| **Pricing** | Flare is free; users pay only their own API provider (if using paid/over-quota cloud tiers) | Requires ChatGPT plan / OpenAI access |
| **Local Perception** | Native Windows WinRT OCR + bounded UIA + generic function calling | Continuous proprietary audio-video model |
| **MCP Support** | Built-in `flare mcp` server for external coding agents | N/A |

---

## Privacy, Data Recipients & Safety

### What Runs Locally vs. What Leaves Your PC

| Data Type | Local Path | Cloud Path (Only When Configured) |
| --- | --- | --- |
| **API Keys** | Encrypted per-user in **Windows Credential Manager**; never saved in plaintext JSON or CLI args. | Sent only as HTTPS/WebSocket auth headers to that key's own provider. |
| **Screen Frames** | Captured locally; WinRT OCR, UIA, pixel-diff, and safety gate run locally. Stays **100% on `127.0.0.1`** when using **Ollama**. | Sent **only** to your selected cloud vision/live provider (1024px JPEG in Live mode). Never uploaded to any Flare server (there is no Flare cloud backend). |
| **Voice Audio** | Stays **100% local** when using `windows:sapi` or loopback `whisper-local`. | Streamed to your selected realtime voice provider (e.g., Google Gemini Live / OpenAI Realtime) or STT provider (e.g., Groq Whisper). |
| **Settings, History & Logs** | Stored locally under `%APPDATA%\Freefall`. Raw screen frames and audio are not retained to disk by default; typed text in live traces is redacted (`<redacted:N chars>`). | Not uploaded anywhere. |

Before sending the first screen frame or audio chunk to any hosted service, Flare displays a first-run disclosure naming the exact recipient companies based on your active configuration.

### Built-In Safety Controls

- **Mandatory Message-Send Confirmation:** Sending a message, chat reply, email, or post (`sends_message=true`, Send/Post/Submit/Reply button targets, or `Ctrl+Enter`) triggers an inline confirmation prompt (`Tab` to approve, `Esc` to cancel) — even when general routine confirmations are turned off.
- **Hard Command Deny List:** Destructive shell patterns (`rm -rf`, `sudo`, PowerShell `iex`/`-enc`, disk format commands) remain blocked regardless of confirmation settings.
- **Password Field Exclusion:** Windows UIA `IsPassword` elements and their descendants are skipped and never read.
- **Loopback Authentication:** Each launch generates a random **HMAC-SHA256** owner token so other local processes cannot impersonate Flare's brain.
- **Immediate User Override:** Moving your mouse, pressing any key, tapping **`Esc × 2`**, or saying `"stop"` / `"bas"` / `"ruko"` interrupts active tasks and halts continuous scrolling (including on interim live transcripts).

### Realistic Privacy & Safety Limitations

- **Screen Content Exposure to Cloud Providers:** When using a cloud vision or Live API provider, anything visible on the captured monitor (or bound window in Private mode) is transmitted to that provider under their privacy policy and terms. Use **Private mode** (single window) or **Local Ollama** when working with sensitive data.
- **Windows UAC / UIPI Boundary:** Because Flare runs without Administrator privileges, Windows User Interface Privilege Isolation (UIPI) prevents non-elevated hooks from capturing `Esc × 2` or sending input while an Administrator (UAC-elevated) window has focus.
- **AI Mistakes:** Vision-based agents can still misclick or misinterpret complex UIs. Start with **Dry-run** or **Guide** mode on unfamiliar workflows and keep confirmations enabled if you want prompts on all mutating actions.

See [SECURITY.md](SECURITY.md) for vulnerability reporting.

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Alt + Space` | Toggle floating **Flare** command palette |
| `Ctrl + Shift + Space` | Push-to-Talk (hold) / Toggle Hands-Free Voice |
| `Esc × 2` | Emergency stop — halts active tasks, continuous scrolling, and releases held keys |
| `Tab` / `Esc` *(when Confirm Pill is visible)* | Approve / Cancel a guarded action (such as sending a message) |

---

## CLI & MCP Integration

The local Python brain in `.venv` can also be used from PowerShell or exposed to other agents via MCP:

```powershell
# Start the local WebSocket brain server
.\.venv\Scripts\flare.exe serve

# Safe dry-run on your desktop (plans actions, clicks nothing)
.\.venv\Scripts\flare.exe run --dry-run --text "open Notepad and type hello from Flare"

# Diagnostics and provider connectivity check
.\.venv\Scripts\flare.exe doctor --ping

# Inspect timing breakdown of recent local runs
.\.venv\Scripts\flare.exe replay runs/
```

### Use Flare via MCP (Claude Code, Cursor, Codex, Antigravity)

```json
{
  "mcpServers": {
    "flare": {
      "command": "C:\\path\\to\\Flare\\.venv\\Scripts\\flare.exe",
      "args": ["mcp"]
    }
  }
}
```

---

## Troubleshooting

- **Windows SmartScreen warning on installer:** Verify the installer's SHA-256 hash against `SHA256SUMS.txt` on the [Releases page](https://github.com/aliaftab-tech/Flare/releases/latest), then choose **More info → Run anyway** (or build from source).
- **Provider `429` / quota errors:** Add a backup provider key in **Settings → Providers** for automatic fallback, or switch to **Local Ollama**.
- **Voice not triggering or cutting off:** Check your default Windows microphone in **Settings → Audio**, ensure no other app has exclusive WASAPI lock, and verify you are in **Drive** mode (not **Guide** or **Dry-run**) when expecting clicks.
- **Cannot click inside an Administrator window:** Windows blocks non-elevated apps from sending input to UAC-elevated windows by design; focus a normal user window or interact manually.
- **Missing WebView2 Runtime on Windows 10:** Install the official [Microsoft Edge WebView2 Runtime (Evergreen)](https://developer.microsoft.com/en-us/microsoft-edge/webview2/).

---

## Contributing & License

Contributions, bug reports, and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

```powershell
# Run Rust workspace tests (protocol, core, windows, safety gate)
cargo test --manifest-path clients\Cargo.toml -p freefall-protocol -p freefall-client-core -p freefall-windows --lib

# Run desktop app unit tests
cargo test --manifest-path clients\windows-app\src-tauri\Cargo.toml

# Typecheck & build frontend UI
cd clients\windows-app; npm run build

# Run Python stability & regression tests
.\.venv\Scripts\python.exe -m pytest tests/test_stability.py tests/test_desktop_update.py tests/test_live_act_limit.py
```

Created and maintained for Windows by **Ali Aftab** ([@aliaftab-tech](https://github.com/aliaftab-tech)), originally forked from the open-source Freefall protocol and rebuilt into a Windows-native desktop AI assistant.

Licensed under the [MIT License](LICENSE).
