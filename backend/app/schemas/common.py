"""Shared enums and small value types."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    """Base for all schemas: strict-ish, forbids unknown fields on input."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class SourceType(StrEnum):
    YOUTUBE = "youtube"
    URL = "url"  # other yt-dlp supported site
    LOCAL = "local"


class AspectRatio(StrEnum):
    VERTICAL = "9:16"
    SQUARE = "1:1"
    PORTRAIT = "4:5"
    LANDSCAPE = "16:9"

    @property
    def ratio(self) -> tuple[int, int]:
        w, h = self.value.split(":")
        return int(w), int(h)


class Resolution(StrEnum):
    P720 = "720p"
    P1080 = "1080p"
    P2160 = "4k"

    @property
    def short_side(self) -> int:
        return {"720p": 720, "1080p": 1080, "4k": 2160}[self.value]


class ReframeMethod(StrEnum):
    CENTER = "center"
    SMART = "smart"
    MANUAL = "manual"
    FIT = "fit"
    SPLIT = "split"


class RightsBasis(StrEnum):
    OWN_CONTENT = "own_content"
    EXPLICIT_PERMISSION = "explicit_permission"
    CREATIVE_COMMONS = "creative_commons"
    PUBLIC_DOMAIN = "public_domain"
    OTHER = "other"


class LicenseKind(StrEnum):
    CREATIVE_COMMONS = "creative_commons"
    STANDARD = "standard"  # e.g. "Standard YouTube License"
    PUBLIC_DOMAIN = "public_domain"
    UNKNOWN = "unknown"
    LOCAL_FILE = "local_file"


class ProjectStatus(StrEnum):
    DRAFT = "draft"
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class JobKind(StrEnum):
    PIPELINE = "pipeline"
    REANALYZE = "reanalyze"
    PREVIEW = "preview"
    EXPORT = "export"
    PUBLISH_TEXTS = "publish_texts"  # v2: LLM publish texts for the clips of a project


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    # Paused on a recoverable error waiting for the user's decision (retry / continue)
    NEEDS_ATTENTION = "needs_attention"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ClipStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPORTED = "exported"


class ClipOrigin(StrEnum):
    AI = "ai"  # LLM + signals
    SIGNALS = "signals"  # audiovisual heuristics only (no LLM)
    MANUAL = "manual"  # created by the user from timestamps


class ClipSort(StrEnum):
    RELEVANCE = "relevance"  # rank given by the selector
    SCORE = "score"  # overall score
    DURATION = "duration"
    CHRONOLOGICAL = "chronological"
    CREATED = "created"
