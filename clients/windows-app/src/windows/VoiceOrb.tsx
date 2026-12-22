import { useEffect, useRef, useState } from "react";
import { DropBuddy } from "../components/DropBuddy";
import { api, applyTheme, type BuddyState, type SessionSnapshot } from "../lib/tauri";

/**
 * Compact top-center floating Drop Buddy + sleek matte status pill
 * (restores the classic floating flame mascot above `[• Listening ■]`,
 * dynamically sized to hug the visible pill so invisible margins never block
 * adjacent browser tabs).
 */
export function VoiceOrb() {
  const [snap, setSnap] = useState<SessionSnapshot | null>(null);
  const [micLevel, setMicLevel] = useState(0);
  const pillRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const lastSizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 });

  useEffect(() => {
    api.getSnapshot().then(setSnap).catch(() => {});
    api.getSettings().then((s) => applyTheme(s.theme)).catch(() => {});
    const un1 = api.onSnapshot((s) => {
      setSnap(s);
    });
    const un2 = api.onMicLevel(setMicLevel);
    return () => {
      un1.then((fn) => fn());
      un2.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    const el = pillRef.current;
    const wrap = contentRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const sync = () => {
      const rect = el.getBoundingClientRect();
      const wrapRect = wrap ? wrap.getBoundingClientRect() : null;
      const targetW = Math.max(118, Math.min(244, Math.ceil(rect.width) + 14));
      // Measure actual rendered height + generous shadow breathing room so the bottom
      // of the pill is NEVER clipped at any Windows DPI scaling (100%–200%).
      const measuredH = wrapRect ? Math.ceil(wrapRect.height) + 12 : 96;
      const targetH = Math.max(92, Math.min(108, measuredH));
      if (Math.abs(targetW - lastSizeRef.current.w) >= 3 || Math.abs(targetH - lastSizeRef.current.h) >= 2) {
        lastSizeRef.current = { w: targetW, h: targetH };
        api.resizeOrb(targetW, targetH).catch(() => {});
      }
    };
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    if (wrap) ro.observe(wrap);
    return () => ro.disconnect();
  }, [snap?.label, snap?.detail, snap?.buddy_state, snap?.live_on, snap?.ptt_active]);

  const rawState = (snap?.buddy_state ?? "idle") as BuddyState;
  const liveOn = snap?.live_on ?? false;
  const pttOn = snap?.ptt_active ?? false;
  const agentSpeaking = snap?.agent_speaking ?? false;
  const active =
    liveOn || pttOn || agentSpeaking || rawState === "thinking" || rawState === "working";

  const buddyState: BuddyState =
    rawState === "error"
      ? "error"
      : agentSpeaking
        ? "working"
        : liveOn || pttOn
          ? "listening"
          : rawState;

  const rawLabel = (snap?.label ?? "").trim();
  const hasDescriptiveAction =
    rawLabel.length > 0 &&
    !/^(ready|idle|working|thinking|listening|paused|done|error)$/i.test(rawLabel) &&
    !rawLabel.toLowerCase().includes("unknown event");

  const statusText = hasDescriptiveAction
    ? rawLabel
    : rawState === "error"
      ? (snap?.last_error && !snap.last_error.toLowerCase().includes("unknown event")
          ? snap.last_error.slice(0, 26)
          : "Ready")
      : agentSpeaking
        ? "Speaking..."
        : rawState === "thinking"
          ? snap?.detail
            ? `${snap.detail.slice(0, 24)}...`
            : "Thinking..."
          : rawState === "working"
            ? snap?.detail
              ? `${snap.detail.slice(0, 24)}...`
              : "Working..."
            : liveOn || pttOn
              ? "Listening"
              : rawState === "done"
                ? "Done"
                : rawState === "paused"
                  ? "Paused"
                  : "Ready";

  const dotColor =
    rawState === "error"
      ? "var(--ff-cutaway)"
      : rawState === "paused"
        ? "var(--ff-hold)"
        : rawState === "done"
          ? "var(--ff-landed)"
          : active
            ? "var(--ff-canopy)"
            : "var(--ff-landed)";

  return (
    <div className="w-full h-full flex flex-col items-center justify-start pt-1 pb-2 bg-transparent select-none">
      <div ref={contentRef} className="flex flex-col items-center">
      {/* Floating cute flame mascot right above the status pill */}
      <button
        type="button"
        onClick={() => api.toggleLiveVoice().catch(() => {})}
        onContextMenu={(e) => {
          e.preventDefault();
          api.openWindow("popover").catch(() => {});
        }}
        className="no-drag relative flex items-center justify-center cursor-pointer focus:outline-none transition-transform active:scale-95"
        title={liveOn ? "Click to stop live voice (Right-click for Launcher)" : "Click to start live voice"}
      >
        <DropBuddy state={buddyState} size={38} micLevel={micLevel} />
      </button>

      {/* Sleek compact matte status pill: [• Status ■] */}
      <div
        ref={pillRef}
        data-tauri-drag-region className="ff-orb drag-region mt-1 h-[28px] pl-3 pr-1.5 rounded-full flex items-center gap-2 border ff-card-shadow"
        style={{
          background: "var(--ff-pill-bg)",
          borderColor: active ? "rgba(255, 112, 92, 0.52)" : "var(--ff-hairline-strong)",
          color: "var(--ff-ink)",
        }}
      >
        <span
          className={`w-[6.5px] h-[6.5px] rounded-full shrink-0 ${active ? "ff-dot-pulse" : ""}`}
          style={{ background: dotColor }}
        />
        <span className="text-[12px] font-semibold tracking-[-0.01em] truncate max-w-[195px]">
          {statusText}
        </span>

        {/* Compact circular Stop / Hide button */}
        <button
          type="button"
          onClick={() => {
            if (active || snap?.active) {
              api.stopAll().catch(() => {});
            } else {
              api.hideWindow("orb");
            }
          }}
          className="no-drag w-[19px] h-[19px] rounded-full flex items-center justify-center shrink-0 transition-colors cursor-pointer"
          style={{ background: "var(--ff-hover-bg)" }}
          title={active ? "Stop (Esc × 2)" : "Hide Drop Buddy"}
        >
          <span className="w-[6.5px] h-[6.5px] rounded-[1.5px]" style={{ background: "var(--ff-ink)" }} />
        </button>
      </div>
      </div>
    </div>
  );
}
