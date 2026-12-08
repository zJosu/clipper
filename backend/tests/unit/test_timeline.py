"""Timeline math (ARCHITECTURE §16.2) + the shared fixture consumed by frontend/src/lib/timeline.ts.

Regenerate the fixture with ``REGEN_TIMELINE=1 uv run pytest tests/unit/test_timeline.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError
from app.schemas.analysis import SilenceInterval
from app.schemas.composition import ClipSegment, SourceRangeMap, TextOverlay, ZoomEvent
from app.schemas.editing import CropKeyframe, ReframePlan, SubtitleCue, SubtitleTrack, SubtitleWord
from app.services import timeline as tl

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "timeline_cases.json"

Segs = list[tuple[float, float]]


# --------------------------------------------------------------------------- fixture generation
def _items(total: float) -> dict[str, list[dict[str, Any]]]:
    """A standard set of output-time items spread over a clip of ``total`` seconds."""
    kfs = [{"t": round(total * f, 3), "x": round(0.2 + 0.6 * f, 3), "y": 0.5} for f in (0.0, 0.25, 0.5, 0.8)]
    cues: list[dict[str, Any]] = []
    t = 0.2
    cid = 1
    while t + 1.0 < total:
        words = [{"start": round(t + 0.35 * k, 3), "end": round(t + 0.35 * k + 0.3, 3), "text": f"w{cid}_{k}"}
                 for k in range(3)]
        cues.append({"id": cid, "start": words[0]["start"], "end": words[-1]["end"],
                     "text": " ".join(w["text"] for w in words), "words": words})
        cid += 1
        t += 1.3
    if total > 3:  # a translated cue (no per-word timing)
        cues.append({"id": cid, "start": round(total / 2 - 0.6, 3), "end": round(total / 2 + 0.6, 3),
                     "text": "translated cue", "words": []})
    overlays = [
        {"id": "hook", "kind": "hook", "start": 0.0, "end": min(3.0, total)},
        {"id": "label", "kind": "text", "start": round(total * 0.4, 3), "end": round(total * 0.4 + 2.0, 3)},
        {"id": "cta", "kind": "cta", "start": round(max(0.0, total - 2.0), 3), "end": round(total, 3)},
    ]
    zooms = [
        {"id": "z1", "start": round(total * 0.2, 3), "end": round(total * 0.2 + 1.5, 3)},
        {"id": "z2", "start": round(total * 0.6, 3), "end": round(total * 0.6 + 0.3, 3)},
    ]
    return {"keyframes": kfs, "cues": cues, "overlays": overlays, "zooms": zooms}


REMAP_SCENARIOS: list[tuple[str, Segs, Segs]] = [
    ("identity", [(10, 20)], [(10, 20)]),
    ("trim_start", [(10, 20)], [(12, 20)]),
    ("trim_end", [(10, 20)], [(10, 15)]),
    ("extend_both_sides", [(10, 20)], [(8, 22)]),
    ("split_same_content", [(10, 20)], [(10, 14), (14, 20)]),
    ("delete_middle", [(10, 20)], [(10, 13), (16, 20)]),
    ("delete_inside_word_cue", [(10, 20)], [(10, 10.9), (11.4, 20)]),
    ("reorder_halves", [(10, 20)], [(15, 20), (10, 15)]),
    ("duplicate_source_range", [(10, 20)], [(10, 15), (12, 17)]),
    ("hook_longer_than_clip", [(10, 20)], [(10, 12)]),
    ("nothing_maps", [(10, 20)], [(30, 40)]),
    ("multi_delete_first", [(10, 13), (16, 20), (30, 34)], [(16, 20), (30, 34)]),
    ("multi_delete_middle", [(10, 13), (16, 20), (30, 34)], [(10, 13), (30, 34)]),
    ("multi_delete_last", [(10, 13), (16, 20), (30, 34)], [(10, 13), (16, 20)]),
    ("multi_reverse_order", [(10, 13), (16, 20), (30, 34)], [(30, 34), (16, 20), (10, 13)]),
    ("multi_merge_to_one", [(10, 13), (16, 20), (30, 34)], [(10, 34)]),
    ("multi_shrink_boundaries", [(10, 13), (16, 20), (30, 34)], [(10.5, 13), (17, 19.5), (30, 33)]),
    ("multi_grow_boundaries", [(10, 13), (16, 20), (30, 34)], [(9, 14), (16, 21), (29.5, 34)]),
    ("multi_swap_first_two", [(10, 13), (16, 20), (30, 34)], [(16, 20), (10, 13), (30, 34)]),
    ("multi_split_middle", [(10, 13), (16, 20), (30, 34)], [(10, 13), (16, 18), (18.2, 20), (30, 34)]),
    ("old_duplicated_ranges", [(10, 15), (12, 17)], [(10, 17)]),
    ("old_duplicated_to_single_copy", [(10, 15), (12, 17)], [(12, 17)]),
    ("old_reordered_to_sorted", [(20, 25), (10, 15)], [(10, 15), (20, 25)]),
    ("silence_removal_like", [(100, 110)], [(100, 101.12), (101.88, 108.62)]),
    ("tiny_segments", [(10, 20)], [(10, 10.3), (12, 12.25), (15, 16)]),
    ("fractional_times", [(3.333, 7.777), (9.111, 12.345)], [(3.5, 7.0), (9.2, 12.3), (4.0, 5.5)]),
    ("shift_later", [(10, 20)], [(11, 21)]),
    ("shift_earlier", [(10, 20)], [(9, 19)]),
]

POINT_SCENARIOS: list[tuple[str, Segs]] = [
    ("single", [(10, 20)]),
    ("two_ordered", [(10, 13), (16, 20)]),
    ("reordered", [(30, 34), (10, 13)]),
    ("duplicated", [(10, 15), (12, 17)]),
    ("fractional", [(3.333, 7.777), (9.111, 12.345), (0.5, 1.25)]),
]

SILENCE_SCENARIOS: list[tuple[str, float, float, list[tuple[float, float]], float]] = [
    ("no_silences", 100, 110, [], 0.6),
    ("two_silences", 100, 110, [(101, 102), (104, 104.3), (108.5, 112), (50, 60)], 0.6),
    ("leading_silence", 0, 10, [(0, 2)], 0.6),
    ("all_silent", 0, 10, [(0, 10)], 0.6),
    ("short_pieces_dropped", 0, 10, [(1, 2), (2.25, 4)], 0.5),
    ("min_silence_filter", 20, 30, [(21, 21.5), (24, 26)], 0.8),
]


def _parse_items(raw: dict[str, list[dict[str, Any]]]) -> tuple[ReframePlan, SubtitleTrack, list[TextOverlay],
                                                                 list[ZoomEvent]]:
    plan = ReframePlan(keyframes=[CropKeyframe(**k) for k in raw["keyframes"]])
    track = SubtitleTrack(cues=[SubtitleCue(id=c["id"], start=c["start"], end=c["end"], text=c["text"],
                                            words=[SubtitleWord(**w) for w in c["words"]]) for c in raw["cues"]])
    overlays = [TextOverlay(id=o["id"], kind=o["kind"], text=o["id"], start=o["start"], end=o["end"])
                for o in raw["overlays"]]
    zooms = [ZoomEvent(id=z["id"], start=z["start"], end=z["end"]) for z in raw["zooms"]]
    return plan, track, overlays, zooms


def _dump_items(plan: ReframePlan, track: SubtitleTrack, overlays: list[TextOverlay],
                zooms: list[ZoomEvent]) -> dict[str, list[dict[str, Any]]]:
    return {
        "keyframes": [{"t": k.t, "x": k.x, "y": k.y} for k in plan.keyframes],
        "cues": [{"id": c.id, "start": c.start, "end": c.end, "text": c.text,
                  "words": [{"start": w.start, "end": w.end, "text": w.text} for w in c.words]}
                 for c in track.cues],
        "overlays": [{"id": o.id, "kind": o.kind, "start": o.start, "end": o.end} for o in overlays],
        "zooms": [{"id": z.id, "start": z.start, "end": z.end} for z in zooms],
    }


def _compute_fixture() -> dict[str, Any]:
    points = []
    for name, segs in POINT_SCENARIOS:
        total = tl.total_duration(segs)
        ts = sorted({0.0, round(total, 3), *[round(o, 3) for o in tl.offsets(segs)],
                     *[round(total * f, 3) for f in (0.1, 0.33, 0.5, 0.77, 0.999)]})
        srcs = sorted({a for a, _ in segs} | {b for _, b in segs} | {round((a + b) / 2, 3) for a, b in segs}
                      | {0.0, 13.5, 14.0, 100.0})
        points.append({
            "name": name, "segments": [list(s) for s in segs], "offsets": tl.offsets(segs), "total": total,
            "out_to_src": [[t, tl.out_to_src(t, segs)] for t in ts],
            "src_to_out": [[s, tl.src_to_out(s, segs)] for s in srcs],
        })
    remaps = []
    for name, old, new in REMAP_SCENARIOS:
        raw = _items(tl.total_duration(old))
        plan, track, overlays, zooms = _parse_items(raw)
        res = tl.remap_all(old, new, plan, track, overlays, zooms)
        assert res.reframe is not None and res.track is not None
        remaps.append({"name": name, "old_segments": [list(s) for s in old], "new_segments": [list(s) for s in new],
                       "input": raw, "expected": _dump_items(res.reframe, res.track, res.overlays, res.zooms)})
    silences = []
    for name, a, b, sil, min_s in SILENCE_SCENARIOS:
        segs = tl.segments_from_silences(a, b, [SilenceInterval(start=x, end=y) for x, y in sil], min_s)
        silences.append({"name": name, "clip_start": a, "clip_end": b, "silences": [list(s) for s in sil],
                         "min_silence": min_s, "expected": [[s.start, s.end] for s in segs]})
    return {
        "version": 1,
        "notes": (
            "Generated by backend/tests/unit/test_timeline.py (REGEN_TIMELINE=1) from app/services/timeline.py; "
            "algorithm in ARCHITECTURE §16.2 and the timeline.py docstring. Segments are [start, end] in work "
            "time; items in output time. out_to_src: last segment with offset <= t (first one for t < 0). "
            "src_to_out: first segment (list order) with start <= s < end, else null. Interval [a,b]: "
            "a' = src_to_out(out_to_src_old(a), new) (null -> dropped); b' = min(a' + (b-a), output end of the "
            "new segment containing a'); dropped when b'-a' < 0.2 - 1e-6 (before rounding). Hook overlays with "
            "start == 0 -> [0, min(end, total_new)]. Cue words: start remapped as a point, end = min(start' + "
            "duration, end of its new segment); unmappable words dropped; cue = [min start, max end] of the kept "
            "words (rounded words); text kept when no word was dropped, else the kept words joined by spaces; "
            "cues without words are intervals. Keyframes: t as a point; none left -> one at t=0 with the first "
            "original keyframe's x,y. Results sorted by start (cue ids renumbered from 1) and rounded with "
            "floor(v*1000 + 0.5)/1000. Overlays/zooms here only carry the time fields; other fields are copied "
            "unchanged. silence_cases: segments_from_silences (pad 0.12 s, min piece 0.2 s). point_cases hold raw "
            "(unrounded) floats: compare them with a 1e-9 tolerance."
        ),
        "point_cases": points,
        "remap_cases": remaps,
        "silence_cases": silences,
    }


def test_timeline_fixture_matches_implementation() -> None:
    computed = _compute_fixture()
    if os.environ.get("REGEN_TIMELINE") == "1" or not FIXTURE.exists():
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(computed, indent=2) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert stored == json.loads(json.dumps(computed))
    assert len(stored["remap_cases"]) >= 25
    names = {c["name"] for c in stored["remap_cases"]}
    assert {"reorder_halves", "duplicate_source_range", "split_same_content", "delete_middle",
            "hook_longer_than_clip", "delete_inside_word_cue"} <= names


# --------------------------------------------------------------------------- point math
def test_offsets_total_and_points() -> None:
    segs = [(10.0, 13.0), (16.0, 20.0), (30.0, 34.0)]
    assert tl.offsets(segs) == [0.0, 3.0, 7.0]
    assert tl.total_duration(segs) == 11.0
    assert tl.cut_points(segs) == [3.0, 7.0]
    assert tl.out_to_src(0, segs) == 10
    assert tl.out_to_src(2.5, segs) == 12.5
    assert tl.out_to_src(3.0, segs) == 16  # a cut belongs to the next segment
    assert tl.out_to_src(11.0, segs) == 34  # t = total → last segment
    assert tl.out_to_src(-1.0, segs) == 9  # before 0 → first segment
    assert tl.src_to_out(16.5, segs) == 3.5
    assert tl.src_to_out(13.0, segs) is None  # end is exclusive
    assert tl.src_to_out(14.0, segs) is None
    dup = [(10.0, 15.0), (12.0, 17.0)]
    assert tl.src_to_out(13.0, dup) == 3.0  # first segment in list order wins
    assert tl.src_to_out(16.0, dup) == 9.0
    with pytest.raises(AppError):
        tl.out_to_src(1.0, [])


def test_accepts_segment_models() -> None:
    segs = [ClipSegment(id="a", start=5, end=7), ClipSegment(id="b", start=1, end=2)]
    assert tl.offsets(segs) == [0.0, 2.0]
    assert tl.src_to_out(1.5, segs) == 2.5


def test_r3_is_half_up_like_js() -> None:
    assert tl.r3(0.0005) == 0.001
    assert tl.r3(2.0025) == 2.003  # Python round(2.0025, 3) gives 2.002 (binary repr), JS Math.round → 2.003
    assert tl.r3(1.23449) == 1.234


# --------------------------------------------------------------------------- remapping rules
def test_interval_clamped_to_segment_and_min_length() -> None:
    old = [(10.0, 20.0)]
    new = [(10.0, 13.0), (16.0, 20.0)]
    assert tl.remap_interval(1.0, 4.0, old, new) == (1.0, 3.0)  # clamped at the end of its new segment
    assert tl.remap_interval(2.9, 5.0, old, new) is None  # 0.1 s left < 0.2
    assert tl.remap_interval(4.0, 5.0, old, new) is None  # start was cut
    assert tl.remap_interval(6.5, 7.5, old, new) == (3.5, 4.5)


def test_hook_anchored_and_text_overlays_dropped() -> None:
    old = [(10.0, 20.0)]
    new = [(14.0, 15.5)]
    hook = TextOverlay(id="h", kind="hook", text="Hook", start=0, end=3)
    late_hook = TextOverlay(id="h2", kind="hook", text="Hook 2", start=1, end=3)
    text = TextOverlay(id="t", text="Text", start=0, end=2)
    out = tl.remap_overlays([hook, late_hook, text], old, new)
    assert [(o.id, o.start, o.end) for o in out] == [("h", 0.0, 1.5)]  # anchored, cut to the new total


def test_cue_words_dropped_and_text_rebuilt() -> None:
    cue = SubtitleCue(id=7, start=1.0, end=2.0, text="ONE TWO THREE", words=[
        SubtitleWord(start=1.0, end=1.3, text="one"), SubtitleWord(start=1.4, end=1.6, text="two"),
        SubtitleWord(start=1.7, end=2.0, text="three")])
    old = [(10.0, 20.0)]
    new = [(10.0, 11.35), (11.65, 20.0)]  # removes "two"
    [out] = tl.remap_cues([cue], old, new)
    assert out.id == 1 and out.text == "one three"
    assert [(w.text, w.start, w.end) for w in out.words] == [("one", 1.0, 1.3), ("three", 1.4, 1.7)]
    assert (out.start, out.end) == (1.0, 1.7)
    kept = tl.remap_cues([cue], old, [(10.0, 20.0)])
    assert kept[0].text == "ONE TWO THREE"  # nothing dropped → user text kept


def test_keyframes_fallback_when_all_dropped() -> None:
    kfs = [CropKeyframe(t=2, x=0.3, y=0.6), CropKeyframe(t=0.5, x=0.1, y=0.2)]
    out = tl.remap_keyframes(kfs, [(10.0, 20.0)], [(40.0, 45.0)])
    assert out == [CropKeyframe(t=0, x=0.1, y=0.2)]
    assert tl.remap_keyframes([], [(10.0, 20.0)], [(10.0, 12.0)]) == []


def test_remap_all_keeps_other_fields() -> None:
    zoom = ZoomEvent(id="z", start=5, end=6, scale=1.4, x=0.2, y=0.3, ease=0.1, origin="ai")
    res = tl.remap_all([(0.0, 10.0)], [(4.0, 10.0)], None, None, [], [zoom])
    assert res.reframe is None and res.track is None
    assert res.zooms[0].model_dump() == {**zoom.model_dump(), "start": 1.0, "end": 2.0}
    with pytest.raises(AppError):
        tl.remap_all([(0.0, 10.0)], [], None, None, [], [])


# --------------------------------------------------------------------------- segments
def test_segments_from_silences() -> None:
    sil = [SilenceInterval(start=101.0, end=102.0), SilenceInterval(start=104.0, end=104.3),
           SilenceInterval(start=108.5, end=112.0)]
    segs = tl.segments_from_silences(100.0, 110.0, sil, 0.6)
    assert [(s.id, s.start, s.end) for s in segs] == [("s1", 100.0, 101.12), ("s2", 101.88, 108.62)]
    assert all(s.transition_in.type == "none" for s in segs)
    whole = tl.segments_from_silences(0.0, 10.0, [SilenceInterval(start=0, end=10)], 0.6)
    assert [(s.start, s.end) for s in whole] == [(0.0, 10.0)]
    with pytest.raises(AppError):
        tl.segments_from_silences(5.0, 5.1, [], 0.6)


def test_validate_segments() -> None:
    ok = tl.validate_segments([ClipSegment(id="a", start=0, end=5), ClipSegment(id="b", start=8, end=10.03)], 10.0)
    assert ok[1].end == 10.0  # clamped within tolerance
    with pytest.raises(AppError):
        tl.validate_segments([], 10.0)
    with pytest.raises(AppError):
        tl.validate_segments([ClipSegment(id="a", start=9, end=12)], 10.0)
    with pytest.raises(AppError):
        tl.validate_segments([ClipSegment(id="a", start=0, end=1), ClipSegment(id="a", start=2, end=3)], 10.0)
    with pytest.raises(AppError):
        tl.validate_segments([ClipSegment(id="a", start=9.9, end=10.12)], 10.0)  # 0.1 s after clamping


def test_work_to_original() -> None:
    ranges = [SourceRangeMap(work_start=0, orig_start=100, duration=30),
              SourceRangeMap(work_start=30, orig_start=500, duration=20)]
    assert tl.work_to_original(10, ranges) == 110
    assert tl.work_to_original(35, ranges) == 505
    assert tl.work_to_original(35, []) == 35
    assert tl.original_ranges(25, 40, ranges) == [(125.0, 130.0), (500.0, 510.0)]
    assert tl.original_ranges(5, 6, []) == [(5.0, 6.0)]
