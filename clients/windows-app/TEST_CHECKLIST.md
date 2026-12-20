# Freefall for Windows — End-to-End Test Checklist

Use this checklist to verify every feature of the desktop app once you are ready to test.

## 1. Launch & Tray
- [ ] Double-click **Freefall.lnk** on Desktop (or `C:\ft\release\freefall-desktop.exe`).
- [ ] App launches cleanly with **no console window**.
- [ ] System tray icon appears; left-click toggles **Popover**, right-click shows menu (`Open`, `Toggle Live Voice`, `Stop Agent`, `Task History`, `Settings`, `Quit`).
- [ ] Launching a second instance focuses the existing app instead of starting a duplicate.

## 2. Onboarding & API Keys
- [ ] First run (or Settings → *Run onboarding again*) shows the Mac-style **Altitude gradient** onboarding hero with 6 progress bars.
- [ ] Test **Demo** mode first (no API key, no network — should never pass `--stt`).
- [ ] Add a **Gemini** or **OpenAI** API key → status shows **Stored (encrypted)** (Windows Credential Manager, zero plaintext on disk).
- [ ] Settings → *General*: verify **Dark / Light / System** theme switching updates all windows.
- [ ] Settings → *General*: test **Start Freefall on Windows login** toggle.

## 3. Safety Disclosures & Consent
- [ ] On first real run with a hosted provider, verify **"Where your data goes"** disclosure dialog lists exact services receiving screen/text/audio.
- [ ] Clicking **Drive** in Popover immediately shows **"Allow Drive mode?"** consent dialog (incl. `Esc × 2` + Admin window caveat).
- [ ] Settings → *Safety & Brain*: verify Owner proof shows **Verified (HMAC-SHA256)** and *Reset Disclosure* works.

## 4. Compact Drop Buddy & Voice Modes
- [ ] Press **`Alt+Space`** → compact Drop Buddy (`34px` teardrop + `24px` pill) appears bottom-center.
- [ ] **Live Duplex Voice:** Speak naturally → concentric coral rings pulse with mic level → AI responds aloud through speakers (`VoiceOut`).
- [ ] **Push-to-Talk (`Ctrl+Shift+Space`):** Hold to speak, release to transcribe & run.
- [ ] Verify Settings → *Voice & Audio* shows **Live Mic Level** bar moving while speaking.

## 5. Desktop Control, Confirmations & Private Mode
- [ ] **Drive mode:** Run *"Open Notepad and type hello from Freefall"* → verify clean typing, no dropped/repeated chars.
- [ ] **Takeover:** Move mouse or press a key mid-action → agent pauses immediately.
- [ ] **Emergency Stop:** Press **`Esc` twice** within 1 second → agent stops, releases held keys, hides overlay.
- [ ] **Confirm Pill:** Trigger a risky action (e.g. close/delete shortcut) → verify floating countdown pill auto-denies at `0 s` if untouched; **Cancel** blocks; **Now** executes.
- [ ] **Private Mode:** Select `Background`, pick `Notepad` from dropdown → confirm only Notepad is targeted.

## 6. Guide Overlay, History & Routines
- [ ] **Guide mode:** Verify transparent click-through overlay renders highlights without blocking mouse clicks, and auto-hides after TTL / `Esc × 2`.
- [ ] **Task History:** Open **History** from Popover footer → verify tasks grouped under `Today` / `Yesterday` / `Earlier`, search filters live.
- [ ] **Saved Routines:** Click **Save routine** on a task → switch to **Routines** tab → click **Run** and **Delete**.

## 7. Shutdown & Packaging
- [ ] Click **Quit** from Popover or Tray → verify zero lingering `freefall-desktop.exe` or `python.exe` processes in Task Manager.
- [ ] Installer ready at `C:\ft\release\bundle\nsis\Freefall_0.3.0_x64-setup.exe`.
- [ ] For a clean PC without Python, run `clients/windows-app/packaging/build-desktop-installer.ps1 -HostPython python` to stage the signed embeddable Python 3.13 `brain\` folder alongside `freefall-desktop.exe`.
