import assert from "node:assert/strict";
import {
  MAX_CONCURRENT_NOTES,
  defaultReservedRects,
  physicalToLogical,
  placeNoteBoxes,
  rectsOverlap,
  reduceNoteBoxes,
} from "./overlayLayout.ts";

// 1. Multi-monitor & DPI coordinate conversion (100%, 125%, 150%, 200%)
assert.deepEqual(physicalToLogical(1500, 900, 1.5), { x: 1000, y: 600 });
assert.deepEqual(physicalToLogical(1600, 1000, 2.0), { x: 800, y: 500 });
assert.deepEqual(physicalToLogical(960, 540, 1.0), { x: 960, y: 540 });

// 2. Two answer boxes anchored near the same region: zero overlap, zero anchor obstruction,
//    and clear of top chrome, bottom taskbar, and Drop Buddy pill!
const viewport = { width: 1280, height: 720 };
const twoBoxes = placeNoteBoxes(
  [
    {
      id: "hero",
      title: "Hero Clarity",
      text: "- Headline is clear\n- Tighten subtitle spacing",
      x: 420 * 1.5,
      y: 260 * 1.5,
      anchorX: 420 * 1.5,
      anchorY: 260 * 1.5,
      scale: 1.5,
      color: "#FF7246",
      ttlMs: 45000,
      updatedAt: 1,
    },
    {
      id: "cta",
      title: "Primary CTA",
      text: "Raise button contrast slightly against background.",
      x: 430 * 1.5,
      y: 270 * 1.5,
      anchorX: 430 * 1.5,
      anchorY: 270 * 1.5,
      scale: 1.5,
      color: "#FF7246",
      ttlMs: 45000,
      updatedAt: 2,
    },
  ],
  viewport
);

assert.equal(twoBoxes.length, 2);
const [a, b] = twoBoxes;
assert.equal(rectsOverlap(a, b, 10), false, `Boxes must not overlap: ${JSON.stringify([a, b])}`);
for (const box of twoBoxes) {
  assert.ok(box.top >= 80, `Must avoid top browser chrome: top=${box.top}`);
  assert.ok(box.top + box.height <= viewport.height - 68, `Must avoid bottom taskbar: bottom=${box.top + box.height}`);
  assert.ok(box.left >= 18 && box.left + box.width <= viewport.width - 18, `Must fit viewport horizontally`);
  for (const res of defaultReservedRects(viewport)) {
    assert.equal(rectsOverlap(box, res, 0), false, `Must not cover Drop Buddy pill`);
  }
  const anchorRect = {
    left: box.anchorLogicalX - 10,
    top: box.anchorLogicalY - 10,
    width: 20,
    height: 20,
  };
  assert.equal(rectsOverlap(box, anchorRect, 0), false, `Box ${box.note.id} must not cover its anchor`);
}

// 3. Top-edge & bottom-right corner anchors stay cleanly clamped inside safe margins
const edgeBoxes = placeNoteBoxes(
  [
    { id: "top", title: "Top", text: "Near top center pill", x: 640, y: 24, anchorX: 640, anchorY: 24, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: 1 },
    { id: "corner", title: "Corner", text: "Near bottom right", x: 1270, y: 710, anchorX: 1270, anchorY: 710, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: 2 },
  ],
  viewport
);
assert.equal(rectsOverlap(edgeBoxes[0], edgeBoxes[1], 10), false);
assert.ok(edgeBoxes[0].top >= 80);
assert.ok(edgeBoxes[1].top + edgeBoxes[1].height <= viewport.height - 68);

// 4. Reducer: show -> update in-place -> dismiss -> max-6 eviction -> clear
let state = [];
for (let i = 1; i <= MAX_CONCURRENT_NOTES + 2; i++) {
  state = reduceNoteBoxes(state, {
    op: "show",
    note: { id: `n${i}`, title: `T${i}`, text: `Body ${i}`, x: 200, y: 200, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: i },
  });
}
assert.equal(state.length, MAX_CONCURRENT_NOTES);
assert.equal(state[0].id, "n3");

state = reduceNoteBoxes(state, {
  op: "update",
  note: { id: "n4", title: "Updated", text: "New body", x: 300, y: 300, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: 99 },
});
assert.equal(state.length, MAX_CONCURRENT_NOTES);
assert.equal(state.find((n) => n.id === "n4")?.title, "Updated");

state = reduceNoteBoxes(state, { op: "dismiss", id: "n4" });
assert.equal(state.length, MAX_CONCURRENT_NOTES - 1);
assert.equal(state.find((n) => n.id === "n4"), undefined);

state = reduceNoteBoxes(state, { op: "clear" });
assert.equal(state.length, 0);

// 5. Unanchored Skydive-style written answers sit centered slightly below Flare's top indicator
//    and adapt cleanly without overlapping when a second unanchored box appears.
const unanchored = placeNoteBoxes(
  [
    { id: "ans1", title: "Explanation", text: "Error explained clearly.", x: 640, y: 120, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: 1 },
    { id: "ans2", title: "اردو وضاحت", text: "یہ خرابی نیٹ ورک کی وجہ سے ہوئی ہے۔", x: 640, y: 120, scale: 1, color: "#FF7246", ttlMs: 45000, updatedAt: 2 },
  ],
  viewport
);
assert.equal(unanchored[0].side, "below");
assert.ok(unanchored[0].top >= 108 && unanchored[0].top <= 125, `expected slightly below indicator, got top=${unanchored[0].top}`);
assert.ok(Math.abs((unanchored[0].left + unanchored[0].width / 2) - viewport.width / 2) <= 2, "first unanchored note should be centered");
assert.equal(rectsOverlap(unanchored[0], unanchored[1], 10), false, "second unanchored note must adapt without overlapping");

console.log("OVERLAY_LAYOUT_TESTS: ALL PASSED");
