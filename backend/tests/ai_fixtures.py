"""Synthetic analysis artifacts shared by the LLM / semantic / selection tests (no media, no models)."""

from __future__ import annotations

import itertools
import math
from typing import Any

from app.schemas.analysis import (
    AudioSignals,
    InterestPoint,
    KeyframeCaption,
    Scene,
    SceneList,
    Segment,
    SilenceInterval,
    Transcript,
    VisionCaptions,
    VisualSample,
    VisualSignals,
    Word,
)

WORD_S = 0.30  # word duration
INTRA_GAP = 0.05  # gap between words of the same sentence
SENTENCE_GAP = 0.6  # pause between sentences (>= 0.3 s → sentence boundary even without punctuation)


def make_transcript(
    sentences: list[str],
    *,
    t0: float = 0.0,
    duration: float | None = None,
    sentence_gap: float = SENTENCE_GAP,
    language: str = "en",
    sentences_per_segment: int = 1,
) -> Transcript:
    """Each sentence's words last 0.30 s separated by 0.05 s; sentences are separated by ``sentence_gap``."""
    t = t0
    segments: list[Segment] = []
    cur_words: list[Word] = []
    cur_text: list[str] = []
    for si, sent in enumerate(sentences):
        for w in sent.split():
            cur_words.append(Word(start=round(t, 3), end=round(t + WORD_S, 3), text=" " + w))
            t += WORD_S + INTRA_GAP
        t += sentence_gap - INTRA_GAP
        cur_text.append(sent)
        if (si + 1) % sentences_per_segment == 0 or si == len(sentences) - 1:
            segments.append(
                Segment(
                    id=len(segments),
                    start=cur_words[0].start,
                    end=cur_words[-1].end,
                    text=" " + " ".join(cur_text),
                    words=cur_words,
                )
            )
            cur_words, cur_text = [], []
    return Transcript(model="test", language=language, duration=duration or t, segments=segments)


def numbered_sentences(n: int, words: int = 12) -> list[str]:
    """Distinct sentences (unique vocabulary per sentence so text-dedupe does not interfere)."""
    out = []
    for i in range(n):
        body = " ".join(f"w{i}x{j}" for j in range(words - 1))
        out.append(f"Sentence{i} {body}.")
    return out


def make_scenes(duration: float, every: float = 10.0, offset: float = 0.0) -> SceneList:
    cuts = [offset + every * k for k in range(1, int((duration - offset) / every) + 1) if offset + every * k < duration]
    bounds = [0.0, *cuts, duration]
    return SceneList(
        threshold=27.0,
        scenes=[Scene(index=i, start=a, end=b) for i, (a, b) in enumerate(itertools.pairwise(bounds))],
    )


def make_visual(
    duration: float,
    *,
    rate: float = 2.0,
    motion: Any = 0.1,
    sharpness: float = 0.6,
    brightness: float = 0.5,
    colorfulness: float = 0.4,
    faces: int = 0,
) -> VisualSignals:
    """``motion`` may be a float or a callable ``t -> float``."""
    samples = []
    n = int(duration * rate)
    for i in range(n):
        t = i / rate
        m = motion(t) if callable(motion) else motion
        samples.append(
            VisualSample(
                t=t,
                motion=m,
                sharpness=sharpness,
                brightness=brightness,
                colorfulness=colorfulness,
                faces=faces,
                interest=InterestPoint(x=0.5, y=0.5),
            )
        )
    return VisualSignals(sample_rate=rate, width=320, height=180, samples=samples)


def make_audio(
    duration: float,
    *,
    rate: float = 10.0,
    level: Any = -30.0,
    peaks: list[float] | None = None,
    silences: list[tuple[float, float]] | None = None,
) -> AudioSignals:
    n = int(duration * rate)
    env = [level(i / rate) if callable(level) else level for i in range(n)]
    finite = [v for v in env if math.isfinite(v)] or [-60.0]
    return AudioSignals(
        sample_rate=rate,
        rms_db=env,
        mean_db=sum(finite) / len(finite),
        peak_db=max(finite),
        silences=[SilenceInterval(start=a, end=b) for a, b in (silences or [])],
        peaks=peaks or [],
    )


def make_vision(captions: list[tuple[int, float, str]]) -> VisionCaptions:
    return VisionCaptions(
        model="test-vlm",
        captions=[KeyframeCaption(id=i, t=t, path=f"/tmp/k{i}.jpg", caption=c) for i, t, c in captions],
    )
