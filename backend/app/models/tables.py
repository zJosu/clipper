"""SQLite tables (SQLModel). Nested structures are stored as JSON and validated through ``app.schemas``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Project(SQLModel, table=True):
    __tablename__ = "projects"

    id: str = Field(default_factory=new_id, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime = Field(default_factory=utcnow)

    # Source
    source_type: str  # SourceType
    source_url: str | None = None
    upload_id: str | None = None  # for local imports
    media_key: str | None = Field(default=None, index=True)  # cache key (see ARCHITECTURE §3)
    title: str = "Untitled"
    author: str | None = None
    author_url: str | None = None
    duration: float | None = None
    thumbnail_path: str | None = None
    source_metadata: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # SourceMetadata
    media_path: str | None = None
    media_info: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # MediaInfo

    # Rights
    rights: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # RightsAssessment
    rights_confirmation: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    rights_confirmed_at: datetime | None = None
    attribution: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # Attribution

    # Generation
    instructions: str = ""
    settings: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # GenerationSettings
    status: str = Field(default="draft", index=True)  # ProjectStatus
    error: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    selection_mode: str | None = None  # "ai" | "signals_only"
    transcript_language: str | None = None
    has_speech: bool | None = None
    analysis_warnings: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # v2: work↔original time map when only some ranges of the source were imported (SourceRangeMap[])
    source_ranges: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON))
    batch_id: str | None = Field(default=None, index=True)
    last_job_id: str | None = None


class Clip(SQLModel, table=True):
    __tablename__ = "clips"

    id: str = Field(default_factory=new_id, primary_key=True)
    project_id: str = Field(foreign_key="projects.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    rank: int = 0
    origin: str = "ai"  # ClipOrigin
    status: str = Field(default="proposed", index=True)  # ClipStatus
    start: float
    end: float
    title: str
    description: str = ""
    rationale: str = ""
    category: str = "general"
    scores: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # ClipScores
    transcript_excerpt: str = ""
    hashtags: list[str] = Field(default_factory=list, sa_column=Column(JSON))

    # Editing
    reframe: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # ReframePlan
    subtitles_enabled: bool = True
    subtitle_style: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # SubtitleStyle
    subtitle_track: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # SubtitleTrack
    volume: float = 1.0
    export_settings: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # ExportSettings
    # v2 composition (schemas/composition.py). NULL/empty segments → legacy single segment [start, end].
    segments: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON))  # ClipSegment[]
    overlays: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON))  # TextOverlay[]
    zooms: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON))  # ZoomEvent[]
    publish: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # PublishTexts
    template_id: str | None = None
    filler: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # FillerSpec (split screen)
    motion: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))  # MotionSpec (motion graphics)

    # Human review
    reviewed: bool = False
    creator_notes: str = ""  # original narration / analysis added by the user
    attribution_text: str = ""

    # Artifacts
    preview_path: str | None = None
    preview_spec_hash: str | None = None  # hash of the RenderSpec used for the current preview
    thumbnail_path: str | None = None
    export_path: str | None = None
    exported_at: datetime | None = None


class Job(SQLModel, table=True):
    __tablename__ = "jobs"

    id: str = Field(default_factory=new_id, primary_key=True)
    project_id: str | None = Field(default=None, index=True)
    kind: str  # JobKind
    status: str = Field(default="queued", index=True)  # JobStatus
    created_at: datetime = Field(default_factory=utcnow, index=True)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)

    title: str = ""
    stages: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))  # StageState[]
    current_stage: str | None = None
    progress: float = 0.0  # 0-1, derived from real stage progress
    message: str = ""
    error: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # kind-specific input
    result: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    cancel_requested: bool = False
    attempts: int = 0


class AppSettingRow(SQLModel, table=True):
    __tablename__ = "app_settings"

    key: str = Field(primary_key=True)
    value: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    updated_at: datetime = Field(default_factory=utcnow)


class Upload(SQLModel, table=True):
    __tablename__ = "uploads"

    id: str = Field(default_factory=new_id, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    filename: str
    path: str
    size_bytes: int = 0
    media_info: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    project_id: str | None = None


class BrandTemplateRow(SQLModel, table=True):
    __tablename__ = "brand_templates"

    id: str = Field(default_factory=new_id, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    name: str
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # BrandTemplate
    is_default: bool = False


class Asset(SQLModel, table=True):
    """User-uploaded brand asset (watermark image, intro/outro video or image) stored under data/assets/."""

    __tablename__ = "assets"

    id: str = Field(default_factory=new_id, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    filename: str
    path: str
    kind: str  # "image" | "video"
    width: int | None = None
    height: int | None = None
    duration: float | None = None
