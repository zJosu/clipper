from __future__ import annotations

import pytest

from app.core.errors import AppError, ErrorCode
from app.schemas.composition import SourceRangeMap, TimeRange
from app.services.source_ranges import (
    boundary_work_times,
    build_maps,
    clamp_to_piece,
    crosses_boundary,
    normalize_ranges,
    orig_to_work,
    piece_bounds,
    piece_index,
    range_media_key,
    selected_duration,
    work_duration,
    work_to_orig,
)


def tr(a: float, b: float) -> TimeRange:
    return TimeRange(start=a, end=b)


def pairs(rs: list[TimeRange]) -> list[tuple[float, float]]:
    return [(r.start, r.end) for r in rs]


# --------------------------------------------------------------------------- normalize
def test_normalize_sorts_merges_and_clamps() -> None:
    out = normalize_ranges([tr(300, 360), tr(60, 120), tr(110, 130), (500, 900)], duration=734.0)
    assert pairs(out) == [(60, 130), (300, 360), (500, 734)]
    # touching (gap ≤ 0.5 s) ranges are merged; a larger gap is kept
    assert pairs(normalize_ranges([(10, 20), (20.4, 30), (31, 40)], 100)) == [(10, 30), (31, 40)]
    # negative start clamps to 0
    assert pairs(normalize_ranges([(-3, 10)], 100)) == [(0, 10)]
    # unknown duration: no clamping at the end
    assert pairs(normalize_ranges([(10, 5000)], None)) == [(10, 5000)]


def test_normalize_whole_video_and_empty() -> None:
    assert normalize_ranges([], 100) == []
    assert normalize_ranges([(0, 100)], 100) == []
    assert normalize_ranges([(0.3, 99.8)], 100) == []  # within tolerance → import everything
    assert normalize_ranges([(0, 50), (50.2, 120)], 100) == []  # merged + clamped = whole video
    assert pairs(normalize_ranges([(0, 98)], 100)) == [(0, 98)]


def test_normalize_validation_errors() -> None:
    with pytest.raises(AppError) as ei:
        normalize_ranges([(10, 13)], 100)
    assert ei.value.code == ErrorCode.VALIDATION and ei.value.details["min_length"] == 5.0
    with pytest.raises(AppError):
        normalize_ranges([(97, 120)], 100)  # only 3 s left after clamping
    with pytest.raises(AppError) as ei:
        normalize_ranges([(120, 130)], 100)
    assert "after the end" in ei.value.message
    with pytest.raises(AppError):
        normalize_ranges([(20, 10)], 100)
    # two short ranges that merge into a long one are fine
    assert pairs(normalize_ranges([(10, 13), (13.2, 16)], 100)) == [(10, 16)]


def test_selected_duration_and_media_key() -> None:
    rs = normalize_ranges([(300, 360), (60, 120)], 734)
    assert selected_duration(rs) == 120
    base = "yt-R6MlUcmOul8"
    assert range_media_key(base, []) == base
    k1 = range_media_key(base, rs)
    assert k1.startswith(base + "-r") and len(k1) == len(base) + 2 + 12
    assert range_media_key(base, normalize_ranges([(60, 120), (300, 360)], 734)) == k1  # order-independent
    assert range_media_key(base, [(60.0001, 120), (300, 360)]) == k1  # ms precision
    assert range_media_key(base, [(60, 121), (300, 360)]) != k1


# --------------------------------------------------------------------------- maps
MAPS = build_maps([(56.666667, 63.458334), (298.958333, 61.166667)])


def test_build_maps_contiguous() -> None:
    assert MAPS[0] == SourceRangeMap(work_start=0, orig_start=56.666667, duration=63.458334)
    assert MAPS[1].work_start == pytest.approx(63.458334)
    assert work_duration(MAPS) == pytest.approx(63.458334 + 61.166667)
    assert work_duration([]) == 0
    assert piece_bounds(MAPS)[1] == pytest.approx((63.458334, 124.625001))


def test_work_orig_round_trip() -> None:
    for t in (0.0, 3.3, 63.4, 63.458334, 70.0, 124.6):
        o = work_to_orig(t, MAPS)
        back = orig_to_work(o, MAPS)
        assert back is not None and back == pytest.approx(t, abs=1e-6)
    assert work_to_orig(3.0, MAPS) == pytest.approx(59.666667)
    assert work_to_orig(64.458334, MAPS) == pytest.approx(299.958333)
    assert orig_to_work(200.0, MAPS) is None  # not imported
    assert orig_to_work(10.0, MAPS) is None
    assert orig_to_work(298.958333 + 61.166667, MAPS) == pytest.approx(work_duration(MAPS))  # exact end
    # identity without maps
    assert work_to_orig(12.5, []) == 12.5 and orig_to_work(12.5, []) == 12.5


def test_boundaries_and_crossing() -> None:
    assert boundary_work_times([]) == [] and boundary_work_times(MAPS[:1]) == []
    b = boundary_work_times(MAPS)
    assert b == [pytest.approx(63.458334)]
    assert piece_index(63.0, MAPS) == 0 and piece_index(63.458334, MAPS) == 1 and piece_index(500, MAPS) == 1
    assert piece_index(-1, MAPS) == 0 and piece_index(1, []) == -1
    assert crosses_boundary(50, 70, MAPS)
    assert not crosses_boundary(30, 63.458334, MAPS)  # ending exactly at the cut is fine
    assert not crosses_boundary(63.458334, 90, MAPS)
    assert clamp_to_piece(50, 70, MAPS) == (50, pytest.approx(63.458334))
    assert clamp_to_piece(70, 200, MAPS) == (70, pytest.approx(124.625001))
    assert clamp_to_piece(5, 9, []) == (5, 9)
