"""Final export of a clip: MP4 (H.264/AAC) + SRT/ASS sidecars + attribution + metadata JSON (ARCHITECTURE §9, §11).

Files are written to ``out_dir`` as ``<slug>__<clip_id>.<ext>`` (see ARCHITECTURE §3).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.paths import atomic_write_text, disk_free_bytes, slugify
from app.core.proc import CancelToken, ProgressFn, noop_progress
from app.logging_setup import ctx
from app.schemas.analysis import AudioSignals, ClipScores
from app.schemas.editing import ExportSettings, ReframePlan, RenderSpec, SubtitleStyle, SubtitleTrack
from app.schemas.media import MediaInfo
from app.services import rendering, subtitles

log = logging.getLogger(__name__)

EXPORT_FORMAT_VERSION = 1


@dataclass
class ExportInput:
    clip_id: str
    title: str
    start: float  # source seconds
    end: float
    source: MediaInfo
    reframe: ReframePlan
    subtitle_track: SubtitleTrack | None
    subtitle_style: SubtitleStyle
    subtitles_enabled: bool
    volume: float
    settings: ExportSettings
    audio_signals: AudioSignals | None
    attribution_text: str
    creator_notes: str
    out_dir: Path
    slug: str
    # optional metadata written to <name>.json (all additive to Appendix A)
    project_id: str | None = None
    description: str = ""
    hashtags: list[str] = field(default_factory=list)
    scores: ClipScores | None = None
    source_title: str | None = None
    source_url: str | None = None
    source_author: str | None = None
    license_label: str | None = None
    rights_basis: str | None = None
    prefer_hw_encoder: bool | None = None  # None → Settings.prefer_hw_encoder


@dataclass
class ExportOutput:
    video_path: Path
    srt_path: Path | None
    ass_path: Path | None
    attribution_path: Path | None
    metadata_path: Path
    size_bytes: int
    duration: float
    width: int
    height: int
    encoder: str
    render_seconds: float
    subtitles_burned: bool
    removed_silence_s: float = 0.0
    files: list[Path] = field(default_factory=list)


def _estimate_bytes(duration: float, settings: ExportSettings) -> int:
    short = settings.resolution.short_side
    mbps = settings.video_bitrate_mbps or (6.0 if short <= 720 else 10.0 if short <= 1080 else 35.0)
    # x264 CRF can exceed the VideoToolbox target on busy footage: budget 2× + audio + sidecars
    return int(duration * (mbps * 2 + 0.2) * 1_000_000 / 8) + 20 * 1024 * 1024


def ensure_export_space(out_dir: Path, duration: float, settings: ExportSettings) -> None:
    need = _estimate_bytes(duration, settings) + int(get_settings().min_free_disk_gb * 1024**3)
    out_dir.mkdir(parents=True, exist_ok=True)
    free = disk_free_bytes(out_dir)
    if free < need:
        raise AppError(
            ErrorCode.INSUFFICIENT_DISK_SPACE,
            f"Not enough disk space to export: {free / 1024**3:.1f} GB free, "
            f"{need / 1024**3:.1f} GB needed (including the {get_settings().min_free_disk_gb} GB reserve)",
            recoverable=True,
            details={"free_bytes": free, "required_bytes": need},
        )


def _attribution_body(inp: ExportInput) -> str:
    lines = [inp.attribution_text.strip() or "(no attribution provided)"]
    if inp.source_url and inp.source_url not in lines[0]:
        lines.append(f"Source: {inp.source_url}")
    if inp.license_label and inp.license_label not in lines[0]:
        lines.append(f"License: {inp.license_label}")
    if inp.creator_notes.strip():
        lines += ["", "Creator notes:", inp.creator_notes.strip()]
    return "\n".join(lines) + "\n"


def export_clip(inp: ExportInput, token: CancelToken | None = None,
                progress: ProgressFn = noop_progress) -> ExportOutput:
    """Render the final MP4 and write its sidecar files. Raises ``AppError``."""
    if inp.end <= inp.start:
        raise AppError(ErrorCode.VALIDATION, f"Invalid clip range {inp.start}–{inp.end}")
    if inp.start >= inp.source.duration:
        raise AppError(ErrorCode.VALIDATION, "Clip starts after the end of the source video")
    end = min(inp.end, inp.source.duration)
    s = inp.settings
    out_dir = inp.out_dir
    base = f"{slugify(inp.slug or inp.title)}__{inp.clip_id}"
    clip_dur = end - inp.start
    ensure_export_space(out_dir, clip_dur, s)
    if token:
        token.raise_if_cancelled()

    out_w, out_h = rendering.output_size(s.aspect_ratio, s.resolution)
    fps = s.fps or (min(inp.source.fps, 60.0) if inp.source.fps and inp.source.fps > 0 else 30.0)

    keep = None
    if s.remove_silences:
        if inp.audio_signals is not None:
            keep = rendering.keep_segments_from_silences(inp.audio_signals.silences, inp.start, end,
                                                         s.min_silence_s)
        else:
            log.info("silence removal requested but no audio signals available (source without audio?)",
                     extra=ctx(clip_id=inp.clip_id))
    removed = clip_dur - sum(b - a for a, b in keep) if keep else 0.0

    track = inp.subtitle_track
    if track is not None and keep:
        track = subtitles.retime_track(track, keep)
    has_cues = track is not None and len(track.cues) > 0
    burn = bool(inp.subtitles_enabled and s.burn_subtitles and has_cues)
    if burn and not rendering.has_libass():
        raise AppError(ErrorCode.FFMPEG_MISSING,
                       "Burned subtitles are enabled but this FFmpeg build has no libass. Install ffmpeg-full "
                       "(brew install ffmpeg-full) or disable 'burn subtitles' for this export.")
    if inp.subtitles_enabled and s.burn_subtitles and not has_cues:
        log.info("no subtitle cues in this clip (no speech): nothing to burn", extra=ctx(clip_id=inp.clip_id))

    files: list[Path] = []
    srt_path = ass_path = None
    burn_ass: Path | None = None
    tmp_burn: Path | None = None
    if track is not None and has_cues:
        if s.export_srt:
            srt_path = out_dir / f"{base}.srt"
            atomic_write_text(srt_path, subtitles.to_srt(track))
            files.append(srt_path)
        ass_text = subtitles.to_ass(track, inp.subtitle_style, out_w, out_h)
        if s.export_ass:
            ass_path = out_dir / f"{base}.ass"
            atomic_write_text(ass_path, ass_text)
            files.append(ass_path)
        if burn:
            if ass_path is not None:
                burn_ass = ass_path
            else:
                tmp_burn = out_dir / f".{base}.burn.ass"
                atomic_write_text(tmp_burn, ass_text)
                burn_ass = tmp_burn

    prefer_hw = get_settings().prefer_hw_encoder if inp.prefer_hw_encoder is None else inp.prefer_hw_encoder
    encoder = rendering.choose_encoder(prefer_hw)
    video_path = out_dir / f"{base}.mp4"
    spec = RenderSpec(
        source_path=inp.source.path,
        source_width=inp.source.width,
        source_height=inp.source.height,
        source_fps=inp.source.fps,
        source_has_audio=inp.source.has_audio,
        start=inp.start,
        end=end,
        output_path=str(video_path),
        out_width=out_w,
        out_height=out_h,
        fps=fps,
        reframe=inp.reframe,
        ass_path=str(burn_ass) if burn_ass else None,
        fonts_dir=str(get_settings().fonts_dir),
        volume=inp.volume,
        normalize_audio=s.normalize_audio,
        keep_segments=keep,
        preview=False,
        encoder=encoder,  # type: ignore[arg-type]
        video_bitrate_mbps=s.video_bitrate_mbps,
    )
    t0 = time.monotonic()
    try:
        rendering.render(spec, token, lambda f, m: progress(min(0.97, f * 0.97), m or "Rendering"))
    finally:
        if tmp_burn is not None:
            tmp_burn.unlink(missing_ok=True)
    render_s = time.monotonic() - t0
    info = rendering.probe_output(video_path, token)
    files.insert(0, video_path)

    attribution_path = None
    if s.include_attribution:
        attribution_path = out_dir / f"{base}.attribution.txt"
        atomic_write_text(attribution_path, _attribution_body(inp))
        files.append(attribution_path)

    metadata_path = out_dir / f"{base}.json"
    meta: dict[str, Any] = {
        "format_version": EXPORT_FORMAT_VERSION,
        "clip_id": inp.clip_id,
        "project_id": inp.project_id,
        "title": inp.title,
        "description": inp.description,
        "hashtags": inp.hashtags,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": {
            "title": inp.source_title,
            "url": inp.source_url,
            "author": inp.source_author,
            "license": inp.license_label,
            "rights_basis": inp.rights_basis,
            "file": Path(inp.source.path).name,
            "width": inp.source.width,
            "height": inp.source.height,
            "fps": inp.source.fps,
            "duration": inp.source.duration,
        },
        "timestamps": {"start": round(inp.start, 3), "end": round(end, 3), "clip_duration": round(clip_dur, 3)},
        "output": {
            "file": video_path.name,
            "width": info.width,
            "height": info.height,
            "duration": round(info.duration, 3),
            "size_bytes": info.size,
            "video_codec": info.video_codec,
            "audio_codec": info.audio_codec,
            "encoder": encoder,
            "fps": fps,
            "render_seconds": round(render_s, 2),
        },
        "scores": inp.scores.model_dump() if inp.scores else None,
        "reframe": inp.reframe.model_dump(mode="json"),
        "subtitles": {
            "enabled": inp.subtitles_enabled,
            "burned": burn,
            "language": track.language if track else None,
            "translated_from": track.translated_from if track else None,
            "preset": inp.subtitle_style.preset,
            "cues": len(track.cues) if track else 0,
        },
        "silence_removal": {"enabled": s.remove_silences, "removed_seconds": round(removed, 3),
                            "keep_segments": keep},
        "export_settings": s.model_dump(mode="json"),
        "attribution": inp.attribution_text,
        "creator_notes": inp.creator_notes,
        "files": [p.name for p in [*files, metadata_path]],
    }
    atomic_write_text(metadata_path, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    files.append(metadata_path)
    progress(1.0, "Export finished")
    log.info("clip exported", extra=ctx(clip_id=inp.clip_id, file=str(video_path), seconds=round(render_s, 2),
                                        encoder=encoder, burned=burn, removed_silence=round(removed, 2)))
    return ExportOutput(
        video_path=video_path,
        srt_path=srt_path,
        ass_path=ass_path,
        attribution_path=attribution_path,
        metadata_path=metadata_path,
        size_bytes=info.size,
        duration=info.duration,
        width=info.width,
        height=info.height,
        encoder=encoder,
        render_seconds=render_s,
        subtitles_burned=burn,
        removed_silence_s=removed,
        files=files,
    )
