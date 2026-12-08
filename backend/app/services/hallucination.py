"""Whisper hallucination filter (per-segment evidence scoring).

Whisper (especially ``large-v3-turbo``) invents short phrases over music, noise or silence: "Thank you.",
"The End", "Subtitles by the Amara.org community", "Gracias por ver el vídeo", stray CJK/Thai characters, "♪♪"…
Turbo's ``no_speech_prob`` is useless for this (measured ≈ 1e-10 on both pure music and clear dialogue), so the
filter combines several weaker signals:

* **Decoding evidence** — mean/min word probability, ``avg_logprob``, the temperature Whisper had to fall back to
  (≥ 0.6 means the greedy decode failed its own quality checks) and ``compression_ratio``.
* **Lexical evidence** — a multilingual list of known hallucinations (credits lines are always dropped; common
  outros such as "thank you" / "gracias por ver" only count as evidence, because people really say them), text
  without letters (``¶¶``, ``♪``, ``[Music]``) and text written in a script that does not match the transcript.
* **Context** — whether confident speech exists nearby (a lone weak segment in a music video vs. a short reply in
  a dialogue scene) and how much confident speech the whole file has.
* **Audio evidence** (from :class:`~app.schemas.analysis.AudioSignals`) — overlap with detected silences, a level
  close to the silence threshold, and a steady (music-like) loudness envelope.

Confident segments (high word probability decoded at low temperature) are never dropped by the score, which keeps
genuine short utterances ("Go!", "Tom!") in dialogue videos.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.schemas.analysis import AudioSignals, SilenceInterval
from app.services.audio import silence_coverage

# --------------------------------------------------------------------------- thresholds
NO_SPEECH_PROB_MAX = 0.6  # Whisper's own "silent segment" rule: no_speech_prob > 0.6 ...
AVG_LOGPROB_MIN = -1.0  # ... and avg_logprob < -1.0
SILENT_COVERAGE_DROP = 0.9  # segment (almost) entirely inside detected silences
FAILED_TEMPERATURE = 0.8  # final temperature at which Whisper is basically sampling at random
COMPRESSION_RATIO_MAX = 2.4  # Whisper's own repetition threshold
CONFIDENT_WORD_PROB = 0.7
CONFIDENT_MAX_TEMPERATURE = 0.4
STRICT_WORD_PROB = 0.9  # a known-hallucination phrase without nearby confident speech needs this much
CONTEXT_WINDOW_S = 30.0  # "isolated" = no confident speech within this distance
SUPPORT_GAP_S = 5.0  # a confident segment this close supports a weak one
SPARSE_CONFIDENT_WPM = 5.0  # fewer confident words per minute → the file is (almost) speechless
LOW_ENERGY_MARGIN_DB = 6.0  # level within this margin above the silence threshold counts as low energy
STEADY_ENVELOPE_STD_DB = 2.0  # loudness std below this over ≥ 1 s looks like sustained music/noise
DROP_SCORE = 3
INTERNAL_LOOP_MIN_REPEATS = 4
INTERNAL_LOOP_MIN_TOKENS = 8
INTERNAL_LOOP_COVERAGE = 0.8

# Lines that never come from the audio itself: subtitle credits Whisper learned from its training data.
_CREDIT_PATTERNS = (
    "amara org",
    "subtitles by",
    "subtitled by",
    "captions by",
    "captioning by",
    "transcription by",
    "subtitulos realizados por",
    "subtitulos por",
    "subtitulado por",
    "subtitulos hechos por",
    "sous titres realises par",
    "sous titrage",
    "untertitel im auftrag",
    "untertitel der amara",
    "untertitelung",
    "sottotitoli creati dalla comunita",
    "sottotitoli a cura di",
    "legendas pela comunidade",
    "legendado por",
    "субтитры сделал",
    "субтитры создавал",
    "редактор субтитров",
    "請不吝點贊",
    "字幕由",
    "字幕志愿者",
)

# Phrases Whisper produces over music/silence but that people also really say: evidence, not proof.
_CONTEXTUAL_PHRASES = (
    # en
    "you",
    "thank you",
    "thank you very much",
    "thank you so much",
    "thanks",
    "thanks for watching",
    "thank you for watching",
    "thank you so much for watching",
    "thanks for listening",
    "thank you for listening",
    "please subscribe",
    "like and subscribe",
    "please like and subscribe",
    "don t forget to subscribe",
    "see you next time",
    "see you in the next video",
    "bye",
    "bye bye",
    "the end",
    "to be continued",
    # es
    "gracias",
    "muchas gracias",
    "gracias por ver",
    "gracias por ver el video",
    "gracias por vernos",
    "gracias por su atencion",
    "gracias por escuchar",
    "suscribete",
    "suscribete al canal",
    "no olvides suscribirte",
    "hasta la proxima",
    "nos vemos en el proximo video",
    "fin",
    "el fin",
    "continuara",
    # fr / de / it / pt / ru / ja / ko / zh
    "merci",
    "merci d avoir regarde",
    "merci beaucoup",
    "vielen dank",
    "danke furs zuschauen",
    "grazie",
    "grazie per la visione",
    "obrigado",
    "obrigado por assistir",
    "спасибо",
    "спасибо за просмотр",
    "продолжение следует",
    "ご視聴ありがとうございました",
    "시청해주셔서 감사합니다",
    "谢谢观看",
    "謝謝觀看",
)

# Unicode script of a letter, from its character name (no extra dependency).
_SCRIPT_PREFIXES = (
    "LATIN", "CYRILLIC", "GREEK", "ARABIC", "HEBREW", "DEVANAGARI", "BENGALI", "TAMIL", "TELUGU", "THAI", "LAO",
    "HANGUL", "HIRAGANA", "KATAKANA", "CJK", "GEORGIAN", "ARMENIAN", "ETHIOPIC", "KHMER", "MYANMAR", "GUJARATI",
    "GURMUKHI", "KANNADA", "MALAYALAM", "SINHALA", "TIBETAN",
)
_LANGUAGE_SCRIPTS: dict[str, frozenset[str]] = {
    "ru": frozenset({"CYRILLIC"}), "uk": frozenset({"CYRILLIC"}), "be": frozenset({"CYRILLIC"}),
    "bg": frozenset({"CYRILLIC"}), "sr": frozenset({"CYRILLIC", "LATIN"}), "mk": frozenset({"CYRILLIC"}),
    "kk": frozenset({"CYRILLIC"}), "mn": frozenset({"CYRILLIC"}), "el": frozenset({"GREEK"}),
    "ar": frozenset({"ARABIC"}), "fa": frozenset({"ARABIC"}), "ur": frozenset({"ARABIC"}),
    "he": frozenset({"HEBREW"}), "yi": frozenset({"HEBREW"}), "hi": frozenset({"DEVANAGARI"}),
    "mr": frozenset({"DEVANAGARI"}), "ne": frozenset({"DEVANAGARI"}), "bn": frozenset({"BENGALI"}),
    "ta": frozenset({"TAMIL"}), "te": frozenset({"TELUGU"}), "th": frozenset({"THAI"}), "lo": frozenset({"LAO"}),
    "ko": frozenset({"HANGUL"}), "ja": frozenset({"HIRAGANA", "KATAKANA", "CJK"}), "zh": frozenset({"CJK"}),
    "yue": frozenset({"CJK"}), "ka": frozenset({"GEORGIAN"}), "hy": frozenset({"ARMENIAN"}),
    "am": frozenset({"ETHIOPIC"}), "km": frozenset({"KHMER"}), "my": frozenset({"MYANMAR"}),
    "gu": frozenset({"GUJARATI"}), "pa": frozenset({"GURMUKHI"}), "kn": frozenset({"KANNADA"}),
    "ml": frozenset({"MALAYALAM"}), "si": frozenset({"SINHALA"}), "bo": frozenset({"TIBETAN"}),
}

_NORM_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_ANNOTATION_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*")  # "[Music]", "(applause)", "*laughs*"


def normalize_text(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace (for comparisons only)."""
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = _NORM_RE.sub(" ", t)
    return " ".join(t.split())


def _matches(norm: str, phrases: Iterable[str], slack: int) -> bool:
    """Exact match, or the phrase as whole words inside a slightly longer text (short phrases: exact only)."""
    padded = f" {norm} "
    return any(
        norm == p or (len(p) >= 6 and f" {p} " in padded and len(norm) <= len(p) + slack) for p in phrases
    )


def is_credit_line(norm: str) -> bool:
    """Subtitle-credit hallucinations ("Subtítulos realizados por la comunidad de Amara.org")."""
    return any(p in norm for p in _CREDIT_PATTERNS) and len(norm) <= 90


def is_contextual_phrase(norm: str) -> bool:
    """Outro / filler phrases Whisper hallucinates over music ("Thank you.", "Gracias por ver el vídeo")."""
    return _matches(norm, _CONTEXTUAL_PHRASES, 12)


def letter_scripts(text: str) -> dict[str, int]:
    """Letter count per Unicode script (``LATIN``, ``CJK``, ``HANGUL``…)."""
    counts: dict[str, int] = {}
    for ch in text:
        if not ch.isalpha():
            continue
        name = unicodedata.name(ch, "")
        script = next((p for p in _SCRIPT_PREFIXES if name.startswith(p)), "OTHER")
        counts[script] = counts.get(script, 0) + 1
    return counts


def speech_text(text: str) -> str:
    """Text without bracketed sound annotations ("[Music]", "(risas)")."""
    return _ANNOTATION_RE.sub(" ", text)


def has_internal_loop(text: str) -> bool:
    """True if the text is dominated by one n-gram repeated many times in a row (Whisper decoding loop)."""
    tokens = normalize_text(text).split()
    n_tok = len(tokens)
    if n_tok < INTERNAL_LOOP_MIN_TOKENS:
        return False
    for n in range(1, min(8, n_tok // INTERNAL_LOOP_MIN_REPEATS) + 1):
        for i in range(n_tok - n * INTERNAL_LOOP_MIN_REPEATS + 1):
            gram = tokens[i : i + n]
            reps = 1
            j = i + n
            while tokens[j : j + n] == gram:
                reps += 1
                j += n
            if reps >= INTERNAL_LOOP_MIN_REPEATS and reps * n >= INTERNAL_LOOP_COVERAGE * n_tok:
                return True
    return False


def _f(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# --------------------------------------------------------------------------- evidence
@dataclass
class SegmentEvidence:
    """Everything the filter knows about one raw Whisper segment."""

    index: int
    start: float
    end: float
    text: str
    norm: str
    speech_start: float  # first word start (or segment start)
    speech_end: float  # last word end (or segment end)
    word_probs: list[float] = field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    temperature: float = 0.0
    scripts: dict[str, int] = field(default_factory=dict)
    confident: bool = False
    reasons: list[str] = field(default_factory=list)  # evidence that contributed to the score
    score: int = 0

    @property
    def mean_word_prob(self) -> float:
        """Mean word probability; ``exp(avg_logprob)`` when Whisper returned no words."""
        if self.word_probs:
            return sum(self.word_probs) / len(self.word_probs)
        if self.avg_logprob is not None:
            return math.exp(self.avg_logprob)
        return 0.5

    @property
    def n_words(self) -> int:
        return len(self.word_probs) if self.word_probs else len(self.norm.split())


def segment_evidence(index: int, seg: dict[str, Any], start: float, end: float) -> SegmentEvidence:
    text = " ".join(str(seg.get("text") or "").split())
    words = [w for w in (seg.get("words") or []) if isinstance(w, dict) and str(w.get("word") or "").strip()]
    probs = [p for p in (_f(w.get("probability")) for w in words) if p is not None]
    starts = [s for s in (_f(w.get("start")) for w in words) if s is not None]
    ends = [e for e in (_f(w.get("end")) for w in words) if e is not None]
    s_start = max(start, min(starts)) if starts else start
    s_end = min(end, max(ends)) if ends else end
    if s_end <= s_start:
        s_start, s_end = start, end
    return SegmentEvidence(
        index=index,
        start=start,
        end=end,
        text=text,
        norm=normalize_text(text),
        speech_start=s_start,
        speech_end=s_end,
        word_probs=probs,
        avg_logprob=_f(seg.get("avg_logprob")),
        no_speech_prob=_f(seg.get("no_speech_prob")),
        compression_ratio=_f(seg.get("compression_ratio")),
        temperature=_f(seg.get("temperature")) or 0.0,
        scripts=letter_scripts(speech_text(text)),
    )


def _is_confident(ev: SegmentEvidence) -> bool:
    return (
        ev.mean_word_prob >= CONFIDENT_WORD_PROB
        and ev.temperature <= CONFIDENT_MAX_TEMPERATURE
        and (ev.avg_logprob is None or ev.avg_logprob >= AVG_LOGPROB_MIN)
    )


def _hard_reason(ev: SegmentEvidence, silences: list[SilenceInterval]) -> str | None:
    """Reasons that drop a segment regardless of context."""
    if not ev.norm:
        return "empty"
    if not ev.scripts and not any(c.isdigit() for c in speech_text(ev.text)):  # "♪♪", "¶¶", "[Music]"…
        return "non_speech_text"
    if ev.end - ev.start < 0.05:
        return "zero_length"
    nsp, alp = ev.no_speech_prob, ev.avg_logprob
    if nsp is not None and alp is not None and nsp > NO_SPEECH_PROB_MAX and alp < AVG_LOGPROB_MIN:
        return "no_speech"
    if silences:
        cov = max(silence_coverage(ev.start, ev.end, silences),
                  silence_coverage(ev.speech_start, ev.speech_end, silences))
        if cov >= SILENT_COVERAGE_DROP:
            return "silent_region"
    if has_internal_loop(ev.text):
        return "internal_loop"
    if is_credit_line(ev.norm):
        return "credits_hallucination"
    failed = ev.temperature >= FAILED_TEMPERATURE and (
        (alp is not None and alp < AVG_LOGPROB_MIN)
        or (ev.compression_ratio is not None and ev.compression_ratio > COMPRESSION_RATIO_MAX)
    )
    if failed and ev.mean_word_prob < 0.6:
        return "decode_failed"
    return None


def _expected_scripts(language: str | None, confident: list[SegmentEvidence]) -> frozenset[str]:
    totals: dict[str, int] = {}
    for ev in confident:
        for k, v in ev.scripts.items():
            totals[k] = totals.get(k, 0) + v
    n = sum(totals.values())
    expected = {k for k, v in totals.items() if n and v / n >= 0.15}
    lang = (language or "").lower().split("-")[0]
    if lang:
        expected |= _LANGUAGE_SCRIPTS.get(lang, frozenset({"LATIN"}))
    return frozenset(expected)


def _segment_levels(audio: AudioSignals | None, a: float, b: float) -> list[float]:
    if audio is None or not audio.rms_db or audio.sample_rate <= 0:
        return []
    i0 = max(0, int(a * audio.sample_rate))
    i1 = min(len(audio.rms_db), max(i0 + 1, math.ceil(b * audio.sample_rate)))
    return audio.rms_db[i0:i1]


def _audio_evidence(ev: SegmentEvidence, audio: AudioSignals | None) -> tuple[bool, bool]:
    """(low_energy, steady_envelope) of the segment's speech span."""
    levels = _segment_levels(audio, ev.speech_start, ev.speech_end)
    if not levels or audio is None:
        return False, False
    mean = sum(levels) / len(levels)
    silence_thr = max(-50.0, audio.mean_db - 20.0)  # same rule as audio.compute_audio_signals
    low = mean < silence_thr + LOW_ENERGY_MARGIN_DB
    steady = False
    if len(levels) >= max(10, int(audio.sample_rate)):
        std = math.sqrt(sum((x - mean) ** 2 for x in levels) / len(levels))
        steady = std < STEADY_ENVELOPE_STD_DB
    return low, steady


def _near(ev: SegmentEvidence, others: list[SegmentEvidence], gap: float) -> bool:
    return any(
        o.index != ev.index and o.speech_start - gap <= ev.speech_end and o.speech_end + gap >= ev.speech_start
        for o in others
    )


def score_segment(
    ev: SegmentEvidence,
    *,
    confident: list[SegmentEvidence],
    duration: float,
    silences: list[SilenceInterval],
    audio: AudioSignals | None,
) -> int:
    """Hallucination score of a non-confident segment (≥ ``DROP_SCORE`` → dropped). Fills ``ev.reasons``."""
    points = 0
    reasons: list[str] = []

    def add(n: int, why: str) -> None:
        nonlocal points
        points += n
        reasons.append(why)

    mwp = ev.mean_word_prob
    if mwp < 0.45:
        add(2, "very_low_word_prob")
    elif mwp < 0.6:
        add(1, "low_word_prob")
    if ev.temperature >= 0.6:
        add(1, "temperature_fallback")
    if ev.avg_logprob is not None and ev.avg_logprob < -0.9:
        add(1, "low_logprob")
    if is_contextual_phrase(ev.norm):
        add(2, "known_phrase")
    cov = silence_coverage(ev.speech_start, ev.speech_end, silences) if silences else 0.0
    if cov >= 0.5:
        add(2, "mostly_silent")
    low, steady = _audio_evidence(ev, audio)
    if low:
        add(1, "low_energy")
    isolated = not _near(ev, confident, CONTEXT_WINDOW_S)
    if isolated:
        add(1, "isolated")
        if steady:
            add(1, "music_like")
    others_words = sum(o.n_words for o in confident if o.index != ev.index)
    if duration > 0 and others_words / (duration / 60.0) < SPARSE_CONFIDENT_WPM:
        add(1, "speechless_file")
    if _near(ev, confident, SUPPORT_GAP_S):
        add(-1, "supported_by_neighbour")
    ev.score, ev.reasons = points, reasons
    return points


@dataclass
class FilterResult:
    kept: list[int]  # indices (into the input list) of segments to keep, in input order
    dropped: dict[str, int]  # reason → count
    details: list[dict[str, Any]]  # one entry per dropped segment (for logs)


def filter_segments(
    segments: list[tuple[dict[str, Any], float, float]],
    *,
    language: str | None,
    duration: float,
    audio: AudioSignals | None = None,
    silences: list[SilenceInterval] | None = None,
) -> FilterResult:
    """Decide which raw Whisper segments are real speech.

    ``segments`` are ``(raw_segment, start, end)`` with times already clamped to ``[0, duration]``.
    """
    sil = sorted(silences if silences is not None else (audio.silences if audio else []), key=lambda s: s.start)
    evs = [segment_evidence(i, seg, a, b) for i, (seg, a, b) in enumerate(segments)]
    dropped: dict[str, int] = {}
    details: list[dict[str, Any]] = []
    alive: list[SegmentEvidence] = []

    def drop(ev: SegmentEvidence, reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1
        details.append({"t": round(ev.start, 2), "text": ev.text[:60], "reason": reason,
                        "mwp": round(ev.mean_word_prob, 2), "temp": ev.temperature, "evidence": ev.reasons})

    for ev in evs:
        reason = _hard_reason(ev, sil)
        if reason:
            drop(ev, reason)
        else:
            ev.confident = _is_confident(ev)
            alive.append(ev)

    confident = [ev for ev in alive if ev.confident]
    expected = _expected_scripts(language, confident)
    survivors: list[SegmentEvidence] = []
    for ev in alive:
        n_letters = sum(ev.scripts.values())
        in_script = sum(v for k, v in ev.scripts.items() if k in expected)
        if expected and not ev.confident and n_letters and in_script / n_letters < 0.5:
            drop(ev, "script_mismatch")
            continue
        survivors.append(ev)

    # A known outro phrase without confident speech around it needs very strong decoding evidence to be trusted.
    for ev in survivors:
        if ev.confident and is_contextual_phrase(ev.norm) and not _near(ev, confident, CONTEXT_WINDOW_S):
            strict = (ev.mean_word_prob >= STRICT_WORD_PROB and ev.temperature == 0.0
                      and (ev.avg_logprob is None or ev.avg_logprob >= -0.5))
            ev.confident = strict
    confident = [ev for ev in survivors if ev.confident]

    kept: list[int] = []
    for ev in survivors:
        if not ev.confident:
            score = score_segment(ev, confident=confident, duration=duration, silences=sil, audio=audio)
            if score >= DROP_SCORE:
                drop(ev, "known_hallucination" if "known_phrase" in ev.reasons else "low_confidence")
                continue
        kept.append(ev.index)
    return FilterResult(kept=kept, dropped=dropped, details=details)


__all__ = [
    "DROP_SCORE",
    "FilterResult",
    "SegmentEvidence",
    "filter_segments",
    "has_internal_loop",
    "is_contextual_phrase",
    "is_credit_line",
    "letter_scripts",
    "normalize_text",
    "score_segment",
    "segment_evidence",
    "speech_text",
]
