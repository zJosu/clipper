"""Partial imports (source ranges): keyframe choice, progress, yt-dlp format inputs, and real FFmpeg cuts/joins
on synthetic media whose frames encode their own index (so the work → original map can be checked exactly)."""

from __future__ import annotations

import contextlib
import http.server
import json
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.schemas.common import SourceType
from app.schemas.composition import SourceRangeMap, TimeRange
from app.schemas.media import SourceMetadata
from app.services import importer
from app.services import metadata as metadata_mod
from app.services.importer import (
    _concat_list,
    _input_args,
    _Piece,
    _range_inputs,
    _RangeProgress,
    choose_cut_keyframe,
    import_local_ranges,
    import_url_ranges,
)
from app.services.source_ranges import boundary_work_times, work_duration, work_to_orig

FPS = 25
W, H = 128, 72


def _have_ffmpeg() -> bool:
    b = get_settings().ffmpeg_bin
    return Path(b).exists() or shutil.which(b) is not None


needs_ffmpeg = pytest.mark.skipif(not _have_ffmpeg(), reason="ffmpeg not available")


def _have_request_size() -> bool:
    """Ranged downloads use FFmpeg's HTTP ``-request_size`` option, which older builds do not have."""
    if not _have_ffmpeg():
        return False
    out = subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-h", "protocol=http"], capture_output=True,
                         text=True, check=False)
    return "request_size" in out.stdout


needs_request_size = pytest.mark.skipif(not _have_request_size(), reason="FFmpeg without HTTP -request_size")


def _ffmpeg(*args: str) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[float, str]] = []

    def __call__(self, fraction: float, message: str = "") -> None:
        self.events.append((fraction, message))


# --------------------------------------------------------------------------- pure helpers
def test_choose_cut_keyframe() -> None:
    kfs = [0.0, 2.5, 5.0, 7.5, 10.0]
    assert choose_cut_keyframe(kfs, 6.0, 0.0) == 5.0  # last keyframe ≤ wanted start
    assert choose_cut_keyframe(kfs, 5.0, 0.0) == 5.0  # exact
    assert choose_cut_keyframe(kfs, 6.0, 5.5) == 7.5  # never before the lower bound → first after it
    assert choose_cut_keyframe(kfs, 6.0, 2.5) == 5.0
    assert choose_cut_keyframe(kfs, 6.0, 11.0) is None
    assert choose_cut_keyframe([], 6.0, 0.0) is None


def test_range_progress_bytes_are_monotonic() -> None:
    rec = Recorder()
    p = _RangeProgress([100, 300], rec)
    p.update(0, 50, None)
    p.last_emit = 0  # disable the rate limit for the test
    p.update(0, 100, None)
    p.finish_piece(0, 100)
    p.last_emit = 0
    p.update(1, 150, None)
    p.last_emit = 0
    p.update(1, 10, None)  # a smaller value never moves progress backwards
    p.finish_piece(1, 320)
    fr = [f for f, _ in rec.events]
    assert fr == sorted(fr)
    assert fr[0] == pytest.approx(50 / 400 * importer.RANGE_DOWNLOAD_FRACTION)
    assert fr[-1] == pytest.approx(importer.RANGE_DOWNLOAD_FRACTION)
    assert "part 2/2" in rec.events[-1][1]
    # without size estimates, the measured output time is used instead
    rec2 = Recorder()
    q = _RangeProgress([0, 0], rec2)
    q.update(1, 0, 0.5)
    assert rec2.events[0][0] == pytest.approx(0.75 * importer.RANGE_DOWNLOAD_FRACTION)


def test_range_inputs_and_args() -> None:
    v = {"format_id": "137", "url": "https://h/v", "protocol": "https", "vcodec": "avc1", "acodec": "none",
         "http_headers": {"User-Agent": "UA"}}
    a = {"format_id": "140", "url": "https://h/a", "protocol": "https", "vcodec": "none", "acodec": "mp4a"}
    info = {"requested_formats": [v, a]}
    assert _range_inputs(info) == (v, a)
    args = _input_args(v, 60.0, 30.0, info)
    assert args[:2] == ["-headers", "User-Agent: UA\r\n"]
    assert "-request_size" in args and args[-6:] == ["-ss", "60.000", "-t", "30.000", "-i", "https://h/v"]
    hls = {**v, "protocol": "m3u8_native"}
    assert "-request_size" not in _input_args(hls, 0, 5, {})
    with pytest.raises(AppError) as ei:
        _range_inputs({"requested_formats": [{**v, "protocol": "http_dash_segments"}, a]})
    assert ei.value.code == ErrorCode.UNSUPPORTED_SOURCE
    with pytest.raises(AppError):
        _range_inputs({"requested_formats": [a]})  # no video
    combined = {"url": "https://h/c", "protocol": "https", "vcodec": "avc1", "acodec": "mp4a"}
    assert _range_inputs(combined) == (combined, combined)


def test_concat_list_escapes_quotes(tmp_path: Path) -> None:
    lst = tmp_path / "l.txt"
    _concat_list([_Piece(tmp_path / "it's.mp4", 0.0, 1.5, "copy")], lst)
    assert lst.read_text() == f"file '{tmp_path}/it'\\''s.mp4'\nduration 1.500000\n"


def test_unchanged_selection_falls_back_to_full_import(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    called: list[str] = []
    monkeypatch.setattr(importer, "import_url", lambda *a, **k: called.append("url") or tmp_path / "x.mp4")
    meta = SourceMetadata(source_type=SourceType.URL, url="https://example.com/v", title="t", duration=100)
    _out, maps = import_url_ranges("https://example.com/v", meta, [TimeRange(start=0, end=100)], tmp_path)
    assert called == ["url"] and maps == []


# --------------------------------------------------------------------------- synthetic media
_LUMA = ("if(lt(X,W/2),16+4*mod(N,50),16+4*mod(floor(N/50),50))")


def _make_source(out: Path, *, vcodec: list[str], acodec: list[str] | None, seconds: int = 40) -> Path:
    args = ["-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r={FPS}:d={seconds},format=yuv420p,"
            f"geq=lum='{_LUMA}':cb=128:cr=128"]
    if acodec is not None:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}"]
    args += ["-map", "0:v"] + (["-map", "1:a"] if acodec is not None else [])
    args += [*vcodec, *(acodec or []), "-shortest", str(out)]
    _ffmpeg(*args)
    return out


def _frame_index_at(path: Path, t: float) -> int:
    """Decode the frame shown at ``t`` exactly (copyts + select) and read the index encoded in its luma."""
    r = subprocess.run(
        [get_settings().ffmpeg_bin, "-v", "error", "-ss", f"{max(0.0, t - 2):.4f}", "-copyts", "-i", str(path),
         "-frames:v", "1", "-vf", f"select='gte(t\\,{t:.5f})'", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"],
        capture_output=True, check=True)
    y = np.frombuffer(r.stdout[: W * H], np.uint8).reshape(H, W).astype(float)
    left = y[8:-8, 8: W // 2 - 8].mean()
    right = y[8:-8, W // 2 + 8: -8].mean()
    return round((right - 16) / 4) * 50 + round((left - 16) / 4)


def _assert_map_exact(out: Path, src: Path, maps: list[SourceRangeMap], tolerance_frames: int = 0) -> None:
    """The frame shown at work time W must be the source frame shown at original time work_to_orig(W)."""
    for m in maps:
        for frac in (0.1, 0.5, 0.9):
            w = m.work_start + frac * m.duration
            w = (np.floor(w * FPS) + 0.5) / FPS  # middle of a frame: no rounding ambiguity
            orig = work_to_orig(w, maps)
            expected = _frame_index_at(src, orig)
            got = _frame_index_at(out, w)
            assert abs(got - expected) <= tolerance_frames, (w, orig, got, expected)


def _has_audio(path: Path) -> bool:
    r = subprocess.run([get_settings().ffprobe_bin, "-v", "error", "-select_streams", "a", "-show_entries",
                        "stream=codec_name", "-of", "json", str(path)], capture_output=True, check=True, text=True)
    return [s["codec_name"] for s in json.loads(r.stdout)["streams"]] == ["aac"]


@pytest.fixture
def h264_source(tmp_path: Path) -> Path:
    if not _have_ffmpeg():
        pytest.skip("ffmpeg not available")
    return _make_source(tmp_path / "src.mp4", vcodec=["-c:v", "libx264", "-g", "12", "-bf", "2", "-crf", "8",
                                                      "-pix_fmt", "yuv420p"],
                        acodec=["-c:a", "aac", "-b:a", "96k"])


@needs_ffmpeg
def test_local_ranges_stream_copy_is_frame_exact(h264_source: Path, tmp_path: Path) -> None:
    rec = Recorder()
    out, maps = import_local_ranges(h264_source, [TimeRange(start=22.3, end=30), TimeRange(start=5.1, end=12)],
                                    tmp_path / "media", CancelToken(), rec)
    assert out == tmp_path / "media" / "source.mp4" and out.is_file()
    assert not (tmp_path / "media" / ".pieces").exists()
    assert len(maps) == 2
    # pieces start on a keyframe at or before the requested start (GOP = 12 frames = 0.48 s)
    assert 5.1 - 0.48 - 1e-6 <= maps[0].orig_start <= 5.1
    assert 22.3 - 0.48 - 1e-6 <= maps[1].orig_start <= 22.3
    assert maps[1].work_start == pytest.approx(maps[0].duration)
    assert maps[0].orig_start + maps[0].duration >= 12 - 1e-6 and maps[1].orig_start + maps[1].duration >= 30 - 1e-6
    _assert_map_exact(out, h264_source, maps)
    assert _has_audio(out)
    fr = [f for f, _ in rec.events]
    assert fr == sorted(fr) and fr[-1] == 1.0
    assert any("Cutting part 2/2" in m for _, m in rec.events) and any("Joining" in m for _, m in rec.events)
    # the joined file has a keyframe exactly at the hard cut
    assert importer.verify_joined(out, maps, check_keyframes=True) is None
    assert boundary_work_times(maps) == [maps[1].work_start]
    # the map is saved next to the media so a resumed pipeline can skip the import
    same = [TimeRange(start=5.1, end=12), TimeRange(start=22.3, end=30)]
    assert importer.saved_range_maps(tmp_path / "media", same, 40.0) == maps
    assert importer.saved_range_maps(tmp_path / "media", [TimeRange(start=5, end=12)], 40.0) is None
    assert importer.saved_range_maps(tmp_path / "nothing", same, 40.0) is None


@needs_ffmpeg
def test_local_ranges_reencode_when_codec_is_not_mp4(tmp_path: Path) -> None:
    src = _make_source(tmp_path / "src.mov", vcodec=["-c:v", "mjpeg", "-q:v", "2"],
                       acodec=["-c:a", "pcm_s16le"], seconds=25)
    out, maps = import_local_ranges(src, [TimeRange(start=3.0, end=9.0), TimeRange(start=15.0, end=21.0)],
                                    tmp_path / "media", None, Recorder())
    assert [m.orig_start for m in maps] == [pytest.approx(3.0, abs=0.041), pytest.approx(15.0, abs=0.041)]
    assert work_duration(maps) == pytest.approx(12.0, abs=0.1)
    _assert_map_exact(out, src, maps, tolerance_frames=1)
    assert _has_audio(out)


@needs_ffmpeg
def test_local_ranges_cancel_cleans_up(h264_source: Path, tmp_path: Path) -> None:
    token = CancelToken()
    dest = tmp_path / "media"

    def progress(_f: float, message: str = "") -> None:
        if "part 2/2" in message:
            token.cancel()

    with pytest.raises(CancelledError):
        import_local_ranges(h264_source, [TimeRange(start=5, end=12), TimeRange(start=20, end=30)], dest, token,
                            progress)
    assert not (dest / ".pieces").exists()
    assert list(dest.glob("source.*")) == []


@needs_ffmpeg
def test_local_ranges_validation(h264_source: Path, tmp_path: Path) -> None:
    with pytest.raises(AppError) as ei:
        import_local_ranges(h264_source, [TimeRange(start=5, end=7)], tmp_path / "m")
    assert ei.value.code == ErrorCode.VALIDATION
    # the whole video selected → plain import (hard link), identity map
    out, maps = import_local_ranges(h264_source, [TimeRange(start=0, end=40)], tmp_path / "m2")
    assert maps == [] and out.name == "source.mp4" and out.samefile(h264_source)


# --------------------------------------------------------------------------- URL ranges over a local HTTP server
class _RangeHandler(http.server.BaseHTTPRequestHandler):
    root: Path
    requests: list[str]

    def log_message(self, *_a: object) -> None:
        return None

    def _file(self) -> Path | None:
        p = self.root / self.path.lstrip("/").split("?")[0]
        return p if p.is_file() else None

    def do_HEAD(self) -> None:
        self._serve(head=True)

    def do_GET(self) -> None:
        self._serve(head=False)

    def _serve(self, head: bool) -> None:
        f = self._file()
        if f is None:
            self.send_error(404)
            return
        self.requests.append(self.headers.get("User-Agent") or "")
        data = f.read_bytes()
        size = len(data)
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d+)-(\d*)", rng or "")
        if m:
            a = int(m.group(1))
            b = int(m.group(2)) if m.group(2) else size - 1
            b = min(b, size - 1)
            if a >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            body = data[a: b + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)


@pytest.fixture
def range_server(tmp_path: Path) -> Iterator[tuple[str, Path, list[str]]]:
    root = tmp_path / "www"
    root.mkdir()
    reqs: list[str] = []
    handler = type("H", (_RangeHandler,), {"root": root, "requests": reqs})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", root, reqs
    finally:
        server.shutdown()


@needs_request_size
def test_url_ranges_download_cut_and_join(range_server: tuple[str, Path, list[str]], tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    base, root, reqs = range_server
    # DASH-like: separate video-only and audio-only files, as YouTube serves them
    _make_source(root / "v.mp4", vcodec=["-c:v", "libx264", "-g", "12", "-bf", "2", "-crf", "8",
                                         "-pix_fmt", "yuv420p"], acodec=None)
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=40", "-c:a", "aac", "-b:a", "96k",
            str(root / "a.m4a"))
    vsize, asize = (root / "v.mp4").stat().st_size, (root / "a.m4a").stat().st_size
    info: dict[str, Any] = {
        "duration": 40,
        "requested_formats": [
            {"format_id": "v", "url": f"{base}/v.mp4", "protocol": "http", "vcodec": "avc1", "acodec": "none",
             "filesize": vsize, "http_headers": {"User-Agent": "clipper-test"}},
            {"format_id": "a", "url": f"{base}/a.m4a", "protocol": "http", "vcodec": "none", "acodec": "mp4a",
             "filesize": asize, "http_headers": {"User-Agent": "clipper-test"}},
        ],
    }
    monkeypatch.setattr(metadata_mod, "extract_ytdlp_info", lambda url, token=None: info)
    meta = SourceMetadata(source_type=SourceType.URL, url=f"{base}/watch", title="Remote", duration=40, height=H)
    rec = Recorder()
    out, maps = import_url_ranges(f"{base}/watch", meta, [TimeRange(start=6.2, end=13), TimeRange(start=24, end=31)],
                                  tmp_path / "media", CancelToken(), rec)
    assert out == tmp_path / "media" / "source.mp4"
    assert not (tmp_path / "media" / ".pieces").exists()
    assert len(maps) == 2 and maps[0].orig_start <= 6.2 and maps[1].orig_start <= 24
    assert maps[1].orig_start >= 13  # never overlaps the previous piece
    _assert_map_exact(out, root / "v.mp4", maps)
    assert _has_audio(out)
    assert set(reqs) == {"clipper-test"}  # the format's HTTP headers are sent
    fr = [f for f, _ in rec.events]
    assert fr == sorted(fr) and fr[-1] == 1.0
    assert any(m.startswith("Downloading part 1/2") or m == "Downloaded part 1/2" for _, m in rec.events)
    assert any(m == "Downloaded part 2/2" for _, m in rec.events)
    dl = [f for f, m in rec.events if m.startswith("Download")]
    assert dl[-1] == pytest.approx(importer.RANGE_DOWNLOAD_FRACTION)


@needs_ffmpeg
def test_url_ranges_download_error_is_recoverable(range_server: tuple[str, Path, list[str]], tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    base, _root, _reqs = range_server
    info = {"duration": 40, "requested_formats": [
        {"format_id": "v", "url": f"{base}/missing.mp4", "protocol": "http", "vcodec": "avc1", "acodec": "none",
         "filesize": 1000}]}
    monkeypatch.setattr(metadata_mod, "extract_ytdlp_info", lambda url, token=None: info)
    meta = SourceMetadata(source_type=SourceType.URL, url=f"{base}/w", title="R", duration=40)
    with pytest.raises(AppError) as ei:
        import_url_ranges(f"{base}/w", meta, [TimeRange(start=5, end=12)], tmp_path / "media")
    assert ei.value.code == ErrorCode.DOWNLOAD_FAILED and ei.value.recoverable
    assert not (tmp_path / "media" / ".pieces").exists()
