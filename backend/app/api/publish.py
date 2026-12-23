"""Publish texts (per platform), hook and zoom suggestions (ARCHITECTURE §16.8).

LLM routes wait for the JobManager's ``ml_lock`` (Whisper / LLM are never run at the same time) for at most
``ML_LOCK_WAIT_S``; when a long pipeline holds it they answer 409 ``conflict`` (recoverable) instead of hanging.
Project-wide publish texts run as a ``publish_texts`` job (own "ai" lane, real per-clip progress).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter

from app.api.deps import JobsDep, SessionDep, errors, get_clip, get_project
from app.core.errors import AppError, ErrorCode
from app.db import session_scope
from app.models.tables import Clip, Job, Project
from app.schemas.api import ClipRead, JobRead
from app.schemas.common import JobKind, JobStatus, Model
from app.schemas.composition import MotionSpec, PublishTextsRequest, ZoomEvent
from app.services import autoedit
from app.services import motion as svc_motion
from app.services import publish as svc_publish
from app.services import templates as svc_templates
from app.services.clips import (
    clip_motion,
    clip_overlays,
    clip_segments,
    clip_to_read,
    effective_config,
    job_to_read,
    project_cache,
)
from app.services.jobs import register_job_handler

router = APIRouter(prefix="/api", tags=["publish"])

ML_LOCK_WAIT_S = 300.0

register_job_handler(JobKind.PUBLISH_TEXTS, svc_publish.PublishTextsRunner())


class SuggestHookResponse(Model):
    text: str
    alternatives: list[str]


async def _llm_and_model(session: SessionDep) -> tuple[Any, str]:
    cfg = effective_config(session)
    model = cfg.llm_model
    llm = svc_publish.make_llm(cfg.llm_provider)
    await llm.ensure_model(model)
    return llm, model


@router.post("/clips/{clip_id}/publish-texts", response_model=ClipRead, responses=errors(404, 409, 503))
async def clip_publish_texts(clip_id: str, body: PublishTextsRequest, session: SessionDep, jobs: JobsDep
                             ) -> ClipRead:
    """Generate YouTube / TikTok / Instagram texts for one clip with the local LLM and save them in
    ``clip.publish`` (replacing previous texts, also edited ones: this is an explicit request). The YouTube
    description always carries the credit line unless the rights basis is ``own_content``."""
    get_clip(session, clip_id)
    llm, model = await _llm_and_model(session)
    session.close()  # do not keep a read transaction open while waiting for the LLM
    await svc_publish.generate_for_clip(clip_id, body, llm=llm, model=model, ml_lock=jobs.ml_lock,
                                        lock_timeout=ML_LOCK_WAIT_S, skip_edited=False)
    with session_scope() as s:
        clip = get_clip(s, clip_id)
        return clip_to_read(clip, s.get(Project, clip.project_id))


@router.post("/projects/{project_id}/publish-texts", response_model=JobRead, responses=errors(404, 409))
async def project_publish_texts(project_id: str, body: PublishTextsRequest, session: SessionDep, jobs: JobsDep
                                ) -> JobRead:
    """Enqueue a ``publish_texts`` job for every clip of the project (except rejected ones). Clips whose texts
    were edited by the user are skipped. Returns the active job of the project if one is already queued."""
    project = get_project(session, project_id)
    clip_ids = svc_publish.project_clip_ids(session, project_id)
    if not clip_ids:
        raise AppError(ErrorCode.CONFLICT, "The project has no clips yet")
    active = jobs.active_job_for_project(project_id, frozenset({JobKind.PUBLISH_TEXTS}))
    if active is not None and active.status in (JobStatus.QUEUED.value, JobStatus.RUNNING.value):
        return job_to_read(active)
    job: Job = jobs.enqueue(
        JobKind.PUBLISH_TEXTS, project.id,
        {"clip_ids": clip_ids, "language": body.language, "extra_instructions": body.extra_instructions},
        title=f"Publish texts “{project.title}”",
    )
    return job_to_read(job)


def _hook_input(clip: Clip, project: Project) -> autoedit.HookInput:
    cache = project_cache(project)
    hook_line = autoedit.hook_line_from_analysis(cache.root if cache else None, clip.start, clip.end)
    return autoedit.HookInput(clip_id=clip.id, title=clip.title, transcript_excerpt=clip.transcript_excerpt,
                              hook_line=hook_line, category=clip.category)


@router.post("/clips/{clip_id}/suggest-hook", response_model=SuggestHookResponse, responses=errors(404, 409, 503))
async def suggest_hook(clip_id: str, session: SessionDep, jobs: JobsDep) -> SuggestHookResponse:
    """A hook text (≤ 8 words, clip language, optional ``*accent*``) and up to 3 alternatives from the local LLM.
    Nothing is saved."""
    clip = get_clip(session, clip_id)
    project = get_project(session, clip.project_id)
    item = _hook_input(clip, project)
    language = svc_publish.publish_language(project, None)
    llm, model = await _llm_and_model(session)
    session.close()
    async with svc_publish.hold_ml_lock(jobs.ml_lock, ML_LOCK_WAIT_S):
        suggestion = await autoedit.suggest_hook(item, language, llm, model)
    return SuggestHookResponse(text=suggestion.text, alternatives=suggestion.alternatives)


@router.post("/clips/{clip_id}/suggest-zooms", response_model=list[ZoomEvent], responses=errors(404))
async def suggest_zooms(clip_id: str, session: SessionDep) -> list[ZoomEvent]:
    """Up to 3 punch-in zooms (``origin: "ai"``, output time) at the clip's moments of emphasis (loudness peaks,
    exclamations, numbers, strong words, hook line), centered on the visual point of interest. Not saved;
    ``[]`` when the signals show no emphasis."""
    clip = get_clip(session, clip_id)
    project = get_project(session, clip.project_id)
    signals = svc_templates.load_project_signals(session, project)
    return await asyncio.to_thread(svc_templates.zoom_suggestions, clip, project, signals)


@router.post("/clips/{clip_id}/suggest-motion", response_model=MotionSpec, responses=errors(404, 409, 503))
async def suggest_motion(clip_id: str, session: SessionDep, jobs: JobsDep) -> MotionSpec:
    """Motion graphics for one clip: keywords with emojis at the moments they are said (word timing from the
    transcript), plus a call to action, written by the LLM. Keeps the clip's look (style, accent, progress bar)
    when it already has a layer. Without speech or LLM: measured emphasis only. Nothing is saved."""
    clip = get_clip(session, clip_id)
    project = get_project(session, clip.project_id)
    signals = svc_templates.load_project_signals(session, project)
    hook_end = max((o.end for o in clip_overlays(clip) if o.kind == "hook"), default=None)
    item = svc_motion.motion_input(clip.id, clip.title, clip_segments(clip), signals.words, hook_end=hook_end,
                                   category=clip.category)
    base = clip_motion(clip) or MotionSpec()
    base = base.model_copy(update={"enabled": True})
    language = svc_publish.publish_language(project, None)
    if not item.words:
        return svc_motion.fallback_motion(item, base)
    llm, model = await _llm_and_model(session)
    session.close()
    async with svc_publish.hold_ml_lock(jobs.ml_lock, ML_LOCK_WAIT_S):
        result = await svc_motion.generate_motion([item], language, llm, model, base=base, fallback_on_error=False)
    return result[item.clip_id]
