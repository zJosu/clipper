"""FFmpeg render command builder shared by previews and exports (ARCHITECTURE §9, §16).

v2 graph (``RenderSpec.segments`` set; all times after the concat are OUTPUT time):
  per segment: input seek (nearby ordered segments share one input) → ``trim`` on the output frame grid (cut i at
  frame round(o_i·fps), so cuts never drift) + audio with an exact sample count and 10 ms micro-fades at every cut
  (half the transition for ``fade_black``) → ``concat`` → reframe (keyframes in output time) → zooms (§16.3,
  ``perspective`` with sub-pixel sampling) → transitions around the cuts (§16.4) → one ASS file (subtitles +
  text overlays) → motion graphics layer (transparent HyperFrames render) → watermark → intro/outro bumpers
  (scaled/padded to the output size, silent audio when missing) ``concat`` → loudness normalization (clip) → H.264 + AAC.

Legacy graph (no segments): ``-ss`` + ``-t`` (frame accurate) → reframe on the original clip timeline → optional
silence removal (``keep_segments``) → the same post-processing (zooms, ASS, watermark, bumpers).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, FFmpegError
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.analysis import SilenceInterval
from app.schemas.common import AspectRatio, Resolution
from app.schemas.composition import Bumper, ClipSegment, Watermark, ZoomEvent
from app.schemas.editing import RenderSegment, RenderSpec, RenderZoom
from app.services import timeline
from app.services.reframing import build_video_filter
from app.services.zoom import build_zoom_filter

log = logging.getLogger(__name__)

RENDER_VERSION = 2
SILENCE_PAD_S = 0.12  # speech kept on each side of a removed silence
MIN_KEEP_S = 0.15  # kept fragments shorter than this are dropped
DURATION_TOLERANCE_S = 0.35
AUDIO_RATE = 48000
MICRO_FADE_S = 0.01  # audio fade at every cut (no clicks)
TRIM_MARGIN_S = 0.1  # extra source read after each segment (exact length is set on the frame/sample grid)
INPUT_MARGIN_S = 0.5
GROUP_MAX_GAP_S = 10.0  # ordered segments closer than this share one input (one seek, one decoder)
GROUP_MAX_SPAN_S = 600.0
TRANSITIONS = ("fade_black", "flash_white", "zoom_punch", "blur", "glitch")
BLUR_MAX_SIGMA = 18.0  # px at 1080 px width, at the cut
BLUR_STEPS = 10
GLITCH_CHROMA_PX = 10.0  # chroma shift at 1080 px width
GLITCH_JITTER_PX = 28.0  # max horizontal jitter at 1080 px width
BUMPER_MAX_S = 10.0
DEFAULT_IMAGE_BUMPER_S = 2.0
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
WATERMARK_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right", "center")


# --------------------------------------------------------------------------- sizes
def _even(v: float) -> int:
    return max(2, 2 * round(v / 2))


def output_size(aspect: AspectRatio, resolution: Resolution) -> tuple[int, int]:
    """Output frame: the short side equals the resolution (9:16 + 1080p → 1080×1920)."""
    aw, ah = aspect.ratio
    short = resolution.short_side
    if aw <= ah:
        return short, _even(short * ah / aw)
    return _even(short * aw / ah), short


def filler_panels(out_h: int, ratio: float) -> tuple[int, int]:
    """(clip panel height, filler panel height) of a split-screen frame; both even and summing to ``out_h``."""
    main = min(max(_even(out_h * ratio), 2), out_h - 2)
    return main, out_h - main


def seam_y(position: str, ratio: float) -> float:
    """Vertical position (fraction of the height) of the seam between the clip and the filler panel."""
    return ratio if position == "bottom" else 1.0 - ratio


def preview_size(aspect: AspectRatio) -> tuple[int, int]:
    """Preview frame with a short side of ~540 px and the EXACT aspect (both sides even): 9:16 → 540×960,
    1:1 → 540×540, 4:5 → 544×680, 16:9 → 960×540."""
    aw, ah = aspect.ratio
    lo, hi = min(aw, ah), max(aw, ah)
    short = 540
    while (short * hi) % lo != 0 or (short * hi // lo) % 2 != 0 or short % 2 != 0:
        short += 2
    long_ = short * hi // lo
    return (short, long_) if aw <= ah else (long_, short)


# --------------------------------------------------------------------------- FFmpeg capabilities (cached probes)
@lru_cache(maxsize=1)
def _ffmpeg_listing(kind: str) -> str:
    proc = run_command([get_settings().ffmpeg_bin, "-hide_banner", f"-{kind}"], timeout=30)
    return proc.stdout if proc.returncode == 0 else ""


def ffmpeg_has_filter(name: str) -> bool:
    try:
        listing = _ffmpeg_listing("filters")
    except FileNotFoundError:
        return False
    return any(line.split()[1:2] == [name] for line in listing.splitlines() if line.strip())


def ffmpeg_has_encoder(name: str) -> bool:
    try:
        listing = _ffmpeg_listing("encoders")
    except FileNotFoundError:
        return False
    return any(line.split()[1:2] == [name] for line in listing.splitlines() if line.strip())


def has_libass() -> bool:
    return ffmpeg_has_filter("subtitles")


@lru_cache(maxsize=4)
def encoder_works(encoder: str) -> bool:
    """Encode a few synthetic frames to check the encoder really works (VideoToolbox can be listed but fail)."""
    if not ffmpeg_has_encoder(encoder):
        return False
    cmd = [get_settings().ffmpeg_bin, "-hide_banner", "-nostdin", "-loglevel", "error",
           "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=0.3",
           "-c:v", encoder, "-pix_fmt", "yuv420p", "-f", "null", "-"]
    try:
        proc = run_command(cmd, timeout=30)
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    ok = proc.returncode == 0
    log.info("encoder probe", extra=ctx(encoder=encoder, ok=ok, stderr=proc.stderr[-300:]))
    return ok


def choose_encoder(prefer_hw: bool = True) -> str:
    if prefer_hw and encoder_works("h264_videotoolbox"):
        return "h264_videotoolbox"
    if encoder_works("libx264"):
        return "libx264"
    if encoder_works("h264_videotoolbox"):
        return "h264_videotoolbox"
    raise AppError(ErrorCode.FFMPEG_MISSING, "No working H.264 encoder (h264_videotoolbox / libx264) in FFmpeg")


# --------------------------------------------------------------------------- silence removal
def keep_segments_from_silences(
    silences: Sequence[SilenceInterval], start: float, end: float, min_silence_s: float
) -> list[tuple[float, float]] | None:
    """Clip-relative ranges to keep after cutting silences ≥ ``min_silence_s`` (padded so speech is not
    clipped). ``None`` when nothing would be removed."""
    dur = end - start
    if dur <= 0:
        return None
    cuts: list[tuple[float, float]] = []
    for s in sorted(silences, key=lambda s: s.start):
        a, b = max(s.start, start) - start, min(s.end, end) - start
        if b - a < min_silence_s:
            continue
        # keep a little air around speech, but never pad at the clip edges
        a2 = a + SILENCE_PAD_S if a > 1e-6 else 0.0
        b2 = b - SILENCE_PAD_S if b < dur - 1e-6 else dur
        if b2 - a2 > 0.05:
            cuts.append((a2, b2))
    if not cuts:
        return None
    keep: list[tuple[float, float]] = []
    t = 0.0
    for a, b in cuts:
        if a - t >= MIN_KEEP_S:
            keep.append((round(t, 3), round(a, 3)))
        t = max(t, b)
    if dur - t >= MIN_KEEP_S:
        keep.append((round(t, 3), round(dur, 3)))
    if not keep or sum(b - a for a, b in keep) < 0.5:
        return None  # (almost) all silent: removing would leave nothing meaningful
    return keep


# --------------------------------------------------------------------------- render plan (durations, frame grid)
@dataclass(frozen=True)
class BumperInfo:
    path: str
    is_image: bool
    duration: float  # seconds actually used (image: requested; video: own length, capped)
    has_audio: bool
    frames: int  # frames at the output fps
    samples: int  # audio samples at 48 kHz


@dataclass(frozen=True)
class PlannedSegment:
    index: int
    src_start: float  # work/source time
    src_end: float
    out_start: float  # exact output offset (§16.2)
    frame_start: int  # first output frame (frame grid of the output fps)
    frames: int  # number of output frames of this segment
    sample_start: int
    samples: int
    transition: str  # transition INTO this segment ("none" for the first one)
    transition_duration: float  # effective duration (clamped to the neighbouring segments)
    group: int  # FFmpeg input (group of nearby, ordered segments read with one seek)


@dataclass(frozen=True)
class RenderPlan:
    mode: Literal["legacy", "segments"]
    fps: float
    main_duration: float  # seconds of the clip itself (frame-aligned in "segments" mode)
    segments: list[PlannedSegment] = field(default_factory=list)
    groups: list[tuple[float, float]] = field(default_factory=list)  # (source start, read length) per input
    intro: BumperInfo | None = None
    outro: BumperInfo | None = None

    @property
    def intro_duration(self) -> float:
        return self.intro.frames / self.fps if self.intro else 0.0

    @property
    def outro_duration(self) -> float:
        return self.outro.frames / self.fps if self.outro else 0.0

    @property
    def total_duration(self) -> float:
        return self.intro_duration + self.main_duration + self.outro_duration

    def cut_time(self, seg: PlannedSegment) -> float:
        return seg.frame_start / self.fps


def _jround(v: float) -> int:
    return math.floor(v + 0.5)


def _out_fps(spec: RenderSpec) -> float:
    return min(max(spec.fps, 1.0), 60.0)


def is_image_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


@lru_cache(maxsize=64)
def _probe_media_cached(path: str, mtime_ns: int, size: int) -> tuple[bool, float, bool]:
    """(is_image, duration, has_audio) of a bumper file (cached by path + mtime + size)."""
    s = get_settings()
    proc = run_command([s.ffprobe_bin, "-v", "error", "-show_entries",
                        "stream=codec_type:format=duration,format_name", "-of", "json", path], timeout=60)
    if proc.returncode != 0:
        raise AppError(ErrorCode.INVALID_MEDIA, f"Cannot read bumper file {Path(path).name}: {proc.stderr[-200:]}")
    data = json.loads(proc.stdout or "{}")
    fmt = data.get("format", {})
    streams: list[dict[str, Any]] = data.get("streams", [])
    if not any(st.get("codec_type") == "video" for st in streams):
        raise AppError(ErrorCode.INVALID_MEDIA, f"Bumper file {Path(path).name} has no image/video stream")
    name = str(fmt.get("format_name") or "")
    is_image = name.startswith("image2") or name.endswith("_pipe")
    duration = float(fmt.get("duration") or 0.0)
    return is_image, duration, any(st.get("codec_type") == "audio" for st in streams)


def probe_bumper(path: str) -> tuple[bool, float, bool]:
    p = Path(path)
    if not p.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Bumper file not found: {path}")
    if is_image_file(p):
        return True, 0.0, False
    st = p.stat()
    return _probe_media_cached(str(p), st.st_mtime_ns, st.st_size)


def _bumper(path: str | None, duration: float | None, fps: float) -> BumperInfo | None:
    if not path:
        return None
    is_image, own, has_audio = probe_bumper(path)
    if is_image:
        dur = duration if duration and duration > 0 else DEFAULT_IMAGE_BUMPER_S
    else:
        cap = duration if duration and duration > 0 else BUMPER_MAX_S
        dur = min(own if own > 0 else cap, cap, BUMPER_MAX_S)
    dur = min(max(dur, 1 / fps), BUMPER_MAX_S)
    frames = max(1, _jround(dur * fps))
    return BumperInfo(path=path, is_image=is_image, duration=dur, has_audio=has_audio and not is_image,
                      frames=frames, samples=_jround(frames / fps * AUDIO_RATE))


def _group_segments(segs: list[tuple[float, float]]) -> list[int]:
    """Input group of each segment: consecutive segments read in increasing, non-overlapping source order with
    small gaps share one input (one seek + one decoder), anything else opens a new input."""
    groups: list[int] = []
    g = -1
    prev_end = -1.0
    first_start = 0.0
    for a, b in segs:
        if g >= 0 and a >= prev_end and a - prev_end <= GROUP_MAX_GAP_S and b - first_start <= GROUP_MAX_SPAN_S:
            groups.append(g)
        else:
            g += 1
            groups.append(g)
            first_start = a
        prev_end = b
    return groups


def plan_render(spec: RenderSpec) -> RenderPlan:
    """Durations and the output frame grid of a render (pure except for probing video bumpers)."""
    fps = _out_fps(spec)
    intro = _bumper(spec.intro_path, spec.intro_duration, fps)
    outro = _bumper(spec.outro_path, spec.outro_duration, fps)
    if not spec.segments:
        main = sum(b - a for a, b in spec.keep_segments) if spec.keep_segments else spec.end - spec.start
        return RenderPlan(mode="legacy", fps=fps, main_duration=main, intro=intro, outro=outro)
    bounds = [(s.start, s.end) for s in spec.segments]
    offs = timeline.offsets(bounds)
    total = timeline.total_duration(bounds)
    frame_marks = [_jround(o * fps) for o in offs] + [_jround(total * fps)]
    sample_marks = [_jround(f / fps * AUDIO_RATE) for f in frame_marks]
    group_of = _group_segments(bounds)
    planned: list[PlannedSegment] = []
    lens = [(frame_marks[i + 1] - frame_marks[i]) / fps for i in range(len(bounds))]
    for i, seg in enumerate(spec.segments):
        tr = seg.transition_in if i > 0 and seg.transition_in in TRANSITIONS else "none"
        d = min(seg.transition_duration, lens[i - 1], lens[i]) if tr != "none" else 0.0
        if tr != "none" and d < 1.5 / fps:
            tr, d = "none", 0.0
        planned.append(PlannedSegment(
            index=i, src_start=seg.start, src_end=seg.end, out_start=offs[i], frame_start=frame_marks[i],
            frames=frame_marks[i + 1] - frame_marks[i], sample_start=sample_marks[i],
            samples=sample_marks[i + 1] - sample_marks[i], transition=tr, transition_duration=d,
            group=group_of[i],
        ))
    groups: list[tuple[float, float]] = []
    for g in range(max(group_of) + 1):
        members = [p for p in planned if p.group == g]
        start = members[0].src_start
        end = max(p.src_start + p.frames / fps for p in members)
        groups.append((start, end - start + INPUT_MARGIN_S))
    return RenderPlan(mode="segments", fps=fps, main_duration=frame_marks[-1] / fps, segments=planned,
                      groups=groups, intro=intro, outro=outro)


def output_duration(spec: RenderSpec) -> float:
    """Duration of the rendered file: intro + clip (segments concatenated) + outro."""
    return plan_render(spec).total_duration


# --------------------------------------------------------------------------- command
def escape_filter_value(value: str) -> str:
    """Escape a string used as a filter option value inside a filtergraph (two escaping levels:
    the option parser then the graph parser)."""
    level1 = value.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    out = []
    for ch in level1:
        if ch in "\\'[],;":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _bitrate_mbps(spec: RenderSpec) -> float:
    if spec.video_bitrate_mbps:
        return spec.video_bitrate_mbps
    if spec.preview:
        return 2.5
    short = min(spec.out_width, spec.out_height)
    base = 6.0 if short <= 720 else 10.0 if short <= 1080 else 35.0
    area_ratio = (spec.out_width * spec.out_height) / (short * short * 16 / 9)
    return round(base * max(0.6, min(1.0, area_ratio)), 2)


def _validate(spec: RenderSpec) -> None:
    if spec.segments:
        for s in spec.segments:
            if s.start < 0 or s.end - s.start < 0.05:
                raise AppError(ErrorCode.VALIDATION, f"Invalid segment {s.start}–{s.end}")
    elif spec.end - spec.start <= 0.05:
        raise AppError(ErrorCode.VALIDATION, f"Clip range too short: {spec.start}–{spec.end}")
    if spec.keep_segments and not spec.segments:
        for a, b in spec.keep_segments:
            if b <= a or a < -1e-6 or b > spec.end - spec.start + 1e-3:
                raise AppError(ErrorCode.VALIDATION, f"Invalid keep segment {a}–{b}")
    for z in spec.zooms:
        if z.end <= z.start or z.scale < 1:
            raise AppError(ErrorCode.VALIDATION, f"Invalid zoom {z.start}–{z.end} ×{z.scale}")
    if spec.watermark_path and not Path(spec.watermark_path).is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Watermark image not found: {spec.watermark_path}")
    if spec.motion_path and not Path(spec.motion_path).is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Motion graphics layer not found: {spec.motion_path}")
    if spec.watermark_position not in WATERMARK_POSITIONS:
        raise AppError(ErrorCode.VALIDATION, f"Invalid watermark position '{spec.watermark_position}'")
    for p in (spec.intro_path, spec.outro_path):
        if p and not Path(p).is_file():
            raise AppError(ErrorCode.NOT_FOUND, f"Bumper file not found: {p}")
    if spec.ass_path:
        if not Path(spec.ass_path).is_file():
            raise AppError(ErrorCode.NOT_FOUND, f"Subtitle file not found: {spec.ass_path}")
        if not has_libass():
            raise AppError(ErrorCode.FFMPEG_MISSING,
                           "This FFmpeg build has no libass ('subtitles' filter): cannot burn subtitles. "
                           "Install ffmpeg-full or disable burned subtitles.")


def _n(v: float) -> str:
    s = f"{float(v):.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


class _Chain:
    """Accumulates simple filters on one stream label and flushes them as one filtergraph statement."""

    def __init__(self, parts: list[str], label: str, prefix: str) -> None:
        self.parts, self.label, self.prefix = parts, label, prefix
        self.pending: list[str] = []
        self._n = 0

    def add(self, f: str) -> None:
        self.pending.append(f)

    def new_label(self) -> str:
        self._n += 1
        return f"[{self.prefix}{self._n}]"

    def flush(self, out: str | None = None) -> str:
        if self.pending or out is not None:
            target = out or self.new_label()
            self.parts.append(f"{self.label}{','.join(self.pending) if self.pending else 'null'}{target}")
            self.pending, self.label = [], target
        return self.label


def _transition_filters(plan: RenderPlan, width: int) -> tuple[list[str], list[tuple[float, float, float]]]:
    """(simple video filters, glitch windows (a, b, jitter px)) for the cuts of a segments render."""
    k = width / 1080
    filters: list[str] = []
    glitches: list[tuple[float, float, float]] = []
    for seg in plan.segments:
        if seg.transition in ("none", "zoom_punch"):
            continue
        c = plan.cut_time(seg)
        h = seg.transition_duration / 2
        a, b = max(0.0, c - h), c + h
        if seg.transition == "fade_black":
            filters.append(f"fade=t=out:st={_n(a)}:d={_n(c - a)}:enable='between(t,{_n(a)},{_n(c)})'")
            filters.append(f"fade=t=in:st={_n(c)}:d={_n(h)}:enable='between(t,{_n(c)},{_n(b)})'")
        elif seg.transition == "flash_white":
            # linear blend towards white with a triangular alpha A (peak at the cut), in YUV:
            # v' = (1-A)·(v-0.5) + 0.5 + A/2 = (1-A)·v + A; chroma → neutral. (``fade`` with a non-black colour
            # would force an RGB round trip of the whole stream.)
            alpha = f"max(0,1-abs(t-{_n(c)})/{_n(h)})"
            filters.append(f"eq=contrast='1-{alpha}':brightness='{alpha}/2':saturation='1-{alpha}':eval=frame"
                           f":enable='between(t,{_n(a)},{_n(b)})'")
        elif seg.transition == "blur":
            frames = max(2, _jround((b - a) * plan.fps))
            steps = min(BLUR_STEPS, frames + frames % 2)
            for j in range(steps):
                sa = a + (b - a) * j / steps
                sb = a + (b - a) * (j + 1) / steps
                mid = (sa + sb) / 2
                sigma = BLUR_MAX_SIGMA * k * max(0.0, 1 - abs(mid - c) / h) if h > 0 else 0.0
                if sigma >= 0.3:
                    filters.append(f"gblur=sigma={_n(round(sigma, 2))}:steps=2:enable='gte(t,{_n(sa)})*lt(t,{_n(sb)})'")
        elif seg.transition == "glitch":
            shift = max(1, _jround(GLITCH_CHROMA_PX * k))
            filters.append(f"chromashift=cbh={shift}:crh={-shift}:cbv={-(shift // 2)}:crv={shift // 2}"
                           f":enable='between(t,{_n(a)},{_n(b)})'")
            glitches.append((a, b, GLITCH_JITTER_PX * k))
    return filters, glitches


def _segment_inputs(spec: RenderSpec, plan: RenderPlan) -> list[str]:
    args: list[str] = []
    for start, length in plan.groups:
        args += ["-ss", _n(start), "-t", _n(length), "-i", spec.source_path]
    return args


def _segments_main(spec: RenderSpec, plan: RenderPlan, parts: list[str]) -> tuple[str, str]:
    """Video/audio labels of the concatenated segments (before reframing): per segment trim on the output frame
    grid + exact sample counts + audio micro-fades at every cut."""
    fps = plan.fps
    fr = _n(fps)
    has_bumper_before = plan.intro is not None
    has_bumper_after = plan.outro is not None
    n = len(plan.segments)
    by_group: dict[int, list[PlannedSegment]] = {}
    for seg in plan.segments:
        by_group.setdefault(seg.group, []).append(seg)
    v_src: dict[int, str] = {}
    a_src: dict[int, str] = {}
    for g, members in by_group.items():
        if len(members) == 1:
            v_src[members[0].index] = f"[{g}:v]"
            if spec.source_has_audio:
                parts.append(f"[{g}:a]aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo"
                             f"[ga{g}]")
                a_src[members[0].index] = f"[ga{g}]"
            continue
        vl = "".join(f"[gv{g}_{m.index}]" for m in members)
        parts.append(f"[{g}:v]split={len(members)}{vl}")
        for m in members:
            v_src[m.index] = f"[gv{g}_{m.index}]"
        if spec.source_has_audio:
            al = "".join(f"[ga{g}_{m.index}]" for m in members)
            parts.append(f"[{g}:a]aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo,"
                         f"asplit={len(members)}{al}")
            for m in members:
                a_src[m.index] = f"[ga{g}_{m.index}]"
    group_start = {g: plan.groups[g][0] for g in by_group}
    cat: list[str] = []
    for seg in plan.segments:
        i = seg.index
        rel = seg.src_start - group_start[seg.group]
        length = seg.frames / fps
        parts.append(
            f"{v_src[i]}trim=start={_n(rel)}:end={_n(rel + length + TRIM_MARGIN_S)},setpts=PTS-{_n(rel)}/TB,"
            f"fps={fr}:start_time=0,tpad=stop_mode=clone:stop_duration={_n(TRIM_MARGIN_S + 1 / fps)},"
            f"trim=end_frame={seg.frames},setpts=PTS-STARTPTS[sv{i}]"
        )
        # audio: exact sample count + fades at the cuts (fade_black dips over half the transition)
        fade_in = 0
        if i > 0 or has_bumper_before:
            d_in = seg.transition_duration / 2 if seg.transition == "fade_black" else MICRO_FADE_S
            fade_in = min(seg.samples // 2, _jround(d_in * AUDIO_RATE))
        nxt = plan.segments[i + 1] if i + 1 < n else None
        fade_out = 0
        if nxt is not None or has_bumper_after:
            d_out = nxt.transition_duration / 2 if nxt is not None and nxt.transition == "fade_black" \
                else MICRO_FADE_S
            fade_out = min(seg.samples // 2, _jround(d_out * AUDIO_RATE))
        fades = ""
        if fade_in > 0:
            fades += f",afade=t=in:start_sample=0:nb_samples={fade_in}"
        if fade_out > 0:
            fades += f",afade=t=out:start_sample={seg.samples - fade_out}:nb_samples={fade_out}"
        if spec.source_has_audio:
            parts.append(
                f"{a_src[i]}atrim=start={_n(rel)}:end={_n(rel + length + TRIM_MARGIN_S)},asetpts=PTS-STARTPTS,"
                f"apad=whole_len={seg.samples},atrim=end_sample={seg.samples}{fades}[sa{i}]"
            )
        else:
            parts.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end_sample={seg.samples}[sa{i}]")
        cat.append(f"[sv{i}][sa{i}]")
    if n == 1:
        return "[sv0]", "[sa0]"
    parts.append(f"{''.join(cat)}concat=n={n}:v=1:a=1[vcat][acat]")
    return "[vcat]", "[acat]"


def _legacy_main(spec: RenderSpec, parts: list[str], panel_h: int | None = None) -> tuple[str, str]:
    """v1 graph: single seek, reframe on the original clip timeline, optional silence removal."""
    dur = spec.end - spec.start
    vf = build_video_filter(spec.reframe, spec.source_width, spec.source_height, spec.out_width,
                            panel_h or spec.out_height, dur)
    parts.append("[0:v]null[vin]")
    parts.append(vf.replace("[vout]", "[vr]"))
    a_src = "[0:a]" if spec.source_has_audio else "[1:a]"
    parts.append(f"{a_src}aformat=sample_rates=48000:channel_layouts=stereo[ain]")
    v_cur, a_cur = "[vr]", "[ain]"
    if spec.keep_segments:
        n = len(spec.keep_segments)
        vs = "".join(f"[vsp{i}]" for i in range(n))
        as_ = "".join(f"[asp{i}]" for i in range(n))
        parts.append(f"{v_cur}split={n}{vs}" if n > 1 else f"{v_cur}null{vs}")
        parts.append(f"{a_cur}asplit={n}{as_}" if n > 1 else f"{a_cur}anull{as_}")
        cat_in = []
        for i, (a, b) in enumerate(spec.keep_segments):
            fades = ""
            if i > 0:
                fades += f",afade=t=in:d={_n(MICRO_FADE_S)}"
            if i < n - 1:
                fades += f",afade=t=out:st={_n(max(0.0, b - a - MICRO_FADE_S))}:d={_n(MICRO_FADE_S)}"
            parts.append(f"[vsp{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[vk{i}]")
            parts.append(f"[asp{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS{fades}[ak{i}]")
            cat_in.append(f"[vk{i}][ak{i}]")
        parts.append(f"{''.join(cat_in)}concat=n={n}:v=1:a=1[vcat][acat]")
        v_cur, a_cur = "[vcat]", "[acat]"
    return v_cur, a_cur


def _watermark_xy(spec: RenderSpec) -> tuple[str, str]:
    m = _jround(spec.watermark_margin * spec.out_width)
    pos = spec.watermark_position
    x = {"top_left": f"{m}", "bottom_left": f"{m}", "top_right": f"W-w-{m}", "bottom_right": f"W-w-{m}",
         "center": "(W-w)/2"}[pos]
    y = {"top_left": f"{m}", "top_right": f"{m}", "bottom_left": f"H-h-{m}", "bottom_right": f"H-h-{m}",
         "center": "(H-h)/2"}[pos]
    return x, y


def watermark_box(spec: RenderSpec, image_w: int, image_h: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the watermark on the output frame (for tests and the editor preview)."""
    w = max(2, _jround(spec.watermark_scale * spec.out_width))
    h = max(1, _jround(image_h * w / image_w))
    m = _jround(spec.watermark_margin * spec.out_width)
    pos = spec.watermark_position
    x = m if pos.endswith("left") else spec.out_width - w - m if pos.endswith("right") else (spec.out_width - w) // 2
    y = m if pos.startswith("top") else spec.out_height - h - m if pos.startswith("bottom") \
        else (spec.out_height - h) // 2
    return x, y, w, h


def _bumper_chain(b: BumperInfo, idx: int, name: str, spec: RenderSpec, plan: RenderPlan, parts: list[str],
                  fade_out: bool) -> tuple[str, str]:
    w, h, fr = spec.out_width, spec.out_height, _n(plan.fps)
    parts.append(f"color=c=black:s={w}x{h}:r={fr}:d={_n(b.frames / plan.fps + 1)}[{name}bg]")
    parts.append(f"[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1,"
                 f"fps={fr}:start_time=0[{name}fg]")
    parts.append(f"[{name}bg][{name}fg]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1:eof_action=repeat,"
                 f"tpad=stop_mode=clone:stop_duration={_n(1 + 1 / plan.fps)},trim=end_frame={b.frames},"
                 f"setpts=PTS-STARTPTS,setsar=1,format=yuv420p[{name}v]")
    fade_n = min(b.samples // 2, _jround(MICRO_FADE_S * AUDIO_RATE))
    fade = (f",afade=t=out:start_sample={b.samples - fade_n}:nb_samples={fade_n}" if fade_out
            else f",afade=t=in:start_sample=0:nb_samples={fade_n}")
    if b.has_audio:
        norm = "loudnorm=I=-14:TP=-1.5:LRA=11," if spec.normalize_audio else ""
        parts.append(f"[{idx}:a]{norm}aresample={AUDIO_RATE},aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}"
                     f":channel_layouts=stereo,apad=whole_len={b.samples},atrim=end_sample={b.samples}{fade}[{name}a]")
    else:
        parts.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end_sample={b.samples}[{name}a]")
    return f"[{name}v]", f"[{name}a]"


def _build(spec: RenderSpec) -> tuple[list[str], str, RenderPlan]:
    """(input arguments, filter_complex, plan)."""
    _validate(spec)
    plan = plan_render(spec)
    parts: list[str] = []
    inputs: list[str] = []
    # split screen: the clip (zooms and transitions included) is rendered into its panel, then stacked with the
    # filler; subtitles, texts and the watermark are drawn on the whole frame afterwards
    filler_h = 0
    panel_h = spec.out_height
    if spec.filler_path:
        panel_h, filler_h = filler_panels(spec.out_height, spec.filler_ratio)
    if plan.mode == "segments":
        inputs += _segment_inputs(spec, plan)
        v_cat, a_cur = _segments_main(spec, plan, parts)
        vf = build_video_filter(spec.reframe, spec.source_width, spec.source_height, spec.out_width,
                                panel_h, plan.main_duration)
        parts.append(f"{v_cat}null[vin]")
        parts.append(vf.replace("[vout]", "[vr]"))
        v_cur = "[vr]"
        n_inputs = len(plan.groups)
    else:
        dur = spec.end - spec.start
        inputs += ["-ss", f"{spec.start:.3f}", "-t", f"{dur:.3f}", "-i", spec.source_path]
        if not spec.source_has_audio:
            inputs += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        v_cur, a_cur = _legacy_main(spec, parts, panel_h)
        n_inputs = 1 if spec.source_has_audio else 2

    bumpers = plan.intro is not None or plan.outro is not None
    chain = _Chain(parts, v_cur, "vp")
    # zooms (+ zoom_punch transitions): constant frame rate from t=0 is required by the zoom expressions
    punches = [(plan.cut_time(s), s.transition_duration) for s in plan.segments if s.transition == "zoom_punch"]
    zoom_f = build_zoom_filter(spec.zooms, plan.fps, punches)
    if zoom_f:
        if plan.mode == "legacy":
            chain.add(f"fps={_n(plan.fps)}")
        chain.add(zoom_f)
    simple, glitches = _transition_filters(plan, spec.out_width)
    for f in simple:
        chain.add(f)
    for gi, (a, b, jitter) in enumerate(glitches):
        src = chain.flush()
        out = chain.new_label()
        parts.append(f"{src}split[gl{gi}a][gl{gi}b]")
        # pseudo-random horizontal jitter per frame in [-J, J] (n·37 mod 17 visits every residue)
        parts.append(f"[gl{gi}a][gl{gi}b]overlay=x='trunc({_n(jitter)}*(mod(n*37+13,17)/8-1))':y=0"
                     f":enable='between(t,{_n(a)},{_n(b)})'{out}")
        chain.label = out
    if spec.filler_path:
        fill_idx = n_inputs
        n_inputs += 1
        fr = _n(plan.fps)
        frames = max(1, _jround(plan.main_duration * plan.fps))
        inputs += ["-stream_loop", "-1", "-ss", _n(spec.filler_offset), "-i", spec.filler_path]
        if plan.mode == "legacy":
            chain.add(f"fps={fr}")
        chain.add("setsar=1,format=yuv420p")
        panel = chain.flush()
        # cover-scale the filler into its panel, constant frame rate, exactly as many frames as the clip
        parts.append(f"[{fill_idx}:v]scale={spec.out_width}:{filler_h}:force_original_aspect_ratio=increase"
                     f":flags=bicubic,crop={spec.out_width}:{filler_h},setsar=1,fps={fr},"
                     f"trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p[fill]")
        top, bottom = (panel, "[fill]") if spec.filler_position == "bottom" else ("[fill]", panel)
        out = chain.new_label()
        parts.append(f"{top}{bottom}vstack=inputs=2:shortest=1{out}")
        chain.label = out
    if spec.ass_path:
        fonts_dir = spec.fonts_dir or str(get_settings().fonts_dir)
        chain.add(f"subtitles=filename={escape_filter_value(str(Path(spec.ass_path).resolve()))}"
                  f":fontsdir={escape_filter_value(str(Path(fonts_dir).resolve()))}")
    if spec.motion_path:
        # transparent HyperFrames render (output size and fps, t = 0 at the first output frame) over everything
        # drawn so far; it ends with the clip (or earlier: the frame then shows the clip alone)
        mo_idx = n_inputs
        n_inputs += 1
        inputs += ["-i", spec.motion_path]
        src = chain.flush()
        parts.append(f"[{mo_idx}:v]setpts=PTS-STARTPTS[mo]")
        out = chain.new_label()
        parts.append(f"{src}[mo]overlay=x=0:y=0:format=auto:eof_action=pass{out}")
        chain.label = out
    if spec.watermark_path:
        wm_idx = n_inputs
        n_inputs += 1
        inputs += ["-i", spec.watermark_path]
        src = chain.flush()
        ww = max(2, _jround(spec.watermark_scale * spec.out_width))
        x, y = _watermark_xy(spec)
        # the single image frame is prepared once (scaled, opacity, converted to YUVA) and repeated by overlay
        parts.append(f"[{wm_idx}:v]scale={ww}:-1:flags=lanczos,format=rgba,"
                     f"colorchannelmixer=aa={_n(spec.watermark_opacity)},format=yuva420p[wm]")
        out = chain.new_label()
        parts.append(f"{src}[wm]overlay=x={x}:y={y}:format=yuv420:eof_action=repeat{out}")
        chain.label = out
    chain.add("format=yuv420p")
    if bumpers:
        chain.add("setsar=1")
    v_main = chain.flush("[vmain]" if bumpers else "[vout]")

    a_chain: list[str] = []
    if spec.normalize_audio and spec.source_has_audio:
        a_chain.append("loudnorm=I=-14:TP=-1.5:LRA=11")
    if abs(spec.volume - 1.0) > 1e-6:
        a_chain.append(f"volume={spec.volume:.3f}")
        if spec.volume > 1.0:
            a_chain.append("alimiter=limit=0.84:level=0")
    a_chain.append("aresample=48000")
    if bumpers:
        main_samples = _jround(plan.main_duration * AUDIO_RATE)
        a_chain.append(f"aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo,"
                       f"apad=whole_len={main_samples},atrim=end_sample={main_samples}")
    parts.append(f"{a_cur}{','.join(a_chain)}{'[amain]' if bumpers else '[aout]'}")

    if bumpers:
        seq: list[str] = []
        fps = plan.fps
        if plan.intro is not None:
            inputs += (["-loop", "1", "-framerate", _n(fps), "-t", _n(plan.intro.frames / fps + 0.5)]
                       if plan.intro.is_image else ["-t", _n(plan.intro.duration + 0.5)])
            inputs += ["-i", plan.intro.path]
            iv, ia = _bumper_chain(plan.intro, n_inputs, "intro", spec, plan, parts, fade_out=True)
            n_inputs += 1
            seq.append(iv + ia)
        seq.append(v_main + "[amain]")
        if plan.outro is not None:
            inputs += (["-loop", "1", "-framerate", _n(fps), "-t", _n(plan.outro.frames / fps + 0.5)]
                       if plan.outro.is_image else ["-t", _n(plan.outro.duration + 0.5)])
            inputs += ["-i", plan.outro.path]
            ov, oa = _bumper_chain(plan.outro, n_inputs, "outro", spec, plan, parts, fade_out=False)
            n_inputs += 1
            seq.append(ov + oa)
        parts.append(f"{''.join(seq)}concat=n={len(seq)}:v=1:a=1[vout][aout]")
    return inputs, ";".join(parts), plan


def build_filter_complex(spec: RenderSpec) -> str:
    return _build(spec)[1]


def build_render_args(spec: RenderSpec) -> list[str]:
    """FFmpeg arguments (without binary / global flags, see ``run_ffmpeg``) for one clip render."""
    inputs, graph, plan = _build(spec)
    args: list[str] = [*inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]"]
    fps = plan.fps
    if spec.encoder == "h264_videotoolbox":
        br = _bitrate_mbps(spec)
        args += ["-c:v", "h264_videotoolbox", "-b:v", f"{br}M", "-maxrate", f"{round(br * 1.5, 2)}M",
                 "-bufsize", f"{round(br * 2, 2)}M", "-profile:v", "high", "-allow_sw", "1"]
    else:
        args += ["-c:v", "libx264", "-profile:v", "high"]
        if spec.preview:
            args += ["-preset", "veryfast", "-crf", "26"]
        else:
            args += ["-preset", "medium", "-crf", "20"]
        if spec.video_bitrate_mbps:
            br = spec.video_bitrate_mbps
            args += ["-maxrate", f"{br}M", "-bufsize", f"{round(br * 2, 2)}M"]
    args += [
        "-pix_fmt", "yuv420p",
        "-r", f"{fps:.3f}".rstrip("0").rstrip("."),
        "-c:a", "aac", "-b:a", "96k" if spec.preview else "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{plan.total_duration:.3f}",
        "-movflags", "+faststart",
        "-map_metadata", "-1",
        spec.output_path,
    ]
    return args


# --------------------------------------------------------------------------- composition helpers (preview = export)
def render_segments(segments: Sequence[ClipSegment]) -> list[RenderSegment]:
    return [RenderSegment(start=s.start, end=s.end, transition_in=s.transition_in.type,
                          transition_duration=s.transition_in.duration) for s in segments]


def render_zooms(zooms: Sequence[ZoomEvent]) -> list[RenderZoom]:
    return [RenderZoom(start=z.start, end=z.end, scale=z.scale, x=z.x, y=z.y, ease=z.ease) for z in zooms]


def brand_fields(watermark: Watermark | None, intro: Bumper | None, outro: Bumper | None,
                 asset_paths: Mapping[str, str | Path]) -> dict[str, Any]:
    """RenderSpec fields for the brand watermark and intro/outro bumpers (asset ids resolved to files)."""

    def path_of(asset_id: str, what: str) -> str:
        p = asset_paths.get(asset_id)
        if p is None or not Path(p).is_file():
            raise AppError(ErrorCode.NOT_FOUND, f"{what} asset '{asset_id}' not found", recoverable=True,
                           details={"asset_id": asset_id})
        return str(p)

    out: dict[str, Any] = {}
    if watermark is not None:
        out.update(watermark_path=path_of(watermark.asset_id, "Watermark"),
                   watermark_position=watermark.position, watermark_scale=watermark.scale,
                   watermark_opacity=watermark.opacity, watermark_margin=watermark.margin)
    for name, b in (("intro", intro), ("outro", outro)):
        if b is not None:
            p = path_of(b.asset_id, name.capitalize())
            # images are shown for b.duration; videos keep their own length (capped at BUMPER_MAX_S)
            out[f"{name}_path"] = p
            out[f"{name}_duration"] = b.duration if probe_bumper(p)[0] else None
    return out


# --------------------------------------------------------------------------- probe / render
@dataclass(frozen=True)
class OutputProbe:
    width: int
    height: int
    video_codec: str | None
    pix_fmt: str | None
    audio_codec: str | None
    duration: float
    size: int


def probe_output(path: Path, token: CancelToken | None = None) -> OutputProbe:
    s = get_settings()
    proc = run_command(
        [s.ffprobe_bin, "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,pix_fmt,sample_rate,channels:format=duration,size",
         "-of", "json", str(path)],
        token=token, timeout=60,
    )
    if proc.returncode != 0:
        raise AppError(ErrorCode.FFMPEG_FAILED, f"ffprobe could not read the render output: {proc.stderr[-300:]}")
    data = json.loads(proc.stdout or "{}")
    streams: list[dict[str, Any]] = data.get("streams", [])
    v: dict[str, Any] = next((st for st in streams if st.get("codec_type") == "video"), {})
    a: dict[str, Any] = next((st for st in streams if st.get("codec_type") == "audio"), {})
    fmt = data.get("format", {})
    return OutputProbe(
        width=int(v.get("width") or 0),
        height=int(v.get("height") or 0),
        video_codec=v.get("codec_name"),
        pix_fmt=v.get("pix_fmt"),
        audio_codec=a.get("codec_name"),
        duration=float(fmt.get("duration") or 0.0),
        size=int(fmt.get("size") or 0),
    )


def render(spec: RenderSpec, token: CancelToken | None = None, progress: ProgressFn = noop_progress) -> Path:
    """Render ``spec`` to ``spec.output_path`` atomically and verify the result."""
    out = Path(spec.output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    # unique temp name: two renders of the same output never share (or delete) each other's partial file
    part = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.part{out.suffix or '.mp4'}")
    expected = output_duration(spec)
    t0 = time.monotonic()
    attempt_spec = spec.model_copy(update={"output_path": str(part)})
    try:
        try:
            run_ffmpeg(build_render_args(attempt_spec), duration=expected, token=token, progress=progress,
                       message="Rendering")
        except FFmpegError as exc:
            if spec.encoder != "h264_videotoolbox" or not encoder_works("libx264"):
                raise
            # VideoToolbox sessions can fail under memory/thermal pressure: retry once in software
            log.warning("videotoolbox render failed, retrying with libx264",
                        extra=ctx(output=str(out), error=exc.message))
            attempt_spec = attempt_spec.model_copy(update={"encoder": "libx264"})
            run_ffmpeg(build_render_args(attempt_spec), duration=expected, token=token, progress=progress,
                       message="Rendering (software encoder)")
        info = probe_output(part, token)
        problems = []
        if (info.width, info.height) != (spec.out_width, spec.out_height):
            problems.append(f"size {info.width}x{info.height} != {spec.out_width}x{spec.out_height}")
        if info.video_codec != "h264":
            problems.append(f"video codec {info.video_codec}")
        if info.audio_codec != "aac":
            problems.append(f"audio codec {info.audio_codec}")
        tol = max(DURATION_TOLERANCE_S, 3 / max(spec.fps, 1.0))
        if abs(info.duration - expected) > tol:
            problems.append(f"duration {info.duration:.3f}s != expected {expected:.3f}s")
        if problems:
            raise AppError(ErrorCode.FFMPEG_FAILED, "Rendered file failed verification: " + "; ".join(problems),
                           recoverable=True, details={"probe": asdict(info)})
        os.replace(part, out)
    finally:
        part.unlink(missing_ok=True)
    log.info("render finished", extra=ctx(output=str(out), seconds=round(time.monotonic() - t0, 2),
                                          duration=expected, encoder=attempt_spec.encoder,
                                          size=f"{spec.out_width}x{spec.out_height}", preview=spec.preview))
    return out


def spec_hash(spec: RenderSpec) -> str:
    """Stable hash of everything that affects the rendered pixels/samples (output path excluded; the ASS file
    is hashed by content since its path stays the same when subtitles are edited)."""
    data = spec.model_dump(mode="json", exclude={"output_path"})
    data["_v"] = RENDER_VERSION
    if spec.ass_path and Path(spec.ass_path).is_file():
        data["ass_path"] = hashlib.sha256(Path(spec.ass_path).read_bytes()).hexdigest()
    # (``motion_path`` needs no file signature: its name already embeds a hash of the layer's content)
    for key in ("watermark_path", "intro_path", "outro_path"):
        value = getattr(spec, key)
        if value and Path(value).is_file():
            st = Path(value).stat()
            data[f"{key}_sig"] = [st.st_size, st.st_mtime_ns]
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def make_thumbnail(video: Path, out: Path, t: float = 0.5) -> Path:
    """JPEG frame of a rendered clip at time ``t`` (falls back to the first frame for very short clips)."""
    if not video.is_file():
        raise AppError(ErrorCode.NOT_FOUND, f"Video not found: {video}")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.part.jpg")
    try:
        for ts in (max(0.0, t), 0.0):
            run_ffmpeg(["-ss", f"{ts:.3f}", "-i", str(video), "-frames:v", "1", "-q:v", "3", "-update", "1",
                        str(part)])
            if part.is_file() and part.stat().st_size > 0:
                os.replace(part, out)
                return out
    finally:
        part.unlink(missing_ok=True)
    raise AppError(ErrorCode.FFMPEG_FAILED, f"Could not extract a thumbnail from {video}")
