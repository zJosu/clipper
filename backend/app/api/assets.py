"""Brand assets: streamed upload (raw body), list, delete and media download (ARCHITECTURE §16.8)."""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse
from sqlmodel import col, select
from starlette.requests import ClientDisconnect

from app.api.deps import SessionDep, errors
from app.api.uploads import safe_filename
from app.config import get_settings
from app.core.errors import AppError, ErrorCode, not_found
from app.core.paths import disk_free_bytes, is_within
from app.models.tables import Asset, new_id
from app.schemas.composition import AssetRead
from app.services import assets as svc_assets
from app.services.templates import templates_using_asset

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["assets"])

WRITE_BUFFER = 1024 * 1024
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
               ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}


def _get_asset(session: SessionDep, asset_id: str) -> Asset:
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise not_found("Asset", asset_id)
    return asset


@router.put(
    "/assets",
    response_model=AssetRead,
    responses=errors(400, 422, 507),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_asset(
    request: Request,
    session: SessionDep,
    filename: str = Query(..., min_length=1, max_length=255, description="Original file name (type by extension)"),
) -> AssetRead:
    """Stream a brand asset to ``data/assets/<id>/`` (raw body). Images: PNG/JPG/WebP (≤ 25 MB; SVG only when
    FFmpeg has librsvg, rasterized to PNG); videos: MP4/MOV/WebM (≤ 500 MB). Validated with ffprobe: invalid
    files are deleted and rejected (400 ``invalid_media``, 422 for unsupported types / too large)."""
    kind, ext = svc_assets.asset_kind_for(filename)
    if ext == svc_assets.SVG_EXT and not await asyncio.to_thread(svc_assets.svg_supported):
        raise AppError(ErrorCode.VALIDATION, svc_assets.SVG_UNSUPPORTED_MESSAGE)
    limit = svc_assets.max_bytes(kind)
    settings = get_settings()
    free = disk_free_bytes() - int(settings.min_free_disk_gb * 1024**3)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit():
        size = int(declared)
        if size > limit:
            raise AppError(ErrorCode.VALIDATION, f"The file is too large (max {limit // (1024 * 1024)} MB for "
                           f"{kind}s)", details={"bytes": size, "max_bytes": limit})
        if size > free:
            raise AppError(ErrorCode.INSUFFICIENT_DISK_SPACE, "Not enough free disk space for this asset",
                           details={"required_bytes": size, "available_bytes": max(0, free)})

    asset_id = new_id()
    name = safe_filename(filename)
    if Path(name).suffix.lower() != ext:
        name = f"asset{ext}"
    folder = svc_assets.asset_dir(asset_id)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / name
    written = 0
    try:
        with dest.open("wb") as f:
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                buf += chunk
                if written + len(buf) > limit:
                    raise AppError(ErrorCode.VALIDATION,
                                   f"The file is too large (max {limit // (1024 * 1024)} MB for {kind}s)",
                                   details={"max_bytes": limit})
                if len(buf) >= WRITE_BUFFER:
                    data = bytes(buf)
                    buf.clear()
                    await asyncio.to_thread(f.write, data)
                    written += len(data)
                    if written > free:
                        raise AppError(ErrorCode.INSUFFICIENT_DISK_SPACE, "Not enough free disk space for this asset")
            if buf:
                await asyncio.to_thread(f.write, bytes(buf))
                written += len(buf)
    except ClientDisconnect as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise AppError(ErrorCode.VALIDATION, "The upload was interrupted", recoverable=True) from exc
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    if written == 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise AppError(ErrorCode.VALIDATION, "The uploaded file is empty")

    path, probed = await asyncio.to_thread(svc_assets.finalize_upload, asset_id, dest, kind, ext)
    asset = Asset(id=asset_id, filename=path.name if ext == svc_assets.SVG_EXT else name, path=str(path),
                  kind=kind, width=probed.width, height=probed.height, duration=probed.duration)
    session.add(asset)
    session.commit()
    session.refresh(asset)
    return svc_assets.asset_to_read(asset)


@router.get("/assets", response_model=list[AssetRead])
async def list_assets(session: SessionDep) -> list[AssetRead]:
    """Uploaded brand assets, newest first."""
    rows = session.exec(select(Asset).order_by(col(Asset.created_at).desc())).all()
    return [svc_assets.asset_to_read(a) for a in rows]


@router.delete("/assets/{asset_id}", status_code=204, response_class=Response, responses=errors(404, 409))
async def delete_asset(asset_id: str, session: SessionDep) -> Response:
    """Delete an asset and its file (409 ``conflict`` while a template uses it as watermark / intro / outro)."""
    asset = _get_asset(session, asset_id)
    users = templates_using_asset(session, asset_id)
    if users:
        raise AppError(ErrorCode.CONFLICT, f"The asset is used by the template(s): {', '.join(users)}",
                       details={"templates": users})
    session.delete(asset)
    session.commit()
    svc_assets.delete_asset_files(asset_id)
    return Response(status_code=204)


@router.get("/media/assets/{asset_id}", response_class=FileResponse, tags=["media"],
            responses={200: {"content": {"image/png": {}, "video/mp4": {}},
                             "description": "Asset file (videos support HTTP Range)"}, **errors(404)})
async def asset_file(asset_id: str, session: SessionDep) -> FileResponse:
    """The asset file (image or video)."""
    asset = _get_asset(session, asset_id)
    path = Path(asset.path)
    if not is_within(path, svc_assets.assets_root()) or not path.is_file():
        raise not_found("Asset file", asset_id)
    media_type = MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache"})
