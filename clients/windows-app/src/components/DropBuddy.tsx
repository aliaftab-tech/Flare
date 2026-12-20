import type { BuddyState } from "../lib/tauri";

/**
 * Freefall flame-droplet cursor mascot (exact SVG port of the master asset).
 * Tip hotspot sits at (18, 20) in the 128×128 viewBox (14.06%, 15.625%) —
 * every transform uses this origin so the pointing tip never drifts!
 */
export const MASCOT_BODY =
  "M 18 20 C 31 25, 50 34, 65 40 C 76 44, 83 37, 79 27 C 89 31, 95 40, 91 50 C 98 52, 106 60, 107 72 C 109 94, 91 112, 68 112 C 45 112, 32 95, 31 76 C 27 61, 22 40, 18 20 Z";

export const MASCOT_TUFT = "M 73 51 C 80 48, 88 41, 88 29 C 95 34, 97 44, 92 52 C 86 52, 80 51.5, 73 51 Z";
export const MASCOT_SHADE = "M 52 114 C 76 112, 100 94, 105 64 C 115 78, 108 118, 68 118 Z";

/** Hotspot offset fractions for exact pixel anchoring. */
export const MASCOT_HOTSPOT_X = 18 / 128; // 0.140625
export const MASCOT_HOTSPOT_Y = 20 / 128; // 0.15625

export type MascotExpression =
  | "idle"
  | "listening"
  | "thinking"
  | "working"
  | "paused"
  | "error"
  | "done"
  | "clicking";

function MascotFace({ expression }: { expression: MascotExpression }) {
  switch (expression) {
    case "done":
      // Happy closed eyes (^ ^) + cheerful smile
      return (
        <g fill="none" stroke="#3D1B0B" strokeLinecap="round" strokeLinejoin="round">
          <path d="M 57.5 75 Q 62.5 68 67.5 75" strokeWidth="3.2" />
          <path d="M 78.5 75 Q 83.5 68 88.5 75" strokeWidth="3.2" />
          <path d="M 66.5 82.5 Q 73 89.2 79.5 82.5" strokeWidth="3.1" />
        </g>
      );
    case "error":
      // Confused expression (uneven eyes + wavy mouth)
      return (
        <g>
          <ellipse cx="62" cy="72" rx="4.4" ry="5.6" fill="#3D1B0B" />
          <ellipse cx="84" cy="75.5" rx="3.4" ry="4.5" fill="#3D1B0B" />
          <path
            d="M 67 86 Q 70 83 73 86 T 79 85.5"
            fill="none"
            stroke="#3D1B0B"
            strokeWidth="2.9"
            strokeLinecap="round"
          />
        </g>
      );
    case "thinking":
      // Curious expression (eyes glanced slightly up-right + small 'o' smile)
      return (
        <g>
          <ellipse cx="64.5" cy="70.5" rx="3.9" ry="5.8" fill="#3D1B0B" />
          <ellipse cx="85" cy="72.5" rx="3.9" ry="5.8" fill="#3D1B0B" />
          <ellipse cx="74" cy="84.5" rx="3.1" ry="3.6" fill="#3D1B0B" />
        </g>
      );
    case "working":
      // Focused eyes (slightly wider-set compact ovals + determined small smile)
      return (
        <g>
          <rect x="58.2" y="70.5" width="8.6" height="6.8" rx="3.4" fill="#3D1B0B" />
          <rect x="79.2" y="70.5" width="8.6" height="6.8" rx="3.4" fill="#3D1B0B" />
          <path
            d="M 69 83.2 Q 73 86 77 83.2"
            fill="none"
            stroke="#3D1B0B"
            strokeWidth="3.0"
            strokeLinecap="round"
          />
        </g>
      );
    case "paused":
      // Calm resting eyes + gentle line mouth
      return (
        <g fill="none" stroke="#3D1B0B" strokeLinecap="round">
          <path d="M 58.5 74 L 66.5 74" strokeWidth="3.2" />
          <path d="M 79.5 74 L 87.5 74" strokeWidth="3.2" />
          <path d="M 69.5 84 L 76.5 84" strokeWidth="2.8" />
        </g>
      );
    case "listening":
    case "clicking":
    case "idle":
    default:
      // Default adorable oval eyes (with subtle occasional blink in idle!) + friendly smile
      return (
        <g>
          <g className={expression === "idle" ? "ff-eye-blink" : undefined}>
            <ellipse cx="62.5" cy="73.5" rx="4.2" ry="6.2" fill="#3D1B0B" />
          </g>
          <g className={expression === "idle" ? "ff-eye-blink" : undefined}>
            <ellipse cx="83.5" cy="73.5" rx="4.2" ry="6.2" fill="#3D1B0B" />
          </g>
          <path
            d="M 68.5 82.8 Q 73 87.2 77.5 82.8"
            fill="none"
            stroke="#3D1B0B"
            strokeWidth="3.2"
            strokeLinecap="round"
          />
        </g>
      );
  }
}

export function MascotSvg({
  size = 24,
  expression = "idle",
  idPrefix = "ff-m",
  clicking = false,
}: {
  size?: number;
  expression?: MascotExpression;
  idPrefix?: string;
  clicking?: boolean;
}) {
  const isError = expression === "error";
  const isPaused = expression === "paused";
  const animClass = clicking
    ? "ff-mascot-click"
    : expression === "thinking"
      ? "ff-mascot-curious"
      : isError
        ? "ff-shake"
        : "";

  // Preserve the Freefall orange-to-red identity; subtle warm shift for paused/error.
  const s0 = isError ? "#FF9F7A" : isPaused ? "#FFE082" : "#FFD469";
  const s1 = isError ? "#FF6E4E" : isPaused ? "#FFAA3B" : "#FF9B35";
  const s2 = isError ? "#F03F2E" : isPaused ? "#FF7A26" : "#FF6321";
  const s3 = isError ? "#CC2222" : isPaused ? "#E85020" : "#EC3822";

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 128 128"
      fill="none"
      className={`shrink-0 overflow-visible ${animClass}`}
      style={{
        transformOrigin: "14.06% 15.625%",
        shapeRendering: "geometricPrecision",
      }}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={`${idPrefix}-body`} x1="16" y1="18" x2="96" y2="112" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor={s0} />
          <stop offset="28%" stopColor={s1} />
          <stop offset="68%" stopColor={s2} />
          <stop offset="100%" stopColor={s3} />
        </linearGradient>
        <radialGradient id={`${idPrefix}-glow`} cx="30" cy="34" r="46" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FFE48F" stopOpacity="0.72" />
          <stop offset="60%" stopColor="#FFAE42" stopOpacity="0" />
        </radialGradient>
        <linearGradient id={`${idPrefix}-tuft`} x1="74" y1="28" x2="96" y2="54" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FF6C26" />
          <stop offset="100%" stopColor="#E53E1F" />
        </linearGradient>
        <linearGradient id={`${idPrefix}-shade`} x1="68" y1="68" x2="108" y2="108" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#E02D22" stopOpacity="0.35" />
          <stop offset="100%" stopColor="#C9221F" stopOpacity="0.88" />
        </linearGradient>
        <clipPath id={`${idPrefix}-clip`}>
          <path d={MASCOT_BODY} />
        </clipPath>
      </defs>

      {/* Warm white sticker outline */}
      <path
        d={MASCOT_BODY}
        fill="#FBF4E4"
        stroke="#FBF4E4"
        strokeWidth="11"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {/* Body */}
      <path d={MASCOT_BODY} fill={`url(#${idPrefix}-body)`} />

      <g clipPath={`url(#${idPrefix}-clip)`}>
        <ellipse cx="34" cy="36" rx="44" ry="38" fill={`url(#${idPrefix}-glow)`} />
        <path d={MASCOT_TUFT} fill={`url(#${idPrefix}-tuft)`} />
        <path d={MASCOT_SHADE} fill={`url(#${idPrefix}-shade)`} />
        {expression === "thinking" && (
          <rect
            className="ff-shimmer-bar"
            x="-20"
            y="-10"
            width="42"
            height="160"
            fill="rgba(255,255,255,0.28)"
          />
        )}
      </g>

      <MascotFace expression={expression} />
    </svg>
  );
}

/** Brand mark used in Popover header, Settings sidebar, and Onboarding hero. */
export function DropMark({ size = 20 }: { size?: number }) {
  return (
    <span
      className="inline-flex shrink-0"
      style={{ filter: "drop-shadow(0 1px 2px rgba(0,0,0,0.22))" }}
    >
      <MascotSvg size={size} expression="idle" idPrefix={`ff-dm-${size}`} />
    </span>
  );
}

/** Animated mascot buddy for states (Listening rings, Thinking, Working, Paused, Done, Error). */
export function DropBuddy({
  state = "idle",
  size = 42,
  micLevel = 0,
}: {
  state?: BuddyState;
  size?: number;
  micLevel?: number;
}) {
  const isListening = state === "listening";
  const ringScale = isListening ? 1 + Math.min(micLevel * 0.4, 0.32) : 1;

  return (
    <div
      className="relative flex items-center justify-center"
      style={{ width: size * 1.28, height: size * 1.28 }}
    >
      {isListening && (
        <>
          <span
            className="ff-ring-pulse absolute rounded-full border-[2.5px]"
            style={{
              width: size * 0.9,
              height: size * 0.9,
              borderColor: "rgba(255, 114, 70, 0.52)",
              transform: `scale(${ringScale})`,
            }}
          />
          <span
            className="ff-ring-pulse-delay absolute rounded-full border-[2.5px]"
            style={{
              width: size * 0.9,
              height: size * 0.9,
              borderColor: "rgba(255, 114, 70, 0.30)",
            }}
          />
        </>
      )}
      <span
        style={{
          filter: "drop-shadow(0 2px 10px rgba(255, 102, 42, 0.38))",
          transform: isListening ? `scale(${1 + Math.min(micLevel * 0.12, 0.1)})` : undefined,
          transition: "transform 80ms ease-out",
        }}
      >
        <MascotSvg size={size} expression={state} idPrefix={`ff-db-${state}`} />
      </span>
    </div>
  );
}
