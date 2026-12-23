"""Request / response models of the REST API (source of the generated frontend types)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.analysis import ClipScores
from app.schemas.common import (
    ClipOrigin,
    ClipStatus,
    JobKind,
    JobStatus,
    Model,
    ProjectStatus,
    SourceType,
    StageStatus,
)
from app.schemas.composition import (
    BrandTemplate,
    ClipSegment,
    FillerSpec,
    MotionSpec,
    PublishTexts,
    SourceRangeMap,
    TextOverlay,
    ZoomEvent,
)
from app.schemas.editing import ExportSettings, ReframePlan, SubtitleStyle, SubtitleTrack
from app.schemas.media import Attribution, MediaInfo, RightsAssessment, RightsConfirmation, SourceMetadata
from app.schemas.settings import GenerationSettings


class ErrorInfo(Model):
    code: str
    message: str
    recoverable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(Model):
    error: ErrorInfo


# --------------------------------------------------------------------------- sources
class ProbeRequest(Model):
    url: str


class ProbeResponse(Model):
    metadata: SourceMetadata
    rights: RightsAssessment
    attribution: Attribution
    cached: bool = False  # media already imported for another project


class UploadRead(Model):
    id: str
    filename: str
    size_bytes: int
    media_info: MediaInfo | None
    created_at: datetime


# --------------------------------------------------------------------------- jobs
class StageState(Model):
    key: str
    label: str
    status: StageStatus = StageStatus.PENDING
    progress: float = 0.0  # 0-1, measured
    message: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: ErrorInfo | None = None


class JobRead(Model):
    id: str
    project_id: str | None
    kind: JobKind
    status: JobStatus
    title: str
    stages: list[StageState]
    current_stage: str | None
    progress: float
    message: str
    error: ErrorInfo | None
    result: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


# --------------------------------------------------------------------------- projects
class UrlSource(Model):
    type: Literal["url"] = "url"
    url: str


class UploadSource(Model):
    type: Literal["upload"] = "upload"
    upload_id: str


class ProjectCreate(Model):
    source: UrlSource | UploadSource = Field(discriminator="type")
    instructions: str = Field(default="", max_length=4000)
    settings: GenerationSettings = Field(default_factory=GenerationSettings)
    rights_confirmation: RightsConfirmation


class ProjectUpdate(Model):
    title: str | None = Field(default=None, max_length=300)
    instructions: str | None = Field(default=None, max_length=4000)
    settings: GenerationSettings | None = None


class ReanalyzeRequest(Model):
    instructions: str | None = Field(default=None, max_length=4000)
    settings: GenerationSettings | None = None
    replace_existing: bool = True  # delete non-manual, non-exported clips first


class ProjectSummary(Model):
    id: str
    title: str
    author: str | None
    source_type: SourceType
    source_url: str | None
    duration: float | None
    status: ProjectStatus
    thumbnail_url: str | None
    clip_count: int
    created_at: datetime
    updated_at: datetime
    last_job_id: str | None


class ProjectRead(ProjectSummary):
    instructions: str
    settings: GenerationSettings
    metadata: SourceMetadata | None
    media_info: MediaInfo | None
    rights: RightsAssessment | None
    rights_confirmation: RightsConfirmation | None
    rights_confirmed_at: datetime | None
    attribution: Attribution | None
    error: ErrorInfo | None
    selection_mode: str | None
    transcript_language: str | None
    has_speech: bool | None
    analysis_warnings: list[str]
    source_video_url: str | None  # media endpoint for the imported file
    source_ranges: list[SourceRangeMap]  # work↔original time map ([] or one piece = whole video)
    last_job: JobRead | None = None


# --------------------------------------------------------------------------- clips
class ClipRead(Model):
    id: str
    project_id: str
    project_title: str | None = None
    rank: int
    origin: ClipOrigin
    status: ClipStatus
    start: float
    end: float
    duration: float
    title: str
    description: str
    rationale: str
    category: str
    scores: ClipScores
    transcript_excerpt: str
    hashtags: list[str]
    reframe: ReframePlan
    subtitles_enabled: bool
    subtitle_style: SubtitleStyle
    subtitle_track: SubtitleTrack | None
    volume: float
    export_settings: ExportSettings
    reviewed: bool
    creator_notes: str
    attribution_text: str
    # v2 composition (see schemas/composition.py for time conventions)
    segments: list[ClipSegment]  # never empty in responses (legacy clips → one segment [start, end])
    overlays: list[TextOverlay]
    zooms: list[ZoomEvent]
    publish: PublishTexts | None
    template_id: str | None
    filler: FillerSpec | None = None  # split screen with a filler video (None = full frame)
    motion: MotionSpec | None = None  # animated keywords / progress bar / call to action (HyperFrames)
    preview_url: str | None
    preview_stale: bool  # current settings differ from the rendered preview
    thumbnail_url: str | None
    export_url: str | None
    exported_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ClipCreate(Model):
    """Manual extraction by timestamps (Phase 1)."""

    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(default="", max_length=200)


class ClipUpdate(Model):
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, max_length=200)
    description: str | None = None
    category: str | None = None
    status: ClipStatus | None = None
    reframe: ReframePlan | None = None
    subtitles_enabled: bool | None = None
    subtitle_style: SubtitleStyle | None = None
    subtitle_track: SubtitleTrack | None = None
    volume: float | None = Field(default=None, ge=0, le=3)
    export_settings: ExportSettings | None = None
    reviewed: bool | None = None
    creator_notes: str | None = Field(default=None, max_length=10000)
    attribution_text: str | None = Field(default=None, max_length=4000)
    hashtags: list[str] | None = None
    # v2: when segments change, the server remaps reframe keyframes / cues / overlays / zooms through source time
    # unless the same request also provides those tracks explicitly (then they are taken as-is, in output time).
    segments: list[ClipSegment] | None = Field(default=None, min_length=1, max_length=60)
    overlays: list[TextOverlay] | None = Field(default=None, max_length=40)
    zooms: list[ZoomEvent] | None = Field(default=None, max_length=60)
    publish: PublishTexts | None = None
    template_id: str | None = None
    # split screen: set to enable/change, send ``null`` explicitly to remove it (absent = unchanged)
    filler: FillerSpec | None = None
    # motion graphics layer: same convention (``null`` removes it, absent = unchanged)
    motion: MotionSpec | None = None


class RegenerateSubtitlesRequest(Model):
    language: str | None = None  # translate to this language (None → transcript language)


class ExportRequest(Model):
    settings: ExportSettings | None = None  # None → clip.export_settings


class BatchExportRequest(Model):
    clip_ids: list[str] = Field(min_length=1, max_length=100)
    settings: ExportSettings | None = None


class ClipList(Model):
    items: list[ClipRead]
    total: int


# --------------------------------------------------------------------------- system
class ModelStatus(Model):
    name: str
    installed: bool
    detail: str = ""


class Capabilities(Model):
    ffmpeg_path: str
    ffmpeg_version: str | None
    ffmpeg_ok: bool
    has_libass: bool
    has_videotoolbox: bool
    has_libx264: bool
    ollama_reachable: bool
    ollama_models: list[str]
    llm_provider: Literal["ollama", "openai"] = "ollama"  # where llm/vision run
    openai_configured: bool = False  # an OpenAI API key is set (OPENAI_API_KEY in .env)
    openai_models: list[str] = Field(default_factory=list)  # models available to that key (when provider=openai)
    motion: ModelStatus | None = None  # motion graphics renderer (HyperFrames on Node.js)
    llm: ModelStatus
    vision: ModelStatus | None
    whisper: ModelStatus
    face_detector: ModelStatus
    fonts: list[str]
    disk_free_gb: float
    data_dir: str
    warnings: list[str] = Field(default_factory=list)


class ContentTypeOption(Model):
    id: str
    label: str


class WsEvent(Model):
    type: Literal[
        "job.updated",
        "project.updated",
        "project.deleted",
        "clip.updated",
        "clip.deleted",
        "clips.changed",
        "upload.progress",
        "ping",  # keep-alive sent by the server every 20 s; clients ignore it
    ]
    data: dict[str, Any]


# --------------------------------------------------------------------------- v2: batch, templates
class BatchProjectCreate(Model):
    urls: list[str] = Field(min_length=1, max_length=50)
    instructions: str = Field(default="", max_length=4000)
    settings: GenerationSettings = Field(default_factory=GenerationSettings)
    rights_confirmation: RightsConfirmation  # applied to every URL (each one is still validated)


class BatchItemError(Model):
    url: str
    error: ErrorInfo


class BatchProjectResult(Model):
    projects: list[ProjectRead]
    errors: list[BatchItemError]


class ApplyTemplateRequest(Model):
    template_id: str
    clip_ids: list[str] = Field(min_length=1, max_length=200)


class TemplateWrite(BrandTemplate):
    is_default: bool = False
