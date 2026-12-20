import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import {
  ArrowUp,
  ChevronDown,
  Clock,
  Mic,
  Mouse,
  Paperclip,
  RefreshCw,
  Settings as SettingsIcon,
  Square,
} from "lucide-react";
import { DropMark } from "../components/DropBuddy";
import {
  api,
  applyTheme,
  formatElapsed,
  MODE_INFO,
  type AppMode,
  type AppSettings,
  type SessionSnapshot,
  type TargetApp,
} from "../lib/tauri";

const MODES: AppMode[] = ["dry-run", "background", "drive", "guide"];

// Symmetrical waveform envelope matching Image 1's elegant coral bars
const WAVE_ENV = [
  0.06, 0.08, 0.12, 0.18, 0.28, 0.16, 0.36, 0.24, 0.52, 0.34, 0.72, 1.0,
  0.48, 0.66, 0.32, 0.44, 0.22, 0.30, 0.18, 0.13, 0.09, 0.06,
];

/**
 * Main Floating Command Palette Launcher — designed to match Image 1.
 * Real translucent glass surface (no baked wallpaper), draggable header,
 * borderless multiline input, live coral voice waveform, single Mode dropdown.
 */
export function Popover() {
  const [snap, setSnap] = useState<SessionSnapshot | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [apps, setApps] = useState<TargetApp[]>([]);
  const [task, setTask] = useState("");
  const [micLevel, setMicLevel] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const [modeOpen, setModeOpen] = useState(false);
  const [closing, setClosing] = useState(false);
  const [focused, setFocused] = useState(true);
  const [nowMs, setNowMs] = useState(Date.now());

  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    api.getSnapshot().then(setSnap).catch(() => {});
    api.getSettings().then((s) => {
      setSettings(s);
      applyTheme(s.theme);
    }).catch(() => {});
    api.listTargetApps().then(setApps).catch(() => {});

    const unSnap = api.onSnapshot((s) => {
      setSnap(s);
      api.getSettings().then((st) => applyTheme(st.theme)).catch(() => {});
    });
    const unMic = api.onMicLevel(setMicLevel);
    const unOpen = api.onLauncherOpened(() => {
      setClosing(false);
      setModeOpen(false);
      api.getSettings().then((s) => {
        setSettings(s);
        applyTheme(s.theme);
      }).catch(() => {});
      setTimeout(() => inputRef.current?.focus(), 40);
    });
    const unClose = api.onLauncherClosing(() => setClosing(true));

    // Focus immediately on initial mount.
    setTimeout(() => inputRef.current?.focus(), 60);

    return () => {
      unSnap.then((fn) => fn());
      unMic.then((fn) => fn());
      unOpen.then((fn) => fn());
      unClose.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    if (!snap?.current_task) return;
    const t = setInterval(() => setNowMs(Date.now()), 500);
    return () => clearInterval(t);
  }, [snap?.current_task?.id]);

  // Close mode dropdown when clicking outside.
  useEffect(() => {
    if (!modeOpen) return;
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setModeOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [modeOpen]);

  // Auto-grow multiline textarea smoothly.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "40px";
    el.style.height = `${Math.min(108, el.scrollHeight)}px`;
  }, [task]);

  const updateSettings = async (patch: Partial<AppSettings>) => {
    if (!settings) return;
    const next = { ...settings, ...patch };
    setSettings(next);
    applyTheme(next.theme);
    setErr(null);
    try {
      await api.saveSettings(next);
    } catch (e) {
      setErr(String(e));
    }
  };

  const handleSelectMode = (m: AppMode) => {
    setModeOpen(false);
    if (m === "drive" && !settings?.drive_consent) {
      api.requestDriveConsent().catch(() => {});
    }
    if (m === "background") {
      api.listTargetApps().then(setApps).catch(() => {});
    }
    updateSettings({ mode: m });
  };

  const handleToggleLive = async () => {
    setErr(null);
    try {
      await api.toggleLiveVoice();
    } catch (e) {
      setErr(String(e));
    }
  };

  const submitTask = async () => {
    const trimmed = task.trim();
    if (!trimmed) {
      await handleToggleLive();
      return;
    }
    setErr(null);
    setTask("");
    try {
      // Hide Launcher immediately so it never blocks screenshots or steals keyboard
      // focus from the target app (WhatsApp, Chrome, etc.), and show top-center Drop Buddy.
      await api.hideWindow("popover");
      await api.openWindow("orb").catch(() => {});
      await api.sendTextTask(trimmed);
    } catch (error) {
      setErr(String(error));
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    submitTask();
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitTask();
    } else if (e.key === "Escape") {
      if (modeOpen) {
        setModeOpen(false);
      } else {
        api.hideWindow("popover").catch(() => {});
      }
    }
  };

  const handleAttach = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setTask((prev) => `${prev}${prev ? " " : ""}[file: ${file.name}] `);
    inputRef.current?.focus();
    e.target.value = "";
  };

  const buddy = snap?.buddy_state ?? "idle";
  const isListening = snap?.live_on || snap?.ptt_active || false;
  const isSpeaking = snap?.agent_speaking ?? false;
  const activeMode = settings?.mode ?? "drive";
  const currentTask = snap?.current_task;

  const statusDot =
    buddy === "error"
      ? "var(--ff-cutaway)"
      : buddy === "paused"
        ? "var(--ff-hold)"
        : isListening || buddy === "thinking" || buddy === "working"
          ? "var(--ff-canopy)"
          : "var(--ff-landed)";

  const statusLabel =
    snap?.pending_confirm
      ? "Waiting"
      : isSpeaking
        ? "Speaking"
        : isListening
          ? "Listening"
          : buddy === "thinking"
            ? "Thinking"
            : buddy === "working"
              ? "Working"
              : buddy === "error"
                ? "Error"
                : buddy === "paused"
                  ? "Paused"
                  : "Ready";

  const hotkeyLabel = (settings?.live_hotkey || "Alt+Space").replace(/\+/g, " + ");

  return (
    <div className="w-full h-full flex flex-col bg-transparent select-none">
      {/* Main Horizontal Floating Command Palette (solid matte dark surface) */}
      <form
        onSubmit={handleSubmit}
        className={`w-full h-full rounded-[16px] ff-glass-launcher flex flex-col justify-between overflow-visible relative ${
          closing ? "ff-launcher-exit" : "ff-launcher-enter"
        }`}
        style={{ color: "var(--ff-ink)" }}
      >
        {/* Header — draggable, no native title bar */}
        <header className="drag-region h-[46px] px-6 pt-1.5 flex items-center justify-between shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <DropMark size={24} />
            <span className="text-[15px] font-semibold tracking-[-0.01em]" style={{ color: "var(--ff-ink)" }}>
              Flare
            </span>
            <span className="w-[1px] h-[16px]" style={{ background: "var(--ff-hairline-strong)" }} />
            <div className="flex items-center gap-2 text-[13px] font-normal" style={{ color: "var(--ff-ink2)" }}>
              <span
                className={`w-[7.5px] h-[7.5px] rounded-full ${isListening || buddy === "thinking" || buddy === "working" ? "ff-dot-pulse" : ""}`}
                style={{ background: statusDot }}
              />
              <span>{statusLabel}</span>
            </div>
          </div>

          <div className="no-drag flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => api.openWindow("history")}
              className="w-8 h-8 rounded-full flex items-center justify-center ff-hover active:scale-95 transition-all cursor-pointer"
              style={{ color: "var(--ff-ink2)" }}
              title="Task History"
            >
              <Clock className="w-[17px] h-[17px]" strokeWidth={1.65} />
            </button>
            <button
              type="button"
              onClick={() => api.openWindow("settings")}
              className="w-8 h-8 rounded-full flex items-center justify-center ff-hover active:scale-95 transition-all cursor-pointer"
              style={{ color: "var(--ff-ink2)" }}
              title="Settings"
            >
              <SettingsIcon className="w-[17px] h-[17px]" strokeWidth={1.65} />
            </button>
          </div>
        </header>

        {/* Center Command Input + Coral Voice Waveform */}
        <div className="px-6 pt-1 pb-3 flex items-center gap-4 min-h-[76px]">
          <div className="flex-1 min-w-0 flex items-center relative">
            {/* Custom prominent coral caret matching Image 1 when empty & focused */}
            {task.length === 0 && focused && (
              <span
                className="ff-caret w-[2.5px] h-[34px] rounded-full mr-2 shrink-0 pointer-events-none"
                style={{ background: "var(--ff-canopy)" }}
              />
            )}
            <textarea
              ref={inputRef}
              rows={1}
              value={task}
              onChange={(e) => setTask(e.target.value)}
              onKeyDown={handleKeyDown}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              placeholder="What should I do?"
              className="w-full bg-transparent border-0 outline-none resize-none text-[27px] font-light tracking-[-0.02em] leading-[36px] placeholder:opacity-65 overflow-y-auto"
              style={{
                color: "var(--ff-ink)",
                caretColor: task.length === 0 ? "transparent" : "var(--ff-canopy)",
              }}
            />
          </div>

          {/* Symmetrical Coral Voice Waveform (reacts to live mic_level) */}
          <button
            type="button"
            onClick={handleToggleLive}
            className="h-[46px] px-1 flex items-center gap-[3.5px] shrink-0 cursor-pointer focus:outline-none"
            title={isListening ? "Stop live voice" : "Start live voice"}
          >
            {WAVE_ENV.map((env, i) => {
              const liveBoost = isSpeaking
                ? 0.85
                : isListening
                  ? Math.max(0.28, micLevel * 1.15)
                  : 0.72;
              const h = Math.max(2, Math.round(env * 36 * liveBoost));
              return (
                <span
                  key={i}
                  className={isListening || isSpeaking ? "rounded-full transition-all duration-75" : "ff-wave-bar rounded-full"}
                  style={{
                    width: "2.2px",
                    height: `${h}px`,
                    background:
                      env > 0.45
                        ? "var(--ff-canopy)"
                        : "rgba(255, 112, 92, 0.58)",
                    animationDelay: `${(i % 7) * 0.16}s`,
                    opacity: env < 0.1 ? 0.35 : 0.92,
                  }}
                />
              );
            })}
          </button>
        </div>

        {/* Inline compact status / error strip when a task is active */}
        {(err || snap?.last_error) && (
          <div className="px-6 pb-2 text-[11.5px] truncate" style={{ color: "var(--ff-cutaway)" }}>
            {err || snap?.last_error}
          </div>
        )}
        {currentTask && (
          <div
            className="mx-6 mb-2 px-3 py-1.5 rounded-xl flex items-center justify-between gap-2 text-[12px] border"
            style={{ background: "var(--ff-card-bg)", borderColor: "var(--ff-hairline)" }}
          >
            <span className="truncate" style={{ color: "var(--ff-ink)" }}>{currentTask.title}</span>
            <div className="flex items-center gap-2 shrink-0">
              <span className="font-mono text-[11px]" style={{ color: "var(--ff-ink3)" }}>
                {formatElapsed(nowMs - currentTask.started_ms)}
              </span>
              <button
                type="button"
                onClick={() => api.stopAll().catch(() => {})}
                className="px-2 py-0.5 rounded-full text-[11px] font-medium flex items-center gap-1 cursor-pointer"
                style={{ background: "rgba(255,91,115,0.18)", color: "var(--ff-cutaway)" }}
              >
                <Square className="w-2.5 h-2.5 fill-current" /> Stop
              </button>
            </div>
          </div>
        )}

        {/* Thin translucent horizontal separator */}
        <div className="h-[1px] mx-0" style={{ background: "var(--ff-hairline)" }} />

        {/* Bottom Toolbar (Image 1) */}
        <div className="h-[52px] px-5 flex items-center justify-between shrink-0 relative">
          <div className="flex items-center gap-2.5">
            {/* Single Mode Dropdown */}
            <div className="relative" ref={menuRef}>
              <button
                type="button"
                onClick={() => setModeOpen((o) => !o)}
                className="h-[32px] px-2.5 rounded-lg flex items-center gap-2 text-[13.5px] font-normal ff-hover transition-colors cursor-pointer"
                style={{ color: "var(--ff-ink)" }}
              >
                <Mouse className="w-[16px] h-[16px]" strokeWidth={1.6} style={{ color: "var(--ff-ink2)" }} />
                <span>{MODE_INFO[activeMode].title}</span>
                <ChevronDown className="w-3.5 h-3.5" style={{ color: "var(--ff-ink2)" }} />
              </button>

              {modeOpen && (
                <div
                  className="absolute bottom-[40px] left-0 w-[356px] rounded-2xl p-1.5 z-50 ff-glass-launcher"
                  style={{ borderColor: "var(--ff-hairline-strong)" }}
                >
                  <div className="grid grid-cols-2 gap-1">
                    {MODES.map((m) => {
                      const selected = activeMode === m;
                      return (
                        <button
                          key={m}
                          type="button"
                          onClick={() => handleSelectMode(m)}
                          className="px-2.5 py-1.5 rounded-xl text-left transition-colors ff-hover cursor-pointer"
                          style={{
                            background: selected ? "var(--ff-canopy-soft)" : undefined,
                          }}
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span className="text-[12.5px] font-medium" style={{ color: selected ? "var(--ff-canopy)" : "var(--ff-ink)" }}>
                              {MODE_INFO[m].title}
                            </span>
                            {m === "drive" && !settings?.drive_consent && (
                              <span className="text-[9.5px]" style={{ color: "var(--ff-hold)" }}>Consent</span>
                            )}
                          </div>
                          <div className="text-[10.5px] mt-0.5 leading-tight line-clamp-2" style={{ color: "var(--ff-ink2)" }}>
                            {MODE_INFO[m].note}
                          </div>
                        </button>
                      );
                    })}
                  </div>

                  {/* Inline Private App picker for Background mode */}
                  {activeMode === "background" && (
                    <div className="mt-1 pt-1.5 px-1.5 border-t flex items-center gap-1" style={{ borderColor: "var(--ff-hairline)" }}>
                      <select
                        value={settings?.private_app || ""}
                        onChange={(e) =>
                          updateSettings({
                            capture_mode: e.target.value ? "private-app" : "full-screen",
                            private_app: e.target.value || null,
                          })
                        }
                        className="flex-1 min-w-0 rounded-lg px-2 py-1 text-[11.5px] border outline-none"
                        style={{
                          background: "var(--ff-glass-deep)",
                          borderColor: "var(--ff-hairline-strong)",
                          color: "var(--ff-ink)",
                        }}
                      >
                        <option value="">Target app...</option>
                        {apps.map((a) => (
                          <option key={`${a.app}-${a.pid}`} value={a.app}>{a.app}</option>
                        ))}
                      </select>
                      <button
                        type="button"
                        onClick={() => api.listTargetApps().then(setApps).catch(() => {})}
                        className="p-1 rounded hover:bg-white/10 cursor-pointer"
                        style={{ color: "var(--ff-ink2)" }}
                      >
                        <RefreshCw className="w-3 h-3" />
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>

            <span className="w-[1px] h-[18px]" style={{ background: "var(--ff-hairline-strong)" }} />

            {/* Attachment icon */}
            <input ref={fileRef} type="file" className="hidden" onChange={handleAttach} />
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className="w-8 h-8 rounded-lg flex items-center justify-center ff-hover active:scale-95 transition-all cursor-pointer"
              style={{ color: "var(--ff-ink2)" }}
              title="Attach file reference"
            >
              <Paperclip className="w-[16px] h-[16px]" strokeWidth={1.65} />
            </button>

            {/* Cute Flare Mascot + Drop Buddy button */}
            <button
              type="button"
              onClick={() => api.openWindow("orb")}
              className="h-[32px] px-2.5 rounded-lg flex items-center gap-2 text-[13.5px] font-normal ff-hover active:scale-95 transition-all cursor-pointer"
              style={{ color: "var(--ff-ink)" }}
              title="Toggle Drop Buddy pill"
            >
              <DropMark size={20} />
              <span>Drop Buddy</span>
            </button>
          </div>

          <div className="flex items-center gap-2.5">
            <span
              className="text-[11px] font-mono px-2 py-0.5 rounded-md border opacity-85"
              style={{
                borderColor: "var(--ff-hairline)",
                color: "var(--ff-ink2)",
                background: "var(--ff-surface-sunken)",
              }}
              title="Global toggle shortcut"
            >
              {hotkeyLabel}
            </span>

            {/* Microphone outline button */}
            <button
              type="button"
              onClick={handleToggleLive}
              className="w-9 h-9 rounded-full flex items-center justify-center transition-all active:scale-95 cursor-pointer"
              style={{
                background: isListening ? "var(--ff-canopy-soft)" : "transparent",
                color: isListening ? "var(--ff-canopy)" : "var(--ff-ink2)",
                border: isListening ? "1px solid rgba(255,112,92,0.5)" : "1px solid transparent",
              }}
              title={isListening ? "Stop live voice" : "Start live voice"}
            >
              <Mic className="w-[18px] h-[18px]" strokeWidth={1.65} />
            </button>

            {/* Circular orange gradient Send button with white up arrow */}
            <button
              type="submit"
              className="w-9 h-9 rounded-full ff-send-btn flex items-center justify-center text-white cursor-pointer"
              title="Send command (Enter)"
            >
              <ArrowUp className="w-[18px] h-[18px]" strokeWidth={2.2} />
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
