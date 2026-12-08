"""Scene detection over a low-resolution analysis proxy (ARCHITECTURE §4, §5 stage ``scenes``).

One proxy (``make_analysis_proxy``) serves both scene detection and visual analysis (``services/visual.py``):
small (320 px wide by default), low frame rate, no audio, so the whole video can be scanned frame by frame quickly
without ever holding more than one decoded frame in memory.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
from scenedetect import ContentDetector, SceneManager, open_video

from app.core.errors import AppError, CancelledError, ErrorCode
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.analysis import Scene, SceneList

log = logging.getLogger(__name__)

_PROGRESS_MIN_INTERVAL_S = 0.25


# --------------------------------------------------------------------------- proxy
def proxy_filter(width: int, fps: float) -> str:
    """FFmpeg video filter for the analysis proxy.

    Frame rate is reduced first (fewer frames to scale), then the picture is scaled to ``width`` taking the
    sample aspect ratio into account (so anamorphic sources become square-pixel), with an even height.
    """
    if width < 16 or width % 2:
        raise AppError(ErrorCode.VALIDATION, f"Proxy width must be an even number >= 16 (got {width})")
    if fps <= 0:
        raise AppError(ErrorCode.VALIDATION, f"Proxy fps must be > 0 (got {fps})")
    return (
        f"fps={fps:g},"
        f"scale=w={width}:h='max(2,trunc({width}*ih/(iw*sar)/2)*2)':flags=area,"
        "setsar=1,format=yuv420p"
    )


def make_analysis_proxy(
    media_path: Path,
    out: Path,
    width: int,
    fps: float,
    duration: float,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
) -> Path:
    """Encode a small silent H.264 proxy (``width`` px wide, ``fps`` fps) used by scene + visual analysis.

    Progress is FFmpeg's real ``out_time`` over ``duration``. The output is written to a temporary file and
    atomically renamed, so a cancelled/failed run never leaves a truncated proxy behind.
    """
    if not media_path.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Media file not found: {media_path}")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.stem}.partial{out.suffix or '.mp4'}")
    args = [
        "-i", str(media_path),
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-vf", proxy_filter(width, fps),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-tune", "fastdecode",
        "-g", str(max(1, round(fps * 10))),
        "-movflags", "+faststart",
        "-f", "mp4",
        str(tmp),
    ]  # fmt: skip
    started = time.monotonic()
    try:
        run_ffmpeg(args, duration=duration, token=token, progress=progress, message="Creating analysis proxy")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise AppError(ErrorCode.FFMPEG_FAILED, "FFmpeg produced an empty analysis proxy", recoverable=True)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    log.info(
        "analysis proxy created",
        extra=ctx(src=str(media_path), out=str(out), width=width, fps=fps,
                  seconds=round(time.monotonic() - started, 2), bytes=out.stat().st_size),
    )
    return out


# --------------------------------------------------------------------------- scene detection
class _ProgressContentDetector(ContentDetector):
    """``ContentDetector`` that also reports real progress (frames processed / total) and honours cancellation.

    ``SceneManager`` calls ``process_frame`` once per decoded frame, so this is the exact unit of work.
    Raising from here is safe: ``SceneManager.detect_scenes`` always joins its decode thread in a ``finally``.
    """

    def __init__(
        self,
        *,
        threshold: float,
        min_scene_len: int,
        total_frames: int,
        token: CancelToken | None,
        progress: ProgressFn,
    ) -> None:
        super().__init__(threshold=threshold, min_scene_len=min_scene_len)
        self._total = max(1, total_frames)
        self._token = token
        self._progress = progress
        self._done = 0
        self._last_report = 0.0
        self.manager: SceneManager | None = None

    def process_frame(self, timecode: Any, frame_img: np.ndarray) -> list[Any]:
        if self._token is not None and self._token.cancelled:
            if self.manager is not None:
                self.manager.stop()
            raise CancelledError()
        cuts = super().process_frame(timecode, frame_img)
        self._done += 1
        now = time.monotonic()
        if now - self._last_report >= _PROGRESS_MIN_INTERVAL_S:
            self._last_report = now
            self._progress(min(0.99, self._done / self._total), "Detecting scenes")
        return list(cuts)


def scenes_from_cuts(cut_times: list[float], duration: float, min_scene_s: float = 0.0) -> list[Scene]:
    """Build contiguous scenes covering exactly ``[0, duration]`` from cut times (unsorted / noisy allowed).

    Cuts outside ``(0, duration)`` and cuts that would create a scene shorter than ``min_scene_s`` at the very
    end are dropped.
    """
    if duration <= 0:
        return []
    cuts = sorted({round(c, 3) for c in cut_times if 0.0 < c < duration})
    bounds = [0.0]
    for c in cuts:
        if c - bounds[-1] > 1e-3:
            bounds.append(c)
    if len(bounds) > 1 and duration - bounds[-1] < max(min_scene_s, 1e-3):
        bounds.pop()
    bounds.append(duration)
    return [Scene(index=i, start=round(bounds[i], 3), end=round(bounds[i + 1], 3)) for i in range(len(bounds) - 1)]


def detect_scenes(
    proxy: Path,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    threshold: float = 27.0,
    min_scene_s: float = 1.0,
    *,
    duration: float | None = None,
) -> SceneList:
    """Detect hard cuts with PySceneDetect's ``ContentDetector`` over the analysis proxy.

    Returns contiguous scenes covering ``[0, duration]``. ``duration`` (optional, keyword-only) is the source
    duration; when omitted the proxy's own duration is used. The proxy and the source can differ by a frame or
    two, so passing the source duration makes the last scene end exactly where the source ends.
    """
    if not proxy.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Analysis proxy not found: {proxy}")
    try:
        video = open_video(str(proxy), backend="opencv")
    except Exception as exc:  # PySceneDetect raises various IOError/VideoOpenFailure subclasses
        raise AppError(ErrorCode.INVALID_MEDIA, f"Cannot open analysis proxy: {exc}") from exc

    fps = float(video.frame_rate)
    if fps <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "Analysis proxy reports an invalid frame rate")
    total_frames = int(video.duration.frame_num) if video.duration is not None else 0
    proxy_duration = total_frames / fps if total_frames else 0.0
    min_len_frames = max(1, round(min_scene_s * fps))

    detector = _ProgressContentDetector(
        threshold=threshold, min_scene_len=min_len_frames, total_frames=total_frames, token=token, progress=progress
    )
    manager = SceneManager()
    manager.auto_downscale = False  # proxy is already tiny
    detector.manager = manager
    manager.add_detector(detector)

    started = time.monotonic()
    try:
        processed = manager.detect_scenes(video=video)
    except AppError:
        raise
    except Exception as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, f"Scene detection failed: {exc}", recoverable=True) from exc
    if token is not None:
        token.raise_if_cancelled()

    cut_times = [float(start.seconds) for start, _end in manager.get_scene_list(start_in_scene=True)[1:]]
    if not total_frames:  # container without a frame count: fall back to what was actually decoded
        proxy_duration = processed / fps
    end = float(duration) if duration and duration > 0 else proxy_duration
    if end <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "Analysis proxy has no decodable frames")
    scenes = scenes_from_cuts(cut_times, end, min_scene_s=min(min_scene_s, 0.5))
    progress(1.0, "Detecting scenes")
    log.info(
        "scenes detected",
        extra=ctx(proxy=str(proxy), frames=processed, cuts=len(cut_times), scenes=len(scenes),
                  threshold=threshold, seconds=round(time.monotonic() - started, 2)),
    )
    return SceneList(detector="content", threshold=threshold, scenes=scenes)
