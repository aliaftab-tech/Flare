import { listen } from "@tauri-apps/api/event";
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
  const [cursorVisible, setCursorVisible] = useState(false);
  const [resting, setResting] = useState(false);
  const [clicking, setClicking] = useState(false);
  const [buddyState, setBuddyState] = useState<BuddyState>("idle");

  // Refs for native 60–120 Hz requestAnimationFrame cursor interpolation (zero per-frame React re-renders!)
  const targetRef = useRef({ x: -100, y: -100 });
  const posRef = useRef({ x: -100, y: -100 });
  const buddyRef = useRef<HTMLDivElement | null>(null);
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
    });

    const home = () => {
      lastClickRef.current = false;
      setResting(true);
      const center = { x: window.innerWidth / 2, y: window.innerHeight / 2 };
      if (posRef.current.x < -50) posRef.current = { ...center };
      targetRef.current = center;
      setCursorVisible(true);
    };
    const onResize = () => {
      if (!lastClickRef.current) home();
    };
    window.addEventListener("resize", onResize);
    const unHome = listen("freefall:cursor-home", () => {
      window.clearTimeout(idleTimer);
      idleTimer = window.setTimeout(home, 350);
    });
    home();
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
      // Keep the last pointer visible between steps, even when guide ink clears.
      setResting(false);
      idleTimer = window.setTimeout(home, 700);
      const dpr = window.devicePixelRatio || 1;
      const lx = Math.max(0, Math.min(window.innerWidth - 24, cur.x / dpr));
      const ly = Math.max(0, Math.min(window.innerHeight - 24, cur.y / dpr));
      // Only animate the overlay.
      if (posRef.current.x < -50) {
        posRef.current = { x: lx, y: ly };
      }
      targetRef.current = { x: lx, y: ly };
      setCursorVisible(true);

      if (cur.clicking && !lastClickRef.current) {
        setClicking(true);
        const ct = window.setTimeout(() => setClicking(false), 300);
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
      const alpha = 1 - Math.exp(-18 * dt);
      const dx = targetRef.current.x - posRef.current.x;
      const dy = targetRef.current.y - posRef.current.y;
      posRef.current.x += dx * alpha;
      posRef.current.y += dy * alpha;

      // Keep the pointing tip anchored at (pos.x, pos.y) with zero drift!
      if (buddyRef.current) {
        buddyRef.current.style.transform = `translate3d(${posRef.current.x - TIP_OFFSET_X}px, ${posRef.current.y - TIP_OFFSET_Y}px, 0)`;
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
      window.removeEventListener("resize", onResize);
      unHome.then((fn) => fn());
      unCursor.then((fn) => fn());
      window.clearTimeout(idleTimer);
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
