"""Batch project creation: several authorized URLs → one project + pipeline job each (shared ``batch_id``)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import JobsDep, SessionDep, errors
from app.schemas.api import BatchProjectCreate, BatchProjectResult
from app.services.batch import create_batch

router = APIRouter(prefix="/api/projects", tags=["projects"])


@router.post("/batch", response_model=BatchProjectResult, status_code=201, responses=errors(403, 422))
async def create_projects_batch(body: BatchProjectCreate, session: SessionDep, jobs: JobsDep) -> BatchProjectResult:
    """Create one project per URL (duplicates once) and enqueue their pipelines.

    URLs are probed concurrently (≤ 3); the shared rights confirmation is validated for every URL, and a URL that
    cannot be imported (invalid, private, unavailable, basis not acceptable for its license…) is reported in
    ``errors`` while the others proceed. 403 ``rights_not_confirmed`` when the declaration is not confirmed;
    422 when ``settings.ranges`` is not empty (ranges are per video, not allowed in a batch).
    """
    return await create_batch(body, session, jobs)
