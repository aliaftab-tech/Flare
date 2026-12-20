import { useEffect, useState } from "react";
import { ShieldCheck, X } from "lucide-react";
import { DropBuddy } from "../components/DropBuddy";
import { api, applyTheme, type SessionSnapshot } from "../lib/tauri";

/**
 * Confirmation Pill (exact match to `freefall-app-confirm-light.png`)
 * and one-time Drive Mode Consent modal.
 */
export function Confirm() {
  const [snap, setSnap] = useState<SessionSnapshot | null>(null);
  const [remaining, setRemaining] = useState<number>(0);

  useEffect(() => {
    api.getSettings().then((s) => applyTheme(s.theme)).catch(() => {});
    api.getSnapshot().then((s) => {
      setSnap(s);
      if (s.pending_confirm) {
        setRemaining(Math.ceil(s.pending_confirm.countdown_s));
      }
    });
    const un = api.onSnapshot((s) => {
      setSnap(s);
      if (s.pending_confirm) {
        setRemaining(Math.ceil(s.pending_confirm.countdown_s));
      }
    });
    return () => {
      un.then((fn) => fn());
    };
  }, []);

  const confirm = snap?.pending_confirm;
  const disclosure = snap?.disclosure_needed && !confirm ? snap.disclosure_needed : null;
  const driveConsent = snap?.drive_consent_needed && !confirm && !disclosure;

  useEffect(() => {
    if (!confirm) return;
    if (remaining <= 0) {
      api.replyConfirm(confirm.confirm_id, false).catch(() => {});
      return;
    }
    const t = setInterval(() => setRemaining((r) => Math.max(0, r - 1)), 1000);
    return () => clearInterval(t);
  }, [confirm?.confirm_id, remaining]);

  // Allow instant Enter = Approve / Escape = Cancel on the confirmation pill.
  useEffect(() => {
    if (!confirm) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Enter") {
        e.preventDefault();
        api.replyConfirm(confirm.confirm_id, true).catch(() => {});
      } else if (e.key === "Escape") {
        e.preventDefault();
        api.replyConfirm(confirm.confirm_id, false).catch(() => {});
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [confirm?.confirm_id]);

  if (disclosure) {
    return (
      <div className="w-full h-full p-2 bg-transparent">
        <div
          className="w-full h-full rounded-[18px] p-5 flex flex-col justify-between ff-card-shadow"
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
          className="w-full h-full rounded-[18px] p-5 flex flex-col justify-between ff-card-shadow"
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

            <ul className="mt-4 space-y-2 text-[12.5px] leading-relaxed" style={{ color: "var(--ff-ink2)" }}>
              <li>• Screen frames and voice go only to your configured AI provider.</li>
              <li>
                • Press <kbd className="px-1.5 py-0.5 rounded font-mono text-[11px] border" style={{ borderColor: "var(--ff-hairline-strong)" }}>Esc</kbd> twice to stop everything immediately.
              </li>
              <li>• Moving your mouse or typing interrupts the agent automatically.</li>
              <li style={{ color: "var(--ff-hold)" }}>
                • Note: Esc × 2 cannot reach Flare while an Administrator window has focus.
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
    const total = Math.max(1, confirm.countdown_s);
    const ratio = Math.max(0, Math.min(1, remaining / total));
    const radius = 14;
    const circ = 2 * Math.PI * radius;
    const offset = circ * (1 - ratio);

    return (
      <div className="w-full h-full flex flex-col items-center justify-center p-2 bg-transparent">
        <div className="-mb-3 z-10 pointer-events-none">
          <DropBuddy state="paused" size={32} />
        </div>
        {/* Exact macOS Confirm Pill: [30 ring] Summary  in 30 s | Cancel  Now */}
        <div
          className="h-[52px] pl-2.5 pr-3 rounded-full flex items-center gap-3 ff-card-shadow border max-w-full"
          style={{
            background: "var(--ff-pill-bg)",
            borderColor: "var(--ff-hairline-strong)",
            color: "var(--ff-ink)",
          }}
        >
          {/* Countdown SVG ring */}
          <div className="relative w-9 h-9 shrink-0 flex items-center justify-center">
            <svg width="36" height="36" className="-rotate-90">
              <circle
                cx="18"
                cy="18"
                r={radius}
                fill="none"
                stroke="var(--ff-hairline-strong)"
                strokeWidth="2.5"
              />
              <circle
                cx="18"
                cy="18"
                r={radius}
                fill="none"
                stroke="var(--ff-hold)"
                strokeWidth="2.5"
                strokeDasharray={circ}
                strokeDashoffset={offset}
                strokeLinecap="round"
              />
            </svg>
            <span className="absolute text-[11px] font-bold font-mono tabular-nums">
              {remaining}
            </span>
          </div>

          <span className="text-[13.5px] font-semibold truncate max-w-[175px]">
            {confirm.summary}
          </span>
          <span className="text-[12px] whitespace-nowrap" style={{ color: "var(--ff-ink3)" }}>
            in {remaining} s
          </span>

          <span className="w-[1px] h-5" style={{ background: "var(--ff-hairline-strong)" }} />

          <button
            type="button"
            onClick={() => api.replyConfirm(confirm.confirm_id, false)}
            className="px-3 h-[30px] rounded-full text-[12.5px] font-semibold cursor-pointer"
            style={{ background: "var(--ff-surface-sunken)", color: "var(--ff-ink)" }}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => api.replyConfirm(confirm.confirm_id, true)}
            className="px-2.5 h-[30px] rounded-full text-[12.5px] font-semibold cursor-pointer hover:underline"
            style={{ color: "var(--ff-canopy)" }}
          >
            Now
          </button>
        </div>
      </div>
    );
  }

  return null;
}
