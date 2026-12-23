"""Per-project generation settings and app-wide defaults."""

from __future__ import annotations

import itertools
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import AspectRatio, Model, ReframeMethod, Resolution
from app.schemas.composition import FillerSpec, TimeRange
from app.schemas.editing import SubtitleStyle


class GenerationSettings(Model):
    clip_count: Literal["auto"] | int = "auto"  # "auto" or 1..30
    min_duration: float = Field(default=20.0, ge=5, le=180)
    max_duration: float = Field(default=60.0, ge=8, le=300)
    aspect_ratio: AspectRatio = AspectRatio.VERTICAL
    resolution: Resolution = Resolution.P1080
    source_language: str | None = None  # None → auto-detect
    subtitle_language: str | None = None  # None → same as source
    subtitles_enabled: bool = True
    remove_silences: bool = False
    reframe_method: ReframeMethod = ReframeMethod.SMART
    content_types: list[str] = Field(default_factory=list)  # e.g. ["news", "curiosities"]
    min_score: float = Field(default=40.0, ge=0, le=100)
    subtitle_style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    # v2 — optional parts of the source to process (original video time). Empty → whole video.
    ranges: list[TimeRange] = Field(default_factory=list, max_length=20)
    auto_hook: bool = True  # AI hook text overlay at the start of each clip (editable/removable)
    auto_zoom: bool = True  # AI punch-in zoom suggestions (editable/removable)
    template_id: str | None = None  # brand template applied to new clips
    filler: FillerSpec | None = None  # split screen with a filler video for every new clip (None = full frame)
    auto_motion: bool = True  # AI motion graphics (keywords + emojis, progress bar, end call to action)

    @model_validator(mode="after")
    def _check(self) -> GenerationSettings:
        if self.max_duration <= self.min_duration:
            raise ValueError("max_duration must be greater than min_duration")
        if isinstance(self.clip_count, int) and not 1 <= self.clip_count <= 30:
            raise ValueError("clip_count must be 'auto' or between 1 and 30")
        ordered = sorted(self.ranges, key=lambda r: r.start)
        for a, b in itertools.pairwise(ordered):
            if b.start < a.end:
                raise ValueError("source ranges must not overlap")
        return self


CONTENT_TYPES: list[tuple[str, str]] = [
    ("news", "News & announcements"),
    ("reveals", "Reveals & discoveries"),
    ("curiosities", "Curiosities & easter eggs"),
    ("surprising", "Surprising moments"),
    ("explanations", "Explanations & analysis"),
    ("controversial", "Controversial takes"),
    ("qa", "Questions & answers"),
    ("comparisons", "Comparisons"),
    ("theories", "Theories & speculation"),
    ("emotional", "High emotion"),
    ("visual", "Visually spectacular"),
    ("gameplay", "Gameplay highlights"),
]


class AppSettings(Model):
    """Persisted user defaults (editable from the Settings screen)."""

    default_generation: GenerationSettings = Field(default_factory=GenerationSettings)
    llm_provider: Literal["ollama", "openai"] | None = None  # None → env (CLIPPER_LLM_PROVIDER, default ollama)
    llm_model: str | None = None  # Ollama model; overrides env when set
    vision_model: str | None = None
    openai_llm_model: str | None = None  # OpenAI models (used when llm_provider == "openai")
    openai_vision_model: str | None = None
    vision_enabled: bool = True
    whisper_model: str | None = None
    prefer_hw_encoder: bool = True
    auto_resume: bool = True
    logo_variant: str = "a"  # v2: chosen Clipper logo variant (frontend renders it)
    default_template_id: str | None = None
