"""Clip detail / editing, subtitle regeneration and downloads, preview re-render and exports."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil

from fastapi import APIRouter, Response
from fastapi.responses import PlainTextResponse
from sqlmodel import Session, col, select

from app.api.deps import JobsDep, SessionDep, errors, get_clip, get_project
from app.api.projects import validate_clip_range
from app.config import get_settings
from app.core.errors import AppError, ErrorCode, not_found
from app.core.events import bus
from app.models.tables import Clip, Job, Project, utcnow
from app.schemas.api import (
    BatchExportRequest,
    ClipRead,
    ClipUpdate,
    ExportRequest,
    JobRead,
    RegenerateSubtitlesRequest,
)
from app.schemas.common import ClipStatus, JobKind, JobStatus, ReframeMethod
from app.schemas.editing import ExportSettings, ReframePlan, SubtitleStyle, SubtitleTrack
from app.services.clips import (
    clip_dir_path,
    clip_to_read,
    effective_config,
    ensure_subtitle_track,
    export_basename,
    job_to_read,
    load_transcript,
    load_visual,
    needs_translation,
    project_media_info,
    project_settings,
    publish_clip,
    publish_clips_changed,
    svc,
    translate_clip_subtitles,
)
from app.services.jobs import JobManager

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["clips"])


def _clip_and_project(session: Session, clip_id: str) -> tuple[Clip, Project]:
    clip = get_clip(session, clip_id)
    return clip, get_project(session, clip.project_id)


async def translate_track(track: SubtitleTrack, target: str, jobs: JobManager, session: Session) -> SubtitleTrack:
    """Translate a subtitle track with the local LLM (serialized with Whisper/LLM work through ``ml_lock``)."""
    settings = get_settings()
    llm = svc("llm").LLMClient(settings.ollama_url, settings.llm_timeout_s)
    model = effective_config(session).llm_model
    await llm.ensure_model(model)
    async with jobs.ml_lock:
        translated: SubtitleTrack = await svc("subtitles").translate_track(track, target, llm, model)
    return translated


_background: set[asyncio.Task[bool]] = set()


def schedule_translation(clip_id: str, jobs: JobManager) -> None:
    """Translate a clip's rebuilt subtitles in the background.

    Request handlers never wait for ``ml_lock`` (a running pipeline may hold it for minutes): the source-language
    track is saved right away and the translated one replaces it later (``clip.updated`` is published).
    """
    task = asyncio.create_task(translate_clip_subtitles(clip_id, jobs.ml_lock))
    _background.add(task)
    task.add_done_callback(_background.discard)


def _rebuild_track(clip: Clip, project: Project, session: Session) -> bool:
    """Rebuild subtitles after a timing/style change (only when the user did not edit them).

    Returns True when the rebuilt track still has to be translated to the project's subtitle language.
    """
    previous = SubtitleTrack.model_validate(clip.subtitle_track) if clip.subtitle_track else None
    if previous is not None and previous.edited:
        return False
    track = ensure_subtitle_track(clip, project, transcript=load_transcript(
        project, effective_config(session).whisper_model))
    return needs_translation(track, project_settings(project).subtitle_language)


# --------------------------------------------------------------------------- CRUD
@router.get("/clips/{clip_id}", response_model=ClipRead, responses=errors(404))
async def read_clip(clip_id: str, session: SessionDep) -> ClipRead:
    """Clip detail."""
    clip, project = _clip_and_project(session, clip_id)
    return clip_to_read(clip, project)


@router.patch("/clips/{clip_id}", response_model=ClipRead, responses=errors(404, 409, 422))
async def update_clip(clip_id: str, body: ClipUpdate, session: SessionDep, jobs: JobsDep) -> ClipRead:
    """Edit times, framing, subtitles, style, volume, review state, notes…

    Changing start/end rebuilds the subtitles from the transcript unless they were edited manually. Visual
    changes mark the preview as stale (``preview_stale``); call ``POST /clips/{id}/preview`` to re-render.
    """
    clip, project = _clip_and_project(session, clip_id)
    data = body.model_dump(exclude_unset=True)
    start = body.start if body.start is not None else clip.start
    end = body.end if body.end is not None else clip.end
    times_changed = (start, end) != (clip.start, clip.end)
    if times_changed:
        duration = project.duration
        if project.media_info and project.media_info.get("duration"):
            duration = float(project.media_info["duration"])
        validate_clip_range(start, end, duration)
    if body.status is not None and body.status == ClipStatus.EXPORTED and clip.status != ClipStatus.EXPORTED.value:
        raise AppError(ErrorCode.VALIDATION, "Clips are marked as exported by the export job")

    for field in ("title", "description", "category", "subtitles_enabled", "volume", "reviewed",
                  "creator_notes", "attribution_text", "hashtags"):
        if field in data and data[field] is not None:
            setattr(clip, field, data[field])
    if body.status is not None:
        clip.status = body.status.value
    if body.reframe is not None:
        clip.reframe = body.reframe.model_dump(mode="json")
    if body.export_settings is not None:
        clip.export_settings = body.export_settings.model_dump(mode="json")
    style_changed = False
    if body.subtitle_style is not None:
        new_style = body.subtitle_style.model_dump(mode="json")
        style_changed = new_style != clip.subtitle_style
        clip.subtitle_style = new_style
    if body.subtitle_track is not None:
        clip.subtitle_track = body.subtitle_track.model_copy(update={"edited": True}).model_dump(mode="json")
    clip.start, clip.end = start, end

    if times_changed:
        current = ReframePlan.model_validate(clip.reframe or {})
        if body.reframe is None and current.method in (ReframeMethod.SMART, ReframeMethod.CENTER):
            info = project_media_info(project)
            aspect = (ExportSettings.model_validate(clip.export_settings).aspect_ratio if clip.export_settings
                      else project_settings(project).aspect_ratio)
            plan = await asyncio.to_thread(
                svc("reframing").plan_reframe, current.method, start, end, load_visual(project),
                info.width, info.height, aspect,
            )
            clip.reframe = plan.model_copy(update={"zoom": current.zoom}).model_dump(mode="json")
    translate = False
    if body.subtitle_track is None and (times_changed or style_changed):
        translate = _rebuild_track(clip, project, session)

    clip.updated_at = utcnow()
    session.add(clip)
    session.commit()
    session.refresh(clip)
    publish_clip(clip, project)
    if translate:
        schedule_translation(clip.id, jobs)
    return clip_to_read(clip, project)


@router.delete("/clips/{clip_id}", status_code=204, response_class=Response, responses=errors(404))
async def delete_clip(clip_id: str, session: SessionDep, jobs: JobsDep) -> Response:
    """Delete a clip and its preview files (already exported files in ``exports/`` are kept)."""
    clip, project = _clip_and_project(session, clip_id)
    pending = session.exec(
        select(Job).where(Job.kind == JobKind.PREVIEW.value)
        .where(col(Job.status).in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]))
        .where(Job.project_id == project.id)
    ).all()
    for job in pending:
        if (job.payload or {}).get("clip_id") == clip_id:
            with contextlib.suppress(AppError):
                await jobs.cancel(job.id)
    session.delete(clip)
    session.commit()
    shutil.rmtree(clip_dir_path(project.id, clip_id), ignore_errors=True)
    bus.publish("clip.deleted", {"id": clip_id, "project_id": project.id})
    publish_clips_changed(project.id)
    return Response(status_code=204)


# --------------------------------------------------------------------------- subtitles
@router.post("/clips/{clip_id}/subtitles/regenerate", response_model=ClipRead, responses=errors(404, 409, 503))
async def regenerate_subtitles(
    clip_id: str, body: RegenerateSubtitlesRequest, session: SessionDep, jobs: JobsDep
) -> ClipRead:
    """Discard manual edits and rebuild subtitles from the transcript, optionally translated with the local LLM."""
    clip, project = _clip_and_project(session, clip_id)
    track = ensure_subtitle_track(clip, project, force=True,
                                  transcript=load_transcript(project, effective_config(session).whisper_model))
    if track is None:
        raise AppError(ErrorCode.CONFLICT, "There is no transcribed speech for this clip")
    if body.language and needs_translation(track, body.language):
        track = await translate_track(track, body.language, jobs, session)
        clip.subtitle_track = track.model_dump(mode="json")
    clip.updated_at = utcnow()
    session.add(clip)
    session.commit()
    session.refresh(clip)
    publish_clip(clip, project)
    return clip_to_read(clip, project)


def _track_or_404(clip: Clip) -> SubtitleTrack:
    if not clip.subtitle_track:
        raise not_found("Subtitles of clip", clip.id)
    track = SubtitleTrack.model_validate(clip.subtitle_track)
    if not track.cues:
        raise not_found("Subtitles of clip", clip.id)
    return track


@router.get("/clips/{clip_id}/subtitles.srt", response_class=PlainTextResponse, responses=errors(404),
            tags=["clips"])
async def download_srt(clip_id: str, session: SessionDep) -> PlainTextResponse:
    """Subtitles as SRT (clip-relative times)."""
    clip = get_clip(session, clip_id)
    text: str = svc("subtitles").to_srt(_track_or_404(clip))
    return PlainTextResponse(text, media_type="application/x-subrip",
                             headers={"Content-Disposition": f'attachment; filename="{export_basename(clip)}.srt"'})


@router.get("/clips/{clip_id}/subtitles.ass", response_class=PlainTextResponse, responses=errors(404),
            tags=["clips"])
async def download_ass(clip_id: str, session: SessionDep) -> PlainTextResponse:
    """Styled subtitles as ASS, laid out for the clip's export resolution."""
    clip = get_clip(session, clip_id)
    track = _track_or_404(clip)
    es = ExportSettings.model_validate(clip.export_settings or {})
    w, h = svc("rendering").output_size(es.aspect_ratio, es.resolution)
    style = SubtitleStyle.model_validate(clip.subtitle_style or {})
    text: str = svc("subtitles").to_ass(track, style, w, h)
    return PlainTextResponse(text, media_type="text/x-ssa",
                             headers={"Content-Disposition": f'attachment; filename="{export_basename(clip)}.ass"'})


# --------------------------------------------------------------------------- preview / export jobs
@router.post("/clips/{clip_id}/preview", response_model=JobRead, responses=errors(404, 409))
async def render_preview(clip_id: str, session: SessionDep, jobs: JobsDep) -> JobRead:
    """Enqueue a preview re-render (returns the already queued/running one for this clip if any)."""
    clip, project = _clip_and_project(session, clip_id)
    project_media_info(project)
    existing = session.exec(
        select(Job).where(Job.kind == JobKind.PREVIEW.value).where(Job.project_id == project.id)
        .where(Job.status == JobStatus.QUEUED.value)
    ).all()
    for job in existing:
        if (job.payload or {}).get("clip_id") == clip_id:
            return job_to_read(job)
    job = jobs.enqueue(JobKind.PREVIEW, project.id, {"clip_id": clip_id}, title=f"Preview “{clip.title}”")
    return job_to_read(job)


def _require_reviewed(clips: list[Clip]) -> None:
    pending = [c for c in clips if not c.reviewed]
    if pending:
        raise AppError(
            ErrorCode.NOT_REVIEWED,
            "Review the clip before exporting it" if len(pending) == 1
            else f"{len(pending)} clips must be reviewed before exporting",
            details={"clip_ids": [c.id for c in pending]},
        )


@router.post("/clips/{clip_id}/export", response_model=JobRead, responses=errors(404, 409, 507))
async def export_clip(clip_id: str, body: ExportRequest, session: SessionDep, jobs: JobsDep) -> JobRead:
    """Export one reviewed clip (409 ``not_reviewed`` otherwise). Given settings are saved on the clip."""
    clip, project = _clip_and_project(session, clip_id)
    _require_reviewed([clip])
    project_media_info(project)
    if body.settings is not None:
        clip.export_settings = body.settings.model_dump(mode="json")
        clip.updated_at = utcnow()
        session.add(clip)
        session.commit()
    job = jobs.enqueue(
        JobKind.EXPORT, project.id,
        {"clip_ids": [clip_id], "settings": body.settings.model_dump(mode="json") if body.settings else None},
        title=f"Export “{clip.title}”",
    )
    return job_to_read(job)


@router.post("/exports/batch", response_model=JobRead, tags=["clips"], responses=errors(404, 409, 422, 507))
async def export_batch(body: BatchExportRequest, session: SessionDep, jobs: JobsDep) -> JobRead:
    """Export several reviewed clips sequentially in one job (409 ``not_reviewed`` lists unreviewed clips)."""
    ids = list(dict.fromkeys(body.clip_ids))
    clips = [get_clip(session, cid) for cid in ids]
    _require_reviewed(clips)
    project_ids = {c.project_id for c in clips}
    for pid in project_ids:
        project_media_info(get_project(session, pid))
    job = jobs.enqueue(
        JobKind.EXPORT, project_ids.pop() if len(project_ids) == 1 else None,
        {"clip_ids": ids, "settings": body.settings.model_dump(mode="json") if body.settings else None},
        title=f"Export {len(ids)} clips",
    )
    return job_to_read(job)
