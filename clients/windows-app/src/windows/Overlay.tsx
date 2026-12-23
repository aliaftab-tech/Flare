import { useEffect, useMemo, useRef, useState } from "react";
import { MASCOT_HOTSPOT_X, MASCOT_HOTSPOT_Y, MascotSvg, type MascotExpression } from "../components/DropBuddy";
import { placeNoteBoxes, reduceNoteBoxes, type NoteBoxInput } from "../lib/overlayLayout";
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
  const [notes, setNotes] = useState<NoteBoxInput[]>([]);
  const [viewport, setViewport] = useState(() => ({ width: window.innerWidth, height: window.innerHeight }));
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
    const noteTimers = new Map<string, number>();
    let idleTimer: number | undefined;

    const onResize = () => setViewport({ width: window.innerWidth, height: window.innerHeight });
    window.addEventListener("resize", onResize);

    const unSnap = api.onSnapshot((snap) => {
      setBuddyState((snap.buddy_state as BuddyState) || "idle");
    });

    const unDraw = api.onInkDraw((draw) => {
      const p = draw.params || {};
      // Structured on-screen answer boxes (`show_note`) routed cleanly through the existing overlay.
      if (draw.shape === "text" && p.kind === "note") {
        const op = String(p.op || "show");
        const noteId = String(p.id || `note_${nextId++}`);
        const prevTimer = noteTimers.get(noteId);
        if (prevTimer !== undefined) {
          window.clearTimeout(prevTimer);
          noteTimers.delete(noteId);
        }
        if (op === "dismiss") {
          setNotes((prev) => reduceNoteBoxes(prev, { op: "dismiss", id: noteId }));
          return;
        }
        const scale = typeof p.scale === "number" && p.scale > 0 ? p.scale : window.devicePixelRatio || 1;
        const note: NoteBoxInput = {
          id: noteId,
          title: typeof p.title === "string" ? p.title : "",
          text: typeof p.text === "string" ? p.text : "",
          x: typeof p.x === "number" ? p.x : Math.round(window.innerWidth * scale * 0.65),
          y: typeof p.y === "number" ? p.y : Math.round(window.innerHeight * scale * 0.3),
          anchorX: typeof p.anchor_x === "number" ? p.anchor_x : undefined,
          anchorY: typeof p.anchor_y === "number" ? p.anchor_y : undefined,
          scale,
          color: draw.color || "#FF7246",
          ttlMs: draw.ttl_ms ?? 45000,
          updatedAt: Date.now(),
        };
        setNotes((prev) => reduceNoteBoxes(prev, { op: op === "update" ? "update" : "show", note }));
        if (note.ttlMs > 0) {
          const t = window.setTimeout(() => {
            noteTimers.delete(noteId);
            setNotes((prev) => reduceNoteBoxes(prev, { op: "dismiss", id: noteId }));
          }, note.ttlMs);
          noteTimers.set(noteId, t);
        }
        return;
      }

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
      noteTimers.forEach((t) => window.clearTimeout(t));
      noteTimers.clear();
      setItems([]);
      setNotes([]);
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
      // Skydive-style default placement: centered cleanly below Flare's top-center indicator
      const fallbackY = 114;
      const rawX = typeof msg.x === "number" ? msg.x / dpr : fallbackX;
      const rawY = typeof msg.y === "number" ? msg.y / dpr - 56 : fallbackY;
      const lx = Math.max(180, Math.min(window.innerWidth - 180, rawX));
      const ly = Math.max(108, Math.min(window.innerHeight - 96, rawY));
      const id = saySeq++;
      setSayBubble({ id, fullText: clean, shownChars: 4, x: lx, y: ly });
      sayStreamTimer = window.setInterval(() => {
        setSayBubble((prev) => {
          if (!prev || prev.id !== id) return prev;
          if (prev.shownChars >= prev.fullText.length) {
            window.clearInterval(sayStreamTimer);
            return prev;
          }
          return { ...prev, shownChars: Math.min(prev.fullText.length, prev.shownChars + 4) };
        });
      }, 18);
      const holdMs = Math.max(3600, Math.min(7200, clean.length * 65 + 2200));
      sayFadeTimer = window.setTimeout(() => {
        setSayBubble((prev) => (prev && prev.id === id ? null : prev));
      }, holdMs);
    });

    // Skydive-style organic human cursor rest: after 1150ms of idle, drift a gentle
    // varied distance (75-135px) away from the clicked target into open neutral space
    // (staying poised near the workspace mid-task, never wandering to a fixed corner
    // and never covering top toolbars/buttons!).
    let restStep = 0;
    const enterRest = () => {
      lastClickRef.current = false;
      setResting(true);
      const curX = targetRef.current.x;
      const curY = targetRef.current.y;
      const w = window.innerWidth;
      const h = window.innerHeight;
      // Preserve explicitly parked cursors near screen margins (e.g. "put the mouse aside"
      // while watching a video) — never pull an edge-parked cursor back into the center!
      const alreadyParkedAtEdge =
        curX <= w * 0.14 || curX >= w * 0.86 || curY <= h * 0.15 || curY >= h * 0.85;
      if (alreadyParkedAtEdge) {
        return;
      }
      const angles = [0.65, 2.35, -0.75, 1.35, 2.75, -2.25, 0.25, 1.95];
      const baseAngle = angles[restStep++ % angles.length] + (Math.random() - 0.5) * 0.45;
      const dist = 75 + Math.random() * 60;
      let rx = curX + Math.cos(baseAngle) * dist;
      let ry = curY + Math.sin(baseAngle) * dist;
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
      idleTimer = window.setTimeout(enterRest, 1150);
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
      window.removeEventListener("resize", onResize);
      unSnap.then((fn) => fn());
      unDraw.then((fn) => fn());
      unClear.then((fn) => fn());
      unSay.then((fn) => fn());
      unCursor.then((fn) => fn());
      window.clearTimeout(idleTimer);
      window.clearInterval(sayStreamTimer);
      window.clearTimeout(sayFadeTimer);
      noteTimers.forEach((t) => window.clearTimeout(t));
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, []);

  const num = (p: Record<string, number | string | boolean>, k: string, d = 0) =>
    typeof p[k] === "number" ? (p[k] as number) : d;
  const scaled = (p: Record<string, number | string | boolean>, k: string, d = 0) => {
    const s = typeof p.scale === "number" && p.scale > 0 ? p.scale : window.devicePixelRatio || 1;
    return num(p, k, d) / s;
  };

  const placedNotes = useMemo(() => placeNoteBoxes(notes, viewport), [notes, viewport]);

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
                  x={scaled(p, "x")}
                  y={scaled(p, "y")}
                  width={scaled(p, "w", num(p, "width", 80))}
                  height={scaled(p, "h", num(p, "height", 40))}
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
                  cx={scaled(p, "x", num(p, "cx"))}
                  cy={scaled(p, "y", num(p, "cy"))}
                  r={scaled(p, "r", num(p, "radius", 28))}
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
                  x1={scaled(p, "x1")}
                  y1={scaled(p, "y1")}
                  x2={scaled(p, "x2")}
                  y2={scaled(p, "y2")}
                  stroke={color}
                  strokeWidth={3}
                  strokeLinecap="round"
                />
              );
            case "arrow":
              return (
                <line
                  key={id}
                  x1={scaled(p, "x1")}
                  y1={scaled(p, "y1")}
                  x2={scaled(p, "x2")}
                  y2={scaled(p, "y2")}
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
                  x={scaled(p, "x")}
                  y={scaled(p, "y")}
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

      {/* Readable high-contrast on-screen answer boxes (click-through, non-obstructing, DPI-aware) */}
      {placedNotes.map((box) => {
        const lines = box.note.text
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter(Boolean);
        return (
          <div key={box.note.id} className="pointer-events-none select-none">
            {typeof box.anchorLogicalX === "number" && typeof box.anchorLogicalY === "number" && (
              <span
                className="absolute w-2.5 h-2.5 rounded-full pointer-events-none"
                style={{
                  left: box.anchorLogicalX - 5,
                  top: box.anchorLogicalY - 5,
                  background: box.note.color,
                  boxShadow: `0 0 0 3px rgba(16, 18, 24, 0.72), 0 0 10px ${box.note.color}`,
                }}
              />
            )}
            <div
              className="absolute pointer-events-none select-none rounded-2xl px-4 py-3 transition-all duration-200"
              style={{
                left: box.left,
                top: box.top,
                width: box.width,
                background: "rgba(15, 17, 23, 0.90)",
                backdropFilter: "blur(14px)",
                border: "1px solid rgba(255, 114, 70, 0.36)",
                boxShadow: "0 12px 32px rgba(0, 0, 0, 0.44), inset 0 1px 0 rgba(255, 255, 255, 0.08)",
                color: "#F8F9FB",
                fontFamily: "'Segoe UI Variable', 'Segoe UI', 'Nirmala UI', 'Tahoma', system-ui, sans-serif",
              }}
              dir="auto"
            >
              {box.note.title && (
                <div
                  className="text-[13px] font-semibold tracking-tight mb-1.5 flex items-center gap-1.5"
                  style={{ color: "#FF8A65" }}
                  dir="auto"
                >
                  <span
                    className="inline-block w-1.5 h-1.5 rounded-full shrink-0"
                    style={{ background: box.note.color }}
                  />
                  <span>{box.note.title}</span>
                </div>
              )}
              <div className="space-y-1 text-[13.5px] leading-[1.55] text-[#F4F5F8]" dir="auto">
                {lines.map((line, i) => {
                  const isBullet = /^[-•*]\s+/.test(line);
                  const clean = isBullet ? line.replace(/^[-•*]\s+/, "") : line;
                  return isBullet ? (
                    <div key={i} className="flex items-start gap-2" dir="auto">
                      <span className="mt-[7px] w-1.5 h-1.5 rounded-full shrink-0 bg-[#FF8A65]/85" />
                      <span>{clean}</span>
                    </div>
                  ) : (
                    <p key={i} className="m-0" dir="auto">
                      {clean}
                    </p>
                  );
                })}
              </div>
            </div>
          </div>
        );
      })}

      {/* Skydive-style borderless streaming on-screen text answer */}
      {sayBubble && (
        <div
          className="absolute pointer-events-none select-none px-4 py-2 rounded-2xl transition-opacity duration-200"
          style={{
            left: sayBubble.x,
            top: sayBubble.y,
            transform: "translate(-50%, 0)",
            maxWidth: "min(540px, 76vw)",
            whiteSpace: "pre-wrap",
            textAlign: "center",
            background: "rgba(18, 19, 24, 0.84)",
            backdropFilter: "blur(12px)",
            border: "1px solid rgba(255, 255, 255, 0.14)",
            boxShadow: "0 10px 28px rgba(0, 0, 0, 0.38)",
            color: "#F8F8FA",
            fontSize: 13.5,
            fontWeight: 500,
            lineHeight: 1.45,
            fontFamily: "'Segoe UI Variable', 'Segoe UI', 'Nirmala UI', 'Tahoma', system-ui, sans-serif",
          }}
          dir="auto"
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
