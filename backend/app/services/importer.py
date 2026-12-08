"""Video import: authorized yt-dlp download with real byte progress, local file import, disk checks, thumbnails.

Synchronous on purpose (the pipeline calls these through ``asyncio.to_thread``). Never passes cookies, credentials
or geo-bypass options to yt-dlp.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode, FFmpegError
from app.core.paths import data_dir, disk_free_bytes
from app.core.proc import CancelToken, ProgressFn, _ffmpeg_slots, noop_progress, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.composition import SourceRangeMap, TimeRange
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


# --------------------------------------------------------------------------- partial imports (source ranges, §16.7)
#
# How the work ↔ original map is made exact without re-encoding:
#
# 1. Every piece is cut so that it starts on a video KEYFRAME K (≤ the requested start, never before the end of
#    the previous piece). Stream-copying from a keyframe is lossless and starts exactly at K.
# 2. Audio packets before K are dropped (``-copypriorss 0``), so the piece's timeline starts at K for every stream
#    (the first audio packet starts ≤ one audio frame, ~21-23 ms, after K).
# 3. For URLs, ffmpeg reads each range straight from the format URLs resolved by yt-dlp (the same command
#    yt-dlp's FFmpegFD builds for ``download_ranges``) with ``-copyts`` so the downloaded packets keep their
#    ORIGINAL timestamps; the audio input starts ``_AUDIO_PAD_S`` earlier so a keyframe ≤ the range start has
#    audio. Keyframe positions are then read from the downloaded piece with ffprobe.
# 4. Pieces are joined with the concat demuxer (video stream copy, explicit per-piece ``duration`` = measured
#    video span) and the audio is re-encoded to AAC with ``aresample=async`` so tiny gaps at the joins (< one audio
#    frame) are filled with silence instead of shifting the rest of the audio track.
# 5. The result is verified (video starts at 0, a keyframe at every join, total duration); if stream copy is not
#    possible (codec not MP4-compatible, mixed piece methods) or verification fails, the pieces are re-encoded
#    (VideoToolbox when available). Pieces with no usable keyframe are cut by precise re-encode.

RANGE_DOWNLOAD_FRACTION = 0.85  # URL: byte-measured download phase; then cutting (→ 0.9) and joining (→ 1.0)
RANGE_CUT_END = 0.90
LOCAL_CUT_FRACTION = 0.80  # local: cutting phase; then joining
_AUDIO_PAD_S = 10.0
_KEYFRAME_SEARCH_S = 30.0
_MIN_PIECE_S = 1.0
_HTTP_CHUNK = 10 * 1024 * 1024  # ranged HTTP requests (unchunked requests are throttled to ~real time by YouTube)
_JOIN_TOLERANCE_S = 0.01
_TOTAL_TOLERANCE_S = 0.25
_RANGE_PROTOCOLS = {"http", "https", "m3u8", "m3u8_native"}
MP4_VIDEO_CODECS = {"h264", "hevc", "av1", "vp9", "mpeg4"}
MP4_AUDIO_CODECS = {"aac", "mp3", "opus", "ac3", "eac3", "alac", "flac"}
_AUDIO_JOIN_FILTER = "aresample=async=1:min_hard_comp=0.01:first_pts=0"
# Pieces whose audio cannot be stream-copied get lossless FLAC (no encoder priming → the audio starts at 0 like
# the video; the join re-encodes the audio to AAC once).
_PIECE_AUDIO_ENCODE = ["-c:a", "flac"]


@dataclass
class _StreamsInfo:
    start_time: float
    duration: float
    video_codec: str | None
    audio_codec: str | None
    height: int | None
    video_bitrate: int | None

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None


@dataclass
class _Piece:
    path: Path
    orig_start: float  # original time of the piece's t = 0
    duration: float  # measured video span (declared to the concat demuxer)
    method: str  # "copy" | "reencode"


def _ffprobe(args: list[str], token: CancelToken | None) -> dict[str, Any]:
    binary = get_settings().ffprobe_bin
    try:
        res = run_command([binary, "-v", "error", "-of", "json", *args], token=token, timeout=300)
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.FFMPEG_MISSING, f"ffprobe not found at '{binary}'") from exc
    if res.returncode != 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "ffprobe could not read the media",
                       details={"stderr": (res.stderr or "")[-2000:], "args": args[-1:]})
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, "ffprobe returned invalid output") from exc
    return data if isinstance(data, dict) else {}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _streams_info(path: Path, token: CancelToken | None) -> _StreamsInfo:
    data = _ffprobe(["-show_entries", "format=start_time,duration:stream=index,codec_type,codec_name,height,"
                     "bit_rate,start_time:stream_disposition=attached_pic", str(path)], token)
    video = audio = None
    for s in data.get("streams") or []:
        if not isinstance(s, dict):
            continue
        if s.get("codec_type") == "video" and video is None and not (s.get("disposition") or {}).get("attached_pic"):
            video = s
        elif s.get("codec_type") == "audio" and audio is None:
            audio = s
    if video is None:
        raise AppError(ErrorCode.NO_VIDEO_STREAM, "The file has no video stream", details={"path": str(path)})
    fmt = data.get("format") or {}
    height = _num(video.get("height"))
    bitrate = _num(video.get("bit_rate"))
    return _StreamsInfo(
        start_time=_num(fmt.get("start_time")) or 0.0,
        duration=_num(fmt.get("duration")) or 0.0,
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name") if audio else None,
        height=int(height) if height else None,
        video_bitrate=int(bitrate) if bitrate else None,
    )


def _packets(path: Path, stream: str, token: CancelToken | None,
             interval: tuple[float, float] | None = None) -> list[tuple[float, float, bool]]:
    """``(pts, duration, is_keyframe)`` of the packets of ``stream`` ("v:0" / "a:0"), optionally only around
    ``interval`` (absolute timestamps; ffprobe starts reading at the keyframe before the interval start)."""
    args = ["-select_streams", stream, "-show_entries", "packet=pts_time,duration_time,flags"]
    if interval is not None:
        args += ["-read_intervals", f"{max(0.0, interval[0]):.3f}%{interval[1]:.3f}"]
    data = _ffprobe([*args, str(path)], token)
    out: list[tuple[float, float, bool]] = []
    for p in data.get("packets") or []:
        pts = _num(p.get("pts_time"))
        if pts is None:
            continue
        out.append((pts, _num(p.get("duration_time")) or 0.0, "K" in str(p.get("flags") or "")))
    return out


def choose_cut_keyframe(keyframes: Sequence[float], want: float, lower: float) -> float | None:
    """Keyframe where a stream-copied piece should start: the last keyframe in ``[lower, want]`` (closest to the
    requested start without overlapping the previous piece / audio-less pre-roll), else the first one after
    ``lower``; ``None`` when there is no keyframe at or after ``lower``."""
    eps = 1e-6
    before = [k for k in keyframes if lower - eps <= k <= want + eps]
    if before:
        return max(before)
    after = [k for k in keyframes if k >= lower - eps]
    return min(after) if after else None


def _measure_piece(path: Path, token: CancelToken | None) -> tuple[float, float]:
    """``(format start_time, video span from the format start)`` of a cut piece (what the concat demuxer uses)."""
    info = _streams_info(path, token)
    tail_from = info.start_time + max(0.0, info.duration - 15.0)
    pk = _packets(path, "v:0", token, (tail_from, info.start_time + info.duration + 60.0))
    if not pk:
        raise AppError(ErrorCode.FFMPEG_FAILED, "A cut piece contains no video", recoverable=True,
                       details={"path": str(path)})
    v_end = max(p + d for p, d, _ in pk)
    return info.start_time, v_end - info.start_time


def _encoder() -> str:
    from app.services.rendering import choose_encoder

    return choose_encoder(get_settings().prefer_hw_encoder)


def _video_encode_args(encoder: str, kbps: int) -> list[str]:
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    return ["-c:v", encoder, "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.5)}k", "-bufsize",
            f"{kbps * 2}k", "-pix_fmt", "yuv420p"]


def _target_kbps(info: _StreamsInfo) -> int:
    if info.video_bitrate:
        return max(1500, int(info.video_bitrate / 1000 * 1.25))
    return estimate_bitrate_kbps(info.height)


def _cut_copy(src: Path, start_abs: float, end_abs: float, out: Path, *, info: _StreamsInfo,
              token: CancelToken | None, progress: ProgressFn) -> None:
    args = ["-seek_timestamp", "1", "-ss", f"{start_abs:.6f}", "-i", str(src), "-map", "0:v:0"]
    if info.has_audio:
        args += ["-map", "0:a:0"]
    args += ["-t", f"{end_abs - start_abs:.6f}", "-c:v", "copy"]
    if info.has_audio:
        args += ["-c:a", "copy"] if info.audio_codec in MP4_AUDIO_CODECS else _PIECE_AUDIO_ENCODE
    args += ["-copypriorss", "0", "-map_metadata", "-1", "-map_chapters", "-1", "-f", "mp4", str(out)]
    run_ffmpeg(args, duration=end_abs - start_abs, token=token, progress=progress)


def _cut_reencode(src: Path, start_abs: float, end_abs: float, out: Path, *, info: _StreamsInfo,
                  token: CancelToken | None, progress: ProgressFn) -> None:
    args = ["-seek_timestamp", "1", "-ss", f"{start_abs:.6f}", "-i", str(src), "-map", "0:v:0"]
    if info.has_audio:
        args += ["-map", "0:a:0"]
    args += ["-t", f"{end_abs - start_abs:.6f}", *_video_encode_args(_encoder(), _target_kbps(info))]
    if info.has_audio:
        args += _PIECE_AUDIO_ENCODE
    args += ["-map_metadata", "-1", "-map_chapters", "-1", "-f", "mp4", str(out)]
    run_ffmpeg(args, duration=end_abs - start_abs, token=token, progress=progress)


def _cut_piece(src: Path, want_abs: float, end_abs: float, lower_abs: float, out: Path, *, info: _StreamsInfo,
               zero_abs: float, token: CancelToken | None, progress: ProgressFn,
               allow_copy: bool = True) -> _Piece:
    """Cut ``[want_abs, end_abs]`` of ``src`` (absolute timestamps; ``zero_abs`` = timestamp of original t=0) into
    ``out``, never starting before ``lower_abs``. Stream copy from a keyframe when possible, else precise re-encode.
    Returns the piece with its MEASURED original start and video span."""
    base: float | None = None
    method = "reencode"
    if allow_copy and info.video_codec in MP4_VIDEO_CODECS:
        pk = _packets(src, "v:0", token, (max(lower_abs, want_abs - _KEYFRAME_SEARCH_S), want_abs + 1.0))
        key = choose_cut_keyframe([p for p, _, k in pk if k], want_abs, lower_abs)
        if key is not None and key <= end_abs - _MIN_PIECE_S:
            base, method = key, "copy"
    if base is None:
        base = max(want_abs, lower_abs)
        _cut_reencode(src, base, end_abs, out, info=info, token=token, progress=progress)
    else:
        _cut_copy(src, base, end_abs, out, info=info, token=token, progress=progress)
    fmt_start, span = _measure_piece(out, token)
    if span <= 0:
        raise AppError(ErrorCode.FFMPEG_FAILED, "A cut piece is empty", recoverable=True,
                       details={"start": want_abs, "end": end_abs})
    # The piece's timestamps are (absolute - base); the concat demuxer maps the piece's format start to its offset.
    return _Piece(path=out, orig_start=base - zero_abs + fmt_start, duration=span, method=method)


def _concat_list(pieces: Sequence[_Piece], list_path: Path) -> None:
    lines = []
    for p in pieces:
        escaped = str(p.path).replace("'", "'\\''")
        lines.append(f"file '{escaped}'\nduration {p.duration:.6f}\n")
    list_path.write_text("".join(lines), encoding="utf-8")


def _join_pieces(pieces: Sequence[_Piece], out: Path, *, has_audio: bool, reencode: bool,
                 info: _StreamsInfo, token: CancelToken | None, progress: ProgressFn) -> None:
    list_path = out.with_name(out.stem + ".concat.txt")
    _concat_list(pieces, list_path)
    total = sum(p.duration for p in pieces)
    args = ["-f", "concat", "-safe", "0", "-i", str(list_path), "-map", "0:v:0"]
    if has_audio:
        args += ["-map", "0:a:0"]
    args += _video_encode_args(_encoder(), _target_kbps(info)) if reencode else ["-c:v", "copy"]
    if has_audio:
        args += ["-c:a", "aac", "-b:a", "192k", "-af", _AUDIO_JOIN_FILTER]
    args += ["-movflags", "+faststart", "-f", "mp4", str(out)]
    try:
        run_ffmpeg(args, duration=total, token=token, progress=progress)
    finally:
        list_path.unlink(missing_ok=True)


def verify_joined(path: Path, maps: Sequence[SourceRangeMap], *, check_keyframes: bool,
                  token: CancelToken | None = None) -> str | None:
    """Check that the joined media matches ``maps``; returns a problem description or ``None``."""
    expected = maps[-1].work_start + maps[-1].duration if maps else 0.0
    first = _packets(path, "v:0", token, (0.0, 1.0))
    if not first or abs(min(p for p, _, _ in first)) > _JOIN_TOLERANCE_S:
        return "the joined video does not start at 0"
    tail = _packets(path, "v:0", token, (max(0.0, expected - 10.0), expected + 60.0))
    v_end = max((p + d for p, d, _ in tail), default=0.0)
    if abs(v_end - expected) > _TOTAL_TOLERANCE_S:
        return f"joined duration {v_end:.3f}s differs from the pieces ({expected:.3f}s)"
    if check_keyframes:
        for m in maps[1:]:
            pk = _packets(path, "v:0", token, (m.work_start - 1.0, m.work_start + 0.5))
            if not any(k and abs(p - m.work_start) <= _JOIN_TOLERANCE_S for p, _, k in pk):
                return f"no keyframe at the join {m.work_start:.3f}s"
    return None


def _assemble(pieces: list[_Piece], dest_dir: Path, *, info: _StreamsInfo, token: CancelToken | None,
              progress: ProgressFn) -> tuple[Path, list[SourceRangeMap]]:
    """Join the pieces into ``dest_dir/source.mp4`` (stream copy, verified; re-encode fallback)."""
    from app.services.source_ranges import build_maps

    maps = build_maps([(p.orig_start, p.duration) for p in pieces])
    final = dest_dir / "source.mp4"
    part = dest_dir / "source.joining.mp4"
    methods = {p.method for p in pieces}
    copy_ok = len(methods) == 1
    if copy_ok:
        try:
            _join_pieces(pieces, part, has_audio=info.has_audio, reencode=False, info=info, token=token,
                         progress=_with_message(progress, "Joining the selected parts"))
            problem = verify_joined(part, maps, check_keyframes=methods == {"copy"}, token=token)
        except CancelledError:
            raise
        except AppError as exc:
            problem = exc.message
        if problem is None:
            os.replace(part, final)
            return final, maps
        log.warning("stream-copy join rejected, re-encoding", extra=ctx(reason=problem))
        part.unlink(missing_ok=True)
    _join_pieces(pieces, part, has_audio=info.has_audio, reencode=True, info=info, token=token,
                 progress=_with_message(progress, "Re-encoding the selected parts"))
    problem = verify_joined(part, maps, check_keyframes=False, token=token)
    if problem is not None:
        part.unlink(missing_ok=True)
        raise AppError(ErrorCode.FFMPEG_FAILED, f"Could not join the selected parts: {problem}", recoverable=True)
    os.replace(part, final)
    return final, maps


RANGES_SIDECAR = "source.ranges.json"


def _write_sidecar(dest_dir: Path, ranges: Sequence[TimeRange], maps: Sequence[SourceRangeMap]) -> None:
    from app.core.paths import atomic_write_text

    atomic_write_text(dest_dir / RANGES_SIDECAR, json.dumps({
        "version": 1,
        "ranges": [[r.start, r.end] for r in ranges],
        "maps": [m.model_dump() for m in maps],
    }))


def saved_range_maps(dest_dir: Path, ranges: Sequence[TimeRange], duration: float | None) -> list[SourceRangeMap] | None:
    """Maps of a previous partial import in ``dest_dir`` when ``source.mp4`` exists and was made from the same
    (normalised) ranges, else ``None`` — lets a resumed pipeline skip the import and still get the map."""
    from app.services.source_ranges import normalize_ranges

    sidecar = Path(dest_dir) / RANGES_SIDECAR
    if not (Path(dest_dir) / "source.mp4").is_file():
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        norm = normalize_ranges(ranges, duration)
        if data.get("version") != 1 or data.get("ranges") != [[r.start, r.end] for r in norm]:
            return None
        return [SourceRangeMap.model_validate(m) for m in data.get("maps") or []] or None
    except (OSError, ValueError, AppError, AttributeError):
        return None


def _with_message(progress: ProgressFn, message: str) -> ProgressFn:
    def _p(fraction: float, _message: str = "") -> None:
        progress(fraction, message)

    return _p


def _sub_progress(progress: ProgressFn, lo: float, hi: float) -> ProgressFn:
    def _p(fraction: float, message: str = "") -> None:
        progress(lo + (hi - lo) * max(0.0, min(1.0, fraction)), message)

    return _p


def _remove_previous_outputs(dest_dir: Path) -> None:
    for p in dest_dir.glob("source.*"):
        with contextlib.suppress(OSError):
            p.unlink()


def import_local_ranges(
    src: Path,
    ranges: Sequence[TimeRange],
    dest_dir: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> tuple[Path, list[SourceRangeMap]]:
    """Import only ``ranges`` (original time) of a local file into ``dest_dir/source.mp4``.

    Returns the media path and the measured work ↔ original map (offset error < 1 ms for stream-copied pieces,
    ≤ 1 frame for re-encoded ones). Empty/whole-video ranges fall back to :func:`import_local` and ``[]``.
    """
    from app.services.source_ranges import normalize_ranges, selected_duration

    src = Path(src)
    dest_dir = Path(dest_dir)
    if not src.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Source file '{src.name}' not found", details={"path": str(src)})
    info = _streams_info(src, token)
    norm = normalize_ranges(ranges, info.duration or None)
    if not norm:
        return import_local(src, dest_dir, token, progress), []
    dest_dir.mkdir(parents=True, exist_ok=True)
    sel = selected_duration(norm)
    ratio = min(1.0, sel / info.duration) if info.duration else 1.0
    ensure_disk_space(int(src.stat().st_size * ratio * SIZE_MARGIN * 2.0), dest_dir)
    work = dest_dir / ".pieces"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    started = time.monotonic()
    try:
        _remove_previous_outputs(dest_dir)
        pieces: list[_Piece] = []
        lower = info.start_time
        done = 0.0
        for i, r in enumerate(norm):
            if token:
                token.raise_if_cancelled()
            a, b = info.start_time + r.start, info.start_time + r.end
            length = b - a
            msg = f"Cutting part {i + 1}/{len(norm)}"
            sub = _sub_progress(progress, LOCAL_CUT_FRACTION * done / sel,
                                LOCAL_CUT_FRACTION * (done + length) / sel)
            piece = _cut_piece(src, a, b, lower, work / f"piece_{i:02d}.mp4", info=info,
                               zero_abs=info.start_time, token=token,
                               progress=_with_message(sub, msg))
            pieces.append(piece)
            lower = info.start_time + piece.orig_start + piece.duration
            done += length
        out, maps = _assemble(pieces, dest_dir, info=info, token=token,
                              progress=_sub_progress(progress, LOCAL_CUT_FRACTION, 1.0))
        _write_sidecar(dest_dir, norm, maps)
    except BaseException:
        _remove_previous_outputs(dest_dir)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    progress(1.0, "Selected parts imported")
    log.info("local ranges imported", extra=ctx(src=str(src), dest=str(out), pieces=len(maps),
                                                 methods=[p.method for p in pieces],
                                                 seconds=round(time.monotonic() - started, 1)))
    return out, maps


# ---- URL ranges

class _RangeProgress:
    """Byte-measured progress of the range downloads (ffmpeg ``total_size``) across all pieces."""

    def __init__(self, expected: list[int], progress: ProgressFn) -> None:
        self.expected = expected
        self.total_expected = sum(expected)
        self.done = 0  # bytes of finished pieces
        self.progress = progress
        self.last_fraction = 0.0
        self.last_emit = 0.0

    def update(self, index: int, current: int, out_time_fraction: float | None) -> None:
        n = len(self.expected)
        if self.total_expected > 0:
            fraction = (self.done + min(current, self.expected[index])) / self.total_expected
        elif out_time_fraction is not None:  # no size estimate: measured output time instead
            fraction = (index + out_time_fraction) / n
        else:
            return
        fraction = max(self.last_fraction, min(fraction, 0.999))
        now = time.monotonic()
        if now - self.last_emit < _PROGRESS_MIN_INTERVAL:
            self.last_fraction = fraction
            return
        self.last_fraction, self.last_emit = fraction, now
        mb = (self.done + current) / 1_048_576
        self.progress(fraction * RANGE_DOWNLOAD_FRACTION, f"Downloading part {index + 1}/{n}: {mb:.0f} MB")

    def finish_piece(self, index: int, size: int) -> None:
        self.done += max(size, self.expected[index])
        n = len(self.expected)
        fraction = max(self.last_fraction, (index + 1) / n if self.total_expected <= 0
                       else min(1.0, self.done / self.total_expected))
        self.last_fraction = fraction
        self.progress(fraction * RANGE_DOWNLOAD_FRACTION, f"Downloaded part {index + 1}/{n}")


def _run_ffmpeg_kv(args: Sequence[str], *, token: CancelToken | None,
                   on_update: Callable[[dict[str, str]], None]) -> None:
    """Run FFmpeg with ``-progress pipe:1`` and pass every progress block (key → value) to ``on_update``."""
    binary = get_settings().ffmpeg_bin
    cmd = [binary, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args]
    stderr_tail: deque[str] = deque(maxlen=60)
    with _ffmpeg_slots:
        if token:
            token.raise_if_cancelled()
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    start_new_session=True)
        except FileNotFoundError as exc:
            raise AppError(ErrorCode.FFMPEG_MISSING, f"FFmpeg not found at '{binary}'") from exc
        if token:
            token.register(proc.pid)

        def _drain() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_tail.append(line.rstrip())

        t = threading.Thread(target=_drain, daemon=True)
        t.start()
        block: dict[str, str] = {}
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                key, sep, value = line.strip().partition("=")
                if not sep:
                    continue
                block[key] = value
                if key == "progress":
                    on_update(block)
                    block = {}
            rc = proc.wait()
        finally:
            if token:
                token.unregister(proc.pid)
            t.join(timeout=2)
    if token and token.cancelled:
        raise CancelledError()
    if rc != 0:
        tail = "\n".join(stderr_tail)
        raise FFmpegError(f"FFmpeg failed (exit {rc}): {tail.splitlines()[-1] if tail else 'unknown error'}",
                          stderr_tail=tail, cmd=[str(c) for c in cmd])


def _has_video(fmt: dict[str, Any]) -> bool:
    return str(fmt.get("vcodec") or "none") != "none"


def _has_audio_fmt(fmt: dict[str, Any]) -> bool:
    return str(fmt.get("acodec") or "none") != "none"


def _range_inputs(info: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(video format, audio format or None) to read the ranges from; raises when ffmpeg cannot seek them."""
    fmts = requested_formats(info)
    video = next((f for f in fmts if _has_video(f)), None)
    audio = next((f for f in fmts if _has_audio_fmt(f)), None)
    if video is None or not video.get("url"):
        raise AppError(ErrorCode.UNSUPPORTED_SOURCE, "No downloadable video stream for a partial import")
    for f in (video, audio):
        if f is not None and str(f.get("protocol") or "https") not in _RANGE_PROTOCOLS:
            raise AppError(
                ErrorCode.UNSUPPORTED_SOURCE,
                "This source cannot be downloaded partially; import the whole video instead",
                details={"protocol": f.get("protocol"), "format_id": f.get("format_id")},
            )
    return video, audio


def _input_args(fmt: dict[str, Any], start: float, length: float, info: dict[str, Any]) -> list[str]:
    args: list[str] = []
    headers = fmt.get("http_headers") or info.get("http_headers") or {}
    if headers:
        args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    if str(fmt.get("protocol") or "https") in ("http", "https"):
        args += ["-request_size", str(_HTTP_CHUNK), "-reconnect", "1", "-reconnect_on_network_error", "1",
                 "-reconnect_delay_max", "10", "-rw_timeout", "30000000"]
    return [*args, "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(fmt["url"])]


def _download_range(info: dict[str, Any], video: dict[str, Any], audio: dict[str, Any] | None, start: float,
                    end: float, audio_start: float, out: Path, *, token: CancelToken | None,
                    on_bytes: Callable[[int, float | None], None]) -> None:
    """Download ``[start, end]`` (original time) of the selected formats into ``out`` keeping the original
    timestamps (``-copyts``); the audio starts at ``audio_start`` (≤ start)."""
    args = _input_args(video, start, end - start, info)
    maps = ["-map", "0:v:0"]
    if audio is not None:
        args += _input_args(audio, audio_start, end - audio_start, info)
        maps += ["-map", "1:a:0"]
    args += [*maps, "-c", "copy", "-copyts", "-f", "mp4", str(out)]
    length = end - audio_start

    def _update(block: dict[str, str]) -> None:
        size = int(_num(block.get("total_size")) or 0)
        us = _num(block.get("out_time_us"))
        frac = None
        if us is not None and length > 0:
            frac = max(0.0, min(1.0, (us / 1_000_000 - audio_start) / length))
        on_bytes(size, frac)

    try:
        _run_ffmpeg_kv(args, token=token, on_update=_update)
    except FFmpegError as exc:
        tail = str(exc.details.get("stderr") or "")
        raise AppError(
            ErrorCode.DOWNLOAD_FAILED,
            "Could not download the selected part of the video; retry (the video site may have refused it)",
            recoverable=True, details={"reason": tail[-500:], "start": start, "end": end},
        ) from exc


def import_url_ranges(
    url: str,
    meta: SourceMetadata,
    ranges: Sequence[TimeRange],
    dest_dir: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> tuple[Path, list[SourceRangeMap]]:
    """Download only ``ranges`` (original time) of an authorized video into ``dest_dir/source.mp4``.

    Each range is read by ffmpeg directly from the format URLs that yt-dlp resolves (same format selection as
    :func:`import_url`, no re-encoding of the video), cut on a keyframe and joined; the returned map holds the
    measured original start of every piece. Empty/whole-video ranges fall back to :func:`import_url` and ``[]``.
    Progress: downloaded bytes of all pieces (vs. the size estimate of the selected duration), then cut + join.
    """
    from app.services.metadata import extract_ytdlp_info, format_size
    from app.services.source_ranges import normalize_ranges, selected_duration

    dest_dir = Path(dest_dir)
    normalized = normalize_url(url)
    if meta.is_live:
        raise AppError(ErrorCode.UNSUPPORTED_SOURCE, "Live streams cannot be imported", details={"url": normalized})
    norm = normalize_ranges(ranges, meta.duration)
    if not norm:
        return import_url(url, meta, dest_dir, token, progress), []
    if token:
        token.raise_if_cancelled()
    dest_dir.mkdir(parents=True, exist_ok=True)
    progress(0.0, "Resolving the video formats")
    info = extract_ytdlp_info(normalized, token)
    duration = float(info.get("duration") or meta.duration or 0.0)
    video, audio = _range_inputs(info)

    # Plan: per range, the video is read from `start` and the audio from `start - pad` (never before the previous
    # range's end) so that a keyframe ≤ start also has audio.
    plan: list[tuple[float, float, float]] = []
    prev_end = 0.0
    for r in norm:
        a_start = max(prev_end, r.start - _AUDIO_PAD_S) if audio is not None else r.start
        plan.append((r.start, r.end, a_start))
        prev_end = r.end
    expected: list[int] = []
    for start, end, a_start in plan:
        piece_bytes = 0
        for fmt, s in ((video, start), (audio, a_start)):
            if fmt is None:
                continue
            size = format_size(fmt, duration)
            if not size or not duration:
                piece_bytes = 0
                break
            piece_bytes += int(size * (end - s) / duration)
        expected.append(piece_bytes)
    if all(expected):
        required = int(sum(expected) * SIZE_MARGIN * 3)
    else:
        required = int(estimate_bitrate_kbps(meta.height) * 125 * selected_duration(norm) * SIZE_MARGIN * 3)
    ensure_disk_space(required, dest_dir)
    if not all(expected):
        expected = [0] * len(plan)

    work = dest_dir / ".pieces"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    tracker = _RangeProgress(expected, progress)
    started = time.monotonic()
    try:
        _remove_previous_outputs(dest_dir)
        raws: list[Path] = []
        for i, (start, end, a_start) in enumerate(plan):
            raw = work / f"raw_{i:02d}.mp4"
            _download_range(info, video, audio, start, end, a_start, raw, token=token,
                            on_bytes=functools.partial(tracker.update, i))
            if not raw.is_file() or raw.stat().st_size == 0:
                raise AppError(ErrorCode.DOWNLOAD_FAILED, "A selected part was downloaded empty", recoverable=True,
                               details={"start": start, "end": end})
            tracker.finish_piece(i, raw.stat().st_size)
            raws.append(raw)

        pieces: list[_Piece] = []
        lower = 0.0
        n = len(plan)
        for i, ((start, end, _a), raw) in enumerate(zip(plan, raws, strict=True)):
            if token:
                token.raise_if_cancelled()
            raw_info = _streams_info(raw, token)
            first_audio = 0.0
            if raw_info.has_audio:
                apk = _packets(raw, "a:0", token, (0.0, raw_info.start_time + 1.0))
                first_audio = min((p for p, _, _ in apk), default=0.0)
            lo = RANGE_DOWNLOAD_FRACTION + (RANGE_CUT_END - RANGE_DOWNLOAD_FRACTION) * i / n
            hi = RANGE_DOWNLOAD_FRACTION + (RANGE_CUT_END - RANGE_DOWNLOAD_FRACTION) * (i + 1) / n
            sub = _sub_progress(progress, lo, hi)
            msg = f"Cutting part {i + 1}/{n}"
            piece = _cut_piece(raw, start, end, max(lower, first_audio), work / f"piece_{i:02d}.mp4",
                               info=raw_info, zero_abs=0.0, token=token,
                               progress=_with_message(sub, msg))
            raw.unlink(missing_ok=True)
            pieces.append(piece)
            lower = piece.orig_start + piece.duration
        joined_info = _streams_info(pieces[0].path, token)
        out, maps = _assemble(pieces, dest_dir, info=joined_info, token=token,
                              progress=_sub_progress(progress, RANGE_CUT_END, 1.0))
        _write_sidecar(dest_dir, norm, maps)
    except BaseException as exc:
        _remove_previous_outputs(dest_dir)
        if token is not None and token.cancelled and not isinstance(exc, CancelledError):
            raise CancelledError() from exc
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    progress(1.0, "Selected parts downloaded")
    log.info("url ranges imported", extra=ctx(url=normalized, dest=str(out), pieces=len(maps),
                                               methods=[p.method for p in pieces],
                                               maps=[m.model_dump() for m in maps],
                                               seconds=round(time.monotonic() - started, 1)))
    return out, maps
