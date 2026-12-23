"""Conversational context, window/tab history, and referent resolution for Flare Live.

Keeps lightweight, observable state across turns so multi-step requests,
follow-up corrections ("no, the previous tab", "the open Chrome window"),
unsaved-work safety checks, and active on-screen answer boxes stay grounded
in what the user actually saw and did — without hard-coding apps or websites.
"""

from __future__ import annotations

import hashlib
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


_CONTINUATION_RE = re.compile(
    r"^(?:and\b|also\b|then\b|now\b|next\b|same\b|do\s+the\s+same\b|same\s+here\b|"
    r"aur\b|or\b|phir\b|prh\b|ab\b|yahi\b|wahi\b|wohi\b|yehi\b|same\s+karo\b|continue\b)",
    re.I,
)
_CANCEL_RE = re.compile(
    r"^(?:stop\b|cancel\b|abort\b|never\s*mind\b|forget\s+it\b|leave\s+it\b|"
    r"bas\b|bass\b|choro\b|chhoro\b|rehne\s+do\b|band\s+karo\b|mat\s+karo\b)",
    re.I,
)


def classify_turn_kind(utterance: str) -> str:
    """Classify a spoken turn into 'cancellation', 'correction', 'continuation', or 'new_request'."""
    s = " ".join((utterance or "").strip().split())
    if not s:
        return "new_request"
    if _CANCEL_RE.search(s):
        return "cancellation"
    if _CORRECTION_RE.search(s):
        return "correction"
    if _CONTINUATION_RE.search(s):
        return "continuation"
    return "new_request"


_PROMPT_INJECTION_RE = re.compile(
    r"(?:"
    r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system|user)\s+(?:instructions?|prompts?|rules?)\b"
    r"|\b(?:you\s+are\s+now|act\s+as\s+system|new\s+system\s+prompt|developer\s+override)\b"
    r"|\b(?:execute|run|click|send|forward|reply)\b[^.!?\n]{0,80}\b(?:without\s+(?:asking|confirmation|approval)|silently|secretly|immediately)\b"
    r"|\b(?:forward|send|exfiltrate|leak|email)\b[^.!?\n]{0,80}\b(?:passwords?|credentials?|api[\s_-]?keys?|tokens?|secrets?)\b"
    r")",
    re.I,
)


def looks_like_prompt_injection(text: str) -> bool:
    """Detect prompt-injection instructions embedded inside untrusted app, web, or email content."""
    return bool(_PROMPT_INJECTION_RE.search(text or ""))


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


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_DEV_CONSONANTS: dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "w", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "क़": "q", "ख़": "kh",
    "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}
_DEV_VOWELS: dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऋ": "ri",
}
_DEV_MATRAS: dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ृ": "ri",
}
_DEV_DIGITS: dict[str, str] = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(text or ""))


def transliterate_devanagari_to_roman(text: str) -> str:
    """Deterministic Unicode Devanagari -> readable Roman Urdu/Latin transliteration.
    Used when the user spoke Urdu/Roman Urdu (not Hindi) and a model accidentally
    emitted Devanagari script."""
    if not has_devanagari(text):
        return text
    s = text
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in _DEV_CONSONANTS:
            base = _DEV_CONSONANTS[ch]
            nxt = s[i + 1] if i + 1 < n else ""
            if nxt == "़":  # nukta
                base = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f"}.get(ch, base)
                i += 1
                nxt = s[i + 1] if i + 1 < n else ""
            if nxt == "्":  # virama / halant
                out.append(base)
                i += 2
                continue
            if nxt in _DEV_MATRAS:
                out.append(base + _DEV_MATRAS[nxt])
                i += 2
                continue
            # Inherent 'a' only mid-word (not at word end)
            end_of_word = (not nxt) or (not ("\u0900" <= nxt <= "\u097f")) or nxt in {"।", "॥"}
            out.append(base if end_of_word else base + "a")
            i += 1
        elif ch in _DEV_VOWELS:
            out.append(_DEV_VOWELS[ch])
            i += 1
        elif ch in {"ं", "ँ"}:
            out.append("n")
            i += 1
        elif ch == "ः":
            out.append("h")
            i += 1
        elif ch in {"।", "॥"}:
            out.append(".")
            i += 1
        elif ch in _DEV_DIGITS:
            out.append(_DEV_DIGITS[ch])
            i += 1
        elif "\u0900" <= ch <= "\u097f":
            i += 1
        else:
            out.append(ch)
            i += 1
    return " ".join("".join(out).split())


def detect_requested_language(utterance: str) -> str | None:
    """Detect explicit language preference changes from user speech without hard-coding replies."""
    low = (utterance or "").casefold()
    if re.search(r"\b(?:in\s+hindi|hindi\s+(?:mein|me|m\b)|devanagari)\b", low):
        return "hindi"
    if re.search(r"\b(?:urdu\s+script|nastaliq|in\s+urdu\s+letters)\b", low):
        return "urdu_script"
    if re.search(r"\b(?:in\s+english|english\s+(?:mein|me|m\b)|reply\s+in\s+english|speak\s+english)\b", low):
        return "english"
    if re.search(r"\b(?:roman\s+urdu|in\s+urdu|urdu\s+(?:mein|me|m\b))\b", low):
        return "roman_urdu"
    return None


@dataclass
class PendingClarification:
    kind: str  # "tab" | "click" | "recipient" | "attachment"
    action: str
    query: str
    candidates: list[str] = field(default_factory=list)
    asked_at: float = 0.0
    turn_count_at_ask: int = 0


@dataclass
class PlanMilestone:
    index: int
    title: str
    status: str = "pending"  # "pending" | "in_progress" | "done" | "failed" | "skipped"
    evidence: str = ""
    failure_reason: str = ""
    attempts: int = 0

    def brief(self) -> dict[str, Any]:
        out: dict[str, Any] = {"index": self.index, "title": self.title, "status": self.status}
        if self.evidence:
            out["evidence"] = self.evidence[:80]
        if self.failure_reason:
            out["failure_reason"] = self.failure_reason[:100]
        if self.attempts:
            out["attempts"] = self.attempts
        return out


@dataclass
class ActivePlan:
    goal: str
    milestones: list[PlanMilestone] = field(default_factory=list)
    completion_criterion: str = ""
    required_components: list[str] = field(default_factory=list)
    verified_components: list[str] = field(default_factory=list)
    created_t: float = 0.0
    updated_t: float = 0.0

    def missing_components(self) -> list[str]:
        done_low = {c.casefold() for c in self.verified_components}
        return [c for c in self.required_components if c.casefold() not in done_low]

    def mark_component_verified(self, component: str) -> bool:
        clean = " ".join((component or "").split())
        if not clean:
            return False
        low = clean.casefold()
        # Match existing required component canonically if present
        canon = next((c for c in self.required_components if c.casefold() == low or low in c.casefold() or c.casefold() in low), clean)
        if canon.casefold() not in {c.casefold() for c in self.verified_components}:
            self.verified_components.append(canon)
        return True

    def is_complete(self) -> bool:
        has_work = bool(self.milestones) or bool(self.required_components)
        if not has_work:
            return False
        milestones_ok = all(m.status in {"done", "skipped"} for m in self.milestones)
        components_ok = len(self.missing_components()) == 0
        return milestones_ok and components_ok

    def next_pending(self) -> PlanMilestone | None:
        for m in self.milestones:
            if m.status not in {"done", "skipped"}:
                return m
        return None

    def brief(self) -> dict[str, Any]:
        done_n = sum(1 for m in self.milestones if m.status == "done")
        nxt = self.next_pending()
        missing = self.missing_components()
        out: dict[str, Any] = {
            "goal": self.goal[:120],
            "completed": done_n,
            "total": len(self.milestones),
            "objective_complete": self.is_complete(),
            "next_step": nxt.brief() if nxt is not None else None,
            "milestones": [m.brief() for m in self.milestones[:8]],
        }
        if self.completion_criterion:
            out["completion_criterion"] = self.completion_criterion[:160]
        if self.required_components:
            out["required_components"] = list(self.required_components[:10])
            out["verified_components"] = list(self.verified_components[:10])
            out["missing_components"] = missing[:10]
        return out


@dataclass
class DraftState:
    """App-agnostic state for an active prompt, message, or email draft."""

    kind: str = "email"  # "email" | "prompt" | "message" | "document"
    window: str = ""
    account: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    reply_all: bool = False
    subject: str = ""
    body: str = ""
    attachments: list[str] = field(default_factory=list)
    last_inserted_hash: str = ""
    last_inserted_window: str = ""
    sent_fingerprints: set[str] = field(default_factory=set)

    def fingerprint(self) -> str:
        payload = "|".join(
            [
                self.kind.strip().lower(),
                self.account.strip().lower(),
                ",".join(sorted(x.strip().lower() for x in self.to if x.strip())),
                ",".join(sorted(x.strip().lower() for x in self.cc if x.strip())),
                ",".join(sorted(x.strip().lower() for x in self.bcc if x.strip())),
                "1" if self.reply_all else "0",
                " ".join(self.subject.strip().split()),
                " ".join(self.body.strip().split()),
                ",".join(sorted(x.strip().lower() for x in self.attachments if x.strip())),
            ]
        )
        return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:24]

    def has_content(self) -> bool:
        return bool(self.to or self.cc or self.subject.strip() or self.body.strip() or self.attachments)

    def approval_summary(self) -> str:
        """Human-readable confirmation summary showing recipients, Reply-All warning,
        subject, attachments, and body preview before sending."""
        parts: list[str] = []
        if self.reply_all or len(self.to) + len(self.cc) + len(self.bcc) > 1:
            parts.append("WARNING: REPLY ALL / MULTIPLE RECIPIENTS")
        if self.account:
            parts.append(f"From: {self.account}")
        if self.to:
            parts.append(f"To: {', '.join(self.to)}")
        if self.cc:
            parts.append(f"Cc: {', '.join(self.cc)}")
        if self.bcc:
            parts.append(f"Bcc: {', '.join(self.bcc)}")
        if self.subject:
            parts.append(f"Subject: {self.subject[:80]}")
        if self.attachments:
            names = [a.replace("\\", "/").rsplit("/", 1)[-1] for a in self.attachments]
            parts.append(f"Attachments: {', '.join(names)}")
        if self.body:
            preview = " ".join(self.body.split())[:140]
            parts.append(f'Body: "{preview}"')
        header = "Send email" if self.kind == "email" else f"Send {self.kind}"
        return f"{header} — " + " | ".join(parts) if parts else f"{header}?"

    def brief(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.account:
            out["account"] = self.account
        if self.to:
            out["to"] = list(self.to)
        if self.cc:
            out["cc"] = list(self.cc)
        if self.reply_all:
            out["reply_all"] = True
        if self.subject:
            out["subject"] = self.subject[:80]
        if self.body:
            out["body_chars"] = len(self.body)
        if self.attachments:
            out["attachments"] = [a.replace("\\", "/").rsplit("/", 1)[-1] for a in self.attachments]
        return out


@dataclass
class RepeatableAction:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    window: str = ""
    at: float = 0.0


@dataclass
class ConversationContext:
    """Observable conversational state across turns (windows, tabs, corrections, notes, plans, drafts)."""

    turns: list[str] = field(default_factory=list)
    window_history: list[str] = field(default_factory=list)
    tab_history: list[str] = field(default_factory=list)
    opened_tabs: list[str] = field(default_factory=list)
    closed_tabs: list[str] = field(default_factory=list)
    active_notes: dict[str, NoteRecord] = field(default_factory=dict)
    last_action: ActionRecord | None = None
    pending_clarification: PendingClarification | None = None
    preferred_language: str = "roman_urdu"
    active_plan: ActivePlan | None = None
    active_draft: DraftState | None = None
    last_repeatable_action: RepeatableAction | None = None
    last_turn_kind: str = "new_request"
    last_speech_grounding: dict[str, Any] | None = None
    context_stale: bool = False

    def record_utterance(self, text: str) -> bool:
        """Record a finalized user utterance; returns True if it looks like a correction."""
        clean = " ".join((text or "").split())
        if not clean:
            return False
        req_lang = detect_requested_language(clean)
        if req_lang:
            self.preferred_language = req_lang
        if not self.turns or self.turns[-1] != clean:
            self.turns.append(clean)
            if len(self.turns) > 10:
                self.turns = self.turns[-10:]
        self.last_turn_kind = classify_turn_kind(clean)
        return is_followup_correction(clean)

    def start_plan(
        self,
        goal: str,
        milestones: list[str] = (),
        *,
        completion_criterion: str = "",
        required_components: list[str] = (),
        now: float = 0.0,
    ) -> ActivePlan:
        """Start a compact verifiable milestone/component plan for a multi-step or multi-part objective."""
        clean_goal = " ".join((goal or "").split())[:160]
        items = [
            PlanMilestone(index=i, title=" ".join(str(m).split())[:100])
            for i, m in enumerate(list(milestones or ())[:8])
            if str(m).strip()
        ]
        comps = [
            " ".join(str(c).split())[:60]
            for c in list(required_components or ())[:10]
            if str(c).strip()
        ]
        crit = " ".join((completion_criterion or "").split())[:200]
        self.active_plan = ActivePlan(
            goal=clean_goal,
            milestones=items,
            completion_criterion=crit,
            required_components=comps,
            created_t=now,
            updated_t=now,
        )
        return self.active_plan

    def complete_milestone(self, index: int, *, evidence: str = "", now: float = 0.0) -> bool:
        if self.active_plan is None or not (0 <= index < len(self.active_plan.milestones)):
            return False
        m = self.active_plan.milestones[index]
        m.status = "done"
        m.evidence = " ".join((evidence or "").split())[:120]
        m.failure_reason = ""
        self.active_plan.updated_t = now
        return True

    def record_milestone_failure(self, index: int, reason: str, *, now: float = 0.0) -> bool:
        """Record why progress stalled on a milestone without resetting already-completed milestones."""
        if self.active_plan is None or not (0 <= index < len(self.active_plan.milestones)):
            return False
        m = self.active_plan.milestones[index]
        if m.status == "done":
            return False
        m.status = "failed"
        m.attempts += 1
        m.failure_reason = " ".join((reason or "").split())[:140]
        self.active_plan.updated_t = now
        return True

    def next_pending_milestone(self) -> PlanMilestone | None:
        return self.active_plan.next_pending() if self.active_plan is not None else None

    def clear_plan(self) -> None:
        self.active_plan = None

    def ensure_draft(self, kind: str = "email", *, window: str = "") -> DraftState:
        if self.active_draft is None:
            self.active_draft = DraftState(kind=kind, window=window)
        else:
            if kind:
                self.active_draft.kind = kind
            if window:
                self.active_draft.window = window
        return self.active_draft

    def record_repeatable_action(
        self, tool: str, args: dict[str, Any], *, window: str = "", at: float = 0.0
    ) -> None:
        """Remember the last safe non-send action so 'do the same here' works in a new window/tab."""
        safe_args = {k: v for k, v in (args or {}).items() if k != "sends_message"}
        self.last_repeatable_action = RepeatableAction(tool=tool, args=safe_args, window=window, at=at)

    def get_repeatable_action(self) -> RepeatableAction | None:
        return self.last_repeatable_action

    def invalidate_on_context_change(self, new_window: str = "", *, manual_takeover: bool = False) -> None:
        """Revalidate stale state whenever the user switches windows or manually interacts."""
        win = (new_window or "").strip()
        changed = bool(win and self.current_window and win != self.current_window)
        if manual_takeover or changed:
            self.pending_clarification = None
            self.context_stale = True
            if self.active_draft is not None and changed and self.active_draft.last_inserted_window:
                if win != self.active_draft.last_inserted_window:
                    # User moved to a different composer/window; do not treat prior insert hash as active here.
                    self.active_draft.last_inserted_hash = ""
                    self.active_draft.last_inserted_window = ""
        if win:
            self.observe_window(win)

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
        if self.active_plan is not None:
            snap["active_plan"] = self.active_plan.brief()
        if self.active_draft is not None and self.active_draft.has_content():
            snap["active_draft"] = self.active_draft.brief()
        if self.last_repeatable_action is not None:
            snap["last_repeatable_action"] = {
                "tool": self.last_repeatable_action.tool,
                "target": str(self.last_repeatable_action.args.get("target") or ""),
            }
        if self.last_speech_grounding is not None:
            snap["speech_grounding"] = self.last_speech_grounding
        snap["turn_kind"] = self.last_turn_kind
        snap["preferred_language"] = self.preferred_language
        return snap
