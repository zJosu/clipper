"""Integration tests for scenes/visual/vision on a real (CC BY 3.0) clip: Tears of Steel, Blender Foundation."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from app.config import REPO_DIR, get_settings
from app.services.scenes import detect_scenes, make_analysis_proxy
from app.services.vision import extract_keyframe_pairs, select_keyframes
from app.services.visual import analyze_visual

pytestmark = pytest.mark.integration

TOS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"
SLICE_START, SLICE_LEN = 180.0, 60.0  # dialogue-heavy minute with many cuts and faces


def ffmpeg(args: list[str]) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def tos_slice(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not TOS.is_file():
        pytest.skip("test-media/tears_of_steel_720p.mov not available (scripts/fetch_test_media.sh)")
    out = tmp_path_factory.mktemp("tos") / "slice.mp4"
    ffmpeg(["-ss", str(SLICE_START), "-t", str(SLICE_LEN), "-i", str(TOS), "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", str(out)])
    return out


@pytest.fixture(scope="module")
def tos_proxy(tos_slice: Path) -> Path:
    return make_analysis_proxy(tos_slice, tos_slice.with_name("proxy.mp4"), 320, 6.0, SLICE_LEN)


def test_scenes_on_real_footage(tos_proxy: Path) -> None:
    scenes = detect_scenes(tos_proxy, duration=SLICE_LEN)
    assert len(scenes.scenes) > 3
    assert scenes.scenes[0].start == 0.0 and scenes.scenes[-1].end == SLICE_LEN
    assert all(a.end == b.start for a, b in zip(scenes.scenes, scenes.scenes[1:], strict=False))


def test_visual_on_real_footage(tos_proxy: Path) -> None:
    started = time.monotonic()
    vs = analyze_visual(tos_proxy)
    elapsed = time.monotonic() - started
    assert elapsed < SLICE_LEN / 5  # far faster than real time
    assert len(vs.samples) == pytest.approx(SLICE_LEN * 5, abs=3)
    with_faces = [s for s in vs.samples if s.faces > 0]
    assert len(with_faces) > 10
    for s in with_faces:
        x, y, w, h = s.face_boxes[0]
        assert 0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1
        assert s.interest.weight >= 0.7  # face-driven interest carries the detector confidence
    assert vs.static_mask_bbox == []  # a film has no HUD
    assert {round(s.interest.x, 1) for s in vs.samples} != {0.5}  # interest actually moves


def test_hud_overlay_on_real_footage(tos_slice: Path) -> None:
    """A game-like HUD (score panel + mini-map frame) burnt over moving real footage is found and suppressed."""
    hud = tos_slice.with_name("hud.mp4")
    ffmpeg(["-i", str(tos_slice), "-vf",
            "drawbox=x=20:y=20:w=260:h=50:color=black@0.8:t=fill,"
            "drawbox=x=30:y=30:w=180:h=30:color=red:t=fill,"
            "drawbox=x=1080:y=330:w=180:h=180:color=white:t=3",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", str(hud)])
    proxy = make_analysis_proxy(hud, hud.with_name("hud_proxy.mp4"), 320, 6.0, SLICE_LEN)
    vs = analyze_visual(proxy)
    w, h = 1280, 534

    def covered(target: tuple[float, float, float, float]) -> bool:
        tx, ty, tw, th = target
        cx, cy = tx + tw / 2, ty + th / 2
        return any(bx <= cx <= bx + bw and by <= cy <= by + bh for bx, by, bw, bh in vs.static_mask_bbox)

    assert covered((20 / w, 20 / h, 260 / w, 50 / h))
    assert covered((1080 / w, 330 / h, 180 / w, 180 / h))
    assert all(bw * bh < 0.25 for _, _, bw, bh in vs.static_mask_bbox)
    in_panel = [s for s in vs.samples if s.interest.x < 280 / w and s.interest.y < 70 / h and not s.faces]
    assert len(in_panel) <= len(vs.samples) * 0.02


def test_keyframes_on_real_footage(tos_slice: Path, tos_proxy: Path, tmp_path: Path) -> None:
    scenes = detect_scenes(tos_proxy, duration=SLICE_LEN)
    vs = analyze_visual(tos_proxy)
    times = select_keyframes(scenes, vs, SLICE_LEN, max_frames=8)
    assert 1 <= len(times) <= 8 and times == sorted(times)
    pairs = extract_keyframe_pairs(tos_slice, times, tmp_path)
    assert [t for t, _ in pairs] == times
    assert all(p.stat().st_size > 5_000 for _, p in pairs)
