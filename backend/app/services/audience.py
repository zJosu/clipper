"""Audience signals from the video platform: YouTube chapters and the "Most replayed" heatmap.

yt-dlp reports both on the ORIGINAL timeline (``SourceMetadata.chapters`` / ``.heatmap``; the heatmap is ~100
buckets with a 0-1 replay intensity). The analysis works on WORK time (the imported media, which may be only some
parts of the original, ARCHITECTURE §16.3), so everything is mapped through the ``SourceRangeMap`` pieces first;
parts that were not imported disappear.

Used in two places by ``services.semantic``:

* the LLM prompt of each analysis window gets the chapters and the most replayed stretches inside it;
* every candidate (AI or signal) gets an ``interest`` bonus of up to ``MAX_INTEREST_BONUS`` points when viewers
  replayed its stretch more than the video's typical level. Viewers already voted on what is worth watching; the
  content judgement still comes first, so the bonus is moderate.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from app.schemas.analysis import AudienceChapter, AudienceSignals, ClipCandidate, ReplayBucket
from app.schemas.composition import SourceRangeMap
from app.schemas.media import SourceMetadata

HOT_THRESHOLD = 0.5  # buckets at or above this replay intensity are listed in the prompt as "most replayed"
MAX_INTEREST_BONUS = 15.0
MAX_PROMPT_SPOTS = 6
MAX_PROMPT_CHAPTERS = 25


def _fmt(t: float) -> str:
    """``mm:ss`` / ``h:mm:ss``: the clock of the analysis timeline (``semantic.fmt_ts(t, 0)``)."""
    t = max(0.0, t)
    h, rem = divmod(math.floor(t + 0.5), 3600)  # same rounding as semantic.fmt_ts
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _to_work(start: float, end: float, maps: Sequence[SourceRangeMap]) -> list[tuple[float, float]]:
    """Original interval → the work-time intervals it covers (identity without maps)."""
    if end <= start:
        return []
    if not maps:
        return [(start, end)]
    out: list[tuple[float, float]] = []
    for m in maps:
        s, e = max(start, m.orig_start), min(end, m.orig_start + m.duration)
        if e > s:
            out.append((m.work_start + (s - m.orig_start), m.work_start + (e - m.orig_start)))
    return out


def from_metadata(
    meta: SourceMetadata | None, maps: Sequence[SourceRangeMap], duration: float
) -> AudienceSignals | None:
    """Chapters and replay heatmap in work time, or ``None`` when the platform reported neither."""
    if meta is None or (not meta.chapters and not meta.heatmap):
        return None
    chapters: list[AudienceChapter] = []
    for ch in meta.chapters:
        try:
            s, e, title = float(ch.get("start", 0.0)), float(ch.get("end", 0.0)), str(ch.get("title") or "").strip()
        except (TypeError, ValueError):
            continue
        if e <= s and meta.duration:
            e = float(meta.duration)
        for ws, we in _to_work(s, e, maps):
            if ws < duration and title:
                chapters.append(AudienceChapter(start=round(ws, 3), end=round(min(we, duration), 3), title=title[:120]))
    replay: list[ReplayBucket] = []
    for b in meta.heatmap:
        try:
            s, e, v = float(b["start"]), float(b["end"]), float(b["value"])
        except (KeyError, TypeError, ValueError):
            continue
        for ws, we in _to_work(s, e, maps):
            if ws < duration:
                replay.append(ReplayBucket(start=round(ws, 3), end=round(min(we, duration), 3),
                                           value=round(min(max(v, 0.0), 1.0), 4)))
    if not chapters and not replay:
        return None
    return AudienceSignals(chapters=sorted(chapters, key=lambda c: c.start),
                           replay=sorted(replay, key=lambda b: b.start))


def digest(audience: AudienceSignals | None) -> str | None:
    """Short content fingerprint for the analysis cache key."""
    if audience is None:
        return None
    return hashlib.sha256(audience.model_dump_json().encode()).hexdigest()[:16]


def heat(audience: AudienceSignals | None, start: float, end: float) -> float | None:
    """Replay intensity of ``[start, end]``: mean of the overlap-weighted average and the peak (0-1)."""
    if audience is None or not audience.replay or end <= start:
        return None
    total = weighted = peak = 0.0
    for b in audience.replay:
        ov = min(end, b.end) - max(start, b.start)
        if ov > 0:
            total += ov
            weighted += ov * b.value
            peak = max(peak, b.value)
    if total <= 0:
        return None
    return 0.5 * (weighted / total) + 0.5 * peak


def _baseline(audience: AudienceSignals) -> float:
    """Typical replay level of the imported media (median bucket)."""
    values = sorted(b.value for b in audience.replay)
    return values[len(values) // 2] if values else 0.0


def boost_candidates(candidates: list[ClipCandidate], audience: AudienceSignals | None) -> list[ClipCandidate]:
    """Raise ``interest`` of candidates in stretches replayed more than usual (never lowers it)."""
    if audience is None or not audience.replay:
        return candidates
    base = _baseline(audience)
    span = max(1.0 - base, 1e-6)
    out: list[ClipCandidate] = []
    for c in candidates:
        h = heat(audience, c.start, c.end)
        if h is None or h <= base:
            out.append(c)
            continue
        bonus = MAX_INTEREST_BONUS * min(1.0, (h - base) / span)
        out.append(c.model_copy(update={"interest": round(min(100.0, c.interest + bonus), 1)}))
    return out


def hot_spots(audience: AudienceSignals | None, start: float, end: float) -> list[tuple[float, float, float]]:
    """Merged stretches ≥ ``HOT_THRESHOLD`` inside ``[start, end]``: ``(start, end, peak)``, hottest first."""
    if audience is None:
        return []
    spots: list[list[float]] = []
    for b in audience.replay:
        if b.value < HOT_THRESHOLD or b.end <= start or b.start >= end:
            continue
        s, e = max(b.start, start), min(b.end, end)
        if spots and s - spots[-1][1] <= 0.5:
            spots[-1][1] = e
            spots[-1][2] = max(spots[-1][2], b.value)
        else:
            spots.append([s, e, b.value])
    return sorted(((s, e, v) for s, e, v in spots), key=lambda x: -x[2])[:MAX_PROMPT_SPOTS]


def prompt_lines(audience: AudienceSignals | None, start: float, end: float) -> list[str]:
    """Lines for the LLM prompt of the analysis window ``[start, end]`` (empty when there is nothing)."""
    if audience is None:
        return []
    out: list[str] = []
    chapters = [c for c in audience.chapters if c.end > start and c.start < end][:MAX_PROMPT_CHAPTERS]
    if chapters:
        out.append("CHAPTERS (set by the creator): " + "; ".join(f"{_fmt(c.start)} {c.title}" for c in chapters))
    spots = hot_spots(audience, start, end)
    if spots:
        out.append(
            "MOST REPLAYED BY VIEWERS (YouTube, 100 = the most replayed moment of the video): "
            + "; ".join(f"{_fmt(s)}–{_fmt(e)} ({round(v * 100)})" for s, e, v in spots)
            + ". Viewers rewatched these stretches; prefer moments there when their content holds up on its own."
        )
    return out
