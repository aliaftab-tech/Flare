"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Freefall line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops

from .. import draw
from ..audio.utterance import is_stop
from ..commands import POINTER, VERB_ALIASES, Command, Rejected, parse_line, quote
from ..decide.base import Question
from ..types import Frame, ToolSpec
from .base import PER_MINUTE, LiveBackend, LiveEvent, Usage
from .resolve import Found, Resolver

LIVE_PROMPT = f"""You are Flare, a real-time voice-and-vision computer-use assistant on the user's {"Windows PC" if sys.platform == "win32" else "Mac"}.
You continuously hear the user's live voice and watch their desktop screen (1 FPS live video; the newest frame is always the current screen).

Operate purely through your generic computer-control tools by looking at the live screen and deciding the next step yourself:
- SCREEN-FIRST REASONING: Always inspect the live screen before acting. Understand which window, tab, or input is currently focused. Only call `open_app` when the requested app is not already visible on screen.
- VISIBLE MOUSE-FIRST INTERACTION: Always visibly move the cursor to the target before interacting. When typing into a search box, browser address bar, or text field, pass `target` and `(x, y)` directly to `type_text` (or call `click` first) so the cursor visibly moves to the field and verifies focus before typing — avoid blind keyboard shortcuts like `ctrl+l` when a visible input/address bar is on screen.
- WINDOW & TAB CONTROLS:
  - To minimize, maximize, restore, or close an app window cleanly (with real OS verification), ALWAYS call `manage_window(action="minimize"|"maximize"|"restore"|"close", target=...)` — never press `win+down` to minimize and never ask permission for routine requested window actions.
  - To open, close, switch, or reopen browser tabs cleanly (with title-change verification), use `manage_tab(action="new"|"close"|"next"|"previous"|"reopen")` (or click a specific named tab in the tab bar).
- STRICT SCOPE (DO ONLY WHAT WAS ASKED): When asked to open a contact/chat/item, click that item in the list and verify the active header/title matches the requested name — NEVER click the chat header, profile/contact info, or take extra unrequested actions, and NEVER send a message unless explicitly asked.
- CONTROLLED SCROLLING: Use small controlled `scroll(direction, amount=2)` steps for normal scroll requests; use `scroll_continuous(active=true, ...)` only when the user asks for continuous scrolling, and stop immediately on any stop request.
- CLICK ACCURACY: Pass both a short visible text label in `target` (for ~80 ms local OCR pixel lock) AND estimated `x`, `y` coordinates on a 0-1000 grid (0=top-left, 1000=bottom-right) for textless icons.
- POST-ACTION VERIFICATION & ANTI-REPEAT: Every tool returns the fresh screen state (`screen_changed`, `active_window`, `recent_steps`). Read it before choosing the next step. Never blindly repeat an action that already ran or left the screen unchanged — adjust your approach or ask the user briefly with `say(...)`.
- MESSAGE-SEND SAFETY (MANDATORY): Before sending any message, chat reply, email, or public post (clicking Send/Post or pressing Enter to send a drafted message), ALWAYS set `sends_message: true` so the user gets an explicit confirmation prompt first. If cancelled or denied, do NOT retry.
- DISAMBIGUATION & INTERRUPTION: If multiple matching items appear, ask briefly via `say(...)`. If the user interrupts or says stop, halt immediately and follow the new instruction.
- SILENT ACTION-FIRST: Understand any language naturally (English, Urdu, Roman Urdu). Act directly without narrating routine steps."""

ACT_LINE_LIMIT = 12
OUT_RATE = 24_000  # the agent's voice, PCM16 mono, to the client
# Agent voice counts as still playing this long after its estimated end:
# the client starts playing a little after the audio arrives here.
PLAYBACK_SLACK_S = 1.0
NOT_PLAYING = float("-inf")
BARGED_IN = "stopped: the user started talking over you"
HEARD_STOP = "refused: the user said stop; nothing runs until they ask again"
_SEND_TARGET_RE = re.compile(r"\b(?:send|submit|post|publish|reply)\b", re.I)

TOOLS = [
    ToolSpec(
        "click",
        "Click a visible UI element or screen point. Provide a short visible text label in `target` (if any) AND estimated `x`, `y` on a 0-1000 normalized grid (0=top-left, 1000=bottom-right). Set `sends_message=true` whenever clicking will send a message, email, or post.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Short visible text or icon description (1-3 words)."},
                "x": {"type": "integer", "description": "Horizontal coordinate 0..1000 (left to right)."},
                "y": {"type": "integer", "description": "Vertical coordinate 0..1000 (top to bottom)."},
                "button": {"type": "string", "enum": ["left", "right"], "description": "Mouse button (default left)."},
                "double": {"type": "boolean", "description": "True for double-click."},
                "sends_message": {"type": "boolean", "description": "True if this click sends a message, email, or post (triggers user confirmation)."},
            },
        },
    ),
    ToolSpec(
        "type_text",
        "Visibly focus an input field (when `target` or `x`,`y` is provided, moves the mouse there and clicks first to guarantee focus) and type text. Optionally set `submit=true` to press Enter afterwards. Set `sends_message=true` if submitting sends a message, email, or post.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Exact text to type."},
                "target": {"type": "string", "description": "Optional visible label of the input/search box to click and focus first."},
                "x": {"type": "integer", "description": "Optional 0..1000 horizontal coordinate of the input box to click first."},
                "y": {"type": "integer", "description": "Optional 0..1000 vertical coordinate of the input box to click first."},
                "submit": {"type": "boolean", "description": "True to press Enter after typing (e.g. search box)."},
                "sends_message": {"type": "boolean", "description": "True if submitting sends a message/email/post (asks user confirmation first)."},
            },
            "required": ["text"],
        },
    ),
    ToolSpec(
        "press_key",
        'Press a keyboard key or shortcut (e.g. "enter", "escape", "tab", "backspace", "ctrl+t", "ctrl+w", "alt+f4"). Never use win+down to minimize; use manage_window instead. Set `sends_message=true` if this key sends a message/email/post.',
        {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key name or chord joined with '+'."},
                "sends_message": {"type": "boolean", "description": "True if pressing this key sends a message/email/post."},
            },
            "required": ["key"],
        },
    ),
    ToolSpec(
        "manage_window",
        'Minimize, maximize, restore, or close an application window cleanly at the OS level with real state verification (genuinely minimizes maximized windows, maximizes UWP/Electron windows, and closes target windows like Spotify/Chrome). Optional `target` names a specific open window; omit for the active window.',
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["minimize", "maximize", "restore", "close"]},
                "target": {"type": "string", "description": "Optional open window/app name; omit to act on the currently active window."},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        "manage_tab",
        "Open a new browser tab, close the current tab, switch to the next/previous tab, or reopen a closed tab in the active web browser (verifies tab title change cleanly without extra permission prompts).",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["new", "close", "next", "previous", "reopen"]},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        "scroll",
        "Scroll the mouse wheel cleanly at screen position (x, y) on a 0-1000 grid (defaults to screen center 500, 500). Keep `amount` small and controlled (default 2; 1=tiny step, 2-3=normal, 5=page).",
        {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "left", "right"]},
                "amount": {"type": "integer", "description": "Controlled wheel notches 1..8 (default 2)."},
                "x": {"type": "integer", "description": "Horizontal 0..1000 (default 500)."},
                "y": {"type": "integer", "description": "Vertical 0..1000 (default 500)."},
            },
            "required": ["direction"],
        },
    ),
    ToolSpec(
        "scroll_continuous",
        "Start or stop smooth 60 Hz continuous scrolling (e.g. speed 0.8 for reading, 0.4 slow, 1.5 fast; active=false to stop).",
        {
            "type": "object",
            "properties": {
                "active": {"type": "boolean", "description": "true to start/adjust scrolling, false to stop."},
                "direction": {"type": "string", "enum": ["down", "up"]},
                "speed": {"type": "number", "description": "Speed multiplier (0.2 slow, 0.8 default, 1.5 fast)."},
            },
            "required": ["active"],
        },
    ),
    ToolSpec(
        "move_mouse",
        "Move the AI pointer to a target or 0-1000 screen point without clicking.",
        {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "target": {"type": "string"},
            },
        },
    ),
    ToolSpec(
        "drag",
        "Click and drag from (x1, y1) to (x2, y2) on a 0-1000 normalized screen grid.",
        {
            "type": "object",
            "properties": {
                "x1": {"type": "integer"},
                "y1": {"type": "integer"},
                "x2": {"type": "integer"},
                "y2": {"type": "integer"},
            },
            "required": ["x1", "y1", "x2", "y2"],
        },
    ),
    ToolSpec(
        "open_app",
        "Open or focus a desktop application, folder, or URL via the OS launcher (only when it is not already visible on screen).",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Application name, folder, or URL."},
            },
            "required": ["name"],
        },
    ),
    ToolSpec(
        "wait",
        "Wait briefly (milliseconds, max 3000) for a page or window to finish loading, then return the fresh screen state.",
        {
            "type": "object",
            "properties": {
                "ms": {"type": "integer", "description": "Wait duration in milliseconds (100..3000)."},
            },
        },
    ),
    ToolSpec(
        "say",
        "Show a brief message or disambiguation question to the user on screen.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "draw",
        'Draw visual annotations on screen without clicking (circle, arrow, step, label, answer, clear).',
        {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"}, "description": "One draw line per item."}
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "check",
        "Ask a fast visual verifier a yes/no question about the current screen.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
]

_VERB = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?([A-Za-z_]+)\b")
REF = re.compile(r'(?:(?<=^)|(?<=[\s(,]))@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)(?:\s*\[\s*(\d{1,4})\s*[,\s]\s*(\d{1,4})\s*\])?')
# Lines whose @"target" / @tN become coordinates: pointer actions, and
# Guide's `point` (it shows a place, never acts), whose target is only the
# word right after it: `point "instruction"` is text and stays verbatim.
REF_VERBS = POINTER | {"point"}
RAW_TOLERANCE_PX = 16


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    audio_s: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return False
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768 > threshold


def diff_box(
    prev: Image.Image | None, cur: Image.Image, threshold: int = 24
) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("L").resize((w, h))
    b = cur.convert("L").resize((w, h))
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if box is None:
        return 0.0, None
    sx, sy = cur.width / w, cur.height / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


QUEUED_AFTER_DENY = "skipped: an earlier action was denied, so this one did not run"

# Outcome words that mean the line did not run. They also appear inside text
# the user asked to type, so only the outcome is inspected, never the command.
_ACT_FAIL = ("denied", "error", "skipped", "busy", "refused")


def _escaped(text: str, i: int) -> bool:
    """Whether the quote at text[i] is escaped: an odd run of backslashes
    before it. quote() writes a name ending in a backslash as two backslashes
    and then the closing quote, which is not escaped."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _trailing_group(text: str) -> str | None:
    """The text inside the last balanced parenthesis group at the end of
    `text`, or None. Parentheses inside double-quoted text (element names,
    typed text; inner quotes are backslash-escaped) do not count."""
    if not text.endswith(")"):
        return None
    depth, quoted = 0, False
    for i in range(len(text) - 1, -1, -1):
        c = text[i]
        if c == '"' and not _escaped(text, i):
            quoted = not quoted
        elif quoted:
            continue
        elif c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0:
                return text[i + 1 : -1]
    return None


def act_denied(status: str) -> bool:
    """True when one `act` or `draw` result says the safety gate or the user
    denied that line: a bare `denied: ...` or the brain's trailing
    `(denied: ...)` group."""
    text = (status or "").strip()
    if text.startswith("denied"):
        return True
    return (_trailing_group(text) or "").startswith("denied")


def act_failed(status: str) -> bool:
    """True when one `act` result says that line did not run.

    A result is either a bare outcome (`busy: ...`, `denied: ...`) or a command
    plus the outcome the brain appends (`type "busy" (ok)`,
    `click 1 2 (denied: risk 1.00 (not confirmed))`).
    """
    text = (status or "").strip()
    if not text or text == "no result":
        return True
    # Only the brain's own trailing group counts: a reason can quote an
    # element name such as button "Send (ok)", which must never read as ok.
    outcome = _trailing_group(text)
    if outcome is None or not outcome.startswith((*_ACT_FAIL, "ok", "pointer ")):
        # No outcome group the brain wrote (bare "busy: ...", or a status
        # that cannot be read): fail closed, so it never lets a batch go on.
        return not text.endswith("(ok)")
    if outcome.startswith("ok"):
        return False
    if outcome.startswith("pointer "):
        kind = outcome.split()[1].rstrip(",") if len(outcome.split()) > 1 else ""
        return kind not in {"done", "pressed"}
    return outcome.startswith(_ACT_FAIL)


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.3,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 0.75,
        busy_hold_s: float = 4.0,
        burst_s: float = 3.0,
        speak: bool = False,
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit-style): the backend's max fps while the user
        # speaks or the agent acts, one frame per `idle_gap_s` otherwise.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        # For `burst_s` after an act line ran, changed frames go out at the
        # backend's `burst_fps` (public #71): the next step usually depends
        # on what the action just changed on screen.
        self.burst_s = burst_s
        # Spoken replies are opt-in: the model's voice goes to the client only
        # when it asked for it (live.start speak: true); transcripts always do.
        self.speak = speak
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self.next_ref = 1
        self.tasks: set[asyncio.Task] = set()
        self._tool_tasks: dict[str, asyncio.Task] = {}
        self._cancelled_calls: set[str] = set()
        # Answers to finished calls by id (the newest 64): a call the
        # server delivers again, after a reconnect, gets its answer again
        # and never runs a second time.
        self._answered: dict[str, dict] = {}
        self.repeated_calls = 0
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        # Bumped when an act or draw line is denied. A call queued behind the
        # denied one (waiting on act_lock) sees it change and does not run.
        self.denials = 0
        self.last_act_t: float | None = None
        self.agent_text = ""
        self.user_text = ""
        self.direct_handled = False
        self.handled_actions: set[str] = set()
        self.recent_steps: list[str] = []
        self.unchanged_streak = 0
        self.closed = False
        # Full-duplex models (gemini-live-duplex-1) send no `interrupted` and
        # cancel no tool calls: the agent does both when the user talks.
        self.duplex = getattr(backend, "full_duplex", False) is True
        self.playing_until = NOT_PLAYING  # session clock: estimated end of the voice sent
        self._barged: set[str] = set()  # call ids cancelled by a barge-in
        # Set by a spoken "stop" until the user speaks again: the agent's
        # voice is dropped and its tool calls (duplex ones come late) refused.
        self.heard_stop = False

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.backend.connect(LIVE_PROMPT, TOOLS)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
        ]

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        # A provider disconnect initiates shutdown from the event loop task itself.
        others = [t for t in self.loops if t is not asyncio.current_task()]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await self.backend.close()

    def cancel_tools(self) -> list[asyncio.Task]:
        """Cancel the running tool calls and return them, so a caller can wait
        until they have let go of the session. The calling task is left
        alone: `task stop` is itself a tool and has to finish Session.stop
        and send its reply."""
        caller = asyncio.current_task()
        cancelled = [t for t in list(self.tasks) if t is not caller and not t.done()]
        for t in cancelled:
            t.cancel()
        return cancelled

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            if voiced(pcm):
                self.last_voice_t = self.s.clock.now()
            await self.backend.send_audio(pcm, 24000)

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        fast = 1.0 / max(0.05, self.backend.max_fps)
        if self.last_act_t is not None and now - self.last_act_t < self.burst_s:
            burst = getattr(self.backend, "burst_fps", self.backend.max_fps)
            return min(fast, 1.0 / max(0.05, burst))
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        return fast if busy else max(fast, self.idle_gap_s)

    def frame_held(self, f: Frame) -> bool:
        """True while the client holds frames, or for a frame from before the
        hold cleared (Session.frame_hold): such a frame is never sent, at any
        rate. Without a session hold check, nothing counts as held."""
        hold = getattr(self.s, "frame_hold", None)
        return hold is not None and hold(f) is not None

    async def _frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f, after=last_seq: f.seq > after, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                # While the client holds frames the newest one may be stale:
                # never resend it as if it were the screen now.
                held = getattr(self.s, "frames_held", None) is not None or (f is not None and self.frame_held(f))
                if f is not None and prev is not None and idle > self.keepalive_s and not held:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake early when the user starts talking.
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))
            f = ring.newest()
            last_seq = f.seq
            if self.frame_held(f):
                self.metrics.frames_skipped += 1
                continue
            try:
                with Image.open(BytesIO(f.jpeg)) as im:
                    img = im.convert("RGB")
            except Exception:
                continue
            frac, box = diff_box(prev, img)
            if box is None:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                send, note = self._crop(f, img, box)
                self.metrics.crops_sent += 1
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                last_sent = time.monotonic()
                prev = img

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(
            buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])
        ), note

    async def _events(self) -> None:
        async for ev in self.backend.events():
            try:
                await self._on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            if ev.kind == "closed":
                if self.s.live is self:
                    await self.s.live_stop(disconnected=True)
                return

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind == "tool_call":
            if ev.call_id and (ev.call_id in self._tool_tasks or ev.call_id in self._answered):
                # The same call again (a reconnect that resends it): never a
                # second click. A running call answers when it finishes.
                self.repeated_calls += 1
                self.trace.append({"t": round(s.clock.now(), 3), "repeated_call": ev.name})
                if ev.call_id in self._answered:
                    await self._reply(ev, self._answered[ev.call_id])
                return
            if self.heard_stop:
                self.trace.append({"t": round(s.clock.now(), 3), "refused_after_stop": ev.name})
                await self._reply(ev, {"ok": False, "error": HEARD_STOP})
                return
            t = asyncio.create_task(self._tool(ev, self.user_text))
            self.tasks.add(t)
            if ev.call_id:
                self._tool_tasks[ev.call_id] = t

            def _done(task: asyncio.Task, cid: str = ev.call_id) -> None:
                self.tasks.discard(task)
                if cid:
                    self._cancelled_calls.discard(cid)
                    self._barged.discard(cid)
                    # Cancelled before it answered: still never run again.
                    self._answered.setdefault(cid, {"ok": False, "error": "cancelled"})
                    if self._tool_tasks.get(cid) is task:
                        self._tool_tasks.pop(cid, None)

            t.add_done_callback(_done)
        elif ev.kind == "tool_cancel":
            for cid in ev.args.get("ids") or ():
                cid_str = str(cid)
                task = self._tool_tasks.get(cid_str)
                if task is not None and not task.done():
                    self._cancelled_calls.add(cid_str)
                    task.cancel()
        elif ev.kind == "transcript_in":
            if not self.user_text.strip() and ev.text.strip():
                self.direct_handled = False
                self.handled_actions.clear()
                self.unchanged_streak = 0
            self.user_text = (self.user_text + ev.text) if not ev.final else ev.text
            self.trace.append({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
            # Instant stop responsiveness: if continuous scrolling or an action is active
            # and the live transcript already contains a stop command, halt immediately
            # without waiting 350-600ms for end-of-speech finalization!
            if (getattr(s, "auto_scrolling", False) or self._tool_tasks) and (
                is_stop(ev.text) or is_stop(self.user_text)
            ):
                self._interrupt_tools()
                if getattr(s, "auto_scrolling", False) and hasattr(s, "stop_auto_scroll"):
                    await s.stop_auto_scroll()
                if ev.final:
                    if self.duplex:
                        await self._spoken_stop()
                    elif hasattr(s, "stop"):
                        self.direct_handled = True
                        await s.stop()
            elif ev.final and hasattr(s, "voice_control") and not is_stop(ev.text) and await s.voice_control(ev.text):
                self.direct_handled = True
            elif ev.final and is_stop(ev.text):
                if self.duplex:
                    await self._spoken_stop()
                elif hasattr(s, "stop"):
                    self.direct_handled = True
                    await s.stop()
        elif ev.kind == "transcript_out":
            if self.heard_stop:
                return
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=False)
        elif ev.kind == "audio_out":
            if self.speak and not self.heard_stop:
                now = s.clock.now()
                self.playing_until = max(now, self.playing_until) + len(ev.audio) / 2 / OUT_RATE
                await s.emit_media(3, ev.audio)
        elif ev.kind == "activity":
            self.metrics.speech_events.append((s.clock.now(), ev.active))
            self.trace.append({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            if ev.active:
                self.user_text = ""
                self.direct_handled = False
                self.handled_actions.clear()
                self.unchanged_streak = 0
                if self.duplex:
                    self.heard_stop = False
                    await self._barge_in()
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            self._interrupt_tools()
            if getattr(s, "auto_scrolling", False):
                await s.stop_auto_scroll()
            # Discard the partial reply before either turn_complete or the next reply arrives.
            self.agent_text = ""
            self.playing_until = NOT_PLAYING
            self.metrics.interrupts += 1
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "turn_complete":
            self.user_text = ""
            if self.agent_text.strip():
                self.trace.append({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=True)
            self.agent_text = ""
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            self.metrics.errors.append(ev.text[:200])

    def _interrupt_tools(self) -> None:
        for cid, task in list(self._tool_tasks.items()):
            if not task.done():
                self._barged.add(cid)
                task.cancel()

    async def _barge_in(self) -> None:
        """The user started talking on a full-duplex backend, which sends no
        `interrupted` and cancels nothing itself: tool calls still running
        stop before their next line and answer that the user talked over
        them, and while the agent's voice is still playing the client is
        told to drop it (`interrupted`), as the server does on other models."""
        s = self.s
        self._interrupt_tools()
        if getattr(s, "auto_scrolling", False):
            await s.stop_auto_scroll()
        if s.clock.now() < self.playing_until + PLAYBACK_SLACK_S:
            self.playing_until = NOT_PLAYING
            self.agent_text = ""
            self.metrics.interrupts += 1
            self.trace.append({"t": round(s.clock.now(), 3), "barge_in": True})
            await s.emit("live.activity", who="agent", active=False, interrupted=True)

    async def _spoken_stop(self) -> None:
        """The user's whole utterance was a stop word ("stop", "arrête"...):
        stop like Esc twice (tools, a delegated job), drop the agent's queued
        voice, and refuse its tool calls until the user speaks again."""
        s = self.s
        self.heard_stop = True
        self.playing_until = NOT_PLAYING
        self.agent_text = ""
        self.trace.append({"t": round(s.clock.now(), 3), "spoken_stop": True})
        await s.emit("live.activity", who="agent", active=False, interrupted=True)
        await s.stop()

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent, transcript: str | None = None) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handler = {
            "click": self.tool_click,
            "type_text": self.tool_type_text,
            "press_key": self.tool_press_key,
            "manage_window": self.tool_manage_window,
            "manage_tab": self.tool_manage_tab,
            "scroll": self.tool_scroll,
            "move_mouse": self.tool_move_mouse,
            "drag": self.tool_drag,
            "open_app": self.tool_open_app,
            "wait": self.tool_wait,
            "act": self.tool_act,
            "scroll_continuous": self.tool_scroll_continuous,
            "find": self.tool_find,
            "check": self.tool_check,
            "say": self.tool_say,
            "task": self.tool_task,
            "draw": self.tool_draw,
        }.get(ev.name)
        acting_tools = {
            "act", "task", "click", "type_text", "press_key", "manage_window", "manage_tab", "scroll", "move_mouse", "drag", "open_app"
        }
        try:
            spoken = self.user_text if transcript is None else transcript
            words = " ".join(spoken.casefold().split()).rstrip(".!")
            if (ev.name == "task" and ev.args.get("op") in {"stop", "status"}) or (
                ev.name == "scroll_continuous" and ev.args.get("active") is False
            ):
                result = await handler(**ev.args)
            elif is_stop(spoken) or words in {"continue", "resume", "continue karo", "ruko", "pause", "pause karo"}:
                result = {"ok": True, "note": "Local voice control. Do not take any action."}
            elif getattr(self.s, "voice_paused", False):
                result = {"ok": False, "error": "Paused by user"}
            elif self.direct_handled and ev.name in (acting_tools | {"scroll_continuous"}):
                result = {"ok": True, "note": "Already handled. Wait for a new user instruction."}
            elif ev.name in acting_tools:
                # Per-turn anti-repeat guard across ALL generic acting tools: prevents
                # the model from forgetting an action just ran and repeating it blindly.
                args = ev.args
                if ev.name == "act":
                    lines = args.get("lines", [])
                    if isinstance(lines, str):
                        lines = lines.splitlines()
                    args = [line.strip() for line in lines if line.strip()]
                key = json.dumps([ev.name, args], sort_keys=True)
                if key in self.handled_actions:
                    result = {
                        "ok": True,
                        "duplicate_suppressed": True,
                        "note": "Exact same action already executed in this turn. Inspect the fresh screen or wait for new user input.",
                        "recent_steps": self.recent_steps[-3:],
                    }
                else:
                    self.handled_actions.add(key)
                    result = await handler(**ev.args)
                    if result.get("error") == QUEUED_AFTER_DENY:
                        self.handled_actions.discard(key)
            else:
                result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            if ev.call_id in self._cancelled_calls:
                self._cancelled_calls.discard(ev.call_id)
                raise
            barged = ev.call_id in self._barged
            self._barged.discard(ev.call_id)
            result = {"ok": False, "error": BARGED_IN if barged else "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        safe_args = (
            {k: (f"<redacted:{len(v)} chars>" if k == "text" and isinstance(v, str) else v) for k, v in ev.args.items()}
            if isinstance(ev.args, dict)
            else ev.args
        )
        self.metrics.tool_calls.append(
            {"t": t0, "done_t": done, "name": ev.name, "args": safe_args, "ok": bool(result.get("ok", True))}
        )
        self.trace.append(
            {"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": safe_args, "ok": bool(result.get("ok", True))}
        )
        await self._reply(ev, result)

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        if ev.call_id:
            self._answered[ev.call_id] = result
            while len(self._answered) > 64:
                self._answered.pop(next(iter(self._answered)))
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        except Exception as exc:
            self.metrics.errors.append(f"tool reply: {exc}"[:200])

    def _ref(self, found: Found) -> str:
        key = f"t{self.next_ref}"
        self.next_ref += 1
        self.refs[key] = found
        return key

    def _norm_to_px(self, x: int | float, y: int | float, frame: Frame) -> tuple[int, int]:
        gx = max(0.0, min(1000.0, float(x)))
        gy = max(0.0, min(1000.0, float(y)))
        px = max(0, min(frame.width - 1, round(gx * frame.width / 1000.0)))
        py = max(0, min(frame.height - 1, round(gy * frame.height / 1000.0)))
        return px, py

    async def _confirm_message_send(self, summary: str) -> bool:
        """Mandatory explicit user confirmation before sending any message, email, or post
        — enforced even when general confirmations are turned off."""
        s = self.s
        if getattr(s, "mode", None) == "dry-run":
            return True
        if not hasattr(s, "request"):
            return True
        key = uuid.uuid4().hex
        if hasattr(s, "label"):
            await s.label("Waiting for you")
        try:
            approved = await s.request(
                key,
                "confirm.request",
                60,
                confirm_id=key,
                cmd_id=getattr(s, "cmd_id", 0),
                summary=summary,
                countdown_s=60,
            )
            return approved is True
        finally:
            if hasattr(s, "label"):
                await s.label("Listening")

    def _pixel_changed(self, pre: Frame | None, post: Frame | None) -> tuple[bool, float]:
        """Ultra-fast (~4ms via libjpeg 1/8 DCT draft decode) genuine pixel-diff
        verification between pre- and post-action frames."""
        if post is None:
            return False, 0.0
        if pre is None or pre.seq == post.seq:
            return bool(post.changed), (1.0 if post.changed else 0.0)
        try:
            with Image.open(BytesIO(pre.jpeg)) as a, Image.open(BytesIO(post.jpeg)) as b:
                a.draft("L", (160, 160))
                b.draft("L", (160, 160))
                frac, box = diff_box(a.convert("L"), b.convert("L"))
                return (box is not None and frac > 0.0005), round(frac, 4)
        except Exception:
            # Non-JPEG test stubs: fall back to frame metadata.
            changed = bool(post.changed) or (post.jpeg != pre.jpeg)
            return changed, (1.0 if changed else 0.0)

    def _record_step(self, step_summary: str, changed: bool, ok: bool) -> None:
        tag = "changed" if changed else "unchanged"
        self.recent_steps.append(f"{step_summary} -> {'ok' if ok else 'fail'} ({tag})")
        if len(self.recent_steps) > 6:
            self.recent_steps = self.recent_steps[-6:]
        if ok and changed:
            self.unchanged_streak = 0
        elif ok and not changed:
            self.unchanged_streak += 1

    async def _push_fresh_state(
        self,
        result: dict,
        *,
        pre_frame: Frame | None = None,
        step_summary: str = "",
        expect_change: bool = False,
    ) -> dict:
        """Wait for a non-stale screen frame after an action, verify real pixel change,
        immediately push the fresh frame to the live model, and attach recent context."""
        view = await self._fresh_view(changed=expect_change, timeout=0.65 if expect_change else 0.35)
        if view is None:
            view = self.s.ring.newest()
        changed = False
        changed_frac = 0.0
        if view is not None and not self.frame_held(view):
            changed, changed_frac = self._pixel_changed(pre_frame, view)
            try:
                if await self.backend.send_frame(view):
                    self.metrics.frames_sent += 1
            except Exception:
                pass
            result["frame_seq"] = view.seq
            result["screen_changed"] = changed
            result["changed_pct"] = round(changed_frac * 100.0, 2)
        else:
            result["screen_changed"] = False
        front = getattr(self.s, "state", {}).get("frontmost_app") if hasattr(self.s, "state") else None
        if isinstance(front, str) and front:
            result["active_window"] = front
        if step_summary:
            self._record_step(step_summary, changed, bool(result.get("ok")))
        if self.recent_steps:
            result["recent_steps"] = self.recent_steps[-3:]
        if self.unchanged_streak >= 2:
            result["recovery_hint"] = (
                "Screen did not visibly change on the last 2 actions. Do NOT repeat the same action — "
                "inspect the fresh screen carefully, try a different target/method, or ask the user briefly with say()."
            )
        return result

    async def _resolve_point(self, target: str = "", x: int | float | None = None, y: int | float | None = None) -> tuple[Found | None, str | None]:
        frame = self.s.ring.newest()
        if frame is None:
            return None, "No screen frame yet"
        if self.frame_held(frame):
            return None, "Screen sharing is on hold"
        clean_target = (target or "").strip()
        hint_px = self._norm_to_px(x, y, frame) if (x is not None and y is not None) else None
        if clean_target and self.resolver is not None and hasattr(self.resolver, "find_local"):
            try:
                found = await self.resolver.find_local(
                    clean_target, hint_px=hint_px, frame_size=(frame.width, frame.height)
                )
            except TypeError:
                found = await self.resolver.find_local(clean_target)
            if found is not None:
                return found, None
        if hint_px is not None:
            return Found(hint_px[0], hint_px[1], clean_target or f"({hint_px[0]},{hint_px[1]})", "vision-xy", 0.0, 0.9), None
        if clean_target and self.resolver is not None:
            found = await self.resolver.find(clean_target)
            if found is not None:
                return found, None
        return None, f"Could not locate {clean_target or 'point'} on screen"

    async def tool_click(
        self,
        target: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        button: str = "left",
        double: bool = False,
        sends_message: bool = False,
    ) -> dict:
        clean_target = (target or "").strip()
        must_confirm = bool(sends_message) or bool(clean_target and _SEND_TARGET_RE.search(clean_target))
        if must_confirm:
            label = f'Send message: click "{clean_target or "Send"}"'
            if not await self._confirm_message_send(label):
                self.denials += 1
                return {"ok": False, "denied": True, "error": "User cancelled sending message. Do not retry."}
        pre_frame = self.s.ring.newest()
        found, err = await self._resolve_point(clean_target, x, y)
        if err or found is None:
            return {"ok": False, "error": err or "target not found"}
        self._ref(found)
        if double:
            line = f"double {found.x} {found.y}"
        else:
            suffix = " right" if str(button).lower() == "right" else ""
            line = f"click {found.x} {found.y}{suffix}"
        res = await self._run_act([line], local_center=False)
        res["via"] = found.via
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"click({clean_target or f'{found.x},{found.y}'})")

    async def tool_move_mouse(
        self,
        x: int | float | None = None,
        y: int | float | None = None,
        target: str = "",
    ) -> dict:
        pre_frame = self.s.ring.newest()
        found, err = await self._resolve_point(target, x, y)
        if err or found is None:
            return {"ok": False, "error": err or "target not found"}
        self._ref(found)
        res = await self._run_act([f"move {found.x} {found.y}"], local_center=False)
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"move({target or f'{found.x},{found.y}'})")

    async def tool_drag(self, x1: int | float, y1: int | float, x2: int | float, y2: int | float) -> dict:
        pre_frame = self.s.ring.newest()
        if pre_frame is None:
            return {"ok": False, "error": "No screen frame yet"}
        p1 = self._norm_to_px(x1, y1, pre_frame)
        p2 = self._norm_to_px(x2, y2, pre_frame)
        self._ref(Found(p1[0], p1[1], "drag-start", "vision-xy", 0.0, 0.9))
        self._ref(Found(p2[0], p2[1], "drag-end", "vision-xy", 0.0, 0.9))
        res = await self._run_act([f"drag {p1[0]} {p1[1]} {p2[0]} {p2[1]}"], local_center=False)
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary="drag")

    async def tool_scroll(
        self,
        direction: str = "down",
        amount: int = 2,
        x: int | float = 500,
        y: int | float = 500,
    ) -> dict:
        await self.s.stop_auto_scroll()
        pre_frame = self.s.ring.newest()
        if pre_frame is None:
            return {"ok": False, "error": "No screen frame yet"}
        px, py = self._norm_to_px(x, y, pre_frame)
        self._ref(Found(px, py, "scroll", "vision-xy", 0.0, 0.9))
        notches = max(1, min(8, int(amount)))
        delta = notches * 120
        d = str(direction).lower()
        dx, dy = 0, 0
        if d == "up":
            dy = -delta
        elif d == "left":
            dx = -delta
        elif d == "right":
            dx = delta
        else:
            dy = delta
        res = await self._run_act([f"scroll {px} {py} {dx} {dy}"], local_center=False)
        return await self._push_fresh_state(
            res, pre_frame=pre_frame, step_summary=f"scroll({d},{notches})", expect_change=True
        )

    async def tool_type_text(
        self,
        text: str = "",
        target: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        submit: bool = False,
        sends_message: bool = False,
    ) -> dict:
        if not isinstance(text, str) or not text:
            return {"ok": False, "error": "text must be non-empty"}
        pre_frame = self.s.ring.newest()
        lines: list[str] = []
        focused_target = ""
        # Mouse-first focus verification: if target or (x, y) is given, visibly move
        # the cursor there and click to guarantee input focus BEFORE typing!
        if (target and target.strip()) or (x is not None and y is not None):
            found, err = await self._resolve_point(target, x, y)
            if err or found is None:
                return {"ok": False, "error": err or "Could not locate input field to focus before typing"}
            self._ref(found)
            lines.append(f"click {found.x} {found.y}")
            focused_target = target.strip() or f"{found.x},{found.y}"
        lines.append(f"type {quote(text)}")
        if submit:
            if sends_message:
                # Focus & type the draft first so the user can review it on screen, then confirm before sending!
                draft_res = await self._run_act(lines, local_center=False)
                if not draft_res.get("ok"):
                    return await self._push_fresh_state(draft_res, pre_frame=pre_frame, step_summary=f"type({text[:24]})")
                if not await self._confirm_message_send(f'Send message: "{text[:48]}"'):
                    self.denials += 1
                    return {
                        "ok": False,
                        "denied": True,
                        "draft_typed": True,
                        "error": "User cancelled sending message. Draft stays in the box; do not send.",
                    }
                res = await self._run_act(["press enter"], local_center=False)
                return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"send({text[:24]})")
            lines.append("press enter")
        res = await self._run_act(lines, local_center=False)
        if focused_target:
            res["focused_target"] = focused_target
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"type({text[:24]})")

    async def tool_press_key(self, key: str = "", sends_message: bool = False) -> dict:
        clean = " ".join(str(key).strip().split())
        if not clean:
            return {"ok": False, "error": "key must be non-empty"}
        low = clean.lower().replace(" ", "")
        is_send_chord = low in {"ctrl+enter", "control+enter", "ctrl+return", "control+return", "cmd+enter", "cmd+return"}
        if sends_message or is_send_chord:
            if not await self._confirm_message_send(f"Send message: press {clean}"):
                self.denials += 1
                return {"ok": False, "denied": True, "error": "User cancelled sending message. Do not retry."}
        pre_frame = self.s.ring.newest()
        res = await self._run_act([f"press {clean}"], local_center=False)
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"press({clean})")

    async def tool_manage_window(self, action: str = "minimize", target: str = "") -> dict:
        act = str(action).strip().lower()
        if act not in {"minimize", "maximize", "restore", "close"}:
            return {"ok": False, "error": f"unsupported window action {action!r}; use minimize, maximize, restore, or close"}
        pre_frame = self.s.ring.newest()
        clean_target = str(target or "").strip()
        directive = f"__win_{act}__ {clean_target}" if clean_target else f"__win_{act}__"
        res = await self._run_act([f"open {quote(directive)}"], local_center=False)
        return await self._push_fresh_state(
            res, pre_frame=pre_frame, step_summary=f"window:{act}({clean_target or 'active'})", expect_change=True
        )

    async def tool_manage_tab(self, action: str = "new") -> dict:
        act = str(action).strip().lower()
        if act not in {"new", "close", "next", "previous", "reopen"}:
            return {"ok": False, "error": f"unsupported tab action {action!r}; use new, close, next, previous, or reopen"}
        pre_frame = self.s.ring.newest()
        res = await self._run_act([f'open "__tab_{act}__"'], local_center=False)
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"tab:{act}", expect_change=True)

    async def tool_open_app(self, name: str = "") -> dict:
        clean = str(name).strip()
        if not clean:
            return {"ok": False, "error": "name must be non-empty"}
        pre_frame = self.s.ring.newest()
        res = await self._run_act([f"open {quote(clean)}"], local_center=False)
        return await self._push_fresh_state(res, pre_frame=pre_frame, step_summary=f"open({clean})", expect_change=True)

    async def tool_wait(self, ms: int = 500) -> dict:
        pre_frame = self.s.ring.newest()
        clamped = max(100, min(3000, int(ms)))
        await asyncio.sleep(clamped / 1000.0)
        return await self._push_fresh_state({"ok": True, "waited_ms": clamped}, pre_frame=pre_frame)

    async def tool_scroll_continuous(self, active: bool, direction: str = "down", speed: float = 0.8) -> dict:
        if not isinstance(active, bool):
            return {"ok": False, "error": "active must be a boolean"}
        if active and not self.s.can_scroll_continuously():
            return {"ok": False, "error": "Continuous scrolling requires full-screen Drive mode with consent."}
        spd = max(0.1, min(4.0, float(speed))) if active else 0.0
        d = "up" if str(direction).lower() == "up" else "down"
        await self.s.emit("computer.scroll.continuous", active=bool(active), direction=d, speed=spd)
        self.s.auto_scrolling = active
        return {"ok": True, "active": bool(active), "direction": d, "speed": spd}

    async def tool_find(self, target: str = "") -> dict:
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            return {"ok": True, "found": False, "target": target}
        await self.s.emit(
            "ink.draw",
            shape="circle",
            params={"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28},
            color="#4285ff",
            ttl_ms=900,
        )
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def _resolve_line(self, line: str, *, local_center: bool = False) -> tuple[str | None, str | None]:
        """Replace @"target" / @tN with coordinates. Returns (line, error)."""
        m_verb = _VERB.match(line)
        verb = VERB_ALIASES.get(m_verb.group(1).lower(), m_verb.group(1).lower()) if m_verb else ""
        resolved = line
        if verb in REF_VERBS and REF.search(resolved):
            parts: list[str] = []
            pos = 0
            target_at = len(line) - len(line[m_verb.end() :].lstrip())
            for m in REF.finditer(resolved):
                if verb == "point" and m.start() != target_at:
                    continue
                parts.append(resolved[pos : m.start()])
                desc = m.group(1) or m.group(2)
                hint_x = m.group(4)
                hint_y = m.group(5)
                if desc:
                    f = None
                    if hint_x is not None and hint_y is not None:
                        # Zero-second icon path: try local UIA+WinRT OCR (~80ms) first,
                        # and if an icon has no text, use the live model's [X Y] 0-1000
                        # visual coordinate hint immediately (ZERO 3s cloud grounder wait!).
                        if self.resolver is not None and hasattr(self.resolver, "find_local"):
                            f = await self.resolver.find_local(desc)
                        if f is None:
                            cur_frame = self.s.ring.newest()
                            if cur_frame is not None:
                                gx = max(0, min(1000, int(hint_x)))
                                gy = max(0, min(1000, int(hint_y)))
                                px = max(0, min(cur_frame.width - 1, round(gx * cur_frame.width / 1000)))
                                py = max(0, min(cur_frame.height - 1, round(gy * cur_frame.height / 1000)))
                                f = Found(px, py, desc, "live-hint", 0.0, 0.9)
                    if f is None:
                        f = await self.resolver.find(desc)
                    if f is None:
                        return None, f"could not find {desc!r} on screen"
                    self._ref(f)
                else:
                    f = self.refs.get(m.group(3))
                    if f is None:
                        return None, f"unknown ref {m.group(3)}"
                parts.append(f"{f.x} {f.y}")
                pos = m.end()
            parts.append(resolved[pos:])
            resolved = "".join(parts)
        frame = self.s.ring.newest()
        p = parse_line(resolved, width=frame.width if frame else None, height=frame.height if frame else None)
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb in POINTER:
            pts = (
                [(p.args["x1"], p.args["y1"]), (p.args["x2"], p.args["y2"])]
                if p.verb == "drag"
                else [(p.args["x"], p.args["y"])]
            )
            for x, y in pts:
                near = any(
                    abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values()
                )
                centered = local_center and frame and p.verb in {"move", "scroll"} and (
                    x, y
                ) == (frame.width // 2, frame.height // 2)
                if not near and not centered:
                    return None, f'{line!r}: use @"description" or a find ref, not raw coordinates'
        return resolved, None

    async def _fresh_view(self, *, changed=False, timeout=1.2):
        after = self.last_act_t
        if after is not None:
            frame = await self.s.ring.wait_for(
                lambda f: f.t > after and (not changed or f.changed) and not self.frame_held(f),
                timeout=timeout,
            )
            if frame is None or self.last_act_t != after:
                return None
        latest = self.s.ring.newest()
        if latest is None or self.frame_held(latest) or (after is not None and latest.t <= after):
            return None
        return latest

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        return await self._run_act(lines, local_center=False)

    async def _run_act(self, lines: list[str] | str, *, local_center: bool) -> dict:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        # Refuse an oversized batch before taking the turn or sending a line.
        # Running only its first lines and reporting success would make the
        # model retry the whole batch and repeat the part that already ran.
        if len(lines) > ACT_LINE_LIMIT:
            return {"ok": False, "done": [], "error": f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."}
        batch = tuple(lines)  # the checked batch, unchanged across awaits
        done: list[str] = []
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": done, "error": QUEUED_AFTER_DENY}
            # One turn for the whole batch: a typed request, an instant
            # command or a delegated task cannot start between two lines
            # (while the next target is looked up) and act in the middle.
            with self.s.live_turn() as held:
                if not held:
                    return {
                        "ok": False,
                        "done": done,
                        "error": "busy: another action is running (task stop to cancel it)",
                    }
                verify = getattr(self.s, "platform", None) == "windows" and self.s.mode == "drive"
                if getattr(self.s, "mode", None) == "guide":
                    msg = "Guide mode is active — switch to Drive to click or open apps."
                    await self.s.emit("computer.label.updated", label="Guide mode", detail="Switch to Drive")
                    await self.s.emit("say", text=msg)
                    return {"ok": False, "done": done, "error": msg}
                has_open = False
                await self.s.emit("computer.label.updated", label="Working", detail=None)
                for idx, line in enumerate(batch):
                    raw_line = line.strip()
                    low_line = raw_line.lower()
                    if low_line.startswith("open "):
                        has_open = True
                    is_last = idx == len(batch) - 1
                    next_low = batch[idx + 1].strip().lower() if not is_last else ""

                    if verify and self.frame_held(self.s.ring.newest()):
                        return {"ok": False, "done": done, "error": "Screen sharing is on hold."}
                    if verify and REF.search(raw_line) and idx == 0 and await self._fresh_view(timeout=0.45) is None:
                        return {"ok": False, "done": done, "error": "No fresh screen. Wait for user input."}
                    if local_center:
                        resolved, err = await self._resolve_line(raw_line, local_center=True)
                    else:
                        resolved, err = await self._resolve_line(raw_line)
                    if err:
                        await self.s.emit("computer.label.updated", label="Listening", detail=None)
                        return {"ok": False, "done": done, "error": err}
                    out = await self.s.live_act([resolved])
                    status = out[-1] if out else "no result"
                    done.append(status)
                    self.last_act_t = self.s.clock.now()
                    if act_failed(status):
                        if act_denied(status):
                            self.denials += 1
                        await self.s.emit("computer.label.updated", label="Listening", detail=None)
                        return {"ok": False, "done": done, "error": status}
                    verb = low_line.split()[0]
                    if self.resolver is not None and hasattr(self.resolver, "invalidate_cache"):
                        self.resolver.invalidate_cache()
                    # Fast chained execution (like Skydive): skip the 450ms inter-line
                    # frame wait ONLY for `click -> type` and `type -> press enter`
                    # pairs inside one batch, while always verifying every other step.
                    fast_chain = (
                        (verb in {"click", "double"} and next_low.startswith("type "))
                        or (verb == "type" and next_low in {"press enter", "press return"})
                    )
                    needs_verify = (
                        verify
                        and verb in {"open", "scroll", "click", "double", "drag", "press", "type"}
                        and not fast_chain
                    )
                    if needs_verify:
                        self.refs.clear()
                        changed = verb in {"open", "scroll"}
                        view = await self._fresh_view(changed=changed, timeout=0.95 if changed else 0.45)
                        if view is None:
                            self.direct_handled = True
                            await self.s.emit("computer.label.updated", label="Listening", detail=None)
                            return {
                                "ok": False, "done": done, "unconfirmed": True,
                                "error": "Action sent once. Screen result unconfirmed. Stop and do not retry.",
                            }
                    elif verify and fast_chain:
                        # Crisp 25ms OS focus settle before typing/submitting.
                        await asyncio.sleep(0.025)
                if has_open:
                    await self.s.emit("computer.label.updated", label="Listening", detail=None)
                    return {"ok": True, "done": done, "note": "Open sent once. Check the target before continuing."}
                await self.s.emit("computer.label.updated", label="Listening", detail=None)
        return {"ok": True, "done": done}

    async def tool_draw(self, lines: list[str] | str = ()) -> dict:
        """Draw lines only (draw.py), through the same path as act: the brain's
        draw limits, the client's checks. @"target" becomes its centre."""
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        frame = self.s.ring.newest()
        ready: list[str] = []
        for line in lines[:12]:
            line = line.strip()
            while m := REF.search(line):
                desc = m.group(1) or m.group(2)
                f = await self.resolver.find(desc) if desc else self.refs.get(m.group(3))
                if f is None:
                    return {"ok": False, "error": f"could not find {desc or m.group(3)!r} on screen"}
                if desc:
                    self._ref(f)
                line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end() :]
            p = parse_line(line, width=frame.width if frame else None, height=frame.height if frame else None)
            if not isinstance(p, Command) or p.verb not in draw.ALL_DRAW_VERBS:
                reason = p.reason if isinstance(p, Rejected) else "not a draw line"
                return {"ok": False, "error": f"{line!r}: {reason}"}
            ready.append(p.raw)
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": [], "error": QUEUED_AFTER_DENY}
            out = await self.s.live_act(ready)
            if any(act_denied(o) for o in out):
                self.denials += 1
        failed = any(o.startswith("busy") or "denied" in o or "error" in o or "not drawn" in o for o in out)
        return {"ok": not failed, "done": out}

    async def tool_check(self, question: str = "") -> dict:
        frame = await self._fresh_view()
        if frame is None:
            return {"ok": False, "error": "No fresh screen frame to verify the result."}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        async with asyncio.timeout(8):
            answers = await self.decider.decide([q], images=[frame])
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    async def tool_say(self, text: str = "") -> dict:
        await self.s.emit("say", text=text[:300])
        return {"ok": True}

    async def tool_task(self, op: str = "status", text: str = "") -> dict:
        s = self.s
        if op == "delegate":
            if not text.strip():
                return {"ok": False, "error": "delegate needs text"}
            try:
                # The live model wrote this text: never a user task for memory.
                t = await s.start(text, user=False)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            watcher = asyncio.create_task(self._watch_delegate(t["task_id"]))
            self.tasks.add(watcher)
            watcher.add_done_callback(self.tasks.discard)
            return {
                "ok": True,
                "task_id": t["task_id"],
                "state": t["state"],
                "note": "the planner is working; you will get a note when it ends",
            }
        if op == "add":
            t = s.tasks.add(text)
            await s.publish_tasks()
            return {"ok": True, "task_id": t.id}
        if op == "stop":
            await s.stop()
            return {"ok": True}
        return {"ok": True, "tasks": [s.describe(t) for t in s.tasks.recent(8)]}

    async def _watch_delegate(self, task_id: int) -> None:
        job = self.s.job
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        d = self.s.describe(self.s.tasks.get(task_id))
        note = (d.get("notes") or [""])[-1]
        await self.backend.send_text(f"[Freefall note] Delegated task #{task_id} ended ({d['state']}): {note}"[:500])

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model) + mins * PER_MINUTE.get(self.backend.model, 0.0), 5),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
