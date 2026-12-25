"""Pipeline artifacts: transcript, scenes, audio/visual signals and clip candidates.

All times are seconds relative to the start of the source video.
"""

from __future__ import annotations

from pydantic import Field

from app.schemas.common import ClipOrigin, Model


# --------------------------------------------------------------------------- transcript
class Word(Model):
    start: float
    end: float
    text: str  # includes leading space / punctuation exactly as Whisper produced it
    probability: float | None = None


class Segment(Model):
    id: int
    start: float
    end: float
    text: str
    words: list[Word] = Field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None


class Transcript(Model):
    version: int = 1
    model: str
    language: str | None
    duration: float
    segments: list[Segment] = Field(default_factory=list)

    @property
    def has_speech(self) -> bool:
        return any(s.text.strip() for s in self.segments)

    @property
    def text(self) -> str:
        return " ".join(s.text.strip() for s in self.segments)


# --------------------------------------------------------------------------- scenes / visual
class Scene(Model):
    index: int
    start: float
    end: float


class SceneList(Model):
    version: int = 1
    detector: str = "content"
    threshold: float
    scenes: list[Scene] = Field(default_factory=list)

    @property
    def cut_times(self) -> list[float]:
        return [s.start for s in self.scenes[1:]]


class InterestPoint(Model):
    """Normalized (0-1) center of visual interest in a frame, used by Smart Crop."""

    x: float
    y: float
    weight: float = 1.0  # confidence 0-1


class VisualSample(Model):
    t: float
    motion: float  # 0-1, normalized frame-difference energy
    sharpness: float  # 0-1, normalized Laplacian variance
    brightness: float  # 0-1 mean luma
    colorfulness: float  # 0-1
    faces: int = 0
    face_boxes: list[tuple[float, float, float, float]] = Field(default_factory=list)  # x,y,w,h normalized
    interest: InterestPoint  # combined center of interest
    saliency_spread: float = 0.0  # 0-1, how spread out the salient area is (high → prefer Fit)


class VisualSignals(Model):
    version: int = 1
    sample_rate: float  # samples per second
    width: int  # proxy size used for analysis
    height: int
    static_mask_bbox: list[tuple[float, float, float, float]] = Field(
        default_factory=list
    )  # normalized boxes of persistent static overlays (HUD, logos)
    samples: list[VisualSample] = Field(default_factory=list)


class PersonBox(Model):
    """One person (face identity) visible in a speaker-track frame: normalized face box."""

    person: int
    x: float
    y: float
    w: float
    h: float


class SpeakerTurn(Model):
    """Who speaks when (source time): the diarized voice and, when it could be matched, the face it belongs to."""

    start: float
    end: float
    voice: int
    person: int | None = None


class SpeakerTrack(Model):
    """Active-speaker analysis of one source range (Smart Crop of conversations).

    ``frames[k]`` = people visible at ``start + k / fps``; ``turns`` = diarized voices mapped to those people
    (lip motion vs. voice timing, aggregated over all the turns of a voice)."""

    version: int = 1
    start: float
    end: float
    fps: float
    frames: list[list[PersonBox]] = Field(default_factory=list)
    turns: list[SpeakerTurn] = Field(default_factory=list)

    @property
    def mapped(self) -> bool:
        return any(t.person is not None for t in self.turns)


class SilenceInterval(Model):
    start: float
    end: float


class AudioSignals(Model):
    version: int = 1
    sample_rate: float  # envelope samples per second
    rms_db: list[float] = Field(default_factory=list)  # loudness envelope (dBFS)
    mean_db: float
    peak_db: float
    silences: list[SilenceInterval] = Field(default_factory=list)
    peaks: list[float] = Field(default_factory=list)  # times of salient loudness peaks


class Waveform(Model):
    version: int = 1
    peaks_per_second: int
    peaks: list[float] = Field(default_factory=list)  # 0-1 max abs amplitude per bucket
    duration: float


class KeyframeCaption(Model):
    id: int
    t: float
    path: str
    caption: str


class VisionCaptions(Model):
    version: int = 1
    model: str
    captions: list[KeyframeCaption] = Field(default_factory=list)


# --------------------------------------------------------------------------- candidates / scoring
class ClipScores(Model):
    """Heuristic estimates 0-100. Not virality guarantees."""

    interest: float = Field(ge=0, le=100)
    retention: float = Field(ge=0, le=100)
    visual_quality: float = Field(ge=0, le=100)
    hook: float = Field(ge=0, le=100)
    overall: float = Field(ge=0, le=100)
    instruction_match: float | None = Field(default=None, ge=0, le=100)


class AudienceChapter(Model):
    start: float
    end: float
    title: str


class ReplayBucket(Model):
    start: float
    end: float
    value: float = Field(ge=0, le=1)  # YouTube "Most replayed" intensity (1 = the most replayed moment)


class AudienceSignals(Model):
    """What viewers and the creator say about the video (YouTube chapters + replay heatmap), in WORK time."""

    chapters: list[AudienceChapter] = Field(default_factory=list)
    replay: list[ReplayBucket] = Field(default_factory=list)


class ClipCandidate(Model):
    """Raw moment proposed by the semantic analysis or by audiovisual heuristics."""

    start: float
    end: float
    title: str
    description: str
    rationale: str
    category: str
    interest: float = Field(ge=0, le=100)
    hook: float = Field(ge=0, le=100)
    standalone: float = Field(ge=0, le=100)
    instruction_match: float | None = Field(default=None, ge=0, le=100)
    hook_line: str | None = None  # first sentence that should grab attention
    origin: ClipOrigin = ClipOrigin.AI
    segment_ids: list[int] = Field(default_factory=list)


class ClipProposal(Model):
    """Final, boundary-snapped, scored and de-duplicated proposal ready to persist as a Clip."""

    rank: int
    start: float
    end: float
    title: str
    description: str
    rationale: str
    category: str
    scores: ClipScores
    origin: ClipOrigin
    transcript_excerpt: str = ""
    hashtags: list[str] = Field(default_factory=list)


class AnalysisResult(Model):
    version: int = 1
    llm_model: str | None
    instructions: str
    selection_mode: str  # "ai" | "signals_only"
    candidates: list[ClipCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
