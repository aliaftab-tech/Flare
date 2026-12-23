"""Contextual multilingual speech grounding for Pakistani Urdu, Roman Urdu, and English.

Resolves accented, mispronounced, hesitated, self-corrected, or STT-garbled
utterances dynamically against live runtime entities (visible AX/OCR labels,
open windows, visible tabs, contacts, filenames) and optional STT alternatives —
with ZERO hard-coded phrase dictionaries, user-specific word maps, or app lists.

Design principles:
- Generalized South Asian / Urdu-English phonetic normalization (`v<->w`, `p<->f`,
  `q<->k`, `z<->s`, `sh<->s`, vowel & double-letter folding, consonant skeleton).
- Compares STT alternatives when available instead of blindly trusting alt[0].
- Resolves obvious single-winner low-risk targets silently (< 1-2 ms, zero extra API calls).
- Flags genuine ambiguity on high-stakes targets (similar-sounding contacts,
  filenames, amounts, consequential actions) for ONE short targeted clarification.
- Preserves exact dictated text and proper names untouched in dictation mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Sequence

_WORD_RE = re.compile(r"[a-z0-9]+", re.I)

# Structural conversational hesitation fillers (stripped only when grounding commands,
# NEVER stripped from dictated draft text).
_FILLERS = frozenset({
    "um", "umm", "uh", "uhh", "uhm", "er", "err", "hm", "hmm",
    "acha", "achha", "yaar", "yar", "yrr", "bhai", "matlab", "wo", "woh",
    "like", "basically", "please", "plz", "kindly", "zara", "thora",
})

# Generic command/function words ignored when extracting candidate entity mentions.
_CMD_STOP = frozenset({
    "open", "close", "click", "tap", "press", "select", "focus", "switch",
    "show", "start", "launch", "run", "go", "to", "on", "in", "at", "the",
    "a", "an", "my", "this", "that", "it", "pe", "par", "pr", "mein", "me",
    "ko", "ki", "ka", "ke", "se", "karo", "kro", "kr", "krdo", "kardo",
    "kar", "do", "de", "dena", "kholo", "khol", "band", "bhejo", "send",
    "mail", "email", "message", "msg", "chat", "file", "button", "icon",
    "tab", "window", "app", "prompt", "likho", "write", "type", "attach",
    "kam", "zyada", "thori", "thoda", "please", "with", "for", "of", "and",
})

# Mid-utterance self-correction pivots (English + Roman Urdu/Hinglish).
_CORRECTION_PIVOT_RE = re.compile(
    r"\b(?:nahi\s+nahi|nahi\s+wait|nahi\s+balke|nahi\s+balkay|no\s+wait|no\s+no|"
    r"actually\s+wait|wait\s+no|sorry\s+no|i\s+meant|i\s+mean|balkay|balke|instead\s+of\s+that)\b",
    re.I,
)

# Explicit numeric uncertainty / spoken alternative amounts (e.g. "fifty or fifteen", "15 ya 50").
_NUM_WORDS = (
    r"(?:\d+(?:[.,]\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|crore|"
    r"ek|do|teen|chaar|paanch|das|pandrah|bees|tees|chalees|pachas|sau|hazaar|hazar)"
)
_AMBIGUOUS_AMOUNT_RE = re.compile(
    rf"\b{_NUM_WORDS}\s+(?:or|ya|nahi\s+ya|maybe)\s+{_NUM_WORDS}\b",
    re.I,
)

_HIGH_STAKES_MODES = frozenset({"recipient", "attachment", "amount", "consequential"})


def phonetic_key(token: str) -> str:
    """Generalized Urdu-English / South-Asian phonetic normalization key.
    Zero hard-coded word pairs — maps predictable orthographic & accent shifts."""
    s = re.sub(r"[^a-z0-9]", "", (token or "").casefold())
    if not s:
        return ""
    # Common digraphs/trigraphs and aspirated Urdu-English consonants
    for src, dst in (
        ("igh", "i"),
        ("ph", "f"),
        ("gh", "g"),
        ("kh", "k"),
        ("sh", "s"),
        ("zh", "s"),
        ("ch", "c"),
        ("th", "t"),
        ("dh", "d"),
        ("bh", "b"),
        ("ck", "k"),
        ("qu", "kw"),
        ("wh", "w"),
        ("ee", "i"),
        ("ea", "i"),
        ("ie", "i"),
        ("oo", "u"),
        ("ou", "u"),
        ("ai", "e"),
        ("ay", "e"),
        ("ey", "e"),
        ("aa", "a"),
    ):
        s = s.replace(src, dst)
    # Single-letter accent equivalences (`v<->w`, `q<->k`, `z<->s`, hard `c->k`, `x->ks`)
    out: list[str] = []
    n = len(s)
    for i, ch in enumerate(s):
        nxt = s[i + 1] if i + 1 < n else ""
        if ch == "v":
            mapped = "w"
        elif ch == "q":
            mapped = "k"
        elif ch == "z":
            mapped = "s"
        elif ch == "x":
            mapped = "ks"
        elif ch == "c":
            mapped = "s" if nxt in {"e", "i", "y"} else "k"
        elif ch == "y" and i > 0:
            mapped = "i"
        elif ch == "h" and i > 0 and out and out[-1] not in {"a", "e", "i", "o", "u"}:
            # Drop post-consonant aspiration/silent h ("ahsan" vs "asan", "farhaan" vs "farhan")
            continue
        else:
            mapped = ch
        if not out or out[-1] != mapped:
            out.append(mapped)
    return "".join(out)


def consonant_skeleton(token: str) -> str:
    """Consonant skeleton preserving initial sound and all consonant/digit structure
    so vowel shifts ("votsapp" vs "whatsapp", "braitnes" vs "brightness",
    "rishad" vs "rashid", "kompoz" vs "compose") score cleanly without word lists."""
    pk = phonetic_key(token)
    if not pk:
        return ""
    vowels = frozenset("aeiou")
    # Drop all vowels except keep first char if it's a vowel only when word is short
    skel = "".join(ch for idx, ch in enumerate(pk) if ch not in vowels or (idx == 0 and len(pk) <= 4))
    return skel or pk


def phonetic_similarity(a: str, b: str) -> float:
    """Blended lexical + phonetic + consonant-skeleton similarity in [0.0, 1.0]."""
    sa = re.sub(r"[^a-z0-9]", "", (a or "").casefold())
    sb = re.sub(r"[^a-z0-9]", "", (b or "").casefold())
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    pka, pkb = phonetic_key(sa), phonetic_key(sb)
    if pka == pkb and len(pka) >= 3:
        return 0.96
    raw_r = SequenceMatcher(None, sa, sb).ratio()
    pk_r = SequenceMatcher(None, pka, pkb).ratio()
    ska, skb = consonant_skeleton(sa), consonant_skeleton(sb)
    sk_r = SequenceMatcher(None, ska, skb).ratio() if (ska and skb) else pk_r
    # Guard against wildly different-length unrelated short tokens matching on 1 consonant
    len_ratio = min(len(sa), len(sb)) / max(len(sa), len(sb))
    if len_ratio < 0.45 and min(len(ska), len(skb)) < 3:
        return round(raw_r * 0.7, 4)
    # Exact consonant skeleton match for words >= 4 chars (e.g. votsapp/whatsapp -> wtsp,
    # rishad/rashid -> rsd, kompoz/compose -> kmps, notpad/notepad -> ntpd)
    if ska == skb and len(ska) >= 3 and len_ratio >= 0.60:
        return round(max(0.90, 0.35 * raw_r + 0.35 * pk_r + 0.30 * sk_r), 4)
    # Prefix bonus when user spoke an abbreviated or trailing-clipped form
    if len(pka) >= 4 and len(pkb) >= 4 and (pkb.startswith(pka) or pka.startswith(pkb)):
        return round(max(0.84, 0.30 * raw_r + 0.40 * pk_r + 0.30 * sk_r), 4)
    return round(0.30 * raw_r + 0.40 * pk_r + 0.30 * sk_r, 4)


def resolve_self_correction(text: str) -> tuple[str, bool]:
    """If the user corrected themselves mid-utterance ('notepad kholo nahi nahi chrome kholo',
    'click inbox actually wait click drafts'), isolate the revised clause."""
    raw = " ".join((text or "").split())
    if not raw:
        return "", False
    matches = list(_CORRECTION_PIVOT_RE.finditer(raw))
    if not matches:
        return raw, False
    after = raw[matches[-1].end() :].strip(" ,.;:-")
    if after:
        return after, True
    return raw, False


def strip_hesitation_fillers(text: str) -> str:
    """Remove leading/isolated spoken hesitation fillers without altering entity names."""
    toks = (text or "").split()
    if not toks:
        return ""
    while toks and toks[0].strip(",.!?").casefold() in _FILLERS:
        toks.pop(0)
    return " ".join(toks)


def _entity_score(utterance: str, entity: str, *, allow_stop_words: bool = False) -> float:
    """Score how well an utterance mentions a runtime visible entity using
    exact substring, joined-bigram, and multi-token phonetic similarity."""
    e_raw = (entity or "").strip()
    if not e_raw:
        return 0.0
    u_low = utterance.casefold()
    e_low = e_raw.casefold()
    if re.search(rf"(?<!\w){re.escape(e_low)}(?!\w)", u_low):
        return 1.0

    u_toks_all = _WORD_RE.findall(u_low)
    e_toks = _WORD_RE.findall(e_low)
    if not u_toks_all or not e_toks:
        return 0.0

    # Filter generic command/filler tokens when matching single-word non-command entities,
    # unless the entity itself is a command verb like "Compose", "Attach", "Send", "Close".
    e_set = set(e_toks)
    if allow_stop_words or (e_set & (_CMD_STOP | _FILLERS)):
        u_toks = [t for t in u_toks_all if t not in _FILLERS or t in e_set]
    else:
        u_toks = [t for t in u_toks_all if t not in _CMD_STOP and t not in _FILLERS]
    if not u_toks:
        u_toks = u_toks_all

    # Build candidate spans from utterance: single tokens + joined adjacent bigrams
    # (catches "g mail" -> "gmail", "whats app" -> "whatsapp", "not pad" -> "notepad").
    u_spans = list(u_toks)
    for i in range(len(u_toks) - 1):
        u_spans.append(u_toks[i] + u_toks[i + 1])

    # Single-word entity (or joined entity name)
    e_joined = "".join(e_toks)
    if len(e_toks) == 1:
        # Also match file stems cleanly (e.g. "report_q1.pdf" -> tokens ["report", "q1", "pdf"])
        return max(phonetic_similarity(sp, e_toks[0]) for sp in u_spans)

    # Multi-word entity (e.g. "Google Chrome", "Visual Studio Code", "Ali Abbas", "report_q1.pdf"):
    # Check both joined form ("googlechrome" vs "goglekrome") and per-token best matches.
    joined_best = max(phonetic_similarity(sp, e_joined) for sp in u_spans)
    # Ignore file extension tokens like "pdf"/"txt"/"docx" when scoring spoken mentions
    _EXTS = {"pdf", "txt", "doc", "docx", "xlsx", "csv", "png", "jpg", "jpeg", "zip"}
    meaningful_e = [t for t in e_toks if t not in _EXTS] or e_toks
    per_tok = [max(phonetic_similarity(sp, et) for sp in u_spans) for et in meaningful_e]
    matched_toks = sum(1 for sc in per_tok if sc >= 0.72)
    avg_all = sum(per_tok) / len(per_tok)
    top_tok = max(per_tok)
    if matched_toks == len(meaningful_e):
        return round(max(joined_best, min(0.99, avg_all + 0.06)), 4)
    if matched_toks >= 2:
        # e.g. "veesual studio" matching "Visual Studio Code" (2 of 3 words strong match)
        return round(max(joined_best, 0.86 * (sum(sorted(per_tok, reverse=True)[:matched_toks]) / matched_toks)), 4)
    if matched_toks == 1 and len(meaningful_e) >= 2:
        # Partial 1-of-N match (e.g. "ahsan" vs "Ahsan Khan", or "report" vs "report_q1.pdf",
        # or "ali" vs "Ali Abbas" / "Ali Aftab") — keep meaningful score so ambiguity guard sees ties!
        return round(max(joined_best, top_tok * 0.82), 4)
    return round(max(joined_best, avg_all), 4)


@dataclass
class SpeechGroundResult:
    raw_text: str
    normalized_text: str
    selected_transcript: str
    resolved_entity: str | None = None
    score: float = 0.0
    self_corrected: bool = False
    used_alternative: bool = False
    needs_clarification: bool = False
    clarification_question: str = ""
    candidates: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        out = {
            "normalized_text": self.normalized_text,
            "selected_transcript": self.selected_transcript,
            "self_corrected": self.self_corrected,
            "used_alternative": self.used_alternative,
            "needs_clarification": self.needs_clarification,
        }
        if self.resolved_entity:
            out["resolved_entity"] = self.resolved_entity
            out["score"] = round(self.score, 3)
        if self.candidates:
            out["candidates"] = list(self.candidates)
        if self.clarification_question:
            out["clarification_question"] = self.clarification_question
        return out


def ground_transcript(
    transcript: str,
    *,
    visible_entities: Sequence[str] = (),
    alternatives: Sequence[str] = (),
    mode: str = "command",
    recent_context: Sequence[str] = (),
) -> SpeechGroundResult:
    """Ground a multilingual (Pakistani Urdu / Roman Urdu / English) transcript
    against live runtime visible entities and optional STT alternatives.

    - `mode="dictation"`: preserves the user's exact dictated wording/names untouched.
    - `mode="command"`: resolves obvious single-winner phonetic/STT errors silently.
    - `mode in {"recipient", "attachment", "amount", "consequential"}`: flags close
      phonetic/lexical ties or uncertain numbers for ONE short targeted clarification.
    """
    raw = (transcript or "").strip()
    if not raw:
        return SpeechGroundResult(raw_text="", normalized_text="", selected_transcript="")

    # Dictation fidelity: NEVER silently replace dictated wording or proper names!
    if mode == "dictation":
        return SpeechGroundResult(
            raw_text=raw,
            normalized_text=raw,
            selected_transcript=raw,
            needs_clarification=False,
        )

    # Ambiguous spoken numbers / amounts ("fifty or fifteen", "pachas ya pandrah")
    if mode == "amount" or _AMBIGUOUS_AMOUNT_RE.search(raw):
        if _AMBIGUOUS_AMOUNT_RE.search(raw):
            return SpeechGroundResult(
                raw_text=raw,
                normalized_text=raw,
                selected_transcript=raw,
                needs_clarification=True,
                clarification_question="Exact amount confirm kar dein taake ghalti na ho.",
            )

    # Build deduplicated list of transcript candidates (primary + STT alternatives)
    alt_list: list[str] = [raw]
    for a in alternatives or ():
        s = (a or "").strip()
        if s and s not in alt_list:
            alt_list.append(s)

    # Deduplicate runtime visible entities preserving order
    entities: list[str] = []
    seen_e: set[str] = set()
    for ent in list(visible_entities or ()) + list(recent_context or ()):
        clean_e = " ".join((ent or "").split())
        if clean_e and clean_e.casefold() not in seen_e:
            seen_e.add(clean_e.casefold())
            entities.append(clean_e)

    best_alt_idx = 0
    best_alt_clean = raw
    best_alt_corrected = False
    best_scored: list[tuple[float, str]] = []
    best_alt_rank: tuple[float, int, float] = (-1.0, 0, -1.0)

    for idx, cand_txt in enumerate(alt_list):
        revised, self_corr = resolve_self_correction(cand_txt)
        cleaned = strip_hesitation_fillers(revised)
        if not entities:
            if idx == 0:
                best_alt_clean = cleaned
                best_alt_corrected = self_corr
            continue
        low_clean = cleaned.casefold()

        def _pos_tiebreak(ent: str) -> int:
            pos = low_clean.find(ent.casefold())
            return -pos if pos >= 0 else -10_000

        scored = sorted(
            ((_entity_score(cleaned, ent), ent) for ent in entities),
            key=lambda x: (x[0], _pos_tiebreak(x[1])),
            reverse=True,
        )
        top_s = scored[0][0] if scored else 0.0
        strong_hits = sum(1 for sc, _ in scored if sc >= 0.85)
        strong_sum = sum(sc for sc, _ in scored if sc >= 0.72)
        # Prefer primary transcript on pure ties, while letting an alternative that
        # grounds strictly more visible entities or a clearly better score win cleanly.
        adj_top = top_s if idx == 0 else (top_s - 0.02 if strong_hits <= 1 else top_s)
        rank = (round(adj_top, 3), strong_hits, round(strong_sum, 3))
        if rank > best_alt_rank:
            best_alt_rank = rank
            best_alt_idx = idx
            best_alt_clean = cleaned
            best_alt_corrected = self_corr
            best_scored = scored

    if not best_scored or best_scored[0][0] < 0.65:
        return SpeechGroundResult(
            raw_text=raw,
            normalized_text=best_alt_clean,
            selected_transcript=alt_list[best_alt_idx],
            self_corrected=best_alt_corrected,
            used_alternative=best_alt_idx > 0,
        )

    top_score, top_ent = best_scored[0]
    second_score, second_ent = best_scored[1] if len(best_scored) > 1 else (0.0, "")
    margin = top_score - second_score

    # High-stakes ambiguity check (recipients, files, consequential actions):
    # If two visible entities are phonetically/lexically close (e.g. "Ahsan Khan" vs "Hassan Khan",
    # "Ali Abbas" vs "Ali Aftab", "report_q1.pdf" vs "report_q2.pdf"), ask ONE short question!
    high_stakes = mode in _HIGH_STAKES_MODES
    if high_stakes and second_score >= 0.62 and (margin <= 0.18 or second_score >= 0.78):
        close = [ent for sc, ent in best_scored if sc >= max(0.62, top_score - 0.18)][:4]
        if len(close) >= 2:
            opts = " ya ".join(close[:2]) if len(close) == 2 else ", ".join(close)
            return SpeechGroundResult(
                raw_text=raw,
                normalized_text=best_alt_clean,
                selected_transcript=alt_list[best_alt_idx],
                score=top_score,
                self_corrected=best_alt_corrected,
                used_alternative=best_alt_idx > 0,
                needs_clarification=True,
                clarification_question=f"Konsa select karoon: {opts}?",
                candidates=tuple(close),
            )

    # Low-risk command tie check: only clarify if two distinct visible entities are
    # practically indistinguishable AND were not both explicitly named together
    # (e.g. "open Gmail Inbox" explicitly names both app + section, not an ambiguity).
    low_sel = best_alt_clean.casefold()
    both_explicit = (
        bool(top_ent and second_ent)
        and top_ent.casefold() in low_sel
        and second_ent.casefold() in low_sel
        and top_ent.casefold() != second_ent.casefold()
    )
    if not high_stakes and not both_explicit and second_score >= 0.72 and margin < 0.05:
        close = [ent for sc, ent in best_scored if sc >= top_score - 0.05][:4]
        if len(close) >= 2:
            return SpeechGroundResult(
                raw_text=raw,
                normalized_text=best_alt_clean,
                selected_transcript=alt_list[best_alt_idx],
                score=top_score,
                self_corrected=best_alt_corrected,
                used_alternative=best_alt_idx > 0,
                needs_clarification=True,
                clarification_question=f"Konsa: {close[0]} ya {close[1]}?",
                candidates=tuple(close),
            )

    return SpeechGroundResult(
        raw_text=raw,
        normalized_text=best_alt_clean,
        selected_transcript=alt_list[best_alt_idx],
        resolved_entity=top_ent,
        score=top_score,
        self_corrected=best_alt_corrected,
        used_alternative=best_alt_idx > 0,
        needs_clarification=False,
    )
