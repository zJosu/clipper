"""Source probing (metadata + license + rights assessment of a URL, without downloading) and storyboards for the
optional source-range picker (thumbnails + chapters on the original timeline)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse
from sqlmodel import col, select

from app.api.deps import SessionDep, errors
from app.core.errors import AppError, ErrorCode, not_found
from app.models.tables import Project, Upload
from app.schemas.api import ProbeRequest, ProbeResponse
from app.schemas.common import SourceType
from app.schemas.composition import Storyboard, StoryboardRequest
from app.services.clips import svc

router = APIRouter(prefix="/api/sources", tags=["sources"])
# Storyboard JPEGs live under /api/media (raw responses, no gzip); registered by main.py next to ``router``.
storyboard_media_router = APIRouter(prefix="/api/media", tags=["media"])


@router.post("/probe", response_model=ProbeResponse, responses=errors(400, 403, 404, 422))
async def probe_source(body: ProbeRequest, session: SessionDep) -> ProbeResponse:
    """Fetch metadata (yt-dlp, no download), assess the license and propose an attribution.

    Errors such as ``video_private``, ``video_unavailable``, ``video_drm`` or ``login_required`` are returned
    immediately; nothing is ever bypassed.
    """
    metadata, rights_svc = svc("metadata"), svc("rights")
    source_type = metadata.classify_url(body.url.strip())
    if source_type == SourceType.LOCAL:
        raise AppError(ErrorCode.INVALID_URL, "Enter a web URL (use the upload for local files)")
    meta = await asyncio.to_thread(metadata.fetch_metadata, body.url.strip())
    rights = rights_svc.assess_rights(meta)
    attribution = rights_svc.build_attribution(meta, rights)
    key = metadata.media_key_for_url(meta)
    cached = any(
        p.media_path and Path(p.media_path).is_file()
        for p in session.exec(select(Project).where(Project.media_key == key)
                              .where(col(Project.media_path).is_not(None))).all()
    )
    return ProbeResponse(metadata=meta, rights=rights, attribution=attribution, cached=cached)


@router.post("/storyboard", response_model=Storyboard, responses=errors(400, 403, 404, 422))
async def source_storyboard(body: StoryboardRequest, session: SessionDep) -> Storyboard:
    """Thumbnails along the ORIGINAL timeline (``frames[].t``) + chapters, to pick parts of a video.

    URLs: the platform's storyboard sprite sheets (YouTube) — nothing is downloaded from the video itself; sources
    without storyboards return ``frames: []`` and only chapters. Uploads: frames grabbed with FFmpeg.
    Results are cached per media.
    """
    sb_svc = svc("storyboard")
    if body.url is not None:
        url = body.url.strip()
        if SourceType(svc("metadata").classify_url(url)) == SourceType.LOCAL:
            raise AppError(ErrorCode.INVALID_URL, "Enter a web URL (use the upload for local files)")
        return await asyncio.to_thread(sb_svc.build_storyboard, url=url, count=body.count)
    upload = session.get(Upload, body.upload_id)
    if upload is None or not Path(upload.path).is_file():
        raise not_found("Upload", str(body.upload_id))
    duration = (upload.media_info or {}).get("duration")
    path = Path(upload.path)
    key = await asyncio.to_thread(svc("metadata").media_key_for_file, path)
    return await asyncio.to_thread(sb_svc.build_storyboard, path=path, count=body.count, media_key=key,
                                   duration=float(duration) if duration else None)


@storyboard_media_router.get("/storyboards/{key}/{file}", response_class=FileResponse,
                             responses={200: {"content": {"image/jpeg": {}}, "description": "JPEG image"},
                                        **errors(404)})
async def storyboard_frame(key: str, file: str) -> FileResponse:
    """A storyboard thumbnail (JPEG) produced by ``POST /api/sources/storyboard``."""
    path = svc("storyboard").resolve_frame_file(key, file)
    if path is None:
        raise not_found("Storyboard frame", f"{key}/{file}")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})
