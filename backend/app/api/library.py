"""Global clip library across projects."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import func, or_
from sqlmodel import col, select

from app.api.deps import SessionDep
from app.models.tables import Clip, Project
from app.schemas.api import ClipList
from app.schemas.common import ClipSort, ClipStatus
from app.services.clips import clip_to_read

router = APIRouter(prefix="/api/library", tags=["library"])


@router.get("/clips", response_model=ClipList)
async def library_clips(
    session: SessionDep,
    sort: Annotated[ClipSort, Query()] = ClipSort.CREATED,
    project_id: str | None = Query(None),
    status: Annotated[ClipStatus | None, Query()] = None,
    q: str | None = Query(None, max_length=200, description="Search title, description, transcript and project"),
    min_score: float | None = Query(None, ge=0, le=100),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> ClipList:
    """All clips with filtering, sorting and pagination (``total`` = matches before pagination)."""
    overall = func.coalesce(func.json_extract(Clip.scores, "$.overall"), 0)
    stmt = select(Clip, Project).join(Project, col(Project.id) == col(Clip.project_id))
    if project_id:
        stmt = stmt.where(Clip.project_id == project_id)
    if status is not None:
        stmt = stmt.where(Clip.status == status.value)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(col(Clip.title).ilike(like), col(Clip.description).ilike(like),
                              col(Clip.transcript_excerpt).ilike(like), col(Project.title).ilike(like)))
    if min_score is not None:
        stmt = stmt.where(overall >= min_score)
    total = session.exec(select(func.count()).select_from(stmt.subquery())).one()
    orders: dict[ClipSort, list[Any]] = {
        ClipSort.RELEVANCE: [col(Project.created_at).desc(), col(Clip.rank)],
        ClipSort.SCORE: [overall.desc(), col(Clip.created_at).desc()],
        ClipSort.DURATION: [(col(Clip.end) - col(Clip.start)).desc()],
        ClipSort.CHRONOLOGICAL: [col(Clip.project_id), col(Clip.start)],
        ClipSort.CREATED: [col(Clip.created_at).desc()],
    }
    rows = session.exec(stmt.order_by(*orders[sort]).offset(offset).limit(limit)).all()
    return ClipList(items=[clip_to_read(c, p) for c, p in rows], total=int(total))
