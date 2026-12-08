"""Pipeline stage contract.

A ``Stage`` reads its inputs from ``PipelineContext`` (loading cached artifacts when available), does its work
through the services, stores outputs in the cache and on the context, and reports measured progress.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.cache import ArtifactCache
from app.core.proc import CancelToken, ProgressFn
from app.schemas.analysis import (
    AnalysisResult,
    AudioSignals,
    ClipProposal,
    SceneList,
    Transcript,
    VisionCaptions,
    VisualSignals,
    Waveform,
)
from app.schemas.composition import SourceRangeMap
from app.schemas.media import MediaInfo, RightsAssessment, SourceMetadata
from app.schemas.settings import GenerationSettings


@dataclass
class PipelineContext:
    job_id: str
    project_id: str
    token: CancelToken
    tmp_dir: Path
    settings: GenerationSettings
    instructions: str
    # source
    source_url: str | None = None
    upload_path: Path | None = None
    media_key: str | None = None
    # artifacts filled by stages
    metadata: SourceMetadata | None = None
    rights: RightsAssessment | None = None
    media_path: Path | None = None
    media_info: MediaInfo | None = None
    # v2: work → original time map when only some ranges of the source were imported ([] = whole video)
    source_ranges: list[SourceRangeMap] = field(default_factory=list)
    audio_path: Path | None = None
    audio_signals: AudioSignals | None = None
    waveform: Waveform | None = None
    transcript: Transcript | None = None
    scenes: SceneList | None = None
    visual: VisualSignals | None = None
    vision: VisionCaptions | None = None
    analysis: AnalysisResult | None = None
    proposals: list[ClipProposal] = field(default_factory=list)
    created_clip_ids: list[str] = field(default_factory=list)
    # free-form flags (e.g. {"skip_llm": True} after the user chose "continue without LLM")
    options: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    _progress: ProgressFn | None = None

    @property
    def cache(self) -> ArtifactCache:
        if not self.media_key:
            raise RuntimeError("media_key is not known yet")
        return ArtifactCache(self.media_key)

    def progress(self, fraction: float, message: str = "") -> None:
        if self._progress:
            self._progress(max(0.0, min(1.0, fraction)), message)


class StageSkipped(Exception):
    """Raised by a stage to mark itself as skipped (e.g. no audio stream → no transcription)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Stage(ABC):
    key: str
    label: str

    @abstractmethod
    async def run(self, ctx: PipelineContext) -> None: ...
