"""FFmpeg render command builder shared by previews and exports (ARCHITECTURE §9).

Graph: ``-ss`` (input, frame accurate) → reframe (keyframe times are clip-relative, so it runs on the original
clip timeline) → optional silence removal (``trim``/``atrim`` per kept segment + ``concat``) → burned ASS
subtitles (already retimed to the post-removal timeline) → H.264 + AAC.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, FFmpegError
from app.core.proc import CancelToken, ProgressFn, noop_progress, run_command, run_ffmpeg
from app.logging_setup import ctx
from app.schemas.analysis import SilenceInterval
from app.schemas.common import AspectRatio, Resolution
from app.schemas.editing import RenderSpec
from app.services.reframing import build_video_filter

log = logging.getLogger(__name__)

RENDER_VERSION = 1
SILENCE_PAD_S = 0.12  # speech kept on each side of a removed silence
MIN_KEEP_S = 0.15  # kept fragments shorter than this are dropped
DURATION_TOLERANCE_S = 0.35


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


def output_duration(spec: RenderSpec) -> float:
    if spec.keep_segments:
        return sum(b - a for a, b in spec.keep_segments)
    return spec.end - spec.start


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
    if spec.end - spec.start <= 0.05:
        raise AppError(ErrorCode.VALIDATION, f"Clip range too short: {spec.start}–{spec.end}")
    if spec.keep_segments:
        for a, b in spec.keep_segments:
            if b <= a or a < -1e-6 or b > spec.end - spec.start + 1e-3:
                raise AppError(ErrorCode.VALIDATION, f"Invalid keep segment {a}–{b}")
    if spec.ass_path:
        if not Path(spec.ass_path).is_file():
            raise AppError(ErrorCode.NOT_FOUND, f"Subtitle file not found: {spec.ass_path}")
        if not has_libass():
            raise AppError(ErrorCode.FFMPEG_MISSING,
                           "This FFmpeg build has no libass ('subtitles' filter): cannot burn subtitles. "
                           "Install ffmpeg-full or disable burned subtitles.")


def build_filter_complex(spec: RenderSpec) -> str:
    dur = spec.end - spec.start
    parts: list[str] = []
    vf = build_video_filter(spec.reframe, spec.source_width, spec.source_height, spec.out_width,
                            spec.out_height, dur)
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
            parts.append(f"[vsp{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[vk{i}]")
            parts.append(f"[asp{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[ak{i}]")
            cat_in.append(f"[vk{i}][ak{i}]")
        parts.append(f"{''.join(cat_in)}concat=n={n}:v=1:a=1[vcat][acat]")
        v_cur, a_cur = "[vcat]", "[acat]"
    if spec.ass_path:
        fonts_dir = spec.fonts_dir or str(get_settings().fonts_dir)
        parts.append(
            f"{v_cur}subtitles=filename={escape_filter_value(str(Path(spec.ass_path).resolve()))}"
            f":fontsdir={escape_filter_value(str(Path(fonts_dir).resolve()))},format=yuv420p[vout]"
        )
    else:
        parts.append(f"{v_cur}format=yuv420p[vout]")
    a_chain: list[str] = []
    if spec.normalize_audio and spec.source_has_audio:
        a_chain.append("loudnorm=I=-14:TP=-1.5:LRA=11")
    if abs(spec.volume - 1.0) > 1e-6:
        a_chain.append(f"volume={spec.volume:.3f}")
        if spec.volume > 1.0:
            a_chain.append("alimiter=limit=0.84:level=0")
    a_chain.append("aresample=48000")
    parts.append(f"{a_cur}{','.join(a_chain)}[aout]")
    return ";".join(parts)


def build_render_args(spec: RenderSpec) -> list[str]:
    """FFmpeg arguments (without binary / global flags, see ``run_ffmpeg``) for one clip render."""
    _validate(spec)
    dur = spec.end - spec.start
    args: list[str] = ["-ss", f"{spec.start:.3f}", "-t", f"{dur:.3f}", "-i", spec.source_path]
    if not spec.source_has_audio:
        args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    args += ["-filter_complex", build_filter_complex(spec), "-map", "[vout]", "-map", "[aout]"]
    fps = min(max(spec.fps, 1.0), 60.0)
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
        "-t", f"{output_duration(spec):.3f}",
        "-movflags", "+faststart",
        "-map_metadata", "-1",
        spec.output_path,
    ]
    return args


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
