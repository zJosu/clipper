"""Unit tests for app.services.visual: pure helpers + tiny synthetic videos (ffmpeg lavfi)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.services.scenes import make_analysis_proxy
from app.services.visual import (
    analyze_visual,
    colorfulness,
    interest_spread,
    map_centroid,
    sharpness,
    spectral_residual_saliency,
)

W, H = 640, 360
SQ = 60  # square size (source px)
SPEED = 50.0  # px/s, square starts at x=20
SQ_Y = 150


def run_ffmpeg_cmd(args: list[str]) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def square_hud_proxy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Bright square moving left→right over a dark background + two static HUD elements (top-right panel with a
    filled gauge, bottom-left outlined box)."""
    d = tmp_path_factory.mktemp("visual")
    src = d / "square.mp4"
    run_ffmpeg_cmd([
        "-f", "lavfi", "-i", f"color=c=0x101010:s={W}x{H}:r=25:d=10",
        "-f", "lavfi", "-i", f"color=c=white:s={SQ}x{SQ}:r=25:d=10",
        "-filter_complex",
        f"[0][1]overlay=x='20+t*{SPEED}':y={SQ_Y},"
        "drawbox=x=480:y=10:w=150:h=60:color=0x00ff00:t=4,"
        "drawbox=x=500:y=30:w=100:h=20:color=yellow:t=fill,"
        "drawbox=x=10:y=320:w=200:h=30:color=red:t=3",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src),
    ])  # fmt: skip
    return make_analysis_proxy(src, d / "proxy.mp4", 320, 6.0, 10.0)


@pytest.fixture(scope="module")
def letterbox_proxy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """testsrc2 (moving content) letterboxed with 60 px black bars top and bottom."""
    d = tmp_path_factory.mktemp("letterbox")
    src = d / "lb.mp4"
    run_ffmpeg_cmd([
        "-f", "lavfi", "-i", "testsrc2=s=640x240:r=25:d=6",
        "-vf", "pad=640:360:0:60:black",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src),
    ])  # fmt: skip
    return make_analysis_proxy(src, d / "proxy.mp4", 320, 6.0, 6.0)


def overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection area / area of b."""
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ix = max(0.0, min(ax0 + aw, bx0 + bw) - max(ax0, bx0))
    iy = max(0.0, min(ay0 + ah, by0 + bh) - max(ay0, by0))
    return ix * iy / (bw * bh)


# ----------------------------------------------------------------------------- pure helpers
def test_colorfulness_gray_vs_saturated() -> None:
    gray = np.full((40, 40, 3), 128, np.uint8)
    assert colorfulness(gray) == pytest.approx(0.0, abs=1e-6)
    sat = np.zeros((40, 40, 3), np.uint8)
    sat[:, :20] = (0, 0, 255)
    sat[:, 20:] = (255, 0, 0)
    assert colorfulness(sat) > 100


def test_sharpness_blur_lowers_variance() -> None:
    import cv2

    rng = np.random.default_rng(0)
    img = (rng.random((90, 160)) * 255).astype(np.uint8)
    assert sharpness(img) > 5 * sharpness(cv2.GaussianBlur(img, (9, 9), 3))


def test_map_centroid() -> None:
    m = np.zeros((18, 32), np.float32)
    assert map_centroid(m) is None
    m[9, 24] = 1.0
    cx, cy, spread = map_centroid(m)  # type: ignore[misc]
    assert cx == pytest.approx(24.5 / 32) and cy == pytest.approx(9.5 / 18) and spread == pytest.approx(0.0)
    uniform = np.ones((18, 32), np.float32)
    assert map_centroid(uniform)[2] > 0.95  # type: ignore[index]


def test_spectral_residual_peaks_on_odd_object() -> None:
    img = np.full((180, 320), 60, np.uint8)
    img[30:60, 230:270] = 230  # one bright blob, right-top
    sal = spectral_residual_saliency(img)
    assert sal.shape == (36, 64) and sal.max() == pytest.approx(1.0)
    cx, cy, _ = map_centroid(np.clip(sal - np.median(sal), 0, None))  # type: ignore[misc]
    assert cx > 0.6 and cy < 0.45
    assert spectral_residual_saliency(np.zeros((180, 320), np.uint8)).max() == 0.0


def test_interest_spread_compact_vs_wide() -> None:
    sal = np.zeros((36, 64), np.float32)
    compact = interest_spread(sal=sal, motion=None, face_boxes=[(0.45, 0.4, 0.1, 0.2)], face_scores=[0.9])
    wide = interest_spread(
        sal=np.ones((36, 64), np.float32) + np.random.default_rng(1).random((36, 64)).astype(np.float32),
        motion=None, face_boxes=[], face_scores=[],
    )
    assert compact < 0.3 < 0.6 < wide
    assert interest_spread(sal=sal, motion=None, face_boxes=[], face_scores=[]) == 0.0


# ----------------------------------------------------------------------------- synthetic video
def test_interest_follows_square_and_hud_suppressed(square_hud_proxy: Path) -> None:
    reports: list[float] = []
    vs = analyze_visual(square_hud_proxy, None, lambda f, _m: reports.append(f), sample_rate=5.0)
    assert vs.width == 320 and vs.height == 180 and vs.sample_rate == 5.0
    assert len(vs.samples) == pytest.approx(50, abs=2)
    assert reports[-1] == 1.0 and reports == sorted(reports)

    # HUD detected: both static elements are covered by static_mask_bbox, the moving square path is not
    hud_panel = (480 / W, 10 / H, 150 / W, 60 / H)
    hud_box = (10 / W, 320 / H, 200 / W, 30 / H)
    assert max(overlaps(b, hud_panel) for b in vs.static_mask_bbox) > 0.8
    assert max(overlaps(b, hud_box) for b in vs.static_mask_bbox) > 0.8
    square_path = (20 / W, SQ_Y / H, (SPEED * 10 + SQ) / W, SQ / H)
    assert all(overlaps(b, square_path) < 0.05 for b in vs.static_mask_bbox)
    assert all(b[2] * b[3] < 0.25 for b in vs.static_mask_bbox)

    moving = [s for s in vs.samples if s.t >= 0.5]
    for s in moving:
        expected_x = (20 + SPEED * s.t + SQ / 2) / W
        assert s.interest.x == pytest.approx(expected_x, abs=0.05), s
        assert s.interest.y == pytest.approx((SQ_Y + SQ / 2) / H, abs=0.08), s
        assert s.interest.weight >= 0.3  # motion-based, not the center fallback
        # never pulled into the HUD
        assert not (s.interest.x > 0.74 and s.interest.y < 0.22)
        assert s.faces == 0 and s.face_boxes == []
        assert 0.0 <= s.motion <= 1.0 and 0.0 <= s.sharpness <= 1.0 and 0.0 <= s.colorfulness <= 1.0
        assert s.saliency_spread < 0.6
    # a small square is modest global motion, but clearly above zero and stable
    assert 0.15 < float(np.median([s.motion for s in moving])) <= 1.0
    # sample times are on the 5 Hz grid (proxy 6 fps → nearest frame)
    assert all(abs(s.t * 5 - round(s.t * 5)) * 0.2 <= 1 / 12 + 1e-6 for s in vs.samples)


def test_letterbox_bars_detected(letterbox_proxy: Path) -> None:
    vs = analyze_visual(letterbox_proxy)
    bars = [b for b in vs.static_mask_bbox if b[2] == 1.0]
    assert len(bars) == 2
    top, bottom = sorted(bars, key=lambda b: b[1])
    assert top[1] == 0.0 and top[3] == pytest.approx(60 / 360, abs=0.03)
    assert bottom[1] + bottom[3] == pytest.approx(1.0, abs=1e-3) and bottom[3] == pytest.approx(60 / 360, abs=0.03)
    # interest never lands in the bars
    assert all(60 / 360 - 0.03 <= s.interest.y <= 300 / 360 + 0.03 for s in vs.samples)


def test_static_video_no_hud_center_fallback(tmp_path: Path) -> None:
    src = tmp_path / "flat.mp4"
    run_ffmpeg_cmd(["-f", "lavfi", "-i", "color=c=gray:s=320x180:r=10:d=3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)])
    vs = analyze_visual(src, sample_rate=2.0)
    assert vs.sample_rate == 2.0 and len(vs.samples) == pytest.approx(6, abs=1)
    assert vs.static_mask_bbox == []
    for s in vs.samples:
        assert s.motion == 0.0 and s.interest.x == 0.5 and s.interest.y == 0.5 and s.interest.weight == 0.1


def test_cancel_and_errors(square_hud_proxy: Path, tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        analyze_visual(square_hud_proxy, token)
    with pytest.raises(AppError) as e:
        analyze_visual(tmp_path / "missing.mp4")
    assert e.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(AppError) as e2:
        analyze_visual(square_hud_proxy, sample_rate=0)
    assert e2.value.code == ErrorCode.VALIDATION
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"\x00" * 2048)
    with pytest.raises(AppError) as e3:
        analyze_visual(junk)
    assert e3.value.code == ErrorCode.INVALID_MEDIA
