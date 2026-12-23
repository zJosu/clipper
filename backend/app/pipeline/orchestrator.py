"""Runs jobs: the 8-stage PIPELINE, REANALYZE (analyze → select → previews), PREVIEW and EXPORT.

The :class:`PipelineRunner` implements the ``JobRunner`` protocol of :mod:`app.services.jobs`. It keeps
``StageState`` bookkeeping through the ``JobHandle``, checks cancellation between stages, uses a per-job tmp dir
(``job_tmp_dir``) and leaves final job/project status to the JobManager (READY / FAILED / CANCELLED…).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.core.errors import AppError, ErrorCode, not_found
from app.core.paths import exports_dir, job_tmp_dir, slugify
from app.db import session_scope
from app.logging_setup import ctx as log_ctx
from app.models.tables import Clip, Project, utcnow
from app.pipeline.base import PipelineContext, Stage, StageSkipped
from app.pipeline.stages import (
    AnalyzeStage,
    AudioStage,
    ImportStage,
    MetadataStage,
    PreviewsStage,
    ScenesStage,
    SelectStage,
    TranscribeStage,
    build_pipeline,
    load_project,
    render_clip_preview,
    upload_path_for,
)
from app.schemas.analysis import ClipScores
from app.schemas.common import ClipStatus, JobKind, StageStatus
from app.schemas.editing import ExportSettings, ReframePlan, SubtitleStyle, SubtitleTrack
from app.services.clips import (
    clip_brand,
    clip_motion,
    clip_overlays,
    clip_segments,
    clip_zooms,
    effective_config,
    filler_render_fields,
    load_audio_signals,
    project_media_info,
    project_settings,
    project_source_ranges,
    publish_clip,
    style_for_filler,
    svc,
    translate_clip_subtitles,
)
from app.services.jobs import JobHandle

log = logging.getLogger(__name__)

PREVIEW_STAGE = ("preview", "Rendering preview")


def _export_stage_key(clip_id: str) -> str:
    return f"export:{clip_id}"


def _publish_runner() -> Any:
    from app.services.publish import PublishTextsRunner

    return PublishTextsRunner()


class PipelineRunner:
    """Production ``JobRunner``. ``publish_texts`` jobs are delegated to ``services.publish.PublishTextsRunner``
    (also registered in the JobManager by ``api/publish.py``)."""

    def plan_stages(self, kind: JobKind, payload: dict[str, Any]) -> list[tuple[str, str]]:
        if kind == JobKind.PUBLISH_TEXTS:
            planned: list[tuple[str, str]] = _publish_runner().plan_stages(kind, payload)
            return planned
        if kind == JobKind.PIPELINE:
            return [(st.key, st.label) for st in build_pipeline()]
        if kind == JobKind.REANALYZE:
            return [(st.key, st.label) for st in (AnalyzeStage(), SelectStage(), PreviewsStage())]
        if kind == JobKind.PREVIEW:
            return [PREVIEW_STAGE]
        if kind == JobKind.EXPORT:
            ids = list(payload.get("clip_ids") or [])
            return [(_export_stage_key(cid), f"Exporting clip {i + 1}/{len(ids)}") for i, cid in enumerate(ids)]
        raise AppError(ErrorCode.VALIDATION, f"Unknown job kind '{kind}'")

    async def run(self, handle: JobHandle) -> dict[str, Any]:
        if handle.kind == JobKind.PIPELINE:
            return await self._run_pipeline(handle, reanalyze=False)
        if handle.kind == JobKind.REANALYZE:
            return await self._run_pipeline(handle, reanalyze=True)
        if handle.kind == JobKind.PREVIEW:
            return await self._run_preview(handle)
        if handle.kind == JobKind.EXPORT:
            return await self._run_export(handle)
        if handle.kind == JobKind.PUBLISH_TEXTS:
            result: dict[str, Any] = await _publish_runner().run(handle)
            return result
        raise AppError(ErrorCode.VALIDATION, f"Unknown job kind '{handle.kind}'")

    # ------------------------------------------------------------------ pipeline / reanalyze
    def _context(self, handle: JobHandle, project: Project, tmp: Path) -> PipelineContext:
        options = dict(handle.payload.get("options") or {})
        options["replace_existing"] = bool(handle.payload.get("replace_existing", True))
        return PipelineContext(
            job_id=handle.job_id,
            project_id=project.id,
            token=handle.token,
            tmp_dir=tmp,
            settings=project_settings(project),
            instructions=project.instructions or "",
            source_url=project.source_url,
            upload_path=upload_path_for(project),
            media_key=project.media_key,
            options=options,
        )

    async def _run_pipeline(self, handle: JobHandle, *, reanalyze: bool) -> dict[str, Any]:
        if not handle.project_id:
            raise AppError(ErrorCode.VALIDATION, "Pipeline job without project")
        project = load_project(handle.project_id)
        with job_tmp_dir(handle.job_id) as tmp:
            ctx = self._context(handle, project, tmp)
            if reanalyze:
                stages = await self._reanalyze_plan(ctx)
            else:
                stages = build_pipeline()
            handle.set_stages([(st.key, st.label) for st in stages])
            for stage in stages:
                await run_stage(handle, stage, ctx)
        return {
            "clip_ids": ctx.created_clip_ids,
            "clip_count": len(ctx.created_clip_ids),
            "selection_mode": ctx.analysis.selection_mode if ctx.analysis else None,
            "warnings": ctx.warnings,
        }

    async def _reanalyze_plan(self, ctx: PipelineContext) -> list[Stage]:
        """analyze → select → previews, prepending earlier stages only when their cached artifacts are missing."""
        prereq: list[Any] = [MetadataStage(), ImportStage(), AudioStage(), TranscribeStage(), ScenesStage()]
        needed: list[Stage] = []
        for stage in prereq:
            if needed or not await stage.load_cached(ctx):
                # once a stage must run, the following ones run too (cheap: they are cache-first)
                needed.append(stage)
        if needed:
            log.info("reanalyze needs earlier stages", extra=log_ctx(job_id=ctx.job_id,
                                                                     stages=[s.key for s in needed]))
        return [*needed, AnalyzeStage(), SelectStage(), PreviewsStage()]

    # ------------------------------------------------------------------ preview
    async def _run_preview(self, handle: JobHandle) -> dict[str, Any]:
        clip_id = str(handle.payload.get("clip_id") or "")
        if not clip_id:
            raise AppError(ErrorCode.VALIDATION, "Preview job without clip_id")
        handle.set_stages([PREVIEW_STAGE])
        result: dict[str, Any] = {"clip_id": clip_id}

        async def _do(progress: Callable[[float, str], None]) -> None:
            # manual clips / re-trimmed clips may still carry source-language subtitles: translate them first
            if await translate_clip_subtitles(clip_id, handle.ml_lock, handle.token):
                progress(0.0, "Subtitles translated")
            clip = await render_clip_preview(clip_id, handle.token, progress)
            result["preview_path"] = clip.preview_path

        with job_tmp_dir(handle.job_id):
            await run_step(handle, PREVIEW_STAGE[0], _do)
        return result

    # ------------------------------------------------------------------ export
    async def _run_export(self, handle: JobHandle) -> dict[str, Any]:
        clip_ids = [str(c) for c in handle.payload.get("clip_ids") or []]
        if not clip_ids:
            raise AppError(ErrorCode.VALIDATION, "Export job without clips")
        override = handle.payload.get("settings")
        settings_override = ExportSettings.model_validate(override) if override else None
        handle.set_stages(self.plan_stages(JobKind.EXPORT, {"clip_ids": clip_ids}))
        exported: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        all_files: list[str] = []

        with job_tmp_dir(handle.job_id):
            for clip_id in clip_ids:
                handle.token.raise_if_cancelled()
                key = _export_stage_key(clip_id)

                async def _do(progress: Callable[[float, str], None], clip_id: str = clip_id) -> None:
                    out = await export_one(clip_id, settings_override, handle, progress)
                    exported.append(out)
                    all_files.extend(out["files"])

                try:
                    await run_step(handle, key, _do)
                except AppError as exc:
                    if handle.token.cancelled or exc.code == ErrorCode.CANCELLED:
                        raise
                    failed.append({"clip_id": clip_id, "error": exc.to_dict()})
                handle.set_result({"files": all_files, "clips": exported, "failed": failed})

        result = {"files": all_files, "clips": exported, "failed": failed}
        if failed:
            first = failed[0]["error"]
            raise AppError(
                ErrorCode(first["code"]) if first["code"] in ErrorCode._value2member_map_ else ErrorCode.INTERNAL,
                f"{len(failed)} of {len(clip_ids)} exports failed: {first['message']}",
                recoverable=True,
                details=result,
            )
        return result


# --------------------------------------------------------------------------- stage execution helpers
async def run_stage(handle: JobHandle, stage: Stage, ctx: PipelineContext) -> None:
    """Run one pipeline stage with StageState bookkeeping and cancellation checks."""

    async def _do(progress: Callable[[float, str], None]) -> None:
        ctx._progress = progress
        await stage.run(ctx)

    await run_step(handle, stage.key, _do)


async def run_step(
    handle: JobHandle,
    key: str,
    work: Callable[[Callable[[float, str], None]], Awaitable[None]],
) -> None:
    handle.token.raise_if_cancelled()
    handle.start_stage(key)
    t0 = time.monotonic()
    try:
        await work(handle.progress_fn(key))
    except StageSkipped as skip:
        handle.finish_stage(key, StageStatus.SKIPPED, skip.reason)
        log.info("stage skipped", extra=log_ctx(job_id=handle.job_id, stage=key, reason=skip.reason))
        return
    except asyncio.CancelledError:
        handle.finish_stage(key, StageStatus.CANCELLED, "Cancelled")
        raise
    except AppError as exc:
        if handle.token.cancelled or exc.code == ErrorCode.CANCELLED:
            handle.finish_stage(key, StageStatus.CANCELLED, "Cancelled")
        else:
            handle.finish_stage(key, StageStatus.FAILED, exc.message, error=exc)
            log.warning("stage failed", extra=log_ctx(job_id=handle.job_id, stage=key, code=exc.code.value,
                                                      error=exc.message))
        raise
    except Exception as exc:
        if handle.token.cancelled:
            handle.finish_stage(key, StageStatus.CANCELLED, "Cancelled")
            raise AppError(ErrorCode.CANCELLED, "Operation cancelled by the user", recoverable=True) from exc
        err = AppError(ErrorCode.INTERNAL, f"Unexpected error in '{key}': {exc}", recoverable=True,
                       details={"type": type(exc).__name__})
        handle.finish_stage(key, StageStatus.FAILED, err.message, error=err)
        log.exception("stage crashed", extra=log_ctx(job_id=handle.job_id, stage=key))
        raise err from exc
    handle.finish_stage(key, StageStatus.DONE)
    log.info("stage done", extra=log_ctx(job_id=handle.job_id, stage=key, seconds=round(time.monotonic() - t0, 2)))


# --------------------------------------------------------------------------- export of one clip
def _output_files(output: Any) -> tuple[str | None, list[str]]:
    """Extract the mp4 path and all produced files from the export service's ``ExportOutput``."""
    if hasattr(output, "model_dump"):
        data = output.model_dump()
    elif dataclasses.is_dataclass(output) and not isinstance(output, type):
        data = dataclasses.asdict(output)
    elif isinstance(output, dict):
        data = dict(output)
    else:
        data = {"video_path": output} if isinstance(output, str | Path) else dict(vars(output))
    video = next((str(data[k]) for k in ("video_path", "mp4_path", "video", "path", "output_path") if data.get(k)),
                 None)
    files: list[str] = []
    for k, v in data.items():
        if isinstance(v, str | Path) and v and (k.endswith("_path") or k in ("video", "path")):
            files.append(str(v))
        elif k == "files" and isinstance(v, list | tuple):
            files.extend(str(x) for x in v if x)
    if video and video not in files:
        files.insert(0, video)
    return video, list(dict.fromkeys(files))


async def export_one(
    clip_id: str,
    settings_override: ExportSettings | None,
    handle: JobHandle,
    progress: Callable[[float, str], None],
) -> dict[str, Any]:
    with session_scope() as s:
        clip = s.get(Clip, clip_id)
        if clip is None:
            raise not_found("Clip", clip_id)
        project = s.get(Project, clip.project_id)
        if project is None:
            raise not_found("Project", clip.project_id)
    if not clip.reviewed:
        raise AppError(ErrorCode.NOT_REVIEWED, f"Clip '{clip.title}' must be reviewed before exporting")
    info = project_media_info(project)
    es = settings_override or ExportSettings.model_validate(clip.export_settings or {})
    out_dir = exports_dir(project.id)  # export_clip checks free disk space itself
    attribution = project.attribution or {}
    confirmation = project.rights_confirmation or {}
    with session_scope() as s:
        prefer_hw = effective_config(s).prefer_hw_encoder

    segments = clip_segments(clip)
    multi = len(segments) > 1
    brand = clip_brand(clip, include_bumpers=True)
    export = svc("export")
    inp = export.ExportInput(
        clip_id=clip.id,
        title=clip.title,
        start=segments[0].start if not multi else clip.start,
        end=segments[0].end if not multi else clip.end,
        source=info,
        reframe=ReframePlan.model_validate(clip.reframe or {}),
        subtitle_track=SubtitleTrack.model_validate(clip.subtitle_track) if clip.subtitle_track else None,
        subtitle_style=style_for_filler(SubtitleStyle.model_validate(clip.subtitle_style or {}), clip),
        subtitles_enabled=clip.subtitles_enabled,
        volume=clip.volume,
        settings=es,
        audio_signals=load_audio_signals(project) if es.remove_silences and not multi else None,
        attribution_text=clip.attribution_text,
        creator_notes=clip.creator_notes,
        out_dir=out_dir,
        slug=slugify(clip.title),
        # optional metadata for the <name>.json sidecar
        project_id=project.id,
        description=clip.description,
        hashtags=list(clip.hashtags or []),
        scores=ClipScores.model_validate(clip.scores) if clip.scores else None,
        source_title=(project.source_metadata or {}).get("title") or project.title,
        source_url=project.source_url,
        source_author=project.author,
        license_label=attribution.get("license_label"),
        rights_basis=confirmation.get("basis"),
        prefer_hw_encoder=prefer_hw,
        # v2 composition: several segments → segments graph; one segment → v1 single range (+ silence removal)
        segments=segments if multi else None,
        overlays=clip_overlays(clip),
        zooms=clip_zooms(clip),
        watermark=brand.watermark,
        intro=brand.intro,
        outro=brand.outro,
        asset_paths=dict(brand.asset_paths or {}),
        source_ranges=project_source_ranges(project),
        filler_fields=await asyncio.to_thread(filler_render_fields, clip, generate=True),
        motion=clip_motion(clip),
    )
    output = await asyncio.to_thread(export.export_clip, inp, handle.token, progress)
    video, files = _output_files(output)
    if not video or not Path(video).is_file():
        raise AppError(ErrorCode.FFMPEG_FAILED, "The export did not produce a video file", recoverable=True)
    with session_scope() as s:
        fresh = s.get(Clip, clip_id)
        if fresh is None:
            raise not_found("Clip", clip_id)
        fresh.export_path = video
        fresh.status = ClipStatus.EXPORTED.value
        fresh.exported_at = utcnow()
        fresh.updated_at = utcnow()
        s.add(fresh)
        s.commit()
        s.refresh(fresh)
        project = s.get(Project, fresh.project_id) or project
    publish_clip(fresh, project)
    log.info("clip exported", extra=log_ctx(job_id=handle.job_id, clip_id=clip_id, video=video))
    return {"clip_id": clip_id, "video": video, "files": files}
