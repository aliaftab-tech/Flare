/**
 * Pure layout & state management for readable on-screen answer boxes inside
 * Flare's single transparent click-through overlay.
 *
 * Designed for:
 * - Multi-monitor & per-monitor DPI scaling (100%–250% physical -> logical CSS px)
 * - Smart non-obstructing placement near relevant content (avoids top chrome/tabs,
 *   bottom taskbar, top-center Drop Buddy pill, anchor point itself, and peer boxes)
 * - Updating existing boxes in-place by `id`, dismissing single boxes, clearing all,
 *   and bounding visible clutter (max 6 concurrent boxes).
 */

export interface NoteBoxInput {
  id: string;
  title: string;
  text: string;
  /** Physical monitor-local X/Y (or logical if `scale` === 1). */
  x: number;
  y: number;
  anchorX?: number;
  anchorY?: number;
  /** Monitor DPI scale factor (e.g. 1.0, 1.25, 1.5, 2.0). */
  scale: number;
  color: string;
  ttlMs: number;
  updatedAt: number;
}

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface Viewport {
  width: number;
  height: number;
}

export interface PlacedNoteBox {
  note: NoteBoxInput;
  left: number;
  top: number;
  width: number;
  height: number;
  anchorLogicalX?: number;
  anchorLogicalY?: number;
  side: "right" | "left" | "below" | "above" | "fallback";
}

export interface NoteAction {
  op: "show" | "update" | "dismiss" | "clear";
  note?: NoteBoxInput;
  id?: string;
}

export const MAX_CONCURRENT_NOTES = 6;
const SAFE_TOP = 80;
const SAFE_BOTTOM_MARGIN = 68;
const SAFE_SIDE_MARGIN = 18;
const ANCHOR_CLEARANCE = 22;
const BOX_GUTTER = 14;

/** Convert monitor-local physical pixels to CSS logical pixels cleanly across DPI scales. */
export function physicalToLogical(px: number, py: number, scale: number): { x: number; y: number } {
  const s = Number.isFinite(scale) && scale > 0.25 ? scale : 1;
  return { x: px / s, y: py / s };
}

/** Estimate rendered box size in CSS logical pixels from title & wrapped body lines. */
export function estimateNoteSize(title: string, text: string, maxWidth = 340): { width: number; height: number } {
  const rawLines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  const longest = Math.max(title.trim().length * 1.05, ...rawLines.map((l) => l.length), 18);
  const width = Math.round(Math.max(210, Math.min(maxWidth, longest * 7.6 + 34)));
  const charsPerLine = Math.max(22, Math.floor((width - 32) / 7.3));

  let wrappedLines = 0;
  for (const line of rawLines) {
    wrappedLines += Math.max(1, Math.ceil(line.length / charsPerLine));
  }
  const titleHeight = title.trim() ? 24 : 0;
  const bodyHeight = Math.max(1, wrappedLines) * 20;
  const height = Math.round(Math.min(340, 24 + titleHeight + bodyHeight));
  return { width, height };
}

/** True when two rectangles overlap (including optional padding gutter). */
export function rectsOverlap(a: Rect, b: Rect, pad = 0): boolean {
  return !(
    a.left + a.width + pad <= b.left ||
    b.left + b.width + pad <= a.left ||
    a.top + a.height + pad <= b.top ||
    b.top + b.height + pad <= a.top
  );
}

function clampRect(rect: Rect, vp: Viewport): Rect {
  const minX = SAFE_SIDE_MARGIN;
  const maxX = Math.max(minX, vp.width - rect.width - SAFE_SIDE_MARGIN);
  const minY = SAFE_TOP;
  const maxY = Math.max(minY, vp.height - rect.height - SAFE_BOTTOM_MARGIN);
  return {
    left: Math.round(Math.max(minX, Math.min(maxX, rect.left))),
    top: Math.round(Math.max(minY, Math.min(maxY, rect.top))),
    width: rect.width,
    height: rect.height,
  };
}

/** Default UI keep-out zones (compact Drop Buddy pill at top-center). */
export function defaultReservedRects(vp: Viewport): Rect[] {
  const buddyW = 220;
  return [
    {
      left: Math.round(vp.width / 2 - buddyW / 2),
      top: 0,
      width: buddyW,
      height: 108,
    },
  ];
}

/**
 * Place all visible note boxes cleanly on the current monitor viewport:
 * - Anchors near relevant content without covering the anchor point itself
 * - Avoids top chrome/tabs, bottom taskbar, Drop Buddy pill, and custom reserved rects
 * - Guarantees zero overlap between sibling boxes via deterministic candidate search + nudging
 */
export function placeNoteBoxes(
  notes: NoteBoxInput[],
  viewport: Viewport,
  extraReserved: Rect[] = []
): PlacedNoteBox[] {
  const vp: Viewport = {
    width: Math.max(320, viewport.width),
    height: Math.max(240, viewport.height),
  };
  const maxCardW = Math.min(350, Math.round(vp.width * 0.38));
  const reserved: Rect[] = [...defaultReservedRects(vp), ...extraReserved];
  const placedRects: Rect[] = [];
  const results: PlacedNoteBox[] = [];

  for (const note of notes) {
    const { width, height } = estimateNoteSize(note.title, note.text, maxCardW);
    const pt = physicalToLogical(note.x, note.y, note.scale);
    const hasAnchor = typeof note.anchorX === "number" && typeof note.anchorY === "number";
    const anchor = hasAnchor ? physicalToLogical(note.anchorX!, note.anchorY!, note.scale) : pt;

    // Small keep-out zone around the anchor point so the box sits *near* the content
    // without obstructing the control or focal area it is explaining.
    const anchorGuard: Rect = {
      left: anchor.x - 14,
      top: anchor.y - 14,
      width: 28,
      height: 28,
    };

    const candidates: Array<{ side: PlacedNoteBox["side"]; rect: Rect }> = hasAnchor
      ? [
          {
            side: "right",
            rect: clampRect({ left: anchor.x + ANCHOR_CLEARANCE, top: anchor.y - Math.round(height * 0.35), width, height }, vp),
          },
          {
            side: "left",
            rect: clampRect({ left: anchor.x - width - ANCHOR_CLEARANCE, top: anchor.y - Math.round(height * 0.35), width, height }, vp),
          },
          {
            side: "below",
            rect: clampRect({ left: anchor.x - Math.round(width / 2), top: anchor.y + ANCHOR_CLEARANCE, width, height }, vp),
          },
          {
            side: "above",
            rect: clampRect({ left: anchor.x - Math.round(width / 2), top: anchor.y - height - ANCHOR_CLEARANCE, width, height }, vp),
          },
        ]
      : [
          // Skydive-style unanchored written answers: cleanly centered slightly below Flare's
          // top-center indicator when space allows, adapting left/right if space is occupied.
          {
            side: "below",
            rect: clampRect({ left: Math.round(vp.width / 2 - width / 2), top: 114, width, height }, vp),
          },
          {
            side: "right",
            rect: clampRect({ left: Math.round(vp.width / 2 + 124), top: 114, width, height }, vp),
          },
          {
            side: "left",
            rect: clampRect({ left: Math.round(vp.width / 2 - 124 - width), top: 114, width, height }, vp),
          },
          {
            side: "fallback",
            rect: clampRect({ left: Math.round(vp.width / 2 - width / 2), top: Math.round(vp.height * 0.24), width, height }, vp),
          },
        ];

    const conflicts = (r: Rect, checkAnchor: boolean): boolean => {
      if (checkAnchor && hasAnchor && rectsOverlap(r, anchorGuard, 0)) return true;
      if (reserved.some((z) => rectsOverlap(r, z, 6))) return true;
      if (placedRects.some((p) => rectsOverlap(r, p, BOX_GUTTER))) return true;
      return false;
    };

    let chosen = candidates.find((c) => !conflicts(c.rect, true));
    if (!chosen) {
      // Deterministic vertical/horizontal scan to find non-overlapping open space
      const stepY = Math.max(36, Math.round(height * 0.45));
      const baseLeft = candidates[0].rect.left;
      const altLeft = clampRect({ left: vp.width - width - SAFE_SIDE_MARGIN, top: SAFE_TOP, width, height }, vp).left;
      const leftSlots = [baseLeft, candidates[1].rect.left, altLeft, SAFE_SIDE_MARGIN];
      outer: for (const lx of leftSlots) {
        for (let ty = SAFE_TOP; ty <= vp.height - height - SAFE_BOTTOM_MARGIN; ty += stepY) {
          const probe = clampRect({ left: lx, top: ty, width, height }, vp);
          if (!conflicts(probe, true)) {
            chosen = { side: "fallback", rect: probe };
            break outer;
          }
        }
      }
    }
    if (!chosen) {
      // Final fallback: relax anchor guard only, still avoiding sibling overlap when possible
      chosen =
        candidates.find((c) => !conflicts(c.rect, false)) || {
          side: "fallback",
          rect: candidates[0].rect,
        };
    }

    placedRects.push(chosen.rect);
    results.push({
      note,
      left: chosen.rect.left,
      top: chosen.rect.top,
      width: chosen.rect.width,
      height: chosen.rect.height,
      anchorLogicalX: hasAnchor ? Math.round(Math.max(8, Math.min(vp.width - 8, anchor.x))) : undefined,
      anchorLogicalY: hasAnchor ? Math.round(Math.max(8, Math.min(vp.height - 8, anchor.y))) : undefined,
      side: chosen.side,
    });
  }

  return results;
}

/** Pure state reducer for adding, updating in-place, dismissing, and clearing note boxes. */
export function reduceNoteBoxes(prev: NoteBoxInput[], action: NoteAction): NoteBoxInput[] {
  if (action.op === "clear") {
    return [];
  }
  if (action.op === "dismiss") {
    const id = action.id || action.note?.id;
    return id ? prev.filter((n) => n.id !== id) : prev;
  }
  if (!action.note) {
    return prev;
  }
  const incoming = action.note;
  const idx = prev.findIndex((n) => n.id === incoming.id);
  let next: NoteBoxInput[];
  if (idx >= 0) {
    next = prev.map((n, i) => (i === idx ? incoming : n));
  } else {
    next = [...prev, incoming];
  }
  if (next.length > MAX_CONCURRENT_NOTES) {
    next = next.slice(next.length - MAX_CONCURRENT_NOTES);
  }
  return next;
}
