"""v2 composition contracts: source ranges, clip segments (cuts), transitions, zooms, text overlays,
brand templates, publish texts and storyboards.

TIME CONVENTIONS (see ARCHITECTURE §16):
- "work time"   : seconds on the imported working media (what every analysis stage and the editor's source player
                  use). When the user selected source ranges, the working media is the concatenation of those
                  ranges; ``SourceRangeMap`` converts work time → original video time for display/attribution.
- "source time" : alias of work time inside a clip context (ClipSegment.start/end are source/work times).
- "output time" : seconds on the rendered clip timeline = concatenation of the clip's segments in order, starting
                  at 0. Reframe keyframes, subtitle cues, overlays and zooms are stored in OUTPUT time. When the
                  segments change, the backend (services/timeline.py) and the frontend (lib/timeline.ts) remap every
                  output-time track through source time with the SAME algorithm (shared fixture
                  backend/tests/fixtures/timeline_cases.json).
Transitions never change durations (they are applied around cut points, without overlap).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import Model, ReframeMethod
from app.schemas.editing import SubtitleStyle


# --------------------------------------------------------------------------- source ranges
class TimeRange(Model):
    start: float = Field(ge=0)
    end: float = Field(gt=0)

    @model_validator(mode="after")
    def _check(self) -> TimeRange:
        if self.end <= self.start:
            raise ValueError("range end must be greater than start")
        return self


class SourceRangeMap(Model):
    """One piece of the working media: work time [work_start, work_start+duration) ↔ original time
    [orig_start, orig_start+duration). Pieces are contiguous in work time and ordered."""

    work_start: float = Field(ge=0)
    orig_start: float = Field(ge=0)
    duration: float = Field(gt=0)


class StoryboardFrame(Model):
    t: float  # original video time (seconds)
    url: str  # backend media URL (/api/media/...)


class Chapter(Model):
    title: str
    start: float
    end: float


class Storyboard(Model):
    duration: float
    frames: list[StoryboardFrame] = Field(default_factory=list)
    chapters: list[Chapter] = Field(default_factory=list)


class StoryboardRequest(Model):
    url: str | None = None
    upload_id: str | None = None
    count: int = Field(default=60, ge=8, le=200)

    @model_validator(mode="after")
    def _one_source(self) -> StoryboardRequest:
        if (self.url is None) == (self.upload_id is None):
            raise ValueError("provide exactly one of url or upload_id")
        return self


# --------------------------------------------------------------------------- clip composition
TransitionType = Literal["none", "fade_black", "flash_white", "zoom_punch", "blur", "glitch"]


class Transition(Model):
    """Effect applied around the cut INTO a segment (no time overlap, durations unchanged)."""

    type: TransitionType = "none"
    duration: float = Field(default=0.3, ge=0.05, le=1.5)


class ClipSegment(Model):
    """A kept piece of the working media, in work/source time. Output = segments concatenated in list order."""

    id: str = Field(min_length=1, max_length=40)
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    transition_in: Transition = Field(default_factory=Transition)  # ignored for the first segment

    @model_validator(mode="after")
    def _check(self) -> ClipSegment:
        if self.end - self.start < 0.2:
            raise ValueError("segment must be at least 0.2 s long")
        return self


class ZoomEvent(Model):
    """Punch-in zoom on the OUTPUT frame between [start, end] (output time), eased in/out."""

    id: str = Field(min_length=1, max_length=40)
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    scale: float = Field(default=1.25, ge=1.0, le=2.5)
    x: float = Field(default=0.5, ge=0, le=1)  # zoom center on the output frame (normalized)
    y: float = Field(default=0.45, ge=0, le=1)
    ease: float = Field(default=0.25, ge=0, le=2)  # seconds to ramp in and out
    origin: Literal["ai", "user"] = "user"

    @model_validator(mode="after")
    def _check(self) -> ZoomEvent:
        if self.end <= self.start:
            raise ValueError("zoom end must be greater than start")
        return self


OverlayPresetId = Literal["hook_bold", "hook_box", "label", "outline", "news", "minimal"]
OverlayAnimation = Literal["none", "pop", "fade", "slide_up", "typewriter"]


class OverlayStyle(Model):
    preset: OverlayPresetId = "hook_bold"
    font_family: str = "Montserrat"
    font_weight: int = Field(default=900, ge=100, le=900)
    font_size: int = Field(default=84, ge=16, le=220)  # px at 1080 px output width
    uppercase: bool = True
    text_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    outline_width: float = Field(default=6.0, ge=0, le=20)
    shadow_depth: float = Field(default=3.0, ge=0, le=20)
    box_color: str | None = None  # background box when set
    box_opacity: float = Field(default=0.85, ge=0, le=1)
    accent_color: str = "#8B5CF6"  # used by presets (e.g. news bar, highlighted words in *asterisks*)
    max_width: float = Field(default=0.86, ge=0.3, le=1.0)  # wrap width as fraction of output width
    align: Literal["left", "center", "right"] = "center"


class TextOverlay(Model):
    """On-screen text (hook, label, call to action) rendered with libass; text supports *word* accents."""

    id: str = Field(min_length=1, max_length=40)
    kind: Literal["hook", "text", "cta"] = "text"
    text: str = Field(min_length=1, max_length=300)
    start: float = Field(ge=0)  # output time
    end: float = Field(gt=0)
    x: float = Field(default=0.5, ge=0, le=1)  # anchor (center) normalized on the output frame
    y: float = Field(default=0.2, ge=0, le=1)
    style: OverlayStyle = Field(default_factory=OverlayStyle)
    animation: OverlayAnimation = "pop"
    origin: Literal["ai", "user", "template"] = "user"

    @model_validator(mode="after")
    def _check(self) -> TextOverlay:
        if self.end <= self.start:
            raise ValueError("overlay end must be greater than start")
        return self


# --------------------------------------------------------------------------- motion graphics (HyperFrames)
MotionStyle = Literal["pop", "clean", "neon"]
HEX_COLOR = r"^#[0-9A-Fa-f]{6}$"


class MotionKeyword(Model):
    """A key word that pops on screen while it is said (output time), with an optional emoji above it."""

    id: str = Field(min_length=1, max_length=40)
    t: float = Field(ge=0)  # output time when it appears
    duration: float = Field(default=1.2, ge=0.4, le=4.0)
    text: str = Field(min_length=1, max_length=28)
    emoji: str | None = Field(default=None, max_length=16)
    origin: Literal["ai", "user"] = "user"


class MotionSpec(Model):
    """Animated layer drawn over the clip (keywords with emojis, retention progress bar, end call to action).

    Rendered by HyperFrames (``motion/template/index.html``) into a transparent video that FFmpeg overlays after
    the captions; the editor plays the same template live. ``enabled=False`` keeps the content but renders nothing.
    """

    enabled: bool = True
    style: MotionStyle = "pop"
    accent: str = Field(default="#FFD60A", pattern=HEX_COLOR)
    keywords: list[MotionKeyword] = Field(default_factory=list, max_length=24)
    progress_bar: bool = True
    cta: str | None = Field(default=None, max_length=48)  # e.g. "Follow for part 2", shown at the end
    cta_duration: float = Field(default=2.5, ge=1.5, le=5.0)

    @property
    def visible(self) -> bool:
        """Something to draw at all."""
        return self.enabled and bool(self.keywords or self.progress_bar or (self.cta or "").strip())


# --------------------------------------------------------------------------- split screen with a filler video
FillerKind = Literal["builtin", "asset", "project"]


class FillerSpec(Model):
    """Split screen: the clip fills one panel and a muted, looping *filler* video the other (gameplay, satisfying
    loops…), the popular "talk on top, gameplay below" format. The clip panel is reframed to its own aspect
    (e.g. 9:8 for half of a 9:16 frame) and subtitles sit on the seam between both panels.

    ``kind``/``ref``: a built-in generated loop (``builtin``/name), an uploaded video (``asset``/asset id) or the
    imported media of another project (``project``/project id, e.g. a gameplay video).
    """

    kind: FillerKind
    ref: str = Field(min_length=1, max_length=80)
    ratio: float = Field(default=0.5, ge=0.3, le=0.75)  # share of the output height used by the clip itself
    position: Literal["bottom", "top"] = "bottom"  # where the filler panel goes
    offset: float = Field(default=0.0, ge=0)  # seconds into the filler where it starts (wraps around its length)


class FillerOption(Model):
    """A filler the user can pick (``GET /api/fillers``)."""

    kind: FillerKind
    ref: str
    label: str
    duration: float | None = None  # seconds (None until a built-in loop has been generated)
    media_url: str  # muted looping preview in the editor


# --------------------------------------------------------------------------- brand templates
WatermarkPosition = Literal["top_left", "top_right", "bottom_left", "bottom_right", "center"]


class Watermark(Model):
    asset_id: str  # uploaded image (PNG/SVG→PNG) stored under data/assets/
    position: WatermarkPosition = "top_right"
    scale: float = Field(default=0.18, ge=0.03, le=0.6)  # width as fraction of output width
    opacity: float = Field(default=0.85, ge=0.05, le=1)
    margin: float = Field(default=0.04, ge=0, le=0.2)  # fraction of output width


class Bumper(Model):
    """Intro/outro: an uploaded video or image (image is shown for ``duration`` seconds)."""

    asset_id: str
    duration: float = Field(default=2.0, ge=0.5, le=10)  # used for images; videos use their own length (capped)


class BrandTemplate(Model):
    name: str = Field(min_length=1, max_length=80)
    subtitle_style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    hook_style: OverlayStyle = Field(default_factory=OverlayStyle)
    hook_animation: OverlayAnimation = "pop"
    hook_duration: float = Field(default=3.0, ge=1, le=10)
    reframe_method: ReframeMethod | None = None  # None → keep generation setting
    default_transition: Transition = Field(default_factory=Transition)
    auto_zoom: bool = True
    watermark: Watermark | None = None
    intro: Bumper | None = None
    outro: Bumper | None = None


class BrandTemplateRead(BrandTemplate):
    id: str
    is_default: bool = False


class AssetRead(Model):
    id: str
    filename: str
    kind: Literal["image", "video"]
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    url: str


# --------------------------------------------------------------------------- publish texts
class PlatformText(Model):
    title: str = ""  # YouTube only (≤ 100 chars); empty for TikTok/Instagram
    caption: str = ""  # description / caption body
    hashtags: list[str] = Field(default_factory=list)


class PublishTexts(Model):
    language: str | None = None
    youtube: PlatformText = Field(default_factory=PlatformText)
    tiktok: PlatformText = Field(default_factory=PlatformText)
    instagram: PlatformText = Field(default_factory=PlatformText)
    generated: bool = False  # produced by the LLM (False → user typed / empty)
    edited: bool = False


class PublishTextsRequest(Model):
    language: str | None = None  # None → subtitle/transcript language
    extra_instructions: str = Field(default="", max_length=1000)
