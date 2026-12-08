"""Orchestrator + stages with fake services: full pipeline, cache reuse, reanalyze, LLM fallback, preview, export."""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlmodel import select

from app.core.events import bus
from app.core.paths import cache_dir, uploads_dir
from app.db import session_scope
from app.models.tables import Clip, Job, Project, Upload
from app.pipeline.orchestrator import PipelineRunner, _output_files
from app.schemas.common import JobKind, JobStatus, ProjectStatus
from app.schemas.media import RightsConfirmation
from app.schemas.settings import GenerationSettings
from app.services.clips import clip_to_read
from app.services.jobs import JobManager, set_job_manager
from tests.app_helpers import await_until, job_status

if TYPE_CHECKING:
    from tests.app_fakes import FakeState

pytest_plugins = ["tests.app_fakes"]

pytestmark = pytest.mark.usefixtures("app_env")

STAGES = ["metadata", "import", "audio", "transcribe", "scenes", "analyze", "select", "previews"]


def make_upload_project(settings: GenerationSettings | None = None, content: bytes = b"VIDEO" * 100) -> str:
    with session_scope() as s:
        up = Upload(filename="My Clip.mp4", path="")
        folder = uploads_dir(up.id)
        path = folder / "My Clip.mp4"
        path.write_bytes(content)
        up.path = str(path)
        s.add(up)
        p = Project(source_type="local", upload_id=up.id, title="Untitled",
                    settings=(settings or GenerationSettings()).model_dump(mode="json"),
                    rights_confirmation=RightsConfirmation(confirmed=True, basis="own_content").model_dump())
        s.add(p)
        s.commit()
        up.project_id = p.id
        s.add(up)
        s.commit()
        return p.id


def get_job(job_id: str) -> Job:
    with session_scope() as s:
        j = s.get(Job, job_id)
        assert j is not None
        return j


def get_project(pid: str) -> Project:
    with session_scope() as s:
        p = s.get(Project, pid)
        assert p is not None
        return p


def clips_of(pid: str) -> list[Clip]:
    with session_scope() as s:
        return list(s.exec(select(Clip).where(Clip.project_id == pid).order_by(Clip.rank)).all())


async def start() -> JobManager:
    bus.bind_loop(asyncio.get_running_loop())
    m = JobManager(runner=PipelineRunner())
    set_job_manager(m)
    await m.start()
    return m


async def run_job(m: JobManager, kind: JobKind, pid: str | None, payload: dict[str, Any] | None = None,
                  until: tuple[str, ...] = ("succeeded", "failed", "needs_attention", "cancelled")) -> Job:
    job = m.enqueue(kind, pid, payload or {})
    await await_until(lambda: job_status(job.id) in until, timeout=15)
    return get_job(job.id)


async def test_full_pipeline_creates_clips_with_previews(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == "succeeded", job.error
        assert [s["key"] for s in job.stages] == STAGES
        assert all(s["status"] == "done" for s in job.stages)
        assert job.progress == 1.0
        p = get_project(pid)
        assert p.status == ProjectStatus.READY.value
        assert p.title == "My Clip" and p.media_key and p.media_path and Path(p.media_path).is_file()
        assert p.transcript_language == "en" and p.has_speech is True and p.selection_mode == "ai"
        assert p.thumbnail_path and Path(p.thumbnail_path).is_file()
        clips = clips_of(pid)
        assert len(clips) == 2 and job.result["clip_count"] == 2
        for c in clips:
            assert c.preview_path and Path(c.preview_path).is_file()
            assert c.thumbnail_path and Path(c.thumbnail_path).is_file()
            assert c.subtitle_track and c.subtitle_track["cues"]
            assert c.attribution_text.startswith("“My Clip”")
            read = clip_to_read(c, p)
            assert read.preview_stale is False
            assert read.preview_url and read.preview_url.startswith(f"/api/media/clips/{c.id}/preview?v=")
        assert fake_services.calls["transcribe"] == 1
    finally:
        await m.stop()


async def test_retry_reuses_cache(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == "succeeded"
        job2 = await run_job(m, JobKind.PIPELINE, pid)
        assert job2.status == "succeeded"
        for name in ("transcribe", "extract_audio", "proxy", "analyze_content", "import_local"):
            assert fake_services.calls[name] == 1, name
        assert len(clips_of(pid)) == 2  # previous proposals replaced, not duplicated
    finally:
        await m.stop()


async def test_reanalyze_uses_cache_or_prepends_missing_stages(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        await run_job(m, JobKind.PIPELINE, pid)
        old_ids = {c.id for c in clips_of(pid)}
        with session_scope() as s:
            p = s.get(Project, pid)
            assert p is not None
            p.instructions = "only the funny parts"
            s.add(p)
            s.commit()
        job = await run_job(m, JobKind.REANALYZE, pid, {"replace_existing": True})
        assert job.status == "succeeded"
        assert [s["key"] for s in job.stages] == ["analyze", "select", "previews"]
        assert fake_services.calls["analyze_content"] == 2  # instructions changed → new fingerprint
        new_ids = {c.id for c in clips_of(pid)}
        assert new_ids and not (new_ids & old_ids)

        shutil.rmtree(cache_dir(get_project(pid).media_key or ""))
        job = await run_job(m, JobKind.REANALYZE, pid, {"replace_existing": True})
        assert job.status == "succeeded"
        assert [s["key"] for s in job.stages] == ["audio", "transcribe", "scenes", "analyze", "select", "previews"]
    finally:
        await m.stop()


async def test_llm_unavailable_needs_attention_then_signals_only(fake_services: FakeState) -> None:
    fake_services.llm_available = False
    m = await start()
    try:
        pid = make_upload_project()
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == JobStatus.NEEDS_ATTENTION.value
        assert job.current_stage == "analyze" and job.error["code"] == "model_not_installed"
        assert get_project(pid).status == ProjectStatus.PROCESSING.value
        m.continue_without_llm(job.id)
        await await_until(lambda: job_status(job.id) == "succeeded", timeout=15)
        assert fake_services.seen_llm[-1] is None
        assert get_project(pid).selection_mode == "signals_only"
        assert {c.origin for c in clips_of(pid)} == {"signals"}
        assert fake_services.calls["transcribe"] == 1  # earlier stages came from cache
    finally:
        await m.stop()


async def test_no_audio_skips_audio_and_transcription(fake_services: FakeState) -> None:
    fake_services.has_audio = False
    m = await start()
    try:
        pid = make_upload_project()
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == "succeeded", job.error
        st = {s["key"]: s["status"] for s in job.stages}
        assert st["audio"] == "skipped" and st["transcribe"] == "skipped"
        assert all(c.subtitle_track is None and not c.subtitles_enabled for c in clips_of(pid))
        p = get_project(pid)
        assert p.has_speech is False and any("no audio track" in w for w in p.analysis_warnings or [])
    finally:
        await m.stop()


async def test_subtitle_translation_when_language_differs(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project(GenerationSettings(subtitle_language="es"))
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == "succeeded"
        tracks = [c.subtitle_track for c in clips_of(pid)]
        assert all(t and t["language"] == "es" and t["translated_from"] == "en" for t in tracks)
    finally:
        await m.stop()


async def test_cancelled_reanalysis_keeps_previous_proposals(
    fake_services: FakeState, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        await run_job(m, JobKind.PIPELINE, pid)
        old_ids = {c.id for c in clips_of(pid)}
        assert old_ids
        with session_scope() as s:
            p = s.get(Project, pid)
            assert p is not None
            p.settings = GenerationSettings(subtitle_language="es").model_dump(mode="json")
            s.add(p)
            s.commit()
        started = asyncio.Event()

        async def slow_translate(track: Any, target: str, llm: Any, model: str, token: Any = None) -> Any:
            started.set()
            await asyncio.sleep(30)
            return track

        monkeypatch.setattr(sys.modules["app.services.subtitles"], "translate_track", slow_translate)
        job = m.enqueue(JobKind.REANALYZE, pid, {"replace_existing": True})
        await asyncio.wait_for(started.wait(), timeout=10)
        res = await m.cancel(job.id)
        assert res.status == "cancelled"
        assert {c.id for c in clips_of(pid)} == old_ids  # nothing deleted, nothing half-inserted
        assert get_project(pid).status == ProjectStatus.READY.value
    finally:
        await m.stop()


async def test_preview_renders_of_one_clip_are_serialized(
    fake_services: FakeState, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from app.core.proc import CancelToken
    from app.pipeline.stages import render_clip_preview

    m = await start()
    try:
        pid = make_upload_project()
        await run_job(m, JobKind.PIPELINE, pid)
        clip = clips_of(pid)[0]
        rd = sys.modules["app.services.rendering"]
        original = rd.render
        active, peak, guard = [0], [0], threading.Lock()

        def tracking_render(spec: Any, token: Any = None, progress: Any = None) -> Any:
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.15)
                return original(spec, token)
            finally:
                with guard:
                    active[0] -= 1

        monkeypatch.setattr(rd, "render", tracking_render)
        token = CancelToken()
        noop = lambda *_a: None  # noqa: E731
        # pipeline stage (skips when fresh) racing a PREVIEW job for the same clip
        await asyncio.gather(render_clip_preview(clip.id, token, noop),
                             render_clip_preview(clip.id, token, noop, skip_if_fresh=True))
        assert peak[0] == 1  # never two FFmpeg renders of the same clip at once
        assert fake_services.calls["render"] >= 1
    finally:
        await m.stop()


async def test_rights_not_confirmed_fails_metadata(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        with session_scope() as s:
            p = s.get(Project, pid)
            assert p is not None
            p.rights_confirmation = None
            s.add(p)
            s.commit()
        job = await run_job(m, JobKind.PIPELINE, pid)
        assert job.status == "failed" and job.error["code"] == "rights_not_confirmed"
        assert job.stages[0]["status"] == "failed"
        assert get_project(pid).status == ProjectStatus.FAILED.value
    finally:
        await m.stop()


async def test_preview_job_and_cancel(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        await run_job(m, JobKind.PIPELINE, pid)
        clip = clips_of(pid)[0]
        job = await run_job(m, JobKind.PREVIEW, pid, {"clip_id": clip.id})
        assert job.status == "succeeded" and job.result["clip_id"] == clip.id
        fake_services.render_delay_s = 30
        job = m.enqueue(JobKind.PREVIEW, pid, {"clip_id": clip.id})
        await await_until(lambda: get_job(job.id).current_stage == "preview")
        t0 = time.monotonic()
        res = await m.cancel(job.id)
        assert res.status == "cancelled" and time.monotonic() - t0 < 2
    finally:
        await m.stop()


async def test_export_requires_review_and_marks_exported(fake_services: FakeState) -> None:
    m = await start()
    try:
        pid = make_upload_project()
        await run_job(m, JobKind.PIPELINE, pid)
        c1, c2 = clips_of(pid)
        job = await run_job(m, JobKind.EXPORT, pid, {"clip_ids": [c1.id]})
        assert job.status == "failed" and job.error["code"] == "not_reviewed"
        with session_scope() as s:
            for c in s.exec(select(Clip).where(Clip.project_id == pid)).all():
                c.reviewed = True
                s.add(c)
            s.commit()
        job = await run_job(m, JobKind.EXPORT, pid, {"clip_ids": [c1.id, c2.id]})
        assert job.status == "succeeded", job.error
        assert [s["key"] for s in job.stages] == [f"export:{c1.id}", f"export:{c2.id}"]
        assert len(job.result["clips"]) == 2 and len(job.result["files"]) == 4
        for c in clips_of(pid):
            assert c.status == "exported" and c.exported_at and c.export_path and Path(c.export_path).is_file()
    finally:
        await m.stop()


def test_output_files_from_dataclass_dict_and_path(tmp_path: Path) -> None:
    from dataclasses import dataclass, field

    @dataclass
    class Out:
        video_path: Path
        srt_path: Path | None
        metadata_path: Path
        files: list[Path] = field(default_factory=list)

    v, files = _output_files(Out(tmp_path / "a.mp4", None, tmp_path / "a.json", [tmp_path / "a.mp4"]))
    assert v == str(tmp_path / "a.mp4") and files == [str(tmp_path / "a.mp4"), str(tmp_path / "a.json")]
    v, files = _output_files({"video_path": "x.mp4"})
    assert v == "x.mp4" and files == ["x.mp4"]
    v, _ = _output_files(tmp_path / "b.mp4")
    assert v == str(tmp_path / "b.mp4")


def test_plan_stages() -> None:
    r = PipelineRunner()
    assert [k for k, _ in r.plan_stages(JobKind.PIPELINE, {})] == STAGES
    assert [k for k, _ in r.plan_stages(JobKind.REANALYZE, {})] == ["analyze", "select", "previews"]
    assert r.plan_stages(JobKind.PREVIEW, {}) == [("preview", "Rendering preview")]
    assert [k for k, _ in r.plan_stages(JobKind.EXPORT, {"clip_ids": ["a", "b"]})] == ["export:a", "export:b"]
