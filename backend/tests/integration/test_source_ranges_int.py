"""Partial imports and storyboards on real media.

Proves the work → original map: the frame shown at work time W in the imported media must be bit-identical to the
frame shown at original time ``work_to_orig(W)`` in the original (stream copy), and the audio must line up
(cross-correlation lag ≈ 0).

Run: ``uv run pytest -m integration tests/integration/test_source_ranges_int.py`` (YouTube tests need network).
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.config import REPO_DIR, get_settings
from app.core.errors import AppError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.composition import SourceRangeMap, TimeRange
from app.services.importer import import_local_ranges, import_url_ranges
from app.services.metadata import extract_ytdlp_info, fetch_metadata
from app.services.source_ranges import orig_to_work, work_to_orig
from app.services.storyboard import build_file_storyboard, build_url_storyboard, resolve_frame_file

pytestmark = pytest.mark.integration

TEARS_URL = "https://www.youtube.com/watch?v=R6MlUcmOul8"  # Blender "Tears of Steel", CC BY 3.0
TEARS = REPO_DIR / "test-media" / "tears_of_steel_720p.mov"
RANGES = [TimeRange(start=60, end=120), TimeRange(start=300, end=360)]


def _frame(src: str, t: float, *, headers: list[str] | None = None, width: int = 320) -> np.ndarray:
    """Gray frame shown at exactly ``t`` (copyts + select: no seek rounding)."""
    args = [get_settings().ffmpeg_bin, "-v", "error", *(headers or []), "-ss", f"{max(0.0, t - 3):.4f}",
            "-copyts", "-i", src, "-frames:v", "1", "-vf", f"select='gte(t\\,{t:.5f})',scale={width}:-2",
            "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    return np.frombuffer(subprocess.run(args, capture_output=True, check=True).stdout, np.uint8).astype(float)


def _pcm(src: str, t: float, *, headers: list[str] | None = None, d: float = 3.0) -> np.ndarray:
    args = [get_settings().ffmpeg_bin, "-v", "error", *(headers or []), "-ss", f"{t:.4f}", "-i", src, "-t",
            str(d), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(args, capture_output=True, check=True).stdout, np.int16).astype(float)


def _lag_ms(a: np.ndarray, b: np.ndarray) -> float:
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    c = np.correlate(b[2000:-2000], a, mode="valid")  # ±125 ms search
    return float((np.argmax(c) - 2000) / 16)


def _check_map(out: Path, orig: str, maps: Sequence[SourceRangeMap], ranges: Sequence[TimeRange], fps: float,
               headers: list[str] | None = None, audio_src: str | None = None,
               audio_headers: list[str] | None = None) -> dict[str, Any]:
    worst_frames = 0
    lags: list[float] = []
    for r in ranges:
        for t in np.linspace(r.start + 0.3, r.end - 0.5, 4):
            t = (np.floor(t * fps) + 0.5) / fps  # middle of a frame
            w = orig_to_work(float(t), maps)
            assert w is not None
            assert work_to_orig(w, maps) == pytest.approx(t, abs=1e-6)
            got = _frame(str(out), w)
            diffs = {k: float(np.abs(got - _frame(orig, t + k / fps, headers=headers)).mean()) for k in (-1, 0, 1)}
            best = min(diffs, key=lambda k: diffs[k])
            assert diffs[0] < 0.5, (t, w, diffs)  # stream copy: identical pixels
            worst_frames = max(worst_frames, abs(best))
        t_a = r.start + 5
        w_a = orig_to_work(t_a, maps)
        assert w_a is not None
        lags.append(_lag_ms(_pcm(audio_src or orig, t_a, headers=audio_headers), _pcm(str(out), w_a)))
    assert all(abs(lag) < 5 for lag in lags), lags
    return {"worst_frames": worst_frames, "lags_ms": lags}


@pytest.mark.skipif(not TEARS.is_file(), reason="test media missing (scripts/fetch_test_media.sh)")
def test_local_ranges_tears_of_steel(tmp_path: Path) -> None:
    out, maps = import_local_ranges(TEARS, RANGES, tmp_path / "media", CancelToken())
    assert len(maps) == 2
    for m, r in zip(maps, RANGES, strict=True):
        assert r.start - 2 <= m.orig_start <= r.start and m.orig_start + m.duration >= r.end - 1e-6
    res = _check_map(out, str(TEARS), maps, RANGES, fps=24.0)
    assert res["worst_frames"] == 0


@pytest.fixture(scope="module")
def tears_info() -> dict[str, Any]:
    try:
        return extract_ytdlp_info(TEARS_URL)
    except AppError as exc:
        if exc.code == ErrorCode.DOWNLOAD_FAILED and exc.recoverable:
            pytest.skip(f"network unavailable: {exc.message}")
        raise


def _headers(fmt: dict[str, Any]) -> list[str]:
    hdr = "".join(f"{k}: {v}\r\n" for k, v in (fmt.get("http_headers") or {}).items())
    return ["-headers", hdr, "-request_size", str(10 * 1024 * 1024)]


def test_youtube_ranges_map_is_exact(tears_info: dict[str, Any], tmp_path: Path) -> None:
    meta = fetch_metadata(TEARS_URL)
    progress: list[tuple[float, str]] = []
    out, maps = import_url_ranges(TEARS_URL, meta, RANGES, tmp_path / "media", CancelToken(),
                                  lambda f, m="": progress.append((f, m)))
    assert out.name == "source.mp4" and len(maps) == 2
    fr = [f for f, _ in progress]
    assert fr == sorted(fr) and fr[-1] == 1.0 and any("MB" in m for _, m in progress)
    video = next(f for f in tears_info["requested_formats"] if f.get("vcodec") != "none")
    audio = next(f for f in tears_info["requested_formats"] if f.get("acodec") != "none")
    res = _check_map(out, str(video["url"]), maps, RANGES, fps=float(video.get("fps") or 24),
                     headers=_headers(video), audio_src=str(audio["url"]), audio_headers=_headers(audio))
    assert res["worst_frames"] == 0  # measured error: 0 frames (< 1/48 s); target was < 1 s


def test_youtube_storyboard_matches_the_film(tears_info: dict[str, Any], app_env_tmp: Path) -> None:
    sb = build_url_storyboard(TEARS_URL, 40)
    assert sb.duration == pytest.approx(734, abs=1) and len(sb.frames) == 40 and sb.chapters == []
    if not TEARS.is_file():
        return
    # the YouTube upload is the same edit as the local file: storyboard tile times must match its frames
    import cv2

    for f in sb.frames[4::9]:
        p = resolve_frame_file("yt-R6MlUcmOul8", f.url.rsplit("/", 1)[1])
        assert p is not None
        tile = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE).astype(float)
        h, w = tile.shape
        offsets = list(np.arange(-2, 2.01, 0.5))
        diffs = [float(np.abs(_frame_wh(str(TEARS), f.t + o, w, h) - tile.reshape(-1)).mean()) for o in offsets]
        assert abs(offsets[int(np.argmin(diffs))]) <= 0.5, (f.t, diffs)


def _frame_wh(src: str, t: float, w: int, h: int) -> np.ndarray:
    args = [get_settings().ffmpeg_bin, "-v", "error", "-ss", f"{t:.3f}", "-i", src, "-frames:v", "1", "-vf",
            f"scale={w}:{h}", "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    return np.frombuffer(subprocess.run(args, capture_output=True, check=True).stdout, np.uint8).astype(float)


@pytest.fixture
def app_env_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from app.config import get_settings as gs

    monkeypatch.setenv("CLIPPER_DATA_DIR", str(tmp_path / "data"))
    gs.cache_clear()
    yield tmp_path / "data"
    gs.cache_clear()


@pytest.mark.skipif(not TEARS.is_file(), reason="test media missing")
def test_local_storyboard_tears(app_env_tmp: Path) -> None:
    sb = build_file_storyboard(TEARS, 60)
    assert len(sb.frames) == 60 and sb.frames[0].t == pytest.approx(734.167 / 120, abs=0.01)
