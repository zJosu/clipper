"""Reframing, subtitle styling and render specifications (shared by preview and export)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import AspectRatio, Model, ReframeMethod, Resolution


# --------------------------------------------------------------------------- reframing
class CropKeyframe(Model):
    """Center of the crop window at clip-relative time ``t`` (seconds), normalized 0-1 in source coords."""

    t: float = Field(ge=0)
    x: float = Field(ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)


class SplitRegion(Model):
    """A source region (normalized x, y, w, h) placed in a split layout panel."""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def _inside_frame(self) -> SplitRegion:
        # the region must lie inside the source frame (small tolerance for client-side rounding)
        if self.x + self.w > 1 + 1e-3 or self.y + self.h > 1 + 1e-3:
            raise ValueError("Split region must lie inside the frame (x + w <= 1 and y + h <= 1)")
        if min(self.w, 1 - self.x) < 0.01 or min(self.h, 1 - self.y) < 0.01:
            raise ValueError("Split region is too small (at least 1% of the frame in each direction)")
        return self


class ReframePlan(Model):
    method: ReframeMethod = ReframeMethod.SMART
    # CENTER / SMART / MANUAL: crop window centers over time (one keyframe = static)
    keyframes: list[CropKeyframe] = Field(default_factory=list)
    # Zoom >= 1 shrinks the crop window (tighter framing). 1 = largest window with target aspect.
    zoom: float = Field(default=1.0, ge=1.0, le=3.0)
    # FIT
    background_blur: int = Field(default=40, ge=0, le=100)
    # SPLIT: top panel / bottom panel source regions and the top panel height ratio
    split_top: SplitRegion | None = None
    split_bottom: SplitRegion | None = None
    split_ratio: float = Field(default=0.5, ge=0.2, le=0.8)
    # Diagnostic info produced by the smart reframer (e.g. "faces", "motion", "saliency")
    source: str | None = None


# --------------------------------------------------------------------------- subtitles
SubtitlePresetId = Literal["bold_pop", "clean", "karaoke_violet", "boxed", "minimal"]


class SubtitleStyle(Model):
    preset: SubtitlePresetId = "bold_pop"
    font_family: str = "Montserrat"
    font_weight: int = Field(default=800, ge=100, le=900)
    font_size: int = Field(default=72, ge=16, le=200)  # px at 1080 px output width
    uppercase: bool = True
    text_color: str = "#FFFFFF"  # #RRGGBB
    highlight_color: str = "#FACC15"
    highlight_mode: Literal["none", "color", "box"] = "color"
    outline_color: str = "#000000"
    outline_width: float = Field(default=6.0, ge=0, le=20)
    shadow_color: str = "#000000"
    shadow_depth: float = Field(default=2.0, ge=0, le=20)
    box_color: str | None = None  # background box (#RRGGBB) when set
    box_opacity: float = Field(default=0.6, ge=0, le=1)
    position_y: float = Field(default=0.70, ge=0.05, le=0.95)  # vertical center as fraction of height
    max_words_per_cue: int = Field(default=3, ge=1, le=12)
    max_chars_per_line: int = Field(default=22, ge=8, le=60)


class SubtitleWord(Model):
    start: float  # clip-relative seconds
    end: float
    text: str


class SubtitleCue(Model):
    id: int
    start: float  # clip-relative seconds
    end: float
    text: str
    words: list[SubtitleWord] = Field(default_factory=list)  # empty → no per-word highlight

    @model_validator(mode="after")
    def _check(self) -> SubtitleCue:
        if self.end <= self.start:
            raise ValueError("cue end must be greater than start")
        return self


class SubtitleTrack(Model):
    language: str | None = None
    translated_from: str | None = None
    edited: bool = False  # true once the user edits cues manually (stop regenerating from transcript)
    cues: list[SubtitleCue] = Field(default_factory=list)


# --------------------------------------------------------------------------- render
class ExportSettings(Model):
    aspect_ratio: AspectRatio = AspectRatio.VERTICAL
    resolution: Resolution = Resolution.P1080
    fps: float | None = None  # None → keep source fps (capped at 60)
    burn_subtitles: bool = True
    normalize_audio: bool = True
    remove_silences: bool = False
    min_silence_s: float = Field(default=0.6, ge=0.2, le=5)
    video_bitrate_mbps: float | None = None  # None → quality based
    export_srt: bool = True
    export_ass: bool = True
    include_attribution: bool = True


class RenderSegment(Model):
    start: float  # work/source time
    end: float
    transition_in: str = "none"  # TransitionType (see schemas/composition.py)
    transition_duration: float = 0.3


class RenderZoom(Model):
    start: float  # output time
    end: float
    scale: float
    x: float = 0.5
    y: float = 0.45
    ease: float = 0.25


class RenderSpec(Model):
    """Everything needed to build one FFmpeg command for a clip (preview or export)."""

    source_path: str
    source_width: int
    source_height: int
    source_fps: float
    source_has_audio: bool
    start: float
    end: float
    output_path: str
    out_width: int
    out_height: int
    fps: float
    reframe: ReframePlan
    ass_path: str | None = None  # burned when set
    fonts_dir: str | None = None
    volume: float = 1.0
    normalize_audio: bool = True
    keep_segments: list[tuple[float, float]] | None = None  # LEGACY clip-relative ranges kept (silence removal)
    # v2 composition — when ``segments`` is set it replaces start/end/keep_segments: the output is the segments
    # (work/source time) concatenated in order; zooms/overlay ASS/keyframes are in output time.
    segments: list[RenderSegment] | None = None
    zooms: list[RenderZoom] = Field(default_factory=list)
    watermark_path: str | None = None
    watermark_position: str = "top_right"
    watermark_scale: float = 0.18
    watermark_opacity: float = 0.85
    watermark_margin: float = 0.04
    intro_path: str | None = None  # image or video bumper, scaled/padded to the output size
    intro_duration: float | None = None
    outro_path: str | None = None
    outro_duration: float | None = None
    # Split screen (``FillerSpec``): the clip is reframed into a panel of ``filler_ratio`` × height and a muted
    # filler video, looped from ``filler_offset``, fills the rest (``filler_position``: "bottom" or "top").
    filler_path: str | None = None
    filler_ratio: float = Field(default=0.5, ge=0.3, le=0.75)
    filler_position: Literal["bottom", "top"] = "bottom"
    filler_offset: float = Field(default=0.0, ge=0)
    # Motion graphics: transparent video (HyperFrames render of ``MotionSpec``, output size and fps, starting at
    # output time 0) overlaid after the captions and before the watermark.
    motion_path: str | None = None
    preview: bool = False  # lower quality / faster encoder settings
    encoder: Literal["h264_videotoolbox", "libx264"] = "h264_videotoolbox"
    video_bitrate_mbps: float | None = None
