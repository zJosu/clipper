"""The eight pipeline stages (ARCHITECTURE §5) plus the shared clip-preview renderer.

Each stage is cache-first: when its artifact already exists in ``cache/<media_key>/`` it is loaded instead of being
recomputed, so retries/resumes re-run quickly. ``load_cached`` lets REANALYZE decide which earlier stages must be
prepended (only when their artifacts are missing).

Service calls go through :func:`app.services.clips.svc` (``svc("metadata").fetch_metadata`` …) so they are easy to
find and can be substituted in tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from sqlmodel import col, select

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, not_found
from app.core.paths import clip_dir, media_dir
from app.core.proc import CancelToken, ProgressFn
from app.db import session_scope
from app.logging_setup import ctx as log_ctx
from app.models.tables import Clip, Project, Upload, utcnow
from app.pipeline.base import PipelineContext, Stage, StageSkipped
from app.schemas.analysis import (
    AnalysisResult,
    AudioSignals,
    SceneList,
    Transcript,
    VisionCaptions,
    VisualSignals,
    Waveform,
)
from app.schemas.common import ClipOrigin, ClipStatus
from app.schemas.composition import SourceRangeMap, TimeRange
from app.schemas.editing import ExportSettings, SubtitleTrack
from app.schemas.media import MediaInfo, RightsAssessment, RightsConfirmation, SourceMetadata
from app.schemas.settings import GenerationSettings
from app.services import source_ranges as ranges_svc
from app.services.clips import (
    AUDIO_WAV_NAME,
    VISUAL_SAMPLE_RATE,
    WAVEFORM_PPS,
    EffectiveConfig,
    analysis_params,
    audio_signals_params,
    build_render_spec,
    clip_dir_path,
    effective_config,
    ensure_motion_overlay,
    make_llm_client,
    needs_translation,
    proxy_name,
    publish_clip,
    publish_clips_changed,
    publish_project,
    scenes_params,
    speakers_provider,
    svc,
    transcript_params,
    vision_frame_budget,
    vision_params,
    visual_params,
    waveform_params,
    whisper_raw_name,
)

log = logging.getLogger(__name__)

_fallback_ml_lock: asyncio.Semaphore | None = None


def ml_lock() -> asyncio.Semaphore:
    """Global Whisper/LLM mutual exclusion (owned by the JobManager)."""
    global _fallback_ml_lock
    try:
        from app.services.jobs import get_job_manager

        return get_job_manager().ml_lock
    except AppError:
        if _fallback_ml_lock is None:
            _fallback_ml_lock = asyncio.Semaphore(1)
        return _fallback_ml_lock


def config() -> EffectiveConfig:
    with session_scope() as s:
        return effective_config(s)


def llm_client() -> Any:
    return make_llm_client(config().llm_provider)


def sub_progress(progress: ProgressFn, lo: float, hi: float, message: str = "") -> ProgressFn:
    """Map a sub-task's measured 0-1 progress into ``[lo, hi]`` of the stage."""

    def _fn(fraction: float, msg: str = "") -> None:
        progress(lo + max(0.0, min(1.0, fraction)) * (hi - lo), msg or message)

    return _fn


def load_project(project_id: str) -> Project:
    with session_scope() as s:
        project = s.get(Project, project_id)
        if project is None:
            raise not_found("Project", project_id)
        return project


def update_project(project_id: str, **fields: Any) -> Project:
    with session_scope() as s:
        project = s.get(Project, project_id)
        if project is None:
            raise not_found("Project", project_id)
        for k, v in fields.items():
            setattr(project, k, v)
        project.updated_at = utcnow()
        s.add(project)
        s.commit()
        s.refresh(project)
        publish_project(s, project)
        return project


def _parse(model: Any, raw: Any) -> Any:
    if raw is None:
        return None
    try:
        return model.model_validate(raw)
    except Exception:
        return None


def _model_installed(name: str, installed: list[str]) -> bool:
    names = set(installed)
    base = name[:-7] if name.endswith(":latest") else name
    return name in names or base in names or f"{base}:latest" in names


def _require_media(ctx: PipelineContext) -> tuple[Path, MediaInfo]:
    if ctx.media_path is None or ctx.media_info is None:
        raise AppError(ErrorCode.CONFLICT, "The source video has not been imported", recoverable=True)
    return ctx.media_path, ctx.media_info


def _warn(ctx: PipelineContext, message: str, **extra: Any) -> None:
    ctx.warnings.append(message)
    log.warning(message, extra=log_ctx(job_id=ctx.job_id, project_id=ctx.project_id, **extra))


def _reraise_if_cancel(exc: BaseException, token: CancelToken) -> None:
    if isinstance(exc, asyncio.CancelledError):
        raise exc
    if token.cancelled or (isinstance(exc, AppError) and exc.code == ErrorCode.CANCELLED):
        raise exc


def wanted_ranges(settings: GenerationSettings, duration: float | None) -> list[TimeRange]:
    """Normalised source ranges of the project settings (``[]`` = import the whole video)."""
    if not settings.ranges:
        return []
    return ranges_svc.normalize_ranges(settings.ranges, duration)


_RANGE_KEY_RE = re.compile(r"^(?P<base>.+)-r[0-9a-f]{12}$")


def base_media_key(media_key: str) -> str:
    """Media key of the whole video for a ranged key (``<base>-r<hash>`` → ``<base>``)."""
    m = _RANGE_KEY_RE.match(media_key)
    return m.group("base") if m else media_key


# =========================================================================== 1. metadata
class MetadataStage(Stage):
    key = "metadata"
    label = "Fetching metadata"

    async def load_cached(self, ctx: PipelineContext) -> bool:
        project = load_project(ctx.project_id)
        meta = _parse(SourceMetadata, project.source_metadata)
        rights = _parse(RightsAssessment, project.rights)
        if meta is None or rights is None or not project.media_key:
            return False
        ctx.metadata, ctx.rights, ctx.media_key = meta, rights, project.media_key
        return True

    async def run(self, ctx: PipelineContext) -> None:
        project = load_project(ctx.project_id)
        conf = _parse(RightsConfirmation, project.rights_confirmation)
        if conf is None or not conf.confirmed:
            raise AppError(ErrorCode.RIGHTS_NOT_CONFIRMED,
                           "You must confirm that you are authorized to use this video before importing it")
        metadata_svc, rights_svc = svc("metadata"), svc("rights")

        meta = _parse(SourceMetadata, project.source_metadata)
        rights = _parse(RightsAssessment, project.rights)
        media_key = project.media_key
        if meta is not None and rights is not None:
            ctx.progress(0.5, "Using stored metadata")
        elif ctx.source_url:
            ctx.progress(0.0, "Querying the video platform")
            meta = await asyncio.to_thread(metadata_svc.fetch_metadata, ctx.source_url, ctx.token)
            rights = rights_svc.assess_rights(meta)
        else:
            path = self._upload_path(ctx)
            ctx.progress(0.0, "Probing the uploaded file")
            info: MediaInfo = await asyncio.to_thread(metadata_svc.probe_media, path, ctx.token)
            meta = metadata_svc.local_metadata(path, path.name, info)
            rights = rights_svc.assess_rights(meta)
        assert meta is not None and rights is not None
        rights_svc.validate_confirmation(rights, conf)  # RIGHTS_NOT_CONFIRMED / DOWNLOAD_NOT_AUTHORIZED

        if not media_key:
            base: str
            if ctx.source_url:
                base = metadata_svc.media_key_for_url(meta)
            else:
                base = await asyncio.to_thread(metadata_svc.media_key_for_file, self._upload_path(ctx))
            # v2: a partial import is another working media → its own cache identity
            media_key = ranges_svc.range_media_key(base, wanted_ranges(ctx.settings, meta.duration))
        attribution = rights_svc.build_attribution(meta, rights, conf.basis, conf.note)
        ctx.metadata, ctx.rights, ctx.media_key = meta, rights, media_key

        fields: dict[str, Any] = {
            "source_metadata": meta.model_dump(mode="json"),
            "rights": rights.model_dump(mode="json"),
            "attribution": attribution.model_dump(mode="json"),
            "media_key": media_key,
            "author": meta.author,
            "author_url": meta.author_url,
            "duration": meta.duration if meta.duration else project.duration,
        }
        if not project.title or project.title == "Untitled":
            fields["title"] = meta.title
        update_project(ctx.project_id, **fields)
        ctx.progress(1.0, "Metadata ready")

    @staticmethod
    def _upload_path(ctx: PipelineContext) -> Path:
        if ctx.upload_path is None or not ctx.upload_path.is_file():
            raise AppError(ErrorCode.NOT_FOUND, "The uploaded file is no longer available; upload it again")
        return ctx.upload_path


# =========================================================================== 2. import
class ImportStage(Stage):
    key = "import"
    label = "Importing video"

    async def load_cached(self, ctx: PipelineContext) -> bool:
        project = load_project(ctx.project_id)
        info = _parse(MediaInfo, project.media_info)
        if info is None or not project.media_path or not Path(project.media_path).is_file():
            return False
        maps = [m for m in (_parse(SourceRangeMap, r) for r in project.source_ranges or []) if m is not None]
        if not maps and self._ranges(ctx, project):
            return False  # ranges requested but the stored media is not a ranged import
        ctx.media_path, ctx.media_info, ctx.source_ranges = Path(project.media_path), info, maps
        return True

    @staticmethod
    def _source_duration(ctx: PipelineContext, project: Project | None = None) -> float | None:
        if ctx.metadata is not None and ctx.metadata.duration:
            return ctx.metadata.duration
        project = project or load_project(ctx.project_id)
        meta = _parse(SourceMetadata, project.source_metadata)
        return meta.duration if meta is not None and meta.duration else project.duration

    def _ranges(self, ctx: PipelineContext, project: Project | None = None) -> list[TimeRange]:
        if not ctx.settings.ranges:
            return []
        try:
            return wanted_ranges(ctx.settings, self._source_duration(ctx, project))
        except AppError:
            return list(ctx.settings.ranges)

    async def run(self, ctx: PipelineContext) -> None:
        if await self.load_cached(ctx):
            ctx.progress(1.0, "Video already imported")
            await self._thumbnail(ctx)
            return
        metadata_svc, importer = svc("metadata"), svc("importer")
        dest = media_dir(ctx.project_id)
        ranges = wanted_ranges(ctx.settings, self._source_duration(ctx))
        maps: list[SourceRangeMap] = []
        if ranges:
            path, maps = await self._import_ranges(ctx, ranges, dest)
        else:
            donor = self._donor(ctx)
            if donor is not None:
                ctx.progress(0.0, "Reusing the video imported by another project")
                path = await asyncio.to_thread(importer.import_local, donor[0], dest, ctx.token, ctx.progress)
            elif ctx.source_url:
                if ctx.metadata is None:
                    raise AppError(ErrorCode.INTERNAL, "Metadata missing before import")
                path = await asyncio.to_thread(
                    importer.import_url, ctx.source_url, ctx.metadata, dest, ctx.token, ctx.progress
                )
            else:
                src = MetadataStage._upload_path(ctx)
                path = await asyncio.to_thread(importer.import_local, src, dest, ctx.token, ctx.progress)
        info: MediaInfo = await asyncio.to_thread(metadata_svc.probe_media, Path(path), ctx.token)
        ctx.media_path, ctx.media_info, ctx.source_ranges = Path(path), info, maps
        update_project(ctx.project_id, media_path=str(path), media_info=info.model_dump(mode="json"),
                       duration=info.duration, source_ranges=[m.model_dump(mode="json") for m in maps])
        await self._thumbnail(ctx)
        ctx.progress(1.0, "Video imported" if not maps else f"{len(maps)} selected parts imported")

    async def _import_ranges(self, ctx: PipelineContext, ranges: list[TimeRange],
                             dest: Path) -> tuple[Path, list[SourceRangeMap]]:
        """Partial import (§16.7): reuse a previous identical import, another project's identical import, cut the
        ranges from a whole-video import of another project, or download / cut only the selected parts."""
        importer = svc("importer")
        saved = importer.saved_range_maps(dest, ranges, self._source_duration(ctx))
        if saved:
            ctx.progress(1.0, "Selected parts already imported")
            return dest / "source.mp4", list(saved)
        donor = self._donor(ctx)
        if donor is not None and donor[1]:
            ctx.progress(0.0, "Reusing the parts imported by another project")
            path = await asyncio.to_thread(importer.import_local, donor[0], dest, ctx.token, ctx.progress)
            return Path(path), donor[1]
        whole = self._donor(ctx, base_media_key(ctx.media_key)) if ctx.media_key else None
        if whole is not None and not whole[1]:
            ctx.progress(0.0, "Cutting the selected parts from the video imported by another project")
            path, maps = await asyncio.to_thread(importer.import_local_ranges, whole[0], ranges, dest, ctx.token,
                                                 ctx.progress)
        elif ctx.source_url:
            if ctx.metadata is None:
                raise AppError(ErrorCode.INTERNAL, "Metadata missing before import")
            path, maps = await asyncio.to_thread(importer.import_url_ranges, ctx.source_url, ctx.metadata, ranges,
                                                 dest, ctx.token, ctx.progress)
        else:
            src = MetadataStage._upload_path(ctx)
            path, maps = await asyncio.to_thread(importer.import_local_ranges, src, ranges, dest, ctx.token,
                                                 ctx.progress)
        return Path(path), list(maps)

    def _donor(self, ctx: PipelineContext, media_key: str | None = None
               ) -> tuple[Path, list[SourceRangeMap]] | None:
        """Imported file (+ its range map) of another project with the same media key."""
        key = media_key or ctx.media_key
        if not key:
            return None
        with session_scope() as s:
            others = s.exec(
                select(Project)
                .where(Project.media_key == key)
                .where(Project.id != ctx.project_id)
                .where(col(Project.media_path).is_not(None))
            ).all()
        for other in others:
            if other.media_path and Path(other.media_path).is_file():
                maps = [m for m in (_parse(SourceRangeMap, r) for r in other.source_ranges or []) if m is not None]
                if key != base_media_key(key) and not maps:
                    continue  # a ranged key without its map is unusable
                return Path(other.media_path), maps
        return None

    async def _thumbnail(self, ctx: PipelineContext) -> None:
        project = load_project(ctx.project_id)
        if project.thumbnail_path and Path(project.thumbnail_path).is_file():
            return
        media_path, info = _require_media(ctx)
        thumb_url = ctx.metadata.thumbnail_url if ctx.metadata else None
        try:
            out = await asyncio.to_thread(
                svc("importer").make_source_thumbnail, media_path, media_dir(ctx.project_id) / "thumbnail.jpg",
                info.duration, thumb_url,
            )
            update_project(ctx.project_id, thumbnail_path=str(out))
        except Exception as exc:
            _reraise_if_cancel(exc, ctx.token)
            _warn(ctx, f"Could not create the source thumbnail: {exc}")


# =========================================================================== 3. audio
async def ensure_wav(ctx: PipelineContext, progress: ProgressFn) -> Path:
    """Return the cached 16 kHz mono WAV, extracting it when missing (atomic move from the job tmp dir)."""
    media_path, info = _require_media(ctx)
    wav = ctx.cache.path(AUDIO_WAV_NAME)
    if not wav.is_file():
        tmp = ctx.tmp_dir / AUDIO_WAV_NAME
        await asyncio.to_thread(svc("audio").extract_audio, media_path, tmp, info.duration, ctx.token, progress)
        wav.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), str(wav))
    else:
        progress(1.0, "Audio already extracted")
    ctx.audio_path = wav
    return wav


class AudioStage(Stage):
    key = "audio"
    label = "Extracting audio"

    async def load_cached(self, ctx: PipelineContext) -> bool:
        if ctx.media_info is None or ctx.media_key is None:
            return False
        if not ctx.media_info.has_audio:
            return True
        cache = ctx.cache
        signals = cache.load("audio_signals", AudioSignals, audio_signals_params())
        waveform = cache.load("waveform", Waveform, waveform_params())
        if signals is None or waveform is None:
            return False
        ctx.audio_signals, ctx.waveform = signals, waveform
        wav = cache.path(AUDIO_WAV_NAME)
        ctx.audio_path = wav if wav.is_file() else None
        return True

    async def run(self, ctx: PipelineContext) -> None:
        _, info = _require_media(ctx)
        if not info.has_audio:
            raise StageSkipped("The video has no audio track")
        audio = svc("audio")
        cache = ctx.cache
        signals = cache.load("audio_signals", AudioSignals, audio_signals_params())
        waveform = cache.load("waveform", Waveform, waveform_params())
        if signals is not None and waveform is not None:
            ctx.audio_signals, ctx.waveform = signals, waveform
            wav = cache.path(AUDIO_WAV_NAME)
            ctx.audio_path = wav if wav.is_file() else None
            if ctx.audio_path is None:
                await ensure_wav(ctx, sub_progress(ctx.progress, 0.0, 1.0, "Extracting audio"))
            ctx.progress(1.0, "Audio artifacts loaded from cache")
            return
        wav = await ensure_wav(ctx, sub_progress(ctx.progress, 0.0, 0.7, "Extracting audio"))
        if signals is None:
            ctx.progress(0.7, "Analyzing loudness and silences")
            new_signals: AudioSignals = await asyncio.to_thread(audio.compute_audio_signals, wav, ctx.token)
            cache.save("audio_signals", new_signals, audio_signals_params())
            signals = new_signals
        ctx.progress(0.85, "Computing waveform")
        if waveform is None:
            new_waveform: Waveform = await asyncio.to_thread(audio.compute_waveform, wav, WAVEFORM_PPS)
            cache.save("waveform", new_waveform, waveform_params())
            waveform = new_waveform
        ctx.audio_signals, ctx.waveform = signals, waveform
        ctx.progress(1.0, "Audio ready")


# =========================================================================== 4. transcribe
class TranscribeStage(Stage):
    key = "transcribe"
    label = "Transcribing"

    def _params(self, ctx: PipelineContext) -> tuple[str, str | None, dict[str, Any]]:
        model = config().whisper_model
        language = ctx.settings.source_language
        return model, language, transcript_params(model, language)

    async def load_cached(self, ctx: PipelineContext) -> bool:
        if ctx.media_info is None or ctx.media_key is None:
            return False
        if not ctx.media_info.has_audio:
            return True
        _, _, params = self._params(ctx)
        transcript = ctx.cache.load("transcript", Transcript, params)
        if transcript is None:
            return False
        ctx.transcript = transcript
        return True

    async def run(self, ctx: PipelineContext) -> None:
        _, info = _require_media(ctx)
        if not info.has_audio:
            raise StageSkipped("No audio track: nothing to transcribe")
        model, language, params = self._params(ctx)
        cached = ctx.cache.load("transcript", Transcript, params)
        transcript: Transcript
        if cached is None:
            wav = ctx.audio_path if ctx.audio_path and ctx.audio_path.is_file() else None
            if wav is None:
                wav = await ensure_wav(ctx, sub_progress(ctx.progress, 0.0, 0.1, "Extracting audio"))
            ctx.progress(0.1, "Waiting for the ML engine")
            async with ml_lock():
                await self._free_llm_memory(ctx)
                transcript = await asyncio.to_thread(
                    svc("transcription").transcribe, wav, model, language, ctx.token,
                    sub_progress(ctx.progress, 0.1, 1.0, "Transcribing speech"),
                    audio_signals=ctx.audio_signals,
                    raw_cache=ctx.cache.path(whisper_raw_name(model, language)),
                )
            ctx.cache.save("transcript", transcript, params)
        else:
            transcript = cached
            ctx.progress(1.0, "Transcript loaded from cache")
        ctx.transcript = transcript
        update_project(ctx.project_id, transcript_language=transcript.language, has_speech=transcript.has_speech)
        if not transcript.has_speech:
            ctx.progress(1.0, "No speech detected")


    @staticmethod
    async def _free_llm_memory(ctx: PipelineContext) -> None:
        """Unload the Ollama models before Whisper runs: on a 16 GB Mac the 9B model (~7.5 GB) plus Whisper on a
        long file (~4.5 GB) would push the system into swap. The scenes stage preloads the model again while the
        CPU-bound visual analysis runs, so the reload is hidden."""
        cfg = config()
        try:
            llm = llm_client()
            for model in dict.fromkeys(m for m in (cfg.llm_model, cfg.vision_model) if m):
                await llm.unload(model, ctx.token)
        except Exception as exc:  # best effort (Ollama down, fake client in tests…)
            _reraise_if_cancel(exc, ctx.token)
            log.info("could not unload the LLM before transcription",
                     extra=log_ctx(job_id=ctx.job_id, error=str(exc)[:200]))


# =========================================================================== 5. scenes (+ visual + vision)
class ScenesStage(Stage):
    key = "scenes"
    label = "Detecting scenes"

    async def load_cached(self, ctx: PipelineContext) -> bool:
        if ctx.media_info is None or ctx.media_key is None:
            return False
        scenes = ctx.cache.load("scenes", SceneList, scenes_params())
        visual = ctx.cache.load("visual", VisualSignals, visual_params())
        if scenes is None or visual is None:
            return False
        ctx.scenes, ctx.visual = self._with_boundaries(ctx, scenes), visual
        model = config().vision_model
        if model:
            budget = vision_frame_budget(ctx.media_info.duration, ctx.transcript)
            ctx.vision = ctx.cache.load("vision_captions", VisionCaptions, vision_params(model, budget))
        return True

    async def run(self, ctx: PipelineContext) -> None:
        media_path, info = _require_media(ctx)
        cache = ctx.cache
        scenes = cache.load("scenes", SceneList, scenes_params())
        visual = cache.load("visual", VisualSignals, visual_params())
        split = self._progress_split(ctx, info.duration, need_analysis=scenes is None or visual is None)
        # Load the VLM in Ollama while the CPU-bound visual analysis runs (saves the ~10 s cold load later).
        preload = asyncio.create_task(self._preload_vision(ctx)) if split < 1.0 and (
            scenes is None or visual is None) else None
        try:
            await self._analysis(ctx, media_path, info.duration, split, scenes, visual)
        except BaseException:
            if preload is not None:
                preload.cancel()
            raise
        finally:
            if preload is not None:
                with contextlib.suppress(BaseException):
                    await preload
        assert ctx.scenes is not None and ctx.visual is not None
        ctx.scenes = self._with_boundaries(ctx, ctx.scenes)
        ctx.progress(split, "Scenes ready")
        await self._vision(ctx, split)
        ctx.progress(1.0, f"{len(ctx.scenes.scenes)} scenes")

    @staticmethod
    def _with_boundaries(ctx: PipelineContext, scenes: SceneList) -> SceneList:
        """Joins between imported source ranges are hard cuts (§16.7), whatever the detector saw."""
        return ranges_svc.split_scenes_at(scenes, ranges_svc.boundary_work_times(ctx.source_ranges))

    @staticmethod
    async def _preload_vision(ctx: PipelineContext) -> None:
        model = config().vision_model
        if not model:
            return
        try:
            async with ml_lock():
                await llm_client().preload(model, ctx.token)
        except Exception as exc:  # best effort: the captioning step reports real problems
            log.info("vision model preload skipped", extra=log_ctx(job_id=ctx.job_id, error=str(exc)[:200]))

    async def _analysis(self, ctx: PipelineContext, media_path: Path, duration: float, split: float,
                        scenes: SceneList | None, visual: VisualSignals | None) -> None:
        settings = get_settings()
        cache = ctx.cache
        info_duration = duration
        if scenes is None or visual is None:
            proxy = cache.path(proxy_name())
            if not proxy.is_file():
                tmp = ctx.tmp_dir / proxy.name
                await asyncio.to_thread(
                    svc("scenes").make_analysis_proxy, media_path, tmp, settings.analysis_proxy_width,
                    settings.analysis_fps, info_duration, ctx.token,
                    sub_progress(ctx.progress, 0.0, 0.35 * split, "Creating analysis proxy"),
                )
                shutil.move(str(tmp), str(proxy))
            if scenes is None:
                new_scenes: SceneList = await asyncio.to_thread(
                    svc("scenes").detect_scenes, proxy, ctx.token,
                    sub_progress(ctx.progress, 0.35 * split, 0.55 * split, "Detecting scene cuts"),
                    duration=info_duration,
                )
                cache.save("scenes", new_scenes, scenes_params())
                scenes = new_scenes
            if visual is None:
                new_visual: VisualSignals = await asyncio.to_thread(
                    svc("visual").analyze_visual, proxy, ctx.token,
                    sub_progress(ctx.progress, 0.55 * split, split, "Analyzing motion, faces and saliency"),
                    VISUAL_SAMPLE_RATE,
                )
                cache.save("visual", new_visual, visual_params())
                visual = new_visual
        ctx.scenes, ctx.visual = scenes, visual

    @staticmethod
    def _progress_split(ctx: PipelineContext, duration: float, *, need_analysis: bool) -> float:
        """Share of the stage bar given to the visual analysis vs. keyframe captioning, proportional to their
        expected cost (visual pass ≈ duration/30 s, captions ≈ 3 s per frame on an M-series laptop), so the
        measured progress of each part advances at a similar pace."""
        model = config().vision_model
        if not model:
            return 1.0
        budget = vision_frame_budget(duration, ctx.transcript)
        if ctx.cache.load("vision_captions", VisionCaptions, vision_params(model, budget)) is not None:
            return 1.0
        est_visual = max(1.0, duration / 30.0) if need_analysis else 0.5
        est_vision = 3.0 * budget
        return max(0.05, min(0.95, est_visual / (est_visual + est_vision)))

    async def _vision(self, ctx: PipelineContext, lo: float = 0.88) -> None:
        """Optional keyframe captions with a local VLM. Failures are warnings, never fatal."""
        model = config().vision_model
        if not model or ctx.scenes is None or ctx.visual is None:
            return
        media_path, info = _require_media(ctx)
        budget = vision_frame_budget(info.duration, ctx.transcript)
        params = vision_params(model, budget)
        cached = ctx.cache.load("vision_captions", VisionCaptions, params)
        if cached is not None:
            ctx.vision = cached
            return
        try:
            llm = llm_client()
            installed = await llm.list_models()
            if not _model_installed(model, installed):
                _warn(ctx, f"Vision model '{model}' is not installed; keyframe descriptions skipped")
                return
            vision = svc("vision")
            times = vision.select_keyframes(ctx.scenes, ctx.visual, info.duration, budget)
            if not times:
                return
            kdir = ctx.cache.path(getattr(vision, "KEYFRAME_DIR", "keyframes"))
            if kdir.name != "keyframes":  # frames of the old, format-less directory are never reused
                shutil.rmtree(ctx.cache.path("keyframes"), ignore_errors=True)
            kdir.mkdir(parents=True, exist_ok=True)
            if hasattr(vision, "extract_keyframe_pairs"):  # keeps (time, path) aligned when a frame fails
                pairs = await asyncio.to_thread(vision.extract_keyframe_pairs, media_path, times, kdir, ctx.token)
                times, paths = [t for t, _ in pairs], [p for _, p in pairs]
            else:
                paths = await asyncio.to_thread(vision.extract_keyframes, media_path, times, kdir, ctx.token)
            if not paths:
                _warn(ctx, "No keyframe could be extracted; keyframe descriptions skipped")
                return
            ctx.progress(lo, "Waiting for the ML engine")
            async with ml_lock():
                captions: VisionCaptions = await vision.caption_keyframes(
                    times, paths, llm, model, ctx.token,
                    sub_progress(ctx.progress, lo, 1.0, "Describing keyframes"),
                )
            ctx.cache.save("vision_captions", captions, params)
            ctx.vision = captions
        except BaseException as exc:
            _reraise_if_cancel(exc, ctx.token)
            if not isinstance(exc, Exception):
                raise
            _warn(ctx, f"Keyframe descriptions unavailable: {exc}", error=type(exc).__name__)


# =========================================================================== 6. analyze
NO_AUDIO_WARNING = ("The video has no audio track: clips were chosen from visual signals only and have no "
                    "subtitles.")


class AnalyzeStage(Stage):
    key = "analyze"
    label = "Analyzing content"

    async def run(self, ctx: PipelineContext) -> None:
        _, info = _require_media(ctx)
        skip_llm = bool(ctx.options.get("skip_llm"))
        model = None if skip_llm else config().llm_model
        # YouTube chapters + "Most replayed" heatmap, mapped to work time (None for uploads / when unavailable)
        audience = svc("audience").from_metadata(ctx.metadata, ctx.source_ranges, info.duration)
        params = analysis_params(
            instructions=ctx.instructions, settings=ctx.settings, llm_model=model, transcript=ctx.transcript,
            scenes=ctx.scenes, visual=ctx.visual, vision=ctx.vision, audience=audience,
        )
        analysis = ctx.cache.load("analysis", AnalysisResult, params)
        if analysis is None:
            llm = None
            if not skip_llm:
                assert model is not None
                llm = llm_client()
                ctx.progress(0.0, f"Checking AI model {model}")
                await llm.ensure_model(model)  # LLM_UNAVAILABLE / MODEL_NOT_INSTALLED → needs attention
            ctx.progress(0.0, "Waiting for the ML engine")
            async with ml_lock():
                analysis = await svc("semantic").analyze_content(
                    transcript=ctx.transcript, scenes=ctx.scenes, visual=ctx.visual, audio=ctx.audio_signals,
                    vision=ctx.vision, duration=info.duration, instructions=ctx.instructions,
                    settings=ctx.settings, llm=llm, model=model, token=ctx.token, progress=ctx.progress,
                    audience=audience,
                )
            ctx.cache.save("analysis", analysis, params)
        else:
            ctx.progress(1.0, "Analysis loaded from cache")
        ctx.analysis = analysis
        extra: dict[str, Any] = {}
        if not info.has_audio:
            # say why there are no subtitles and no speech-based picks (the stage list is not shown on Results)
            if NO_AUDIO_WARNING not in ctx.warnings:
                ctx.warnings.append(NO_AUDIO_WARNING)
            extra = {"has_speech": False, "transcript_language": None}
        update_project(ctx.project_id, selection_mode=analysis.selection_mode,
                       analysis_warnings=[*analysis.warnings, *ctx.warnings], **extra)
        ctx.progress(1.0, f"{len(analysis.candidates)} candidate moments")


# =========================================================================== 7. select
_CLOCK_RE = re.compile(r"(?<![\d:.])(\d{1,2}(?::\d{2}){1,2})(?![\d:])")
MIN_FITTED_CLIP_S = 5.0  # a proposal cut at a range boundary must keep at least this much (and 60 % of min)


def _parse_clock(text: str) -> float:
    total = 0.0
    for part in text.split(":"):
        total = total * 60 + int(part)
    return total


def _fmt_clock(t: float) -> str:
    total = int(t + 0.5)
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def to_original_clock_text(text: str, maps: list[SourceRangeMap]) -> str:
    """Rewrite ``mm:ss`` timestamps (work time) written in a signal clip's title/description as original time."""
    if not maps:
        return text
    return _CLOCK_RE.sub(lambda m: _fmt_clock(ranges_svc.work_to_orig(_parse_clock(m.group(1)), maps)), text)


def fit_to_pieces(proposals: list[Any], maps: list[SourceRangeMap], min_duration: float) -> list[Any]:
    """Proposals never cross a join between imported source ranges (§16.7): one that does is shrunk to the piece
    it overlaps most, and dropped when too little remains."""
    if len(maps) < 2:
        return list(proposals)
    keep_min = max(MIN_FITTED_CLIP_S, 0.6 * min_duration)
    out: list[Any] = []
    for p in proposals:
        if not ranges_svc.crosses_boundary(p.start, p.end, maps):
            out.append(p)
            continue
        best = max(ranges_svc.piece_bounds(maps), key=lambda b: min(p.end, b[1]) - max(p.start, b[0]))
        a, b = max(p.start, best[0]), min(p.end, best[1])
        if b - a >= keep_min:
            out.append(p.model_copy(update={"start": round(a, 3), "end": round(b, 3)}))
        else:
            log.info("proposal dropped at a range boundary", extra=log_ctx(start=p.start, end=p.end))
    for rank, p in enumerate(out, start=1):
        if p.rank != rank:
            out[rank - 1] = p.model_copy(update={"rank": rank})
    return out


def _hook_line(analysis: AnalysisResult | None, start: float, end: float) -> str | None:
    """``hook_line`` of the analysis candidate that best overlaps the clip (IoU > 0.3)."""
    best: tuple[float, str] | None = None
    for c in analysis.candidates if analysis else []:
        if not c.hook_line:
            continue
        inter = min(end, c.end) - max(start, c.start)
        union = max(end, c.end) - min(start, c.start)
        iou = inter / union if union > 0 else 0.0
        if iou > 0.3 and (best is None or iou > best[0]):
            best = (iou, c.hook_line)
    return best[1] if best else None


class SelectStage(Stage):
    key = "select"
    label = "Selecting clips"

    async def run(self, ctx: PipelineContext) -> None:
        from app.services import autoedit, templates
        from app.services.clips import build_clip_track, segments_duration, set_clip_segments

        if ctx.analysis is None:
            raise AppError(ErrorCode.INTERNAL, "Analysis missing before clip selection", recoverable=True)
        _, info = _require_media(ctx)
        settings = ctx.settings
        proposals = await asyncio.to_thread(
            svc("selection").select_clips, ctx.analysis, transcript=ctx.transcript, scenes=ctx.scenes,
            visual=ctx.visual, audio=ctx.audio_signals, duration=info.duration, settings=settings,
            instructions=ctx.instructions, source_height=info.height,
        )
        proposals = fit_to_pieces(list(proposals), ctx.source_ranges, settings.min_duration)
        if ctx.source_ranges:  # titles/descriptions of signal clips quote times: show original ones
            proposals = [p if p.origin != ClipOrigin.SIGNALS else p.model_copy(update={
                "title": to_original_clock_text(p.title, ctx.source_ranges),
                "description": to_original_clock_text(p.description, ctx.source_ranges)}) for p in proposals]
        ctx.proposals = list(proposals)
        ctx.progress(0.05, f"{len(proposals)} clips selected")

        project = load_project(ctx.project_id)
        attribution_text = str((project.attribution or {}).get("text") or "")
        replace_existing = bool(ctx.options.get("replace_existing", True))
        template = self._template(settings)
        hooks = await self._hooks(ctx, proposals) if settings.auto_hook and proposals else {}
        ctx.progress(0.1, f"{len(proposals)} clips selected")

        reframing, subtitles = svc("reframing"), svc("subtitles")
        transcript = ctx.transcript if ctx.transcript is not None and ctx.transcript.has_speech else None
        words = [w for seg in transcript.segments for w in seg.words] if transcript else []
        signals = templates.ProjectSignals(info=info, transcript=transcript, audio=ctx.audio_signals,
                                           visual=ctx.visual, cache_root=ctx.cache.root)
        target_lang = settings.subtitle_language
        translate_ok = True
        new_clips: list[Clip] = []
        n = max(1, len(proposals))
        # Smart Crop of conversations: who speaks (voices matched to faces), only where people do not fit together
        speakers_for = speakers_provider(settings.reframe_method, ctx.media_path, ctx.cache, ctx.visual, info,
                                         settings.aspect_ratio, ctx.token)
        for i, p in enumerate(proposals):
            ctx.token.raise_if_cancelled()
            segments = self._segments(ctx, p.start, p.end)
            if len(segments) == 1:
                speakers = await asyncio.to_thread(speakers_for, p.start, p.end) if speakers_for else None
                plan = await asyncio.to_thread(
                    reframing.plan_reframe, settings.reframe_method, p.start, p.end, ctx.visual,
                    info.width, info.height, settings.aspect_ratio, speakers=speakers,
                )
            else:
                plan = await asyncio.to_thread(templates.replan_reframe, settings.reframe_method, segments,
                                               ctx.visual, info, settings.aspect_ratio, 1.0, speakers_for)
            track = build_clip_track(transcript, segments, settings.subtitle_style) if transcript else None
            export_settings = ExportSettings(
                aspect_ratio=settings.aspect_ratio, resolution=settings.resolution,
                # silence removal is done here, as visible segments (§16.6), never again at render time
                remove_silences=False,
            )
            clip = Clip(
                project_id=ctx.project_id,
                rank=p.rank,
                origin=ClipOrigin(p.origin).value,
                status=ClipStatus.PROPOSED.value,
                start=p.start,
                end=p.end,
                title=p.title,
                description=p.description,
                rationale=p.rationale,
                category=p.category,
                scores=p.scores.model_dump(mode="json"),
                transcript_excerpt=p.transcript_excerpt,
                hashtags=list(p.hashtags),
                reframe=plan.model_dump(mode="json"),
                subtitles_enabled=settings.subtitles_enabled and bool(track and track.cues),
                subtitle_style=settings.subtitle_style.model_dump(mode="json"),
                subtitle_track=track.model_dump(mode="json") if track else None,
                export_settings=export_settings.model_dump(mode="json"),
                attribution_text=attribution_text,
                # split screen: each clip shows a different stretch of the filler (wrapped at render time)
                filler=settings.filler.model_copy(update={"offset": round(37.0 * i, 1)}).model_dump(mode="json")
                if settings.filler else None,
            )
            set_clip_segments(clip, segments)
            total = segments_duration(segments)
            hook_text = hooks.get(str(i))
            if hook_text:
                clip.overlays = [autoedit.build_hook_overlay(hook_text, clip_duration=total).model_dump(mode="json")]
            if settings.auto_zoom:
                zooms = await asyncio.to_thread(
                    autoedit.suggest_zooms, segments, words, ctx.audio_signals, ctx.visual, reframe=plan,
                    src_w=info.width, src_h=info.height, aspect=settings.aspect_ratio,
                    hook_line=_hook_line(ctx.analysis, p.start, p.end))
                clip.zooms = [z.model_dump(mode="json") for z in zooms]
            if template is not None:
                await asyncio.to_thread(self._apply_template, template, clip, project, signals, hook_text, settings)
                track = _parse(SubtitleTrack, clip.subtitle_track)
                clip.subtitles_enabled = settings.subtitles_enabled and bool(track and track.cues)
            if translate_ok and needs_translation(track, target_lang):
                if ctx.options.get("skip_llm"):
                    translate_ok = False
                    _warn(ctx, "Subtitle translation skipped: continuing without the LLM")
                else:
                    try:
                        async with ml_lock():
                            track = await subtitles.translate_track(track, target_lang, llm_client(),
                                                                    config().llm_model, ctx.token)
                        clip.subtitle_track = track.model_dump(mode="json") if track else None
                    except Exception as exc:
                        _reraise_if_cancel(exc, ctx.token)
                        translate_ok = False
                        _warn(ctx, f"Subtitle translation failed, keeping the original language: {exc}")
            new_clips.append(clip)
            ctx.progress(0.1 + 0.85 * (i + 1) / n, f"Prepared clip {i + 1}/{len(proposals)}")
        ctx.token.raise_if_cancelled()
        if settings.auto_motion and new_clips:
            await self._motions(ctx, new_clips, words)
        # Swap the proposals in one transaction only once the new set is complete: cancelling (or failing)
        # while clips are being prepared/translated keeps the previous proposals untouched.
        created = [c.id for c in new_clips]
        self._commit_clips(ctx.project_id, new_clips, replace_existing=replace_existing)
        ctx.created_clip_ids = created
        if not proposals:
            _warn(ctx, "No moment reached the minimum score; lower it or create clips manually")
        update_project(ctx.project_id, analysis_warnings=[*(ctx.analysis.warnings), *ctx.warnings])
        publish_clips_changed(ctx.project_id)
        ctx.progress(1.0, f"{len(created)} clips ready for preview")

    @staticmethod
    def _segments(ctx: PipelineContext, start: float, end: float) -> list[Any]:
        """Segments of a new clip: silences removed as visible cuts when ``remove_silences`` (§16.6)."""
        from app.schemas.composition import ClipSegment
        from app.services import timeline

        if ctx.settings.remove_silences and ctx.audio_signals is not None:
            return timeline.segments_from_silences(start, end, ctx.audio_signals.silences,
                                                   ExportSettings().min_silence_s)
        return [ClipSegment(id="s1", start=round(start, 3), end=round(end, 3))]

    @staticmethod
    def _template(settings: GenerationSettings) -> Any:
        """Brand template for new clips: the project's ``template_id``, else the app default (or None)."""
        from app.services import templates

        with session_scope() as s:
            return templates.template_for_new_clips(s, settings.template_id)

    @staticmethod
    def _apply_template(template: Any, clip: Clip, project: Project, signals: Any, hook_text: str | None,
                        settings: GenerationSettings) -> None:
        from app.services import templates

        templates.apply_template(template, clip, project, template_id=template.id, signals=signals,
                                 hook_text=hook_text)
        templates.respect_automation_settings(clip, settings)

    async def _hooks(self, ctx: PipelineContext, proposals: list[Any]) -> dict[str, str]:
        """On-screen hook per proposal index (``"0"``, ``"1"``…) with ONE LLM request for the whole project
        (§16.6); titles are used without the LLM or when it fails."""
        from app.services import autoedit

        items = [autoedit.HookInput(clip_id=str(i), title=p.title, transcript_excerpt=p.transcript_excerpt,
                                    hook_line=_hook_line(ctx.analysis, p.start, p.end), category=p.category)
                 for i, p in enumerate(proposals)]
        language = ctx.settings.subtitle_language or (ctx.transcript.language if ctx.transcript else None)
        if ctx.options.get("skip_llm"):
            return await autoedit.generate_hooks(items, language, None, None)
        ctx.progress(0.05, "Writing hooks")
        try:
            async with ml_lock():
                return await autoedit.generate_hooks(items, language, llm_client(), config().llm_model, ctx.token)
        except Exception as exc:
            _reraise_if_cancel(exc, ctx.token)
            _warn(ctx, f"Hook texts written from the clip titles (LLM failed: {exc})")
            return await autoedit.generate_hooks(items, language, None, None)

    async def _motions(self, ctx: PipelineContext, clips: list[Clip], words: list[Any]) -> None:
        """Motion graphics layer of every new clip (keywords + emojis, progress bar, call to action) with ONE LLM
        request per 12 clips; without the LLM (or when it fails) keywords come from the measured emphasis."""
        from app.services import motion as motion_svc
        from app.services.clips import clip_overlays, clip_segments

        items = []
        for clip in clips:
            hook_end = max((o.end for o in clip_overlays(clip) if o.kind == "hook"), default=None)
            items.append(motion_svc.motion_input(clip.id, clip.title, clip_segments(clip), words,
                                                 hook_end=hook_end, category=clip.category))
        language = ctx.settings.subtitle_language or (ctx.transcript.language if ctx.transcript else None)
        result: dict[str, Any]
        if ctx.options.get("skip_llm") or not words:
            result = await motion_svc.generate_motion(items, language, None, None)
        else:
            ctx.progress(0.96, "Designing motion graphics")
            try:
                async with ml_lock():
                    result = await motion_svc.generate_motion(items, language, llm_client(), config().llm_model,
                                                              ctx.token)
            except Exception as exc:
                _reraise_if_cancel(exc, ctx.token)
                _warn(ctx, f"Motion graphics placed from the audio emphasis (LLM failed: {exc})")
                result = await motion_svc.generate_motion(items, language, None, None)
        for clip in clips:
            spec = result.get(clip.id)
            if spec is not None and spec.visible:
                clip.motion = spec.model_dump(mode="json")

    @staticmethod
    def _commit_clips(project_id: str, clips: list[Clip], *, replace_existing: bool) -> None:
        """Insert ``clips`` and (optionally) delete the previous non-manual, non-exported proposals atomically."""
        removed: list[str] = []
        with session_scope() as s:
            if replace_existing:
                old = s.exec(
                    select(Clip)
                    .where(Clip.project_id == project_id)
                    .where(Clip.origin != ClipOrigin.MANUAL.value)
                    .where(Clip.status != ClipStatus.EXPORTED.value)
                    .where(col(Clip.export_path).is_(None))
                ).all()
                for clip in old:
                    removed.append(clip.id)
                    s.delete(clip)
            for clip in clips:
                s.add(clip)
            s.commit()
        for clip_id in removed:  # files only after the DB swap succeeded
            shutil.rmtree(clip_dir_path(project_id, clip_id), ignore_errors=True)
        if removed:
            log.info("replaced previous proposals", extra=log_ctx(project_id=project_id, removed=len(removed)))


# =========================================================================== 8. previews
# PreviewsStage (pipeline lane) and PREVIEW jobs (render lane) may target the same clip at once; renders of one
# clip are serialized so they never fight over its ASS/preview/thumbnail files. {clip_id: (lock, users)}
_preview_locks: dict[str, tuple[asyncio.Lock, int]] = {}


@contextlib.asynccontextmanager
async def _clip_render_lock(clip_id: str) -> AsyncIterator[None]:
    lock, users = _preview_locks.get(clip_id, (asyncio.Lock(), 0))
    _preview_locks[clip_id] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        lock_now, n = _preview_locks[clip_id]
        if n <= 1:
            del _preview_locks[clip_id]
        else:
            _preview_locks[clip_id] = (lock_now, n - 1)


def _clip_exists(clip_id: str) -> bool:
    with session_scope() as s:
        return s.get(Clip, clip_id) is not None


async def render_clip_preview(clip_id: str, token: CancelToken, progress: ProgressFn, *,
                              skip_if_fresh: bool = False) -> Clip:
    """Render the vertical preview + thumbnail of one clip (shared by the pipeline and PREVIEW jobs).

    With ``skip_if_fresh`` the render is skipped when the clip already has an up-to-date preview (e.g. a PREVIEW
    job rendered it while the pipeline was waiting for the clip lock).
    """
    async with _clip_render_lock(clip_id):
        with session_scope() as s:
            clip = s.get(Clip, clip_id)
            if clip is None:
                raise not_found("Clip", clip_id)
            project = s.get(Project, clip.project_id)
            if project is None:
                raise not_found("Project", clip.project_id)
        rendering = svc("rendering")
        spec = build_render_spec(clip, project, preview=True, write_files=True)
        digest = rendering.spec_hash(spec)
        if (skip_if_fresh and clip.preview_spec_hash == digest and clip.preview_path and Path(clip.preview_path).is_file()
                and clip.thumbnail_path and Path(clip.thumbnail_path).is_file()):
            progress(1.0, "Preview already up to date")
            return clip
        clip_dir(project.id, clip.id)
        try:
            render_from = 0.0
            if spec.motion_path and not Path(spec.motion_path).is_file():
                # motion graphics layer first (HyperFrames, transparent), then the FFmpeg render overlays it
                await asyncio.to_thread(ensure_motion_overlay, clip, spec, token, sub_progress(progress, 0.0, 0.45))
                render_from = 0.45
            out = Path(await asyncio.to_thread(rendering.render, spec, token,
                                               sub_progress(progress, render_from, 0.95)))
            thumb = clip_dir(project.id, clip.id) / "thumb.jpg"
            t = min(1.0, max(0.0, (clip.end - clip.start) / 2))
            thumb = Path(await asyncio.to_thread(rendering.make_thumbnail, out, thumb, t))
        except AppError as exc:
            if exc.code != ErrorCode.CANCELLED and not _clip_exists(clip_id):
                # deleted by the user while rendering (its directory vanished under FFmpeg)
                with contextlib.suppress(OSError):
                    shutil.rmtree(clip_dir_path(project.id, clip_id))
                raise not_found("Clip", clip_id) from exc
            raise
        with session_scope() as s:
            fresh = s.get(Clip, clip_id)
            if fresh is None:  # deleted while rendering
                with contextlib.suppress(OSError):
                    shutil.rmtree(clip_dir_path(project.id, clip_id))
                raise not_found("Clip", clip_id)
            fresh.preview_path = str(out)
            fresh.preview_spec_hash = digest
            fresh.thumbnail_path = str(thumb)
            fresh.updated_at = utcnow()
            s.add(fresh)
            s.commit()
            s.refresh(fresh)
            project = s.get(Project, fresh.project_id) or project
        publish_clip(fresh, project)
        progress(1.0, "Preview ready")
        return fresh


class PreviewsStage(Stage):
    key = "previews"
    label = "Rendering previews"

    async def run(self, ctx: PipelineContext) -> None:
        ids = list(ctx.created_clip_ids)
        if not ids:
            raise StageSkipped("No clips to render")
        n = len(ids)
        failures: list[AppError] = []
        for i, clip_id in enumerate(ids):
            ctx.token.raise_if_cancelled()

            def _prog(fraction: float, _msg: str = "", i: int = i) -> None:
                ctx.progress((i + fraction) / n, f"Rendering preview {i + 1}/{n}")

            try:
                await render_clip_preview(clip_id, ctx.token, _prog, skip_if_fresh=True)
            except AppError as exc:
                _reraise_if_cancel(exc, ctx.token)
                if exc.code == ErrorCode.NOT_FOUND:  # clip deleted by the user meanwhile
                    continue
                failures.append(exc)
                _warn(ctx, f"Preview {i + 1}/{n} failed: {exc.message}", clip_id=clip_id)
        if failures and len(failures) == n:
            raise failures[0]
        if failures:
            existing = list(load_project(ctx.project_id).analysis_warnings or [])
            update_project(ctx.project_id,
                           analysis_warnings=[*existing, *(f"Preview failed: {e.message}" for e in failures)])
        ctx.progress(1.0, f"{n - len(failures)}/{n} previews rendered")


# --------------------------------------------------------------------------- registry
PIPELINE_STAGES: list[Callable[[], Stage]] = [
    MetadataStage, ImportStage, AudioStage, TranscribeStage, ScenesStage, AnalyzeStage, SelectStage, PreviewsStage,
]


def build_pipeline() -> list[Stage]:
    return [factory() for factory in PIPELINE_STAGES]


def upload_path_for(project: Project) -> Path | None:
    if not project.upload_id:
        return None
    with session_scope() as s:
        upload = s.get(Upload, project.upload_id)
    return Path(upload.path) if upload else None
