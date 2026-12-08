"""AI automations of the v2 editor (ARCHITECTURE §16.6): hook texts and punch-in zoom suggestions.

* :func:`generate_hooks` writes the on-screen hook of many clips with ONE structured LLM request (≤ 8 words each,
  in the clip language, optional ``*accent*`` on one key word). Without an LLM (or when the LLM fails and
  ``fallback_on_error``) every clip falls back to its shortened title, so the result never invents content.
* :func:`suggest_hook` proposes one hook + up to 3 alternatives for a single clip.
* :func:`suggest_zooms` proposes ≤ 3 punch-in zooms (``ZoomEvent(origin="ai")``) at moments of emphasis measured
  in the clip's real signals: loudness peaks, exclamations, numbers, strong words and the words of the hook line.

Zoom center mapping (documented contract)
----------------------------------------
``ZoomEvent.x/y`` are normalized coordinates on the OUTPUT frame and are the fixed point of the punch-in
(§16.3: window corner = ``(x·W·(1-1/z), y·H·(1-1/z))`` → the output point ``(x·W, y·H)`` stays in place). The
visual analysis gives ``VisualSample.interest`` normalized on the SOURCE frame (the analysis proxy is a scaled
copy of the source, so normalized coordinates are identical). The point is mapped through the clip's
``ReframePlan`` at the zoom's mid time (output time):

* CENTER / SMART / MANUAL: crop window ``(x, y, cw, ch)`` of Appendix B at that time (same geometry as
  ``reframing.crop_at``) → ``ox = (ix·W_src - x) / cw``, ``oy = (iy·H_src - y) / ch``;
* FIT: the whole source is letterboxed in the output frame → offset + scale of the fitted picture;
* SPLIT: the point is mapped into the panel (top / bottom) whose crop contains it (bottom panel otherwise);

results are clamped to [0, 1]. Without visual samples the schema default center (0.5, 0.45) is used.

Timing rules: zooms never start or end within ``CUT_MARGIN_S`` (0.5 s) of a cut (internal segment boundary) nor
of the clip start/end, are ≥ ``MIN_GAP_S`` (4 s) apart (gap between one zoom's end and the next one's start), last
1.2–2.5 s and scale 1.15–1.30 depending on the emphasis strength.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.logging_setup import ctx
from app.schemas.analysis import AnalysisResult, AudioSignals, VisualSignals, Word
from app.schemas.common import AspectRatio, ReframeMethod
from app.schemas.composition import ClipSegment, OverlayAnimation, OverlayStyle, TextOverlay, ZoomEvent
from app.schemas.editing import CropKeyframe, ReframePlan, SplitRegion

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- constants
HOOK_MAX_WORDS = 8
HOOK_EXCERPT_CHARS = 420  # transcript excerpt sent per clip
HOOK_TEMPERATURE = 0.5
MAX_HOOK_CLIPS_PER_REQUEST = 40

CUT_MARGIN_S = 0.5
MIN_GAP_S = 4.0
ZOOM_MIN_S = 1.2
ZOOM_MAX_S = 2.5
ZOOM_MIN_SCALE = 1.15
ZOOM_MAX_SCALE = 1.30
ZOOM_LEAD_S = 0.2  # the zoom starts slightly before the emphasized word / peak
ZOOM_EASE_S = 0.25
MIN_EMPHASIS = 0.5  # weaker candidates are not worth a zoom
DEFAULT_CENTER = (0.5, 0.45)

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
    "nl": "Dutch", "ca": "Catalan", "eu": "Basque", "gl": "Galician", "ja": "Japanese", "ko": "Korean",
    "zh": "Chinese", "ru": "Russian", "pl": "Polish", "tr": "Turkish", "ar": "Arabic", "hi": "Hindi",
    "sv": "Swedish", "uk": "Ukrainian",
}


def language_name(code: str | None) -> str | None:
    """``"es-ES"`` → ``"Spanish"`` (unknown codes are returned as given)."""
    if not code:
        return None
    base = code.lower().split("-")[0].split("_")[0]
    return LANGUAGE_NAMES.get(base, code)


class ChatLLM(Protocol):
    """What the automations need from ``services.llm.LLMClient`` (tests use a fake)."""

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], *,
                        images: list[bytes] | None = None, temperature: float = 0.2,
                        token: CancelToken | None = None) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- text cleaning
_EMOJI_RE = re.compile(
    "["
    "\U0001f000-\U0001faff"  # pictographs, emoticons, transport, symbols & pictographs ext.
    "\U00002600-\U000027bf"  # misc symbols, dingbats
    "\U00002b00-\U00002bff"  # arrows / stars
    "\U0000fe00-\U0000fe0f"  # variation selectors
    "\U0000200d"  # zero width joiner
    "\U000020e3"  # combining keycap
    "]+"
)
_QUOTES = "\"'`«»“”„‘’‹›"
_HASHTAG_RE = re.compile(r"(?<!\w)#[\w]+", re.UNICODE)
_TIMESTAMP_RE = re.compile(r"\(?\b\d{1,2}:\d{2}(?::\d{2})?\b\)?")
_SPACE_RE = re.compile(r"\s+")


def strip_emojis(text: str) -> str:
    return _SPACE_RE.sub(" ", _EMOJI_RE.sub("", text)).strip()


def _has_word_chars(token: str) -> bool:
    return any(ch.isalnum() for ch in token)


def count_words(text: str) -> int:
    """Words of a hook (tokens with at least one letter/digit; ``*accent*`` markers are ignored)."""
    return sum(1 for tok in text.replace("*", " ").split() if _has_word_chars(tok))


def _normalize_accent(text: str) -> str:
    """Keep at most one ``*accent*`` span of 1–3 words; drop stray / extra asterisks."""
    m = re.search(r"\*([^*]+)\*", text)
    if m is None:
        return text.replace("*", "")
    inner = " ".join(m.group(1).split())
    before = text[: m.start()].replace("*", "")
    after = text[m.end():].replace("*", "")
    if not inner or count_words(inner) > 3 or not _has_word_chars(inner):
        return f"{before}{inner}{after}"
    return f"{before}*{inner}*{after}"


def _truncate_words(text: str, max_words: int) -> str:
    """First ``max_words`` words, keeping an ``*accent*`` span balanced."""
    out: list[str] = []
    n = 0
    for tok in text.split():
        if _has_word_chars(tok):
            if n >= max_words:
                break
            n += 1
        out.append(tok)
    result = " ".join(out)
    if result.count("*") % 2:
        result = result.replace("*", "")
    return result


DANGLING_WORDS: frozenset[str] = frozenset({
    "the", "a", "an", "of", "to", "in", "on", "at", "for", "with", "and", "or", "but", "from", "by", "as", "is",
    "are", "was", "el", "la", "los", "las", "un", "una", "de", "del", "al", "y", "o", "que", "en", "con", "por",
    "para", "se", "su", "sus", "lo", "le", "les", "une", "des", "du", "et", "ou", "au", "aux", "os", "um",
    "uma", "do", "da", "dos", "das", "e", "em", "no", "na", "com", "il", "gli", "di", "della", "per", "der", "die",
    "ein", "eine", "und", "oder", "von", "zu", "mit", "im", "am",
})


def _fit_words(text: str, max_words: int) -> str:
    """≤ ``max_words`` words without cutting mid-phrase when possible: the longest run of leading clauses
    (split at , : ; ? ! . or a dash) with ≥ 3 words; otherwise truncate and drop dangling function words."""
    if count_words(text) <= max_words:
        return text
    best = ""
    acc = ""
    for part in re.split(r"(?<=[,:;?!.])\s+|\s+[—–-]\s+", text):
        cand = f"{acc} {part}".strip() if acc else part.strip()
        if count_words(cand) > max_words:
            break
        best = acc = cand
    if count_words(best) >= 3:
        return best if best.count("*") % 2 == 0 else best.replace("*", "")
    words = _truncate_words(text, max_words).split()
    while len(words) > 1 and _norm_word(words[-1].replace("*", "")) in DANGLING_WORDS:
        words.pop()
    out = " ".join(words)
    return out if out.count("*") % 2 == 0 else out.replace("*", "")


def clean_hook(text: str, max_words: int = HOOK_MAX_WORDS) -> str:
    """Normalize an LLM hook: no emojis / hashtags / wrapping quotes / line breaks, ≤ ``max_words`` words, one
    accent at most, no trailing period or dangling punctuation. Returns ``""`` when nothing usable is left."""
    t = strip_emojis(str(text or ""))
    t = _HASHTAG_RE.sub("", t)
    t = _SPACE_RE.sub(" ", t).strip()
    for _ in range(2):
        t = t.strip().strip(_QUOTES).strip()
    t = _normalize_accent(t)
    t = _fit_words(t, max_words)
    t = t.strip().rstrip(",;:-–—…").rstrip()
    if t.endswith(".") and not t.endswith(".."):
        t = t[:-1].rstrip()
    t = _SPACE_RE.sub(" ", t).strip()
    return t if count_words(t) > 0 else ""


def shorten_title(title: str, max_words: int = HOOK_MAX_WORDS) -> str:
    """Deterministic hook fallback: the clip title without emojis / timestamps, first clause, ≤ ``max_words``."""
    t = strip_emojis(title or "")
    t = _TIMESTAMP_RE.sub("", t)
    t = _SPACE_RE.sub(" ", t).strip().strip(_QUOTES).strip()
    for sep in (" — ", " – ", " - ", " | ", ": "):
        if sep in t:
            head = t.split(sep, 1)[0].strip()
            if count_words(head) >= 2:
                t = head
                break
    t = t.replace("*", "")
    t = _truncate_words(t, max_words).rstrip(",;:-–—…").rstrip()
    if t.endswith("."):
        t = t[:-1].rstrip()
    return t


def _hook_key(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.replace("*", "").casefold()).strip()


# --------------------------------------------------------------------------- hooks (LLM)
class HookInput(NamedTuple):
    clip_id: str
    title: str
    transcript_excerpt: str = ""
    hook_line: str | None = None
    category: str = "general"


HOOK_RULES = f"""\
Rules for every hook:
- 3 to 6 words is ideal; NEVER more than {HOOK_MAX_WORDS} words (count them: numbers and names count as words);
- punchy, written to stop the scroll in the first second; a complete phrase, never cut in the middle;
- honest: only promise what really happens or is said in that clip (no invented facts, numbers or outcomes);
- no emojis, no hashtags, no quotes around the text, no final period;
- you may wrap ONE key word in asterisks to highlight it, like *this*;
- keep names, brands, game titles and numbers exactly as written in the clip."""

HOOKS_SYSTEM = f"""\
You write the on-screen hook text shown during the first seconds of short vertical videos (YouTube Shorts, \
TikTok, Instagram Reels). You receive several clips cut from the same video and write one hook per clip.
{HOOK_RULES}
Answer with JSON only."""

SUGGEST_SYSTEM = f"""\
You write the on-screen hook text shown during the first seconds of a short vertical video (YouTube Shorts, \
TikTok, Instagram Reels). Give your best hook and three different alternatives (other angles: question, \
surprising fact from the clip, direct statement).
{HOOK_RULES}
Answer with JSON only."""


def _language_line(language: str | None) -> str:
    name = language_name(language)
    if name:
        return f"Write every hook in {name}."
    return "Write each hook in the language of that clip's transcript excerpt (or of its title)."


def _clip_block(ref: str, item: HookInput) -> str:
    excerpt = " ".join((item.transcript_excerpt or "").split())
    if len(excerpt) > HOOK_EXCERPT_CHARS:
        excerpt = excerpt[:HOOK_EXCERPT_CHARS].rsplit(" ", 1)[0] + " …"
    lines = [f"[{ref}] category: {item.category or 'general'}", f"title: {item.title.strip()}"]
    if item.hook_line:
        lines.append(f"opening line: {' '.join(item.hook_line.split())}")
    lines.append(f"transcript excerpt: {excerpt or '(no speech)'}")
    return "\n".join(lines)


def hooks_schema(refs: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "hooks": {
                "type": "array",
                "minItems": len(refs),
                "maxItems": len(refs),
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string", "enum": list(refs)}, "text": {"type": "string"}},
                    "required": ["id", "text"],
                },
            }
        },
        "required": ["hooks"],
    }


def build_hooks_prompt(items: Sequence[HookInput], language: str | None) -> tuple[str, list[str]]:
    refs = [f"C{i + 1}" for i in range(len(items))]
    blocks = "\n\n".join(_clip_block(ref, it) for ref, it in zip(refs, items, strict=True))
    user = (f"{_language_line(language)}\nWrite exactly one hook for each clip id ({', '.join(refs)}).\n\n"
            f"{blocks}")
    return user, refs


def fallback_hooks(items: Sequence[HookInput]) -> dict[str, str]:
    return {it.clip_id: shorten_title(it.title) or clean_hook(it.hook_line or "") for it in items}


async def generate_hooks(
    clips_info: Sequence[HookInput | tuple[str, str, str, str | None, str]],
    language: str | None,
    llm: ChatLLM | None,
    model: str | None,
    token: CancelToken | None = None,
    *,
    fallback_on_error: bool = True,
) -> dict[str, str]:
    """Hook text per clip id, generated in ONE LLM request (chunks of 40 clips for very large projects).

    Missing / unusable answers for a clip fall back to its shortened title. ``llm=None`` → only fallbacks.
    LLM errors fall back too when ``fallback_on_error`` (cancellation always propagates).
    """
    items = [it if isinstance(it, HookInput) else HookInput(*it) for it in clips_info]
    result = fallback_hooks(items)
    if llm is None or not model or not items:
        return result
    for i in range(0, len(items), MAX_HOOK_CLIPS_PER_REQUEST):
        chunk = items[i:i + MAX_HOOK_CLIPS_PER_REQUEST]
        user, refs = build_hooks_prompt(chunk, language)
        try:
            data = await llm.chat_json(model, HOOKS_SYSTEM, user, hooks_schema(refs),
                                       temperature=HOOK_TEMPERATURE, token=token)
        except AppError as exc:
            if exc.code == ErrorCode.CANCELLED or not fallback_on_error:
                raise
            log.warning("hook generation failed, using titles", extra=ctx(error=exc.message, clips=len(chunk)))
            continue
        by_ref = dict(zip(refs, chunk, strict=True))
        for entry in data.get("hooks") or []:
            if not isinstance(entry, dict):
                continue
            item = by_ref.get(str(entry.get("id", "")).strip().upper())
            text = clean_hook(str(entry.get("text") or ""))
            if item is not None and text:
                result[item.clip_id] = text
    return result


@dataclass(frozen=True)
class HookSuggestion:
    text: str
    alternatives: list[str]


SUGGEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "alternatives": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3},
    },
    "required": ["text", "alternatives"],
}


async def suggest_hook(
    clip: HookInput,
    language: str | None,
    llm: ChatLLM | None,
    model: str | None,
    token: CancelToken | None = None,
) -> HookSuggestion:
    """Best hook + up to 3 distinct alternatives for one clip. Without LLM: shortened title, and the clip's own
    opening line / first transcript sentence as alternatives (never invented text)."""
    if llm is None or not model:
        main = shorten_title(clip.title) or clean_hook(clip.hook_line or "")
        alts: list[str] = []
        first_sentence = re.split(r"(?<=[.!?¿¡])\s", " ".join((clip.transcript_excerpt or "").split()))[0]
        for cand in (clean_hook(clip.hook_line or ""), clean_hook(first_sentence)):
            if cand and _hook_key(cand) not in {_hook_key(main), *map(_hook_key, alts)}:
                alts.append(cand)
        return HookSuggestion(text=main, alternatives=alts[:3])

    user = f"{_language_line(language)}\n\n{_clip_block('C1', clip)}"
    data = await llm.chat_json(model, SUGGEST_SYSTEM, user, SUGGEST_SCHEMA, temperature=0.7, token=token)
    main = clean_hook(str(data.get("text") or ""))
    alts = []
    seen: set[str] = set()
    for raw in data.get("alternatives") or []:
        cand = clean_hook(str(raw or ""))
        key = _hook_key(cand)
        if cand and key not in seen:
            seen.add(key)
            alts.append(cand)
    if not main and alts:
        main = alts.pop(0)
    if not main:
        main = shorten_title(clip.title)
    alts = [a for a in alts if _hook_key(a) != _hook_key(main)][:3]
    return HookSuggestion(text=main, alternatives=alts)


def new_element_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def build_hook_overlay(
    text: str,
    *,
    clip_duration: float,
    duration: float = 3.0,
    style: OverlayStyle | None = None,
    animation: OverlayAnimation = "pop",
    origin: str = "ai",
    overlay_id: str | None = None,
) -> TextOverlay:
    """Hook overlay at the start of the clip (output time 0 → ``min(duration, clip_duration)``)."""
    end = max(0.2, min(float(duration), float(clip_duration))) if clip_duration > 0 else float(duration)
    return TextOverlay(
        id=overlay_id or new_element_id("hook-"),
        kind="hook",
        text=text[:300],
        start=0.0,
        end=round(end, 3),
        style=style or OverlayStyle(),
        animation=animation,
        origin=origin,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------- output timeline (§16.2)
@dataclass(frozen=True)
class OutputTimeline:
    """Segments concatenated in order: offsets ``o_i`` and conversions between source and output time."""

    segments: tuple[ClipSegment, ...]
    offsets: tuple[float, ...]
    total: float

    @classmethod
    def of(cls, segments: Sequence[ClipSegment]) -> OutputTimeline:
        offsets: list[float] = []
        acc = 0.0
        for s in segments:
            offsets.append(acc)
            acc += s.end - s.start
        return cls(tuple(segments), tuple(offsets), acc)

    def src_to_out(self, s: float) -> float | None:
        for seg, o in zip(self.segments, self.offsets, strict=True):
            if seg.start <= s < seg.end:
                return o + (s - seg.start)
        return None

    def out_to_src(self, t: float) -> float:
        idx = self.index_at(t)
        return self.segments[idx].start + (t - self.offsets[idx])

    def index_at(self, t: float) -> int:
        idx = 0
        for i, o in enumerate(self.offsets):
            if o <= t:
                idx = i
        return idx

    @property
    def cuts(self) -> list[float]:
        """Output times of the cuts between segments."""
        return list(self.offsets[1:])

    def safe_window(self, idx: int) -> tuple[float, float]:
        """Part of segment ``idx`` (output time) that is ≥ CUT_MARGIN_S away from its boundaries."""
        lo = self.offsets[idx]
        hi = lo + (self.segments[idx].end - self.segments[idx].start)
        return lo + CUT_MARGIN_S, hi - CUT_MARGIN_S


# --------------------------------------------------------------------------- emphasis detection
STRONG_WORDS: frozenset[str] = frozenset({
    # English
    "never", "always", "incredible", "insane", "huge", "massive", "best", "worst", "secret", "biggest",
    "impossible", "unbelievable", "crazy", "amazing", "shocking", "finally", "officially", "confirmed", "wow",
    "important", "everything", "nothing", "everyone", "nobody", "must", "stop", "wait", "look", "warning",
    "first", "last", "only", "free", "new", "record", "million", "billion", "thousand", "hundred", "percent",
    # Spanish
    "nunca", "siempre", "increíble", "brutal", "enorme", "mejor", "peor", "secreto", "imposible", "locura",
    "oficial", "oficialmente", "confirmado", "confirmada", "importante", "todo", "nada", "todos", "nadie",
    "atención", "cuidado", "mira", "espera", "primero", "primera", "último", "última", "solo", "gratis", "nuevo",
    "nueva", "récord", "millón", "millones", "mil", "cien", "ciento", "por ciento", "jamás", "histórico",
    # French / Portuguese / Italian / German (common)
    "jamais", "toujours", "incroyable", "énorme", "meilleur", "pire", "sempre", "incrível", "melhor",
    "pior", "mai", "incredibile", "migliore", "peggiore", "niemals", "immer", "unglaublich", "beste",
})
_NUMBER_RE = re.compile(r"\d|[%$€£¥]")
_WORD_NORM_RE = re.compile(r"[^\w]+", re.UNICODE)


def _norm_word(text: str) -> str:
    return _WORD_NORM_RE.sub("", unicodedata.normalize("NFC", text).casefold())


@dataclass(frozen=True)
class Emphasis:
    t: float  # output time of the emphasized moment
    end: float  # output time where the emphasized phrase ends
    score: float  # 0-1+
    reason: str


def _clip_words(words: Sequence[Word], tl: OutputTimeline) -> list[tuple[Word, float, float]]:
    """Words fully inside a segment, with their output start/end."""
    out: list[tuple[Word, float, float]] = []
    for w in words:
        a = tl.src_to_out(w.start)
        if a is None:
            continue
        idx = tl.index_at(a)
        seg = tl.segments[idx]
        b = a + (min(w.end, seg.end) - w.start)
        out.append((w, a, max(a, b)))
    out.sort(key=lambda x: x[1])
    return out


def _phrase_end(items: list[tuple[Word, float, float]], i: int) -> float:
    """Output end of the phrase that contains word ``i`` (terminal punctuation or a ≥ 0.3 s pause)."""
    end = items[i][2]
    for j in range(i, len(items)):
        end = items[j][2]
        text = items[j][0].text.strip()
        if text.endswith((".", "!", "?", "…")):
            break
        if j + 1 < len(items) and items[j + 1][1] - items[j][2] >= 0.3:
            break
    return end


def _hook_line_match(items: list[tuple[Word, float, float]], hook_line: str | None) -> int | None:
    """Index of the word where the hook line (first ≥ 3 normalized words) is spoken in the clip."""
    if not hook_line:
        return None
    target = [w for w in (_norm_word(t) for t in hook_line.split()) if w]
    if len(target) < 2:
        return None
    probe = target[: min(4, len(target))]
    norms = [_norm_word(w.text) for w, _, _ in items]
    for i in range(len(norms) - len(probe) + 1):
        if norms[i:i + len(probe)] == probe:
            return i
    return None


def word_emphasis(words: Sequence[Word], tl: OutputTimeline, hook_line: str | None = None) -> list[Emphasis]:
    items = _clip_words(words, tl)
    out: list[Emphasis] = []
    for i, (w, _a, _b) in enumerate(items):
        raw = w.text.strip()
        norm = _norm_word(raw)
        score = 0.0
        reason = ""
        if "!" in raw or "¡" in raw:
            score, reason = 0.7, "exclamation"
        if _NUMBER_RE.search(raw):
            score, reason = max(score, 0.6), reason or "number"
        if norm in STRONG_WORDS:
            score, reason = max(score, 0.55), reason or "strong word"
        if score > 0:
            # an exclamation mark ends the phrase: emphasize from the phrase start (≤ 3 words before)
            start_i = i
            if reason == "exclamation":
                while start_i > 0 and i - start_i < 3 and items[start_i][1] - items[start_i - 1][2] < 0.3 \
                        and not items[start_i - 1][0].text.strip().endswith((".", "!", "?")):
                    start_i -= 1
            out.append(Emphasis(t=items[start_i][1], end=_phrase_end(items, i), score=score, reason=reason))
    hi = _hook_line_match(items, hook_line)
    if hi is not None:
        out.append(Emphasis(t=items[hi][1], end=_phrase_end(items, hi), score=0.8, reason="hook line"))
    return out


def _smooth(values: Sequence[float], radius: int) -> list[float]:
    if radius <= 0:
        return list(values)
    out: list[float] = []
    for i in range(len(values)):
        lo, hi = max(0, i - radius), min(len(values), i + radius + 1)
        out.append(sum(values[lo:hi]) / (hi - lo))
    return out


def loudness_emphasis(audio: AudioSignals | None, tl: OutputTimeline) -> list[Emphasis]:
    """Loudness peaks inside the clip, scored by their level above the clip's median loudness.

    Uses the global ``AudioSignals.peaks`` plus local maxima of the 0.5 s-smoothed envelope inside the clip
    (≥ 6 dB above the clip median, ≥ 1.5 s apart), because global peaks are ≥ 3 s apart over the whole video.
    """
    if audio is None or not audio.rms_db or audio.sample_rate <= 0:
        return []
    sr = audio.sample_rate
    env = audio.rms_db
    idx_ranges = [(max(0, math.ceil(s.start * sr)), min(len(env), math.floor(s.end * sr))) for s in tl.segments]
    levels = [env[k] for a, b in idx_ranges for k in range(a, b)]
    if len(levels) < 5:
        return []
    median = sorted(levels)[len(levels) // 2]
    radius = max(1, round(0.25 * sr))
    out: list[Emphasis] = []

    def _add(src_t: float, level: float, reason: str) -> None:
        rise = level - median
        if rise < 6.0:
            return
        t = tl.src_to_out(src_t)
        if t is None:
            return
        out.append(Emphasis(t=t, end=t + 1.2, score=min(1.0, 0.45 + rise / 30.0), reason=reason))

    for a, b in idx_ranges:
        if b - a < 3:
            continue
        sm = _smooth(env[a:b], radius)
        last = -1e9
        for k in range(1, len(sm) - 1):
            if sm[k] >= sm[k - 1] and sm[k] > sm[k + 1]:
                t_src = (a + k) / sr
                if t_src - last >= 1.5:
                    _add(t_src, sm[k], "loudness")
                    last = t_src
    for p in audio.peaks:
        k = round(p * sr)
        if 0 <= k < len(env):
            _add(p, env[k], "loudness peak")
    return out


def _merge_emphasis(cands: list[Emphasis]) -> list[Emphasis]:
    """Combine candidates closer than 0.6 s (word + loudness at the same moment reinforce each other)."""
    cands = sorted(cands, key=lambda e: e.t)
    merged: list[Emphasis] = []
    for e in cands:
        if merged and e.t - merged[-1].t < 0.6:
            m = merged[-1]
            reasons = m.reason if e.reason in m.reason else f"{m.reason}+{e.reason}"
            merged[-1] = Emphasis(t=min(m.t, e.t), end=max(m.end, e.end),
                                  score=max(m.score, e.score) + 0.25 * min(m.score, e.score), reason=reasons)
        else:
            merged.append(e)
    return merged


# --------------------------------------------------------------------------- center mapping
def _crop_window(src_w: int, src_h: int, aw: int, ah: int, zoom: float, cx: float, cy: float
                 ) -> tuple[float, float, float, float]:
    """Appendix B crop geometry (identical to ``reframing.crop_size_for_ratio`` + ``crop_rect``)."""
    zoom = max(1.0, float(zoom))
    if src_w * ah > src_h * aw:
        ch: float = src_h
        cw: float = src_h * aw / ah
    else:
        cw = src_w
        ch = src_w * ah / aw
    icw = max(2, 2 * math.floor(cw / zoom / 2))
    ich = max(2, 2 * math.floor(ch / zoom / 2))

    def _js_round(v: float) -> int:
        return math.floor(v + 0.5)

    x = min(max(_js_round(cx * src_w - icw / 2), 0), src_w - icw)
    y = min(max(_js_round(cy * src_h - ich / 2), 0), src_h - ich)
    return float(x), float(y), float(icw), float(ich)


def _interpolate(keyframes: Sequence[CropKeyframe], t: float) -> tuple[float, float]:
    if not keyframes:
        return 0.5, 0.5
    kfs = sorted(keyframes, key=lambda k: k.t)
    if t <= kfs[0].t:
        return kfs[0].x, kfs[0].y
    if t >= kfs[-1].t:
        return kfs[-1].x, kfs[-1].y
    for a, b in itertools.pairwise(kfs):
        if a.t <= t < b.t:
            f = (t - a.t) / (b.t - a.t) if b.t > a.t else 1.0
            return a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f
    return kfs[-1].x, kfs[-1].y


def _panel_crop(region: SplitRegion, src_w: int, src_h: int, panel_aspect: float
                ) -> tuple[float, float, float, float]:
    """Crop of the panel's aspect, as large as possible inside ``region`` and centered on it (as rendering)."""
    rx, ry = region.x * src_w, region.y * src_h
    rw, rh = min(region.w * src_w, src_w - rx), min(region.h * src_h, src_h - ry)
    if rw / rh > panel_aspect:
        ch, cw = rh, rh * panel_aspect
    else:
        cw, ch = rw, rw / panel_aspect
    return rx + (rw - cw) / 2, ry + (rh - ch) / 2, cw, ch


def map_interest_to_output(
    ix: float,
    iy: float,
    plan: ReframePlan,
    src_w: int,
    src_h: int,
    aspect: AspectRatio,
    t_out: float,
) -> tuple[float, float]:
    """Map a source-normalized point to the output frame (normalized), see the module docstring."""
    aw, ah = aspect.ratio
    px, py = ix * src_w, iy * src_h
    if plan.method == ReframeMethod.FIT:
        out_w, out_h = 1000.0, 1000.0 * ah / aw
        scale = min(out_w / src_w, out_h / src_h)
        vw, vh = src_w * scale, src_h * scale
        ox = ((out_w - vw) / 2 + px * scale) / out_w
        oy = ((out_h - vh) / 2 + py * scale) / out_h
    elif plan.method == ReframeMethod.SPLIT:
        ratio = plan.split_ratio
        top = plan.split_top or SplitRegion(x=0, y=0, w=0.5, h=1)
        bottom = plan.split_bottom or SplitRegion(x=0.5, y=0, w=0.5, h=1)
        frame_aspect = aw / ah
        tx, ty, tw, th = _panel_crop(top, src_w, src_h, frame_aspect / ratio)
        bx, by, bw, bh = _panel_crop(bottom, src_w, src_h, frame_aspect / (1 - ratio))
        if tx <= px <= tx + tw and ty <= py <= ty + th:
            ox, oy = (px - tx) / tw, (py - ty) / th * ratio
        else:
            ox, oy = (px - bx) / bw, ratio + (py - by) / bh * (1 - ratio)
    else:
        kfs = [] if plan.method == ReframeMethod.CENTER else plan.keyframes
        cx, cy = _interpolate(kfs or [CropKeyframe(t=0, x=0.5, y=0.5)], t_out)
        x, y, cw, ch = _crop_window(src_w, src_h, aw, ah, plan.zoom, cx, cy)
        ox, oy = (px - x) / cw, (py - y) / ch
    return min(1.0, max(0.0, ox)), min(1.0, max(0.0, oy))


def zoom_center(
    visual: VisualSignals | None,
    src_range: tuple[float, float],
    plan: ReframePlan,
    src_w: int,
    src_h: int,
    aspect: AspectRatio,
    t_out: float,
) -> tuple[float, float]:
    """Weighted mean interest point over the zoom's source range, mapped into the output frame."""
    if visual is None or src_w <= 0 or src_h <= 0:
        return DEFAULT_CENTER
    a, b = src_range
    samples = [s for s in visual.samples if a <= s.t <= b]
    if not samples:
        return DEFAULT_CENTER
    wsum = sx = sy = 0.0
    for s in samples:
        w = max(0.05, s.interest.weight) * (1.5 if s.faces else 1.0)
        sx += s.interest.x * w
        sy += s.interest.y * w
        wsum += w
    if wsum <= 0:
        return DEFAULT_CENTER
    return map_interest_to_output(sx / wsum, sy / wsum, plan, src_w, src_h, aspect, t_out)


# --------------------------------------------------------------------------- zoom suggestions
def suggest_zooms(
    segments: Sequence[ClipSegment],
    words: Sequence[Word],
    audio: AudioSignals | None,
    visual: VisualSignals | None,
    *,
    reframe: ReframePlan | None = None,
    src_w: int = 0,
    src_h: int = 0,
    aspect: AspectRatio = AspectRatio.VERTICAL,
    hook_line: str | None = None,
    max_zooms: int = 3,
) -> list[ZoomEvent]:
    """≤ ``max_zooms`` punch-in zooms (output time, origin "ai") at the strongest moments of emphasis.

    Returns ``[]`` when the signals show no emphasis (nothing is invented). ``words`` / ``audio`` / ``visual``
    are in work/source time (whole video); only the parts inside ``segments`` are used.
    """
    if not segments or max_zooms <= 0:
        return []
    tl = OutputTimeline.of(segments)
    plan = reframe or ReframePlan()
    cands = _merge_emphasis(word_emphasis(words, tl, hook_line) + loudness_emphasis(audio, tl))
    cands = [c for c in cands if c.score >= MIN_EMPHASIS]
    cands.sort(key=lambda c: (-c.score, c.t))

    accepted: list[ZoomEvent] = []
    for c in cands:
        if len(accepted) >= max_zooms:
            break
        idx = tl.index_at(c.t)
        lo, hi = tl.safe_window(idx)
        dur = min(ZOOM_MAX_S, max(ZOOM_MIN_S, c.end - c.t + 0.4))
        start = max(lo, c.t - ZOOM_LEAD_S)
        end = start + dur
        if end > hi:
            end = hi
            start = max(lo, end - dur)
        if end - start < ZOOM_MIN_S - 1e-9 or not start <= c.t <= end:
            continue
        if any(start < z.end + MIN_GAP_S and end > z.start - MIN_GAP_S for z in accepted):
            continue
        strength = min(1.0, max(0.0, (c.score - MIN_EMPHASIS) / 0.6))
        scale = round(ZOOM_MIN_SCALE + (ZOOM_MAX_SCALE - ZOOM_MIN_SCALE) * strength, 2)
        seg = tl.segments[idx]
        src_a = seg.start + (start - tl.offsets[idx])
        src_b = seg.start + (end - tl.offsets[idx])
        x, y = zoom_center(visual, (src_a, src_b), plan, src_w, src_h, aspect, (start + end) / 2)
        accepted.append(ZoomEvent(
            id=new_element_id("zoom-"),
            start=round(start, 3),
            end=round(end, 3),
            scale=scale,
            x=round(x, 3),
            y=round(y, 3),
            ease=min(ZOOM_EASE_S, round((end - start) / 2, 3)),
            origin="ai",
        ))
        log.debug("zoom suggested", extra=ctx(t=round(c.t, 2), reason=c.reason, score=round(c.score, 2)))
    accepted.sort(key=lambda z: z.start)
    return accepted


# --------------------------------------------------------------------------- analysis cache lookup
def hook_line_from_analysis(cache_root: Path | None, start: float, end: float) -> str | None:
    """``hook_line`` of the cached LLM candidate that best overlaps ``[start, end]`` (work time), if any.

    Reads the newest ``analysis.*.json`` artifact of the project's cache (written by the ``analyze`` stage).
    """
    if cache_root is None or not cache_root.is_dir():
        return None
    files = sorted(cache_root.glob("analysis.*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files:
        try:
            analysis = AnalysisResult.model_validate(json.loads(f.read_text(encoding="utf-8"))["data"])
        except (OSError, ValueError, KeyError):
            continue
        best: tuple[float, str] | None = None
        for c in analysis.candidates:
            if not c.hook_line:
                continue
            inter = min(end, c.end) - max(start, c.start)
            union = max(end, c.end) - min(start, c.start)
            iou = inter / union if union > 0 else 0.0
            if iou > 0.3 and (best is None or iou > best[0]):
                best = (iou, c.hook_line)
        return best[1] if best else None
    return None
