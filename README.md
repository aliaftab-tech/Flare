<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flare-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/flare-logo-light.png">
    <img src="assets/flare-logo-light.png" alt="Flare for Windows" width="320">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/aliaftab-tech/Flare/actions/workflows/ci.yml"><img src="https://github.com/aliaftab-tech/Flare/actions/workflows/ci.yml/badge.svg" alt="Windows CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D4?logo=windows" alt="Windows 10 and 11 x64">
  <img src="https://img.shields.io/badge/version-0.6.1-FF705C" alt="Version 0.6.1">
  <img src="https://img.shields.io/badge/built%20by-Ali%20Aftab-18181E" alt="Built by Ali Aftab">
</p>

<p align="center"><b>The open-source Windows alternative to OpenAI Skydive. Talk, it clicks.</b></p>

<p align="center">
  <img src="assets/flare-launcher-dark.png" alt="Flare floating command palette on Windows: type or speak what you want, and Flare controls your desktop in real time." width="680">
</p>

**Flare** is a native **Windows 10/11** voice and screen computer-use agent built by **Ali Aftab** ([@aliaftab-tech](https://github.com/aliaftab-tech)). It streams your screen and listens hands-free over your microphone, starts acting in milliseconds through an instant local command fast-path, and routes visual control across **any model**: **Google Gemini** (`gemini-live-1` & `gemini-3.5-flash-lite`), **NVIDIA NIM**, **Groq**, **OpenRouter**, **OpenAI**, **Anthropic Claude**, **Qwen**, or a local **Ollama** server.

Built from the ground up for Windows with a lean **Rust + Tauri v2** desktop shell, native **Win32 `SendInput` + UI Automation**, and an async local **Python brain** authenticated via HMAC-SHA256 — Flare brings Skydive-speed desktop automation to every Windows PC, even laptops with integrated graphics and zero paid subscriptions.

---

## Table of Contents

- [Install](#install)
  - [Install with an AI agent](#install-with-an-ai-agent)
- [How it works](#how-it-works)
- [The Windows app](#the-windows-app)
- [Features](#features)
- [Free Cloud Pack & Use any model](#free-cloud-pack--use-any-model)
- [Live mode & Universal Hands-Free Voice](#live-mode--universal-hands-free-voice)
- [Why it feels fast](#why-it-feels-fast)
- [Flare compared](#flare-compared)
- [Command grammar](#command-grammar)
- [Command line & Offline Voice](#command-line--offline-voice)
- [Use it from other agents (MCP)](#use-it-from-other-agents-mcp)
- [What leaves your computer](#what-leaves-your-computer)
- [Safety](#safety)
- [FAQ](#faq)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

---

## Install

Version **0.6.1** ships natively for **Windows 10 & Windows 11 (x64)**.

<p>
  <a href="https://github.com/aliaftab-tech/Flare/releases/latest"><img src="https://img.shields.io/badge/Download-Flare%20for%20Windows%20(.exe)-0078D4?style=for-the-badge&logo=windows" alt="Download Flare for Windows Installer"></a>
</p>

### Option 1 — 1-Click Windows Installer (Recommended — No Python / Rust / Node Required)
1. Download `Flare_0.6.1_x64-setup.exe` (and optional `SHA256SUMS.txt`) from the [Releases page](https://github.com/aliaftab-tech/Flare/releases/latest) — it bundles the signed Python 3.13 runtime and local brain inside one installer.
2. Launch **Flare** from the Start Menu or Desktop shortcut (or press **`Alt + Space`** anywhere).
3. Open **Settings → Providers** and paste a free API key (**Gemini**, **NVIDIA NIM**, **Groq**, or **OpenRouter**).
4. Flare stores the key encrypted in **Windows Credential Manager**, automatically fetches compatible vision models from that provider, and is ready to act immediately.

> **First run & Windows SmartScreen:** Flare is an independent open-source project and is not yet signed with a commercial EV code-signing certificate, so Windows Defender SmartScreen may show *"Windows protected your PC"* on the first launch.
> - **Verify before running:** Check the download against `SHA256SUMS.txt` from the release page:
>   ```powershell
>   Get-FileHash .\Flare_0.6.1_x64-setup.exe -Algorithm SHA256
>   ```
> - **Run:** Click **More info → Run anyway** (only needed once).
> - **Prefer zero trust?** Build 100% from source in ~2 minutes using Option 2 below.

### Option 2 — Build from Source (Windows 10/11)

Requires **Python 3.11+**, **Node.js 20+**, and **Rust 1.85+** (MSVC toolchain via Visual Studio Build Tools):

```powershell
git clone https://github.com/aliaftab-tech/Flare.git
cd Flare

# 1. Install the local Python brain
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"

# 2. Build the React + Tailwind UI and Windows NSIS installer
cd clients\windows-app
npm install
npm run build
$env:CARGO_TARGET_DIR = "C:\ft"
npx tauri build --bundles nsis
```

Build outputs:
- Windows installer: `C:\ft\release\bundle\nsis\Flare_0.4.0_x64-setup.exe`
- Portable build directory: `C:\ft\release\`

### Install with an AI agent

You can ask any AI coding agent (Antigravity, Claude Code, Cursor, Codex) to clone, build, and launch Flare on Windows:

```powershell
git clone https://github.com/aliaftab-tech/Flare.git; cd Flare
python -m venv .venv; .\.venv\Scripts\pip.exe install -e ".[dev]"
cd clients\windows-app; npm install; $env:CARGO_TARGET_DIR="C:\ft"; npx tauri build --bundles nsis
```

Then in the **Flare** window that opens:
1. Open **Settings → Providers** and paste a free key (**Gemini**, **NVIDIA NIM**, **Groq**, or **OpenRouter**), or pick **Demo** / **Local Ollama**.
2. Press **`Alt + Space`** to type a command, or click **Drop Buddy** / press **`Ctrl + Shift + Space`** to talk hands-free.

---

## How it works

```mermaid
flowchart LR
    S["Windows Capture + UIA<br/>(DXGI / Win32, foreground controls)"] --> P
    V["Microphone<br/>(Gemini Live 1 or Hands-Free VAD)"] --> D
    D{"Fast Local Decider<br/>instant command? safe? done?"} --> P
    P["Vision Planner &amp; Grounder<br/>(Gemini / NVIDIA NIM / Groq / OpenRouter)"] -->|streamed lines| G
    D --> G
    G["Safety Gate<br/>(deny rules, password guard, modes)"] --> E["Win32 Executor<br/>(SendInput, UIA, 60 Hz scroll)"]
    E --> W["Your Windows PC"]
    W -->|fresh frames| S
    U["You: Esc x2,<br/>mouse or keyboard"] -.->|instant stop or pause| E
```

1. **Pre-warmed Brain:** The local Python brain starts silently in the background when Flare launches, so your first command executes with zero cold-start lag.
2. **Instant Fast-Path (`~1 ms`):** High-frequency commands — opening Windows apps & URLs, continuous smooth scrolling, window snapping, screen brightness, media controls, next/close tab, typing, clicking — execute directly with **zero LLM latency**.
3. **Foreground Windows UIA + 2-Pass Vision Grounding:** Flare checks the foreground app's native Windows UI Automation tree (~15 ms, password fields excluded) first, then falls back to visual grounding — adding a `320×220` zoom-crop pass only for tiny precision targets (`×` tab close, checkboxes, toggles).
4. **Streaming Execution & Immediate Takeover:** Commands execute line-by-line as the model streams. Touching your mouse, pressing a key, or tapping **`Esc × 2`** stops Flare immediately.

---

## The Windows app

Flare ships as a lightweight native **Tauri v2** desktop experience designed specifically for Windows 10 & 11:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flare-settings-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/flare-settings-light.png">
    <img src="assets/flare-settings-light.png" alt="Flare Settings showing AI Providers with Free Cloud Pack (Gemini, Groq, OpenRouter, NVIDIA NIM), OpenAI, Claude, and Qwen." width="760">
  </picture>
</p>

- **Floating Command Palette (`Alt + Space`):** Frameless matte Dark & crisp Light theme, borderless multiline command bar, live voice waveform, 2×2 Mode selector (`Drive`, `Background`, `Dry-run`, `Guide`), file attachment helper, and one-click Drop Buddy toggle.
- **Top-Center Drop Buddy:** Compact floating flame-droplet mascot showing live state (`Listening`, `Thinking`, `Working`, `Scrolling 0.8×`, `Paused`, `Ready`) with a one-click Stop button.
- **AI Cursor Overlay:** Animated flame-droplet cursor glides strictly to AI click targets (never hijacking your normal mouse movement) with subtle click squash/ripple feedback.
- **Task History & Routines:** Searchable timeline of every completed task and step, plus one-click saved **Routines** for repetitive daily workflows.
- **Four Execution Modes:**

| Mode | Behavior |
| --- | --- |
| **Drive** | Uses your real mouse and keyboard across Windows. Moving your mouse or pressing `Esc × 2` takes back control instantly. |
| **Background** | Works inside one chosen target app via Windows UIA while your real mouse pointer stays completely free. |
| **Dry-run** | Plans and previews every action without clicking or typing anything. |
| **Guide** | Explains, points, and draws on screen while you do the clicking. |

---

## Features

- **Silent Action-First (Skydive-style).** Executes commands quietly without talking over music, YouTube, or calls. Want spoken replies? Toggle **Speak replies aloud** in **Settings → Audio**.
- **60 Hz Continuous Smooth Scrolling.** Say *"youtube m 0.8 ki speed m continuous scroll kr"* or *"continuous scroll down at 1.2 speed"* — Flare runs a native `60 Hz` Win32 micro-wheel loop (`Scrolling 0.8×` on Drop Buddy) and halts the millisecond you say *"stop"* / *"scroll band karo"*, move your mouse, tap a key, or press `Esc × 2`.
- **Full-Laptop OS Controls.** Native Windows support for:
  - Launching installed apps, Store/UWP apps (WhatsApp, Spotify, Calculator, Settings, Notepad, VS Code), folders, and websites (`gmail`, `youtube`, `calendar`, `drive`).
  - Window management (`snap left`, `snap right`, `maximize`, `minimize`, `show desktop`, `close tab`, `new tab`, `switch window`).
  - Hardware & system controls: WMI screen brightness up/down, media keys (`play/pause`, `next`, `previous`), Wi-Fi, Bluetooth, Display, Sound, Battery, and Snipping Tool screenshots.
- **Multi-Step Email & Chat Workflows.** Compose and send emails in Gmail/Outlook, search and open specific chats in WhatsApp, and execute multi-turn browser tasks without blocking confirmation popups (confirmations are configurable in **Settings → Safety**).
- **Six Clocks & Replay.** Every run logs observation, transport, inference, dispatch, app response, and feedback timing to local JSONL (`flare replay runs/`).
- **MCP Server.** `flare mcp` lets Claude Code, Cursor, Codex, or Antigravity inspect your Windows screen and send actions through the exact same safety gate.

---

## Free Cloud Pack & Use any model

Flare works with **any provider** using a single `vendor:model` spec — no bloated vendor SDKs, just fast pooled HTTP/WebSocket clients. When you paste an API key in **Settings → Providers**, Flare automatically queries that provider's live `/models` endpoint and filters **only vision/multimodal models suited for desktop control**:

| Provider | Free Tier | Curated Vision / Live Models | Voice Support |
| --- | :---: | --- | --- |
| **Google Gemini** | `FREE` | `gemini-live-1`, `gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-2.5-pro` | Native Realtime (`gemini-live-1`) + Hands-Free |
| **NVIDIA NIM** | `FREE` | `meta/llama-3.2-90b-vision-instruct`, `qwen/qwen2.5-vl-72b-instruct`, Llama 4 Vision | Universal Hands-Free VAD |
| **Groq** | `FREE` | `meta-llama/llama-4-scout-17b-16e-instruct`, `meta-llama/llama-4-maverick-17b-128e-instruct` | Free Whisper STT (`<300 ms`) + Hands-Free |
| **OpenRouter** | `FREE` | `qwen/qwen2.5-vl-72b-instruct:free`, `google/gemma-3-27b-it:free` (+ live `:free` vision models) | Universal Hands-Free VAD |
| **OpenAI** | Paid | `gpt-4.1-mini`, `gpt-4.1`, `gpt-4o-mini`, `gpt-4o` | Native Realtime + Whisper |
| **Anthropic Claude** | Paid | `claude-sonnet-4-20250514`, `claude-haiku-4-5` | Universal Hands-Free VAD |
| **Qwen (DashScope)** | Paid | `qwen2.5-vl-72b-instruct`, `qwen-omni-turbo` | Realtime + Hands-Free |
| **Local Ollama** | `100% Local` | `qwen2.5-vl` or any OpenAI-compatible local server | Offline `Windows SAPI` / Local Whisper |

> **Automatic Quota Failover:** Add keys for 2 or more free cloud providers (e.g., Gemini + NVIDIA NIM + Groq + OpenRouter). Whenever your primary provider hits `429` / rate-limit / quota / timeout before the first token, `FallbackProvider` transparently fails over to the next configured provider automatically.

---

## Live mode & Universal Hands-Free Voice

Flare supports **two seamless hands-free voice pipelines** so voice control works regardless of which AI provider you use:

1. **Native Realtime Voice (`gemini-live-1` / `gemini-live-duplex-1` / OpenAI Realtime):**
   - Streams 24 kHz WASAPI microphone audio + changed screen frames over WebSocket directly to the multimodal Live model.
   - Supports full tool calling (`act`, `find`, `scroll_continuous`, `check`, `say`, `task`).
2. **Universal Hands-Free VAD (Works with NVIDIA NIM, Groq, OpenRouter, Claude, Ollama):**
   - Automatically activates whenever you use a non-realtime provider — **or if Gemini Live quota runs out**!
   - Continuous WASAPI voice activity detection with a 350 ms pre-roll buffer (so your first syllable is never clipped).
   - Automatic speech-to-text priority chain:
     1. `groq:whisper-large-v3-turbo` (free, `<300 ms`)
     2. `openai:gpt-4o-mini-transcribe`
     3. `gemini:gemini-3.5-flash-lite`
     4. **`windows:sapi`** (built-in offline Windows Speech Recognition — works with **zero extra keys**, even if you ONLY paste an NVIDIA NIM key!)

---

## Why it feels fast

| Stage | Target Latency | How Flare achieves it |
| --- | :---: | --- |
| Instant local commands | `~1 ms` | Local regex/intent parser for apps, URLs, scroll, continuous scroll, window snap, brightness, media |
| Foreground Windows UIA | `~15 ms` | Bounded COM cache (`MAX_NODES = 650`, `MAX_DEPTH = 18`) prevents Electron/Chrome DOM stalls |
| Visual click grounding | `~0.9–1.3 s` | Pooled HTTP/2 TLS connections, 1280px frame cap, single-pass grounding (2nd zoom-crop pass only for tiny `×`/checkbox targets) |
| Post-action screen settle | `~70–220 ms` | Immediate 70 ms post-action capture + 220 ms active task refresh wakes `_settle()` instantly |
| Continuous scrolling | `60 Hz` (`16 ms`) | Native Win32 `SendInput` fractional wheel accumulator in Rust |

---

## Flare compared

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flare-compare-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/flare-compare-light.png">
    <img src="assets/flare-compare-light.png" alt="Flare compared to OpenAI Skydive, Freefall, and HeyClicky: open source MIT, native Windows 10/11, any model including free cloud tiers, Gemini Live 1 + Hands-Free VAD + Auto-Failover." width="820">
  </picture>
</p>

---

## Command grammar

Every planned step is one plain line:

```text
click 640 360                  # left click at pixel coordinates
double 640 360                 # double click
right_click 640 360            # context menu click
drag 200 300 600 300           # mouse drag
type "hello world"             # Unicode text input via SendInput
press ctrl+w                   # single key or chord (ctrl, alt, shift, win, return, tab, escape...)
scroll down 400                # discrete wheel scroll
scroll_continuous down 0.8     # 60 Hz smooth continuous scroll (stop with "scroll_continuous stop")
open "WhatsApp"                # native Windows app, URL, or system settings launcher
wait 0.5                       # brief pause
say "Done!"                    # status note
done                           # end task
```

---

## Command line & Offline Voice

The local Python brain inside `.venv` works standalone from PowerShell too:

```powershell
# Start the local WebSocket brain server
.\.venv\Scripts\flare.exe serve

# Dry run on your real screen (prints actions, clicks nothing)
.\.venv\Scripts\flare.exe run --dry-run --text "search for Flare on YouTube"

# Live run from terminal (Esc twice stops everything)
.\.venv\Scripts\flare.exe run --live --text "open Notepad and type hello from Flare"

# Diagnostics & live provider check
.\.venv\Scripts\flare.exe doctor --ping

# Inspect six-clock latency breakdown of the last run
.\.venv\Scripts\flare.exe replay runs/
```

### Voice that stays on your PC

- **Zero-setup offline STT (`--stt windows:sapi`):** Uses Windows' built-in Speech Recognition engine locally — no audio leaves your PC and no API key is required.
- **Local Whisper server (`--stt whisper-local`):** Connects strictly to loopback (`127.0.0.1` / `::1`) running `whisper.cpp` or `faster-whisper-server`, refusing redirects and proxies.

---

## Use it from other agents (MCP)

Add Flare's MCP server to **Claude Code**, **Cursor**, **Codex**, or **Antigravity**:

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

Other agents can then observe your screen, start tasks, and run actions through Flare's full safety gate and `Esc × 2` kill switch.

---

## What leaves your computer

| Component | Where data goes |
| --- | --- |
| **API Keys** | Never leave your PC except as auth headers to their own provider. Stored encrypted in **Windows Credential Manager**. |
| **Screen Frames** | Sent **only** to your selected vision provider (or stays 100% on `127.0.0.1` with Ollama). Password fields are never read by UIA. |
| **Voice Audio** | Sent to Gemini Live / OpenAI Realtime / Groq Whisper when configured, or stays **100% local** with `windows:sapi` / `whisper-local`. |
| **Safety Decider & Instant Commands** | Runs **100% locally** (`--decider local`). |
| **Task History & Settings** | Stored locally in your Windows `%APPDATA%` profile (never uploaded). |

Before sending the first frame or audio chunk to any hosted service, Flare displays a clear disclosure naming the exact destination.

---

## Safety

- **Windows Credential Manager:** Secrets are encrypted per-user via Win32 CredWrite/CredRead and passed in-memory only to the local brain (never plaintext JSON, never argv).
- **HMAC-SHA256 Owner Proof:** Every launch generates a random loopback token so no rogue process on localhost can impersonate Flare's brain.
- **Password Protection:** Windows UIA `IsPassword` elements and all descendants are strictly skipped and refused.
- **Hard Command Deny List:** Destructive shell commands (`rm -rf`, `sudo`, PowerShell `del`, `format`, `iex`, `-enc`) remain blocked even when interactive confirmations are turned off.
- **Instant Human Override:** Moving your mouse, pressing any key, or tapping **`Esc × 2`** halts active tasks and continuous scrolling immediately.
- **Windows UAC Note:** Standard non-elevated Windows hooks cannot intercept `Esc × 2` while an Administrator (UAC-elevated) window has focus.

See [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

---

## Shortcuts

| Shortcut | Action |
| --- | --- |
| `Alt + Space` | Toggle floating **Flare** command palette |
| `Ctrl + Shift + Space` | Push-to-Talk (hold) / Toggle Hands-Free Voice |
| `Esc × 2` | Emergency stop — halts active tasks, continuous scrolling & releases held keys |

---

## FAQ

- **Do I need an NVIDIA GPU to run Flare?**
  No! Flare runs smoothly on standard Windows laptops with integrated graphics (Intel UHD / Iris / AMD Radeon) using the **Free Cloud Pack** (`Gemini`, `NVIDIA NIM` cloud, `Groq`, `OpenRouter`). Local GPU is only needed if you choose to host large vision models in Ollama.
- **What happens if Google Gemini's free tier hits rate limits (`429`)?**
  Add a free backup key for **Groq**, **OpenRouter**, or **NVIDIA NIM** in **Settings → Providers**. Flare detects `429`/quota errors automatically and fails over to your next free provider without stopping.
- **Can I use hands-free voice if I only have an NVIDIA NIM key?**
  Yes! Click **Drop Buddy** (or press `Ctrl + Shift + Space`) — Flare automatically switches to **Hands-Free VAD** using offline `Windows SAPI` (or free Groq Whisper if added) and executes commands through NVIDIA NIM.
- **Does Flare talk out loud over my YouTube videos or calls?**
  No — Flare is **silent action-first** by default (`Speak replies aloud` is off). You can turn spoken replies on anytime in **Settings → Audio**.
- **Does it work with Roman Urdu / Hinglish / multilingual voice commands?**
  Yes! Commands like *"youtube m 0.8 ki speed m continuous scroll kr"*, *"scroll band karo"*, *"whatsapp open kr"*, or *"gmail open kr k email send kr"* work natively.

---

## Roadmap

- [x] Native Windows 10/11 Tauri v2 app with Dark & Light themes
- [x] Free Cloud Pack (`Gemini`, `NVIDIA NIM`, `Groq`, `OpenRouter`) + auto-failover + live vision model discovery
- [x] `gemini-live-1` realtime voice + Universal Hands-Free VAD (`Groq Whisper` / `Windows SAPI`)
- [x] 60 Hz native Win32 continuous smooth scrolling + instant takeover stop
- [x] Foreground Windows UIA + 2-pass precision grounding
- [ ] Multi-monitor cursor & window targeting improvements
- [ ] Signed Windows installer & Winget package (`winget install aliaftab-tech.Flare`)
- [ ] Local bundled Whisper ONNX option for one-click offline multilingual voice

---

## Contributing

Contributions, bug reports, and pull requests are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for local build and test instructions.

```powershell
# Run Rust workspace tests (protocol, core, windows, windows-app, safety gate)
$env:CARGO_TARGET_DIR = "C:\ft"
cargo test --manifest-path clients\Cargo.toml

# Build & typecheck frontend
cd clients\windows-app; npm run build
```

---

## License

Created and maintained for Windows by **Ali Aftab** ([@aliaftab-tech](https://github.com/aliaftab-tech)).
Originally forked from the open-source Freefall protocol and rebuilt into a Windows-native desktop AI assistant.

Licensed under the [MIT License](LICENSE).
