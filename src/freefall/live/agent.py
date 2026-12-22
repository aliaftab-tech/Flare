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
from ..audio.utterance import is_ambiguous_skip, is_stop
from ..commands import POINTER, VERB_ALIASES, Command, Rejected, parse_line, quote
from ..decide.base import Question
from ..types import Frame, ToolSpec
from .base import PER_MINUTE, LiveBackend, LiveEvent, Usage
from .context import (
    ConversationContext,
    NoteRecord,
    extract_ordinal,
    extract_tab_title,
    is_browser_window,
    is_current_selection_ref,
    is_windows_shell_window,
    tab_title_matches,
    title_suggests_unsaved,
)
from .resolve import Found, Resolver

LIVE_PROMPT = f"""You are Flare, a real-time voice-and-vision computer-use assistant on the user's {"Windows PC" if sys.platform == "win32" else "Mac"}.
You continuously hear the user's live voice and watch their desktop screen (1 FPS live video; the newest frame is always the current screen).

Operate purely through your generic computer-control tools by looking at the live screen and deciding the next step yourself:
- SCREEN-FIRST REASONING: Always inspect the live screen before acting. Understand which window, tab, or input is currently focused. Only call `open_app` when the requested app is not already visible on screen.
- VISIBLE MOUSE-FIRST INTERACTION: Always visibly move the cursor to the target before clicking or typing into controls. When typing into a search box, browser address bar, or text field, pass `target` and `(x, y)` directly to `type_text` (or call `click` first) so the cursor visibly moves to the field and verifies focus before typing — avoid blind keyboard shortcuts like `ctrl+l` when a visible input/address bar is on screen. (Do NOT click or type into any app when placing on-screen answer boxes with `show_note`.)
- WINDOW & TAB CONTROLS & EXISTING-WINDOW REUSE:
  - To open or switch to an app (especially instead of clicking packed Windows taskbar icons where adjacent icons sit ~40 px apart), ALWAYS prefer `manage_window(action="focus", target=...)` for already-open windows or `open_app(name=...)` to launch/focus — never guess raw taskbar coordinates.
  - To open a website/URL, call `open_app("https://...")` directly: if an existing blank New Tab is already open, Flare reuses it automatically instead of spawning an extra tab. Never open an extra blank tab first and then also spawn a second tab.
  - Distinguish **in-page Back** from **tab switching**: to go back inside a web app/page/email/thread within the same tab, click the visible in-page/browser Back button or call `press_key("alt+left")` — NEVER call `manage_tab(action="previous")` for in-page navigation.
  - To minimize, maximize, restore, or close an app window cleanly (with real OS verification), ALWAYS call `manage_window(action="minimize"|"maximize"|"restore"|"close", target=...)` — never click near video players or press `win+down` to minimize, and never ask permission for routine requested window actions. Never close unrelated or unsaved work.
  - To open, switch to, close, or reopen browser tabs cleanly (using a single non-mutating overview of visible tabs without cycling through tabs), use `manage_tab(action="new"|"close"|"next"|"previous"|"reopen"|"switch", target=..., window=..., allow_any=...)` — prefer `manage_tab(action="close", ...)` over raw `press_key("ctrl+w")` so clearly identified routine tab closes act promptly without redundant permission prompts while preserving unsaved-work checks. `"previous"` means the immediately adjacent non-pinned tab to the left of the active tab (preserve pinned tabs unless explicitly targeted). If a referent is genuinely ambiguous, ask ONE short clarification via `say(...)`; if the user replies that any/either option is fine, set `allow_any=true` and execute immediately without asking again.
- DESTINATION-AWARE TYPING & VERIFICATION: When asked to type or search inside a specific app or browser, pass `window` to `type_text` and target that app's own address/search bar — NEVER type into Windows Taskbar Search unless explicitly asked. After typing, inspect `verified`, `screen_changed`, and `active_window`; if `verified` is false or `wrong_destination` is true, report uncertainty honestly or recover rather than claiming success.
- CONVERSATIONAL CONTEXT, ORDINALS & BUSY SAFETY: Understand natural English and Urdu/Hinglish (`pehla`/`first`, `dusra`/`second`, `ye wala`/`this one`, `pichla`/`previous`). Track `context` (`active_window`, `previous_window`, `current_tab`, `previous_tab`, `opened_tabs`, `active_notes`, `pending_clarification`) across turns. Never re-send a close or new-tab action while a confirmation review or prior action is already busy. For multi-step requests (e.g. scroll then click a control), complete each step cleanly after verifying the previous step's fresh screen state.
- ON-SCREEN ANSWER BOXES (NEVER TYPE ANSWERS INTO OTHER APPS): When the user asks a visual question, error explanation, critique, review, or language follow-up about what is on screen, use `show_note(action="show"|"update"|"dismiss"|"clear", id=..., title=..., text=..., x=..., y=..., anchor_target=...)` to write concise, legible, high-contrast text on Flare's transparent overlay — ALWAYS in the exact language the user requested (English, Urdu / اردو, or Roman Urdu). When no specific anchor point is needed, omit `x`/`y`/`anchor_target` so the answer appears cleanly slightly below Flare's indicator. On a follow-up request (such as explaining or translating the visible answer into another language), call `show_note(action="update", ...)` on the active note; when asked to hide/dismiss it, call `show_note(action="dismiss")` or `show_note(action="clear")`. NEVER type an answer into another application's text box unless the user explicitly asks you to type/write there.
- STRICT SCOPE (DO ONLY WHAT WAS ASKED): When asked to open a contact/chat/item, click that item in the list and verify the active header/title matches the requested name — NEVER click the chat header, profile/contact info, or take extra unrequested actions, and NEVER send a message unless explicitly asked.
- CONTROLLED SCROLLING: Use modest human-sized `scroll(direction, amount=1 or 2)` steps for normal scroll requests (1 = gentle nudge, 2 = normal wheel scroll; avoid large jumps unless the user explicitly asks to scroll far); use `scroll_continuous(active=true, ...)` only when the user asks for continuous scrolling, and stop immediately on any stop request.
- CONTEXTUAL & PHONETIC INTELLIGENCE: Understand natural English, Urdu, and Roman Urdu/Hinglish effortlessly. When the user dictates a website, domain name, brand, technical term, or contact name (including accented or mixed-language speech), infer the intended canonical spelling from speech + visible screen context rather than typing phonetic garble. Execute clear user-authorized requests accurately; if a dictated URL or target is genuinely unclear, ask briefly in text.
- CLICK ACCURACY: Pass both a short visible text label in `target` (for ~80 ms local OCR pixel lock) AND estimated `x`, `y` coordinates on a 0-1000 grid (0=top-left, 1000=bottom-right) for textless icons.
- POST-ACTION VERIFICATION & ANTI-REPEAT: Every tool returns the fresh screen state (`screen_changed`, `active_window`, `window_title_changed`, `recent_steps`). Read it before choosing the next step. While video is playing, whole-frame pixels always change — never claim a click or key worked from video motion alone; rely on `target_still_present`, `window_title_changed`, or visible UI state. Never blindly repeat an action that already ran or left the screen unchanged — adjust your approach or ask the user briefly with `say(...)`.
- MEDIA & "SKIP" DISAMBIGUATION: Distinguish three separate actions: (1) **Skip Ad** — click an explicit visible "Skip" / "Skip Ad" button ONLY when actually visible on screen and verify `target_still_present` is false; (2) **Seek Forward** (e.g. "skip forward 10 seconds", "fast forward") — ensure the media player has focus first, then press the seek key; (3) **Next Video/Track** ("next video", "skip to next") — click Next or press Shift+N after focusing the player and verify `window_title_changed` is true. If the user says bare "skip" with NO Skip Ad button visible on screen, NEVER click guessed coordinates — ask via `say("Do you want to skip forward, play the next video, or skip an ad?")`.
- SLOW LOADING & FOCUS SAFETY: Never click guessed coordinates on a blank or still-loading page. If a tool reports `timed_out`, `focus_changed`, or `waiting_reason`, pause and tell the user clearly instead of guessing or retrying non-idempotent actions.
- MESSAGE-SEND SAFETY (MANDATORY): Before sending any message, chat reply, email, or public post (clicking Send/Post or pressing Enter to send a drafted message), ALWAYS set `sends_message: true` so the user gets an explicit confirmation prompt first. If cancelled or denied, do NOT retry.
- DISAMBIGUATION & INTERRUPTION: If multiple matching items appear, ask briefly via `say(...)`. If the user interrupts or says stop, halt immediately and follow the new instruction.
- ACTION-FIRST + CLEAR TEXT REPLIES WHEN NEEDED: For routine UI commands (clicking, opening, scrolling), act directly without narrating. Whenever the user asks a question, talks to you directly (e.g. asking if you can hear them, asking for help/explanation, or requesting a text reply), ALWAYS reply clearly in visible text (`say(...)` for concise 1-line answers or `show_note(...)` for detailed/multi-line answers) in the user's language (English, Urdu / اردو, or Roman Urdu) — remember the user runs in silent visual mode and reads your text on screen."""

ACT_LINE_LIMIT = 12
OUT_RATE = 24_000  # the agent's voice, PCM16 mono, to the client
# Agent voice counts as still playing this long after its estimated end:
# the client starts playing a little after the audio arrives here.
PLAYBACK_SLACK_S = 1.0
NOT_PLAYING = float("-inf")
BARGED_IN = "stopped: the user started talking over you"
HEARD_STOP = "refused: the user said stop; nothing runs until they ask again"
SKIP_CLARIFY_TEXT = "Do you want to skip forward, play the next video, or skip an ad?"
MAX_FRAME_AGE_S = 3.0
DEFAULT_READY_WAIT_S = 4.5
STABILITY_TOLERANCE_PX = 14
_SEND_TARGET_RE = re.compile(r"\b(?:send|submit|post|publish|reply)\b", re.I)
_DISMISSIBLE_TARGET_RE = re.compile(
    r"\b(?:skip(?:\s+ads?)?|close|dismiss|not\s+now|no\s+thanks|cancel|accept|decline)\b",
    re.I,
)
_ICON_ONLY_TARGET_RE = re.compile(
    r"\b(?:new\s+tab|close\s+tab|plus|\+|back|forward|reload|refresh|minimize|maximize|"
    r"mic|microphone|voice|attach|play|pause|mute|volume|fullscreen|settings|gear|menu|avatar|icon|thumbnail|logo)\b",
    re.I,
)

TOOLS = [
    ToolSpec(
        "click",
        "Click a visible UI element or screen point. ALWAYS pass the element's visible text in `target` whenever ANY text is shown (contact name, profile name, button/filter label — locks exact local OCR pixels instead of coarse coordinates) AND estimated `x`, `y` on a 0-1000 normalized grid. Set `sends_message=true` whenever clicking will send a message, email, or post.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Visible text label (e.g. contact/profile/button name) — always include when any text is visible."},
                "x": {"type": "integer", "description": "Horizontal coordinate 0..1000 (left to right)."},
                "y": {"type": "integer", "description": "Vertical coordinate 0..1000 (top to bottom)."},
                "button": {"type": "string", "enum": ["left", "right"], "description": "Mouse button (default left)."},
                "double": {"type": "boolean", "description": "True for double-click."},
                "sends_message": {"type": "boolean", "description": "True if this click sends a message, email, or post (triggers user confirmation)."},
                "allow_any": {"type": "boolean", "description": "Set true if the user already clarified that any/either matching control is acceptable."},
            },
        },
    ),
    ToolSpec(
        "type_text",
        "Visibly focus an input field (when `window` is provided, focuses that already-open app window first; when `target` or `x`,`y` is provided, moves the mouse there and clicks first to guarantee focus) and type text. Optionally set `submit=true` to press Enter afterwards. Set `sends_message=true` if submitting sends a message, email, or post.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Exact text to type."},
                "window": {"type": "string", "description": "Optional destination app/window name to focus and verify before typing (e.g. 'Chrome', 'Notepad')."},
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
        'Focus (reuse an already-open window without spawning a profile chooser), minimize, maximize, restore, or close an application window cleanly at the OS level with real state verification. Optional `target` names a specific open window/app or title fragment; omit for the active window.',
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "close"]},
                "target": {"type": "string", "description": "Optional open window/app name or title fragment; omit to act on the currently active window."},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        "manage_tab",
        'Open a new browser tab, switch to a named/ordinal/previous tab, close a verified current/named/previous tab, or reopen a closed tab — strictly for browser tabs (for in-page/app Back navigation inside the same tab, use Back button or press_key("alt+left") instead). Pass `target` (tab title fragment, ordinal, "previous" for the immediately adjacent non-pinned tab to the left, "last_opened", or "current"), optional `window`, and `allow_any=true` if the user already said any/either matching tab is fine.',
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["new", "close", "next", "previous", "reopen", "switch"]},
                "target": {"type": "string", "description": 'Optional tab title fragment, ordinal, or referent ("previous", "last_opened", "current").'},
                "window": {"type": "string", "description": "Optional already-open browser window name/title to focus first."},
                "allow_any": {"type": "boolean", "description": "Set true if the user already clarified that any/either matching tab is fine."},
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
        "show_note",
        "Answer questions or place concise, legible, high-contrast text boxes directly on Flare's transparent overlay near relevant screen regions — do NOT click or type into the app first. Call with distinct `id`s (e.g. 'note_1', 'note_2') to place multiple review/answer boxes at once, 'update' to revise a box in place, 'dismiss' to remove one, or 'clear' to remove all.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["show", "update", "dismiss", "clear"], "description": "Use 'show' to place a box, 'update' to revise, 'dismiss' to remove one, 'clear' to remove all."},
                "id": {"type": "string", "description": "Short box identifier (e.g. 'hero', 'layout', 'note_1') for updating or dismissing a specific box."},
                "title": {"type": "string", "description": "Optional concise heading (1-60 chars)."},
                "text": {"type": "string", "description": "Concise, legible answer body (up to 420 chars; newline bullets supported)."},
                "x": {"type": "integer", "description": "Optional 0..1000 horizontal anchor near relevant content."},
                "y": {"type": "integer", "description": "Optional 0..1000 vertical anchor near relevant content."},
                "anchor_target": {"type": "string", "description": "Optional visible UI text near which to anchor the box without covering it."},
                "ttl_ms": {"type": "integer", "description": "Optional auto-dismiss time in ms (5000..120000; default 45000; 0 keeps until dismissed/cleared)."},
            },
            "required": ["action"],
        },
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
    speech_to_tool_ms: list[float] = field(default_factory=list)
    tool_exec_ms: list[float] = field(default_factory=list)


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def pcm_rms(pcm: bytes) -> float:
    """Cheap normalized RMS energy check on PCM16LE (0.0..1.0 over full scale)."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    return pcm_rms(pcm) > threshold


def _attenuate_pcm16(pcm: bytes, gain: float) -> bytes:
    """In-memory PCM16LE attenuation (0.0..1.0) so sustained speaker media playback
    does not drown out Live API server-side VAD silence detection — never alters OS volume."""
    import array

    n = len(pcm) // 2 * 2
    if n <= 0:
        return pcm
    a = array.array("h")
    a.frombytes(pcm[:n])
    g = max(0.0, min(1.0, float(gain)))
    out = array.array("h", (max(-32768, min(32767, int(x * g))) for x in a))
    return out.tobytes()


_BARE_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,16}(?:/[^\s]*)?$", re.I)


def _is_url_like(text: str) -> bool:
    s = (text or "").strip()
    if not s or " " in s:
        return False
    low = s.lower()
    if low.startswith(("https://", "http://")):
        return True
    return bool(_BARE_DOMAIN_RE.match(s))


def frame_is_blank(frame: Frame | None, *, stddev_threshold: float = 4.0) -> bool:
    """Fast (~1.5 ms) check for a genuinely blank/loading screen or blank browser viewport.
    Uses both luminance stddev AND contrast range (p_max - p_min) so clean minimalist
    light/dark pages (e.g. google.com with thin borders/text) are NOT misclassified as blank.
    Non-JPEG synthetic test stubs return False so stub-based tests stay on the fast path."""
    if frame is None or not frame.jpeg:
        return False
    try:
        from PIL import ImageStat

        with Image.open(BytesIO(frame.jpeg)) as im:
            im.draft("L", (160, 160))
            gray = im.convert("L")
            if gray.width > 120:
                gray = gray.resize((120, max(1, round(gray.height * 120 / gray.width))))
            st = ImageStat.Stat(gray)
            lo, hi = st.extrema[0]
            if st.stddev[0] < stddev_threshold and (hi - lo) < 28:
                return True
            # Also check the main content viewport (below browser tab/address bars)
            # so a completely empty white/dark loading tab inside Chrome is detected.
            if gray.width >= 40 and gray.height >= 40:
                vp = gray.crop((
                    int(gray.width * 0.04),
                    int(gray.height * 0.18),
                    int(gray.width * 0.96),
                    int(gray.height * 0.92),
                ))
                vst = ImageStat.Stat(vp)
                vlo, vhi = vst.extrema[0]
                if vst.stddev[0] < stddev_threshold and (vhi - vlo) < 28:
                    return True
            return False
    except Exception:
        return False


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


def _is_timeout_error(status: str) -> bool:
    """True when an execution status indicates an acknowledgement or network timeout."""
    low = (status or "").strip().casefold()
    return any(tok in low for tok in ("no acknowledgement", "timed out", "timeout", "time limit"))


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
        ready_wait_s: float = DEFAULT_READY_WAIT_S,
        stability_settle_s: float = 0.10,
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
        self.last_nav_t: float | None = None
        self.ready_wait_s = max(0.2, float(ready_wait_s))
        self.stability_settle_s = max(0.0, float(stability_settle_s))
        # Adaptive ambient noise floor so continuous speaker video/music playback
        # does not permanently pin `last_voice_t` or drown out Live VAD silence detection.
        self._mic_floor = 0.0
        self._mic_ambient_chunks = 0
        self._mic_ambient_active = False
        self._voice_hangover_chunks = 0
        self._turn_displayed_reply = False
        self._turn_had_action = False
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
        self._last_verified_frame: Frame | None = None
        self._awaiting_confirm = False
        self._active_family: str | None = None
        self._recent_family_done: dict[str, float] = {}
        self._last_user_final_t = -1e9
        self.agent_text = ""
        self.user_text = ""
        self.direct_handled = False
        self.handled_actions: set[str] = set()
        self.recent_steps: list[str] = []
        self.unchanged_streak = 0
        self.ctx = ConversationContext()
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
        if self.resolver is not None and hasattr(self.resolver, "cancel_prefetch"):
            self.resolver.cancel_prefetch()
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
    def _update_voice_activity(self, pcm: bytes) -> bool:
        """Adaptive voice activity check resilient to continuous speaker playback."""
        rms = pcm_rms(pcm)
        thresh = max(0.014, self._mic_floor * 1.65 + 0.010)
        if rms <= thresh:
            self._mic_floor = 0.84 * self._mic_floor + 0.16 * rms
            if rms >= 0.045:
                self._mic_ambient_chunks = min(60, self._mic_ambient_chunks + 1)
                if self._mic_ambient_chunks >= 12:
                    self._mic_ambient_active = True
            else:
                self._mic_ambient_chunks = max(0, self._mic_ambient_chunks - 2)
                if self._mic_ambient_chunks == 0:
                    self._mic_ambient_active = False
            return False
        # Continuous moderate speaker playback (e.g. YouTube audio without quiet gaps)
        # gradually raises the ambient floor instead of pinning voice activity forever.
        if 0.045 <= rms < 0.28:
            self._mic_ambient_chunks += 1
            if self._mic_ambient_chunks >= 12:
                self._mic_ambient_active = True
                self._mic_floor = 0.80 * self._mic_floor + 0.20 * rms
                if rms <= max(0.014, self._mic_floor * 1.65 + 0.010):
                    return False
        else:
            self._mic_ambient_chunks = 0
        return True

    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            is_speech = self._update_voice_activity(pcm)
            out_pcm = pcm
            if is_speech:
                self.last_voice_t = self.s.clock.now()
                # Keep full gain for 3 chunks (~300 ms) after speech peaks so soft consonants
                # and word endings in dictated domains/phrases never clip.
                self._voice_hangover_chunks = 3
            elif self._voice_hangover_chunks > 0:
                self._voice_hangover_chunks -= 1
            elif self._mic_ambient_active:
                # Gently attenuate sustained loud speaker playback (~-15 dB) in memory so
                # Live API VAD reliably detects silence/end-of-speech during video playback
                # without touching OS volume or muting normal quiet-room speech!
                out_pcm = _attenuate_pcm16(pcm, 0.18)
            await self.backend.send_audio(out_pcm, 24000)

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
            if ev.final and self.user_text.strip():
                self._last_user_final_t = s.clock.now()
                self.ctx.record_utterance(self.user_text)
                cur_win = self._active_window()
                if cur_win:
                    self.ctx.observe_window(cur_win)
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
                self._turn_displayed_reply = False
                self._turn_had_action = False
                # Do NOT clear handled_actions while a confirmation review or acting
                # command is still in flight — otherwise repeating a phrase while
                # looking at a Ctrl+W review queues a stale duplicate!
                if not self.act_lock.locked() and not self._awaiting_confirm and not getattr(s, "awaiting_confirm", False):
                    self.handled_actions.clear()
                self.unchanged_streak = 0
                # Parallel non-mutating context prefetch alongside speech processing:
                # warm the local AX/OCR cache while the user speaks so the incoming
                # tool call hits 0 ms cache instead of paying serial IPC/OCR latency!
                newest = s.ring.newest()
                if (
                    self.resolver is not None
                    and hasattr(self.resolver, "prefetch")
                    and newest is not None
                    and not self.frame_held(newest)
                ):
                    self.resolver.prefetch()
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
            reply_raw = self.agent_text.strip()
            if reply_raw:
                self.trace.append({"t": round(s.clock.now(), 3), "agent": reply_raw[-200:]})
                await s.emit("live.transcript", role="agent", text=reply_raw[-400:], final=True)
                # In silent visual mode (`speak=False`), never swallow a conversational text/voice
                # reply from the model when it didn't already call `say()` or `show_note()` —
                # surface it cleanly on the transparent Skydive-style overlay!
                if not self.speak and not self.heard_stop and not self._turn_displayed_reply:
                    clean_reply = draw.strip_links(reply_raw)
                    if clean_reply and not draw.asks_for_secret(clean_reply):
                        if len(clean_reply) > 120 or "\n" in clean_reply:
                            await self.tool_show_note(
                                action="show",
                                id="reply",
                                title="Flare",
                                text=clean_reply,
                                ttl_ms=25_000,
                            )
                        else:
                            await s.emit("say", text=" ".join(clean_reply.split())[:300])
            self.agent_text = ""
            self._turn_displayed_reply = False
            self._turn_had_action = False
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
        if self.resolver is not None and hasattr(self.resolver, "cancel_prefetch"):
            self.resolver.cancel_prefetch()
        self.playing_until = NOT_PLAYING
        self.agent_text = ""
        self.ctx.clear_clarification()
        if self.ctx.clear_notes() > 0:
            await s.emit("ink.draw", shape="clear", params={})
        self.trace.append({"t": round(s.clock.now(), 3), "spoken_stop": True})
        await s.emit("live.activity", who="agent", active=False, interrupted=True)
        await s.stop()

    # ------------------------------------------------------------------- tools
    @staticmethod
    def _action_family(name: str, args: dict[str, Any]) -> str:
        """Canonical family key used to coalesce overlapping/stale duplicates
        (e.g. a second Ctrl+W review or duplicate new-tab while one is already
        in flight or awaiting confirmation)."""
        if name == "press_key":
            k = str(args.get("key") or "").lower().replace(" ", "")
            if k in {"ctrl+w", "control+w", "ctrl+f4", "control+f4", "cmd+w"}:
                return "tab:close"
            if k in {"ctrl+t", "control+t", "cmd+t"}:
                return "tab:new"
            if k in {"alt+f4", "cmd+q", "ctrl+q", "control+q"}:
                return "window:close"
            return f"press:{k}"
        if name == "manage_tab":
            return f"tab:{str(args.get('action') or 'new').strip().lower()}"
        if name == "manage_window":
            return f"window:{str(args.get('action') or 'minimize').strip().lower()}"
        return name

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
            "show_note": self.tool_show_note,
            "task": self.tool_task,
            "draw": self.tool_draw,
        }.get(ev.name)
        acting_tools = {
            "act", "task", "click", "type_text", "press_key", "manage_window", "manage_tab", "scroll", "move_mouse", "drag", "open_app"
        }
        try:
            spoken = self.user_text if transcript is None else transcript
            words = " ".join(spoken.casefold().split()).rstrip(".!")
            if ev.name in {"say", "show_note"}:
                self._turn_displayed_reply = True
            elif ev.name in acting_tools:
                self._turn_had_action = True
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
            elif (
                ev.name in {"click", "press_key", "act"}
                and is_ambiguous_skip(spoken)
                and await self._has_visible_skip_ad() is None
            ):
                # Bare "skip" with no visible Skip Ad button is genuinely ambiguous
                # between seek forward, next video, and skip ad — clarify instead of guessing!
                self.direct_handled = True
                await self.s.emit("say", text=SKIP_CLARIFY_TEXT)
                result = {
                    "ok": False,
                    "needs_clarification": True,
                    "options": ["skip forward", "next video", "skip ad"],
                    "error": "Bare 'skip' is ambiguous and no Skip Ad button is visible. Asked the user to clarify.",
                }
            elif ev.name in acting_tools:
                # Per-turn anti-repeat guard + busy/confirm overlap coalescing:
                # prevents stale duplicate Ctrl+W reviews or accidental double new-tabs
                # while keeping intentional consecutive commands fast and responsive.
                args = ev.args
                if ev.name == "act":
                    lines = args.get("lines", [])
                    if isinstance(lines, str):
                        lines = lines.splitlines()
                    args = [line.strip() for line in lines if line.strip()]
                family = self._action_family(ev.name, ev.args if isinstance(ev.args, dict) else {})
                in_confirm = self._awaiting_confirm or bool(getattr(self.s, "awaiting_confirm", False))
                now_t = self.s.clock.now()
                recent_done_t = self._recent_family_done.get(family)
                stale_overlap = (
                    family in {"tab:close", "tab:new", "window:close"}
                    and recent_done_t is not None
                    and (now_t - recent_done_t) < 1.25
                    and self._last_user_final_t <= recent_done_t
                )
                key = json.dumps([ev.name, args], sort_keys=True)
                if in_confirm:
                    result = {
                        "ok": False,
                        "busy": True,
                        "awaiting_confirmation": True,
                        "duplicate_suppressed": True,
                        "error": "A confirmation review is already waiting for the user; skipped overlapping action.",
                    }
                elif self.act_lock.locked() and self._active_family == family:
                    result = {
                        "ok": False,
                        "busy": True,
                        "duplicate_suppressed": True,
                        "error": f"An identical {family} action is already in progress; skipped duplicate.",
                    }
                elif stale_overlap or key in self.handled_actions:
                    result = {
                        "ok": True,
                        "duplicate_suppressed": True,
                        "note": "Exact same action already executed in this turn. Inspect the fresh screen or wait for new user input.",
                        "recent_steps": self.recent_steps[-3:],
                    }
                else:
                    self.handled_actions.add(key)
                    prev_fam = self._active_family
                    self._active_family = family
                    try:
                        result = await handler(**ev.args)
                    finally:
                        self._active_family = prev_fam
                    if result.get("ok") and family in {"tab:close", "tab:new", "window:close"}:
                        self._recent_family_done[family] = self.s.clock.now()
                    # NEVER unlock handled_actions after a timeout, unconfirmed ack, or
                    # generic unchanged click: prevents blind replay on timeout and keeps
                    # the same-turn anti-repeat guard intact! Only unlock when queued
                    # behind a denial or when a verified transient control stayed visible.
                    if (
                        result.get("error") == QUEUED_AFTER_DENY
                        or (
                            result.get("target_still_present") is True
                            and not result.get("timed_out")
                            and not result.get("unconfirmed")
                            and not result.get("do_not_replay")
                        )
                    ):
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
        exec_ms = round(max(0.0, (done - t0) * 1000.0), 2)
        self.metrics.tool_exec_ms.append(exec_ms)
        if len(self.metrics.tool_exec_ms) > 128:
            self.metrics.tool_exec_ms = self.metrics.tool_exec_ms[-128:]
        if self._last_user_final_t > 0 and 0.0 <= (t0 - self._last_user_final_t) <= 30.0:
            self.metrics.speech_to_tool_ms.append(round((t0 - self._last_user_final_t) * 1000.0, 2))
            if len(self.metrics.speech_to_tool_ms) > 128:
                self.metrics.speech_to_tool_ms = self.metrics.speech_to_tool_ms[-128:]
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
        self._awaiting_confirm = True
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
            self._awaiting_confirm = False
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

    def _active_window(self) -> str:
        front = getattr(self.s, "state", {}).get("frontmost_app") if hasattr(self.s, "state") else None
        return front.strip() if isinstance(front, str) else ""

    async def _find_local_once(
        self,
        target: str,
        *,
        hint_px: tuple[int, int] | None = None,
        frame_size: tuple[int, int] | None = None,
        active_window: str = "",
        check_ambiguity: bool = False,
        force_fresh: bool = False,
    ) -> Found | None:
        if not target or self.resolver is None or not hasattr(self.resolver, "find_local"):
            return None
        try:
            return await self.resolver.find_local(
                target,
                hint_px=hint_px,
                frame_size=frame_size,
                active_window=active_window,
                check_ambiguity=check_ambiguity,
                force_fresh=force_fresh,
            )
        except TypeError:
            try:
                return await self.resolver.find_local(target, hint_px=hint_px, frame_size=frame_size)
            except TypeError:
                return await self.resolver.find_local(target)

    async def _inspect_timeout_outcome(
        self,
        res: dict[str, Any],
        *,
        pre_frame: Frame | None,
        pre_window: str = "",
        found: Found | None = None,
        clean_target: str = "",
        step_summary: str = "",
    ) -> dict[str, Any]:
        """When an action times out waiting for acknowledgement or frame confirmation,
        NEVER blindly replay the click/keystroke — inspect native window, AX/OCR, and
        frame state first, then report either verified recovery or honest failure."""
        post_window = self._active_window()
        if post_window:
            self.ctx.observe_window(post_window)
        window_changed = bool(pre_window and post_window and post_window != pre_window)
        if window_changed:
            out = {
                **res,
                "ok": True,
                "verified": True,
                "timed_out": True,
                "recovered_from_timeout": True,
                "do_not_replay": True,
                "verification_via": "native_window",
                "active_window": post_window,
                "window_title_changed": True,
                "note": "Acknowledgement timed out, but active window changed; action already took effect. Do NOT repeat.",
            }
            if step_summary:
                self._record_step(step_summary, True, True)
            return out

        # Check fresh AX/OCR state when the target was a resolved accessible control
        if (
            found is not None
            and found.via == "ax"
            and self.resolver is not None
            and hasattr(self.resolver, "find_local")
        ):
            if hasattr(self.resolver, "invalidate_cache"):
                self.resolver.invalidate_cache()
            post_frame = self.s.ring.newest()
            fsize = (post_frame.width, post_frame.height) if post_frame is not None else None
            lookup = found.element_id or found.raw_title or clean_target
            still = await self._find_local_once(
                lookup,
                hint_px=(found.x, found.y),
                frame_size=fsize,
                active_window=post_window,
                force_fresh=True,
            )
            if still is None:
                out = {
                    **res,
                    "ok": True,
                    "verified": True,
                    "timed_out": True,
                    "recovered_from_timeout": True,
                    "do_not_replay": True,
                    "verification_via": "native_ax",
                    "target_still_present": False,
                    "active_window": post_window,
                    "note": "Acknowledgement timed out, but target control disappeared in fresh UI state; action already took effect. Do NOT repeat.",
                }
                if step_summary:
                    self._record_step(step_summary, True, True)
                return out

        # Visual fallback only if a newer frame arrived after the action
        latest = self.s.ring.newest()
        if latest is not None and pre_frame is not None and latest.seq > pre_frame.seq and not self.frame_held(latest):
            changed, frac = self._pixel_changed(pre_frame, latest)
            if changed:
                out = {
                    **res,
                    "ok": True,
                    "verified": True,
                    "timed_out": True,
                    "recovered_from_timeout": True,
                    "do_not_replay": True,
                    "verification_via": "visual_diff",
                    "screen_changed": True,
                    "changed_pct": round(frac * 100.0, 2),
                    "active_window": post_window,
                    "note": "Acknowledgement timed out, but fresh screen pixels changed; inspect screen and do NOT blindly replay.",
                }
                if step_summary:
                    self._record_step(step_summary, True, True)
                return out

        if step_summary:
            self._record_step(step_summary, False, False)
        return {
            **res,
            "ok": False,
            "verified": False,
            "timed_out": True,
            "do_not_replay": True,
            "verification_via": "unverified",
            "active_window": post_window,
            "error": "Action acknowledgement timed out and outcome could not be verified; do NOT replay the click or keystroke.",
        }

    async def _has_visible_skip_ad(self) -> Found | None:
        """Check local OCR/UIA for an actual visible 'Skip Ad' / 'Skip' control."""
        frame = self.s.ring.newest()
        fsize = (frame.width, frame.height) if frame is not None else None
        for label in ("Skip Ad", "Skip Ads", "Skip"):
            found = await self._find_local_once(label, frame_size=fsize)
            if found is not None and "skip" in (found.label or "").lower():
                return found
        return None

    async def _push_fresh_state(
        self,
        result: dict,
        *,
        pre_frame: Frame | None = None,
        pre_window: str = "",
        step_summary: str = "",
        expect_change: bool = False,
        native_verified: bool = False,
    ) -> dict:
        """Wait for a non-stale screen frame after an action, verify via native window/AX
        state first (skipping visual pixel-diff decode when native state already confirms
        the outcome), push the fresh frame to the live model, and attach recent context."""
        cached = self._last_verified_frame
        self._last_verified_frame = None
        if (
            cached is not None
            and not self.frame_held(cached)
            and (self.last_act_t is None or cached.t > self.last_act_t)
            and (not expect_change or cached.changed)
        ):
            view = cached
        else:
            view = await self._fresh_view(changed=expect_change, timeout=0.65 if expect_change else 0.35)
        if view is None:
            view = self.s.ring.newest()
        front = self._active_window()
        if front:
            result["active_window"] = front
            self.ctx.observe_window(front)
        window_changed = bool(pre_window and front and front != pre_window)
        if pre_window and front:
            result["window_title_changed"] = window_changed
        changed = False
        changed_frac = 0.0
        if view is not None and not self.frame_held(view):
            if native_verified or window_changed:
                changed = True
                result["verification_via"] = result.get("verification_via") or (
                    "native_window" if window_changed else "native_ax"
                )
            else:
                changed, changed_frac = self._pixel_changed(pre_frame, view)
                result["verification_via"] = "visual_diff" if changed else "unverified"
                result["changed_pct"] = round(changed_frac * 100.0, 2)
            try:
                if await self.backend.send_frame(view):
                    self.metrics.frames_sent += 1
            except Exception:
                pass
            result["frame_seq"] = view.seq
            result["screen_changed"] = changed
        else:
            result["screen_changed"] = False
            result.setdefault("verification_via", "native_window" if window_changed else "unverified")
        if step_summary:
            self._record_step(step_summary, changed, bool(result.get("ok")))
        if self.recent_steps:
            result["recent_steps"] = self.recent_steps[-3:]
        ctx_snap = self.ctx.compact_snapshot()
        if ctx_snap:
            result["context"] = ctx_snap
        if self.unchanged_streak >= 2:
            result["recovery_hint"] = (
                "Screen did not visibly change on the last 2 actions. Do NOT repeat the same action — "
                "inspect the fresh screen carefully, try a different target/method, or ask the user briefly with say()."
            )
        return result

    async def _resolve_point(
        self,
        target: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        *,
        check_ambiguity: bool = False,
    ) -> tuple[Found | None, str | None]:
        """Resolve a target to pixel coordinates with a zero-overhead fast path on
        ready screens, and intelligent bounded waiting + target-stability + focus
        rechecking on stale, blank, or slow-loading pages (never clicking guessed
        coordinates on an unready page)."""
        self._last_resolve_meta: dict[str, Any] = {}
        frame = self.s.ring.newest()
        if frame is None:
            return None, "No screen frame yet"
        if self.frame_held(frame):
            return None, "Screen sharing is on hold"
        clean_target = (target or "").strip()
        pre_window = self._active_window()

        # 1. Refresh genuinely stale frames (age > MAX_FRAME_AGE_S) before trusting coords.
        if frame.t > 0 and (self.s.clock.now() - frame.t) > MAX_FRAME_AGE_S:
            t_stale = time.monotonic()
            await self.s.emit("computer.label.updated", label="Waiting", detail="Waiting for fresh screen...")
            try:
                fresh = await self.s.ring.wait_for(
                    lambda f, s=frame.seq: f.seq > s and not self.frame_held(f),
                    timeout=min(1.5, self.ready_wait_s),
                )
            finally:
                await self.s.emit("computer.label.updated", label="Listening", detail=None)
            if fresh is None:
                self._last_resolve_meta = {
                    "timed_out": True,
                    "waiting_reason": "stale_frame",
                    "waited_ms": round((time.monotonic() - t_stale) * 1000),
                }
                return None, "Screen frame is stale; paused instead of clicking outdated coordinates."
            frame = fresh
            if self.resolver is not None and hasattr(self.resolver, "invalidate_cache"):
                self.resolver.invalidate_cache()

        hint_px = self._norm_to_px(x, y, frame) if (x is not None and y is not None) else None
        has_resolver = self.resolver is not None and hasattr(self.resolver, "find_local")
        is_blank = frame_is_blank(frame) if has_resolver else False

        # 2. Fast path (0 ms extra wait): check local OCR/UIA once immediately.
        # If the named target is ALREADY visibly present in local UIA/OCR, trust it
        # immediately even on clean minimalist light/dark pages (e.g. google.com).
        if clean_target and has_resolver:
            found = await self._find_local_once(
                clean_target,
                hint_px=hint_px,
                frame_size=(frame.width, frame.height),
                active_window=pre_window,
                check_ambiguity=check_ambiguity,
            )
            if found is not None:
                return found, None

        cand_count = getattr(self.resolver, "last_candidate_count", None) if has_resolver else None
        recent_nav = self.last_nav_t is not None and (self.s.clock.now() - self.last_nav_t) <= 6.0
        is_icon_target = bool(clean_target and _ICON_ONLY_TARGET_RE.search(clean_target))
        # Determine whether the page is visibly still loading or missing a named text control:
        needs_wait = has_resolver and (
            is_blank
            or (clean_target and cand_count == 0)
            or (bool(clean_target) and not is_icon_target and recent_nav)
        )

        if not needs_wait:
            if hint_px is not None:
                return Found(hint_px[0], hint_px[1], clean_target or f"({hint_px[0]},{hint_px[1]})", "vision-xy", 0.0, 0.9), None
            if clean_target and self.resolver is not None:
                found = await self.resolver.find(clean_target)
                if found is not None:
                    return found, None
            return None, f"Could not locate {clean_target or 'point'} on screen"

        # 3. Intelligent slow-load wait: observe fresh frames up to ready_wait_s,
        # confirm target stability & unchanged foreground focus, and NEVER guess on timeout!
        t_wait = time.monotonic()
        deadline = t_wait + self.ready_wait_s
        last_seq = frame.seq
        detail = f"Waiting for {clean_target} to load..." if clean_target else "Waiting for page to finish loading..."
        await self.s.emit("computer.label.updated", label="Waiting", detail=detail)
        try:
            while time.monotonic() < deadline:
                cur_win = self._active_window()
                if pre_window and cur_win and cur_win != pre_window:
                    self._last_resolve_meta = {
                        "focus_changed": True,
                        "expected_window": pre_window,
                        "active_window": cur_win,
                        "waited_ms": round((time.monotonic() - t_wait) * 1000),
                    }
                    return None, f"Foreground window changed from {pre_window!r} to {cur_win!r} while waiting."
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                nxt = await self.s.ring.wait_for(
                    lambda f, s=last_seq: f.seq > s and not self.frame_held(f),
                    timeout=min(0.12, remaining),
                )
                cur = nxt or self.s.ring.newest()
                if cur is None or self.frame_held(cur):
                    continue
                if cur.seq > last_seq:
                    last_seq = cur.seq
                    if hasattr(self.resolver, "invalidate_cache"):
                        self.resolver.invalidate_cache()
                cur_hint = self._norm_to_px(x, y, cur) if (x is not None and y is not None) else None
                cur_blank = frame_is_blank(cur)
                if clean_target:
                    cand = await self._find_local_once(
                        clean_target, hint_px=cur_hint, frame_size=(cur.width, cur.height)
                    )
                    if cand is not None:
                        # Target appeared — confirm coordinate stability before clicking!
                        if self.stability_settle_s > 0 and (deadline - time.monotonic()) > 0.02:
                            settle = min(self.stability_settle_s, max(0.02, deadline - time.monotonic()))
                            nxt2 = await self.s.ring.wait_for(
                                lambda f, s=last_seq: f.seq > s and not self.frame_held(f),
                                timeout=settle,
                            )
                            if nxt2 is not None and nxt2.seq > last_seq:
                                last_seq = nxt2.seq
                                if hasattr(self.resolver, "invalidate_cache"):
                                    self.resolver.invalidate_cache()
                                cand2 = await self._find_local_once(
                                    clean_target, hint_px=(cand.x, cand.y), frame_size=(nxt2.width, nxt2.height)
                                )
                                if cand2 is None or (
                                    abs(cand2.x - cand.x) > STABILITY_TOLERANCE_PX
                                    or abs(cand2.y - cand.y) > STABILITY_TOLERANCE_PX
                                ):
                                    # Layout is still shifting — continue waiting for it to settle!
                                    continue
                                cand = cand2
                        cur_win2 = self._active_window()
                        if pre_window and cur_win2 and cur_win2 != pre_window:
                            self._last_resolve_meta = {
                                "focus_changed": True,
                                "expected_window": pre_window,
                                "active_window": cur_win2,
                                "waited_ms": round((time.monotonic() - t_wait) * 1000),
                            }
                            return None, f"Foreground window changed from {pre_window!r} to {cur_win2!r} before clicking."
                        self._last_resolve_meta = {"waited_ms": round((time.monotonic() - t_wait) * 1000), "stabilized": True}
                        return cand, None
                elif not cur_blank and cur_hint is not None:
                    self._last_resolve_meta = {"waited_ms": round((time.monotonic() - t_wait) * 1000), "stabilized": True}
                    return Found(cur_hint[0], cur_hint[1], f"({cur_hint[0]},{cur_hint[1]})", "vision-xy", 0.0, 0.9), None
        finally:
            await self.s.emit("computer.label.updated", label="Listening", detail=None)

        reason = "page_not_ready" if frame_is_blank(self.s.ring.newest()) else "target_not_found"
        self._last_resolve_meta = {
            "timed_out": True,
            "waiting_reason": reason,
            "waited_ms": round((time.monotonic() - t_wait) * 1000),
        }
        return (
            None,
            f"Timed out waiting {self.ready_wait_s:.1f}s for {clean_target or 'page'} to finish loading; "
            "paused instead of clicking guessed coordinates.",
        )

    async def tool_click(
        self,
        target: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        button: str = "left",
        double: bool = False,
        sends_message: bool = False,
        allow_any: bool = False,
    ) -> dict:
        clean_target = (target or "").strip()
        must_confirm = bool(sends_message) or bool(clean_target and _SEND_TARGET_RE.search(clean_target))
        if must_confirm:
            label = f'Send message: click "{clean_target or "Send"}"'
            if not await self._confirm_message_send(label):
                self.denials += 1
                return {"ok": False, "denied": True, "error": "User cancelled sending message. Do not retry."}
        pre_frame = self.s.ring.newest()
        pre_window = self._active_window()
        # Fast-path packed taskbar safety (0 ms wait): if the model aimed at the
        # bottom Windows taskbar strip (y >= 930 on 0..1000 grid) for a named app,
        # never stall waiting for OCR on icon-only taskbar tiles or risk clicking
        # an adjacent icon — launch/focus via OS `open_app` immediately!
        if (
            clean_target
            and y is not None
            and float(y) >= 930.0
            and not _DISMISSIBLE_TARGET_RE.search(clean_target)
            and not clean_target.lower().startswith(("start", "taskbar", "search", "system tray"))
        ):
            app_res = await self.tool_open_app(clean_target)
            app_res["redirected_via"] = "open_app"
            return app_res
        found, err = await self._resolve_point(clean_target, x, y, check_ambiguity=True)
        if err or found is None:
            out: dict[str, Any] = {"ok": False, "error": err or "target not found"}
            out.update(getattr(self, "_last_resolve_meta", {}))
            return out
        # Genuine ambiguity guard: if 2+ distinct spatially separated controls tie
        # with no ordinal and no decisive visual hint, ask one short clarification
        # instead of guessing — unless the user already responded to that clarification
        # (e.g. "either one" / allow_any=True), in which case resolve cleanly without nesting!
        if found.ambiguous:
            already_asked = self.ctx.matches_pending_clarification(
                "click", "click", clean_target, now=self.s.clock.now()
            )
            if allow_any or (already_asked and self.user_text.strip()):
                self.ctx.clear_clarification()
            else:
                choices = list(found.ambiguous)
                self.ctx.set_clarification("click", "click", clean_target, choices, now=self.s.clock.now())
                msg = f"Multiple '{clean_target}' controls are visible. Which one — e.g. first or second?"
                await self.s.emit("say", text=msg)
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "matches": choices,
                    "error": f"Multiple matching controls for {clean_target!r}; asked user to clarify instead of guessing.",
                }
        else:
            self.ctx.clear_clarification()
        # If the model omitted `target` and sent raw coordinates, check whether the
        # user's own utterance cleanly matches a visible local OCR/UIA element (e.g.
        # a named profile card or contact row) so coarse coordinates never click the
        # neighboring card!
        if (
            not clean_target
            and found.via == "vision-xy"
            and self.user_text.strip()
            and pre_frame is not None
            and self.resolver is not None
            and hasattr(self.resolver, "find_local")
        ):
            hint_px = (found.x, found.y)
            utt_found = await self._find_local_once(
                self.user_text.strip(),
                hint_px=hint_px,
                frame_size=(pre_frame.width, pre_frame.height),
                active_window=pre_window,
            )
            if utt_found is not None and utt_found.score >= 0.85:
                found = utt_found
                clean_target = self.user_text.strip()
        # Taskbar-icon safety: if the model aimed coarse vision-xy at the packed
        # bottom Windows taskbar (y >= 93%) for a named app, never risk clicking an
        # adjacent icon — launch/focus via OS instead!
        if (
            found.via == "vision-xy"
            and clean_target
            and pre_frame is not None
            and pre_frame.height > 0
            and found.y >= pre_frame.height * 0.93
            and not _DISMISSIBLE_TARGET_RE.search(clean_target)
            and not clean_target.lower().startswith(("start", "taskbar", "search", "system tray"))
        ):
            app_res = await self.tool_open_app(clean_target)
            app_res["redirected_via"] = "open_app"
            return app_res
        # Revalidate prefetched/resolved target if the screen frame advanced before acting!
        if found.via == "ax" and self.resolver is not None and hasattr(self.resolver, "revalidate"):
            cur_f = self.s.ring.newest()
            fsize = (cur_f.width, cur_f.height) if cur_f is not None else None
            reval = await self.resolver.revalidate(
                found, target=clean_target, frame_size=fsize, active_window=self._active_window()
            )
            if reval is None:
                return {
                    "ok": False,
                    "stale_target": True,
                    "verified": False,
                    "error": f"Target {clean_target or found.raw_title!r} disappeared before clicking; paused instead of clicking stale coordinates.",
                }
            found = reval
        # Pre-action focus recheck immediately before moving/clicking!
        now_window = self._active_window()
        if pre_window and now_window and pre_window != now_window:
            return {
                "ok": False,
                "focus_changed": True,
                "expected_window": pre_window,
                "active_window": now_window,
                "error": f"Foreground window changed from {pre_window!r} to {now_window!r}; paused before clicking.",
            }
        self._ref(found)
        if double:
            line = f"double {found.x} {found.y}"
        else:
            suffix = " right" if str(button).lower() == "right" else ""
            line = f"click {found.x} {found.y}{suffix}"
        res = await self._run_act([line], local_center=False)
        res["via"] = found.via
        if found.element_id:
            res["element_id"] = found.element_id
        if res.get("timed_out") or res.get("unconfirmed"):
            return await self._inspect_timeout_outcome(
                res,
                pre_frame=pre_frame,
                pre_window=pre_window,
                found=found,
                clean_target=clean_target,
                step_summary=f"click({clean_target or f'{found.x},{found.y}'})",
            )
        if getattr(self, "_last_resolve_meta", None):
            res.update({k: v for k, v in self._last_resolve_meta.items() if k in {"waited_ms", "stabilized"}})
        res = await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"click({clean_target or f'{found.x},{found.y}'})"
        )
        # Semantic post-click verification for dismissible transient controls (e.g.
        # "Skip", "Skip Ad", "Close", "Dismiss"): playing video motion changes whole-frame
        # pixels constantly, so verify the target actually disappeared! If it is still
        # visible after the first click (e.g. first click focused an animated video overlay),
        # perform at most 1 bounded safe re-click at the fresh OCR coordinates and re-verify.
        if (
            res.get("ok")
            and not res.get("timed_out")
            and not res.get("unconfirmed")
            and found.via == "ax"
            and clean_target
            and _DISMISSIBLE_TARGET_RE.search(clean_target)
            and self.resolver is not None
            and hasattr(self.resolver, "find_local")
        ):
            if hasattr(self.resolver, "invalidate_cache"):
                self.resolver.invalidate_cache()
            post_frame = self.s.ring.newest()
            fsize = (post_frame.width, post_frame.height) if post_frame is not None else None
            still = await self._find_local_once(
                clean_target, hint_px=(found.x, found.y), frame_size=fsize, active_window=self._active_window()
            )
            still_there = (
                still is not None
                and abs(still.x - found.x) <= 60
                and abs(still.y - found.y) <= 60
            )
            if still_there and still is not None and not double:
                # 1 bounded safe retry at the fresh verified transient-control center
                self._ref(still)
                retry_line = f"click {still.x} {still.y}"
                retry_res = await self._run_act([retry_line], local_center=False)
                res["retried_transient"] = True
                if retry_res.get("timed_out") or retry_res.get("unconfirmed"):
                    return await self._inspect_timeout_outcome(
                        retry_res,
                        pre_frame=pre_frame,
                        pre_window=pre_window,
                        found=still,
                        clean_target=clean_target,
                        step_summary=f"click-retry({clean_target})",
                    )
                if retry_res.get("ok"):
                    res = await self._push_fresh_state(
                        res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"click-retry({clean_target})"
                    )
                    if hasattr(self.resolver, "invalidate_cache"):
                        self.resolver.invalidate_cache()
                    post_frame2 = self.s.ring.newest()
                    fsize2 = (post_frame2.width, post_frame2.height) if post_frame2 is not None else None
                    still2 = await self._find_local_once(
                        clean_target, hint_px=(still.x, still.y), frame_size=fsize2, active_window=self._active_window()
                    )
                    still_there = (
                        still2 is not None
                        and abs(still2.x - still.x) <= 60
                        and abs(still2.y - still.y) <= 60
                    )
            res["target_still_present"] = still_there
            res["verified"] = not still_there
            res["verification_via"] = "native_ax"
            if still_there:
                res["note"] = (
                    f'"{clean_target}" is still visible after clicking (and re-checking); '
                    "do not claim success from background video motion."
                )
        elif "verified" not in res:
            res["verified"] = bool(res.get("ok") and (res.get("window_title_changed") or res.get("screen_changed")))
        return res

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
        window: str = "",
        target: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        submit: bool = False,
        sends_message: bool = False,
    ) -> dict:
        if not isinstance(text, str) or not text:
            return {"ok": False, "error": "text must be non-empty"}
        pre_frame = self.s.ring.newest()
        pre_window = self._active_window()
        clean_window = str(window or "").strip()
        if clean_window and not tab_title_matches(pre_window, clean_window):
            f_res = await self._run_act([f"open {quote(f'__win_focus__ {clean_window}')}"], local_center=False)
            if not f_res.get("ok"):
                return {
                    "ok": False,
                    "verified": False,
                    "error": f"Could not focus destination window {clean_window!r}; did not type.",
                }
            pre_window = self._active_window() or clean_window
            pre_frame = self.s.ring.newest()
            if pre_window:
                self.ctx.observe_window(pre_window)
        lines: list[str] = []
        focused_target = ""
        # Mouse-first focus verification: if target or (x, y) is given, visibly move
        # the cursor there and click to guarantee input focus BEFORE typing!
        if (target and target.strip()) or (x is not None and y is not None):
            found, err = await self._resolve_point(target, x, y)
            if err or found is None:
                out: dict[str, Any] = {"ok": False, "error": err or "Could not locate input field to focus before typing"}
                out.update(getattr(self, "_last_resolve_meta", {}))
                return out
            # Guard against accidental Windows Taskbar Search hijack when typing into an app!
            explicit_shell = any(w in (clean_window + " " + (target or "")).lower() for w in ("taskbar", "windows search", "start menu"))
            if (
                not explicit_shell
                and pre_frame is not None
                and pre_frame.height > 0
                and found.y >= pre_frame.height * 0.93
                and (clean_window or (pre_window and not is_windows_shell_window(pre_window)))
            ):
                return {
                    "ok": False,
                    "verified": False,
                    "wrong_destination": True,
                    "active_window": self._active_window(),
                    "error": "Resolved input target landed in the Windows Taskbar instead of the destination app; paused before typing.",
                }
            self._ref(found)
            lines.append(f"click {found.x} {found.y}")
            focused_target = target.strip() or f"{found.x},{found.y}"
        now_window = self._active_window()
        if pre_window and now_window and pre_window != now_window:
            return {
                "ok": False,
                "focus_changed": True,
                "expected_window": pre_window,
                "active_window": now_window,
                "error": f"Foreground window changed from {pre_window!r} to {now_window!r}; paused before typing.",
            }
        lines.append(f"type {quote(text)}")
        if submit:
            if sends_message:
                # Focus & type the draft first so the user can review it on screen, then confirm before sending!
                draft_res = await self._run_act(lines, local_center=False)
                if draft_res.get("timed_out") or draft_res.get("unconfirmed"):
                    return await self._inspect_timeout_outcome(
                        draft_res,
                        pre_frame=pre_frame,
                        pre_window=pre_window,
                        step_summary=f"type({text[:24]})",
                    )
                if not draft_res.get("ok"):
                    return await self._push_fresh_state(
                        draft_res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"type({text[:24]})"
                    )
                if not await self._confirm_message_send(f'Send message: "{text[:48]}"'):
                    self.denials += 1
                    return {
                        "ok": False,
                        "denied": True,
                        "draft_typed": True,
                        "error": "User cancelled sending message. Draft stays in the box; do not send.",
                    }
                res = await self._run_act(["press enter"], local_center=False)
                if res.get("timed_out") or res.get("unconfirmed"):
                    return await self._inspect_timeout_outcome(
                        res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"send({text[:24]})"
                    )
                return await self._push_fresh_state(
                    res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"send({text[:24]})"
                )
            lines.append("press enter")
        res = await self._run_act(lines, local_center=False)
        if res.get("timed_out") or res.get("unconfirmed"):
            return await self._inspect_timeout_outcome(
                res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"type({text[:24]})"
            )
        if res.get("ok") and submit:
            self.last_nav_t = self.s.clock.now()
        if focused_target:
            res["focused_target"] = focused_target
        out = await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"type({text[:24]})", expect_change=submit
        )
        post_win = self._active_window()
        if (
            out.get("ok")
            and post_win
            and is_windows_shell_window(post_win)
            and (clean_window or (pre_window and not is_windows_shell_window(pre_window)))
        ):
            out["verified"] = False
            out["wrong_destination"] = True
            out["note"] = f"Focus moved into Windows Shell/Search ({post_win}) instead of the intended app; verify destination before continuing."
        elif out.get("ok") and not out.get("screen_changed") and not out.get("window_title_changed"):
            out["verified"] = False
            out["note"] = "Typing finished, but no visible screen or title change was detected — the input field may not have had focus."
        else:
            out["verified"] = bool(out.get("ok"))
        return out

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
        pre_window = self._active_window()
        res = await self._run_act([f"press {clean}"], local_center=False)
        return await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"press({clean})"
        )

    async def _find_tab_candidates_in_strip(self, target: str = "") -> list[dict]:
        """Single non-mutating overview of visible browser tabs in the top tab strip
        (y <= 16%), sorted left-to-right. Structurally classifies narrow left-edge
        pinned tabs (`_pinned=True`) so routine 'previous'/'close'/'either' actions
        preserve pinned tabs unless explicitly targeted, while keeping distinct
        side-by-side tabs that share the same title (e.g. 2x 'New Tab')."""
        if self.resolver is None or getattr(self.resolver, "ax_query", None) is None:
            return []
        frame = self.s.ring.newest()
        max_y = max(96, int(frame.height * 0.16)) if frame is not None else 160
        try:
            cands = (
                await self.resolver._query_cached()
                if hasattr(self.resolver, "_query_cached")
                else await self.resolver.ax_query()
            )
        except Exception:
            return []
        if not cands:
            return []
        all_tabs: list[dict] = []
        for c in cands:
            if c.get("w", 0) <= 0 or c.get("h", 0) <= 0:
                continue
            cy = c.get("y", 0) + c.get("h", 0) * 0.5
            if cy > max_y:
                continue
            lbl = str(c.get("title") or c.get("label") or "").strip()
            if not lbl:
                continue
            role = str(c.get("role") or "").lower()
            if role not in {"tab", "axtab"} and cy > max(56, int((frame.height if frame else 1080) * 0.06)):
                continue
            all_tabs.append(dict(c))
        all_tabs.sort(key=lambda c: c.get("x", 0))
        # Deduplicate only spatially overlapping OCR boxes of the SAME tab (within 24px),
        # keeping distinct side-by-side tabs with identical titles (e.g. 2x "New Tab").
        deduped: list[dict] = []
        for c in all_tabs:
            cx = c.get("x", 0) + c.get("w", 0) * 0.5
            if deduped:
                px = deduped[-1].get("x", 0) + deduped[-1].get("w", 0) * 0.5
                if abs(cx - px) <= 24:
                    if c.get("w", 0) > deduped[-1].get("w", 0):
                        deduped[-1] = c
                    continue
            deduped.append(c)
        # Structurally classify left-edge narrow pinned tabs (no hard-coded site names):
        max_w = max((int(c.get("w", 0)) for c in deduped), default=0)
        in_pinned_prefix = True
        for c in deduped:
            w = int(c.get("w", 0))
            explicit_pin = bool(c.get("pinned"))
            narrow_pin = in_pinned_prefix and w < 68 and max_w >= 110 and w < max_w * 0.48
            is_pin = explicit_pin or narrow_pin
            c["_pinned"] = is_pin
            if not is_pin:
                in_pinned_prefix = False
        if not target:
            return deduped
        return [c for c in deduped if tab_title_matches(str(c.get("title") or c.get("label") or ""), target)]

    async def tool_manage_window(self, action: str = "minimize", target: str = "") -> dict:
        act = str(action).strip().lower()
        if act not in {"focus", "minimize", "maximize", "restore", "close"}:
            return {"ok": False, "error": f"unsupported window action {action!r}; use focus, minimize, maximize, restore, or close"}
        pre_frame = self.s.ring.newest()
        pre_window = self._active_window()
        if pre_window:
            self.ctx.observe_window(pre_window)
        clean_target = str(target or "").strip()
        # Protect unsaved work: require explicit confirmation before closing a dirty window!
        check_title = clean_target or pre_window
        if act == "close" and (title_suggests_unsaved(check_title) or (not clean_target and title_suggests_unsaved(pre_window))):
            if not await self._confirm_message_send(f'Close window with unsaved changes: "{check_title}"'):
                self.denials += 1
                return {
                    "ok": False,
                    "denied": True,
                    "unsaved_protected": True,
                    "error": "User cancelled closing window with unsaved changes. Do not retry.",
                }
        directive = f"__win_{act}__ {clean_target}" if clean_target else f"__win_{act}__"
        res = await self._run_act([f"open {quote(directive)}"], local_center=False)
        if res.get("ok") and act == "focus":
            self.last_nav_t = self.s.clock.now()
        out = await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"window:{act}({clean_target or 'active'})", expect_change=True
        )
        post_win = self._active_window()
        if act == "minimize" and out.get("ok") and pre_window and post_win == pre_window and not out.get("screen_changed"):
            out["verified"] = False
            out["note"] = f"Minimize sent, but {pre_window!r} still appears active with no visible change."
        else:
            out["verified"] = bool(out.get("ok"))
        self.ctx.record_action(
            f"window:{act}",
            target=clean_target or pre_window,
            window=post_win,
            ok=bool(out.get("ok")),
            verified=out["verified"],
            at=self.s.clock.now(),
        )
        return out

    async def tool_manage_tab(
        self, action: str = "new", target: str = "", window: str = "", allow_any: bool = False
    ) -> dict:
        act = str(action).strip().lower()
        if act not in {"new", "close", "next", "previous", "reopen", "switch"}:
            return {"ok": False, "error": f"unsupported tab action {action!r}; use new, close, next, previous, reopen, or switch"}
        pre_frame = self.s.ring.newest()
        pre_window = self._active_window()
        if pre_window:
            self.ctx.observe_window(pre_window)
        clean_target = str(target or "").strip()
        clean_window = str(window or "").strip()

        # Reuse an already-open browser window if requested (never spawn a profile chooser!).
        if clean_window and not tab_title_matches(pre_window, clean_window):
            f_res = await self._run_act([f"open {quote(f'__win_focus__ {clean_window}')}"], local_center=False)
            if not f_res.get("ok"):
                return {
                    "ok": False,
                    "verified": False,
                    "error": f"Could not focus existing window {clean_window!r}; no tab action ran.",
                }
            pre_window = self._active_window()
            if pre_window:
                self.ctx.observe_window(pre_window)

        async def _finish_tab_action(chosen: dict, label_for_step: str) -> dict:
            cx = int(chosen["x"] + chosen["w"] / 2)
            cy = int(chosen["y"] + chosen["h"] / 2)
            chosen_title = str(chosen.get("title") or chosen.get("label") or label_for_step).strip()
            self._ref(Found(cx, cy, chosen_title, "ax", 0.0, 0.95, element_id=str(chosen.get("id") or "")))
            sw = await self._run_act([f"click {cx} {cy}"], local_center=False)
            if not sw.get("ok"):
                return sw
            self.ctx.clear_clarification()
            cur_win = self._active_window() or chosen_title
            if cur_win:
                self.ctx.observe_window(cur_win)
            if act == "switch":
                self.last_nav_t = self.s.clock.now()
                out = await self._push_fresh_state(
                    {"ok": True, "verified": True, "switched_to": extract_tab_title(cur_win)},
                    pre_frame=pre_frame,
                    pre_window=pre_window,
                    step_summary=f"tab:switch({label_for_step})",
                    native_verified=True,
                )
                self.ctx.record_action("tab:switch", target=chosen_title, window=cur_win, ok=True, verified=True, at=self.s.clock.now())
                return out
            if title_suggests_unsaved(cur_win):
                if not await self._confirm_message_send(f'Close tab with unsaved work: "{extract_tab_title(cur_win)}"'):
                    self.denials += 1
                    return {
                        "ok": False,
                        "denied": True,
                        "unsaved_protected": True,
                        "error": "User cancelled closing tab with unsaved work. Do not retry.",
                    }
            res = await self._run_act(['open "__tab_close__"'], local_center=False)
            if res.get("ok"):
                self.last_nav_t = self.s.clock.now()
                self.ctx.record_closed_tab(cur_win)
                res["closed_tab"] = extract_tab_title(cur_win)
            out = await self._push_fresh_state(
                res, pre_frame=pre_frame, pre_window=cur_win, step_summary=f"tab:close({label_for_step})", expect_change=True
            )
            out["verified"] = bool(out.get("ok") and (out.get("window_title_changed") or out.get("screen_changed")))
            self.ctx.record_action("tab:close", target=extract_tab_title(cur_win), window=self._active_window(), ok=bool(out.get("ok")), verified=out["verified"], at=self.s.clock.now())
            return out

        # Targeted switch or close using a single non-mutating overview of the visible tab strip
        # (never blindly cycling through browser tabs!).
        if act in {"switch", "close"} and clean_target and not is_current_selection_ref(clean_target):
            # 1. Explicit ordinal ("first", "second", "last", "pehla", "dusra"):
            ord_idx, rem_target = extract_ordinal(clean_target)
            if ord_idx is not None:
                strip_tabs = await self._find_tab_candidates_in_strip(rem_target)
                # Preserve pinned tabs unless explicitly targeted or no unpinned tabs match
                non_pinned = [c for c in strip_tabs if not c.get("_pinned")]
                pool = non_pinned if (non_pinned and "pin" not in clean_target.casefold()) else strip_tabs
                if pool:
                    pick_i = len(pool) - 1 if ord_idx == -1 else ord_idx - 1
                    if 0 <= pick_i < len(pool):
                        return await _finish_tab_action(pool[pick_i], clean_target)

            # 2. Relative "previous" / "earlier" tab: resolve from visible tab-strip order
            #    as the IMMEDIATELY ADJACENT non-pinned tab to the left of the active tab
            #    (never jumping to a far-left pinned tab or blindly cycling tabs!).
            low_target = " ".join(clean_target.casefold().split())
            is_prev_ref = low_target in {
                "previous", "prev", "prior", "earlier", "previous tab", "the previous tab",
                "prior tab", "earlier tab", "pichla tab",
            }
            if is_prev_ref:
                all_strip = await self._find_tab_candidates_in_strip("")
                if all_strip:
                    cur_tab_title = extract_tab_title(pre_window)
                    # Match either direction so unfamiliar browser suffixes still resolve the active tab!
                    active_idx = next(
                        (
                            i
                            for i, c in enumerate(all_strip)
                            if (
                                tab_title_matches(str(c.get("title") or c.get("label") or ""), cur_tab_title)
                                or tab_title_matches(pre_window, str(c.get("title") or c.get("label") or ""))
                            )
                        ),
                        None,
                    )
                    if active_idx is not None:
                        # Walk immediately left from active_idx, preserving pinned tabs!
                        prev_cand = next(
                            (all_strip[j] for j in range(active_idx - 1, -1, -1) if not all_strip[j].get("_pinned")),
                            None,
                        )
                        if prev_cand is not None:
                            return await _finish_tab_action(prev_cand, str(prev_cand.get("title") or "previous"))
                        return {
                            "ok": False,
                            "verified": False,
                            "pinned_protected": True,
                            "visible_tabs": [str(c.get("title") or c.get("label") or "") for c in all_strip[:8]],
                            "error": "No unpinned tab exists immediately to the left of the active tab; preserved pinned tabs.",
                        }

            resolved_target, unresolved = self.ctx.resolve_tab_referent(clean_target, active_window=pre_window)
            if unresolved or not resolved_target:
                msg = "Which tab do you mean? Please name it so I don't act on the wrong one."
                await self.s.emit("say", text=msg)
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "reason": unresolved or "ambiguous_tab",
                    "error": f"Tab referent {clean_target!r} is ambiguous; asked the user instead of guessing.",
                }

            cur_window = self._active_window() or pre_window
            is_matched = tab_title_matches(cur_window, resolved_target)
            if not is_matched:
                # Single non-mutating overview of the visible top tab strip
                strip_matches = await self._find_tab_candidates_in_strip(resolved_target)
                if "pin" not in clean_target.casefold():
                    unpinned_matches = [c for c in strip_matches if not c.get("_pinned")]
                    if unpinned_matches:
                        strip_matches = unpinned_matches
                if len(strip_matches) > 1:
                    already_asked = self.ctx.matches_pending_clarification(
                        "tab", act, resolved_target, now=self.s.clock.now()
                    )
                    if allow_any or (already_asked and self.user_text.strip()):
                        # Honor follow-up / "either one" cleanly without nested clarification!
                        return await _finish_tab_action(strip_matches[0], resolved_target)
                    titles = [str(c.get("title") or c.get("label") or "").strip() for c in strip_matches[:4]]
                    self.ctx.set_clarification("tab", act, resolved_target, titles, now=self.s.clock.now())
                    msg = f"Multiple tabs match '{resolved_target}': {', '.join(titles)}. Which one?"
                    await self.s.emit("say", text=msg)
                    return {
                        "ok": False,
                        "needs_clarification": True,
                        "matches": titles,
                        "error": f"Multiple open tabs match {resolved_target!r}; asked user to clarify.",
                    }
                if len(strip_matches) == 1:
                    return await _finish_tab_action(strip_matches[0], resolved_target)

                # When the visible strip overview is available and the tab is NOT in it,
                # NEVER blindly cycle through all browser tabs — report visible tabs honestly!
                visible_strip = await self._find_tab_candidates_in_strip("")
                if visible_strip:
                    return {
                        "ok": False,
                        "verified": False,
                        "target_not_found": True,
                        "active_window": self._active_window(),
                        "visible_tabs": [str(c.get("title") or c.get("label") or "") for c in visible_strip[:8]],
                        "error": f"No visible tab matches {resolved_target!r}; refused to cycle through unrelated tabs.",
                    }
                # Headless / non-OCR fallback ONLY: at most 1 bounded step when strip overview is unavailable.
                step_dir = "__tab_previous__" if is_prev_ref else "__tab_next__"
                step_res = await self._run_act([f'open "{step_dir}"'], local_center=False)
                if step_res.get("ok"):
                    now_win = self._active_window()
                    if now_win:
                        self.ctx.observe_window(now_win)
                    if tab_title_matches(now_win, resolved_target):
                        is_matched = True
                        cur_window = now_win

            if not is_matched:
                return {
                    "ok": False,
                    "verified": False,
                    "target_not_found": True,
                    "active_window": self._active_window(),
                    "error": f"Could not verify a tab matching {resolved_target!r}; refused to act on an unrelated tab.",
                }

            self.ctx.clear_clarification()
            if act == "switch":
                self.last_nav_t = self.s.clock.now()
                out = await self._push_fresh_state(
                    {"ok": True, "verified": True, "switched_to": extract_tab_title(self._active_window() or resolved_target)},
                    pre_frame=pre_frame,
                    pre_window=pre_window,
                    step_summary=f"tab:switch({resolved_target})",
                    native_verified=True,
                )
                self.ctx.record_action("tab:switch", target=resolved_target, window=self._active_window(), ok=True, verified=True, at=self.s.clock.now())
                return out

            # Verified target tab is now active — run unsaved-work guard before closing!
            closing_title = self._active_window() or resolved_target
            if title_suggests_unsaved(closing_title):
                if not await self._confirm_message_send(f'Close tab with unsaved work: "{extract_tab_title(closing_title)}"'):
                    self.denials += 1
                    return {
                        "ok": False,
                        "denied": True,
                        "unsaved_protected": True,
                        "error": "User cancelled closing tab with unsaved work. Do not retry.",
                    }
            res = await self._run_act(['open "__tab_close__"'], local_center=False)
            if res.get("ok"):
                self.last_nav_t = self.s.clock.now()
                self.ctx.record_closed_tab(closing_title)
                res["closed_tab"] = extract_tab_title(closing_title)
            out = await self._push_fresh_state(
                res, pre_frame=pre_frame, pre_window=closing_title, step_summary=f"tab:close({extract_tab_title(closing_title)})", expect_change=True
            )
            out["verified"] = bool(out.get("ok") and (out.get("window_title_changed") or out.get("screen_changed")))
            self.ctx.record_action("tab:close", target=extract_tab_title(closing_title), window=self._active_window(), ok=bool(out.get("ok")), verified=out["verified"], at=self.s.clock.now())
            return out

        if act == "switch":
            return {"ok": False, "error": "manage_tab(action='switch') requires a `target` tab name or 'previous'."}

        # Direct current-tab actions (`new`, `close`, `next`, `previous`, `reopen`)
        if act == "close" and title_suggests_unsaved(pre_window):
            if not await self._confirm_message_send(f'Close tab with unsaved work: "{extract_tab_title(pre_window)}"'):
                self.denials += 1
                return {
                    "ok": False,
                    "denied": True,
                    "unsaved_protected": True,
                    "error": "User cancelled closing tab with unsaved work. Do not retry.",
                }
        self.ctx.clear_clarification()
        res = await self._run_act([f'open "__tab_{act}__"'], local_center=False)
        if res.get("ok"):
            self.last_nav_t = self.s.clock.now()
            if act == "close" and pre_window:
                self.ctx.record_closed_tab(pre_window)
                res["closed_tab"] = extract_tab_title(pre_window)
        out = await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"tab:{act}", expect_change=True
        )
        if res.get("ok") and act == "new":
            now_win = self._active_window()
            if now_win:
                self.ctx.observe_window(now_win, opened_new_tab=True)
                out["context"] = self.ctx.compact_snapshot()
        self.ctx.record_action(f"tab:{act}", target=clean_target or extract_tab_title(pre_window), window=self._active_window(), ok=bool(out.get("ok")), verified=bool(out.get("ok")), at=self.s.clock.now())
        return out

    async def tool_open_app(self, name: str = "") -> dict:
        clean = str(name).strip()
        if not clean:
            return {"ok": False, "error": "name must be non-empty"}
        pre_frame = self.s.ring.newest()
        pre_window = self._active_window()
        if pre_window:
            self.ctx.observe_window(pre_window)
        # Avoid spawning an extra tab when opening a URL/domain inside a browser:
        # 1) If already on a blank tab, navigate in-place.
        # 2) Otherwise, if an existing blank New Tab is already visible in the tab strip,
        #    focus that existing blank tab first and navigate in-place!
        blank_titles = {"new tab", "start page", "about:blank", "blank page"}
        if _is_url_like(clean):
            nav_url = clean if clean.lower().startswith(("https://", "http://")) else f"https://{clean}"
            cur_tab_low = extract_tab_title(pre_window).casefold() if is_browser_window(pre_window) else ""
            switched_blank = False
            if cur_tab_low not in blank_titles:
                blank_tabs = await self._find_tab_candidates_in_strip("New Tab")
                unpinned_blank = [c for c in blank_tabs if not c.get("_pinned")]
                if unpinned_blank:
                    bt = unpinned_blank[-1]
                    bx, by = int(bt["x"] + bt["w"] / 2), int(bt["y"] + bt["h"] / 2)
                    self._ref(Found(bx, by, "New Tab", "ax", 0.0, 0.95))
                    sw = await self._run_act([f"click {bx} {by}"], local_center=False)
                    switched_blank = bool(sw.get("ok"))
            if cur_tab_low in blank_titles or switched_blank:
                res = await self._run_act(["press ctrl+l", f"type {quote(nav_url)}", "press enter"], local_center=False)
                if res.get("ok"):
                    res["reused_blank_tab"] = True
                    self.last_nav_t = self.s.clock.now()
                out = await self._push_fresh_state(
                    res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"navigate({nav_url[:32]})", expect_change=True
                )
                self.ctx.record_action("open", target=nav_url, window=self._active_window(), ok=bool(out.get("ok")), verified=bool(out.get("ok")), at=self.s.clock.now())
                return out
        res = await self._run_act([f"open {quote(clean)}"], local_center=False)
        if res.get("ok"):
            self.last_nav_t = self.s.clock.now()
        out = await self._push_fresh_state(
            res, pre_frame=pre_frame, pre_window=pre_window, step_summary=f"open({clean})", expect_change=True
        )
        self.ctx.record_action("open", target=clean, window=self._active_window(), ok=bool(out.get("ok")), verified=bool(out.get("ok")), at=self.s.clock.now())
        return out

    async def tool_show_note(
        self,
        action: str = "show",
        id: str = "",
        title: str = "",
        text: str = "",
        x: int | float | None = None,
        y: int | float | None = None,
        anchor_target: str = "",
        ttl_ms: int = 45_000,
    ) -> dict:
        """Render, update, dismiss, or clear readable on-screen answer boxes via the
        existing click-through `ink.draw` overlay — never typing into another app and
        never stealing focus or blocking voice/takeover."""
        act = str(action or "show").strip().lower()
        if act not in {"show", "update", "dismiss", "clear"}:
            return {"ok": False, "error": f"unsupported show_note action {action!r}; use show, update, dismiss, or clear"}

        if act == "clear":
            cleared = self.ctx.clear_notes()
            await self.s.emit("ink.draw", shape="clear", params={})
            return {"ok": True, "action": "clear", "cleared": cleared, "active_note_count": 0}

        clean_id = re.sub(r"[^A-Za-z0-9_-]", "", str(id or "").strip())[:24]
        if act == "dismiss":
            if not clean_id:
                clean_id = self.ctx.latest_note_id() or ""
            if not clean_id:
                await self.s.emit("ink.draw", shape="clear", params={})
                return {"ok": True, "action": "dismiss", "id": "", "removed": False, "active_note_count": 0}
            removed = self.ctx.dismiss_note(clean_id)
            await self.s.emit("ink.draw", shape="text", params={"kind": "note", "op": "dismiss", "id": clean_id})
            return {
                "ok": True,
                "action": "dismiss",
                "id": clean_id,
                "removed": removed,
                "active_note_count": len(self.ctx.active_notes),
            }

        # Show or update a readable on-screen answer box (supports English, Urdu/RTL, Roman Urdu)
        clean_title = draw.strip_links(" ".join(str(title or "").split()))[:72]
        raw_lines = [draw.strip_links(" ".join(ln.split())) for ln in str(text or "").splitlines()]
        clean_text = "\n".join(ln for ln in raw_lines if ln).strip()[:650]
        if not clean_text:
            return {"ok": False, "error": "show_note requires non-empty `text`"}
        if draw.asks_for_secret(clean_title) or draw.asks_for_secret(clean_text):
            return {"ok": False, "error": "Refused: on-screen notes never ask for passwords or security codes."}

        if not clean_id:
            if act == "update" and self.ctx.latest_note_id():
                clean_id = self.ctx.latest_note_id() or "note_1"
            else:
                clean_id = f"note_{len(self.ctx.active_notes) + 1}"

        frame = self.s.ring.newest()
        fw = frame.width if frame is not None else 1920
        fh = frame.height if frame is not None else 1080
        ax: int | None = None
        ay: int | None = None

        clean_anchor = str(anchor_target or "").strip()
        if clean_anchor and self.resolver is not None and hasattr(self.resolver, "find_local"):
            hint_px = self._norm_to_px(x, y, frame) if (frame is not None and x is not None and y is not None) else None
            found = await self._find_local_once(clean_anchor, hint_px=hint_px, frame_size=(fw, fh))
            if found is not None:
                ax, ay = found.x, found.y

        if ax is None and x is not None and y is not None:
            if frame is not None:
                ax, ay = self._norm_to_px(x, y, frame)
            else:
                ax = round(max(0.0, min(1000.0, float(x))) * fw / 1000.0)
                ay = round(max(0.0, min(1000.0, float(y))) * fh / 1000.0)

        # Preserve prior position on `update` if no new coordinates were passed.
        # Unanchored general written answers default to centered slightly below Flare's indicator.
        prev = self.ctx.active_notes.get(clean_id)
        if ax is None and prev is not None:
            ax, ay = prev.anchor_x, prev.anchor_y
        px = ax if ax is not None else round(fw * 0.50)
        py = ay if ay is not None else round(min(fh * 0.16, 130))

        now = self.s.clock.now()
        rec = NoteRecord(
            id=clean_id,
            title=clean_title,
            text=clean_text,
            x=px,
            y=py,
            anchor_x=ax,
            anchor_y=ay,
            created_t=now,
            updated_t=now,
            context_window=self._active_window(),
        )
        evicted = self.ctx.upsert_note(rec, max_notes=6)
        for old_id in evicted:
            await self.s.emit("ink.draw", shape="text", params={"kind": "note", "op": "dismiss", "id": old_id})

        ttl = 0 if int(ttl_ms) == 0 else max(5_000, min(120_000, int(ttl_ms)))
        params: dict[str, Any] = {
            "kind": "note",
            "op": act,
            "id": clean_id,
            "title": clean_title,
            "text": clean_text,
            "x": px,
            "y": py,
            "frame_w": fw,
            "frame_h": fh,
        }
        if ax is not None and ay is not None:
            params["anchor_x"] = ax
            params["anchor_y"] = ay
        await self.s.emit("ink.draw", shape="text", params=params, color="#FF7246", ttl_ms=ttl)
        return {
            "ok": True,
            "action": act,
            "id": clean_id,
            "x": px,
            "y": py,
            "active_note_count": len(self.ctx.active_notes),
            "active_notes": [n.brief() for n in self.ctx.active_notes.values()],
        }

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
                        if _is_timeout_error(status):
                            return {
                                "ok": False,
                                "done": done,
                                "timed_out": True,
                                "unverified": True,
                                "do_not_replay": True,
                                "error": status,
                            }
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
                            await self.s.emit("computer.label.updated", label="Listening", detail=None)
                            return {
                                "ok": False, "done": done, "unconfirmed": True, "do_not_replay": True,
                                "error": "Action sent once. Screen result unconfirmed. Stop and do not retry.",
                            }
                        self._last_verified_frame = view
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
        b_state = getattr(getattr(self.backend, "session", None), "state", None)
        api_stats = {
            "connect_ms": getattr(b_state, "connect_ms", 0.0) if b_state is not None else 0.0,
            "send_p50_ms": _percentile(getattr(b_state, "send_latencies_ms", []), 50) if b_state is not None else None,
            "send_p95_ms": _percentile(getattr(b_state, "send_latencies_ms", []), 95) if b_state is not None else None,
            "retries": getattr(b_state, "retry_count", 0) if b_state is not None else 0,
            "errors": getattr(b_state, "error_count", 0) if b_state is not None else 0,
            "reconnects": getattr(b_state, "reconnect_count", 0) if b_state is not None else 0,
        }
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "latency_ms": {
                "speech_to_tool_p50": _percentile(m.speech_to_tool_ms, 50),
                "speech_to_tool_p95": _percentile(m.speech_to_tool_ms, 95),
                "tool_exec_p50": _percentile(m.tool_exec_ms, 50),
                "tool_exec_p95": _percentile(m.tool_exec_ms, 95),
            },
            "api": api_stats,
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model) + mins * PER_MINUTE.get(self.backend.model, 0.0), 5),
            "resolver": dict(self.resolver.stats) if self.resolver is not None else {},
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
