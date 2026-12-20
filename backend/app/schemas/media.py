"""Source metadata, probed media info and rights / attribution records."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.schemas.common import LicenseKind, Model, RightsBasis, SourceType


class SourceMetadata(Model):
    """What we know about a source before (or without) downloading it."""

    source_type: SourceType
    url: str | None = None
    video_id: str | None = None
    extractor: str | None = None  # e.g. "youtube"
    title: str
    author: str | None = None  # uploader / channel name
    author_url: str | None = None
    duration: float | None = None  # seconds
    thumbnail_url: str | None = None
    description: str | None = None
    upload_date: str | None = None  # YYYYMMDD
    view_count: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    license: str | None = None  # raw license string as reported by the platform
    is_live: bool = False
    availability: str | None = None  # public / unlisted / private / needs_auth ...
    filesize_approx: int | None = None  # bytes, best format
    language: str | None = None
    chapters: list[dict[str, float | str]] = Field(default_factory=list)
    # YouTube "Most replayed" heatmap on the original timeline: [{start, end, value 0-1}] (~100 buckets)
    heatmap: list[dict[str, float]] = Field(default_factory=list)


class MediaStream(Model):
    index: int
    codec_type: str
    codec_name: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    duration: float | None = None
    bit_rate: int | None = None


class MediaInfo(Model):
    """ffprobe result for an imported file."""

    path: str
    duration: float
    size_bytes: int
    format_name: str
    width: int
    height: int
    fps: float
    video_codec: str | None = None
    has_audio: bool
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    rotation: int = 0
    streams: list[MediaStream] = Field(default_factory=list)
    # descriptive container tags (lower-case keys: title, artist, author, copyright, license…), used to propose
    # the attribution of local files
    tags: dict[str, str] = Field(default_factory=dict)


class RightsAssessment(Model):
    """Automatic assessment of reuse requirements. Never a legal guarantee."""

    license_kind: LicenseKind
    license_label: str  # human readable, e.g. "Creative Commons Attribution (CC BY)"
    license_url: str | None = None
    reuse_allowed_by_license: bool  # true only for CC BY / public domain declarations
    requires_user_confirmation: bool = True  # always true: we never assume rights
    download_permitted: bool  # false for DRM/private/live/login-required sources
    blocking_reason: str | None = None  # set when download is not permitted at all
    warnings: list[str] = Field(default_factory=list)
    checked_at: datetime
    # License the uploader *claims* in the description when the platform reports none (unverified hint).
    claimed_license: LicenseKind | None = None


class RightsConfirmation(Model):
    """The user's declaration of authorization, stored with the project."""

    confirmed: bool
    basis: RightsBasis
    note: str = Field(default="", max_length=2000)


class Attribution(Model):
    title: str
    author: str | None = None
    source_url: str | None = None
    license_label: str
    text: str  # ready-to-paste attribution line(s)
