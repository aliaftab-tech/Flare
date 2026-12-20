import { useEffect, useRef, useState } from "react";
import { ShieldCheck, X } from "lucide-react";

import { api, applyTheme, type SessionSnapshot } from "../lib/tauri";

export function Confirm() {
  const [snap, setSnap] = useState<SessionSnapshot | null>(null);
  const [remaining, setRemaining] = useState<number | null>(null);

  useEffect(() => {
    api.getSettings().then((s) => applyTheme(s.theme)).catch(() => {});
    api.getSnapshot().then((initial) => setSnap((current) => current ?? initial));
    const un = api.onSnapshot(setSnap);
    return () => { un.then((fn) => fn()); };
  }, []);

  const confirm = snap?.pending_confirm;
  const disclosure = snap?.disclosure_needed && !confirm ? snap.disclosure_needed : null;
  const driveConsent = snap?.drive_consent_needed && !confirm && !disclosure;

  const replied = useRef<string | null>(null);
  const reply = (approved: boolean) => {
    if (!confirm || replied.current === confirm.confirm_id) return;
    replied.current = confirm.confirm_id;
    api.replyConfirm(confirm.confirm_id, approved).catch(() => {
      if (replied.current === confirm.confirm_id) replied.current = null;
    });
  };

  // Frequent mic-level snapshots must not restart the consent deadline.
  useEffect(() => {
    if (!confirm) return;
    const deadline = Date.now() + confirm.countdown_s * 1000;
    const tick = () => {
      const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      setRemaining(left);
      if (!left) {
        clearInterval(timer);
        reply(false);
      }
    };
    const timer = setInterval(tick, 200);
    tick();
    return () => clearInterval(timer);
  }, [confirm?.confirm_id]);

  // Allow instant Tab / Enter = Approve and Escape = Cancel (Skydive-style inline confirm pill).
  useEffect(() => {
    if (!confirm) return;
    const onKey = (e: KeyboardEvent) => {
      if (remaining !== 0 && (e.key === "Tab" || (e.key === "Enter" && !(e.target instanceof HTMLButtonElement))) && !e.repeat) {
        e.preventDefault();
        reply(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        reply(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [confirm?.confirm_id, remaining]);

  if (disclosure) {
    return (
      <div className="w-full h-full p-2 bg-transparent">
        <div
          className="ff-dialog w-full h-full rounded-[18px] p-5 flex flex-col justify-between ff-card-shadow"
          style={{ background: "var(--ff-surface)", color: "var(--ff-ink)" }}
        >
          <div>
            <div className="flex items-center gap-3">
              <div
                className="w-10 h-10 rounded-xl flex items-center justify-center"
                style={{ background: "var(--ff-canopy-soft)", color: "var(--ff-canopy)" }}
              >
                <ShieldCheck className="w-5 h-5" />
              </div>
              <div>
                <h2 className="text-[15px] font-semibold">Where your data goes</h2>
                <p className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Confirm before Flare sends the first frame or audio
                </p>
              </div>
            </div>
            <div
              className="mt-4 p-3 rounded-xl border text-[12.5px] leading-relaxed"
              style={{
                background: "var(--ff-surface-sunken)",
                borderColor: "var(--ff-hairline)",
                color: "var(--ff-ink)",
              }}
            >
              {disclosure}
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 pt-3 border-t" style={{ borderColor: "var(--ff-hairline)" }}>
            <button
              type="button"
              onClick={() => api.acceptDisclosure(false)}
              className="px-4 py-2 rounded-lg text-[12.5px] font-medium cursor-pointer"
              style={{ background: "var(--ff-surface-sunken)", color: "var(--ff-ink)" }}
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => api.acceptDisclosure(true)}
              className="px-4 py-2 rounded-lg text-[12.5px] font-semibold text-white ff-canopy-btn cursor-pointer"
            >
              Accept & continue
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (driveConsent) {
    return (
      <div className="w-full h-full p-2 bg-transparent">
        <div
          className="ff-dialog w-full h-full rounded-[18px] p-5 flex flex-col justify-between ff-card-shadow"
          style={{ background: "var(--ff-surface)", color: "var(--ff-ink)" }}
        >
          <div>
            <div className="flex items-start justify-between">
              <div className="flex items-center gap-3">
                <div
                  className="w-10 h-10 rounded-xl flex items-center justify-center"
                  style={{ background: "var(--ff-canopy-soft)", color: "var(--ff-canopy)" }}
                >
                  <ShieldCheck className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-[15px] font-semibold">Allow Drive mode?</h2>
                  <p className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                    Flare will use your mouse and keyboard
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => api.acceptDriveConsent(false)}
                className="p-1 cursor-pointer"
                style={{ color: "var(--ff-ink3)" }}
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <ul className="mt-3 space-y-1 text-[12.5px] leading-relaxed" style={{ color: "var(--ff-ink2)" }}>
              <li>• Screen frames and voice go only to your configured AI provider.</li>
              <li>
                • Press <kbd className="px-1.5 py-0.5 rounded font-mono text-[11px] border" style={{ borderColor: "var(--ff-hairline-strong)" }}>Esc</kbd> twice to stop everything immediately.
              </li>
              <li>• Moving your mouse or typing interrupts the agent automatically.</li>
              <li style={{ color: "var(--ff-hold)" }}>
                • Esc twice may not work in administrator windows.
              </li>
            </ul>
          </div>

          <div className="flex items-center justify-end gap-2 pt-3 border-t" style={{ borderColor: "var(--ff-hairline)" }}>
            <button
              type="button"
              onClick={() => api.acceptDriveConsent(false)}
              className="px-4 py-2 rounded-lg text-[12.5px] font-medium cursor-pointer"
              style={{ background: "var(--ff-surface-sunken)", color: "var(--ff-ink)" }}
            >
              Use Dry-run
            </button>
            <button
              type="button"
              onClick={() => api.acceptDriveConsent(true)}
              className="px-4 py-2 rounded-lg text-[12.5px] font-semibold text-white ff-canopy-btn cursor-pointer"
            >
              Allow Drive mode
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (confirm) {
    const seconds = remaining ?? Math.ceil(confirm.countdown_s);
    const total = Math.max(1, confirm.countdown_s);
    const ratio = Math.max(0, Math.min(1, seconds / total));
    const radius = 9.5;
    const circ = 2 * Math.PI * radius;
    const offset = circ * (1 - ratio);
    const shortAction = confirm.summary.length > 34 ? `${confirm.summary.slice(0, 33)}…` : confirm.summary;

    return (
      <div className="w-full h-full flex items-center justify-center p-1 bg-transparent select-none">
        <div
          role="alertdialog"
          aria-labelledby="confirm-summary"
          className="flex items-center gap-2.5 pl-2.5 pr-1.5 h-[44px] max-w-full rounded-full border shadow-xl"
          style={{
            background: "rgba(17, 18, 22, 0.94)",
            borderColor: "rgba(255, 255, 255, 0.14)",
            color: "#F8F8FA",
            boxShadow: "0 10px 28px rgba(0, 0, 0, 0.42)",
          }}
        >
          {/* Compact circular countdown ring (matches Skydive's inline confirm ring) */}
          <div className="relative w-6 h-6 shrink-0 flex items-center justify-center">
            <svg width="24" height="24" className="-rotate-90">
              <circle
                cx="12"
                cy="12"
                r={radius}
                fill="none"
                stroke="rgba(255,255,255,0.18)"
                strokeWidth="2.2"
              />
              <circle
                cx="12"
                cy="12"
                r={radius}
                fill="none"
                stroke="#FF7246"
                strokeWidth="2.2"
                strokeDasharray={circ}
                strokeDashoffset={offset}
                strokeLinecap="round"
              />
            </svg>
            <span className="absolute text-[9.5px] font-semibold font-mono tabular-nums text-white/90">
              {seconds}
            </span>
          </div>

          <button
            type="button"
            onClick={() => reply(true)}
            disabled={seconds <= 0}
            className="flex items-center gap-1.5 min-w-0 text-left cursor-pointer hover:opacity-95 disabled:opacity-50"
            title="Press Tab or click to approve"
          >
            <kbd
              className="px-1.5 py-0.5 rounded text-[10.5px] font-semibold shrink-0"
              style={{
                background: "rgba(255, 114, 70, 0.22)",
                border: "1px solid rgba(255, 114, 70, 0.45)",
                color: "#FFB399",
              }}
            >
              Tab
            </kbd>
            <span id="confirm-summary" className="text-[12.5px] font-medium truncate">
              {shortAction}
            </span>
          </button>

          <button
            type="button"
            onClick={() => reply(false)}
            className="w-7 h-7 rounded-full flex items-center justify-center shrink-0 cursor-pointer hover:bg-white/10 transition-colors"
            style={{ color: "rgba(255,255,255,0.68)" }}
            title="Cancel (Esc)"
            aria-label="Cancel action"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    );
  }

  return null;
}
