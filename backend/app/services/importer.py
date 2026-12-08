"""Video import: authorized yt-dlp download with real byte progress, local file import, disk checks, thumbnails.

Synchronous on purpose (the pipeline calls these through ``asyncio.to_thread``). Never passes cookies, credentials
or geo-bypass options to yt-dlp.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.paths import data_dir, disk_free_bytes
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.media import SourceMetadata
from app.services.metadata import (
    DOWNLOAD_FORMAT,
    DOWNLOAD_FORMAT_SORT,
    estimate_bitrate_kbps,
    map_ytdlp_error,
    normalize_url,
    requested_formats,
    ytdlp_options,
)

log = logging.getLogger(__name__)

GB = 1024**3
COPY_CHUNK = 8 * 1024 * 1024
DOWNLOAD_FRACTION = 0.98  # remaining 2 % = merge/remux phase (reported when it actually starts)
SIZE_MARGIN = 1.15
THUMB_MAX_BYTES = 15 * 1024 * 1024
_PROGRESS_MIN_INTERVAL = 0.25


# --------------------------------------------------------------------------- disk space

def _existing_ancestor(path: Path) -> Path:
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def ensure_disk_space(required_bytes: int, path: Path | None = None) -> None:
    """Raise ``INSUFFICIENT_DISK_SPACE`` unless ``required_bytes`` + ``settings.min_free_disk_gb`` are free."""
    target = _existing_ancestor(Path(path)) if path is not None else data_dir()
    free = disk_free_bytes(target)
    reserve = int(get_settings().min_free_disk_gb * GB)
    required = max(0, int(required_bytes))
    if free < required + reserve:
        raise AppError(
            ErrorCode.INSUFFICIENT_DISK_SPACE,
            f"Not enough disk space: {required / GB:.2f} GB needed (+{reserve / GB:.1f} GB reserve), "
            f"{free / GB:.2f} GB free",
            recoverable=True,
            details={
                "required_gb": round(required / GB, 2),
                "reserve_gb": round(reserve / GB, 2),
                "free_gb": round(free / GB, 2),
                "path": str(target),
            },
        )


def estimate_required_bytes(size_bytes: int | None, duration: float | None, height: int | None,
                            merge: bool) -> int:
    """Disk needed for a download: size × 1.15, doubled while separate video/audio parts are merged."""
    if not size_bytes and duration:
        size_bytes = int(estimate_bitrate_kbps(height) * 1000 / 8 * duration)
    if not size_bytes:
        return 0
    factor = SIZE_MARGIN * (2.0 if merge else 1.0)
    return int(size_bytes * factor)


# --------------------------------------------------------------------------- yt-dlp download

class _YtdlpLogger:
    def __init__(self, url: str) -> None:
        self.url = url

    def debug(self, msg: str) -> None:
        if not msg.startswith("[download]"):
            log.debug("yt-dlp", extra=ctx(url=self.url, msg=msg[:500]))

    def info(self, msg: str) -> None:
        log.debug("yt-dlp", extra=ctx(url=self.url, msg=msg[:500]))

    def warning(self, msg: str) -> None:
        log.warning("yt-dlp warning", extra=ctx(url=self.url, msg=msg[:500]))

    def error(self, msg: str) -> None:
        log.warning("yt-dlp error", extra=ctx(url=self.url, msg=msg[:500]))


class _DownloadTracker:
    """Combines the byte counts of every requested format (video + audio) into one measured fraction."""

    def __init__(self, token: CancelToken | None, progress: ProgressFn) -> None:
        self.token = token
        self.progress = progress
        self.lock = threading.Lock()
        self.expected: dict[str, int] = {}  # format_id → expected bytes (from yt-dlp before download)
        self.order: list[str] = []
        self.state: dict[str, tuple[int, int]] = {}  # format_id → (downloaded, total)
        self.last_fraction = 0.0
        self.last_emit = 0.0

    def set_plan(self, info: dict[str, Any]) -> None:
        duration = info.get("duration")
        with self.lock:
            self.order = []
            for f in requested_formats(info):
                fid = str(f.get("format_id") or len(self.order))
                self.order.append(fid)
                size = f.get("filesize") or f.get("filesize_approx")
                if not size:
                    tbr = f.get("tbr") or ((f.get("vbr") or 0) + (f.get("abr") or 0))
                    size = int(float(tbr) * 125 * float(duration)) if tbr and duration else 0
                self.expected[fid] = int(size or 0)

    def check_cancel(self) -> None:
        if self.token is not None and self.token.cancelled:
            from yt_dlp.utils import DownloadCancelled

            raise DownloadCancelled("Cancelled by the user")

    def hook(self, d: dict[str, Any]) -> None:
        self.check_cancel()
        status = d.get("status")
        info = d.get("info_dict") or {}
        fid = str(info.get("format_id") or "single")
        downloaded = int(d.get("downloaded_bytes") or 0)
        total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        with self.lock:
            if fid not in self.order:
                self.order.append(fid)
            if status == "finished":
                done = max(downloaded, total, self.state.get(fid, (0, 0))[0])
                self.state[fid] = (done, done)
            elif status == "downloading":
                self.state[fid] = (downloaded, total or self.expected.get(fid, 0))
            else:
                return
            fraction = self._fraction()
            if fraction is None:
                return
            fraction = max(self.last_fraction, fraction)
            now = time.monotonic()
            if status != "finished" and now - self.last_emit < _PROGRESS_MIN_INTERVAL:
                self.last_fraction = fraction
                return
            self.last_fraction = fraction
            self.last_emit = now
            idx = self.order.index(fid) + 1
        speed = d.get("speed")
        speed_txt = f" · {speed / 1_048_576:.1f} MB/s" if isinstance(speed, int | float) and speed else ""
        n = len(self.order)
        part = f" (stream {idx}/{n})" if n > 1 else ""
        mb_done = sum(s[0] for s in self.state.values()) / 1_048_576
        self.progress(fraction * DOWNLOAD_FRACTION, f"Downloading{part}: {mb_done:.0f} MB{speed_txt}")

    def _fraction(self) -> float | None:
        done_total = 0
        expected_total = 0
        for fid in self.order:
            if fid in self.state:
                done, total = self.state[fid]
                expected = total or self.expected.get(fid, 0)
                if not expected:
                    return None  # unknown size: no honest fraction possible yet
                done_total += min(done, expected)
                expected_total += expected
            else:
                exp = self.expected.get(fid, 0)
                if not exp:
                    return None
                expected_total += exp
        if expected_total <= 0:
            return None
        return min(1.0, done_total / expected_total)

    def pp_hook(self, d: dict[str, Any]) -> None:
        self.check_cancel()
        if d.get("status") == "started" and d.get("postprocessor") in ("Merger", "FFmpegMerger"):
            self.progress(DOWNLOAD_FRACTION, "Merging video and audio")


def _make_plan_pp(tracker: _DownloadTracker, dest_dir: Path) -> Any:
    from yt_dlp.postprocessor.common import PostProcessor

    class _PlanPP(PostProcessor):
        """Runs right before the download starts: records the selected formats and checks disk space."""

        def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
            tracker.set_plan(info)
            fmts = requested_formats(info)
            size = sum(tracker.expected.values()) or None
            height = info.get("height")
            required = estimate_required_bytes(size, info.get("duration"), height, merge=len(fmts) > 1)
            ensure_disk_space(required, dest_dir)
            log.info(
                "download plan",
                extra=ctx(format_id=info.get("format_id"), ext=info.get("ext"), est_bytes=size,
                          required_bytes=required, height=height),
            )
            return [], info

    return _PlanPP()


def _cleanup_partials(dest_dir: Path, stem: str = "source") -> None:
    for p in dest_dir.glob(f"{stem}.*"):
        with contextlib.suppress(OSError):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()


_PARTIAL_SUFFIXES = (".part", ".ytdl", ".temp", ".tmp")
_UNMERGED_RE = re.compile(r"^source\.f[^.]+\.[^.]+$")  # source.f137.mp4 = a not-yet-merged format part


def _find_output(dest_dir: Path, info: dict[str, Any]) -> Path | None:
    for rd in info.get("requested_downloads") or []:
        fp = rd.get("filepath") if isinstance(rd, dict) else None
        if fp and Path(fp).is_file():
            return Path(fp)
    fp = info.get("filepath") or info.get("_filename")
    if fp and Path(fp).is_file():
        return Path(fp)
    candidates = [
        p for p in dest_dir.glob("source.*")
        if p.is_file()
        and not any(s in p.name for s in _PARTIAL_SUFFIXES)
        and not _UNMERGED_RE.match(p.name)
    ]
    candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
    return candidates[0] if candidates else None


def build_download_opts(dest_dir: Path, url: str, tracker: _DownloadTracker) -> dict[str, Any]:
    ffmpeg_dir = str(Path(get_settings().ffmpeg_bin).parent)
    return ytdlp_options(
        format=DOWNLOAD_FORMAT,
        format_sort=DOWNLOAD_FORMAT_SORT,
        merge_output_format="mp4/mkv",  # mkv only when the codecs cannot go into mp4
        outtmpl={"default": str(dest_dir / "source.%(ext)s")},
        ffmpeg_location=ffmpeg_dir,
        progress_hooks=[tracker.hook],
        postprocessor_hooks=[tracker.pp_hook],
        logger=_YtdlpLogger(url),
        retries=10,
        fragment_retries=10,
        continuedl=True,
        overwrites=False,
        writethumbnail=False,
        writesubtitles=False,
        writeinfojson=False,
        updatetime=False,
    )


def import_url(
    url: str,
    meta: SourceMetadata,
    dest_dir: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> Path:
    """Download the best available quality of an authorized video into ``dest_dir/source.<ext>``.

    Progress is the byte count of the selected formats (video + audio), then the merge phase.
    """
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    normalized = normalize_url(url)
    if meta.is_live:
        raise AppError(ErrorCode.UNSUPPORTED_SOURCE, "Live streams cannot be imported", details={"url": normalized})
    if token:
        token.raise_if_cancelled()
    # First gate with the metadata estimate; the exact plan is re-checked right before the download starts.
    ensure_disk_space(
        estimate_required_bytes(meta.filesize_approx, meta.duration, meta.height, merge=True), dest_dir
    )

    tracker = _DownloadTracker(token, progress)
    opts = build_download_opts(dest_dir, normalized, tracker)
    progress(0.0, "Starting download")
    started = time.monotonic()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.add_post_processor(_make_plan_pp(tracker, dest_dir), when="before_dl")
            info = ydl.extract_info(normalized, download=True)
    except AppError as err:
        if err.code != ErrorCode.INSUFFICIENT_DISK_SPACE:
            _cleanup_partials(dest_dir)
        raise
    except DownloadCancelled as exc:
        _cleanup_partials(dest_dir)
        if token is not None and token.cancelled:
            raise CancelledError() from exc
        raise map_ytdlp_error(exc, normalized) from exc
    except Exception as exc:
        if token is not None and token.cancelled:
            _cleanup_partials(dest_dir)
            raise CancelledError() from exc
        mapped = map_ytdlp_error(exc, normalized)
        if not mapped.recoverable:
            _cleanup_partials(dest_dir)  # keep .part files of recoverable failures so a retry can resume
        log.warning("download failed", extra=ctx(url=normalized, code=mapped.code.value, reason=str(exc)[:500]))
        raise mapped from exc

    if token is not None and token.cancelled:
        _cleanup_partials(dest_dir)
        raise CancelledError()
    if not isinstance(info, dict):
        raise AppError(ErrorCode.DOWNLOAD_FAILED, "yt-dlp returned no result", recoverable=True)
    if info.get("_type") in ("playlist", "multi_video"):
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        info = entries[0] if len(entries) == 1 else info
    out = _find_output(dest_dir, info)
    if out is None or out.stat().st_size == 0:
        raise AppError(
            ErrorCode.DOWNLOAD_FAILED, "The download finished but no media file was produced", recoverable=True,
            details={"dest_dir": str(dest_dir)},
        )
    progress(1.0, "Download complete")
    log.info("download finished", extra=ctx(url=normalized, path=str(out), bytes=out.stat().st_size,
                                            seconds=round(time.monotonic() - started, 1),
                                            format_id=info.get("format_id")))
    return out


# --------------------------------------------------------------------------- local import

def import_local(
    src: Path,
    dest_dir: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> Path:
    """Bring a local file into ``dest_dir/source<ext>``: hard link when possible, else chunked copy with progress."""
    src = Path(src)
    dest_dir = Path(dest_dir)
    if not src.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Source file '{src.name}' not found", details={"path": str(src)})
    dest_dir.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower() if src.suffix and len(src.suffix) <= 6 else ".mp4"
    dest = dest_dir / f"source{ext}"
    if token:
        token.raise_if_cancelled()
    if dest.exists():
        if dest.samefile(src):
            progress(1.0, "File already imported")
            return dest
        dest.unlink()
    total = src.stat().st_size

    try:
        os.link(src, dest)
        progress(1.0, "File linked")
        log.info("local import (hard link)", extra=ctx(src=str(src), dest=str(dest), bytes=total))
        return dest
    except OSError as exc:
        log.debug("hard link not possible, copying", extra=ctx(src=str(src), reason=str(exc)))

    ensure_disk_space(total, dest_dir)
    part = dest.with_name(dest.name + ".part")
    copied = 0
    last_emit = 0.0
    try:
        with src.open("rb") as fin, part.open("wb") as fout:
            while True:
                if token is not None and token.cancelled:
                    raise CancelledError()
                chunk = fin.read(COPY_CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                copied += len(chunk)
                now = time.monotonic()
                if total and now - last_emit >= _PROGRESS_MIN_INTERVAL:
                    last_emit = now
                    progress(copied / total, f"Copying: {copied / 1_048_576:.0f} / {total / 1_048_576:.0f} MB")
        os.replace(part, dest)
    except BaseException as exc:
        part.unlink(missing_ok=True)
        if isinstance(exc, AppError):
            raise
        if isinstance(exc, OSError):
            raise AppError(ErrorCode.INTERNAL, f"Could not copy the file: {exc.strerror or exc}",
                           details={"src": str(src)}) from exc
        raise
    with contextlib.suppress(OSError):
        shutil.copystat(src, dest)
    progress(1.0, "File copied")
    log.info("local import (copy)", extra=ctx(src=str(src), dest=str(dest), bytes=copied))
    return dest


# --------------------------------------------------------------------------- thumbnail

def _download_thumbnail(url: str, out: Path) -> bool:
    if not url.lower().startswith(("http://", "https://")):
        return False
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client, client.stream("GET", url) as resp:
            if resp.status_code != 200:
                log.info("thumbnail download failed", extra=ctx(url=url, status=resp.status_code))
                return False
            size = 0
            with out.open("wb") as f:
                for chunk in resp.iter_bytes(65536):
                    size += len(chunk)
                    if size > THUMB_MAX_BYTES:
                        log.info("thumbnail too large", extra=ctx(url=url))
                        return False
                    f.write(chunk)
        return size > 0
    except httpx.HTTPError as exc:
        log.info("thumbnail download failed", extra=ctx(url=url, reason=str(exc)[:200]))
        return False


_THUMB_SCALE = "scale=w='min(640,iw)':h=-2"


def make_source_thumbnail(media_path: Path, dest: Path, duration: float, thumbnail_url: str | None) -> Path:
    """Write a ≤640 px wide JPEG: the platform thumbnail (any format → jpg via FFmpeg) or a frame at 10 %."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if thumbnail_url:
        raw = dest.with_name(dest.stem + ".download")
        try:
            if _download_thumbnail(thumbnail_url, raw):
                run_ffmpeg(["-i", str(raw), "-frames:v", "1", "-vf", _THUMB_SCALE, "-q:v", "3", str(dest)])
                if dest.is_file() and dest.stat().st_size > 0:
                    return dest
        except AppError as exc:
            log.info("thumbnail conversion failed, grabbing a frame", extra=ctx(reason=exc.message))
        finally:
            raw.unlink(missing_ok=True)

    last_error: AppError | None = None
    times = [max(0.0, float(duration or 0.0) * 0.10), 0.0]
    for t in dict.fromkeys(times):
        try:
            run_ffmpeg([
                "-ss", f"{t:.3f}", "-i", str(media_path), "-frames:v", "1", "-vf", _THUMB_SCALE, "-q:v", "3",
                str(dest),
            ])
        except AppError as exc:
            last_error = exc
            continue
        if dest.is_file() and dest.stat().st_size > 0:
            return dest
    if last_error:
        raise last_error
    raise AppError(ErrorCode.FFMPEG_FAILED, "Could not extract a thumbnail frame", recoverable=True,
                   details={"path": str(media_path)})
