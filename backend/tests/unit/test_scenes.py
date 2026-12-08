"""Unit tests for app.services.scenes on tiny synthetic videos generated with ffmpeg lavfi."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.services.scenes import detect_scenes, make_analysis_proxy, proxy_filter, scenes_from_cuts


def lavfi(out: Path, filter_complex: str, inputs: list[str]) -> Path:
    cmd = [get_settings().ffmpeg_bin, "-v", "error", "-y"]
    for i in inputs:
        cmd += ["-f", "lavfi", "-i", i]
    cmd += ["-filter_complex", filter_complex, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(out)]
    subprocess.run(cmd, check=True)
    return out


@pytest.fixture(scope="module")
def three_segments(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """testsrc2 4 s → white 5 s → red 3 s : cuts at 4.0 and 9.0, duration 12."""
    d = tmp_path_factory.mktemp("scenes")
    return lavfi(
        d / "three.mp4",
        "[0][1][2]concat=n=3:v=1:a=0",
        [
            "testsrc2=s=640x360:r=25:d=4",
            "color=c=white:s=640x360:r=25:d=5",
            "color=c=red:s=640x360:r=25:d=3",
        ],
    )


@pytest.fixture(scope="module")
def three_proxy(three_segments: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_analysis_proxy(three_segments, tmp_path_factory.mktemp("proxy") / "proxy.mp4", 320, 6.0, 12.0)


# ----------------------------------------------------------------------------- pure helpers
def test_proxy_filter_rejects_bad_params() -> None:
    with pytest.raises(AppError) as e:
        proxy_filter(321, 6.0)
    assert e.value.code == ErrorCode.VALIDATION
    with pytest.raises(AppError):
        proxy_filter(320, 0)
    f = proxy_filter(320, 6.0)
    assert f.startswith("fps=6,") and "scale=w=320" in f and "setsar=1" in f


def test_scenes_from_cuts_contiguous_cover() -> None:
    scenes = scenes_from_cuts([9.0, 4.0, 4.0, -1.0, 15.0], 12.0)
    assert [(s.start, s.end) for s in scenes] == [(0.0, 4.0), (4.0, 9.0), (9.0, 12.0)]
    assert [s.index for s in scenes] == [0, 1, 2]


def test_scenes_from_cuts_no_cuts_and_tiny_tail() -> None:
    assert [(s.start, s.end) for s in scenes_from_cuts([], 5.0)] == [(0.0, 5.0)]
    # a cut 0.1 s before the end would create a sliver scene: it is merged
    assert [(s.start, s.end) for s in scenes_from_cuts([2.0, 4.9], 5.0, 0.5)] == [(0.0, 2.0), (2.0, 5.0)]
    assert scenes_from_cuts([1.0], 0.0) == []


# ----------------------------------------------------------------------------- ffmpeg-backed
def test_proxy_properties_and_progress(three_segments: Path, tmp_path: Path) -> None:
    import cv2

    reports: list[float] = []
    out = make_analysis_proxy(three_segments, tmp_path / "p.mp4", 320, 6.0, 12.0,
                              progress=lambda f, _m: reports.append(f))
    cap = cv2.VideoCapture(str(out))
    try:
        assert int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) == 320
        assert int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) == 180
        assert cap.get(cv2.CAP_PROP_FPS) == pytest.approx(6.0, abs=0.01)
        assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == pytest.approx(72, abs=2)
    finally:
        cap.release()
    assert reports and reports[-1] == 1.0
    assert all(0.0 <= r <= 1.0 for r in reports)
    assert not list(tmp_path.glob(".*partial*"))  # temp file renamed


def test_proxy_missing_source(tmp_path: Path) -> None:
    with pytest.raises(AppError) as e:
        make_analysis_proxy(tmp_path / "nope.mp4", tmp_path / "p.mp4", 320, 6.0, 1.0)
    assert e.value.code == ErrorCode.NOT_FOUND


def test_proxy_cancelled_leaves_nothing(three_segments: Path, tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        make_analysis_proxy(three_segments, tmp_path / "p.mp4", 320, 6.0, 12.0, token=token)
    assert not list(tmp_path.iterdir())


def test_detect_three_scenes(three_proxy: Path) -> None:
    reports: list[float] = []
    result = detect_scenes(three_proxy, None, lambda f, _m: reports.append(f), duration=12.0)
    assert len(result.scenes) == 3
    assert result.cut_times[0] == pytest.approx(4.0, abs=0.5)
    assert result.cut_times[1] == pytest.approx(9.0, abs=0.5)
    assert result.scenes[0].start == 0.0 and result.scenes[-1].end == 12.0
    for a, b in zip(result.scenes, result.scenes[1:], strict=False):
        assert a.end == b.start
    assert reports[-1] == 1.0
    assert reports == sorted(reports)


def test_detect_scenes_uses_proxy_duration_by_default(three_proxy: Path) -> None:
    result = detect_scenes(three_proxy)
    assert result.scenes[-1].end == pytest.approx(12.0, abs=0.2)


def test_detect_scenes_min_scene_len(three_proxy: Path) -> None:
    # min scene 6 s: the 9 s cut is closer than 6 s to the 4 s one → suppressed/merged
    result = detect_scenes(three_proxy, min_scene_s=6.0, duration=12.0)
    assert len(result.scenes) < 3


def test_detect_scenes_cancel(three_proxy: Path) -> None:
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        detect_scenes(three_proxy, token)


def test_detect_scenes_bad_input(tmp_path: Path) -> None:
    with pytest.raises(AppError) as e:
        detect_scenes(tmp_path / "missing.mp4")
    assert e.value.code == ErrorCode.NOT_FOUND
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all" * 100)
    with pytest.raises(AppError) as e2:
        detect_scenes(junk)
    assert e2.value.code == ErrorCode.INVALID_MEDIA
