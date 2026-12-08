"""Shared FastAPI dependencies and helpers for the routers."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends
from sqlmodel import Session

from app.core.errors import not_found
from app.db import get_session
from app.models.tables import Clip, Job, Project
from app.schemas.api import ErrorResponse
from app.services.jobs import JobManager, get_job_manager

SessionDep = Annotated[Session, Depends(get_session)]


def _jobs() -> JobManager:
    return get_job_manager()


JobsDep = Annotated[JobManager, Depends(_jobs)]


def errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` entries documenting the ``ErrorResponse`` body."""
    descriptions = {
        400: "Invalid input",
        403: "Not authorized (rights not confirmed / private / DRM)",
        404: "Not found",
        409: "Conflict (state does not allow this action)",
        422: "Validation error",
        503: "Dependency unavailable (LLM, FFmpeg…)",
        507: "Insufficient disk space",
    }
    return {c: {"model": ErrorResponse, "description": descriptions.get(c, "Error")} for c in codes}


def get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise not_found("Project", project_id)
    return project


def get_clip(session: Session, clip_id: str) -> Clip:
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise not_found("Clip", clip_id)
    return clip


def get_job(session: Session, job_id: str) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise not_found("Job", job_id)
    return job
