"""Batch project creation (ARCHITECTURE §16.8): one project + PIPELINE job per authorized URL, sharing a batch id.

Every URL is probed (yt-dlp metadata, no download) with at most ``PROBE_CONCURRENCY`` probes in flight; the shared
rights confirmation is validated **per URL** (a URL whose declared basis is not acceptable for its license becomes
an error item, the others proceed). Duplicate URLs (after canonicalisation) are created once. Source ranges are not
allowed in a batch (each video would need its own selection).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session

from app.core.errors import AppError, ErrorCode
from app.logging_setup import ctx
from app.models.tables import Project, new_id, utcnow
from app.schemas.api import BatchItemError, BatchProjectCreate, BatchProjectResult, ErrorInfo, ProjectRead
from app.schemas.common import JobKind, ProjectStatus, SourceType
from app.schemas.media import RightsAssessment, RightsConfirmation, SourceMetadata
from app.schemas.settings import GenerationSettings
from app.services.clips import project_read_from_db, svc

log = logging.getLogger(__name__)

PROBE_CONCURRENCY = 3


@dataclass
class ProbedUrl:
    url: str  # canonical URL (what the project stores)
    source_type: SourceType
    meta: SourceMetadata
    rights: RightsAssessment


def _error_info(exc: AppError) -> ErrorInfo:
    return ErrorInfo.model_validate(exc.to_dict())


def dedupe_urls(urls: list[str]) -> tuple[list[tuple[str, str]], list[BatchItemError]]:
    """Canonicalise and dedupe (order kept). Returns ``[(original, canonical)]`` and errors for invalid URLs."""
    metadata = svc("metadata")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    errors: list[BatchItemError] = []
    for raw in urls:
        url = raw.strip()
        try:
            canonical = metadata.normalize_url(url)
            if SourceType(metadata.classify_url(canonical)) == SourceType.LOCAL:
                raise AppError(ErrorCode.INVALID_URL, "Enter a web URL (use the upload for local files)")
        except AppError as exc:
            errors.append(BatchItemError(url=url, error=_error_info(exc)))
            continue
        if canonical in seen:
            continue
        seen.add(canonical)
        out.append((url, canonical))
    return out, errors


async def probe_url(url: str, conf: RightsConfirmation) -> ProbedUrl:
    """Metadata + rights assessment + validation of the shared confirmation for one URL (raises ``AppError``)."""
    metadata, rights_svc = svc("metadata"), svc("rights")
    source_type = SourceType(metadata.classify_url(url))
    meta = await asyncio.to_thread(metadata.fetch_metadata, url)
    rights = rights_svc.assess_rights(meta)
    rights_svc.validate_confirmation(rights, conf)
    return ProbedUrl(url=url, source_type=source_type, meta=meta, rights=rights)


def new_url_project(
    probed: ProbedUrl,
    conf: RightsConfirmation,
    *,
    instructions: str,
    settings: GenerationSettings,
    batch_id: str | None = None,
) -> Project:
    """Unsaved ``Project`` for an authorized URL — mirrors the URL branch of ``POST /api/projects``
    (``api/projects.create_project``, which is not factored into a reusable helper)."""
    metadata, rights_svc = svc("metadata"), svc("rights")
    meta, rights = probed.meta, probed.rights
    attribution = rights_svc.build_attribution(meta, rights, conf.basis, conf.note)
    return Project(
        source_type=probed.source_type.value,
        source_url=probed.url,
        media_key=metadata.media_key_for_url(meta),
        title=meta.title or "Untitled",
        author=meta.author,
        author_url=meta.author_url,
        duration=meta.duration,
        source_metadata=meta.model_dump(mode="json"),
        rights=rights.model_dump(mode="json"),
        attribution=attribution.model_dump(mode="json"),
        instructions=instructions,
        settings=settings.model_dump(mode="json"),
        rights_confirmation=conf.model_dump(mode="json"),
        rights_confirmed_at=utcnow(),
        status=ProjectStatus.QUEUED.value,
        batch_id=batch_id,
    )


async def create_batch(body: BatchProjectCreate, session: Session, jobs: Any) -> BatchProjectResult:
    """Probe every URL (≤ 3 at a time), then create one project + PIPELINE job per valid URL.

    ``jobs`` is the ``JobManager`` (anything with ``enqueue(kind, project_id, payload, title=)``).
    """
    if body.settings.ranges:
        raise AppError(ErrorCode.VALIDATION, "Source ranges cannot be used in a batch; create those projects one by one",
                       details={"field": "settings.ranges"})
    conf = body.rights_confirmation
    if not conf.confirmed:
        raise AppError(ErrorCode.RIGHTS_NOT_CONFIRMED,
                       "Confirm that you own these videos or are authorized to reuse them before importing")
    urls, errors = dedupe_urls(body.urls)
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def _one(original: str, canonical: str) -> ProbedUrl | BatchItemError:
        async with sem:
            try:
                return await probe_url(canonical, conf)
            except AppError as exc:
                return BatchItemError(url=original, error=_error_info(exc))

    results = await asyncio.gather(*(_one(o, c) for o, c in urls))
    batch_id = new_id()
    created: list[Project] = []
    seen_keys: set[str] = set()
    metadata = svc("metadata")
    for res in results:
        if isinstance(res, BatchItemError):
            errors.append(res)
            continue
        key = metadata.media_key_for_url(res.meta)
        if key in seen_keys:  # two different links to the same video
            continue
        seen_keys.add(key)
        project = new_url_project(res, conf, instructions=body.instructions, settings=body.settings,
                                  batch_id=batch_id)
        session.add(project)
        created.append(project)
    if created:
        session.commit()
    projects: list[ProjectRead] = []
    for project in created:
        session.refresh(project)
        jobs.enqueue(JobKind.PIPELINE, project.id, {}, title=f"Process “{project.title}”")
        session.refresh(project)
        projects.append(project_read_from_db(session, project))
    log.info("batch created", extra=ctx(batch_id=batch_id, projects=len(projects), errors=len(errors)))
    return BatchProjectResult(projects=projects, errors=errors)
