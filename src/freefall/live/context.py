"""Conversational context, window/tab history, and referent resolution for Flare Live.

Keeps lightweight, observable state across turns so multi-step requests,
follow-up corrections ("no, the previous tab", "the open Chrome window"),
unsaved-work safety checks, and active on-screen answer boxes stay grounded
in what the user actually saw and did — without hard-coding apps or websites.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_BROWSER_SUFFIX_RE = re.compile(
    r"\s+[-–—]\s+(?:Google\s+Chrome|Microsoft(?:\u200b)?\s+Edge|Mozilla\s+Firefox|"
    r"Brave|Opera|Vivaldi|Arc|Zen\s+Browser|Waterfox|Chromium|[A-Za-z0-9_.]+\s+Browser)(?:\s*\([^)]*\))?\s*$",
    re.I,
)
_BROWSER_EXE_RE = re.compile(
    r"\b(?:chrome|google\s+chrome|msedge|microsoft\s+edge|edge|firefox|brave|opera|vivaldi|arc|chromium|browser)\b",
    re.I,
)
_UNSAVED_TITLE_RE = re.compile(
    r"(?:^\s*[*•●]\s*\S|\s[*•●]\s*$|\b(?:unsaved|not\s+saved)\b|[\[(]\s*modified\s*[\])])",
    re.I,
)
_CORRECTION_RE = re.compile(
    r"^(?:no\b|nope\b|nahi\b|nah\b|not\s+that\b|actually\b|wait\b|instead\b|"
    r"i\s+meant\b|use\s+the\s+(?:other|previous|open|already\s+open)\b)",
    re.I,
)
_PREVIOUS_REF = {
    "previous",
    "prev",
    "prior",
    "earlier",
    "previous tab",
    "the previous tab",
    "prior tab",
    "earlier tab",
    "last tab",
    "the last tab",
    "pichla tab",
}
_CURRENT_REF = {
    "current",
    "this",
    "this one",
    "this tab",
    "current tab",
    "active",
    "active tab",
    "selected",
    "selected tab",
    "the current tab",
    "ye",
    "yeh",
    "ye wala",
    "yeh wala",
    "ye tab",
    "yeh tab",
    "is tab",
    "isko",
    "ise",
    "abhi wala",
}
_ORDINAL_WORDS: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "1": 1,
    "pehla": 1,
    "pehli": 1,
    "pehle": 1,
    "second": 2,
    "2nd": 2,
    "2": 2,
    "dusra": 2,
    "doosra": 2,
    "dusri": 2,
    "doosri": 2,
    "third": 3,
    "3rd": 3,
    "3": 3,
    "teesra": 3,
    "tisra": 3,
    "teesri": 3,
    "tisri": 3,
    "fourth": 4,
    "4th": 4,
    "4": 4,
    "chautha": 4,
    "fifth": 5,
    "5th": 5,
    "5": 5,
    "last": -1,
    "aakhri": -1,
    "akhri": -1,
}
_SHELL_WINDOW_RE = re.compile(
    r"\b(?:searchhost|searchapp|shellexperiencehost|startmenuexperiencehost|windows\s+search|taskbar|start\s+menu)\b",
    re.I,
)
_LAST_OPENED_REF = {
    "last_opened",
    "last opened",
    "newly opened",
    "the new tab",
    "previous new tab",
    "the previous new tab",
    "opened tab",
    "that new tab",
}
_PROFILE_PICKER_RE = re.compile(
    r"\b(?:who'?s\s+using|choose\s+a\s+profile|select\s+a?\s*profile|pick\s+a\s+profile|profile\s+picker)\b",
    re.I,
)


def is_browser_window(title: str) -> bool:
    """True when an observable window title or app name identifies a web browser."""
    t = (title or "").strip()
    if not t:
        return False
    return bool(_BROWSER_SUFFIX_RE.search(t) or _BROWSER_EXE_RE.search(t))


def extract_tab_title(window_title: str) -> str:
    """Strip a browser suffix from a full window title to get the active tab title."""
    t = (window_title or "").strip()
    if not t:
        return ""
    stripped = _BROWSER_SUFFIX_RE.sub("", t).strip()
    return stripped or t


def title_suggests_unsaved(title: str) -> bool:
    """Generalized check for unsaved/dirty document markers in window or tab titles."""
    t = (title or "").strip()
    if not t:
        return False
    tab = extract_tab_title(t)
    return bool(_UNSAVED_TITLE_RE.search(t) or _UNSAVED_TITLE_RE.search(tab))


def is_profile_picker_title(title: str) -> bool:
    """True when a window title looks like a browser profile chooser dialog."""
    return bool(_PROFILE_PICKER_RE.search((title or "").strip()))


def is_windows_shell_window(title: str) -> bool:
    """True when the foreground window is Windows Taskbar/Start/Search shell rather than an app."""
    return bool(_SHELL_WINDOW_RE.search((title or "").strip()))


def is_current_selection_ref(text: str) -> bool:
    """True when a referent means the currently selected/active item ('this one', 'ye wala', 'current')."""
    s = " ".join((text or "").strip().casefold().split()).rstrip(".!?")
    return s in _CURRENT_REF


def extract_ordinal(text: str) -> tuple[int | None, str]:
    """Extract a generalized 1-based ordinal (or -1 for 'last') from English or
    Roman Urdu/Hinglish text, returning `(ordinal, remaining_query)`."""
    tokens = re.findall(r"[a-z0-9]+", (text or "").casefold())
    if not tokens:
        return None, ""
    ord_val: int | None = None
    rest: list[str] = []
    for tok in tokens:
        if ord_val is None and tok in _ORDINAL_WORDS:
            ord_val = _ORDINAL_WORDS[tok]
            continue
        if tok in {"the", "tab", "tabs", "wala", "wali", "wale", "one", "number", "no"}:
            continue
        rest.append(tok)
    return ord_val, " ".join(rest)


def is_followup_correction(utterance: str) -> bool:
    """True when an utterance starts like a conversational correction/refinement."""
    return bool(_CORRECTION_RE.search((utterance or "").strip()))


def tab_title_matches(active_window_or_tab: str, target: str) -> bool:
    """Generalized token/substring match between an observable tab/window title and a target."""
    q = (target or "").strip().casefold()
    if not q:
        return False
    full = (active_window_or_tab or "").strip().casefold()
    tab = extract_tab_title(active_window_or_tab).casefold()
    if not full and not tab:
        return False
    if q in tab or q in full:
        return True
    q_tokens = [w for w in re.findall(r"[a-z0-9]+", q) if len(w) >= 2 and w not in {"the", "tab", "window", "page", "open"}]
    if not q_tokens:
        return False
    hay_tokens = set(re.findall(r"[a-z0-9]+", tab + " " + full))
    hits = sum(1 for tok in q_tokens if tok in hay_tokens or any(h.startswith(tok) for h in hay_tokens))
    return hits == len(q_tokens)


@dataclass
class NoteRecord:
    id: str
    title: str
    text: str
    x: int
    y: int
    anchor_x: int | None = None
    anchor_y: int | None = None
    created_t: float = 0.0
    updated_t: float = 0.0
    context_window: str = ""

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "preview": self.text[:60],
            "x": self.x,
            "y": self.y,
        }


@dataclass
class ActionRecord:
    tool: str
    target: str = ""
    window: str = ""
    tab: str = ""
    ok: bool = True
    verified: bool = True
    error: str = ""
    at: float = 0.0


@dataclass
class PendingClarification:
    kind: str  # "tab" | "click"
    action: str
    query: str
    candidates: list[str] = field(default_factory=list)
    asked_at: float = 0.0
    turn_count_at_ask: int = 0


@dataclass
class ConversationContext:
    """Observable conversational state across turns (windows, tabs, corrections, notes)."""

    turns: list[str] = field(default_factory=list)
    window_history: list[str] = field(default_factory=list)
    tab_history: list[str] = field(default_factory=list)
    opened_tabs: list[str] = field(default_factory=list)
    closed_tabs: list[str] = field(default_factory=list)
    active_notes: dict[str, NoteRecord] = field(default_factory=dict)
    last_action: ActionRecord | None = None
    pending_clarification: PendingClarification | None = None

    def record_utterance(self, text: str) -> bool:
        """Record a finalized user utterance; returns True if it looks like a correction."""
        clean = " ".join((text or "").split())
        if not clean:
            return False
        if not self.turns or self.turns[-1] != clean:
            self.turns.append(clean)
            if len(self.turns) > 10:
                self.turns = self.turns[-10:]
        return is_followup_correction(clean)

    def observe_window(self, window_title: str, *, opened_new_tab: bool = False) -> None:
        """Update window and browser tab visit stacks from an observable foreground title."""
        win = (window_title or "").strip()
        if not win:
            return
        if not self.window_history or self.window_history[-1] != win:
            self.window_history.append(win)
            if len(self.window_history) > 12:
                self.window_history = self.window_history[-12:]
        if is_browser_window(win):
            tab = extract_tab_title(win)
            if tab and (not self.tab_history or self.tab_history[-1] != tab):
                self.tab_history.append(tab)
                if len(self.tab_history) > 12:
                    self.tab_history = self.tab_history[-12:]
            if opened_new_tab and tab:
                self.opened_tabs.append(tab)
                if len(self.opened_tabs) > 8:
                    self.opened_tabs = self.opened_tabs[-8:]

    def record_closed_tab(self, tab_title: str) -> None:
        tab = extract_tab_title(tab_title)
        if not tab:
            return
        self.closed_tabs.append(tab)
        if len(self.closed_tabs) > 8:
            self.closed_tabs = self.closed_tabs[-8:]
        # Remove the closed tab from opened_tabs and trailing tab_history so
        # subsequent "previous tab" references never point at an already-closed tab.
        self.opened_tabs = [t for t in self.opened_tabs if t != tab]
        self.tab_history = [t for t in self.tab_history if t != tab]

    def record_action(
        self,
        tool: str,
        *,
        target: str = "",
        window: str = "",
        ok: bool = True,
        verified: bool = True,
        error: str = "",
        at: float = 0.0,
    ) -> None:
        self.last_action = ActionRecord(
            tool=tool,
            target=target,
            window=window,
            tab=extract_tab_title(window) if is_browser_window(window) else "",
            ok=ok,
            verified=verified,
            error=error,
            at=at,
        )

    @property
    def current_window(self) -> str:
        return self.window_history[-1] if self.window_history else ""

    @property
    def previous_window(self) -> str:
        if len(self.window_history) < 2:
            return ""
        cur = self.window_history[-1]
        for w in reversed(self.window_history[:-1]):
            if w != cur:
                return w
        return ""

    @property
    def current_tab(self) -> str:
        return self.tab_history[-1] if self.tab_history else ""

    @property
    def previous_tab(self) -> str:
        if len(self.tab_history) < 2:
            return ""
        cur = self.tab_history[-1]
        for t in reversed(self.tab_history[:-1]):
            if t != cur:
                return t
        return ""

    def resolve_tab_referent(self, target: str, *, active_window: str = "") -> tuple[str | None, str | None]:
        """Resolve a spoken/tool tab referent against observable state.
        Returns `(resolved_title, reason_if_unresolved)` where reason is
        `"ambiguous_previous"` or `"ambiguous_opened"` when clarification is needed."""
        raw = " ".join((target or "").strip().split())
        low = raw.casefold()
        if not low or low in _CURRENT_REF:
            cur = extract_tab_title(active_window) if is_browser_window(active_window) else self.current_tab
            return (cur or None), None
        if low in _PREVIOUS_REF:
            cur = extract_tab_title(active_window) if is_browser_window(active_window) else self.current_tab
            for t in reversed(self.tab_history):
                if t and t != cur:
                    return t, None
            return None, "ambiguous_previous"
        if low in _LAST_OPENED_REF:
            if self.opened_tabs:
                return self.opened_tabs[-1], None
            # Fall back to prior tab if it was a blank/new tab
            cur = extract_tab_title(active_window) if is_browser_window(active_window) else self.current_tab
            for t in reversed(self.tab_history):
                if t and t != cur and "new tab" in t.casefold():
                    return t, None
            return None, "ambiguous_opened"
        return raw, None

    def upsert_note(self, rec: NoteRecord, *, max_notes: int = 6) -> list[str]:
        """Insert or update an on-screen answer box; returns IDs of any evicted oldest boxes."""
        evicted: list[str] = []
        if rec.id in self.active_notes:
            prev = self.active_notes[rec.id]
            rec.created_t = prev.created_t
        self.active_notes[rec.id] = rec
        while len(self.active_notes) > max_notes:
            oldest_id = min(self.active_notes.values(), key=lambda n: n.updated_t).id
            if oldest_id == rec.id:
                break
            self.active_notes.pop(oldest_id, None)
            evicted.append(oldest_id)
        return evicted

    def latest_note_id(self) -> str | None:
        if not self.active_notes:
            return None
        return max(self.active_notes.values(), key=lambda n: n.updated_t).id

    def set_clarification(
        self, kind: str, action: str, query: str, candidates: list[str], *, now: float = 0.0
    ) -> None:
        self.pending_clarification = PendingClarification(
            kind=kind,
            action=action,
            query=" ".join((query or "").strip().casefold().split()),
            candidates=list(candidates[:6]),
            asked_at=now,
            turn_count_at_ask=len(self.turns),
        )

    def matches_pending_clarification(
        self, kind: str, action: str, query: str, *, now: float = 0.0, max_age_s: float = 35.0
    ) -> bool:
        pc = self.pending_clarification
        if pc is None:
            return False
        if pc.kind != kind or pc.action != action:
            return False
        if max_age_s > 0 and now > 0 and pc.asked_at > 0 and (now - pc.asked_at) > max_age_s:
            self.pending_clarification = None
            return False
        q = " ".join((query or "").strip().casefold().split())
        return not q or q == pc.query or q in pc.query or pc.query in q

    def clear_clarification(self) -> None:
        self.pending_clarification = None

    def dismiss_note(self, note_id: str) -> bool:
        return self.active_notes.pop(note_id, None) is not None

    def clear_notes(self) -> int:
        n = len(self.active_notes)
        self.active_notes.clear()
        return n

    def compact_snapshot(self) -> dict[str, Any]:
        snap: dict[str, Any] = {}
        if self.current_window:
            snap["active_window"] = self.current_window
        if self.previous_window:
            snap["previous_window"] = self.previous_window
        if self.current_tab:
            snap["current_tab"] = self.current_tab
        if self.previous_tab:
            snap["previous_tab"] = self.previous_tab
        if self.opened_tabs:
            snap["opened_tabs"] = self.opened_tabs[-3:]
        if self.active_notes:
            snap["active_notes"] = [n.brief() for n in self.active_notes.values()]
        if self.pending_clarification is not None:
            snap["pending_clarification"] = {
                "kind": self.pending_clarification.kind,
                "action": self.pending_clarification.action,
                "query": self.pending_clarification.query,
                "options": self.pending_clarification.candidates[:4],
            }
        return snap
