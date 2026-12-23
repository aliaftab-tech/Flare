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
  const pillRef = useRef<HTMLDivElement | null>(null);
  const lastSizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 });
  const resizeTimerRef = useRef<number | undefined>(undefined);

  useEffect(() => {
    api.getSnapshot().then(setSnap).catch(() => {});
    api.getSettings().then((s) => applyTheme(s.theme)).catch(() => {});
    const un1 = api.onSnapshot((s) => {
      setSnap(s);
    });
    return () => {
      un1.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    const el = pillRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const isBusy = snap?.buddy_state === "working" || snap?.buddy_state === "thinking";
    const scheduleSync = () => {
      window.clearTimeout(resizeTimerRef.current);
      resizeTimerRef.current = window.setTimeout(() => {
        const rect = el.getBoundingClientRect();
        // Snap width to stable 16px buckets with hysteresis so rapid label updates
        // ("Working..." <-> "Dragging...") NEVER vibrate the Win32 orb window!
        const rawW = Math.max(136, Math.min(244, Math.ceil(rect.width) + 18));
        const targetW = Math.ceil(rawW / 16) * 16;
        const targetH = 98;
        const prevW = lastSizeRef.current.w;
        const prevH = lastSizeRef.current.h;
        const shouldGrow = prevW === 0 || targetW > prevW + 4;
        const shouldShrink = !isBusy && prevW > 0 && prevW - targetW >= 24;
        if (shouldGrow || shouldShrink || prevH !== targetH) {
          const nextW = shouldGrow || shouldShrink ? targetW : prevW;
          lastSizeRef.current = { w: nextW, h: targetH };
          api.resizeOrb(nextW, targetH).catch(() => {});
        }
      }, 130);
    };
    scheduleSync();
    const ro = new ResizeObserver(scheduleSync);
    ro.observe(el);
    return () => {
      window.clearTimeout(resizeTimerRef.current);
      ro.disconnect();
    };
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
    <div className="w-full h-full flex flex-col items-center justify-start pt-1 pb-2 bg-transparent select-none overflow-hidden">
      <div className="flex flex-col items-center">
      {/* Floating flame mascot right above the status pill (calm, zero vibration) */}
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
        <DropBuddy state={buddyState} size={38} />
      </button>

      {/* Sleek compact matte status pill: [• Status ■] */}
      <div
        ref={pillRef}
        data-tauri-drag-region className="ff-orb drag-region mt-1 h-[28px] min-w-[118px] pl-3 pr-1.5 rounded-full flex items-center justify-between gap-2 border ff-card-shadow"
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
