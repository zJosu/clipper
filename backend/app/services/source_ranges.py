"""Optional source ranges (ARCHITECTURE §16.7): normalisation of the user's selection and work ↔ original time maps.

Pure functions (no I/O). Times are seconds.

* **original time** – position in the full source video (what the user picked on the storyboard timeline).
* **work time** – position in the imported working media, which is the concatenation of the imported pieces.

A map is a list of ``SourceRangeMap`` pieces, contiguous and ordered in work time. An empty list means "the whole
video was imported" (identity). The importer produces the maps from *measured* piece offsets (keyframe snapping
makes every piece start at, or slightly before, the requested start), so callers must use the maps returned by
``importer.import_*_ranges`` and never the requested ranges to convert times.
"""

from __future__ import annotations

import bisect
import hashlib
import json
from collections.abc import Sequence

from app.core.errors import AppError, ErrorCode
from app.schemas.analysis import SceneList
from app.schemas.composition import SourceRangeMap, TimeRange

MIN_RANGE_S = 5.0  # shortest range accepted (after clamping and merging)
MERGE_GAP_S = 0.5  # ranges closer than this are merged ("touching")
WHOLE_VIDEO_TOLERANCE_S = 0.5  # a selection covering [0, duration] within this tolerance means "whole video"
_EPS = 1e-6

RangeLike = TimeRange | tuple[float, float]


def _pair(r: RangeLike) -> tuple[float, float]:
    if isinstance(r, TimeRange):
        return float(r.start), float(r.end)
    return float(r[0]), float(r[1])


def normalize_ranges(
    ranges: Sequence[RangeLike],
    duration: float | None,
    *,
    min_length: float = MIN_RANGE_S,
    merge_gap: float = MERGE_GAP_S,
) -> list[TimeRange]:
    """Sort, clamp to ``[0, duration]``, merge overlapping/touching ranges and validate the minimum length.

    Returns ``[]`` when nothing was selected or the selection covers the whole video (import everything).
    Raises ``AppError(VALIDATION)`` for a range that starts after the end of the video or that is shorter than
    ``min_length`` seconds once clamped and merged.
    """
    pairs: list[tuple[float, float]] = []
    for r in ranges:
        a, b = _pair(r)
        if not (a == a and b == b) or b <= a:  # NaN or empty
            raise AppError(ErrorCode.VALIDATION, "Each range must end after it starts",
                           details={"range": [a, b]})
        a = max(0.0, a)
        if duration is not None and duration > 0:
            if a >= duration - _EPS:
                raise AppError(ErrorCode.VALIDATION,
                               f"A range starts after the end of the video ({duration:.1f} s)",
                               details={"range": [a, b], "duration": duration})
            b = min(b, float(duration))
        pairs.append((a, b))
    if not pairs:
        return []
    pairs.sort()
    merged: list[list[float]] = [list(pairs[0])]
    for a, b in pairs[1:]:
        last = merged[-1]
        if a <= last[1] + merge_gap:
            last[1] = max(last[1], b)
        else:
            merged.append([a, b])
    for a, b in merged:
        if b - a < min_length - _EPS:
            raise AppError(
                ErrorCode.VALIDATION,
                f"Each selected part must last at least {min_length:g} s",
                details={"range": [round(a, 3), round(b, 3)], "min_length": min_length},
            )
    if (
        duration is not None
        and len(merged) == 1
        and merged[0][0] <= WHOLE_VIDEO_TOLERANCE_S
        and merged[0][1] >= float(duration) - WHOLE_VIDEO_TOLERANCE_S
    ):
        return []
    return [TimeRange(start=round(a, 3), end=round(b, 3)) for a, b in merged]


def selected_duration(ranges: Sequence[RangeLike]) -> float:
    return sum(max(0.0, b - a) for a, b in map(_pair, ranges))


def range_media_key(base_key: str, ranges: Sequence[RangeLike]) -> str:
    """Cache identity of a partial import: ``<base_key>`` when ``ranges`` is empty, otherwise
    ``<base_key>-r<hash of the normalised ranges (ms precision)>``. Callers pass the output of
    :func:`normalize_ranges` so equivalent selections share the cache."""
    if not ranges:
        return base_key
    canon = [[round(a, 3), round(b, 3)] for a, b in map(_pair, ranges)]
    digest = hashlib.sha256(json.dumps(canon, separators=(",", ":")).encode()).hexdigest()[:12]
    return f"{base_key}-r{digest}"


# --------------------------------------------------------------------------- maps
def build_maps(pieces: Sequence[tuple[float, float]]) -> list[SourceRangeMap]:
    """Pieces ``(orig_start, duration)`` in work order → contiguous maps (work_start = Σ previous durations)."""
    out: list[SourceRangeMap] = []
    work = 0.0
    for orig_start, dur in pieces:
        out.append(SourceRangeMap(work_start=round(work, 6), orig_start=round(max(0.0, orig_start), 6),
                                  duration=round(dur, 6)))
        work += dur
    return out


def work_duration(maps: Sequence[SourceRangeMap]) -> float:
    return maps[-1].work_start + maps[-1].duration if maps else 0.0


def piece_index(t: float, maps: Sequence[SourceRangeMap]) -> int:
    """Index of the piece containing work time ``t`` (clamped to the first/last piece). ``-1`` without maps."""
    if not maps:
        return -1
    starts = [m.work_start for m in maps]
    i = bisect.bisect_right(starts, t + _EPS) - 1
    return min(max(i, 0), len(maps) - 1)


def work_to_orig(t: float, maps: Sequence[SourceRangeMap]) -> float:
    """Work time → original video time. Identity without maps; times past the end extrapolate the last piece."""
    if not maps:
        return t
    m = maps[piece_index(t, maps)]
    return m.orig_start + (t - m.work_start)


def orig_to_work(t: float, maps: Sequence[SourceRangeMap]) -> float | None:
    """Original time → work time, or ``None`` when ``t`` was not imported. Identity without maps."""
    if not maps:
        return t
    for m in maps:
        if m.orig_start - _EPS <= t < m.orig_start + m.duration - _EPS:
            return m.work_start + max(0.0, t - m.orig_start)
    last = maps[-1]
    if abs(t - (last.orig_start + last.duration)) <= _EPS:  # exact end of the media
        return last.work_start + last.duration
    return None


def boundary_work_times(maps: Sequence[SourceRangeMap]) -> list[float]:
    """Work times of the hard cuts between pieces (internal boundaries only; ``[]`` for 0 or 1 piece)."""
    return [m.work_start for m in maps[1:]]


def piece_bounds(maps: Sequence[SourceRangeMap]) -> list[tuple[float, float]]:
    """``(work_start, work_end)`` of every piece."""
    return [(m.work_start, m.work_start + m.duration) for m in maps]


def crosses_boundary(start: float, end: float, maps: Sequence[SourceRangeMap], eps: float = 1e-3) -> bool:
    """True when the work-time interval ``[start, end]`` contains a hard cut strictly inside it."""
    return any(start + eps < b < end - eps for b in boundary_work_times(maps))


def clamp_to_piece(start: float, end: float, maps: Sequence[SourceRangeMap]) -> tuple[float, float]:
    """Shrink ``[start, end]`` to the piece that contains ``start`` (so a clip never crosses a hard cut)."""
    if not maps:
        return start, end
    m = maps[piece_index(start, maps)]
    lo, hi = m.work_start, m.work_start + m.duration
    return max(start, lo), min(end, hi)


def split_scenes_at(scenes: SceneList, cuts: Sequence[float]) -> SceneList:
    """Scene list with a hard cut at every work time in ``cuts`` (the joins between imported pieces), whatever the
    scene detector saw there. Returns ``scenes`` unchanged when no scene contains a cut."""
    if not cuts or not scenes.scenes:
        return scenes
    out: list[tuple[float, float]] = []
    for sc in scenes.scenes:
        a = sc.start
        for t in sorted(cuts):
            if a + 1e-3 < t < sc.end - 1e-3:
                out.append((a, t))
                a = t
        out.append((a, sc.end))
    if len(out) == len(scenes.scenes):
        return scenes
    first = scenes.scenes[0]
    return scenes.model_copy(update={"scenes": [first.model_copy(update={"index": i, "start": a, "end": b})
                                                for i, (a, b) in enumerate(out)]})
