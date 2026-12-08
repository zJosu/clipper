from __future__ import annotations

import functools
import http.server
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken
from app.services import importer
from app.services.importer import (
    GB,
    _DownloadTracker,
    _find_output,
    build_download_opts,
    ensure_disk_space,
    estimate_required_bytes,
    import_local,
    make_source_thumbnail,
)

needs_ffmpeg = pytest.mark.skipif(
    not Path(get_settings().ffmpeg_bin).exists() and not shutil.which(get_settings().ffmpeg_bin),
    reason="ffmpeg not available",
)


def _ffmpeg(*args: str) -> None:
    subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[float, str]] = []

    def __call__(self, fraction: float, message: str = "") -> None:
        self.events.append((fraction, message))

    @property
    def fractions(self) -> list[float]:
        return [f for f, _ in self.events]


# --------------------------------------------------------------------------- disk space
def test_ensure_disk_space(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reserve = get_settings().min_free_disk_gb
    monkeypatch.setattr(importer, "disk_free_bytes", lambda _p=None: int((reserve + 1) * GB))
    ensure_disk_space(int(0.5 * GB), tmp_path / "does" / "not" / "exist")  # walks up to an existing dir
    with pytest.raises(AppError) as ei:
        ensure_disk_space(int(2 * GB), tmp_path)
    err = ei.value
    assert err.code == ErrorCode.INSUFFICIENT_DISK_SPACE
    assert err.recoverable
    assert err.details["required_gb"] == 2.0
    assert err.details["free_gb"] == pytest.approx(reserve + 1, abs=0.01)


def test_estimate_required_bytes() -> None:
    assert estimate_required_bytes(1000, None, None, merge=False) == 1150
    assert estimate_required_bytes(1000, None, None, merge=True) == 2300
    by_duration = estimate_required_bytes(None, 100.0, 1080, merge=False)
    assert by_duration == int(int((8000 + 192) * 1000 / 8 * 100) * 1.15)
    assert estimate_required_bytes(None, None, None, merge=True) == 0


# --------------------------------------------------------------------------- yt-dlp options (no circumvention)
def test_download_opts_have_no_access_bypass(tmp_path: Path) -> None:
    tracker = _DownloadTracker(None, Recorder())
    opts = build_download_opts(tmp_path, "https://www.youtube.com/watch?v=R6MlUcmOul8", tracker)
    for forbidden in ("cookiefile", "cookiesfrombrowser", "username", "password", "usenetrc",
                      "geo_bypass_country", "geo_bypass_ip_block", "age_limit"):
        assert forbidden not in opts
    assert opts["geo_bypass"] is False
    assert opts["noplaylist"] is True
    assert opts["format"] == "bestvideo*+bestaudio/best"
    assert opts["merge_output_format"] == "mp4/mkv"
    assert opts["outtmpl"]["default"] == str(tmp_path / "source.%(ext)s")
    assert opts["ffmpeg_location"] == str(Path(get_settings().ffmpeg_bin).parent)


# --------------------------------------------------------------------------- progress combination
def _hook(t: _DownloadTracker, fid: str, status: str, done: int, total: int | None = None,
          estimate: int | None = None) -> None:
    t.hook({"status": status, "info_dict": {"format_id": fid}, "downloaded_bytes": done,
            "total_bytes": total, "total_bytes_estimate": estimate})


def test_tracker_combines_video_and_audio_by_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importer, "_PROGRESS_MIN_INTERVAL", 0.0)
    rec = Recorder()
    t = _DownloadTracker(None, rec)
    t.set_plan({"duration": 100, "requested_formats": [
        {"format_id": "137", "filesize": 900},
        {"format_id": "140", "filesize_approx": 100},
    ]})
    _hook(t, "137", "downloading", 450, 900)
    assert rec.fractions[-1] == pytest.approx(0.45 * importer.DOWNLOAD_FRACTION)
    _hook(t, "137", "finished", 900, 900)
    assert rec.fractions[-1] == pytest.approx(0.9 * importer.DOWNLOAD_FRACTION)
    _hook(t, "140", "downloading", 50, None, estimate=100)
    assert rec.fractions[-1] == pytest.approx(0.95 * importer.DOWNLOAD_FRACTION)
    _hook(t, "140", "finished", 100, 100)
    assert rec.fractions[-1] == pytest.approx(importer.DOWNLOAD_FRACTION)
    t.pp_hook({"status": "started", "postprocessor": "Merger"})
    assert rec.events[-1] == (importer.DOWNLOAD_FRACTION, "Merging video and audio")
    assert rec.fractions == sorted(rec.fractions)


def test_tracker_never_goes_backwards_and_skips_unknown_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importer, "_PROGRESS_MIN_INTERVAL", 0.0)
    rec = Recorder()
    t = _DownloadTracker(None, rec)
    t.set_plan({"duration": None, "requested_formats": [{"format_id": "hls"}]})
    _hook(t, "hls", "downloading", 10, None)  # no size known at all → no fabricated fraction
    assert rec.events == []
    _hook(t, "hls", "downloading", 50, None, estimate=100)
    _hook(t, "hls", "downloading", 55, None, estimate=200)  # estimate grew: fraction would drop
    assert rec.fractions[-1] == pytest.approx(0.5 * importer.DOWNLOAD_FRACTION)


def test_tracker_raises_on_cancel() -> None:
    from yt_dlp.utils import DownloadCancelled

    tok = CancelToken()
    t = _DownloadTracker(tok, Recorder())
    tok.cancel()
    with pytest.raises(DownloadCancelled):
        _hook(t, "137", "downloading", 1, 10)
    with pytest.raises(DownloadCancelled):
        t.pp_hook({"status": "started", "postprocessor": "Merger"})


def test_find_output_ignores_partials(tmp_path: Path) -> None:
    for name, size in [("source.f137.mp4", 50), ("source.mp4.part", 80), ("source.mkv", 40), ("thumbnail.jpg", 9)]:
        (tmp_path / name).write_bytes(b"x" * size)
    assert _find_output(tmp_path, {}) == tmp_path / "source.mkv"
    good = tmp_path / "source.flv"
    good.write_bytes(b"y" * 10)
    assert _find_output(tmp_path, {"requested_downloads": [{"filepath": str(good)}]}) == good


def test_import_url_rejects_live(tmp_path: Path) -> None:
    from app.schemas.common import SourceType
    from app.schemas.media import SourceMetadata

    meta = SourceMetadata(source_type=SourceType.YOUTUBE, title="x", is_live=True)
    with pytest.raises(AppError) as ei:
        importer.import_url("https://www.youtube.com/watch?v=R6MlUcmOul8", meta, tmp_path, None, Recorder())
    assert ei.value.code == ErrorCode.UNSUPPORTED_SOURCE


# --------------------------------------------------------------------------- local import
@pytest.fixture
def lavfi_video(tmp_path: Path) -> Path:
    if not Path(get_settings().ffmpeg_bin).exists() and not shutil.which(get_settings().ffmpeg_bin):
        pytest.skip("ffmpeg not available")
    out = tmp_path / "src" / "My Clip.MOV"
    out.parent.mkdir()
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=frequency=330",
            "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-f", "mov", str(out))
    return out


def test_import_local_hardlink(lavfi_video: Path, tmp_path: Path) -> None:
    rec = Recorder()
    dest = import_local(lavfi_video, tmp_path / "media", None, rec)
    assert dest == tmp_path / "media" / "source.mov"
    assert os.path.samefile(dest, lavfi_video)
    assert rec.fractions[-1] == 1.0
    # importing again is idempotent
    assert import_local(lavfi_video, tmp_path / "media", None, rec) == dest


def test_import_local_copy_fallback(lavfi_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_link(*_a: object, **_k: object) -> None:
        raise OSError(18, "Cross-device link")

    monkeypatch.setattr(importer.os, "link", _no_link)
    monkeypatch.setattr(importer, "COPY_CHUNK", 4096)
    monkeypatch.setattr(importer, "_PROGRESS_MIN_INTERVAL", 0.0)
    rec = Recorder()
    dest = import_local(lavfi_video, tmp_path / "media", None, rec)
    assert dest.read_bytes() == lavfi_video.read_bytes()
    assert not os.path.samefile(dest, lavfi_video)
    assert len(rec.events) > 3
    assert rec.fractions == sorted(rec.fractions) and rec.fractions[-1] == 1.0
    assert not list((tmp_path / "media").glob("*.part"))


def test_import_local_copy_cancel_cleans_up(lavfi_video: Path, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_link(*_a: object, **_k: object) -> None:
        raise OSError(18, "Cross-device link")

    monkeypatch.setattr(importer.os, "link", _no_link)
    monkeypatch.setattr(importer, "COPY_CHUNK", 1024)
    monkeypatch.setattr(importer, "_PROGRESS_MIN_INTERVAL", 0.0)
    tok = CancelToken()

    def prog(fraction: float, _msg: str = "") -> None:
        if fraction > 0.2:
            tok.cancel()

    with pytest.raises(CancelledError):
        import_local(lavfi_video, tmp_path / "media", tok, prog)
    assert list((tmp_path / "media").iterdir()) == []


def test_import_local_missing(tmp_path: Path) -> None:
    with pytest.raises(AppError) as ei:
        import_local(tmp_path / "nope.mp4", tmp_path / "media", None, Recorder())
    assert ei.value.code == ErrorCode.NOT_FOUND


# --------------------------------------------------------------------------- thumbnails
@pytest.fixture
def http_dir(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    root = tmp_path / "www"
    root.mkdir()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_a: object) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", root
    finally:
        server.shutdown()
        server.server_close()


def _jpeg_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(
        [get_settings().ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    w, h = out.split(",")
    return int(w), int(h)


@needs_ffmpeg
def test_thumbnail_from_frame(lavfi_video: Path, tmp_path: Path) -> None:
    dest = make_source_thumbnail(lavfi_video, tmp_path / "thumb.jpg", 3.0, None)
    assert dest.read_bytes()[:3] == b"\xff\xd8\xff"
    assert _jpeg_size(dest) == (320, 240)  # never upscaled beyond the source


@needs_ffmpeg
def test_thumbnail_from_url_converted(lavfi_video: Path, tmp_path: Path, http_dir: tuple[str, Path]) -> None:
    base, root = http_dir
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720", "-frames:v", "1", str(root / "maxres.png"))
    dest = make_source_thumbnail(lavfi_video, tmp_path / "thumb.jpg", 3.0, f"{base}/maxres.png")
    assert dest.read_bytes()[:3] == b"\xff\xd8\xff"
    assert _jpeg_size(dest) == (640, 360)
    assert not list(tmp_path.glob("*.download"))


@needs_ffmpeg
def test_thumbnail_url_failure_falls_back(lavfi_video: Path, tmp_path: Path, http_dir: tuple[str, Path]) -> None:
    base, _root = http_dir
    dest = make_source_thumbnail(lavfi_video, tmp_path / "thumb.jpg", 3.0, f"{base}/missing.webp")
    assert dest.is_file() and _jpeg_size(dest) == (320, 240)
