"""DB <-> schema conversion helpers and shared clip/render helpers.

This module is the single place where:

* SQLModel rows (``Project``, ``Clip``, ``Job``) are converted into API schemas (``ProjectRead``, ``ClipRead``…);
* the preview/export ``RenderSpec`` of a clip is built (used by the pipeline ``previews`` stage, the PREVIEW and
  EXPORT jobs, and by the ``preview_stale`` computation, so all of them agree);
* cache fingerprints (``*_params``) of the pipeline artifacts are defined, so stages, jobs and API loaders read the
  same cache entries;
* persisted app settings (``AppSettings``) are loaded / saved.

Services implemented by other modules are looked up lazily through :func:`svc` so that this module imports even
while a service is missing, and so tests can substitute them (``sys.modules`` / ``monkeypatch``).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.config import get_settings
from app.core.cache import ArtifactCache
from app.core.errors import AppError, ErrorCode
from app.core.events import bus
from app.core.paths import atomic_write_text, data_dir, slugify
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.db import session_scope
from app.logging_setup import ctx
from app.models.tables import AppSettingRow, Clip, Job, Project, utcnow
from app.schemas.analysis import (
    AudienceSignals,
    AudioSignals,
    ClipScores,
    SceneList,
    SpeakerTrack,
    Transcript,
    VisionCaptions,
    VisualSignals,
    Waveform,
)
from app.schemas.api import (
    ClipRead,
    ErrorInfo,
    JobRead,
    ProjectRead,
    ProjectSummary,
    StageState,
)
from app.schemas.common import (
    AspectRatio,
    ClipOrigin,
    ClipStatus,
    JobKind,
    JobStatus,
    ProjectStatus,
    ReframeMethod,
    SourceType,
)
from app.schemas.composition import (
    ClipSegment,
    FillerSpec,
    MotionSpec,
    PublishTexts,
    SourceRangeMap,
    TextOverlay,
    ZoomEvent,
)
from app.schemas.editing import (
    ExportSettings,
    ReframePlan,
    RenderSegment,
    RenderSpec,
    RenderZoom,
    SubtitleStyle,
    SubtitleTrack,
)
from app.schemas.media import Attribution, MediaInfo, RightsAssessment, RightsConfirmation, SourceMetadata
from app.schemas.settings import AppSettings, GenerationSettings

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)

APP_SETTINGS_KEY = "app"


# --------------------------------------------------------------------------- service lookup
def svc(name: str) -> ModuleType:
    """Return ``app.services.<name>`` (or ``app.core.capabilities`` for ``"capabilities"``) at call time.

    Raises ``AppError(INTERNAL)`` with a clear message when the module is not available.
    """
    module = "app.core.capabilities" if name == "capabilities" else f"app.services.{name}"
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise AppError(ErrorCode.INTERNAL, f"Service module '{module}' is not available: {exc}") from exc


# --------------------------------------------------------------------------- small utils
def aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; all our timestamps are UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _epoch(dt: datetime | None) -> int:
    a = aware(dt)
    return int(a.timestamp()) if a else 0


def _parse[M: BaseModel](model: type[M], raw: Any) -> M | None:
    if raw is None:
        return None
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        log.warning("invalid stored value", extra=ctx(model=model.__name__, error=str(exc)[:500]))
        return None


def _parse_list[M: BaseModel](model: type[M], raw: Any) -> list[M]:
    out: list[M] = []
    for item in raw or []:
        parsed = _parse(model, item)
        if parsed is not None:
            out.append(parsed)
    return out


def clip_segments(clip: Clip) -> list[ClipSegment]:
    """v2 segments of a clip; legacy clips (no stored segments) are one segment [start, end]."""
    segs = _parse_list(ClipSegment, clip.segments)
    return segs or [ClipSegment(id="s1", start=clip.start, end=clip.end)]


def segments_duration(segments: list[ClipSegment]) -> float:
    """Output duration of a clip = its segments concatenated (§16.1)."""
    return sum(s.end - s.start for s in segments)


def clip_output_duration(clip: Clip) -> float:
    return segments_duration(clip_segments(clip))


def set_clip_segments(clip: Clip, segments: list[ClipSegment]) -> None:
    """Store ``segments`` and keep ``clip.start``/``clip.end`` as their envelope in work time (used by sorting,
    the library and v1 consumers)."""
    clip.segments = [s.model_dump(mode="json") for s in segments]
    clip.start = min(s.start for s in segments)
    clip.end = max(s.end for s in segments)


def clip_overlays(clip: Clip) -> list[TextOverlay]:
    return _parse_list(TextOverlay, clip.overlays)


def clip_zooms(clip: Clip) -> list[ZoomEvent]:
    return _parse_list(ZoomEvent, clip.zooms)


def clip_motion(clip: Clip) -> MotionSpec | None:
    return _parse(MotionSpec, clip.motion)


def motion_render_fields(clip: Clip, *, out_w: int, out_h: int, fps: float, kind: str,
                         directory: Path) -> dict[str, Any]:
    """``RenderSpec.motion_path`` of a clip (``{}`` without a visible motion layer). Pure: the overlay file is
    named after its content hash and rendered later by :func:`ensure_motion_overlay`."""
    motion = clip_motion(clip)
    if motion is None or not motion.visible:
        return {}
    duration = segments_duration(clip_segments(clip))
    path = svc("motion").overlay_path(directory, kind, motion, duration, out_w, out_h, fps)
    return {"motion_path": str(path)}


def ensure_motion_overlay(clip: Clip, spec: RenderSpec, token: CancelToken | None = None,
                          progress: ProgressFn = noop_progress) -> None:
    """Render the motion overlay referenced by ``spec`` when it does not exist yet (blocking: run in a thread)."""
    motion = clip_motion(clip)
    if not spec.motion_path or Path(spec.motion_path).is_file() or motion is None:
        progress(1.0, "")
        return
    duration = segments_duration(clip_segments(clip))
    svc("motion").render_overlay(Path(spec.motion_path), motion, duration, spec.out_width, spec.out_height,
                                 spec.fps, token, progress)


def clip_filler(clip: Clip) -> FillerSpec | None:
    return _parse(FillerSpec, clip.filler)


def filler_render_fields(clip: Clip, *, generate: bool) -> dict[str, Any]:
    """``RenderSpec`` split-screen fields of a clip (``{}`` without a filler).

    ``generate=False`` (preview staleness, pure): built-in loops are referenced by their path without generating
    them and a filler whose file disappeared is ignored. ``generate=True`` (rendering): built-in loops are generated
    on first use and a missing filler raises ``NOT_FOUND`` with a message for the user.
    """
    spec = clip_filler(clip)
    if spec is None:
        return {}
    fillers = svc("fillers")
    try:
        with session_scope() as s:
            path = (fillers.builtin_path(spec.ref) if spec.kind == "builtin" and not generate
                    else fillers.resolve(spec, s))
            duration = fillers.filler_duration(spec, s)
    except AppError:
        if generate:
            raise
        return {}
    return {"filler_path": str(path), "filler_ratio": spec.ratio, "filler_position": spec.position,
            "filler_offset": fillers.wrapped_offset(spec.offset, duration)}


def style_for_filler(style: SubtitleStyle, clip: Clip) -> SubtitleStyle:
    """Subtitles of a split-screen clip sit on the seam between the clip and the filler panel."""
    spec = clip_filler(clip)
    if spec is None:
        return style
    seam = spec.ratio if spec.position == "bottom" else 1.0 - spec.ratio
    return style.model_copy(update={"position_y": round(min(max(seam, 0.05), 0.95), 4)})


def project_source_ranges(project: Project) -> list[SourceRangeMap]:
    return _parse_list(SourceRangeMap, project.source_ranges)


def _file_exists(path: str | None) -> bool:
    return bool(path) and Path(path).is_file()  # type: ignore[arg-type]


def clip_dir_path(project_id: str, clip_id: str) -> Path:
    """Clip artifact directory *without* creating it (``core.paths.clip_dir`` creates it)."""
    return data_dir() / "projects" / project_id / "clips" / clip_id


def export_basename(clip: Clip) -> str:
    return f"{slugify(clip.title)}__{clip.id}"


# --------------------------------------------------------------------------- app settings
@dataclass(frozen=True)
class EffectiveConfig:
    """Env settings overridden by the persisted ``AppSettings``."""

    llm_model: str
    vision_model: str | None
    whisper_model: str
    prefer_hw_encoder: bool
    auto_resume: bool
    llm_provider: str = "ollama"  # "ollama" (local) or "openai"; llm_model/vision_model belong to this provider


def get_app_settings(session: Session) -> AppSettings:
    row = session.get(AppSettingRow, APP_SETTINGS_KEY)
    if row is None:
        return AppSettings()
    parsed = _parse(AppSettings, row.value)
    return parsed or AppSettings()


def save_app_settings(session: Session, value: AppSettings) -> AppSettings:
    row = session.get(AppSettingRow, APP_SETTINGS_KEY)
    data = value.model_dump(mode="json")
    if row is None:
        row = AppSettingRow(key=APP_SETTINGS_KEY, value=data)
    else:
        row.value = data
        row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return value


def effective_config(session: Session) -> EffectiveConfig:
    env = get_settings()
    app = get_app_settings(session)
    provider = app.llm_provider or env.llm_provider
    if provider == "openai":
        llm_model = app.openai_llm_model or env.openai_llm_model
        vision = (app.openai_vision_model or env.openai_vision_model) if app.vision_enabled else None
    else:
        llm_model = app.llm_model or env.llm_model
        vision = (app.vision_model or env.vision_model) if app.vision_enabled else None
    return EffectiveConfig(
        llm_model=llm_model,
        vision_model=vision or None,
        whisper_model=app.whisper_model or env.whisper_model,
        prefer_hw_encoder=app.prefer_hw_encoder and env.prefer_hw_encoder,
        auto_resume=app.auto_resume and env.auto_resume,
        llm_provider=provider,
    )


def make_llm_client(provider: str = "ollama") -> Any:
    """LLM client of the configured provider: local Ollama (default) or the OpenAI API. Both expose the same
    methods (``list_models``, ``ensure_model``, ``chat_json``, ``chat_text``, ``preload``, ``unload``…)."""
    settings = get_settings()
    if provider == "openai":
        return svc("openai_llm").OpenAIClient()
    return svc("llm").LLMClient(settings.ollama_url, settings.llm_timeout_s)


# --------------------------------------------------------------------------- cache fingerprints
# Every artifact name below maps to ``cache/<media_key>/<name>.<fingerprint(params)>.json``.
AUDIO_WAV_NAME = "audio_16k.wav"
SCENE_THRESHOLD = 27.0
SCENE_MIN_S = 1.0
VISUAL_SAMPLE_RATE = 5.0
WAVEFORM_PPS = 50
VISION_MAX_FRAMES = 40


def audio_signals_params() -> dict[str, Any]:
    return {"v": 1}


def waveform_params() -> dict[str, Any]:
    return {"v": 1, "pps": WAVEFORM_PPS}


def proxy_name() -> str:
    s = get_settings()
    return f"proxy_{s.analysis_proxy_width}w_{s.analysis_fps:g}fps.mp4"


def scenes_params() -> dict[str, Any]:
    s = get_settings()
    return {"v": 1, "threshold": SCENE_THRESHOLD, "min_scene_s": SCENE_MIN_S,
            "proxy_w": s.analysis_proxy_width, "fps": s.analysis_fps}


def visual_params() -> dict[str, Any]:
    s = get_settings()
    return {"v": 1, "sample_rate": VISUAL_SAMPLE_RATE, "proxy_w": s.analysis_proxy_width, "fps": s.analysis_fps}


# Post-processing (hallucination filter) version of cached transcripts; keep in sync with
# ``transcription.POSTPROCESS_VERSION`` (not imported here so this module loads without the ML services).
TRANSCRIPT_POSTPROCESS_VERSION = 2


def transcript_params(model: str, language: str | None) -> dict[str, Any]:
    return {"v": 1, "post": TRANSCRIPT_POSTPROCESS_VERSION, "model": model, "language": language or "auto"}


def whisper_raw_name(model: str, language: str | None) -> str:
    """Cache file name of the raw Whisper output (independent of the post-processing version)."""
    digest = hashlib.sha256(f"{model}|{language or 'auto'}".encode()).hexdigest()[:16]
    return f"whisper_raw.{digest}.json"


VISION_MIN_FRAMES = 6
VISION_S_PER_FRAME_SPARSE = 8.0  # no / little dialogue: captions are the main semantic signal
VISION_S_PER_FRAME_SPEECH = 30.0  # dense dialogue: captions only add visual context
VISION_DENSE_SPEECH_WPM = 60.0  # natural speech is ~130-160 words per minute


def vision_frame_budget(duration: float, transcript: Transcript | None) -> int:
    """Number of keyframes to caption (each costs ~2-3 s of VLM time on an M-series laptop).

    One frame per 8 s for visual-only / sparse-dialogue videos, one per 30 s when the transcript is dense
    (≥ 60 words per minute), clamped to ``[VISION_MIN_FRAMES, VISION_MAX_FRAMES]``.
    """
    if duration <= 0:
        return 0
    words = 0
    if transcript is not None and transcript.has_speech:
        for seg in transcript.segments:
            words += len(seg.words) if seg.words else len(seg.text.split())
    wpm = words / (duration / 60.0)
    per_frame = VISION_S_PER_FRAME_SPEECH if wpm >= VISION_DENSE_SPEECH_WPM else VISION_S_PER_FRAME_SPARSE
    return max(VISION_MIN_FRAMES, min(VISION_MAX_FRAMES, math.ceil(duration / per_frame)))


def vision_params(model: str, max_frames: int = VISION_MAX_FRAMES) -> dict[str, Any]:
    # v2: 384 px keyframes + near-duplicate frames skipped
    return {"v": 2, "model": model, "max_frames": max_frames}


def analysis_params(
    *,
    instructions: str,
    settings: GenerationSettings,
    llm_model: str | None,
    transcript: Transcript | None,
    scenes: SceneList | None,
    visual: VisualSignals | None,
    vision: VisionCaptions | None,
    audience: AudienceSignals | None = None,
) -> dict[str, Any]:
    """Fingerprint of everything the semantic analysis depends on.

    Includes the output language (titles/descriptions are written in ``subtitle_language``) and a content digest
    of the transcript/captions, so a re-filtered transcript with the same number of segments is not reused.
    """
    params: dict[str, Any] = {
        "v": 2,
        "instructions": instructions.strip(),
        "settings": {
            "clip_count": settings.clip_count,
            "min_duration": settings.min_duration,
            "max_duration": settings.max_duration,
            "content_types": sorted(settings.content_types),
            "source_language": settings.source_language,
            "output_language": (settings.subtitle_language or "").strip().lower() or None,
        },
        "llm_model": llm_model,
        "transcript": [transcript.version, transcript.model, transcript.language, _transcript_digest(transcript)]
        if transcript else None,
        "scenes": [scenes.version, len(scenes.scenes)] if scenes else None,
        "visual": [visual.version, len(visual.samples)] if visual else None,
        "vision": [vision.version, vision.model, _captions_digest(vision)] if vision else None,
    }
    if audience is not None:  # only when present, so caches of videos without chapters/heatmap stay valid
        params["audience"] = svc("audience").digest(audience)
    return params


def _transcript_digest(transcript: Transcript) -> str:
    h = hashlib.sha256()
    for seg in transcript.segments:
        h.update(f"{seg.start:.3f}|{seg.end:.3f}|{seg.text}\n".encode())
    return f"{len(transcript.segments)}:{h.hexdigest()[:16]}"


def _captions_digest(vision: VisionCaptions) -> str:
    h = hashlib.sha256()
    for cap in vision.captions:
        h.update(json.dumps(cap.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode())
    return f"{len(vision.captions)}:{h.hexdigest()[:16]}"


# --------------------------------------------------------------------------- artifact loaders (for API / jobs)
def project_cache(project: Project) -> ArtifactCache | None:
    return ArtifactCache(project.media_key) if project.media_key else None


def project_settings(project: Project) -> GenerationSettings:
    return _parse(GenerationSettings, project.settings or {}) or GenerationSettings()


def _load_latest[M: BaseModel](cache: ArtifactCache, name: str, model: type[M]) -> M | None:
    files = sorted(cache.root.glob(f"{name}.*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files:
        try:
            envelope = json.loads(f.read_text(encoding="utf-8"))
            return model.model_validate(envelope["data"])
        except (OSError, ValueError, KeyError, ValidationError):
            continue
    return None


def load_transcript(project: Project, whisper_model: str | None = None) -> Transcript | None:
    cache = project_cache(project)
    if cache is None:
        return None
    if whisper_model:
        t = cache.load("transcript", Transcript, transcript_params(whisper_model, project_settings(project).source_language))
        if t is not None:
            return t
    return _load_latest(cache, "transcript", Transcript)


def load_scenes(project: Project) -> SceneList | None:
    cache = project_cache(project)
    return cache.load("scenes", SceneList, scenes_params()) if cache else None


def load_visual(project: Project) -> VisualSignals | None:
    cache = project_cache(project)
    return cache.load("visual", VisualSignals, visual_params()) if cache else None


SpeakersFor = Callable[[float, float], SpeakerTrack | None]


def speakers_provider(method: ReframeMethod | str, media_path: Path | str | None, cache: ArtifactCache | None,
                      visual: VisualSignals | None, info: MediaInfo, aspect: AspectRatio,
                      token: CancelToken | None = None) -> SpeakersFor | None:
    """Active-speaker analysis for Smart Crop, per source range (``None`` when it cannot apply). The costly
    analysis only runs for ranges where several people talk and do not fit in the frame together."""
    if ReframeMethod(method) != ReframeMethod.SMART or not media_path or cache is None:
        return None
    wav = cache.path(AUDIO_WAV_NAME)

    def get(start: float, end: float) -> SpeakerTrack | None:
        if not svc("reframing").wants_speakers(visual, start, end, info.width, info.height, aspect):
            return None
        track: SpeakerTrack | None = svc("speakers").speaker_track(Path(media_path), wav, start, end, cache=cache,
                                                                    token=token)
        return track

    return get


def project_speakers(project: Project, method: ReframeMethod | str, aspect: AspectRatio,
                     visual: VisualSignals | None, token: CancelToken | None = None) -> SpeakersFor | None:
    if not project.media_path or not project.media_info:
        return None
    return speakers_provider(method, project.media_path, project_cache(project), visual,
                             MediaInfo.model_validate(project.media_info), aspect, token)


def load_waveform(project: Project) -> Waveform | None:
    cache = project_cache(project)
    return cache.load("waveform", Waveform, waveform_params()) if cache else None


def load_audio_signals(project: Project) -> AudioSignals | None:
    cache = project_cache(project)
    return cache.load("audio_signals", AudioSignals, audio_signals_params()) if cache else None


def project_media_info(project: Project) -> MediaInfo:
    """MediaInfo of the imported source, or ``CONFLICT`` when the video has not been imported yet."""
    info = _parse(MediaInfo, project.media_info)
    if info is None or not _file_exists(project.media_path):
        raise AppError(ErrorCode.CONFLICT, "The source video has not been imported yet", recoverable=True)
    return info


# --------------------------------------------------------------------------- conversions
def _error_info(raw: dict[str, Any] | None) -> ErrorInfo | None:
    if not raw:
        return None
    try:
        return ErrorInfo.model_validate(raw)
    except ValidationError:
        return ErrorInfo(code=str(raw.get("code", "internal_error")), message=str(raw.get("message", "")))


def job_to_read(job: Job) -> JobRead:
    stages: list[StageState] = []
    for raw in job.stages or []:
        st = _parse(StageState, raw)
        if st is not None:
            stages.append(st)
    return JobRead(
        id=job.id,
        project_id=job.project_id,
        kind=JobKind(job.kind),
        status=JobStatus(job.status),
        title=job.title,
        stages=stages,
        current_stage=job.current_stage,
        progress=max(0.0, min(1.0, job.progress)),
        message=job.message,
        error=_error_info(job.error),
        result=job.result or {},
        created_at=aware(job.created_at),  # type: ignore[arg-type]
        started_at=aware(job.started_at),
        finished_at=aware(job.finished_at),
    )


def clip_counts(session: Session, project_ids: list[str]) -> dict[str, int]:
    if not project_ids:
        return {}
    rows = session.exec(
        select(Clip.project_id, func.count(col(Clip.id)))
        .where(col(Clip.project_id).in_(project_ids))
        .group_by(col(Clip.project_id))
    ).all()
    return {pid: int(n) for pid, n in rows}


def _project_urls(project: Project) -> tuple[str | None, str | None]:
    v = _epoch(project.updated_at)
    thumb = f"/api/media/projects/{project.id}/thumbnail?v={v}" if _file_exists(project.thumbnail_path) else None
    source = f"/api/media/projects/{project.id}/source?v={v}" if _file_exists(project.media_path) else None
    return thumb, source


def project_to_summary(project: Project, clip_count: int) -> ProjectSummary:
    thumb, _ = _project_urls(project)
    return ProjectSummary(
        id=project.id,
        title=project.title,
        author=project.author,
        source_type=SourceType(project.source_type),
        source_url=project.source_url,
        duration=project.duration,
        status=ProjectStatus(project.status),
        thumbnail_url=thumb,
        clip_count=clip_count,
        created_at=aware(project.created_at),  # type: ignore[arg-type]
        updated_at=aware(project.updated_at),  # type: ignore[arg-type]
        last_job_id=project.last_job_id,
    )


def project_to_read(project: Project, clip_count: int, last_job: Job | None = None) -> ProjectRead:
    summary = project_to_summary(project, clip_count)
    _, source = _project_urls(project)
    return ProjectRead(
        **summary.model_dump(),
        instructions=project.instructions,
        settings=project_settings(project),
        metadata=_parse(SourceMetadata, project.source_metadata),
        media_info=_parse(MediaInfo, project.media_info),
        rights=_parse(RightsAssessment, project.rights),
        rights_confirmation=_parse(RightsConfirmation, project.rights_confirmation),
        rights_confirmed_at=aware(project.rights_confirmed_at),
        attribution=_parse(Attribution, project.attribution),
        error=_error_info(project.error),
        selection_mode=project.selection_mode,
        transcript_language=project.transcript_language,
        has_speech=project.has_speech,
        analysis_warnings=list(project.analysis_warnings or []),
        source_video_url=source,
        source_ranges=project_source_ranges(project),
        last_job=job_to_read(last_job) if last_job else None,
    )


def project_read_from_db(session: Session, project: Project) -> ProjectRead:
    count = clip_counts(session, [project.id]).get(project.id, 0)
    last_job = session.get(Job, project.last_job_id) if project.last_job_id else None
    return project_to_read(project, count, last_job)


def _scores(raw: dict[str, Any] | None) -> ClipScores:
    parsed = _parse(ClipScores, raw) if raw else None
    # Manual clips are not scored: zeros, and origin="manual" tells the UI they are unscored.
    return parsed or ClipScores(interest=0, retention=0, visual_quality=0, hook=0, overall=0)


def preview_is_stale(clip: Clip, project: Project) -> bool:
    """True when the preview on disk was not rendered from the clip's current settings."""
    if not clip.preview_spec_hash or not _file_exists(clip.preview_path):
        return True
    try:
        spec = build_render_spec(clip, project, preview=True, write_files=False)
        return svc("rendering").spec_hash(spec) != clip.preview_spec_hash
    except Exception as exc:  # services missing / media gone: cannot tell → report stale
        log.debug("preview_stale computation failed", extra=ctx(clip_id=clip.id, error=str(exc)))
        return True


def clip_to_read(clip: Clip, project: Project | None) -> ClipRead:
    v = _epoch(clip.updated_at)
    preview_url = f"/api/media/clips/{clip.id}/preview?v={v}" if _file_exists(clip.preview_path) else None
    thumb_url = f"/api/media/clips/{clip.id}/thumbnail?v={v}" if _file_exists(clip.thumbnail_path) else None
    export_url = f"/api/media/clips/{clip.id}/export?v={v}" if _file_exists(clip.export_path) else None
    return ClipRead(
        id=clip.id,
        project_id=clip.project_id,
        project_title=project.title if project else None,
        rank=clip.rank,
        origin=ClipOrigin(clip.origin),
        status=ClipStatus(clip.status),
        start=clip.start,
        end=clip.end,
        duration=round(max(0.0, clip_output_duration(clip)), 3),  # output duration (segments concatenated)
        title=clip.title,
        description=clip.description,
        rationale=clip.rationale,
        category=clip.category,
        scores=_scores(clip.scores),
        transcript_excerpt=clip.transcript_excerpt,
        hashtags=list(clip.hashtags or []),
        reframe=_parse(ReframePlan, clip.reframe or {}) or ReframePlan(),
        subtitles_enabled=clip.subtitles_enabled,
        subtitle_style=_parse(SubtitleStyle, clip.subtitle_style or {}) or SubtitleStyle(),
        subtitle_track=_parse(SubtitleTrack, clip.subtitle_track),
        volume=clip.volume,
        export_settings=_parse(ExportSettings, clip.export_settings or {}) or ExportSettings(),
        reviewed=clip.reviewed,
        creator_notes=clip.creator_notes,
        attribution_text=clip.attribution_text,
        segments=clip_segments(clip),
        overlays=clip_overlays(clip),
        zooms=clip_zooms(clip),
        publish=_parse(PublishTexts, clip.publish),
        template_id=clip.template_id,
        filler=clip_filler(clip),
        motion=clip_motion(clip),
        preview_url=preview_url,
        preview_stale=preview_is_stale(clip, project) if project else True,
        thumbnail_url=thumb_url,
        export_url=export_url,
        exported_at=aware(clip.exported_at),
        created_at=aware(clip.created_at),  # type: ignore[arg-type]
        updated_at=aware(clip.updated_at),  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------- render spec
def render_segments_of(segments: list[ClipSegment]) -> list[RenderSegment]:
    """``RenderSpec.segments`` of a clip's segments (same as ``rendering.render_segments``)."""
    return [RenderSegment(start=s.start, end=s.end, transition_in=s.transition_in.type,
                          transition_duration=s.transition_in.duration) for s in segments]


def render_zooms_of(zooms: list[ZoomEvent]) -> list[RenderZoom]:
    """``RenderSpec.zooms`` of a clip's zooms (same as ``rendering.render_zooms``)."""
    return [RenderZoom(start=z.start, end=z.end, scale=z.scale, x=z.x, y=z.y, ease=z.ease) for z in zooms]


@dataclass(frozen=True)
class BrandFiles:
    """Brand elements of a clip's template resolved to files (from ``templates.brand_assets_for``)."""

    fields: dict[str, Any]  # RenderSpec fields (watermark_* / intro_* / outro_*)
    watermark: Any = None  # composition.Watermark | None
    intro: Any = None  # composition.Bumper | None
    outro: Any = None
    asset_paths: dict[str, Path] | None = None


def clip_brand(clip: Clip, *, include_bumpers: bool) -> BrandFiles:
    """Watermark (+ intro/outro when ``include_bumpers``) of the clip's brand template, resolved to files.

    Missing templates or asset files are skipped (the clip renders without them). Images used as bumpers are shown
    for ``Bumper.duration``; videos keep their own length (capped by the renderer).
    """
    if not clip.template_id:
        return BrandFiles(fields={})
    templates = importlib.import_module("app.services.templates")
    with session_scope() as s:
        brand = templates.brand_assets_for(s, clip.template_id)
    fields: dict[str, Any] = {}
    paths: dict[str, Path] = {}
    if brand.watermark is not None and brand.watermark_file is not None:
        wm = brand.watermark
        fields.update(watermark_path=brand.watermark_file.path, watermark_position=wm.position,
                      watermark_scale=wm.scale, watermark_opacity=wm.opacity, watermark_margin=wm.margin)
        paths[wm.asset_id] = Path(brand.watermark_file.path)
    intro = outro = None
    if include_bumpers:
        for name, bumper, file in (("intro", brand.intro, brand.intro_file), ("outro", brand.outro, brand.outro_file)):
            if bumper is None or file is None:
                continue
            fields[f"{name}_path"] = file.path
            fields[f"{name}_duration"] = bumper.duration if file.kind == "image" else None
            paths[bumper.asset_id] = Path(file.path)
        intro, outro = brand.intro if brand.intro_file else None, brand.outro if brand.outro_file else None
    return BrandFiles(fields=fields, watermark=brand.watermark if brand.watermark_file else None, intro=intro,
                      outro=outro, asset_paths=paths)


def build_render_spec(
    clip: Clip,
    project: Project,
    *,
    preview: bool,
    export_settings: ExportSettings | None = None,
    write_files: bool = True,
    output_path: Path | None = None,
    audio_signals: AudioSignals | None = None,
    prefer_hw_encoder: bool | None = None,
) -> RenderSpec:
    """Build the ``RenderSpec`` of a clip (shared by previews, exports and ``preview_stale``).

    v2 composition: several segments → ``RenderSpec.segments`` (output = segments concatenated, transitions at the
    cuts; ``remove_silences`` does not apply: silences are removed as visible segments). One segment → the v1
    single-range graph (``start``/``end`` + optional silence removal), byte-identical to v1 when no v2 feature
    is used. Both carry the zooms, ONE ASS file (subtitles + text overlays, output time) and the template's
    watermark. Intro/outro bumpers are added to exports only: previews keep the editor's output timeline (t = 0
    is the first frame of the clip).

    With ``write_files=False`` nothing is written (pure); otherwise the ASS file referenced by the spec is written
    into the clip directory. The ASS file name embeds a hash of its content, so any subtitle/overlay change changes
    the spec hash.
    """
    rendering = svc("rendering")
    info = project_media_info(project)
    es = export_settings or _parse(ExportSettings, clip.export_settings or {}) or ExportSettings()
    if preview:
        out_w, out_h = rendering.preview_size(es.aspect_ratio)
    else:
        out_w, out_h = rendering.output_size(es.aspect_ratio, es.resolution)
    src_fps = info.fps if info.fps and info.fps > 0 else 30.0
    fps = min(es.fps or src_fps, 60.0)
    if preview:
        fps = min(fps, 30.0)

    segments = clip_segments(clip)
    multi = len(segments) > 1
    start, end = (segments[0].start, segments[0].end) if not multi else (clip.start, clip.end)
    keep: list[tuple[float, float]] | None = None
    if es.remove_silences and not multi:
        signals = audio_signals or load_audio_signals(project)
        if signals is not None:
            keep = rendering.keep_segments_from_silences(signals.silences, start, end, es.min_silence_s)

    cdir = clip_dir_path(project.id, clip.id)
    ass_path: Path | None = None
    track = _parse(SubtitleTrack, clip.subtitle_track)
    burn_subs = bool(clip.subtitles_enabled and track is not None and track.cues and (preview or es.burn_subtitles))
    overlays = clip_overlays(clip)
    if burn_subs or overlays:
        subtitles = svc("subtitles")
        style = style_for_filler(_parse(SubtitleStyle, clip.subtitle_style or {}) or SubtitleStyle(), clip)
        timed = None
        if burn_subs and track is not None:
            timed = subtitles.retime_track(track, keep) if keep else track
        if overlays:
            text: str = subtitles.to_ass(timed, style, out_w, out_h, overlays=overlays)
        else:
            text = subtitles.to_ass(timed, style, out_w, out_h)
        kind = "preview" if preview else "export"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        ass_path = cdir / f"subs_{kind}_{digest}.ass"
        if write_files:
            cdir.mkdir(parents=True, exist_ok=True)
            if not ass_path.exists():
                atomic_write_text(ass_path, text)
            for old in cdir.glob(f"subs_{kind}_*.ass"):
                if old != ass_path:
                    old.unlink(missing_ok=True)

    if output_path is None:
        if preview:
            output_path = cdir / "preview.mp4"
        else:
            output_path = data_dir() / "exports" / project.id / f"{export_basename(clip)}.mp4"
    if prefer_hw_encoder is None:
        with session_scope() as s:
            prefer_hw_encoder = effective_config(s).prefer_hw_encoder
    prefer_hw = prefer_hw_encoder
    brand = clip_brand(clip, include_bumpers=not preview)

    return RenderSpec(
        source_path=str(project.media_path),
        source_width=info.width,
        source_height=info.height,
        source_fps=src_fps,
        source_has_audio=info.has_audio,
        start=start,
        end=end,
        output_path=str(output_path),
        out_width=out_w,
        out_height=out_h,
        fps=fps,
        reframe=_parse(ReframePlan, clip.reframe or {}) or ReframePlan(),
        ass_path=str(ass_path) if ass_path else None,
        fonts_dir=str(get_settings().fonts_dir),
        volume=clip.volume,
        normalize_audio=es.normalize_audio,
        keep_segments=keep,
        segments=render_segments_of(segments) if multi else None,
        zooms=render_zooms_of(clip_zooms(clip)),
        **brand.fields,
        **filler_render_fields(clip, generate=write_files),
        **motion_render_fields(clip, out_w=out_w, out_h=out_h, fps=fps, kind="preview" if preview else "export",
                               directory=cdir),
        preview=preview,
        encoder=rendering.choose_encoder(prefer_hw),
        video_bitrate_mbps=None if preview else es.video_bitrate_mbps,
    )


# --------------------------------------------------------------------------- subtitles
def ensure_subtitle_track(
    clip: Clip,
    project: Project,
    *,
    force: bool = False,
    transcript: Transcript | None = None,
) -> SubtitleTrack | None:
    """(Re)build ``clip.subtitle_track`` from the transcript unless the user edited it (or ``force``).

    Mutates ``clip.subtitle_track`` (caller commits). Returns the resulting track (``None`` without speech).
    """
    current = _parse(SubtitleTrack, clip.subtitle_track)
    if current is not None and current.edited and not force:
        return current
    transcript = transcript or load_transcript(project)
    if transcript is None or not transcript.has_speech:
        clip.subtitle_track = None
        return None
    style = _parse(SubtitleStyle, clip.subtitle_style or {}) or SubtitleStyle()
    track = build_clip_track(transcript, clip_segments(clip), style)
    clip.subtitle_track = track.model_dump(mode="json")
    return track


def build_clip_track(transcript: Transcript, segments: list[ClipSegment], style: SubtitleStyle,
                     language: str | None = None) -> SubtitleTrack:
    """Subtitle track of a clip in OUTPUT time: one range → ``build_track``; several segments →
    ``build_track_for_segments`` (cues never span a cut)."""
    subtitles = svc("subtitles")
    lang = language or transcript.language
    if len(segments) == 1:
        track: SubtitleTrack = subtitles.build_track(transcript, segments[0].start, segments[0].end, style, lang)
    else:
        track = subtitles.build_track_for_segments(transcript, segments, style, lang)
    return track


def _lang(code: str | None) -> str | None:
    return code.split("-")[0].lower() if code else None


def needs_translation(track: SubtitleTrack | None, target_language: str | None) -> bool:
    return bool(track and track.cues and target_language and _lang(target_language) != _lang(track.language))


async def translate_clip_subtitles(clip_id: str, ml_lock: asyncio.Semaphore, token: CancelToken | None = None) -> bool:
    """Translate a clip's (unedited) subtitle track into the project's ``subtitle_language`` and save it.

    Waits for ``ml_lock`` (Whisper/LLM are serialized), so it must run in a job or a background task, never
    inline in a request. The result is only saved if the clip's track did not change meanwhile (re-trimmed or
    edited by the user). Returns True when a translated track was saved; errors are logged, never raised
    (except cancellation): the source-language track stays and its ``language`` field shows it.
    """
    def _snapshot() -> tuple[SubtitleTrack, str, str] | None:
        with session_scope() as s:
            clip = s.get(Clip, clip_id)
            project = s.get(Project, clip.project_id) if clip else None
            if clip is None or project is None:
                return None
            track = _parse(SubtitleTrack, clip.subtitle_track)
            target = project_settings(project).subtitle_language
            if track is None or track.edited or not needs_translation(track, target):
                return None
            assert target is not None
            return track, target, effective_config(s).llm_model

    if _snapshot() is None:
        return False
    with session_scope() as s:
        provider = effective_config(s).llm_provider
    llm = make_llm_client(provider)
    try:
        async with ml_lock:
            snap = _snapshot()  # re-read: the track may have changed (or been translated) while waiting
            if snap is None:
                return False
            track, target, model = snap
            await llm.ensure_model(model, token=token)
            translated: SubtitleTrack = await svc("subtitles").translate_track(track, target, llm, model, token)
    except AppError as exc:
        if exc.code == ErrorCode.CANCELLED:
            raise
        log.warning("subtitle translation failed", extra=ctx(clip_id=clip_id, error=exc.message))
        return False
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("subtitle translation failed", extra=ctx(clip_id=clip_id, error=str(exc)[:300]))
        return False
    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        if clip is None or clip.subtitle_track != track.model_dump(mode="json"):
            return False  # changed while translating: the newer state wins
        clip.subtitle_track = translated.model_dump(mode="json")
        clip.updated_at = utcnow()
        s.add(clip)
        s.commit()
        s.refresh(clip)
        publish_clip(clip, s.get(Project, clip.project_id))
    return True


# --------------------------------------------------------------------------- events
def publish_job(job: Job) -> None:
    bus.publish("job.updated", job_to_read(job).model_dump(mode="json"))


def publish_project(session: Session, project: Project) -> None:
    count = clip_counts(session, [project.id]).get(project.id, 0)
    bus.publish("project.updated", project_to_summary(project, count).model_dump(mode="json"))


def publish_clip(clip: Clip, project: Project | None) -> None:
    try:
        bus.publish("clip.updated", clip_to_read(clip, project).model_dump(mode="json"))
    except Exception as exc:  # never break a caller because of an event
        log.warning("could not publish clip.updated", extra=ctx(clip_id=clip.id, error=str(exc)))


def publish_clips_changed(project_id: str) -> None:
    bus.publish("clips.changed", {"project_id": project_id})


# --------------------------------------------------------------------------- misc helpers
def set_project_status(
    session: Session,
    project_id: str | None,
    status: ProjectStatus,
    *,
    error: dict[str, Any] | bool | None = False,
) -> Project | None:
    """Update a project's status (``error=False`` keeps the stored error, ``None`` clears it) and publish."""
    if not project_id:
        return None
    project = session.get(Project, project_id)
    if project is None:
        return None
    project.status = status.value
    if error is not False:
        project.error = error  # type: ignore[assignment]
    project.updated_at = utcnow()
    session.add(project)
    session.commit()
    publish_project(session, project)
    return project


def remove_file(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("could not remove file", extra=ctx(path=path, error=str(exc)))
