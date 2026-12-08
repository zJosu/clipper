"""Source probing: metadata + license + rights assessment of a URL, without downloading."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter
from sqlmodel import col, select

from app.api.deps import SessionDep, errors
from app.core.errors import AppError, ErrorCode
from app.models.tables import Project
from app.schemas.api import ProbeRequest, ProbeResponse
from app.schemas.common import SourceType
from app.services.clips import svc

router = APIRouter(prefix="/api/sources", tags=["sources"])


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
