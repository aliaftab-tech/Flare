"""Resolve a spoken target ("the search field", "the second result") to a point.

Order, cheapest first:
1. the accessibility tree from the client (zero model cost, a few ms);
2. a grounding model on the newest frame (configurable: Gemini computer use,
   any vision model through a provider spec, or a local MLX/LM Studio server
   through `openai-compatible:` / `lmstudio:`).

The live model never sends raw coordinates it is unsure of: it names the
target and this module finds it.
"""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..capture.ring import FrameRing
from ..commands import POINTER, Command, parse_line
from ..elements import ElementStore, ElementTable
from ..providers.base import Message
from ..types import Frame

TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "field", "combobox"}
BUTTON_ROLES = {
    "AXButton",
    "AXMenuButton",
    "AXPopUpButton",
    "AXLink",
    "AXCheckBox",
    "AXRadioButton",
    "AXTab",
    "AXMenuItem",
    "button",
    "link",
    "checkbox",
    "radio",
    "tab",
    "menuitem",
}
ROLE_WORDS: dict[str, set[str]] = {
    "field": TEXT_ROLES,
    "box": TEXT_ROLES,
    "input": TEXT_ROLES,
    "textbox": TEXT_ROLES,
    "searchbox": TEXT_ROLES,
    "bar": TEXT_ROLES,
    "button": BUTTON_ROLES,
    "icon": BUTTON_ROLES,
    "link": {"AXLink", "link"},
    "checkbox": {"AXCheckBox", "checkbox"},
    "tab": {"AXTab", "AXRadioButton", "tab", "radio"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem", "menuitem", "button"},
}
ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "6th": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "last": -1,
}
STOP = {
    "the",
    "a",
    "an",
    "on",
    "in",
    "of",
    "to",
    "at",
    "for",
    "please",
    "that",
    "this",
    "it",
    "one",
    "item",
    "element",
    "named",
    "called",
    "labeled",
    "with",
    "list",
    "page",
    "screen",
    "window",
    "click",
    "open",
    "press",
    "tap",
}
# Descriptive positional / container words that models add ("Bilal chat in left sidebar",
# "Minimize button in top right of WhatsApp", "X close button on the active white browser tab")
# which are NOT part of the OS UIA element's own name. Stripping them lets OS UIA match in ~15ms
# instead of falling back to a multi-second vision API call.
CONTEXT_WORDS = {
    "left",
    "right",
    "top",
    "bottom",
    "upper",
    "lower",
    "corner",
    "side",
    "sidebar",
    "panel",
    "pane",
    "header",
    "footer",
    "toolbar",
    "titlebar",
    "active",
    "current",
    "highlighted",
    "selected",
    "white",
    "dark",
    "browser",
    "chat",
    "row",
    "conversation",
    "message",
    "entry",
    "card",
    "main",
    "whatsapp",
    "chrome",
    "edge",
    "explorer",
    "area",
    "section",
}
INTERACTIVE = (
    TEXT_ROLES
    | BUTTON_ROLES
    | {
        "AXCell",
        "AXRow",
        "AXMenuBarItem",
        "AXDisclosureTriangle",
        "AXImage",
        "AXStaticText",
        "cell",
        "row",
        "listitem",
        "treeitem",
        "slider",
        "text",
        "document",
    }
)


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


@dataclass
class Found:
    x: int
    y: int
    label: str
    via: str  # "ax" | "grounder:<name>"
    ms: float
    score: float = 1.0
    role: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "label": self.label, "via": self.via, "ms": round(self.ms, 1)}


def candidate_text(c: dict) -> str:
    return " ".join(str(c.get(k) or "") for k in ("title", "label", "placeholder", "id", "value"))


def describe(c: dict) -> str:
    name = next((c[k] for k in ("title", "label", "placeholder", "id") if c.get(k)), "")
    return f"{c.get('role', '')} '{name}'".strip()


SYNONYMS: dict[str, set[str]] = {
    "voice": {"mic", "microphone", "record", "audio"},
    "mic": {"voice", "microphone", "record", "audio"},
    "microphone": {"voice", "mic", "record", "audio"},
    "record": {"voice", "mic", "microphone"},
    "send": {"submit"},
    "attach": {"paperclip", "clip", "file"},
    "close": {"dismiss"},
}


def score_candidate(target_words: list[str], roles: set[str] | None, c: dict) -> float:
    cw = set(words(candidate_text(c)))
    if not target_words:
        s = 0.6 if roles else 0.0
    else:
        def _matches(w: str) -> bool:
            alts = SYNONYMS.get(w)
            pool = ({w} | alts) if alts else {w}
            for p in pool:
                if p in cw or any(x.startswith(p) or p.startswith(x) for x in cw if len(x) > 2):
                    return True
                # Phonetic / 1-2 char typo tolerance (e.g. "ehsan" -> "ahsan", "belal" -> "bilal")
                if len(p) >= 4 and any(
                    len(x) >= 4 and abs(len(x) - len(p)) <= 2 and SequenceMatcher(None, p, x).ratio() >= 0.78
                    for x in cw
                ):
                    return True
            return False

        hit = sum(1 for w in target_words if _matches(w))
        s = hit / len(target_words)
    role = c.get("role", "")
    if roles:
        s = s + 0.3 if role in roles else s * 0.5
    if role == "AXStaticText":
        s *= 0.8
    elif role not in INTERACTIVE:
        s *= 0.6
    if c.get("w", 1) <= 0 or c.get("h", 1) <= 0:
        s = 0.0
    return min(s, 1.0)


_CHROME_ICON_TARGETS = re.compile(
    r"\b(?:new\s+tab|close\s+tab|plus|\+|back|forward|reload|refresh|minimize|maximize|close|mic|microphone|voice|attach)\b",
    re.I,
)


def _cand_dist(c: dict, hint_px: tuple[int, int]) -> float:
    cx = c.get("x", 0) + c.get("w", 0) * 0.5
    cy = c.get("y", 0) + c.get("h", 0) * 0.5
    return ((cx - hint_px[0]) ** 2 + (cy - hint_px[1]) ** 2) ** 0.5


def match_ax(
    target: str,
    candidates: list[dict],
    threshold: float = 0.5,
    *,
    hint_px: tuple[int, int] | None = None,
    frame_size: tuple[int, int] | None = None,
) -> tuple[dict, float] | None:
    """Best AX/OCR candidate for a description, with ordinals ("second result")
    and optional visual `hint_px` tie-breaking + false-snap protection."""
    toks = words(target)
    ordinal = next((ORDINALS[t] for t in toks if t in ORDINALS), None)
    roles: set[str] | None = None
    for t in toks:
        if t in ROLE_WORDS:
            roles = (roles or set()) | ROLE_WORDS[t]
    content = [t for t in toks if t not in STOP and t not in ORDINALS and t not in ROLE_WORDS]
    core = [t for t in content if t not in CONTEXT_WORDS]
    match_words = core if core else content
    scored = [(score_candidate(match_words, roles, c), c) for c in candidates]
    scored = [(s, c) for s, c in scored if s > 0]
    if not scored:
        return None
    best = max(s for s, _ in scored)
    if best < threshold:
        return None
    if ordinal is None:
        if hint_px is not None:
            # Break near-ties (e.g. sidebar contact row vs top chat header, or
            # tab bar vs page body) by closest Euclidean distance to the model's
            # visual hint!
            near_best = [(s, c) for s, c in scored if s >= best - 0.12]
            s, c = min(near_best, key=lambda sc: (_cand_dist(sc[1], hint_px), -sc[0]))
            # False-snap guard: never hijack a chrome/icon target ("New tab" +)
            # to a random unrelated word far across the screen (e.g. YouTube Home)!
            if frame_size and frame_size[0] > 0 and frame_size[1] > 0:
                diag = (frame_size[0] ** 2 + frame_size[1] ** 2) ** 0.5
                dist = _cand_dist(c, hint_px)
                if dist > diag * 0.22 and (_CHROME_ICON_TARGETS.search(target) or s < 0.95):
                    return None
            return c, s
        # Equal matches without hint: what sits in an open menu, popover, sheet or dialog
        # wins (it is on top; the one behind may be covered), then the higher.
        s, c = max(scored, key=lambda sc: (sc[0], bool(sc[1].get("layer")), -sc[1].get("y", 0)))
        return c, s
    # Ordinals: among good matches, keep the most common role (rows of
    # results rather than the heading that also says "results"), then count
    # in reading order.
    group = [(s, c) for s, c in scored if s >= best - 0.15]
    counts: dict[str, int] = {}
    for _, c in group:
        counts[c.get("role", "")] = counts.get(c.get("role", ""), 0) + 1
    role = max(counts, key=lambda r: (counts[r], r in INTERACTIVE and r != "AXStaticText"))
    group = sorted(
        (c for _, c in group if c.get("role", "") == role), key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0))
    )
    if not group:
        return None
    i = len(group) - 1 if ordinal == -1 else ordinal - 1
    if i >= len(group):
        return None
    return group[i], best


def _fast_grounder_frame(frame: Frame, max_width: int = 1280, quality: int = 72) -> Frame:
    """Downscale large frames for faster vision grounding (~40-50% lower latency).
    Gemini outputs 0-1000 normalized coordinates, so `grid_to_frame` maps back to
    the exact full-resolution screen pixels with zero accuracy loss."""
    if frame.width <= max_width:
        return frame
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(frame.jpeg)) as base:
            nw = max_width
            nh = max(1, round(base.height * nw / base.width))
            resized = base.convert("RGB").resize((nw, nh), Image.Resampling.BILINEAR)
            buf = BytesIO()
            resized.save(buf, "JPEG", quality=quality)
        return Frame(buf.getvalue(), nw, nh, frame.t)
    except Exception:
        return frame


class ProviderGrounder:
    """Ask a vision model for one `click X Y` line on the newest frame.

    Works with `gemini-computer-use:<model>` (native computer-use actions on
    a 0-999 grid, mapped back to frame pixels by the adapter), any provider
    that takes images, and local servers (MLX via `mlx_vlm.server` or LM
    Studio) through `openai-compatible:` / `lmstudio:` specs.
    """

    def __init__(self, spec: str, config):
        from ..providers import get_provider_with_fallbacks

        self.spec = spec
        self.provider = get_provider_with_fallbacks(spec, config)
        self.name = spec
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def _ask_point(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from ..commands import GRID, NORM1000, coordinate_space, grid_to_frame

        g_frame = _fast_grounder_frame(frame)
        grid = coordinate_space(self.provider) == NORM1000  # e.g. Gemini models point on a 0-1000 grid
        units = (
            f"on a 0-{GRID} grid where X is horizontal (0=left edge, {GRID}=right edge) and Y is vertical (0=top edge, {GRID}=bottom edge)"
            if grid
            else f"in {g_frame.width}x{g_frame.height} screenshot pixels (X=0..{g_frame.width - 1} left-to-right, Y=0..{g_frame.height - 1} top-to-bottom)"
        )
        prompt = (
            f"Find and click the exact visual center of: {target}.\n"
            f"Pay close attention to exact text labels, active/highlighted white tabs vs inactive tabs, and icons.\n"
            f"Remember: output X first (horizontal), then Y (vertical) {units}.\n"
            f'Reply with ONLY one line `click X Y`, or `say "not found"` if it is not visible on screen.'
        )
        msgs = [
            Message("system", "You are a precise GUI grounding model. Output ONLY `click X Y` (X horizontal first, Y vertical second). No prose."),
            Message("user", prompt),
        ]
        text = ""
        self.calls += 1
        async for chunk in self.provider.stream(msgs, images=[g_frame], max_tokens=64):
            text += chunk
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0
        for line in text.splitlines():
            if grid:
                p = parse_line(line, width=GRID + 1, height=GRID + 1)
                p = grid_to_frame(p, frame.width, frame.height) if isinstance(p, Command) else p
            else:
                p = parse_line(line, width=g_frame.width, height=g_frame.height)
                if isinstance(p, Command) and p.verb in POINTER and "x" in p.args and g_frame.width != frame.width:
                    p.args["x"] = round(int(p.args["x"]) * frame.width / g_frame.width)
                    p.args["y"] = round(int(p.args["y"]) * frame.height / g_frame.height)
            if isinstance(p, Command) and p.verb in POINTER and "x" in p.args:
                return int(p.args["x"]), int(p.args["y"])
        return None

    async def locate_unified(
        self, target: str, frame: Frame, candidates: list[dict]
    ) -> tuple[dict | None, tuple[int, int] | None]:
        """Single-shot Unified SoM + Pixel Grounder (1 API call instead of 3-4!).

        Draws numbered orange tags [1..36] over visible UIA controls and asks the VLM to:
          - reply `#N` if the target matches a numbered box (returns exact OS box center!), OR
          - reply `click X Y` directly in the SAME call if the target is visual/unlabeled
            (e.g., YouTube thumbnail, web canvas, custom icon), OR
          - reply `none` if not visible.
        """
        from ..commands import GRID, NORM1000, coordinate_space, grid_to_frame

        usable = [
            c
            for c in candidates
            if c.get("w", 0) >= 6
            and c.get("h", 0) >= 6
            and 0 <= c.get("x", -1) < frame.width
            and 0 <= c.get("y", -1) < frame.height
        ]
        if len(usable) < 2:
            return None, None
        usable.sort(key=lambda c: (round(c.get("y", 0) / 10), c.get("x", 0)))
        usable = usable[:36]
        try:
            from io import BytesIO
            from PIL import Image, ImageDraw

            with Image.open(BytesIO(frame.jpeg)) as base:
                scale = min(1.0, 1280.0 / max(1, base.width))
                im = base.convert("RGB")
                if scale < 1.0:
                    im = im.resize((round(base.width * scale), round(base.height * scale)), Image.Resampling.BILINEAR)
                draw = ImageDraw.Draw(im)
                for idx, c in enumerate(usable, 1):
                    x0 = max(0, int(c["x"] * scale))
                    y0 = max(0, int(c["y"] * scale))
                    x1 = min(im.width - 1, int((c["x"] + c["w"]) * scale))
                    y1 = min(im.height - 1, int((c["y"] + c["h"]) * scale))
                    draw.rectangle([x0, y0, x1, y1], outline=(255, 114, 70), width=2)
                    tag = str(idx)
                    tw = max(16, 7 * len(tag) + 6)
                    th = 14
                    tx = max(0, min(im.width - tw - 1, x0))
                    ty = max(0, y0 - th if y0 >= th else y0)
                    draw.rectangle([tx, ty, tx + tw, ty + th], fill=(255, 92, 48))
                    draw.text((tx + 3, ty + 2), tag, fill=(255, 255, 255))
                buf = BytesIO()
                im.save(buf, "JPEG", quality=72)
            som_frame = Frame(buf.getvalue(), im.width, im.height, frame.t)
        except Exception:
            return None, None

        grid = coordinate_space(self.provider) == NORM1000
        units = (
            f"0-{GRID} grid (X left-to-right, Y top-to-bottom)"
            if grid
            else f"{frame.width}x{frame.height} pixels (X left-to-right, Y top-to-bottom)"
        )
        legend = "\n".join(
            f"#{i}: {describe(c)}" for i, c in enumerate(usable, 1) if describe(c)
        )
        prompt = (
            f"Locate: {target!r}.\n"
            f"Labeled orange boxes:\n{legend[:1100]}\n\n"
            f"Rules:\n"
            f"- If a numbered orange box matches, reply ONLY `#N` (e.g. `#7`).\n"
            f"- Otherwise, if the target is visible elsewhere on screen, reply ONLY `click X Y` in {units}.\n"
            f"- If not visible, reply `none`."
        )
        msgs = [
            Message(
                "system",
                "You are a fast, pinpoint GUI grounder. Reply with ONLY `#N`, `click X Y`, or `none`. No prose.",
            ),
            Message("user", prompt),
        ]
        text = ""
        self.calls += 1
        async for chunk in self.provider.stream(msgs, images=[som_frame], max_tokens=48):
            text += chunk
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0

        m = re.search(r"#\s*(\d+)", text)
        if m:
            pick = int(m.group(1))
            if 1 <= pick <= len(usable):
                return usable[pick - 1], None

        for line in text.splitlines():
            if grid:
                p = parse_line(line, width=GRID + 1, height=GRID + 1)
                p = grid_to_frame(p, frame.width, frame.height) if isinstance(p, Command) else p
            else:
                p = parse_line(line, width=som_frame.width, height=som_frame.height)
                if isinstance(p, Command) and p.verb in POINTER and "x" in p.args and som_frame.width != frame.width:
                    p.args["x"] = round(int(p.args["x"]) * frame.width / som_frame.width)
                    p.args["y"] = round(int(p.args["y"]) * frame.height / som_frame.height)
            if isinstance(p, Command) and p.verb in POINTER and "x" in p.args:
                return None, (int(p.args["x"]), int(p.args["y"]))
        return None, None

    async def locate_som(
        self, target: str, frame: Frame, candidates: list[dict]
    ) -> dict | None:
        picked, _ = await self.locate_unified(target, frame, candidates)
        return picked

    async def _refine_zoom(self, target: str, frame: Frame, pt: tuple[int, int]) -> tuple[int, int]:
        """Pass 2 Zoom-Crop precision refinement ONLY for genuinely tiny pixel targets."""
        if (
            frame.width >= 640
            and frame.height >= 400
            and re.search(
                r"(\+|\b(x|close|new\s*tab|plus|checkbox|toggle|minimize|minimise|maximize|maximise)\b)",
                target,
                re.I,
            )
        ):
            try:
                from io import BytesIO
                from PIL import Image

                with Image.open(BytesIO(frame.jpeg)) as im:
                    cw, ch = min(360, im.width), min(240, im.height)
                    x0 = max(0, min(im.width - cw, pt[0] - cw // 2))
                    y0 = max(0, min(im.height - ch, pt[1] - ch // 2))
                    patch = im.crop((x0, y0, x0 + cw, y0 + ch)).convert("RGB")
                    buf = BytesIO()
                    patch.save(buf, "JPEG", quality=90)
                sub_frame = Frame(buf.getvalue(), cw, ch, frame.t)
                refined = await self._ask_point(target, sub_frame)
                if refined is not None:
                    return x0 + refined[0], y0 + refined[1]
            except Exception:
                pass
        return pt

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        return await self._ask_point(target, frame)


AxQuery = Callable[[], Awaitable[list[dict] | None]]
AX_POLL_S = 0.25


class Resolver:
    """Tiers: AX fuzzy match (free, ms) -> a choice question over the numbered
    AX table (Decisions API, text only) -> pixel grounder on the frame."""

    def __init__(
        self,
        ax_query: AxQuery | None,
        grounder: ProviderGrounder | None,
        frame: Callable[[], Frame | None],
        chooser=None,
        max_choices: int = 40,
        *,
        elements: ElementStore | None = None,
        ring: FrameRing | None = None,
    ):
        self.ax_query = ax_query
        self.elements = elements
        self.ring = ring  # a changed frame wakes a pending AX retry
        self.grounder = grounder
        self.frame = frame
        self.chooser = chooser  # a Decider; None disables the choice tier
        self.max_choices = max_choices
        self.stats = {"ax": 0, "ax_choice": 0, "som": 0, "grounder": 0, "miss": 0}
        # Frame-scoped 0 ms UIA element cache: reuse candidates when the screen frame
        # has not advanced, avoiding redundant IPC roundtrips during chained commands.
        self._ax_cache_seq: int | None = None
        self._ax_cache_t: float = 0.0
        self._ax_cache_cands: list[dict] | None = None

    def invalidate_cache(self) -> None:
        self._ax_cache_seq = None
        self._ax_cache_cands = None

    @property
    def last_candidate_count(self) -> int | None:
        """Number of UIA/OCR elements seen in the most recent local lookup, or None."""
        return len(self._ax_cache_cands) if self._ax_cache_cands is not None else None

    def _found(self, c: dict, via: str, t0: float, score: float) -> Found:
        return Found(
            int(c["x"] + c["w"] / 2),
            int(c["y"] + c["h"] / 2),
            describe(c),
            via,
            (time.perf_counter() - t0) * 1000,
            score,
            c.get("role", ""),
        )

    async def _choose(self, target: str, cands: list[dict]) -> dict | None:
        from ..decide.base import Question

        usable = [c for c in cands if c.get("w", 0) > 0 and c.get("h", 0) > 0][: self.max_choices]
        if not usable:
            return None
        # Reading order, numbered, so "second" and "below X" are answerable.
        usable.sort(key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0)))
        options = [
            f"{i + 1}. {describe(c)}" + (f" = {c['value'][:40]!r}" if c.get("value") else "")
            for i, c in enumerate(usable)
        ]
        options.append("none of these")
        q = Question(
            name="target",
            kind="choice",
            instructions=f"Elements of the app on screen, in reading order (top to bottom). Which one does the user mean by: {target!r}?",
            options=options,
        )
        try:
            async with asyncio.timeout(6):
                answers = await self.chooser.decide([q])
        except Exception:
            return None
        a = answers[0] if answers else None
        if a is None or not a.choice or a.choice == "none of these":
            return None
        p = (a.probabilities or {}).get(a.choice, a.confidence if a.confidence is not None else 1.0)
        if p is not None and p < 0.4:
            return None
        return usable[options.index(a.choice)] if a.choice in options else None

    async def _matching_table(self, target: str, previous: ElementTable | None) -> None:
        while True:
            previous = await self.elements.next_table(previous)
            if match_ax(target, list(previous.elements.values())):
                return

    async def _wait_for_retry(self, target: str, previous: ElementTable | None, delay: float, seq: int) -> None:
        """Wait up to `delay` for a reason to query AX again: a pushed table
        that matches (never act on its coordinates) or a changed screen frame
        after `seq` (public #71: the control usually appears with the frame,
        so the retry runs then instead of at the end of a fixed delay)."""
        waits = []
        if self.elements is not None:
            waits.append(self._matching_table(target, previous))
        if self.ring is not None:
            waits.append(self.ring.wait_for(lambda f: f.seq > seq and f.changed, timeout=delay))
        if not waits:
            await asyncio.sleep(delay)
            return
        tasks = [asyncio.ensure_future(w) for w in waits]
        try:
            # The table can be truncated or the client may not push one: the delay still bounds the wait.
            await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def find_local(
        self,
        target: str,
        *,
        hint_px: tuple[int, int] | None = None,
        frame_size: tuple[int, int] | None = None,
    ) -> Found | None:
        """Fast local-only lookup (OS UIA + native WinRT OCR, ~15-80ms, zero cloud calls)."""
        if self.ax_query is None:
            return None
        t0 = time.perf_counter()
        seq = self.ring.seq if self.ring is not None else 0
        now_mono = time.perf_counter()
        if (
            seq > 0
            and self._ax_cache_seq == seq
            and self._ax_cache_cands is not None
            and (now_mono - self._ax_cache_t) < 2.0
        ):
            cands = self._ax_cache_cands
        else:
            cands = await self.ax_query()
            if cands is not None and seq > 0:
                self._ax_cache_seq = seq
                self._ax_cache_t = time.perf_counter()
                self._ax_cache_cands = cands
        if not cands:
            return None
        m = match_ax(target, cands, hint_px=hint_px, frame_size=frame_size)
        if m:
            c, s = m
            self.stats["ax"] += 1
            return self._found(c, "ax", t0, s)
        return None

    async def find(self, target: str, *, wait_s: float = 1.5) -> Found | None:
        """AX first (retrying briefly: the element may be about to appear),
        then the grounder."""
        t0 = time.perf_counter()
        deadline = t0 + wait_s
        cands: list[dict] | None = None
        while self.ax_query is not None:
            # A table can arrive while the client is answering ax.query.
            previous = self.elements.latest if self.elements is not None else None
            seq = self.ring.seq if self.ring is not None else 0  # a frame during the query wakes the retry
            now_mono = time.perf_counter()
            if (
                seq > 0
                and self._ax_cache_seq == seq
                and self._ax_cache_cands is not None
                and (now_mono - self._ax_cache_t) < 2.0
            ):
                cands = self._ax_cache_cands
            else:
                cands = await self.ax_query()
                if cands is not None and seq > 0:
                    self._ax_cache_seq = seq
                    self._ax_cache_t = time.perf_counter()
                    self._ax_cache_cands = cands
            if cands is None:  # client cannot answer AX queries
                break
            m = match_ax(target, cands)
            if m:
                c, s = m
                self.stats["ax"] += 1
                return self._found(c, "ax", t0, s)
            if self.elements is None and (self.grounder is not None or self.ring is None):
                # Full-screen foreground UIA lookup already ran once; do not burn
                # 1.5s retrying 6x when the target is visual (e.g. thumbnail/web UI).
                break
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            await self._wait_for_retry(target, previous, min(AX_POLL_S, remaining), seq)
        frame = self.frame()
        # Only run text-only chooser if we don't have a visual grounder; when a grounder
        # IS available, `locate_unified` sees BOTH the screenshot AND numbered UIA boxes
        # in ONE single fast API call (saving 1-2 full roundtrips!).
        if cands and self.chooser is not None and (self.grounder is None or frame is None):
            c = await self._choose(target, cands)
            if c is not None:
                self.stats["ax_choice"] += 1
                return self._found(c, "ax+choice", t0, 0.8)
        if self.grounder is not None and frame is not None:
            # Tier 2 (FAST 1-SHOT): Unified Set-of-Mark + Pixel Grounder.
            # Returns EITHER an exact OS UIA box (#N) OR direct visual coordinates (click X Y)
            # in ONE single fast API call (no double-VLM zoom chaining!).
            unified_ran = False
            if cands and len(cands) >= 2 and hasattr(self.grounder, "locate_unified"):
                try:
                    async with asyncio.timeout(7.5):
                        picked, pt = await self.grounder.locate_unified(target, frame, cands)
                    unified_ran = True
                except Exception:
                    picked, pt = None, None
                if picked is not None:
                    self.stats["som"] += 1
                    return self._found(picked, f"som:{self.grounder.name}", t0, 0.94)
                if pt is not None:
                    self.stats["grounder"] += 1
                    return Found(
                        pt[0], pt[1], target, f"grounder:{self.grounder.name}", (time.perf_counter() - t0) * 1000, 0.85
                    )
            # Tier 3: Direct visual pixel grounding only when unified SoM didn't run
            # (e.g. <2 UIA boxes or transient error). Never waste another 7-15s if unified
            # already inspected the full frame and answered `none`.
            if not unified_ran:
                try:
                    async with asyncio.timeout(7.5):
                        pt = await self.grounder.locate(target, frame)
                except Exception:
                    pt = None
                if pt:
                    self.stats["grounder"] += 1
                    return Found(
                        pt[0], pt[1], target, f"grounder:{self.grounder.name}", (time.perf_counter() - t0) * 1000, 0.75
                    )
        self.stats["miss"] += 1
        return None
