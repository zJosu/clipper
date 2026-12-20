"""Semantic content analysis: find the best standalone short-form moments of a long video.

Two complementary sources of candidates (ARCHITECTURE §6):

1. **LLM moments** (``origin=AI``). The video is split into windows (~240 s, 30 s overlap; one window for short
   videos). Each window is rendered as a *unified timeline* text::

       [S12 03:21.4–03:27.9] transcript segment text
       [CUT 03:30.2]                         scene cut (context only)
       [LOUD 03:41]                          loudness peak (context only)
       [MOTION high 03:40–03:52]             high on-screen motion span (context only)
       [V7 03:40] keyframe caption           vision caption (referenceable)

   The LLM must answer with moments that reference **ids** (``S12``/``V7``) instead of free timestamps, so times
   can never be hallucinated: refs are mapped back to measured times and unknown refs are discarded.

2. **Signal candidates** (``origin=SIGNALS``). Always computed so visual-only material is covered, and the only
   source when no LLM is available (``selection_mode="signals_only"``). See :func:`signal_candidates`.
"""

from __future__ import annotations

import bisect
import logging
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

import numpy as np

from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.logging_setup import ctx
from app.schemas.analysis import (
    AnalysisResult,
    AudienceSignals,
    AudioSignals,
    ClipCandidate,
    KeyframeCaption,
    SceneList,
    Segment,
    Transcript,
    VisionCaptions,
    VisualSignals,
)
from app.schemas.common import ClipOrigin
from app.schemas.settings import CONTENT_TYPES, GenerationSettings
from app.services import audience as audience_svc
from app.services.llm import LLMClient

log = logging.getLogger(__name__)

WINDOW_S = 240.0
OVERLAP_S = 30.0
SINGLE_WINDOW_MAX_S = 300.0  # videos up to 5 min are analysed in one request
TITLE_MAX = 70
VISION_HALF_SPAN_S = 4.0  # V ref without scene data → caption time ± 4 s

CATEGORIES: list[str] = [
    "news",
    "reveal",
    "curiosity",
    "surprising",
    "explanation",
    "controversial",
    "qa",
    "comparison",
    "theory",
    "emotional",
    "visual",
    "gameplay",
    "funny",
    "other",
]

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "ca": "Catalan",
    "eu": "Basque",
    "gl": "Galician",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "ru": "Russian",
    "pl": "Polish",
    "tr": "Turkish",
    "ar": "Arabic",
    "hi": "Hindi",
    "sv": "Swedish",
    "uk": "Ukrainian",
}

_REF_RE = re.compile(r"([SV])\s*-?\s*(\d+)", re.IGNORECASE)


# --------------------------------------------------------------------------- formatting helpers
def fmt_ts(t: float, decimals: int = 1) -> str:
    """``201.43`` → ``03:21.4`` (``1:03:21.4`` past one hour). ``decimals=0`` → ``03:21``."""
    t = max(0.0, t)
    if decimals:
        scale = 10**decimals
        t = math.floor(t * scale + 0.5) / scale
    else:
        t = float(math.floor(t + 0.5))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    sec = f"{s:0{3 + decimals}.{decimals}f}" if decimals else f"{int(s):02d}"
    return f"{int(h)}:{int(m):02d}:{sec}" if h >= 1 else f"{int(m):02d}:{sec}"


def language_name(code: str | None) -> str | None:
    if not code:
        return None
    base = code.lower().split("-")[0].split("_")[0]
    return LANGUAGE_NAMES.get(base, code)


@dataclass(frozen=True)
class SignalTexts:
    """Localized wording of signal-based candidates ("<label> <at> mm:ss")."""

    labels: dict[str, str]
    at: str
    on_screen: str
    no_semantics: str  # ``{span}`` = "mm:ss–mm:ss"


SIGNAL_TEXTS: dict[str, SignalTexts] = {
    "en": SignalTexts(
        {"motion": "High-action scene", "cuts": "Fast-paced sequence", "loud": "Loud, intense moment",
         "faces": "Face-focused scene", "appeal": "Visually rich scene"},
        "at", "On screen", "{span} chosen from measured audio/visual activity (no semantic analysis of this part).",
    ),
    "es": SignalTexts(
        {"motion": "Escena de mucha acción", "cuts": "Secuencia de ritmo rápido", "loud": "Momento intenso",
         "faces": "Escena centrada en rostros", "appeal": "Escena visualmente rica"},
        "en el", "En pantalla",
        "{span} elegido por la actividad de audio/vídeo medida (sin análisis semántico de esta parte).",
    ),
    "fr": SignalTexts(
        {"motion": "Scène d'action", "cuts": "Séquence au rythme rapide", "loud": "Moment intense",
         "faces": "Scène centrée sur les visages", "appeal": "Scène visuellement riche"},
        "à", "À l'écran",
        "{span} choisi selon l'activité audio/vidéo mesurée (pas d'analyse sémantique de cette partie).",
    ),
    "de": SignalTexts(
        {"motion": "Actionreiche Szene", "cuts": "Schnelle Sequenz", "loud": "Lauter, intensiver Moment",
         "faces": "Szene mit Gesichtern", "appeal": "Visuell reiche Szene"},
        "bei", "Im Bild",
        "{span} anhand gemessener Audio-/Videoaktivität gewählt (keine semantische Analyse dieses Teils).",
    ),
    "it": SignalTexts(
        {"motion": "Scena d'azione", "cuts": "Sequenza dal ritmo veloce", "loud": "Momento intenso",
         "faces": "Scena incentrata sui volti", "appeal": "Scena visivamente ricca"},
        "a", "Sullo schermo",
        "{span} scelto in base all'attività audio/video misurata (nessuna analisi semantica di questa parte).",
    ),
    "pt": SignalTexts(
        {"motion": "Cena de muita ação", "cuts": "Sequência de ritmo rápido", "loud": "Momento intenso",
         "faces": "Cena centrada em rostos", "appeal": "Cena visualmente rica"},
        "em", "Na tela",
        "{span} escolhido pela atividade de áudio/vídeo medida (sem análise semântica desta parte).",
    ),
}
# " <at> mm:ss" suffix of a signal title in any supported language (kept in sync when the start is snapped)
SIGNAL_TITLE_TIME_RE = re.compile(
    r"( (?:" + "|".join(sorted({re.escape(t.at) for t in SIGNAL_TEXTS.values()}, key=len, reverse=True))
    + r") )\d{1,2}(?::\d{2}){1,2}$"
)


def signal_texts(language: str | None) -> SignalTexts:
    base = (language or "en").lower().split("-")[0].split("_")[0]
    return SIGNAL_TEXTS.get(base, SIGNAL_TEXTS["en"])


def clamp_title(title: str, limit: int = TITLE_MAX) -> str:
    title = " ".join(title.split()).strip().strip('"').strip()
    if len(title) <= limit:
        return title
    cut = title[:limit]
    if " " in cut[limit // 2 :]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-–—")


# --------------------------------------------------------------------------- per-second signal helpers
def _per_second_visual(visual: VisualSignals | None, n: int, attr: str) -> np.ndarray | None:
    if visual is None or not visual.samples or n <= 0:
        return None
    sums = np.zeros(n, dtype=np.float64)
    counts = np.zeros(n, dtype=np.float64)
    for s in visual.samples:
        i = int(s.t)
        if 0 <= i < n:
            v = float(min(s.faces, 2)) / 2.0 if attr == "faces" else float(getattr(s, attr))
            sums[i] += v
            counts[i] += 1
    if not counts.any():
        return None
    out = np.full(n, np.nan)
    np.divide(sums, counts, out=out, where=counts > 0)
    return _fill_nan(out)


def _fill_nan(arr: np.ndarray) -> np.ndarray:
    """Linear interpolation over seconds without samples (e.g. proxy sampled < 1 Hz)."""
    mask = np.isnan(arr)
    if not mask.any():
        return arr
    idx = np.arange(arr.size)
    good = ~mask
    if not good.any():
        return np.zeros_like(arr)
    arr = arr.copy()
    arr[mask] = np.interp(idx[mask], idx[good], arr[good])
    return arr


def _per_second_loudness(audio: AudioSignals | None, n: int) -> np.ndarray | None:
    """Mean RMS dB per second, normalised to 0-1 between the 10th and 98th percentile of the whole video."""
    if audio is None or not audio.rms_db or audio.sample_rate <= 0 or n <= 0:
        return None
    env = np.asarray(audio.rms_db, dtype=np.float64)
    env = np.where(np.isfinite(env), env, np.nan)
    if np.all(np.isnan(env)):
        return None
    env = np.where(np.isnan(env), np.nanmin(env), env)
    t = np.arange(env.size) / audio.sample_rate
    idx = np.clip(t.astype(int), 0, n - 1)
    sums = np.bincount(idx, weights=env, minlength=n)[:n]
    counts = np.bincount(idx, minlength=n)[:n].astype(np.float64)
    out = np.full(n, np.nan)
    np.divide(sums, counts, out=out, where=counts > 0)
    out = _fill_nan(out)
    lo, hi = np.percentile(out, 10), np.percentile(out, 98)
    if hi - lo < 1e-6:
        return np.zeros(n)
    return np.clip((out - lo) / (hi - lo), 0.0, 1.0)


def _robust_norm(arr: np.ndarray, pct: float = 95.0) -> np.ndarray:
    ref = float(np.percentile(arr, pct)) if arr.size else 0.0
    if ref <= 1e-9:
        ref = float(arr.max()) if arr.size and arr.max() > 0 else 1.0
    return np.clip(arr / ref, 0.0, 1.0)


def _smooth(arr: np.ndarray, width: int) -> np.ndarray:
    if width <= 1 or arr.size < 2:
        return arr
    width = min(width, arr.size)
    kernel = np.ones(width) / width
    padded = np.pad(arr, (width // 2, width - 1 - width // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


@dataclass
class SignalTimeline:
    """Per-second normalised (0-1) signals over the whole video; ``None`` when not measured."""

    n: int
    motion: np.ndarray | None
    cuts: np.ndarray | None
    loud: np.ndarray | None
    peaks: np.ndarray | None
    appeal: np.ndarray | None
    faces: np.ndarray | None
    raw_motion: np.ndarray | None

    WEIGHTS: ClassVar[dict[str, float]] = {"motion": 0.30, "cuts": 0.15, "loud": 0.20, "peaks": 0.10, "appeal": 0.15, "faces": 0.10}

    def combined(self) -> np.ndarray | None:
        parts: list[tuple[float, np.ndarray]] = []
        for name, w in self.WEIGHTS.items():
            arr = getattr(self, name)
            if arr is not None:
                parts.append((w, arr))
        if not parts:
            return None
        total = sum(w for w, _ in parts)
        return sum(w * a for w, a in parts) / total  # type: ignore[return-value]


def build_signal_timeline(
    scenes: SceneList | None,
    visual: VisualSignals | None,
    audio: AudioSignals | None,
    duration: float,
) -> SignalTimeline:
    n = max(1, math.ceil(duration))
    raw_motion = _per_second_visual(visual, n, "motion")
    motion = _robust_norm(raw_motion) if raw_motion is not None else None
    sharp = _per_second_visual(visual, n, "sharpness")
    color = _per_second_visual(visual, n, "colorfulness")
    appeal = None
    if sharp is not None and color is not None:
        appeal = _robust_norm(0.5 * sharp + 0.5 * color)
    faces = _per_second_visual(visual, n, "faces")

    cuts = None
    if scenes is not None and scenes.scenes:
        hits = np.zeros(n)
        for c in scenes.cut_times:
            i = int(c)
            if 0 <= i < n:
                hits[i] += 1
        # cut density over a 10 s neighbourhood, saturating at 1 cut / 2 s
        cuts = np.clip(_smooth(hits, 10) * 10 / 5.0, 0.0, 1.0)

    loud = _per_second_loudness(audio, n)
    peaks = None
    if audio is not None and audio.peaks:
        hits = np.zeros(n)
        for p in audio.peaks:
            i = int(p)
            if 0 <= i < n:
                hits[i] = 1.0
        peaks = np.clip(_smooth(hits, 5) * 2.5, 0.0, 1.0)
    return SignalTimeline(n, motion, cuts, loud, peaks, appeal, faces, raw_motion)


# --------------------------------------------------------------------------- signal candidates
def signal_candidates(
    scenes: SceneList | None,
    visual: VisualSignals | None,
    audio: AudioSignals | None,
    vision: VisionCaptions | None,
    duration: float,
    settings: GenerationSettings,
    *,
    max_candidates: int | None = None,
    language: str | None = None,
) -> list[ClipCandidate]:
    """Audiovisual candidates without any language understanding.

    Titles (and the fallback description) are written in ``language`` (ISO code; en/es/fr/de/it/pt localized,
    anything else falls back to English).

    Per second we build a combined score ``c(t)`` = weighted mean of the available normalised signals
    (motion 0.30, scene-cut density 0.15, loudness 0.20, loudness peaks 0.10, sharpness+colorfulness 0.15,
    faces 0.10; weights renormalised over the signals that were actually measured). ``c`` is smoothed (5 s),
    local maxima are taken in decreasing order and a window of the target length
    ``L = (min_duration + max_duration) / 2`` is centred on each; overlapping windows are rejected; top-K kept
    (K = clamp(ceil(duration / 60), 3, 20) unless ``max_candidates``).

    Scores (heuristic, 0-100):
      * ``interest   = 15 + 70 · (0.6 · mean(c over window) + 0.4 · max(c over window))``
      * ``hook       = 15 + 70 · mean(c over the first 3 s)``
      * ``standalone = 45 + 25 · [start within 2 s of a scene cut] + 25 · [end within 2 s of a cut]``
        (50 when no scene data): self-contained shots read better out of context.
    """
    if duration <= 0:
        return []
    tl = build_signal_timeline(scenes, visual, audio, duration)
    combined = tl.combined()
    if combined is None:
        return []
    n = tl.n
    smooth = _smooth(combined, 5)
    target = min((settings.min_duration + settings.max_duration) / 2.0, duration)
    k = max_candidates or int(min(20, max(3, math.ceil(duration / 60.0))))

    # local maxima over runs of equal values (plateaus), strongest first; one entry per plateau, centred
    run_start = np.concatenate(([True], np.abs(np.diff(smooth)) > 1e-9))
    starts = np.flatnonzero(run_start)
    ends = np.append(starts[1:], n)  # exclusive
    vals = smooth[starts]
    left = np.concatenate(([-np.inf], vals[:-1]))
    right = np.concatenate((vals[1:], [-np.inf]))
    peak_runs = np.flatnonzero((vals >= left) & (vals >= right))
    peak_runs = peak_runs[np.argsort(-vals[peak_runs], kind="stable")]
    cut_times = scenes.cut_times if scenes else []
    chosen: list[tuple[float, float]] = []
    out: list[ClipCandidate] = []
    for r in peak_runs:
        if len(out) >= k:
            break
        centre = (int(starts[r]) + int(ends[r])) / 2.0
        start = max(0.0, centre - target / 2.0)
        end = min(duration, start + target)
        start = max(0.0, end - target)
        if any(start < ce and end > cs for cs, ce in chosen):
            continue
        chosen.append((start, end))
        a, b = int(start), max(int(start) + 1, math.ceil(end))
        seg = combined[a:b]
        mean_c = float(seg.mean()) if seg.size else 0.0
        max_c = float(seg.max()) if seg.size else 0.0
        first = combined[a : min(b, a + 3)]
        hook_c = float(first.mean()) if first.size else 0.0
        if scenes is not None and scenes.scenes:
            s_al = any(abs(c - start) <= 2.0 for c in cut_times) or start <= 0.5
            e_al = any(abs(c - end) <= 2.0 for c in cut_times) or end >= duration - 0.5
            standalone = 45.0 + 25.0 * s_al + 25.0 * e_al
        else:
            standalone = 50.0
        out.append(
            _describe_signal_candidate(
                start=start,
                end=end,
                tl=tl,
                a=a,
                b=b,
                vision=vision,
                cut_times=cut_times,
                audio=audio,
                interest=15.0 + 70.0 * (0.6 * mean_c + 0.4 * max_c),
                hook=15.0 + 70.0 * hook_c,
                standalone=standalone,
                language=language,
            )
        )
    out.sort(key=lambda c: c.start)
    return out


def _describe_signal_candidate(
    *,
    start: float,
    end: float,
    tl: SignalTimeline,
    a: int,
    b: int,
    vision: VisionCaptions | None,
    cut_times: list[float],
    audio: AudioSignals | None,
    interest: float,
    hook: float,
    standalone: float,
    language: str | None = None,
) -> ClipCandidate:
    def mean_of(arr: np.ndarray | None) -> float | None:
        if arr is None:
            return None
        seg = arr[a:b]
        return float(seg.mean()) if seg.size else None

    levels = {
        "motion": mean_of(tl.motion),
        "cuts": mean_of(tl.cuts),
        "loud": mean_of(tl.loud),
        "faces": mean_of(tl.faces),
        "appeal": mean_of(tl.appeal),
    }
    # dominant signal = the one exceeding its whole-video average the most (constant signals never win)
    lift: dict[str, float] = {}
    for name, level in levels.items():
        arr = getattr(tl, name)
        if level is not None and arr is not None and arr.size:
            lift[name] = level - float(arr.mean())
    dominant = max(lift, key=lambda k: lift[k]) if lift else "motion"
    texts = signal_texts(language)
    title = clamp_title(f"{texts.labels[dominant]} {texts.at} {fmt_ts(start, 0)}")

    caps = [c for c in (vision.captions if vision else []) if start <= c.t <= end]
    if caps:
        description = f"{texts.on_screen}: " + "; ".join(c.caption.strip().rstrip(".") for c in caps[:4]) + "."
    else:
        description = texts.no_semantics.format(span=f"{fmt_ts(start, 0)}–{fmt_ts(end, 0)}")

    facts: list[str] = []
    dur_min = max(1e-6, (end - start) / 60.0)
    if levels["motion"] is not None:
        facts.append(f"motion {levels['motion']:.2f}")
    n_cuts = sum(1 for c in cut_times if start < c < end)
    if levels["cuts"] is not None:
        facts.append(f"{n_cuts / dur_min:.1f} scene cuts/min")
    if audio is not None:
        n_peaks = sum(1 for p in audio.peaks if start <= p <= end)
        facts.append(f"{n_peaks} loudness peaks")
    if levels["loud"] is not None:
        facts.append(f"relative loudness {levels['loud']:.2f}")
    if levels["faces"] is not None:
        facts.append(f"faces {levels['faces']:.2f}")
    if levels["appeal"] is not None:
        facts.append(f"sharpness/colour {levels['appeal']:.2f}")
    rationale = "Selected from measured signals (normalised 0-1 vs. the whole video): " + ", ".join(facts) + "."

    return ClipCandidate(
        start=round(start, 3),
        end=round(end, 3),
        title=title,
        description=description,
        rationale=rationale,
        category="visual",
        interest=_clamp100(interest),
        hook=_clamp100(hook),
        standalone=_clamp100(standalone),
        instruction_match=None,
        hook_line=caps[0].caption.strip() if caps else None,
        origin=ClipOrigin.SIGNALS,
        segment_ids=[],
    )


def _clamp100(v: float) -> float:
    if not math.isfinite(v):
        return 0.0
    return round(max(0.0, min(100.0, v)), 1)


# --------------------------------------------------------------------------- timeline
def plan_windows(
    duration: float, window_s: float = WINDOW_S, overlap_s: float = OVERLAP_S
) -> list[tuple[float, float]]:
    """Overlapping analysis windows covering ``[0, duration]``; a single window for short videos."""
    if duration <= max(window_s, SINGLE_WINDOW_MAX_S):
        return [(0.0, max(0.0, duration))]
    step = window_s - overlap_s
    wins: list[tuple[float, float]] = []
    s = 0.0
    while True:
        e = s + window_s
        if e >= duration - overlap_s:
            # last window: absorb a short tail instead of creating a tiny window
            if wins and duration - s < window_s * 0.5:
                ps, _ = wins.pop()
                wins.append((ps, duration))
            else:
                wins.append((s, duration))
            break
        wins.append((s, e))
        s += step
    return wins


def motion_spans(
    tl: SignalTimeline, min_len: float = 2.0, max_gap: float = 1.0
) -> list[tuple[float, float, float]]:
    """High-motion spans (start, end, mean raw motion): seconds above max(p85, 0.6·p99) of the video."""
    if tl.raw_motion is None or tl.raw_motion.size < 3:
        return []
    m = tl.raw_motion
    thr = max(float(np.percentile(m, 85)), 0.6 * float(np.percentile(m, 99)), 1e-6)
    spans: list[list[float]] = []
    for i, v in enumerate(m):
        if v >= thr:
            if spans and i - spans[-1][1] <= max_gap:
                spans[-1][1] = i + 1
            else:
                spans.append([float(i), float(i + 1)])
    return [(s, e, float(m[int(s) : int(e)].mean())) for s, e in spans if e - s >= min_len]


@dataclass
class RefIndex:
    """Lookup tables from timeline ids to measured times."""

    segments: dict[int, Segment]
    captions: dict[int, KeyframeCaption]
    scene_starts: list[float]
    scene_ends: list[float]
    duration: float

    @classmethod
    def build(
        cls,
        transcript: Transcript | None,
        vision: VisionCaptions | None,
        scenes: SceneList | None,
        duration: float,
    ) -> RefIndex:
        segs: dict[int, Segment] = {}
        if transcript:
            spoken = [s for s in transcript.segments if s.text.strip()]
            ids = [s.id for s in spoken]
            unique = len(set(ids)) == len(ids)
            for i, s in enumerate(spoken):
                segs[s.id if unique else i] = s if unique else s.model_copy(update={"id": i})
        caps = {c.id: c for c in (vision.captions if vision else []) if c.caption.strip()}
        sc = sorted(scenes.scenes, key=lambda s: s.start) if scenes else []
        return cls(segs, caps, [s.start for s in sc], [s.end for s in sc], duration)

    def resolve(self, ref: Any) -> tuple[float, float, list[int]] | None:
        """Map ``S12`` → segment span, ``V7`` → containing scene (or caption ± 4 s). ``None`` if unknown."""
        if not isinstance(ref, str):
            return None
        m = _REF_RE.search(ref)
        if not m:
            return None
        kind, num = m.group(1).upper(), int(m.group(2))
        if kind == "S":
            seg = self.segments.get(num)
            return (seg.start, seg.end, [seg.id]) if seg else None
        cap = self.captions.get(num)
        if cap is None:
            return None
        if self.scene_starts:
            i = bisect.bisect_right(self.scene_starts, cap.t) - 1
            if i >= 0 and self.scene_starts[i] <= cap.t <= self.scene_ends[i] + 1e-6:
                return (self.scene_starts[i], self.scene_ends[i], [])
        return (max(0.0, cap.t - VISION_HALF_SPAN_S), min(self.duration, cap.t + VISION_HALF_SPAN_S), [])

    def segment_ids_between(self, start: float, end: float) -> list[int]:
        return [sid for sid, s in self.segments.items() if s.end > start and s.start < end]


def build_window_timeline(
    w_start: float,
    w_end: float,
    *,
    refs: RefIndex,
    scenes: SceneList | None,
    audio: AudioSignals | None,
    spans: list[tuple[float, float, float]],
    max_cuts: int = 150,
    max_peaks: int = 25,
    max_spans: int = 15,
) -> tuple[list[str], int]:
    """Timeline lines for one window, sorted by time. Returns (lines, number of referenceable lines)."""
    items: list[tuple[float, int, str]] = []
    n_ref = 0
    for sid, seg in refs.segments.items():
        if seg.end > w_start and seg.start < w_end:
            items.append((seg.start, 0, f"[S{sid} {fmt_ts(seg.start)}–{fmt_ts(seg.end)}] {seg.text.strip()}"))
            n_ref += 1
    for cid, cap in refs.captions.items():
        if w_start <= cap.t < w_end:
            items.append((cap.t, 1, f"[V{cid} {fmt_ts(cap.t, 0)}] {' '.join(cap.caption.split())}"))
            n_ref += 1
    if scenes is not None:
        cuts = [c for c in scenes.cut_times if w_start <= c < w_end]
        if len(cuts) > max_cuts:  # keep an even subsample so the density stays visible
            step = len(cuts) / max_cuts
            cuts = [cuts[int(i * step)] for i in range(max_cuts)]
        items.extend((c, 2, f"[CUT {fmt_ts(c)}]") for c in cuts)
    if audio is not None and audio.peaks:
        peaks = [p for p in audio.peaks if w_start <= p < w_end]
        if len(peaks) > max_peaks and audio.rms_db and audio.sample_rate > 0:

            def level(p: float) -> float:
                i = min(len(audio.rms_db) - 1, max(0, int(p * audio.sample_rate)))
                return audio.rms_db[i]

            peaks = sorted(sorted(peaks, key=level, reverse=True)[:max_peaks])
        items.extend((p, 3, f"[LOUD {fmt_ts(p, 0)}]") for p in peaks[:max_peaks])
    win_spans = [s for s in spans if s[1] > w_start and s[0] < w_end]
    win_spans = sorted(sorted(win_spans, key=lambda s: -s[2])[:max_spans])
    items.extend((s, 4, f"[MOTION high {fmt_ts(s, 0)}–{fmt_ts(e, 0)}]") for s, e, _ in win_spans)
    items.sort(key=lambda x: (x[0], x[1]))
    return [line for _, _, line in items], n_ref


# --------------------------------------------------------------------------- prompt
SPARSE_SPEECH_WPM = 10.0  # below this many transcribed words per minute the video is treated as visual


def moments_schema(min_moments: int = 0) -> dict[str, Any]:
    """JSON schema of the LLM answer. ``min_moments=1`` (no user instructions) makes the constrained decoder
    return at least one moment: without it the model sometimes answers ``[]`` for calm / visual-only parts."""
    score = {"type": "integer", "minimum": 0, "maximum": 100}
    moments: dict[str, Any] = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "start_ref": {"type": "string"},
                "end_ref": {"type": "string"},
                "category": {"type": "string", "enum": CATEGORIES},
                "title": {"type": "string"},
                "hook_line": {"type": "string"},
                "description": {"type": "string"},
                "rationale": {"type": "string"},
                "standalone": score,
                "hook": score,
                "interest": score,
                "instruction_match": score,
            },
            "required": [
                "start_ref",
                "end_ref",
                "category",
                "title",
                "hook_line",
                "description",
                "rationale",
                "standalone",
                "hook",
                "interest",
                "instruction_match",
            ],
        },
    }
    if min_moments > 0:
        moments["minItems"] = min_moments
    return {"type": "object", "properties": {"moments": moments}, "required": ["moments"]}


SYSTEM_PROMPT = """\
You are a senior short-form video editor. You read the timestamped timeline of a long video and pick the \
moments that will work best as standalone vertical Shorts / TikToks / Reels. You understand the content: \
you never cut fixed-size chunks.

TIMELINE FORMAT
[S12 03:21.4–03:27.9] text   transcript segment with id S12 (start–end as mm:ss.d)
[V7 03:40] caption           what is visible on screen at that moment, id V7
[CUT 03:30.2]                scene cut                 (context only, no id)
[LOUD 03:41]                 loudness peak             (context only, no id)
[MOTION high 03:40–03:52]    strong on-screen motion   (context only, no id)

WHAT TO LOOK FOR
news and announcements, reveals and discoveries, curiosities, surprising moments, interesting explanations, \
controversial claims, questions and answers, comparisons, theories, high emotion, visually spectacular scenes.

EVERY MOMENT MUST
- be understandable on its own by someone who has not seen the rest of the video;
- start where a sentence or idea starts and end where it is complete (never cut a sentence);
- be distinct from the other moments you return (no repeats of the same idea).

AVOID
intros and greetings, outros, "subscribe / like" calls, sponsor reads, self-promotion, housekeeping, filler, \
small talk, cut-off sentences.

USER INSTRUCTIONS
When the user gives instructions they are the PRIORITY criteria and they can exclude content: never return a \
moment that contradicts them, even if it is otherwise interesting. instruction_match (0-100) measures how well \
the moment satisfies them (100 = fully, 50 = partially/unclear, 0 = contradicts). If there are no \
instructions, set instruction_match to 100.

REFERENCES
start_ref is the id of the first line of the moment and end_ref the id of the last line (S.. or V..). Use ONLY \
ids that appear in the timeline. Never write timestamps in refs.

SCORES (integers 0-100; be critical and use the whole range: 90+ only for exceptional moments)
standalone: understandable without context.  hook: how strongly the first 3 seconds grab attention.  \
interest: value / surprise / emotion for viewers interested in this topic.

TEXT
title: at most 70 characters, catchy but honest: never promise what the clip does not deliver.
hook_line: the opening sentence of the moment copied from the transcript (or a short description of the \
opening image for visual moments).
description: 1-2 sentences on what happens.  rationale: why it works as a Short.
If the user instructions exclude everything in this part, return {"moments": []}."""


def _content_type_labels(types: list[str]) -> list[str]:
    labels = dict(CONTENT_TYPES)
    return [labels.get(t, t) for t in types]


def build_user_prompt(
    *,
    lines: list[str],
    part: int,
    parts: int,
    w_start: float,
    w_end: float,
    duration: float,
    instructions: str,
    settings: GenerationSettings,
    out_language: str | None,
    max_moments: int,
    visual_only: bool,
    audience_lines: Sequence[str] = (),
) -> str:
    out: list[str] = [f"VIDEO: total duration {fmt_ts(duration, 0)}."]
    if parts > 1:
        out.append(
            f"This is part {part} of {parts} ({fmt_ts(w_start, 0)}–{fmt_ts(w_end, 0)}). "
            "Only use ids that appear in this part."
        )
    if visual_only:
        out.append(
            "There is little or no dialogue: judge the moments from the on-screen descriptions (V lines) and "
            "the cut/loudness/motion context. Good visual moments are story beats, character actions and "
            "reactions, gags, chases, fights, transformations and visual surprises; a moment may start and end "
            "on V lines and span several of them."
        )
    out.append(
        f"Target clip length: {settings.min_duration:.0f}-{settings.max_duration:.0f} seconds "
        "(choose start/end refs that span roughly that long)."
    )
    if settings.content_types:
        out.append("Preferred content types: " + ", ".join(_content_type_labels(settings.content_types)) + ".")
    lang = out_language or "the same language as the transcript"
    out.append(f"Write title, hook_line, description and rationale in {lang}.")
    out.append(f"Return at most {max_moments} moments, best first.")
    instr = instructions.strip()
    if instr:
        out.append(
            "\nUSER INSTRUCTIONS (PRIORITY - follow strictly; they may exclude content):\n"
            f'"""\n{instr}\n"""'
        )
    else:
        out.append("\nUSER INSTRUCTIONS: none. Return the best moments available in this part (at least one), "
                   "and use the scores to say honestly how strong they are.")
    if audience_lines:
        out.append("")
        out.extend(audience_lines)
    out.append("\nTIMELINE:")
    out.extend(lines)
    if instr:
        out.append(f'\nRemember the user\'s instructions: "{instr}"')
    return "\n".join(out)


# --------------------------------------------------------------------------- moment parsing
def _num(v: Any, default: float = 50.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return _clamp100(f)


def parse_moments(
    data: dict[str, Any], refs: RefIndex, *, has_instructions: bool
) -> tuple[list[ClipCandidate], int]:
    """Convert the LLM JSON into candidates. Returns (candidates, number of moments dropped for bad refs)."""
    moments = data.get("moments")
    if not isinstance(moments, list):
        return [], 0
    out: list[ClipCandidate] = []
    dropped = 0
    for m in moments:
        if not isinstance(m, dict):
            dropped += 1
            continue
        a = refs.resolve(m.get("start_ref"))
        b = refs.resolve(m.get("end_ref"))
        if a is None or b is None:
            dropped += 1
            continue
        start, end = min(a[0], b[0]), max(a[1], b[1])
        if end - start < 0.5:
            dropped += 1
            continue
        title = clamp_title(str(m.get("title") or ""))
        description = " ".join(str(m.get("description") or "").split())
        if not title:
            title = clamp_title(description or str(m.get("hook_line") or ""))
        if not title:
            dropped += 1
            continue
        category = str(m.get("category") or "other").strip().lower()
        if category not in CATEGORIES:
            category = "other"
        hook_line = " ".join(str(m.get("hook_line") or "").split()) or None
        out.append(
            ClipCandidate(
                start=round(start, 3),
                end=round(end, 3),
                title=title,
                description=description or title,
                rationale=" ".join(str(m.get("rationale") or "").split()),
                category=category,
                interest=_num(m.get("interest")),
                hook=_num(m.get("hook")),
                standalone=_num(m.get("standalone")),
                instruction_match=_num(m.get("instruction_match")) if has_instructions else None,
                hook_line=hook_line,
                origin=ClipOrigin.AI,
                segment_ids=refs.segment_ids_between(start, end),
            )
        )
    return out, dropped


def _dedupe_exact(cands: list[ClipCandidate]) -> list[ClipCandidate]:
    """Overlapping windows often return the very same moment twice: keep the higher-interest copy."""
    best: dict[tuple[float, float], ClipCandidate] = {}
    for c in cands:
        key = (round(c.start, 1), round(c.end, 1))
        if key not in best or c.interest > best[key].interest:
            best[key] = c
    return sorted(best.values(), key=lambda c: c.start)


# --------------------------------------------------------------------------- main entry point
async def analyze_content(
    *,
    transcript: Transcript | None,
    scenes: SceneList | None,
    visual: VisualSignals | None,
    audio: AudioSignals | None,
    vision: VisionCaptions | None,
    duration: float,
    instructions: str,
    settings: GenerationSettings,
    llm: LLMClient | None,
    model: str | None,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    audience: AudienceSignals | None = None,
) -> AnalysisResult:
    """Produce clip candidates. ``llm=None`` → ``selection_mode="signals_only"`` (signal candidates only).

    ``audience`` (YouTube chapters + "Most replayed" heatmap, work time) is shown to the LLM per window and raises
    the interest of candidates in stretches viewers replayed more than usual (``services.audience``)."""
    instructions = instructions or ""
    warnings: list[str] = []
    sig = signal_candidates(scenes, visual, audio, vision, duration, settings,
                            language=settings.subtitle_language or (transcript.language if transcript else None))
    sig = audience_svc.boost_candidates(sig, audience)

    if llm is None or not model:
        if instructions.strip():
            warnings.append(
                "The LLM is not in use: your instructions could not be applied. Clips were chosen from "
                "audio/visual signals only."
            )
        progress(1.0, "Selected moments from audio/visual signals")
        return AnalysisResult(
            llm_model=None,
            instructions=instructions,
            selection_mode="signals_only",
            candidates=sig,
            warnings=warnings,
        )

    refs = RefIndex.build(transcript, vision, scenes, duration)
    has_speech = bool(refs.segments)
    # A few isolated lines in a long video (often Whisper hallucinations over music, e.g. "Thank you.") are
    # not dialogue: with captions available, judge such videos visually.
    spoken_words = sum(len(seg.text.split()) for seg in refs.segments.values())
    sparse_speech = spoken_words < SPARSE_SPEECH_WPM * max(duration, 1.0) / 60.0
    visual_mode = not has_speech or (sparse_speech and bool(refs.captions))
    if not refs.segments and not refs.captions:
        warnings.append(
            "No speech and no keyframe descriptions are available, so the content could not be analysed "
            "semantically. Clips were chosen from audio/visual signals only."
        )
        progress(1.0, "Selected moments from audio/visual signals")
        return AnalysisResult(
            llm_model=None,
            instructions=instructions,
            selection_mode="signals_only",
            candidates=sig,
            warnings=warnings,
        )

    await llm.ensure_model(model, token=token)

    has_instr = bool(instructions.strip()) or bool(settings.content_types)
    out_lang = language_name(settings.subtitle_language) or language_name(
        transcript.language if transcript else None
    )
    if not out_lang and not has_speech:
        out_lang = "English"  # visual-only and no language requested: there is no transcript to mirror
    tl = build_signal_timeline(scenes, visual, audio, duration)
    spans = motion_spans(tl)
    # Cloud providers take much longer windows (``analysis_window_s``, 30 min for OpenAI): fewer, faster requests
    # and moments compared across a wider span. The per-window cap grows with the window so long windows are not
    # starved (8 moments per local 4 min window).
    window_s = float(getattr(llm, "analysis_window_s", WINDOW_S) or WINDOW_S)
    windows = plan_windows(duration, window_s=window_s)
    target_total = (
        settings.clip_count if isinstance(settings.clip_count, int) else max(3, round(duration / 90.0))
    )
    per_window_cap = min(24, max(8, round(8 * window_s / WINDOW_S)))
    max_moments = int(min(per_window_cap, max(3, math.ceil(target_total * 2 / len(windows)))))
    schema = moments_schema(0 if has_instr else 1)

    ai: list[ClipCandidate] = []
    dropped_total = 0
    failed_windows = 0
    attempted = 0
    for i, (ws, we) in enumerate(windows):
        if token is not None:
            token.raise_if_cancelled()
        lines, n_ref = build_window_timeline(ws, we, refs=refs, scenes=scenes, audio=audio, spans=spans)
        if n_ref == 0:
            progress((i + 1) / len(windows), f"Analyzed part {i + 1}/{len(windows)}")
            continue
        user = build_user_prompt(
            lines=lines,
            part=i + 1,
            parts=len(windows),
            w_start=ws,
            w_end=we,
            duration=duration,
            instructions=instructions,
            settings=settings,
            out_language=out_lang,
            max_moments=max_moments,
            visual_only=visual_mode,
            audience_lines=audience_svc.prompt_lines(audience, ws, we),
        )
        attempted += 1
        t0 = time.monotonic()
        try:
            data = await llm.chat_json(model, SYSTEM_PROMPT, user, schema, temperature=0.2, token=token)
        except AppError as exc:
            if exc.code != ErrorCode.LLM_BAD_RESPONSE:
                raise
            failed_windows += 1
            log.warning("llm window failed", extra=ctx(window=i + 1, error=exc.message))
            progress((i + 1) / len(windows), f"Analyzed part {i + 1}/{len(windows)}")
            continue
        cands, dropped = parse_moments(data, refs, has_instructions=has_instr)
        dropped_total += dropped
        ai.extend(cands)
        log.info(
            "llm window analysed",
            extra=ctx(
                window=i + 1,
                windows=len(windows),
                start=round(ws, 1),
                end=round(we, 1),
                lines=len(lines),
                moments=len(cands),
                dropped=dropped,
                seconds=round(time.monotonic() - t0, 2),
            ),
        )
        progress((i + 1) / len(windows), f"Analyzed part {i + 1}/{len(windows)}")

    if attempted and failed_windows == attempted:
        raise AppError(
            ErrorCode.LLM_BAD_RESPONSE,
            "The LLM did not return usable moments for any part of the video.",
            recoverable=True,
            details={"model": model, "windows": attempted},
        )
    if failed_windows:
        warnings.append(f"{failed_windows} of {attempted} parts could not be analysed by the LLM.")
    if dropped_total:
        log.info("discarded LLM moments with unknown refs", extra={"ctx": {"dropped": dropped_total}})

    ai = audience_svc.boost_candidates(_dedupe_exact(ai), audience)
    candidates = sorted(ai + sig, key=lambda c: c.start)
    log.info(
        "semantic analysis done",
        extra=ctx(ai_candidates=len(ai), signal_candidates=len(sig), windows=len(windows), model=model),
    )
    return AnalysisResult(
        llm_model=model,
        instructions=instructions,
        selection_mode="ai",
        candidates=candidates,
        warnings=warnings,
    )
