"""Brand assets (watermark images, intro/outro images or videos) stored under ``data/assets/<id>/``.

* Accepted: images ``png / jpg / jpeg / webp`` (≤ 25 MB, ≤ 8192 px per side) and ``svg`` only when the FFmpeg
  build can decode SVG (librsvg): it is rasterized to PNG at upload. Otherwise SVG is rejected with a clear
  message (the default Homebrew ``ffmpeg-full`` has no librsvg). Videos ``mp4 / mov / webm`` (≤ 500 MB).
* Every file is validated with ffprobe (``settings.ffprobe_bin``): images must decode as png/jpeg/webp, videos
  must have a video stream and a positive duration. Width / height / duration are stored.
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.paths import data_dir
from app.core.proc import CancelToken, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.models.tables import Asset
from app.schemas.composition import AssetRead

log = logging.getLogger(__name__)

AssetKind = Literal["image", "video"]

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
SVG_EXT = ".svg"
VIDEO_EXTS = frozenset({".mp4", ".mov", ".webm"})
IMAGE_MAX_BYTES = 25 * 1024 * 1024
VIDEO_MAX_BYTES = 500 * 1024 * 1024
MAX_IMAGE_SIDE = 8192
IMAGE_CODECS = frozenset({"png", "apng", "mjpeg", "webp", "jpegls"})
SVG_RASTER_WIDTH = 1024

SVG_UNSUPPORTED_MESSAGE = (
    "SVG logos are not supported by this FFmpeg build (it was compiled without librsvg). "
    "Export the logo as a PNG with a transparent background and upload that instead."
)


def assets_root() -> Path:
    root = data_dir() / "assets"
    root.mkdir(parents=True, exist_ok=True)
    return root


def asset_dir(asset_id: str) -> Path:
    return assets_root() / asset_id


def asset_kind_for(filename: str) -> tuple[AssetKind, str]:
    """``(kind, extension)`` of an upload by file name; ``VALIDATION`` for unsupported types."""
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS or ext == SVG_EXT:
        return "image", ext
    if ext in VIDEO_EXTS:
        return "video", ext
    raise AppError(
        ErrorCode.VALIDATION,
        f"Unsupported asset type '{ext or filename}'. Use PNG, JPG, WebP or SVG images, or MP4, MOV or WebM "
        "videos.",
        details={"filename": filename},
    )


def max_bytes(kind: AssetKind) -> int:
    return IMAGE_MAX_BYTES if kind == "image" else VIDEO_MAX_BYTES


@lru_cache(maxsize=4)
def _svg_decoder_available(ffmpeg_bin: str) -> bool:
    try:
        res = run_command([ffmpeg_bin, "-hide_banner", "-decoders"], timeout=15)
    except OSError:
        return False
    if res.returncode != 0:
        return False
    return any(line.split()[1:2] in (["librsvg"], ["svg"]) for line in (res.stdout or "").splitlines()
               if len(line.split()) >= 2)


def svg_supported() -> bool:
    return _svg_decoder_available(get_settings().ffmpeg_bin)


def rasterize_svg(src: Path, dest: Path, token: CancelToken | None = None) -> Path:
    """SVG → PNG (alpha kept) with FFmpeg's librsvg decoder."""
    if not svg_supported():
        raise AppError(ErrorCode.VALIDATION, SVG_UNSUPPORTED_MESSAGE)
    run_ffmpeg(["-i", str(src), "-frames:v", "1", "-vf", f"scale={SVG_RASTER_WIDTH}:-2", "-pix_fmt", "rgba",
                str(dest)], token=token)
    return dest


@dataclass(frozen=True)
class ProbedAsset:
    width: int
    height: int
    duration: float | None


def probe_asset(path: Path, kind: AssetKind, token: CancelToken | None = None) -> ProbedAsset:
    """Validate an asset file with ffprobe (``INVALID_MEDIA`` when it is not what its extension says)."""
    binary = get_settings().ffprobe_bin
    cmd = [binary, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    try:
        res = run_command(cmd, token=token, timeout=60)
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.FFMPEG_MISSING, f"ffprobe not found at '{binary}'") from exc
    what = "an image" if kind == "image" else "a video"
    if res.returncode != 0:
        raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not a readable {kind}",
                       details={"stderr": (res.stderr or "")[-1000:]})
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.INVALID_MEDIA, "ffprobe returned invalid output") from exc
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), None)
    if video is None:
        raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not {what} (no picture found)")
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not {what} (no picture size)")
    codec = str(video.get("codec_name") or "")
    if kind == "image":
        if codec not in IMAGE_CODECS:
            raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not a PNG, JPG or WebP image (found '{codec}')")
        if max(width, height) > MAX_IMAGE_SIDE:
            raise AppError(ErrorCode.VALIDATION,
                           f"The image is too large ({width}×{height}); the maximum is {MAX_IMAGE_SIDE} px per side")
        return ProbedAsset(width=width, height=height, duration=None)
    if codec in IMAGE_CODECS - {"mjpeg"}:
        raise AppError(ErrorCode.INVALID_MEDIA, f"The file is not a video (found a '{codec}' image)")
    duration = 0.0
    for raw in ((data.get("format") or {}).get("duration"), video.get("duration")):
        try:
            duration = float(str(raw))
        except (TypeError, ValueError):
            continue
        if duration > 0:
            break
    if duration <= 0:
        raise AppError(ErrorCode.INVALID_MEDIA, "The video has no duration")
    return ProbedAsset(width=width, height=height, duration=round(duration, 3))


def finalize_upload(asset_id: str, stored: Path, kind: AssetKind, ext: str,
                    token: CancelToken | None = None) -> tuple[Path, ProbedAsset]:
    """Rasterize SVGs, probe the file; on any error the asset directory is removed."""
    try:
        path = stored
        if ext == SVG_EXT:
            png = stored.with_suffix(".png")
            rasterize_svg(stored, png, token)
            stored.unlink(missing_ok=True)
            path = png
        probed = probe_asset(path, kind, token)
    except BaseException:
        shutil.rmtree(asset_dir(asset_id), ignore_errors=True)
        raise
    log.info("asset stored", extra=ctx(asset_id=asset_id, kind=kind, path=str(path), width=probed.width,
                                       height=probed.height, duration=probed.duration))
    return path, probed


def asset_to_read(asset: Asset) -> AssetRead:
    from app.services.clips import aware

    created = aware(asset.created_at)
    v = int(created.timestamp()) if created else 0
    kind: AssetKind = "video" if asset.kind == "video" else "image"
    return AssetRead(id=asset.id, filename=asset.filename, kind=kind, width=asset.width, height=asset.height,
                     duration=asset.duration, url=f"/api/media/assets/{asset.id}?v={v}")


def delete_asset_files(asset_id: str) -> None:
    shutil.rmtree(asset_dir(asset_id), ignore_errors=True)
