"""Storyboards: chapter parsing, storyboard-format tiling, sprite slicing (mock HTTP), local frames (real FFmpeg),
caching and path safety of served frames."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
import pytest

from app.config import get_settings
from app.core.errors import AppError
from app.services import metadata as metadata_mod
from app.services import storyboard as sbm
from app.services.storyboard import (
    build_file_storyboard,
    build_url_storyboard,
    chapters_from_description,
    chapters_from_info,
    frame_times,
    pick_storyboard_format,
    resolve_frame_file,
    select_evenly,
    storyboard_dir,
    storyboard_tiles,
    tile_interval,
    youtube_storyboard_frames,
)

pytest_plugins = ["tests.app_fakes"]


def _have_ffmpeg() -> bool:
    b = get_settings().ffmpeg_bin
    return Path(b).exists() or shutil.which(b) is not None


# --------------------------------------------------------------------------- chapters
DESCRIPTION = """Thanks for watching!
Chapters:
00:00 Intro
1:05 - The setup
[02:30] Building the rig
3:10 | Lighting: key & fill
Outro and credits - 1:02:03
At 0:45 you can see the bug.
"""


def test_chapters_from_description() -> None:
    ch = chapters_from_description(DESCRIPTION, 4000)
    assert [(c.start, c.end, c.title) for c in ch] == [
        (0, 65, "Intro"),
        (65, 150, "The setup"),
        (150, 190, "Building the rig"),
        (190, 3723, "Lighting: key & fill"),
        (3723, 4000, "Outro and credits"),
    ]  # the "At 0:45 …" sentence is not ascending → ignored
    # timestamps past the end of the video are dropped
    assert [c.title for c in chapters_from_description(DESCRIPTION, 200)] == [
        "Intro", "The setup", "Building the rig", "Lighting: key & fill"]
    # fewer than 3 entries is not a chapter list
    assert chapters_from_description("0:00 Start\n5:00 End", 600) == []
    assert chapters_from_description(None, 100) == []
    assert chapters_from_description("0:00 a\n0:99 b\n1:30 c\n2:00 d", 300)[1].title == "c"  # invalid 0:99


def test_chapters_from_info_prefers_ytdlp() -> None:
    info: dict[str, Any] = {
        "chapters": [{"start_time": 0, "end_time": 50, "title": "A"}, {"start_time": 50, "end_time": 120,
                                                                         "title": ""}, "junk"],
        "description": DESCRIPTION,
    }
    ch = chapters_from_info(info, 100)
    assert [(c.start, c.end, c.title) for c in ch] == [(0, 50, "A"), (50, 100, "Chapter 2")]
    info["chapters"] = None
    assert chapters_from_info(info, 4000)[0].title == "Intro"


# --------------------------------------------------------------------------- storyboard formats
def _sb_formats(base: str = "https://i.ytimg.com/sb") -> list[dict[str, Any]]:
    def fmt(fid: str, w: int, h: int, rows: int, cols: int, frames: int, duration: float) -> dict[str, Any]:
        per = rows * cols
        n = -(-frames // per)
        return {"format_id": fid, "format_note": "storyboard", "width": w, "height": h, "rows": rows,
                "columns": cols, "fps": frames / duration,
                "fragments": [{"url": f"{base}/{fid}/M{j}.jpg", "duration": duration / n} for j in range(n)]}

    return [fmt("sb3", 48, 27, 10, 10, 100, 734), fmt("sb2", 108, 45, 10, 10, 148, 734),
            fmt("sb1", 216, 90, 5, 5, 148, 734), fmt("sb0", 432, 180, 3, 3, 148, 734)]


def test_pick_format_and_tiles() -> None:
    fmts = _sb_formats()
    assert pick_storyboard_format(fmts)["format_id"] == "sb1"  # smallest tiles ≥ ~160 px
    assert pick_storyboard_format(fmts[:2])["format_id"] == "sb2"  # nothing big enough → largest
    assert pick_storyboard_format([]) is None
    assert tile_interval(148, 734) == 5.0  # yt-dlp's averaged fps snapped to YouTube's 5 s interval
    assert tile_interval(100, 734) == pytest.approx(7.34)  # spec level 0: evenly spread
    tiles = storyboard_tiles(fmts[2], 734)
    assert len(tiles) == 147  # k·5 s < 734 s
    assert tiles[0] == (0, 0, 0.0) and tiles[24] == (0, 24, 120.0) and tiles[25] == (1, 0, 125.0)
    assert tiles[-1] == (5, 21, 730.0)


def test_select_evenly_and_frame_times() -> None:
    assert select_evenly(10, 20) == list(range(10))
    assert select_evenly(147, 4) == [0, 49, 97, 146]
    assert select_evenly(5, 1) == [0] and select_evenly(0, 5) == []
    assert frame_times(100, 4) == [12.5, 37.5, 62.5, 87.5]
    assert frame_times(0, 4) == []


def _sheet(index0: int, rows: int, cols: int, tw: int, th: int, used: int) -> bytes:
    """Sprite sheet whose tile i is a flat colour encoding its global index."""
    img = np.zeros((rows * th, cols * tw, 3), np.uint8)
    for p in range(used):
        r, c = divmod(p, cols)
        k = index0 + p
        img[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = (k % 256, (k * 7) % 256, 200)
    ok, enc = cv2.imencode(".png", img)  # lossless so colours can be checked exactly
    assert ok
    return enc.tobytes()


def test_youtube_storyboard_slicing(app_env: Path) -> None:
    fmt = _sb_formats()[2]
    fmt["http_headers"] = {"User-Agent": "UA-test"}
    seen_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("user-agent", ""))
        j = int(request.url.path.rsplit("M", 1)[1].split(".")[0])
        return httpx.Response(200, content=_sheet(j * 25, 5, 5, 216, 90, 25))

    info = {"formats": [*_sb_formats()[:2], fmt, {"format_id": "137", "vcodec": "avc1"}]}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frames = youtube_storyboard_frames(info, "yt-abcdefghijk", 8, 734.0, client=client)
    assert len(frames) == 8
    assert [f.t for f in frames] == [k * 5.0 for k in select_evenly(147, 8)]
    assert set(seen_headers) == {"UA-test"}
    for f, k in zip(frames, select_evenly(147, 8), strict=True):
        file = resolve_frame_file("yt-abcdefghijk", f.url.rsplit("/", 1)[1])
        assert file is not None and f.url.startswith("/api/media/storyboards/yt-abcdefghijk/")
        img = cv2.imread(str(file))
        assert img.shape[1] == 160  # resized to the storyboard width
        b, g, _r = img[img.shape[0] // 2, 80].astype(int)
        assert abs(b - k % 256) <= 3 and abs(g - (k * 7) % 256) <= 3

    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    with httpx.Client(transport=httpx.MockTransport(failing)) as client:
        assert youtube_storyboard_frames(info, "yt-zzzzzzzzzzz", 8, 734.0, client=client) == []
    assert youtube_storyboard_frames({"formats": []}, "yt-x", 8, 734.0) == []


def test_resolve_frame_file_is_path_safe(app_env: Path) -> None:
    d = storyboard_dir("yt-abc")
    d.mkdir(parents=True)
    (d / "n60_000.jpg").write_bytes(b"jpg")
    (app_env / "cache" / "secret.jpg").write_bytes(b"x")
    assert resolve_frame_file("yt-abc", "n60_000.jpg") == d / "n60_000.jpg"
    assert resolve_frame_file("yt-abc", "missing.jpg") is None
    assert resolve_frame_file("yt-abc", "../../secret.jpg") is None
    assert resolve_frame_file("..", "secret.jpg") is None
    assert resolve_frame_file("yt-abc", "n60.json") is None  # only JPEGs are served
    assert resolve_frame_file("a/b", "n60_000.jpg") is None


def test_url_storyboard_chapters_only_and_cache(app_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_info(url: str, token: Any = None) -> dict[str, Any]:
        calls.append(url)
        return {"id": "clip1", "extractor_key": "Vimeo", "title": "T", "duration": 300.0,
                "webpage_url": url, "description": "0:00 One\n1:00 Two\n2:00 Three", "formats": []}

    monkeypatch.setattr(metadata_mod, "extract_ytdlp_info", fake_info)
    sb = build_url_storyboard("https://vimeo.com/123", 30)
    assert sb.frames == [] and sb.duration == 300 and [c.title for c in sb.chapters] == ["One", "Two", "Three"]
    build_url_storyboard("https://vimeo.com/123", 30)
    assert len(calls) == 2  # non-YouTube: metadata is needed to find the media key, then the cache answers
    assert (storyboard_dir("vimeo-clip1") / "n30.json").is_file()


def test_youtube_storyboard_cache_skips_metadata(app_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_info(url: str, token: Any = None) -> dict[str, Any]:
        calls.append(url)
        return {"id": "abcdefghijk", "extractor_key": "Youtube", "title": "T", "duration": 734.0,
                "webpage_url": url, "formats": _sb_formats()}

    def fake_frames(info: dict[str, Any], key: str, count: int, duration: float, token: Any = None,
                    client: Any = None) -> list[Any]:
        d = storyboard_dir(key)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"n{count}_000.jpg").write_bytes(b"jpg")
        return [sbm.StoryboardFrame(t=0.0, url=sbm.frame_url(key, f"n{count}_000.jpg"))]

    monkeypatch.setattr(metadata_mod, "extract_ytdlp_info", fake_info)
    monkeypatch.setattr(sbm, "youtube_storyboard_frames", fake_frames)
    a = build_url_storyboard("https://youtu.be/abcdefghijk", 20)
    b = build_url_storyboard("https://www.youtube.com/watch?v=abcdefghijk", 20)
    assert a == b and len(calls) == 1 and len(a.frames) == 1
    # a frame file deleted → cache invalid → rebuilt
    (storyboard_dir("yt-abcdefghijk") / "n20_000.jpg").unlink()
    build_url_storyboard("https://youtu.be/abcdefghijk", 20)
    assert len(calls) == 2


@pytest.mark.skipif(not _have_ffmpeg(), reason="ffmpeg not available")
def test_local_storyboard_frames(app_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "v.mp4"
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=640x360:rate=25:duration=12", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-metadata", "title=x", str(src)], check=True)
    sb = build_file_storyboard(src, 8, media_key="file-test", duration=12.0)
    assert sb.duration == 12.0 and [f.t for f in sb.frames] == frame_times(12.0, 8)
    for f in sb.frames:
        p = resolve_frame_file("file-test", f.url.rsplit("/", 1)[1])
        assert p is not None
        assert cv2.imread(str(p)).shape[:2] == (90, 160)
    assert sb.chapters == []

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("cached storyboard must not run ffmpeg")

    monkeypatch.setattr(sbm, "run_ffmpeg", boom)
    assert build_file_storyboard(src, 8, media_key="file-test", duration=12.0) == sb
    with pytest.raises(AppError):
        build_file_storyboard(tmp_path / "missing.mp4", 8)
