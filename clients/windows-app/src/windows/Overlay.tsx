import { useEffect, useRef, useState } from "react";
import { MASCOT_HOTSPOT_X, MASCOT_HOTSPOT_Y, MascotSvg, type MascotExpression } from "../components/DropBuddy";
import { api, type BuddyState, type InkDrawDto } from "../lib/tauri";

interface DrawItem {
  id: number;
  draw: InkDrawDto;
}

interface Ripple {
  id: number;
  x: number;
  y: number;
}

interface SayBubble {
  id: number;
  fullText: string;
  shownChars: number;
  x: number;
  y: number;
}

const CURSOR_SIZE = 38;
// Exact upper-left pointing tip anchored right on the cursor hotspot!
const TIP_OFFSET_X = CURSOR_SIZE * MASCOT_HOTSPOT_X;
const TIP_OFFSET_Y = CURSOR_SIZE * MASCOT_HOTSPOT_Y;

/**
 * Transparent click-through full-screen overlay combining:
 * 1. Smooth 60–120 fps spring-interpolated flame-droplet AI cursor mascot
 *    with exact tip hotspot anchoring, blinking/expressive states, click squash
 *    & bounce, fading comet trail, and click ripple ring.
 * 2. Guide-mode `ink.draw` shapes (`rect`, `circle`, `arrow`, `line`, `text`).
 */
export function Overlay() {
  const [items, setItems] = useState<DrawItem[]>([]);
  const [ripples, setRipples] = useState<Ripple[]>([]);
  const [sayBubble, setSayBubble] = useState<SayBubble | null>(null);
  const [cursorVisible, setCursorVisible] = useState(false);
  const [resting, setResting] = useState(false);
  const [clicking, setClicking] = useState(false);
  const [buddyState, setBuddyState] = useState<BuddyState>("idle");

  // Refs for native 60–120 Hz requestAnimationFrame cursor interpolation (zero per-frame React re-renders!)
  const targetRef = useRef({ x: -100, y: -100 });
  const posRef = useRef({ x: -100, y: -100 });
  const buddyRef = useRef<HTMLDivElement | null>(null);
  const lockRingRef = useRef<HTMLDivElement | null>(null);
  const trailRefs = useRef<(HTMLDivElement | null)[]>([]);
  const historyRef = useRef<{ x: number; y: number }[]>([]);
  const lastClickRef = useRef(false);

  useEffect(() => {
    let nextId = 1;
    let rippleId = 1;
    const timers: number[] = [];
    let idleTimer: number | undefined;

    const unSnap = api.onSnapshot((snap) => {
      setBuddyState((snap.buddy_state as BuddyState) || "idle");
    });

    const unDraw = api.onInkDraw((draw) => {
      const id = nextId++;
      setItems((prev) => [...prev, { id, draw }]);
      const ttl = draw.ttl_ms ?? 3500;
      if (ttl > 0) {
        const timer = window.setTimeout(() => {
          setItems((prev) => prev.filter((item) => item.id !== id));
        }, ttl);
        timers.push(timer);
      }
    });

    const unClear = api.onInkClear(() => {
      setItems([]);
      setSayBubble(null);
    });

    // Skydive-style borderless streaming on-screen text answers (e.g., disambiguations & notices).
    let sayStreamTimer: number | undefined;
    let sayFadeTimer: number | undefined;
    let saySeq = 1;
    const unSay = api.onSayOverlay((msg) => {
      const clean = (msg.text || "").trim();
      window.clearInterval(sayStreamTimer);
      window.clearTimeout(sayFadeTimer);
      if (!clean) {
        setSayBubble(null);
        return;
      }
      const dpr = window.devicePixelRatio || 1;
      const fallbackX = Math.round(window.innerWidth * 0.5);
      const fallbackY = Math.round(Math.min(window.innerHeight * 0.42, 340));
      const rawX = typeof msg.x === "number" ? msg.x / dpr : fallbackX;
      const rawY = typeof msg.y === "number" ? msg.y / dpr - 56 : fallbackY;
      const lx = Math.max(180, Math.min(window.innerWidth - 180, rawX));
      const ly = Math.max(96, Math.min(window.innerHeight - 96, rawY));
      const id = saySeq++;
      setSayBubble({ id, fullText: clean, shownChars: 2, x: lx, y: ly });
      sayStreamTimer = window.setInterval(() => {
        setSayBubble((prev) => {
          if (!prev || prev.id !== id) return prev;
          if (prev.shownChars >= prev.fullText.length) {
            window.clearInterval(sayStreamTimer);
            return prev;
          }
          return { ...prev, shownChars: Math.min(prev.fullText.length, prev.shownChars + 2) };
        });
      }, 28);
      const holdMs = Math.max(3600, Math.min(7200, clean.length * 65 + 2200));
      sayFadeTimer = window.setTimeout(() => {
        setSayBubble((prev) => (prev && prev.id === id ? null : prev));
      }, holdMs);
    });

    // Skydive-style organic human cursor rest: 700ms after finishing an action,
    // drift a natural varied distance (110-185px) away from the clicked target
    // into open neutral screen space (NEVER returning to one robotic corner and
    // NEVER sitting on top of app toolbars/buttons like YouTube Create/Bell!).
    let restStep = 0;
    const enterRest = () => {
      lastClickRef.current = false;
      setResting(true);
      const curX = targetRef.current.x;
      const curY = targetRef.current.y;
      const w = window.innerWidth;
      const h = window.innerHeight;
      // Pick a varied organic direction away from screen edges and top toolbars
      const angles = [0.65, 2.35, -0.75, 1.35, 2.75, -2.25, 0.25, 1.95];
      const baseAngle = angles[restStep++ % angles.length] + (Math.random() - 0.5) * 0.45;
      const dist = 115 + Math.random() * 75;
      let rx = curX + Math.cos(baseAngle) * dist;
      let ry = curY + Math.sin(baseAngle) * dist;
      // Keep strictly inside the neutral mid-screen safe band (never top toolbar!)
      const minX = Math.round(w * 0.18);
      const maxX = Math.round(w * 0.80);
      const minY = Math.round(Math.max(150, h * 0.26));
      const maxY = Math.round(h * 0.76);
      rx = Math.max(minX, Math.min(maxX, rx));
      ry = Math.max(minY, Math.min(maxY, ry));
      targetRef.current = { x: Math.round(rx), y: Math.round(ry) };
    };

    const unCursor = api.onCursor((cur) => {
      window.clearTimeout(idleTimer);
      if (!cur.active) {
        lastClickRef.current = false;
        historyRef.current = [];
        setClicking(false);
        setCursorVisible(false);
        posRef.current = { x: -100, y: -100 };
        return;
      }
      setResting(false);
      idleTimer = window.setTimeout(enterRest, 700);
      const dpr = window.devicePixelRatio || 1;
      const lx = Math.max(0, Math.min(window.innerWidth - 4, cur.x / dpr));
      const ly = Math.max(0, Math.min(window.innerHeight - 4, cur.y / dpr));
      if (posRef.current.x < -50) {
        posRef.current = { x: lx, y: ly };
      }
      targetRef.current = { x: lx, y: ly };
      setCursorVisible(true);

      if (cur.clicking && !lastClickRef.current) {
        setClicking(true);
        const ct = window.setTimeout(() => setClicking(false), 260);
        timers.push(ct);

        const id = rippleId++;
        setRipples((prev) => [...prev.slice(-4), { id, x: lx, y: ly }]);
        const t = window.setTimeout(() => {
          setRipples((prev) => prev.filter((r) => r.id !== id));
        }, 420);
        timers.push(t);
      }
      lastClickRef.current = cur.clicking;
    });

    // Native 60–120+ fps damped smoothing anchored strictly at the mascot's pointing tip.
    let raf = 0;
    let lastTime = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000));
      lastTime = now;
      const alpha = 1 - Math.exp(-26 * dt);
      const dx = targetRef.current.x - posRef.current.x;
      const dy = targetRef.current.y - posRef.current.y;
      posRef.current.x += dx * alpha;
      posRef.current.y += dy * alpha;

      // Keep the pointing tip anchored at (pos.x, pos.y) with zero drift!
      if (buddyRef.current) {
        buddyRef.current.style.transform = `translate3d(${posRef.current.x - TIP_OFFSET_X}px, ${posRef.current.y - TIP_OFFSET_Y}px, 0)`;
      }

      // Subtle Skydive-style target lock indicator while Ghost Cursor glides toward destination
      if (lockRingRef.current) {
        const dist = Math.hypot(dx, dy);
        if (dist > 14 && targetRef.current.x > -20) {
          lockRingRef.current.style.opacity = "0.75";
          lockRingRef.current.style.transform = `translate3d(${targetRef.current.x - 8}px, ${targetRef.current.y - 8}px, 0) scale(1)`;
        } else {
          lockRingRef.current.style.opacity = "0";
          lockRingRef.current.style.transform = `translate3d(${targetRef.current.x - 8}px, ${targetRef.current.y - 8}px, 0) scale(0.55)`;
        }
      }

      // Soft fading comet trail following behind the body center
      historyRef.current.unshift({ x: posRef.current.x + 14, y: posRef.current.y + 14 });
      if (historyRef.current.length > 6) historyRef.current.pop();
      for (let i = 0; i < trailRefs.current.length; i++) {
        const el = trailRefs.current[i];
        const p = historyRef.current[Math.min(i + 1, historyRef.current.length - 1)];
        if (el && p) {
          el.style.transform = `translate3d(${p.x}px, ${p.y}px, 0) scale(${1 - i * 0.14})`;
        }
      }

      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);

    return () => {
      window.cancelAnimationFrame(raf);
      unSnap.then((fn) => fn());
      unDraw.then((fn) => fn());
      unClear.then((fn) => fn());
      unSay.then((fn) => fn());
      unCursor.then((fn) => fn());
      window.clearTimeout(idleTimer);
      window.clearInterval(sayStreamTimer);
      window.clearTimeout(sayFadeTimer);
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, []);

  const num = (p: Record<string, number | string | boolean>, k: string, d = 0) =>
    typeof p[k] === "number" ? (p[k] as number) : d;

  const expression: MascotExpression = clicking ? "clicking" : buddyState;

  return (
    <div className="w-screen h-screen bg-transparent pointer-events-none overflow-hidden relative">
      {/* Guide mode ink.draw layer */}
      <svg className="w-full h-full absolute inset-0">
        <defs>
          <marker
            id="ff-arrow-head"
            markerWidth="10"
            markerHeight="10"
            refX="7"
            refY="3.5"
            orient="auto"
          >
            <polygon points="0 0, 8 3.5, 0 7" fill="#FF7246" />
          </marker>
        </defs>
        {items.map(({ id, draw }) => {
          const color = draw.color || "#FF7246";
          const p = draw.params || {};
          switch (draw.shape) {
            case "rect":
              return (
                <rect
                  key={id}
                  x={num(p, "x")}
                  y={num(p, "y")}
                  width={num(p, "w", num(p, "width", 80))}
                  height={num(p, "h", num(p, "height", 40))}
                  rx={8}
                  fill="none"
                  stroke={color}
                  strokeWidth={3}
                  style={{ filter: `drop-shadow(0 0 6px ${color})` }}
                />
              );
            case "circle":
              return (
                <circle
                  key={id}
                  cx={num(p, "x", num(p, "cx"))}
                  cy={num(p, "y", num(p, "cy"))}
                  r={num(p, "r", num(p, "radius", 28))}
                  fill="none"
                  stroke={color}
                  strokeWidth={3}
                  style={{ filter: `drop-shadow(0 0 6px ${color})` }}
                />
              );
            case "line":
              return (
                <line
                  key={id}
                  x1={num(p, "x1")}
                  y1={num(p, "y1")}
                  x2={num(p, "x2")}
                  y2={num(p, "y2")}
                  stroke={color}
                  strokeWidth={3}
                  strokeLinecap="round"
                />
              );
            case "arrow":
              return (
                <line
                  key={id}
                  x1={num(p, "x1")}
                  y1={num(p, "y1")}
                  x2={num(p, "x2")}
                  y2={num(p, "y2")}
                  stroke={color}
                  strokeWidth={3}
                  strokeLinecap="round"
                  markerEnd="url(#ff-arrow-head)"
                />
              );
            case "text":
              return (
                <text
                  key={id}
                  x={num(p, "x")}
                  y={num(p, "y")}
                  fill={color}
                  fontSize={16}
                  fontWeight={600}
                  fontFamily="Segoe UI, system-ui, sans-serif"
                  style={{ filter: "drop-shadow(0 1px 4px rgba(0,0,0,0.75))" }}
                >
                  {String(p.text ?? "")}
                </text>
              );
            default:
              return null;
          }
        })}
      </svg>

      {/* Skydive-style borderless streaming on-screen text answer */}
      {sayBubble && (
        <div
          className="absolute pointer-events-none select-none px-3.5 py-1.5 rounded-full transition-opacity duration-300"
          style={{
            left: sayBubble.x,
            top: sayBubble.y,
            transform: "translate(-50%, -50%)",
            maxWidth: "min(480px, 72vw)",
            background: "rgba(18, 19, 24, 0.78)",
            backdropFilter: "blur(10px)",
            border: "1px solid rgba(255, 255, 255, 0.14)",
            boxShadow: "0 8px 24px rgba(0, 0, 0, 0.34)",
            color: "#F8F8FA",
            fontSize: 14,
            fontWeight: 500,
            lineHeight: 1.35,
          }}
        >
          <span>{sayBubble.fullText.slice(0, sayBubble.shownChars)}</span>
          <span
            className="inline-block align-middle ml-1.5 w-2 h-2 rounded-full"
            style={{
              background: "#FF7246",
              opacity: sayBubble.shownChars < sayBubble.fullText.length ? 1 : 0.65,
            }}
          />
        </div>
      )}

      {/* Subtle target-lock ring showing exact click landing spot mid-glide */}
      <div
        ref={lockRingRef}
        className="absolute top-0 left-0 w-4 h-4 rounded-full pointer-events-none will-change-transform transition-opacity duration-150"
        style={{
          opacity: 0,
          border: "1.5px solid rgba(255, 114, 70, 0.85)",
          background: "rgba(255, 114, 70, 0.14)",
          boxShadow: "0 0 10px rgba(255, 114, 70, 0.45)",
        }}
      />

      {/* Click ripple rings */}
      {ripples.map((r) => (
        <span
          key={r.id}
          className="ff-click-ripple absolute w-7 h-7 rounded-full border-2 border-[#FF7246]"
          style={{ left: r.x, top: r.y }}
        />
      ))}

      {/* Subtle warm fading trail */}
      {cursorVisible && !resting &&
        [0, 1, 2, 3, 4].map((i) => (
          <div
            key={i}
            ref={(el) => {
              trailRefs.current[i] = el;
            }}
            className="absolute top-0 left-0 w-1.5 h-1.5 rounded-full pointer-events-none will-change-transform"
            style={{
              background: "rgba(255, 138, 66, 0.42)",
              opacity: 0.48 - i * 0.085,
              filter: "blur(0.5px)",
            }}
          />
        ))}

      {/* Cute flame-droplet AI cursor mascot — tip anchored to exact hotspot */}
      <div
        ref={buddyRef}
        className="absolute top-0 left-0 pointer-events-none will-change-transform transition-opacity duration-300"
        style={{
          opacity: cursorVisible ? (resting ? 0.92 : 1) : 0,
          filter: "drop-shadow(0 1px 1px rgba(39, 14, 6, 0.32)) drop-shadow(0 4px 6px rgba(168, 54, 22, 0.24))",
        }}
      >
        <MascotSvg
          size={CURSOR_SIZE}
          expression={expression}
          clicking={clicking}
          idPrefix="ff-live-cur"
        />
      </div>
    </div>
  );
}
