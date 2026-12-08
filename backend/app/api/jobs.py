"""Processing queue: list, detail and control (cancel / retry / continue without LLM)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from sqlmodel import col, select

from app.api.deps import JobsDep, SessionDep, errors, get_job
from app.models.tables import Job
from app.schemas.api import JobRead
from app.schemas.common import JobKind, JobStatus
from app.services.clips import job_to_read

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", response_model=list[JobRead])
async def list_jobs(
    session: SessionDep,
    status: Annotated[list[JobStatus] | None, Query(description="Repeatable filter")] = None,
    project_id: str | None = Query(None),
    kind: Annotated[JobKind | None, Query()] = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[JobRead]:
    """Jobs, newest first."""
    stmt = select(Job)
    if status:
        stmt = stmt.where(col(Job.status).in_([s.value for s in status]))
    if project_id:
        stmt = stmt.where(Job.project_id == project_id)
    if kind is not None:
        stmt = stmt.where(Job.kind == kind.value)
    jobs = session.exec(stmt.order_by(col(Job.created_at).desc()).limit(limit)).all()
    return [job_to_read(j) for j in jobs]


@router.get("/{job_id}", response_model=JobRead, responses=errors(404))
async def read_job(job_id: str, session: SessionDep) -> JobRead:
    """Job detail with per-stage measured progress."""
    return job_to_read(get_job(session, job_id))


@router.post("/{job_id}/cancel", response_model=JobRead, responses=errors(404, 409))
async def cancel_job(job_id: str, jobs: JobsDep) -> JobRead:
    """Cancel a queued/running/paused job: kills its processes and removes its temporary files."""
    return job_to_read(await jobs.cancel(job_id))


@router.post("/{job_id}/retry", response_model=JobRead, responses=errors(404, 409))
async def retry_job(job_id: str, jobs: JobsDep) -> JobRead:
    """Requeue a failed/cancelled/interrupted/paused job; finished stages are reloaded from cache."""
    return job_to_read(jobs.retry(job_id))


@router.post("/{job_id}/continue", response_model=JobRead, responses=errors(404, 409))
async def continue_job(job_id: str, jobs: JobsDep) -> JobRead:
    """Resume a job paused on an LLM problem without the LLM (audiovisual signals only)."""
    return job_to_read(jobs.continue_without_llm(job_id))
