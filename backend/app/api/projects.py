"""Projects: create (+ pipeline job), list, detail, edit, delete, re-analyze, artifacts and per-project clips."""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, or_
from sqlmodel import col, select

from app.api.deps import JobsDep, SessionDep, errors, get_project
from app.core.errors import AppError, ErrorCode, not_found
from app.core.events import bus
from app.core.paths import cache_dir, data_dir
from app.logging_setup import ctx
from app.models.tables import Clip, Job, Project, Upload, utcnow
from app.schemas.analysis import SceneList, Transcript, Waveform
from app.schemas.api import (
    ClipCreate,
    ClipRead,
    JobRead,
    ProjectCreate,
    ProjectRead,
    ProjectSummary,
    ProjectUpdate,
    ReanalyzeRequest,
    UrlSource,
)
from app.schemas.common import ClipOrigin, ClipSort, ClipStatus, JobKind, JobStatus, ProjectStatus, SourceType
from app.schemas.composition import ClipSegment
from app.schemas.editing import ExportSettings, SubtitleTrack
from app.schemas.settings import GenerationSettings
from app.services import source_ranges
from app.services import templates as svc_templates
from app.services.clips import (
    clip_counts,
    clip_to_read,
    effective_config,
    ensure_subtitle_track,
    job_to_read,
    load_scenes,
    load_transcript,
    load_visual,
    load_waveform,
    project_media_info,
    project_read_from_db,
    project_settings,
    project_source_ranges,
    project_speakers,
    project_to_summary,
    publish_clip,
    publish_clips_changed,
    publish_project,
    set_clip_segments,
    svc,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/projects", tags=["projects"])

MIN_CLIP_S = 1.0
DURATION_TOLERANCE_S = 0.05


def clip_order(sort: ClipSort) -> list[Any]:
    overall = func.json_extract(Clip.scores, "$.overall")
    orders: dict[ClipSort, list[Any]] = {
        ClipSort.RELEVANCE: [col(Clip.rank), col(Clip.start)],
        ClipSort.SCORE: [overall.desc(), col(Clip.rank)],
        ClipSort.DURATION: [(col(Clip.end) - col(Clip.start)).desc()],
        ClipSort.CHRONOLOGICAL: [col(Clip.start)],
        ClipSort.CREATED: [col(Clip.created_at).desc()],
    }
    return orders[sort]


def validate_clip_range(start: float, end: float, duration: float | None) -> None:
    if end <= start:
        raise AppError(ErrorCode.VALIDATION, "The clip end must be after its start")
    if end - start < MIN_CLIP_S:
        raise AppError(ErrorCode.VALIDATION, f"Clips must last at least {MIN_CLIP_S:g} s")
    if duration is not None and end > duration + DURATION_TOLERANCE_S:
        raise AppError(ErrorCode.VALIDATION, f"The clip ends after the end of the video ({duration:.2f} s)",
                       details={"duration": duration})


def _keep_ranges(project: Project, settings: GenerationSettings) -> dict[str, Any]:
    """Stored settings for an edit: the source ranges chosen at creation are kept (the working media and its
    analysis cache are tied to them; changing the parts of the video means creating another project)."""
    stored = project_settings(project).ranges
    return settings.model_copy(update={"ranges": stored}).model_dump(mode="json")


def _fmt_ts(t: float) -> str:
    m, s = divmod(int(t), 60)
    return f"{m}:{s:02d}"


# --------------------------------------------------------------------------- list / create
@router.get("", response_model=list[ProjectSummary])
async def list_projects(
    session: SessionDep,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    q: str | None = Query(None, max_length=200, description="Search in title / author / URL"),
) -> list[ProjectSummary]:
    """Projects, newest first."""
    stmt = select(Project)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(col(Project.title).ilike(like), col(Project.author).ilike(like),
                              col(Project.source_url).ilike(like)))
    projects = session.exec(stmt.order_by(col(Project.created_at).desc()).offset(offset).limit(limit)).all()
    counts = clip_counts(session, [p.id for p in projects])
    return [project_to_summary(p, counts.get(p.id, 0)) for p in projects]


@router.post("", response_model=ProjectRead, status_code=201, responses=errors(400, 403, 404, 409, 422))
async def create_project(body: ProjectCreate, session: SessionDep, jobs: JobsDep) -> ProjectRead:
    """Create a project from a URL or an upload and enqueue its processing pipeline.

    The rights declaration must be confirmed (403 ``rights_not_confirmed`` otherwise). URL sources are probed
    again synchronously so private/unavailable/DRM videos fail immediately.
    """
    conf = body.rights_confirmation
    if not conf.confirmed:
        raise AppError(ErrorCode.RIGHTS_NOT_CONFIRMED,
                       "Confirm that you own this video or are authorized to reuse it before importing")
    now = utcnow()
    upload: Upload | None = None
    if isinstance(body.source, UrlSource):
        url = body.source.url.strip()
        metadata, rights_svc = svc("metadata"), svc("rights")
        source_type = SourceType(metadata.classify_url(url))
        if source_type == SourceType.LOCAL:
            raise AppError(ErrorCode.INVALID_URL, "Enter a web URL (use the upload for local files)")
        meta = await asyncio.to_thread(metadata.fetch_metadata, url)
        rights = rights_svc.assess_rights(meta)
        rights_svc.validate_confirmation(rights, conf)
        attribution = rights_svc.build_attribution(meta, rights, conf.basis, conf.note)
        ranges = source_ranges.normalize_ranges(body.settings.ranges, meta.duration)  # 422 before any download
        project = Project(
            source_type=source_type.value,
            source_url=url,
            media_key=source_ranges.range_media_key(metadata.media_key_for_url(meta), ranges),
            title=meta.title or "Untitled",
            author=meta.author,
            author_url=meta.author_url,
            duration=meta.duration,
            source_metadata=meta.model_dump(mode="json"),
            rights=rights.model_dump(mode="json"),
            attribution=attribution.model_dump(mode="json"),
        )
    else:
        upload = session.get(Upload, body.source.upload_id)
        if upload is None or not Path(upload.path).is_file():
            raise not_found("Upload", body.source.upload_id)
        if upload.project_id and session.get(Project, upload.project_id) is not None:
            raise AppError(ErrorCode.CONFLICT, "This upload is already used by another project")
        duration = (upload.media_info or {}).get("duration")
        ranges = source_ranges.normalize_ranges(body.settings.ranges, float(duration) if duration else None)
        project = Project(
            source_type=SourceType.LOCAL.value,
            upload_id=upload.id,
            title=Path(upload.filename).stem or "Untitled",
            duration=float(duration) if duration else None,
        )
    project.instructions = body.instructions
    # v2: ranges stored normalised (sorted, merged, clamped; [] when they cover the whole video)
    project.settings = body.settings.model_copy(update={"ranges": ranges}).model_dump(mode="json")
    project.rights_confirmation = conf.model_dump(mode="json")
    project.rights_confirmed_at = now
    project.status = ProjectStatus.QUEUED.value
    session.add(project)
    if upload is not None:
        upload.project_id = project.id
        session.add(upload)
    session.commit()
    session.refresh(project)
    log.info("project created", extra=ctx(project_id=project.id, source=project.source_type))
    jobs.enqueue(JobKind.PIPELINE, project.id, {}, title=f"Process “{project.title}”")
    session.refresh(project)
    return project_read_from_db(session, project)


# --------------------------------------------------------------------------- detail / update / delete
@router.get("/{project_id}", response_model=ProjectRead, responses=errors(404))
async def read_project(project_id: str, session: SessionDep) -> ProjectRead:
    """Project detail including metadata, rights, attribution and the last processing job."""
    return project_read_from_db(session, get_project(session, project_id))


@router.patch("/{project_id}", response_model=ProjectRead, responses=errors(404, 422))
async def update_project(project_id: str, body: ProjectUpdate, session: SessionDep) -> ProjectRead:
    """Edit title, instructions or generation settings (use ``/reanalyze`` to apply them to clips).

    ``settings.ranges`` cannot change after creation (the stored ranges are kept)."""
    project = get_project(session, project_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("title") is not None:
        title = str(data["title"]).strip()
        if not title:
            raise AppError(ErrorCode.VALIDATION, "The title cannot be empty")
        project.title = title
    if data.get("instructions") is not None:
        project.instructions = str(data["instructions"])
    if body.settings is not None:
        project.settings = _keep_ranges(project, body.settings)
    project.updated_at = utcnow()
    session.add(project)
    session.commit()
    session.refresh(project)
    publish_project(session, project)
    return project_read_from_db(session, project)


@router.delete("/{project_id}", status_code=204, response_class=Response, responses=errors(404))
async def delete_project(project_id: str, session: SessionDep, jobs: JobsDep) -> Response:
    """Delete the project, cancel its jobs and remove its files (media, previews, exports).

    The analysis cache is removed only when no other project uses the same video.
    """
    project = get_project(session, project_id)
    active = session.exec(
        select(Job).where(Job.project_id == project_id).where(col(Job.status).in_(
            [JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.NEEDS_ATTENTION.value,
             JobStatus.INTERRUPTED.value]))
    ).all()
    for job in active:
        try:
            await jobs.cancel(job.id)
        except AppError as exc:
            log.warning("could not cancel job of deleted project", extra=ctx(job_id=job.id, error=exc.message))
    # export jobs spanning several projects reference clips by id; they fail with not_found if they run later
    session.expire_all()
    for clip in session.exec(select(Clip).where(Clip.project_id == project_id)).all():
        session.delete(clip)
    for job in session.exec(select(Job).where(Job.project_id == project_id)).all():
        session.delete(job)
    uploads = session.exec(select(Upload).where(Upload.project_id == project_id)).all()
    for up in uploads:
        shutil.rmtree(Path(up.path).parent, ignore_errors=True)
        session.delete(up)
    session.flush()  # children first: clips.project_id references projects.id (no ORM relationship)
    media_key = project.media_key
    session.delete(project)
    session.commit()

    root = data_dir()
    for d in (root / "media" / project_id, root / "projects" / project_id, root / "exports" / project_id):
        shutil.rmtree(d, ignore_errors=True)
    if media_key:
        shared = session.exec(select(Project.id).where(Project.media_key == media_key)).first()
        if shared is None:
            shutil.rmtree(cache_dir(media_key), ignore_errors=True)
    bus.publish("project.deleted", {"id": project_id})
    log.info("project deleted", extra=ctx(project_id=project_id))
    return Response(status_code=204)


# --------------------------------------------------------------------------- reanalyze
@router.post("/{project_id}/reanalyze", response_model=JobRead, responses=errors(404, 409, 422))
async def reanalyze_project(project_id: str, body: ReanalyzeRequest, session: SessionDep, jobs: JobsDep) -> JobRead:
    """Re-run analyze → select → previews with new instructions/settings, reusing cached artifacts."""
    project = get_project(session, project_id)
    if not project.media_path or not Path(project.media_path).is_file():
        raise AppError(ErrorCode.CONFLICT, "The video must be imported before it can be re-analyzed",
                       recoverable=True)
    if jobs.active_job_for_project(project_id) is not None:
        raise AppError(ErrorCode.CONFLICT, "A processing job is already active for this project")
    if body.instructions is not None:
        project.instructions = body.instructions
    if body.settings is not None:
        project.settings = _keep_ranges(project, body.settings)
    project.updated_at = utcnow()
    session.add(project)
    session.commit()
    job = jobs.enqueue(JobKind.REANALYZE, project_id, {"replace_existing": body.replace_existing},
                       title=f"Re-analyze “{project.title}”")
    return job_to_read(job)


# --------------------------------------------------------------------------- artifacts
@router.get("/{project_id}/transcript", response_model=Transcript, responses=errors(404))
async def project_transcript(project_id: str, session: SessionDep) -> Transcript:
    """Word-timed transcript (404 until transcription has finished or when there is no audio)."""
    project = get_project(session, project_id)
    t = load_transcript(project, effective_config(session).whisper_model)
    if t is None:
        raise not_found("Transcript of project", project_id)
    return t


@router.get("/{project_id}/scenes", response_model=SceneList, responses=errors(404))
async def project_scenes(project_id: str, session: SessionDep) -> SceneList:
    """Detected scene list (plus a cut at every join between imported source ranges)."""
    project = get_project(session, project_id)
    scenes = load_scenes(project)
    if scenes is None:
        raise not_found("Scenes of project", project_id)
    # v2: joins between imported source ranges are hard cuts (same list the pipeline used)
    return source_ranges.split_scenes_at(scenes, source_ranges.boundary_work_times(project_source_ranges(project)))


@router.get("/{project_id}/waveform", response_model=Waveform, responses=errors(404))
async def project_waveform(project_id: str, session: SessionDep) -> Waveform:
    """Audio waveform peaks for the editor timeline."""
    wf = load_waveform(get_project(session, project_id))
    if wf is None:
        raise not_found("Waveform of project", project_id)
    return wf


# --------------------------------------------------------------------------- clips of a project
@router.get("/{project_id}/clips", response_model=list[ClipRead], tags=["clips"], responses=errors(404))
async def list_project_clips(
    project_id: str,
    session: SessionDep,
    sort: Annotated[ClipSort, Query()] = ClipSort.RELEVANCE,
) -> list[ClipRead]:
    """Clips of a project."""
    project = get_project(session, project_id)
    clips = session.exec(select(Clip).where(Clip.project_id == project_id).order_by(*clip_order(sort))).all()
    return [clip_to_read(c, project) for c in clips]


@router.post("/{project_id}/clips", response_model=ClipRead, status_code=201, tags=["clips"],
             responses=errors(404, 409, 422))
async def create_manual_clip(project_id: str, body: ClipCreate, session: SessionDep, jobs: JobsDep) -> ClipRead:
    """Create a clip from timestamps (manual extraction) and enqueue its preview render."""
    project = get_project(session, project_id)
    info = project_media_info(project)
    validate_clip_range(body.start, body.end, info.duration)
    settings = project_settings(project)
    visual = load_visual(project)
    speakers_for = project_speakers(project, settings.reframe_method, settings.aspect_ratio, visual)
    speakers = await asyncio.to_thread(speakers_for, body.start, body.end) if speakers_for else None
    plan = await asyncio.to_thread(
        svc("reframing").plan_reframe, settings.reframe_method, body.start, body.end, visual,
        info.width, info.height, settings.aspect_ratio, speakers=speakers,
    )
    transcript = load_transcript(project, effective_config(session).whisper_model)
    excerpt = ""
    if transcript is not None:
        excerpt = " ".join(s.text.strip() for s in transcript.segments
                           if s.end > body.start and s.start < body.end)[:2000]
    max_rank = session.exec(select(func.max(Clip.rank)).where(Clip.project_id == project_id)).one()
    clip = Clip(
        project_id=project_id,
        rank=int(max_rank or 0) + 1,
        origin=ClipOrigin.MANUAL.value,
        status=ClipStatus.PROPOSED.value,
        start=body.start,
        end=body.end,
        title=body.title.strip() or f"Clip {_fmt_ts(body.start)}–{_fmt_ts(body.end)}",
        transcript_excerpt=excerpt,
        reframe=plan.model_dump(mode="json"),
        subtitle_style=settings.subtitle_style.model_dump(mode="json"),
        export_settings=ExportSettings(aspect_ratio=settings.aspect_ratio, resolution=settings.resolution,
                                       remove_silences=settings.remove_silences).model_dump(mode="json"),
        attribution_text=str((project.attribution or {}).get("text") or ""),
        filler=settings.filler.model_dump(mode="json") if settings.filler else None,
    )
    set_clip_segments(clip, [ClipSegment(id="s1", start=body.start, end=body.end)])  # v2: one segment
    track = ensure_subtitle_track(clip, project, transcript=transcript)
    template = svc_templates.template_for_new_clips(session, settings.template_id)
    if template is not None:  # brand template of the project (or the app default); no LLM call here
        signals = svc_templates.load_project_signals(session, project)
        await asyncio.to_thread(svc_templates.apply_template, template, clip, project, template_id=template.id,
                                signals=signals)
        svc_templates.respect_automation_settings(clip, settings)
        track = SubtitleTrack.model_validate(clip.subtitle_track) if clip.subtitle_track else None
    clip.subtitles_enabled = settings.subtitles_enabled and bool(track and track.cues)
    session.add(clip)
    session.commit()
    session.refresh(clip)
    jobs.enqueue(JobKind.PREVIEW, project_id, {"clip_id": clip.id}, title=f"Preview “{clip.title}”")
    publish_clip(clip, project)
    publish_clips_changed(project_id)
    return clip_to_read(clip, project)
