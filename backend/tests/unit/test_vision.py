"""Unit tests for app.services.vision: keyframe selection invariants, extraction, captioning with a fake LLM."""

from __future__ import annotations

import itertools
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.analysis import InterestPoint, Scene, SceneList, VisualSample, VisualSignals
from app.services.vision import (
    CAPTION_SCHEMA,
    KEYFRAME_WIDTH,
    MAX_CAPTION_WORDS,
    caption_keyframes,
    extract_keyframe_pairs,
    extract_keyframes,
    format_caption,
    frame_signature,
    is_near_duplicate,
    keyframe_time,
    plan_captions,
    select_keyframes,
)


def make_visual(duration: float, rate: float = 5.0, motion_fn: Any = None) -> VisualSignals:
    n = int(duration * rate)
    samples = []
    for i in range(n):
        t = round(i / rate, 3)
        m = motion_fn(t) if motion_fn else 0.3
        samples.append(VisualSample(t=t, motion=m, sharpness=0.5, brightness=0.5, colorfulness=0.3,
                                    interest=InterestPoint(x=0.5, y=0.5, weight=0.1)))
    return VisualSignals(sample_rate=rate, width=320, height=180, samples=samples)


def make_scenes(bounds: list[float]) -> SceneList:
    return SceneList(threshold=27.0, scenes=[Scene(index=i, start=a, end=b)
                                             for i, (a, b) in enumerate(itertools.pairwise(bounds))])


# ----------------------------------------------------------------------------- selection
def test_one_keyframe_per_scene_at_peak() -> None:
    # motion peaks at 2.0 in scene 0 and at 7.0 in scene 1; scene 0's boundary frames are very "active"
    def motion(t: float) -> float:
        if t < 0.3 or abs(t - 5.0) < 0.3:
            return 1.0  # transition frames: must be avoided
        return 0.9 if t in (2.0, 7.0) else 0.1

    times = select_keyframes(make_scenes([0.0, 5.0, 10.0]), make_visual(10.0, motion_fn=motion), 10.0)
    assert times == [2.0, 7.0]


def test_invariants_many_scenes_over_budget() -> None:
    duration = 600.0
    bounds = [float(b) for b in range(0, 601, 3)]  # 200 scenes of 3 s
    visual = make_visual(duration, motion_fn=lambda t: ((t * 7919) % 97) / 97)
    max_frames = 40
    times = select_keyframes(make_scenes(bounds), visual, duration, max_frames=max_frames)
    assert len(times) == max_frames
    assert times == sorted(times) and len(set(times)) == len(times)
    assert all(0 <= t < duration for t in times)
    bucket = duration / max_frames
    covered = {int(t / bucket) for t in times}
    assert len(covered) == max_frames  # every bucket has a keyframe (each contains candidate scenes)


def test_long_scene_gets_extra_keyframes() -> None:
    times = select_keyframes(make_scenes([0.0, 4.0, 64.0]), make_visual(64.0), 64.0)
    long_scene = [t for t in times if t >= 4.0]
    assert len(long_scene) == 4  # 60 s scene → one per ~15 s window
    gaps = [b - a for a, b in itertools.pairwise(long_scene)]
    assert all(g >= 5.0 for g in gaps)
    assert len([t for t in times if t < 4.0]) == 1


def test_selection_without_signals_and_edge_cases() -> None:
    assert select_keyframes(make_scenes([0.0, 10.0]), None, 0.0) == []
    assert select_keyframes(make_scenes([0.0, 10.0]), None, 10.0, max_frames=0) == []
    # no scenes: whole video is one scene; no visual: window midpoints
    assert select_keyframes(None, None, 10.0) == [5.0]
    # very short scenes (< 0.6 s) use their middle; duplicates within 0.5 s are merged
    times = select_keyframes(make_scenes([0.0, 0.4, 0.8, 10.0]), None, 10.0)
    assert times == sorted(times)
    assert all(b - a >= 0.5 for a, b in itertools.pairwise(times))


def test_sparse_coverage_keeps_buckets_with_content() -> None:
    # 50 scenes packed in the first 50 s of a 1000 s video + one long tail scene
    bounds = [float(b) for b in range(0, 51)] + [1000.0]
    times = select_keyframes(make_scenes(bounds), make_visual(1000.0, rate=2.0), 1000.0, max_frames=10)
    assert len(times) == 10
    assert any(t > 100 for t in times)  # the long tail scene is represented


# ----------------------------------------------------------------------------- captions
def test_format_caption() -> None:
    text = format_caption({"caption": "A red car | races  through a desert road at sunset",
                           "people": 2.4, "action": 14, "elements": ["Vehicle", "vehicle", "dust, sand", ""]})
    assert text == "A red car / races through a desert road at sunset | people:2 | action:10/10 | vehicle, dust  sand"
    long = format_caption({"caption": " ".join(["word"] * 40), "people": "x", "action": None, "elements": None})
    assert long is not None and long.split(" | ")[0].count("word") == MAX_CAPTION_WORDS
    assert long.endswith("| people:0 | action:0/10 | none")
    assert format_caption({"caption": "   ", "people": 1, "action": 1, "elements": []}) is None


class FakeLLM:
    def __init__(self, answers: list[dict[str, Any] | AppError]) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    async def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any], *,
                        images: list[bytes] | None = None, temperature: float = 0.2,
                        token: CancelToken | None = None) -> dict[str, Any]:
        self.calls.append({"model": model, "schema": schema, "images": images, "system": system, "user": user})
        ans = self.answers[len(self.calls) - 1]
        if isinstance(ans, AppError):
            raise ans
        return ans


def write_frames(tmp_path: Path, n: int) -> list[Path]:
    paths = []
    for i in range(n):
        p = tmp_path / f"f{i}.jpg"
        p.write_bytes(b"\xff\xd8fakejpeg" + bytes([i]))
        paths.append(p)
    return paths


async def test_caption_keyframes_happy_and_skips(tmp_path: Path) -> None:
    paths = write_frames(tmp_path, 4)
    paths[2] = tmp_path / "missing.jpg"  # unreadable → skipped without calling the LLM
    llm = FakeLLM([
        {"caption": "Two soldiers run across a bridge", "people": 2, "action": 7, "elements": ["bridge", "weapon"]},
        AppError(ErrorCode.LLM_BAD_RESPONSE, "garbage", recoverable=True),
        {"caption": "A spaceship explodes over the city", "people": 0, "action": 10, "elements": ["explosion"]},
    ])
    reports: list[float] = []
    res = await caption_keyframes([1.0, 2.0, 3.0, 4.0], paths, llm, "qwen3.5:9b", None,  # type: ignore[arg-type]
                                  lambda f, _m: reports.append(f))
    assert res.model == "qwen3.5:9b"
    assert [c.t for c in res.captions] == [1.0, 4.0]
    assert [c.id for c in res.captions] == [0, 1]
    assert res.captions[0].caption == "Two soldiers run across a bridge | people:2 | action:7/10 | bridge, weapon"
    assert res.captions[1].path == str(paths[3])
    assert reports == [0.25, 0.5, 0.75, 1.0]
    assert len(llm.calls) == 3
    assert llm.calls[0]["images"] == [paths[0].read_bytes()]
    assert llm.calls[0]["schema"] is CAPTION_SCHEMA


async def test_caption_keyframes_propagates_unavailable_and_cancel(tmp_path: Path) -> None:
    paths = write_frames(tmp_path, 2)
    llm = FakeLLM([AppError(ErrorCode.LLM_UNAVAILABLE, "down", recoverable=True)])
    with pytest.raises(AppError) as e:
        await caption_keyframes([0.0, 1.0], paths, llm, "m")  # type: ignore[arg-type]
    assert e.value.code == ErrorCode.LLM_UNAVAILABLE
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        await caption_keyframes([0.0, 1.0], paths, FakeLLM([]), "m", token)  # type: ignore[arg-type]
    with pytest.raises(AppError) as e2:
        await caption_keyframes([0.0], paths, FakeLLM([]), "m")  # type: ignore[arg-type]
    assert e2.value.code == ErrorCode.VALIDATION
    empty = await caption_keyframes([], [], FakeLLM([]), "m")  # type: ignore[arg-type]
    assert empty.captions == []


# ----------------------------------------------------------------------------- extraction (ffmpeg)
@pytest.fixture(scope="module")
def short_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("kf") / "src.mp4"
    subprocess.run([get_settings().ffmpeg_bin, "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=1280x720:r=25:d=4", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def test_extract_keyframes(short_video: Path, tmp_path: Path) -> None:
    import cv2

    pairs = extract_keyframe_pairs(short_video, [0.5, 2.0, 30.0], tmp_path / "kf")
    assert [t for t, _ in pairs] == [0.5, 2.0]  # 30 s is past the end → skipped, alignment kept
    for t, p in pairs:
        img = cv2.imread(str(p))
        assert img is not None and img.shape[1] == KEYFRAME_WIDTH and img.shape[0] == KEYFRAME_WIDTH * 9 // 16
        assert keyframe_time(p) == t
    # cached on second call (same names), plain-paths variant
    mtimes = [p.stat().st_mtime_ns for _, p in pairs]
    paths = extract_keyframes(short_video, [0.5, 2.0], tmp_path / "kf")
    assert [p.stat().st_mtime_ns for p in paths] == mtimes
    assert not list((tmp_path / "kf").glob(".*"))
    assert keyframe_time(Path("other.jpg")) is None


def test_extract_keyframes_cancel_and_missing(short_video: Path, tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        extract_keyframes(short_video, [1.0], tmp_path, token)
    with pytest.raises(AppError) as e:
        extract_keyframes(tmp_path / "nope.mp4", [1.0], tmp_path)
    assert e.value.code == ErrorCode.NOT_FOUND


# ----------------------------------------------------------------------------- near-duplicate keyframes
def _scene_image(path: Path, seed: int, noise: int = 0) -> Path:
    """A synthetic 'shot': random coloured rectangles (seeded) + optional per-pixel noise (compression, grain)."""
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    img = np.full((216, 384, 3), rng.integers(0, 255, 3), dtype=np.uint8)
    for _ in range(6):
        x, y = int(rng.integers(0, 300)), int(rng.integers(0, 150))
        cv2.rectangle(img, (x, y), (x + int(rng.integers(30, 120)), y + int(rng.integers(30, 80))),
                      tuple(int(c) for c in rng.integers(0, 255, 3)), -1)
    if noise:
        jitter = np.random.default_rng(seed + 1000).integers(-noise, noise + 1, img.shape)
        img = np.clip(img.astype(np.int16) + jitter, 0, 255).astype(np.uint8)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return path


def test_near_duplicate_detection(tmp_path: Path) -> None:
    a = frame_signature(_scene_image(tmp_path / "a.jpg", 1))
    a2 = frame_signature(_scene_image(tmp_path / "a2.jpg", 1, noise=6))
    b = frame_signature(_scene_image(tmp_path / "b.jpg", 2))
    assert a is not None and a2 is not None and b is not None
    assert is_near_duplicate(a, a2)
    assert not is_near_duplicate(a, b)
    assert frame_signature(tmp_path / "missing.jpg") is None


async def test_duplicate_keyframes_are_not_captioned_twice(tmp_path: Path) -> None:
    paths = [
        _scene_image(tmp_path / "0.jpg", 1),
        _scene_image(tmp_path / "1.jpg", 1, noise=5),  # same shot 8 s later → dropped
        _scene_image(tmp_path / "2.jpg", 2),
        _scene_image(tmp_path / "3.jpg", 1, noise=4),  # same shot 3 min later → caption reused
    ]
    times = [10.0, 18.0, 40.0, 190.0]
    assert plan_captions(times, paths) == [None, 0, None, 0]
    llm = FakeLLM([
        {"caption": "A man talks in a studio", "people": 1, "action": 1, "elements": ["microphone"]},
        {"caption": "A city at night", "people": 0, "action": 2, "elements": ["building"]},
    ])
    res = await caption_keyframes(times, paths, llm, "m")  # type: ignore[arg-type]
    assert len(llm.calls) == 2
    assert [c.t for c in res.captions] == [10.0, 40.0, 190.0]
    assert res.captions[2].caption == res.captions[0].caption
    assert [c.id for c in res.captions] == [0, 1, 2]
    # opt-out keeps the old behaviour (every frame captioned)
    llm2 = FakeLLM([{"caption": f"frame {i}", "people": 0, "action": 0, "elements": []} for i in range(4)])
    res2 = await caption_keyframes(times, paths, llm2, "m", skip_duplicates=False)  # type: ignore[arg-type]
    assert len(llm2.calls) == 4 and len(res2.captions) == 4


def test_keyframe_cache_dir_encodes_the_frame_format() -> None:
    from app.services import vision

    assert f"keyframes_{vision.KEYFRAME_WIDTH}q{vision.KEYFRAME_JPEG_Q}" == vision.KEYFRAME_DIR
    assert vision.KEYFRAME_DIR != "keyframes"  # legacy 512 px frames lived there
