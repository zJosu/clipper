"""Clip selection: boundary snapping, heuristic scoring, de-duplication and top-N (ARCHITECTURE §6.4).

All scores are **heuristic estimates** on a 0-100 scale computed from measured signals and the LLM's own
ratings; they are not virality predictions.

Scoring formulas (each sub-term 0-100; terms whose signal was not measured are dropped and the remaining
weights renormalised):

* ``interest``       = candidate interest (LLM rating, or signal-derived for ``origin=signals``).
* ``hook``           = 0.55·LLM hook + 0.25·opening energy + 0.20·opening-sentence form
    - opening energy = 100·mean(normalised loudness, normalised motion) over the first 3 s
    - sentence form  = 40 base, +35 question, +20 contains a number, +20 strong-claim word (capped at 100)
* ``retention``      = 0.40·standalone + 0.20·speech rate + 0.20·(1 − silence ratio) + 0.20·cut pacing
    - speech rate: 100 inside 2.0–3.5 words/s, linear to 0 at 0.5 and 5.5 words/s
    - cut pacing: 100 for 3–20 cuts/min, 55+15·cpm below, −2 per cut/min above 20 (floor 40)
* ``visual_quality`` = 0.35·sharpness + 0.25·exposure + 0.15·motion + 0.25·source resolution
    - exposure: 100 for mean luma 0.30–0.70, linear to 0 at 0.05 / 0.95
    - motion: 40 + 60·min(1, motion / 0.3)
    - resolution: ≥2160p 100, ≥1440p 95, ≥1080p 90, ≥720p 70, ≥480p 45, else 25
* ``overall``        = 0.35·interest + 0.25·retention + 0.20·hook + 0.20·visual_quality, then blended with
  ``instruction_match``: 0.55·overall + 0.45·match with user instructions, 0.80·overall + 0.20·match with
  only content-type preferences. Unverifiable matches (signal candidates) count as 50 (neutral).
"""

from __future__ import annotations

import bisect
import logging
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from app.logging_setup import ctx
from app.schemas.analysis import (
    AnalysisResult,
    AudioSignals,
    ClipCandidate,
    ClipProposal,
    ClipScores,
    SceneList,
    Transcript,
    VisualSignals,
)
from app.schemas.common import ClipOrigin
from app.schemas.settings import GenerationSettings
from app.services.semantic import SIGNAL_TITLE_TIME_RE, clamp_title, fmt_ts

log = logging.getLogger(__name__)

PAUSE_S = 0.3
PAD_BEFORE_S = 0.15
PAD_AFTER_S = 0.35
SCENE_SNAP_S = 2.0
MIN_CLIP_S = 1.0
IOU_DUP = 0.35
MAX_OVERLAP_S = 1.0  # final proposals may share at most this much time
JACCARD_DUP = 0.6
JACCARD_SAME = 0.9  # repeated content (recaps, re-uploads, loops) with few content words
AUTO_MIN, AUTO_MAX = 3, 12
AUTO_SECONDS_PER_CLIP = 90.0
RESTRICTIVE_DROP_BELOW = 30.0

_FINAL_PUNCT = (".", "!", "?", "…", "。", "！", "？", "‼", "⁇")
_CLOSERS = "\"'”’»)]}"
_RESTRICTIVE_RE = re.compile(
    r"\b(only|just|exclusively|solely|nothing but|ignore|exclude|excluding|avoid|skip|without|don'?t|do not|"
    r"never|no\s+\w+|únicamente|unicamente|solo|sólo|solamente|exclusivamente|ignora|ignorar|excluye|"
    r"excluir|evita|evitar|omite|omitir|sin|nada de|nunca|seulement|uniquement|nur|ohne|soltanto|apenas)\b",
    re.IGNORECASE,
)
_STRONG_WORDS = {
    # en
    "never", "always", "best", "worst", "first", "last", "secret", "secrets", "huge", "biggest", "official",
    "confirmed", "breaking", "finally", "new", "revealed", "shocking", "insane", "impossible", "truth",
    "nobody", "everyone", "must",
    # es
    "nunca", "siempre", "mejor", "peor", "primero", "primera", "último", "última", "secreto", "secretos",
    "enorme", "oficial", "confirmado", "confirmada", "confirmados", "nuevo", "nueva", "revelado",
    "increíble", "imposible", "verdad", "nadie", "todos",
}  # fmt: skip
_QUESTION_START = {
    "what", "why", "how", "who", "when", "where", "which", "did", "do", "does", "is", "are", "can", "could",
    "would", "should", "qué", "que", "por", "cómo", "quién", "cuándo", "dónde", "cuál", "sabías",
}  # fmt: skip
_NUMBER_WORDS = {
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "hundred", "thousand",
    "million", "billion", "uno", "una", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve",
    "diez", "cien", "mil", "millón", "millones",
}  # fmt: skip
STOPWORDS = {
    # en
    "the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "at", "for", "with", "is", "are", "was",
    "were", "be", "been", "it", "its", "this", "that", "these", "those", "you", "your", "we", "our", "they",
    "their", "he", "she", "his", "her", "i", "me", "my", "so", "just", "like", "not", "no", "yes", "do",
    "does", "did", "have", "has", "had", "will", "would", "can", "could", "there", "here", "what", "which",
    "who", "about", "from", "as", "if", "then", "than", "into", "out", "up", "down", "all", "also", "very",
    "really", "get", "got", "going", "gonna", "know", "think", "thing", "things", "one", "some", "more",
    "now", "when", "how", "why", "where", "because", "them", "him", "us", "am", "by", "too", "well", "okay",
    "yeah", "right", "actually", "even", "still", "want", "let", "make", "see", "look", "way", "lot",
    # es
    "el", "la", "los", "las", "un", "una", "unos", "unas", "y", "o", "pero", "de", "del", "al", "en",
    "con", "por", "para", "es", "son", "era", "fue", "ser", "está", "están", "esta", "este", "esto", "eso",
    "esa", "ese", "estos", "estas", "que", "qué", "se", "su", "sus", "lo", "le", "les", "mi", "mis",
    "te", "tu", "tus", "nos", "yo", "él", "ella", "ellos", "ellas", "nosotros", "muy", "más", "ya", "sí",
    "como", "cómo", "cuando", "donde", "porque", "pues", "bueno", "entonces", "también", "hay", "ha", "han",
    "había", "va", "vamos", "voy", "todo", "toda", "todos", "todas", "algo", "aquí", "ahí",
    "hacer", "tiene", "tienen", "puede", "pueden", "sobre", "sin", "hasta", "desde", "cada", "otro", "otra",
}  # fmt: skip
CATEGORY_TAGS: dict[str, list[str]] = {
    "news": ["news"],
    "reveal": ["reveal"],
    "curiosity": ["didyouknow"],
    "surprising": ["unexpected"],
    "explanation": ["explained"],
    "controversial": ["debate"],
    "qa": ["qanda"],
    "comparison": ["comparison"],
    "theory": ["theory"],
    "emotional": ["emotional"],
    "visual": ["cinematic"],
    "gameplay": ["gameplay", "gaming"],
    "funny": ["funny"],
    "other": [],
}


# --------------------------------------------------------------------------- text helpers
def _strip_accents(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", text.lower())


def lemma_set(text: str) -> set[str]:
    """Crude multilingual "lemmas": lower-case, accent-free, stopwords removed, cut to 6 characters."""
    out: set[str] = set()
    for tok in tokenize(text):
        if tok in STOPWORDS or len(tok) < 3:
            continue
        out.add(_strip_accents(tok)[:6])
    return out


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def temporal_iou(a: tuple[float, float], b: tuple[float, float]) -> float:
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    union = max(a[1], b[1]) - min(a[0], b[0])
    return inter / union if union > 0 else 0.0


def instructions_are_restrictive(instructions: str) -> bool:
    """True when the instructions limit or exclude content (only / ignore / avoid / únicamente / sin ...)."""
    return bool(instructions.strip()) and bool(_RESTRICTIVE_RE.search(instructions))


# --------------------------------------------------------------------------- words / sentences
@dataclass
class Tok:
    start: float
    end: float
    text: str


@dataclass
class WordIndex:
    """Flattened transcript words with sentence-boundary flags."""

    toks: list[Tok] = field(default_factory=list)
    starts: list[float] = field(default_factory=list)
    is_sent_start: list[bool] = field(default_factory=list)
    is_sent_end: list[bool] = field(default_factory=list)

    @classmethod
    def build(cls, transcript: Transcript | None) -> WordIndex:
        toks: list[Tok] = []
        for seg in transcript.segments if transcript else []:
            if seg.words:
                toks.extend(Tok(w.start, max(w.end, w.start), w.text) for w in seg.words if w.text.strip())
            elif seg.text.strip():  # no word timestamps: the segment is an atomic unit
                toks.append(Tok(seg.start, max(seg.end, seg.start), seg.text))
        toks.sort(key=lambda t: t.start)
        n = len(toks)
        ends = [_ends_sentence(t.text) for t in toks]
        is_start = [False] * n
        is_end = [False] * n
        for i, t in enumerate(toks):
            gap_before = t.start - toks[i - 1].end if i > 0 else math.inf
            gap_after = toks[i + 1].start - t.end if i + 1 < n else math.inf
            is_start[i] = i == 0 or gap_before >= PAUSE_S or ends[i - 1] or t.text.strip()[:1] in "¿¡"
            is_end[i] = i == n - 1 or ends[i] or gap_after >= PAUSE_S
        return cls(toks, [t.start for t in toks], is_start, is_end)

    def __bool__(self) -> bool:
        return bool(self.toks)

    def any_in(self, a: float, b: float) -> bool:
        i = bisect.bisect_left(self.starts, a)
        if i < len(self.toks) and self.toks[i].start <= b:
            return True
        return i > 0 and self.toks[i - 1].end >= a

    def inside_sentence(self, t: float) -> bool:
        """True if ``t`` falls inside a word or between two words of the same sentence."""
        i = bisect.bisect_right(self.starts, t) - 1
        if i < 0:
            return False
        if t < self.toks[i].end:
            return t > self.toks[i].start  # strictly inside the word
        return i + 1 < len(self.toks) and not self.is_sent_end[i]

    def sentence_starts(self, a: float, b: float) -> list[float]:
        lo, hi = bisect.bisect_left(self.starts, a), bisect.bisect_right(self.starts, b)
        return [self.toks[i].start for i in range(lo, hi) if self.is_sent_start[i]]

    def sentence_ends(self, a: float, b: float) -> list[float]:
        return [t.end for i, t in enumerate(self.toks) if self.is_sent_end[i] and a <= t.end <= b]

    def word_containing(self, t: float) -> Tok | None:
        i = bisect.bisect_right(self.starts, t) - 1
        if i >= 0 and self.toks[i].start < t < self.toks[i].end:
            return self.toks[i]
        return None

    def prev_end_before(self, t: float) -> float | None:
        """End of the last word that starts before ``t`` (the word preceding a boundary at ``t``)."""
        i = bisect.bisect_left(self.starts, t) - 1
        return self.toks[i].end if i >= 0 else None

    def next_start_after(self, t: float) -> float | None:
        i = bisect.bisect_right(self.starts, t - 1e-6)
        while i < len(self.toks) and self.toks[i].start < t - 1e-6:
            i += 1
        return self.toks[i].start if i < len(self.toks) else None

    def words_between(self, a: float, b: float) -> list[Tok]:
        return [t for t in self.toks if t.start >= a - 1e-6 and t.end <= b + 1e-6]


def _ends_sentence(text: str) -> bool:
    s = text.strip().rstrip(_CLOSERS)
    return s.endswith(_FINAL_PUNCT)


# --------------------------------------------------------------------------- boundary snapping
def _nearest(options: list[float], target: float, back_cost: float, fwd_cost: float) -> float | None:
    best, best_cost = None, math.inf
    for o in options:
        cost = (target - o) * back_cost if o <= target else (o - target) * fwd_cost
        if cost < best_cost:
            best, best_cost = o, cost
    return best


def snap_boundaries(
    start: float,
    end: float,
    *,
    transcript: Transcript | None,
    scenes: SceneList | None,
    audio: AudioSignals | None,
    min_d: float,
    max_d: float,
    duration: float,
    words: WordIndex | None = None,
) -> tuple[float, float]:
    """Snap ``[start, end]`` to sentence (or scene) boundaries and enforce ``[min_d, max_d]``.

    * start: beginning of a sentence (word after a pause ≥ 0.3 s or after sentence-final punctuation);
      end: right after sentence-final punctuation or before a pause ≥ 0.3 s. Words are never cut.
    * no speech near a boundary → nearest scene cut within ±2 s (else unchanged).
    * duration enforced by extending / shrinking to sentence or scene boundaries; clamped to ``[0, duration]``.
    * padding: 0.15 s before the first word, 0.35 s after the last, never into a neighbouring word.

    ``audio`` is accepted for interface symmetry (silences are already reflected in word gaps).
    """
    del audio
    wi = words if words is not None else WordIndex.build(transcript)
    duration = max(0.0, duration)
    if duration <= min_d or duration <= MIN_CLIP_S:
        return 0.0, duration
    max_d = max(max_d, min_d)
    start = min(max(0.0, start), duration)
    end = min(max(0.0, end), duration)
    if end <= start:
        end = min(duration, start + min_d)
    cuts = sorted(scenes.cut_times) if scenes else []
    valid_cuts = [c for c in cuts if not wi.inside_sentence(c)] if wi else cuts

    # ---- start
    s = start
    if wi and wi.any_in(start - 2.0, start + 4.0):
        opts = wi.sentence_starts(start - 10.0, start + 6.0)
        pick = _nearest(opts, start, back_cost=1.0, fwd_cost=1.3)
        if pick is None:  # one long sentence around start: go back to its beginning if reasonable
            back = wi.sentence_starts(start - max_d, start)
            pick = back[-1] if back else None
        if pick is None:
            w = wi.word_containing(start)
            pick = w.start if w else start
        s = pick
    else:
        near = [c for c in valid_cuts if abs(c - start) <= SCENE_SNAP_S]
        if near:
            s = min(near, key=lambda c: abs(c - start))
        elif wi:
            w = wi.word_containing(start)
            s = w.start if w else start

    # ---- end
    e = end
    if wi and wi.any_in(end - 4.0, end + 2.0):
        opts = [t for t in wi.sentence_ends(end - 6.0, end + 10.0) if t > s]
        pick = _nearest(opts, end, back_cost=1.3, fwd_cost=1.0)
        if pick is None:
            fwd = [t for t in wi.sentence_ends(end, s + max_d) if t > s]
            pick = fwd[0] if fwd else None
        if pick is None:
            w = wi.word_containing(end)
            pick = w.end if w else end
        e = pick
    else:
        near = [c for c in valid_cuts if abs(c - end) <= SCENE_SNAP_S and c > s]
        if near:
            e = min(near, key=lambda c: abs(c - end))
        elif wi:
            w = wi.word_containing(end)
            e = w.end if w else end
    e = min(e, duration)

    # ---- duration bounds
    def end_options(lo: float, hi: float) -> list[float]:
        opts = (wi.sentence_ends(lo, hi) if wi else []) + [c for c in valid_cuts if lo <= c <= hi]
        if lo <= duration <= hi:
            opts.append(duration)
        return sorted(set(opts))

    def start_options(lo: float, hi: float) -> list[float]:
        opts = (wi.sentence_starts(lo, hi) if wi else []) + [c for c in valid_cuts if lo <= c <= hi]
        if lo <= 0.0 <= hi:
            opts.append(0.0)
        return sorted(set(opts))

    def safe_end(raw: float, lo: float) -> float:
        """Word-safe end ≤ raw (never mid-word, prefer a gap between words), not below ``lo`` if possible."""
        if not wi:
            return raw
        w = wi.word_containing(raw)
        if w is None:
            return raw
        return w.start if w.start - 0.05 >= lo else raw

    if e - s < min_d:
        opts = end_options(s + min_d, s + max_d)
        if opts:
            e = opts[0]
        elif s + min_d <= duration:
            raw = s + min_d
            w = wi.word_containing(raw) if wi else None
            e = w.end if w and w.end - s <= max_d else raw
        else:
            e = duration
        if e - s < min_d:  # hit the end of the video: move the start back
            sopts = start_options(e - max_d, e - min_d)
            if sopts:
                s = sopts[-1]
            else:
                s = max(0.0, e - min_d)
                w = wi.word_containing(s) if wi else None
                if w and e - w.start <= max_d:
                    s = w.start
    if e - s > max_d:
        opts = end_options(s + min_d, s + max_d)
        e = opts[-1] if opts else safe_end(s + max_d, s + min_d)

    # ---- padding (never into neighbouring words, never beyond max_d)
    s_pad, e_pad = s, e
    if wi and wi.any_in(s, s + 0.05):
        prev_end = wi.prev_end_before(s)
        floor = prev_end if prev_end is not None and prev_end <= s else 0.0
        s_pad = max(0.0, floor, s - PAD_BEFORE_S)
    if wi and wi.any_in(e - 0.05, e):
        nxt = wi.next_start_after(e)
        ceil = nxt if nxt is not None else duration
        e_pad = min(duration, ceil, e + PAD_AFTER_S)
    if e_pad - s_pad > max_d:
        e_pad = max(e, s_pad + max_d)
    if e_pad - s_pad > max_d:
        s_pad = max(s, e_pad - max_d)
    s_pad = max(0.0, s_pad)
    e_pad = min(duration, max(e_pad, s_pad + MIN_CLIP_S))
    return round(s_pad, 3), min(duration, round(e_pad, 3))


# --------------------------------------------------------------------------- title / text cards
CARD_BRIGHTNESS_MAX = 0.12
CARD_MOTION_MAX = 0.01
CARD_COLORFULNESS_MAX = 0.12
CARD_MAX_FRACTION = 0.10


def card_fraction(visual: VisualSignals | None, a: float, b: float) -> float:
    """Share of the samples in ``[a, b)`` that look like a title/credits card or a black screen.

    A card sample is dark, static, nearly colourless and has no face. A vertical 9:16 crop of such a frame
    cuts the lettering (a 16:9 title is far wider than the crop window), and it is never a good short anyway.
    """
    if visual is None or not visual.samples:
        return 0.0
    chunk = [x for x in visual.samples if a <= x.t < b]
    if not chunk:
        return 0.0
    cards = sum(
        1
        for x in chunk
        if x.brightness < CARD_BRIGHTNESS_MAX
        and x.motion < CARD_MOTION_MAX
        and x.colorfulness < CARD_COLORFULNESS_MAX
        and x.faces == 0
    )
    return cards / len(chunk)


# --------------------------------------------------------------------------- range features
@dataclass
class RangeFeatures:
    words: list[Tok]
    words_per_s: float | None
    silence_ratio: float | None
    cuts_per_min: float | None
    loud3: float | None  # 0-1
    motion3: float | None  # 0-1
    sharpness: float | None
    brightness: float | None
    motion: float | None
    first_sentence: str


def _visual_mean(visual: VisualSignals | None, a: float, b: float, attr: str) -> float | None:
    if visual is None or not visual.samples:
        return None
    vals = [float(getattr(s, attr)) for s in visual.samples if a <= s.t < b]
    return float(np.mean(vals)) if vals else None


def _visual_norm_ref(visual: VisualSignals | None, attr: str) -> float | None:
    if visual is None or not visual.samples:
        return None
    vals = np.asarray([float(getattr(s, attr)) for s in visual.samples])
    ref = float(np.percentile(vals, 95))
    return ref if ref > 1e-9 else None


def range_features(
    start: float,
    end: float,
    *,
    words: WordIndex,
    scenes: SceneList | None,
    visual: VisualSignals | None,
    audio: AudioSignals | None,
    motion_ref: float | None = None,
) -> RangeFeatures:
    dur = max(1e-6, end - start)
    ws = words.words_between(start, end) if words else []
    speech = bool(ws)
    wps = len(ws) / dur if speech else None

    silence: float | None = None
    if audio is not None and audio.sample_rate > 0 and (audio.rms_db or audio.silences):
        covered = sum(max(0.0, min(end, si.end) - max(start, si.start)) for si in audio.silences)
        silence = min(1.0, covered / dur)
    elif speech:  # no audio analysis: use gaps between words (> 0.5 s) as silence
        gaps = 0.0
        prev = start
        for w in ws:
            if w.start - prev > 0.5:
                gaps += w.start - prev
            prev = max(prev, w.end)
        if end - prev > 0.5:
            gaps += end - prev
        silence = min(1.0, gaps / dur)

    cpm = None
    if scenes is not None and scenes.scenes:
        cpm = sum(1 for c in scenes.cut_times if start < c < end) / (dur / 60.0)

    loud3 = None
    if audio is not None and audio.rms_db and audio.sample_rate > 0:
        a = int(start * audio.sample_rate)
        b = max(a + 1, int(min(end, start + 3.0) * audio.sample_rate))
        seg = [v for v in audio.rms_db[a:b] if math.isfinite(v)]
        if seg:
            lo = audio.mean_db - 10.0
            span = max(1e-6, audio.peak_db - lo)
            loud3 = float(np.clip((np.mean(seg) - lo) / span, 0.0, 1.0))

    raw_m3 = _visual_mean(visual, start, min(end, start + 3.0), "motion")
    motion3 = None
    if raw_m3 is not None:
        motion3 = float(np.clip(raw_m3 / motion_ref, 0.0, 1.0)) if motion_ref else float(np.clip(raw_m3, 0, 1))

    first_words: list[Tok] = []
    for w in ws:
        first_words.append(w)
        if _ends_sentence(w.text):
            break
    first = _join_words(first_words)

    return RangeFeatures(
        words=ws,
        words_per_s=wps,
        silence_ratio=silence,
        cuts_per_min=cpm,
        loud3=loud3,
        motion3=motion3,
        sharpness=_visual_mean(visual, start, end, "sharpness"),
        brightness=_visual_mean(visual, start, end, "brightness"),
        motion=_visual_mean(visual, start, end, "motion"),
        first_sentence=first,
    )


# --------------------------------------------------------------------------- scoring
def _wavg(parts: list[tuple[float, float | None]]) -> float | None:
    got = [(w, v) for w, v in parts if v is not None]
    if not got:
        return None
    tw = sum(w for w, _ in got)
    return sum(w * v for w, v in got) / tw


def _c100(v: float) -> float:
    return round(max(0.0, min(100.0, v)), 1) if math.isfinite(v) else 0.0


def speech_rate_score(wps: float | None) -> float | None:
    if wps is None:
        return None
    if 2.0 <= wps <= 3.5:
        return 100.0
    if wps < 2.0:
        return _c100((wps - 0.5) / 1.5 * 100.0)
    return _c100((5.5 - wps) / 2.0 * 100.0)


def cut_pacing_score(cpm: float | None) -> float | None:
    if cpm is None:
        return None
    if 3.0 <= cpm <= 20.0:
        return 100.0
    if cpm < 3.0:
        return 55.0 + 15.0 * cpm
    return max(40.0, 100.0 - 2.0 * (cpm - 20.0))


def exposure_score(b: float | None) -> float | None:
    if b is None:
        return None
    if 0.30 <= b <= 0.70:
        return 100.0
    if b < 0.30:
        return _c100((b - 0.05) / 0.25 * 100.0)
    return _c100((0.95 - b) / 0.25 * 100.0)


def resolution_score(height: int | None) -> float | None:
    if not height:
        return None
    for h, sc in ((2160, 100.0), (1440, 95.0), (1080, 90.0), (720, 70.0), (480, 45.0)):
        if height >= h * 0.95:
            return sc
    return 25.0


def sentence_form_score(sentence: str) -> float | None:
    s = sentence.strip()
    if not s:
        return None
    toks = tokenize(s)
    score = 40.0
    if "?" in s or "¿" in s or (toks and toks[0] in _QUESTION_START and s.rstrip(_CLOSERS).endswith("?")):
        score += 35.0
    if re.search(r"\d", s) or any(t in _NUMBER_WORDS for t in toks):
        score += 20.0
    low = s.lower()
    if any(t in _STRONG_WORDS for t in toks) or "por fin" in low:
        score += 20.0
    return min(100.0, score)


def score_candidate(
    cand: ClipCandidate,
    feats: RangeFeatures,
    *,
    source_height: int | None,
    instructions: str,
    has_content_types: bool,
    llm_used: bool,
) -> ClipScores:
    interest = cand.interest
    energy = _wavg([(0.5, feats.loud3), (0.5, feats.motion3)])
    hook = _wavg(
        [
            (0.55, cand.hook),
            (0.25, energy * 100.0 if energy is not None else None),
            (0.20, sentence_form_score(feats.first_sentence)),
        ]
    )
    retention = _wavg(
        [
            (0.40, cand.standalone),
            (0.20, speech_rate_score(feats.words_per_s)),
            (0.20, (1.0 - feats.silence_ratio) * 100.0 if feats.silence_ratio is not None else None),
            (0.20, cut_pacing_score(feats.cuts_per_min)),
        ]
    )
    visual_q = _wavg(
        [
            (0.35, feats.sharpness * 100.0 if feats.sharpness is not None else None),
            (0.25, exposure_score(feats.brightness)),
            (0.15, 40.0 + 60.0 * min(1.0, feats.motion / 0.3) if feats.motion is not None else None),
            (0.25, resolution_score(source_height)),
        ]
    )
    visual_q = 50.0 if visual_q is None else visual_q  # nothing measurable: neutral, documented
    hook = cand.hook if hook is None else hook
    retention = cand.standalone if retention is None else retention
    overall = 0.35 * interest + 0.25 * retention + 0.20 * hook + 0.20 * visual_q

    match = cand.instruction_match
    if llm_used and (instructions.strip() or has_content_types):
        eff = match if match is not None else 50.0
        w = 0.45 if instructions.strip() else 0.20
        overall = (1.0 - w) * overall + w * eff
    return ClipScores(
        interest=_c100(interest),
        retention=_c100(retention),
        visual_quality=_c100(visual_q),
        hook=_c100(hook),
        overall=_c100(overall),
        instruction_match=_c100(match) if match is not None else None,
    )


# --------------------------------------------------------------------------- dedupe / count / hashtags
@dataclass
class Scored:
    cand: ClipCandidate
    start: float
    end: float
    scores: ClipScores
    excerpt: str
    lemmas: set[str]


def dedupe(items: list[Scored]) -> list[Scored]:
    """Greedy by overall score: drop items overlapping (IoU > 0.35) or repeating a kept one (lemma Jaccard > 0.6
    with ≥ 8 content words each, or ≥ 0.9 with ≥ 4)."""
    kept: list[Scored] = []
    for it in sorted(items, key=lambda x: x.scores.overall, reverse=True):
        dup = False
        for k in kept:
            if temporal_iou((it.start, it.end), (k.start, k.end)) > IOU_DUP:
                dup = True
                break
            n = min(len(it.lemmas), len(k.lemmas))
            sim = jaccard(it.lemmas, k.lemmas) if n >= 4 else 0.0
            if (n >= 8 and sim > JACCARD_DUP) or sim >= JACCARD_SAME:  # short lines: only (almost) identical
                dup = True
                break
        if not dup:
            kept.append(it)
    return kept


def overlap_s(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def trim_against(
    rng: tuple[float, float],
    other: tuple[float, float],
    *,
    words: WordIndex,
    cuts: list[float],
    min_d: float,
    duration: float,
) -> tuple[float, float] | None:
    """Shrink ``rng`` so it overlaps ``other`` by at most ``MAX_OVERLAP_S``, cutting at a sentence boundary
    (or a scene cut / word gap outside any sentence). Returns the longest valid remainder, or ``None`` when no
    remainder of at least ``min_d`` seconds exists (the caller then drops the clip)."""
    start, end = rng
    o0, o1 = other
    results: list[tuple[float, float]] = []

    def free(t: float) -> bool:  # a boundary here cuts no word and no sentence
        return not (words and (words.inside_sentence(t) or words.word_containing(t) is not None))

    # keep the part before `other`: new end in [start + min_d, o0 + MAX_OVERLAP_S]
    if start < o0:
        lo, hi = start + min_d, min(end, o0 + MAX_OVERLAP_S)
        if hi >= lo:
            opts = (words.sentence_ends(lo, hi) if words else []) + [c for c in cuts if lo <= c <= hi and free(c)]
            if not opts and free(o0) and lo <= o0 <= hi:  # no boundary nearby: cut where `other` begins/ends
                opts.append(o0)
            if opts:
                b = max(opts)
                e = b
                if words and words.any_in(b - 0.05, b):  # right after a sentence: pad like snap_boundaries
                    nxt = words.next_start_after(b + 1e-3)
                    e = min(b + PAD_AFTER_S, nxt if nxt is not None else duration, o0 + MAX_OVERLAP_S, duration,
                            end)
                results.append((start, max(b, e)))
    # keep the part after `other`: new start in [o1 - MAX_OVERLAP_S, end - min_d]
    if end > o1:
        lo, hi = max(start, o1 - MAX_OVERLAP_S), end - min_d
        if hi >= lo:
            opts = (words.sentence_starts(lo, hi) if words else []) + [c for c in cuts if lo <= c <= hi and free(c)]
            if not opts and free(o1) and lo <= o1 <= hi:  # no boundary nearby: cut where `other` begins/ends
                opts.append(o1)
            if opts:
                b = min(opts)
                s0 = b
                if words and words.any_in(b, b + 0.05):  # right before a sentence: pad like snap_boundaries
                    prev = words.prev_end_before(b - 1e-3)
                    s0 = max(b - PAD_BEFORE_S, prev if prev is not None and prev <= b else 0.0,
                             o1 - MAX_OVERLAP_S, 0.0, start)
                results.append((min(b, s0), end))
    valid = [r for r in results if r[1] - r[0] >= min_d - 1e-6 and overlap_s(r, other) <= MAX_OVERLAP_S + 1e-6]
    if not valid:
        return None
    best = max(valid, key=lambda r: r[1] - r[0])
    return round(best[0], 3), round(best[1], 3)


def resolve_overlaps(
    items: list[Scored],
    *,
    words: WordIndex,
    scenes: SceneList | None,
    min_d: float,
    duration: float,
    rescore: Callable[[Scored, float, float], Scored],
) -> list[Scored]:
    """Greedy by overall score: a clip overlapping a better one by more than ``MAX_OVERLAP_S`` is trimmed at a
    sentence/scene boundary (and re-scored), or dropped when the remainder would be shorter than ``min_d``."""
    cuts = sorted(scenes.cut_times) if scenes else []
    kept: list[Scored] = []
    trimmed = dropped = 0
    for it in sorted(items, key=lambda x: x.scores.overall, reverse=True):
        rng: tuple[float, float] | None = (it.start, it.end)
        for _ in range(len(kept) + 1):
            assert rng is not None
            clash = next((k for k in kept if overlap_s(rng, (k.start, k.end)) > MAX_OVERLAP_S + 1e-6), None)
            if clash is None:
                break
            rng = trim_against(rng, (clash.start, clash.end), words=words, cuts=cuts, min_d=min_d,
                               duration=duration)
            if rng is None:
                break
        if rng is None or any(overlap_s(rng, (k.start, k.end)) > MAX_OVERLAP_S + 1e-6 for k in kept):
            dropped += 1
            continue
        if rng != (it.start, it.end):
            trimmed += 1
            it = rescore(it, rng[0], rng[1])
        kept.append(it)
    if trimmed or dropped:
        log.info("overlapping clips resolved", extra=ctx(trimmed=trimmed, dropped=dropped))
    return kept


def auto_count(overalls: list[float], duration: float, min_score: float) -> int:
    """How many clips "auto" yields (overalls must already be de-duplicated, any order).

    * base = clamp(round(duration / 90 s), 3, 12) — about one clip per 90 s of source;
    * raised to the number of *strong* candidates (≥ max(70, min_score + 20)), capped at 12;
    * limited to the candidates that pass ``min_score``;
    * but at least 5 when 5+ distinct candidates reach 0.8 · min_score (those may then be included).
    """
    base = int(min(AUTO_MAX, max(AUTO_MIN, round(duration / AUTO_SECONDS_PER_CLIP))))
    strong = sum(1 for o in overalls if o >= max(70.0, min_score + 20.0))
    n = max(base, min(strong, AUTO_MAX))
    n = min(n, sum(1 for o in overalls if o >= min_score))
    if sum(1 for o in overalls if o >= 0.8 * min_score) >= 5:
        n = max(n, 5)
    return min(n, AUTO_MAX)


def make_hashtags(category: str, title: str, excerpt: str, *, limit: int = 6) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()

    def add(tag: str) -> None:
        clean = re.sub(r"[^\w]", "", tag, flags=re.UNICODE).replace("_", "")
        key = _strip_accents(clean.lower())
        if len(clean) >= 2 and key not in seen and len(tags) < limit:
            seen.add(key)
            tags.append("#" + clean.lower())

    for t in CATEGORY_TAGS.get(category, []):
        add(t)
    counts: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    for weight, text in ((3, title), (1, excerpt)):
        for tok in tokenize(text):
            if tok in STOPWORDS or len(tok) < 4 or tok.isdigit():
                continue
            counts[tok] += weight
            first_seen.setdefault(tok, len(first_seen))
    for tok, _ in sorted(counts.items(), key=lambda kv: (-kv[1], first_seen[kv[0]])):
        if len(tags) >= limit - 1:
            break
        add(tok)
    for filler in ("shorts", "clip", "video"):
        if len(tags) >= 3 and filler != "shorts":
            break
        add(filler)
    return tags


# --------------------------------------------------------------------------- main entry point
def select_clips(
    analysis: AnalysisResult,
    *,
    transcript: Transcript | None,
    scenes: SceneList | None,
    visual: VisualSignals | None,
    audio: AudioSignals | None,
    duration: float,
    settings: GenerationSettings,
    instructions: str,
    source_height: int | None = None,
) -> list[ClipProposal]:
    """Snap → score → (instruction filter) → dedupe → min_score → count → rank."""
    words = WordIndex.build(transcript)
    llm_used = analysis.selection_mode == "ai"
    restrictive = llm_used and instructions_are_restrictive(instructions)
    motion_ref = _visual_norm_ref(visual, "motion")

    scored: list[Scored] = []
    dropped_instr = 0
    dropped_cards = 0
    for cand in analysis.candidates:
        if restrictive:
            # The user restricted the content: signal-only moments cannot be verified against the request,
            # and LLM moments that clearly do not match are removed.
            if cand.origin != ClipOrigin.AI:
                dropped_instr += 1
                continue
            if cand.instruction_match is not None and cand.instruction_match < RESTRICTIVE_DROP_BELOW:
                dropped_instr += 1
                continue
        s, e = snap_boundaries(
            cand.start,
            cand.end,
            transcript=transcript,
            scenes=scenes,
            audio=audio,
            min_d=settings.min_duration,
            max_d=settings.max_duration,
            duration=duration,
            words=words,
        )
        if e - s < MIN_CLIP_S:
            continue
        if card_fraction(visual, s, e) > CARD_MAX_FRACTION:
            dropped_cards += 1
            continue
        feats = range_features(s, e, words=words, scenes=scenes, visual=visual, audio=audio, motion_ref=motion_ref)
        scores = score_candidate(
            cand,
            feats,
            source_height=source_height,
            instructions=instructions,
            has_content_types=bool(settings.content_types),
            llm_used=llm_used,
        )
        scored.append(_scored(cand, s, e, feats, scores))

    def rescore(x: Scored, s: float, e: float) -> Scored:
        feats = range_features(s, e, words=words, scenes=scenes, visual=visual, audio=audio, motion_ref=motion_ref)
        scores = score_candidate(
            x.cand,
            feats,
            source_height=source_height,
            instructions=instructions,
            has_content_types=bool(settings.content_types),
            llm_used=llm_used,
        )
        return _scored(x.cand, s, e, feats, scores)

    unique = resolve_overlaps(dedupe(scored), words=words, scenes=scenes, min_d=settings.min_duration,
                              duration=duration, rescore=rescore)
    if settings.clip_count == "auto":
        n = auto_count([x.scores.overall for x in unique], duration, settings.min_score)
        pool = [x for x in unique if x.scores.overall >= settings.min_score]
        if len(pool) < n:
            pool = [x for x in unique if x.scores.overall >= 0.8 * settings.min_score]
    else:
        n = int(settings.clip_count)
        pool = [x for x in unique if x.scores.overall >= settings.min_score]
    pool.sort(key=lambda x: x.scores.overall, reverse=True)
    chosen = pool[:n]

    proposals = [
        ClipProposal(
            rank=i + 1,
            start=x.start,
            end=x.end,
            title=_final_title(x),
            description=x.cand.description,
            rationale=x.cand.rationale,
            category=x.cand.category,
            scores=x.scores,
            origin=x.cand.origin,
            transcript_excerpt=x.excerpt[:4000],
            hashtags=_hashtags_for(x),
        )
        for i, x in enumerate(chosen)
    ]
    log.info(
        "clips selected",
        extra=ctx(
            candidates=len(analysis.candidates),
            scored=len(scored),
            unique=len(unique),
            dropped_by_instructions=dropped_instr,
            dropped_title_cards=dropped_cards,
            selected=len(proposals),
            mode=analysis.selection_mode,
            restrictive=restrictive,
        ),
    )
    return proposals


def _scored(cand: ClipCandidate, s: float, e: float, feats: RangeFeatures, scores: ClipScores) -> Scored:
    excerpt = _join_words(feats.words)
    return Scored(cand, s, e, scores, excerpt, lemma_set(excerpt))


def _final_title(x: Scored) -> str:
    """Signal titles embed a time ("High-action scene at 03:40"): keep it in sync with the snapped start."""
    title = x.cand.title
    if x.cand.origin == ClipOrigin.SIGNALS and SIGNAL_TITLE_TIME_RE.search(title):
        title = SIGNAL_TITLE_TIME_RE.sub(lambda m: f"{m.group(1)}{fmt_ts(x.start, 0)}", title)
    return clamp_title(title)


def _hashtags_for(x: Scored) -> list[str]:
    if x.cand.origin == ClipOrigin.SIGNALS:
        # generic signal titles carry no topic; only vision captions (if any) and speech describe content
        topic = x.cand.description if x.cand.hook_line else ""
        return make_hashtags(x.cand.category, topic, x.excerpt)
    return make_hashtags(x.cand.category, x.cand.title, x.excerpt)


def _join_words(ws: list[Tok]) -> str:
    if not ws:
        return ""
    if sum(1 for w in ws if w.text.startswith(" ")) >= len(ws) / 2:
        return "".join(w.text for w in ws).strip()
    return " ".join(w.text.strip() for w in ws).strip()
