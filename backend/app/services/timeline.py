"""Clip timeline math (ARCHITECTURE §16.2), mirrored by ``frontend/src/lib/timeline.ts``.

A clip is a list of segments of the working media (work/source time) concatenated in list order. Every track
stored with the clip (reframe keyframes, subtitle cues, overlays, zooms) lives in OUTPUT time. When the segments
change, each track is remapped through source time with the algorithm below (shared fixture:
``backend/tests/fixtures/timeline_cases.json``)::

    offsets o_i = Σ_{k<i} (end_k - start_k);  total = Σ d_i
    out→src(t): i = last with o_i ≤ t (t ≥ total → last segment; t < 0 → first); src = start_i + (t - o_i)
    src→out(s): first i (list order) with start_i ≤ s < end_i → o_i + (s - start_i); none → None (dropped)
    interval [a, b]:  a' = src→out(out→src_old(a), new); None → dropped
                      b' = min(a' + (b - a), output end of the new segment containing a')
                      dropped when b' - a' < 0.2 (- 1e-6 float tolerance, before rounding)
    hook overlays (kind="hook") with a == 0 stay anchored at 0: [0, min(b - a, total_new)]
    cues with words: every word is remapped as a point (its start) keeping its duration, clamped to the end of
                     the new segment containing it; unmappable words are dropped; cue = [min start, max end] of the
                     remaining words (text = remaining words joined by spaces when some were dropped, otherwise the
                     cue text is kept). Cues without words are remapped as intervals.
    keyframes: t remapped as a point; unmappable ones dropped; if none remains → one keyframe at t=0 with the
               x, y of the first original keyframe (by t).
    Everything is sorted by start (cue ids renumbered 1..n) and rounded to 1e-3 with JS Math.round semantics
    (floor(v·1000 + 0.5) / 1000).

Comparisons are exact (no epsilon) so that JavaScript, using the same IEEE-754 operations in the same order,
returns bit-identical results.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.errors import AppError, ErrorCode
from app.schemas.analysis import SilenceInterval
from app.schemas.composition import ClipSegment, SourceRangeMap, TextOverlay, ZoomEvent
from app.schemas.editing import CropKeyframe, ReframePlan, SubtitleCue, SubtitleTrack, SubtitleWord

MIN_ITEM_S = 0.2  # remapped intervals shorter than this are dropped (same as ClipSegment's minimum length)
_DROP_EPS = 1e-6
SILENCE_PAD_S = 0.12  # speech kept on each side of a removed silence (same as the legacy keep_segments)
MIN_SEGMENT_S = 0.2  # ClipSegment minimum length


class Span(Protocol):
    @property
    def start(self) -> float: ...

    @property
    def end(self) -> float: ...


SegmentsLike = Sequence[Span] | Sequence[tuple[float, float]]


def r3(v: float) -> float:
    """Round to 1e-3 like JavaScript ``Math.round(v * 1000) / 1000`` (half up, never banker's rounding)."""
    return math.floor(v * 1000 + 0.5) / 1000


def bounds(segments: SegmentsLike) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for s in segments:
        if isinstance(s, tuple):
            out.append((float(s[0]), float(s[1])))
        else:
            out.append((float(s.start), float(s.end)))
    return out


def offsets(segments: SegmentsLike) -> list[float]:
    """Output-time start of each segment (running sum of durations, in list order)."""
    out: list[float] = []
    acc = 0.0
    for a, b in bounds(segments):
        out.append(acc)
        acc += b - a
    return out


def total_duration(segments: SegmentsLike) -> float:
    acc = 0.0
    for a, b in bounds(segments):
        acc += b - a
    return acc


def cut_points(segments: SegmentsLike) -> list[float]:
    """Output time of every cut (start of segments 1..n-1)."""
    return offsets(segments)[1:]


def out_to_src(t: float, segments: SegmentsLike) -> float:
    segs = bounds(segments)
    if not segs:
        raise AppError(ErrorCode.VALIDATION, "A clip needs at least one segment")
    offs = offsets(segs)
    i = 0
    for k, o in enumerate(offs):
        if o <= t:
            i = k
    return segs[i][0] + (t - offs[i])


def locate_src(s: float, segments: SegmentsLike) -> tuple[int, float] | None:
    """(segment index, output time) of source time ``s`` in the first segment containing it."""
    segs = bounds(segments)
    offs = offsets(segs)
    for i, (a, b) in enumerate(segs):
        if a <= s < b:
            return i, offs[i] + (s - a)
    return None


def src_to_out(s: float, segments: SegmentsLike) -> float | None:
    hit = locate_src(s, segments)
    return None if hit is None else hit[1]


def _segment_out_end(i: int, segments: SegmentsLike) -> float:
    segs = bounds(segments)
    return offsets(segs)[i] + (segs[i][1] - segs[i][0])


def remap_point(t: float, old: SegmentsLike, new: SegmentsLike) -> tuple[float, float] | None:
    """(new output time, output end of the new segment containing it) or None when the instant was cut."""
    hit = locate_src(out_to_src(t, old), new)
    if hit is None:
        return None
    i, t2 = hit
    return t2, _segment_out_end(i, new)


def remap_interval(a: float, b: float, old: SegmentsLike, new: SegmentsLike) -> tuple[float, float] | None:
    hit = remap_point(a, old, new)
    if hit is None:
        return None
    a2, seg_end = hit
    b2 = min(a2 + (b - a), seg_end)
    if b2 - a2 < MIN_ITEM_S - _DROP_EPS:
        return None
    return r3(a2), r3(b2)


# --------------------------------------------------------------------------- tracks
def remap_keyframes(keyframes: Sequence[CropKeyframe], old: SegmentsLike,
                    new: SegmentsLike) -> list[CropKeyframe]:
    if not keyframes:
        return []
    out: list[CropKeyframe] = []
    for k in keyframes:
        hit = remap_point(k.t, old, new)
        if hit is not None:
            out.append(CropKeyframe(t=r3(hit[0]), x=k.x, y=k.y))
    if not out:
        first = min(keyframes, key=lambda k: k.t)
        return [CropKeyframe(t=0, x=first.x, y=first.y)]
    out.sort(key=lambda k: k.t)
    return out


def remap_reframe(plan: ReframePlan, old: SegmentsLike, new: SegmentsLike) -> ReframePlan:
    return plan.model_copy(update={"keyframes": remap_keyframes(plan.keyframes, old, new)})


def _remap_cue(cue: SubtitleCue, old: SegmentsLike, new: SegmentsLike) -> SubtitleCue | None:
    if not cue.words:
        iv = remap_interval(cue.start, cue.end, old, new)
        if iv is None:
            return None
        return SubtitleCue(id=cue.id, start=iv[0], end=iv[1], text=cue.text, words=[])
    words: list[SubtitleWord] = []
    for w in cue.words:
        hit = remap_point(w.start, old, new)
        if hit is None:
            continue
        ws, seg_end = hit
        we = min(ws + max(0.0, w.end - w.start), seg_end)
        words.append(SubtitleWord(start=r3(ws), end=r3(we), text=w.text))
    if not words:
        return None
    words.sort(key=lambda w: w.start)
    start = min(w.start for w in words)
    end = max(w.end for w in words)
    if end <= start:
        return None
    text = cue.text if len(words) == len(cue.words) else " ".join(w.text for w in words)
    return SubtitleCue(id=cue.id, start=start, end=end, text=text, words=words)


def remap_cues(cues: Sequence[SubtitleCue], old: SegmentsLike, new: SegmentsLike) -> list[SubtitleCue]:
    out = [c for c in (_remap_cue(c, old, new) for c in cues) if c is not None]
    out.sort(key=lambda c: (c.start, c.end))
    return [c.model_copy(update={"id": i}) for i, c in enumerate(out, start=1)]


def remap_track(track: SubtitleTrack, old: SegmentsLike, new: SegmentsLike) -> SubtitleTrack:
    return track.model_copy(update={"cues": remap_cues(track.cues, old, new)})


def remap_overlays(overlays: Sequence[TextOverlay], old: SegmentsLike,
                   new: SegmentsLike) -> list[TextOverlay]:
    total = total_duration(new)
    out: list[TextOverlay] = []
    for ov in overlays:
        if ov.kind == "hook" and ov.start == 0:
            end = r3(min(ov.end - ov.start, total))
            if end > 0:
                out.append(ov.model_copy(update={"start": 0.0, "end": end}))
            continue
        iv = remap_interval(ov.start, ov.end, old, new)
        if iv is not None:
            out.append(ov.model_copy(update={"start": iv[0], "end": iv[1]}))
    out.sort(key=lambda o: o.start)
    return out


def remap_zooms(zooms: Sequence[ZoomEvent], old: SegmentsLike, new: SegmentsLike) -> list[ZoomEvent]:
    out: list[ZoomEvent] = []
    for z in zooms:
        iv = remap_interval(z.start, z.end, old, new)
        if iv is not None:
            out.append(z.model_copy(update={"start": iv[0], "end": iv[1]}))
    out.sort(key=lambda z: z.start)
    return out


@dataclass(frozen=True)
class Remapped:
    reframe: ReframePlan | None
    track: SubtitleTrack | None
    overlays: list[TextOverlay]
    zooms: list[ZoomEvent]


def remap_all(old_segments: SegmentsLike, new_segments: SegmentsLike, reframe: ReframePlan | None,
              track: SubtitleTrack | None, overlays: Sequence[TextOverlay],
              zooms: Sequence[ZoomEvent]) -> Remapped:
    """Remap every output-time track of a clip from ``old_segments`` to ``new_segments``."""
    if not bounds(new_segments):
        raise AppError(ErrorCode.VALIDATION, "A clip needs at least one segment")
    return Remapped(
        reframe=remap_reframe(reframe, old_segments, new_segments) if reframe is not None else None,
        track=remap_track(track, old_segments, new_segments) if track is not None else None,
        overlays=remap_overlays(overlays, old_segments, new_segments),
        zooms=remap_zooms(zooms, old_segments, new_segments),
    )


# --------------------------------------------------------------------------- segments
def segments_from_silences(clip_start: float, clip_end: float, silences: Sequence[SilenceInterval],
                           min_silence_s: float) -> list[ClipSegment]:
    """Segments (work time) of ``[clip_start, clip_end]`` without the silences ≥ ``min_silence_s``.

    Silences are padded by ``SILENCE_PAD_S`` on each side so speech is never clipped (no padding at the clip
    edges); kept fragments shorter than 0.2 s are dropped. When nothing would be removed (or almost everything
    is silent) the clip stays one segment ``[clip_start, clip_end]``. Replaces the legacy hidden
    ``keep_segments`` filter: the result is visible and editable in the editor."""
    dur = clip_end - clip_start
    if dur < MIN_SEGMENT_S:
        raise AppError(ErrorCode.VALIDATION, f"Invalid clip range {clip_start}–{clip_end}")
    whole = [ClipSegment(id="s1", start=r3(clip_start), end=r3(clip_end))]
    cuts: list[tuple[float, float]] = []
    for s in sorted(silences, key=lambda s: s.start):
        a, b = max(s.start, clip_start) - clip_start, min(s.end, clip_end) - clip_start
        if b - a < min_silence_s:
            continue
        a2 = a + SILENCE_PAD_S if a > 1e-6 else 0.0
        b2 = b - SILENCE_PAD_S if b < dur - 1e-6 else dur
        if b2 - a2 > 0.05:
            cuts.append((a2, b2))
    if not cuts:
        return whole
    keep: list[tuple[float, float]] = []
    t = 0.0
    for a, b in cuts:
        if a - t >= MIN_SEGMENT_S:
            keep.append((t, a))
        t = max(t, b)
    if dur - t >= MIN_SEGMENT_S:
        keep.append((t, dur))
    if not keep or sum(b - a for a, b in keep) < 0.5:
        return whole
    out: list[ClipSegment] = []
    for a, b in keep:
        s0, s1 = r3(clip_start + a), r3(clip_start + b)
        if s1 - s0 >= MIN_SEGMENT_S:
            out.append(ClipSegment(id=f"s{len(out) + 1}", start=s0, end=s1))
    return out or whole


def validate_segments(segments: Sequence[ClipSegment], work_duration: float,
                      tolerance: float = 0.05) -> list[ClipSegment]:
    """Check segments against the working media; returns them with ends clamped to ``work_duration``.

    Raises ``AppError(VALIDATION)`` for an empty list, duplicated ids, segments outside the media or shorter than
    0.2 s (after clamping)."""
    if not segments:
        raise AppError(ErrorCode.VALIDATION, "A clip needs at least one segment")
    if work_duration <= 0:
        raise AppError(ErrorCode.VALIDATION, "Unknown media duration")
    ids = [s.id for s in segments]
    if len(set(ids)) != len(ids):
        raise AppError(ErrorCode.VALIDATION, "Segment ids must be unique")
    out: list[ClipSegment] = []
    for s in segments:
        if s.start < 0 or s.start >= work_duration or s.end > work_duration + tolerance:
            raise AppError(ErrorCode.VALIDATION,
                           f"Segment {s.id} ({s.start:.3f}–{s.end:.3f}) is outside the video "
                           f"(0–{work_duration:.3f})", details={"segment_id": s.id})
        end = min(s.end, work_duration)
        if end - s.start < MIN_SEGMENT_S - _DROP_EPS:
            raise AppError(ErrorCode.VALIDATION, f"Segment {s.id} is shorter than {MIN_SEGMENT_S} s",
                           details={"segment_id": s.id})
        out.append(s if end == s.end else s.model_copy(update={"end": end}))
    return out


# --------------------------------------------------------------------------- work ↔ original time
def work_to_original(t: float, ranges: Sequence[SourceRangeMap]) -> float:
    """Original-video time of work time ``t`` (identity without source ranges)."""
    if not ranges:
        return t
    pieces = sorted(ranges, key=lambda r: r.work_start)
    piece = pieces[0]
    for p in pieces:
        if p.work_start <= t:
            piece = p
    return piece.orig_start + (t - piece.work_start)


def original_ranges(start: float, end: float, ranges: Sequence[SourceRangeMap]) -> list[tuple[float, float]]:
    """Original-video ranges covered by the work range ``[start, end]`` (split at piece boundaries)."""
    if not ranges:
        return [(r3(start), r3(end))]
    out: list[tuple[float, float]] = []
    for p in sorted(ranges, key=lambda r: r.work_start):
        a = max(start, p.work_start)
        b = min(end, p.work_start + p.duration)
        if b - a > 1e-6:
            out.append((r3(p.orig_start + a - p.work_start), r3(p.orig_start + b - p.work_start)))
    return out or [(r3(work_to_original(start, ranges)), r3(work_to_original(end, ranges)))]
