"""Local file uploads: the raw request body is streamed to disk in chunks (never held in memory)."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Query, Request
from starlette.requests import ClientDisconnect

from app.api.deps import SessionDep, errors
from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.events import bus
from app.core.paths import disk_free_bytes, uploads_dir
from app.logging_setup import ctx
from app.models.tables import Upload, new_id
from app.schemas.api import UploadRead
from app.schemas.media import MediaInfo
from app.services.clips import aware, svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/uploads", tags=["uploads"])

WRITE_BUFFER = 4 * 1024 * 1024
PROGRESS_INTERVAL_S = 0.5


def safe_filename(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    base = re.sub(r"[^\w.\- ()\[\]]", "_", base, flags=re.UNICODE).strip(". ")
    return base[:180] or "upload.mp4"


def upload_to_read(upload: Upload) -> UploadRead:
    return UploadRead(
        id=upload.id,
        filename=upload.filename,
        size_bytes=upload.size_bytes,
        media_info=MediaInfo.model_validate(upload.media_info) if upload.media_info else None,
        created_at=aware(upload.created_at),  # type: ignore[arg-type]
    )


@router.put(
    "",
    response_model=UploadRead,
    responses=errors(400, 422, 507),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_file(
    request: Request,
    session: SessionDep,
    filename: str = Query(..., min_length=1, max_length=255, description="Original file name"),
) -> UploadRead:
    """Stream a local video to disk (raw body, ``Content-Type: application/octet-stream``) and probe it.

    The size is checked against free disk space (keeping ``min_free_disk_gb`` free). Files FFprobe cannot read
    are deleted and rejected with ``invalid_media`` (400).
    """
    settings = get_settings()
    upload_id = new_id()
    name = safe_filename(filename)
    reserve = int(settings.min_free_disk_gb * 1024**3)
    limit = disk_free_bytes() - reserve
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise AppError(ErrorCode.INSUFFICIENT_DISK_SPACE, "Not enough free disk space for this upload",
                       details={"required_bytes": int(declared), "available_bytes": max(0, limit)})
    total = int(declared) if declared and declared.isdigit() else None

    folder = uploads_dir(upload_id)
    dest = folder / name
    written = 0
    last_event = 0.0
    try:
        with dest.open("wb") as f:
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                buf += chunk
                if len(buf) >= WRITE_BUFFER:
                    data = bytes(buf)
                    buf.clear()
                    await asyncio.to_thread(f.write, data)
                    written += len(data)
                    if written > limit:
                        raise AppError(ErrorCode.INSUFFICIENT_DISK_SPACE, "Not enough free disk space for this upload")
                    now = time.monotonic()
                    if now - last_event >= PROGRESS_INTERVAL_S:
                        last_event = now
                        bus.publish("upload.progress", {"upload_id": upload_id, "filename": name,
                                                        "bytes": written, "total": total})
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

    try:
        info: MediaInfo = await asyncio.to_thread(svc("metadata").probe_media, dest)
    except AppError as exc:
        shutil.rmtree(folder, ignore_errors=True)
        if exc.code in (ErrorCode.INVALID_MEDIA, ErrorCode.NO_VIDEO_STREAM):
            raise AppError(exc.code, exc.message, details=exc.details) from exc
        raise
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    upload = Upload(id=upload_id, filename=name, path=str(dest), size_bytes=written,
                    media_info=info.model_dump(mode="json"))
    session.add(upload)
    session.commit()
    session.refresh(upload)
    bus.publish("upload.progress", {"upload_id": upload_id, "filename": name, "bytes": written, "total": written})
    log.info("upload stored", extra=ctx(upload_id=upload_id, filename=name, bytes=written))
    return upload_to_read(upload)
