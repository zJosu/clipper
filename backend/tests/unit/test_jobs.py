"""JobManager: lifecycle, lanes, cancellation, needs-attention, retry, throttling and restart recovery."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.core.events import bus
from app.core.paths import tmp_root
from app.db import session_scope
from app.models.tables import Job, Project
from app.schemas.common import JobKind, JobStatus, ProjectStatus, StageStatus
from app.services.jobs import JobHandle, JobManager, set_job_manager
from tests.app_helpers import await_until, job_status

pytest_plugins = ["tests.app_fakes"]

pytestmark = pytest.mark.usefixtures("app_env")


class FakeRunner:
    """Configurable runner: each stage either finishes quickly, blocks in a thread or raises."""

    def __init__(self, stages: list[str] | None = None) -> None:
        self.stages = stages or ["one", "two", "three"]
        self.block_stage: str | None = None
        self.fail: dict[str, AppError] = {}
        self.runs: list[dict[str, Any]] = []
        self.progress_updates = 0
        self.concurrent = 0
        self.max_concurrent = 0

    def plan_stages(self, kind: JobKind, payload: dict[str, Any]) -> list[tuple[str, str]]:
        return [(s, s.title()) for s in self.stages]

    async def run(self, handle: JobHandle) -> dict[str, Any]:
        self.runs.append(dict(handle.payload))
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            handle.set_stages(self.plan_stages(handle.kind, handle.payload))
            (tmp_root() / handle.job_id).mkdir(parents=True, exist_ok=True)
            for key in self.stages:
                handle.start_stage(key)
                skip = (handle.payload.get("options") or {}).get("skip_llm")
                if key in self.fail and not skip:
                    err = self.fail[key]
                    handle.finish_stage(key, StageStatus.FAILED, err.message, error=err)
                    raise err
                if key == self.block_stage:
                    await asyncio.to_thread(self._block, handle)
                else:
                    prog = handle.progress_fn(key)
                    for i in range(1, 6):
                        prog(i / 5, f"{key} {i}/5")
                        self.progress_updates += 1
                    await asyncio.sleep(0.01)
                handle.finish_stage(key, StageStatus.DONE)
            return {"ok": True, "skip_llm": bool((handle.payload.get("options") or {}).get("skip_llm"))}
        finally:
            self.concurrent -= 1

    @staticmethod
    def _block(handle: JobHandle) -> None:
        for _ in range(3000):  # ~60 s unless cancelled
            handle.token.raise_if_cancelled()
            time.sleep(0.02)


def make_project(status: str = ProjectStatus.DRAFT.value) -> str:
    with session_scope() as s:
        p = Project(source_type="local", title="P", status=status)
        s.add(p)
        s.commit()
        return p.id


def load_job(job_id: str) -> Job:
    with session_scope() as s:
        job = s.get(Job, job_id)
        assert job is not None
        return job


def project_status(pid: str) -> str:
    with session_scope() as s:
        p = s.get(Project, pid)
        assert p is not None
        return p.status


async def start_manager(runner: FakeRunner) -> JobManager:
    bus.bind_loop(asyncio.get_running_loop())
    m = JobManager(runner=runner)
    set_job_manager(m)
    await m.start()
    return m


async def test_lifecycle_queued_running_succeeded() -> None:
    runner = FakeRunner()
    m = await start_manager(runner)
    q = bus.subscribe()
    try:
        pid = make_project()
        job = m.enqueue(JobKind.PIPELINE, pid, {"x": 1}, title="t")
        assert job.status == JobStatus.QUEUED.value
        assert [s["key"] for s in job.stages] == ["one", "two", "three"]
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
        final = load_job(job.id)
        assert final.progress == 1.0
        assert all(s["status"] == "done" for s in final.stages)
        assert final.result["ok"] is True
        assert final.started_at is not None and final.finished_at is not None
        assert project_status(pid) == ProjectStatus.READY.value
        seen: list[str] = []
        while not q.empty():
            ev = q.get_nowait()
            if ev["type"] == "job.updated":
                seen.append(ev["data"]["status"])
        assert seen[0] == "queued" and "running" in seen and seen[-1] == "succeeded"
    finally:
        bus.unsubscribe(q)
        await m.stop()


async def test_progress_is_measured_and_overall_monotonic() -> None:
    runner = FakeRunner(stages=["a", "b"])
    m = await start_manager(runner)
    q = bus.subscribe()
    try:
        job = m.enqueue(JobKind.PREVIEW, None, {}, title="t")
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
        values = []
        while not q.empty():
            ev = q.get_nowait()
            if ev["type"] == "job.updated" and ev["data"]["id"] == job.id:
                values.append(ev["data"]["progress"])
        assert values == sorted(values)
        assert values[-1] == 1.0
    finally:
        bus.unsubscribe(q)
        await m.stop()


async def test_cancel_running_job_is_fast_and_cleans_tmp() -> None:
    runner = FakeRunner()
    runner.block_stage = "two"
    m = await start_manager(runner)
    try:
        pid = make_project()
        job = m.enqueue(JobKind.PIPELINE, pid, {})
        await await_until(lambda: load_job(job.id).current_stage == "two")
        assert (tmp_root() / job.id).exists()
        t0 = time.monotonic()
        cancelled = await m.cancel(job.id)
        assert time.monotonic() - t0 < 2.0
        assert cancelled.status == JobStatus.CANCELLED.value
        assert not (tmp_root() / job.id).exists()
        stages = {s["key"]: s["status"] for s in cancelled.stages}
        assert stages["one"] == "done" and stages["two"] == "cancelled"
        assert project_status(pid) == ProjectStatus.CANCELLED.value
        assert not m.is_running(job.id)
    finally:
        await m.stop()


async def test_cancel_queued_job_immediately_and_lane_limit() -> None:
    runner = FakeRunner()
    runner.block_stage = "one"
    m = await start_manager(runner)
    try:
        p1, p2 = make_project(), make_project()
        j1 = m.enqueue(JobKind.PIPELINE, p1, {})
        j2 = m.enqueue(JobKind.PIPELINE, p2, {})
        await await_until(lambda: job_status(j1.id) == JobStatus.RUNNING.value)
        await asyncio.sleep(0.1)
        assert job_status(j2.id) == JobStatus.QUEUED.value  # max_pipeline_jobs = 1
        # the render lane is independent
        j3 = m.enqueue(JobKind.EXPORT, None, {})
        await await_until(lambda: job_status(j3.id) == JobStatus.RUNNING.value)
        c2 = await m.cancel(j2.id)
        assert c2.status == JobStatus.CANCELLED.value
        assert project_status(p2) == ProjectStatus.CANCELLED.value
        await m.cancel(j1.id)
        await m.cancel(j3.id)
        with pytest.raises(AppError) as exc:
            await m.cancel(j1.id)
        assert exc.value.code == ErrorCode.CONFLICT
        assert runner.max_concurrent <= 2
    finally:
        await m.stop()


async def test_needs_attention_then_continue_without_llm() -> None:
    runner = FakeRunner(stages=["metadata", "analyze", "select"])
    runner.fail["analyze"] = AppError(ErrorCode.MODEL_NOT_INSTALLED, "model missing", recoverable=True)
    m = await start_manager(runner)
    try:
        pid = make_project()
        job = m.enqueue(JobKind.PIPELINE, pid, {})
        await await_until(lambda: job_status(job.id) == JobStatus.NEEDS_ATTENTION.value)
        paused = load_job(job.id)
        assert paused.error is not None and paused.error["code"] == "model_not_installed"
        assert paused.error["recoverable"] is True
        assert project_status(pid) == ProjectStatus.PROCESSING.value
        resumed = m.continue_without_llm(job.id)
        assert resumed.status == JobStatus.QUEUED.value and resumed.attempts == 1
        assert resumed.payload["options"]["skip_llm"] is True
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
        assert load_job(job.id).result["skip_llm"] is True
        assert project_status(pid) == ProjectStatus.READY.value
    finally:
        await m.stop()


async def test_llm_error_outside_analyze_fails_recoverable_and_retry() -> None:
    runner = FakeRunner(stages=["import", "render"])
    runner.fail["render"] = AppError(ErrorCode.FFMPEG_FAILED, "boom", recoverable=True)
    m = await start_manager(runner)
    try:
        pid = make_project()
        job = m.enqueue(JobKind.PIPELINE, pid, {})
        await await_until(lambda: job_status(job.id) == JobStatus.FAILED.value)
        failed = load_job(job.id)
        assert failed.error["code"] == "ffmpeg_failed" and failed.error["recoverable"] is True
        assert project_status(pid) == ProjectStatus.FAILED.value
        with pytest.raises(AppError):
            m.continue_without_llm(job.id)  # only for needs_attention
        del runner.fail["render"]
        retried = m.retry(job.id)
        assert retried.attempts == 1
        # completed stages are kept as done while queued; failed ones reset
        st = {s["key"]: s["status"] for s in retried.stages}
        assert st == {"import": "done", "render": "pending"}
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
        with pytest.raises(AppError) as exc:
            m.retry(job.id)
        assert exc.value.code == ErrorCode.CONFLICT
    finally:
        await m.stop()


async def test_unexpected_exception_becomes_internal_error() -> None:
    class Crash(FakeRunner):
        async def run(self, handle: JobHandle) -> dict[str, Any]:
            raise RuntimeError("kaboom")

    m = await start_manager(Crash())
    try:
        job = m.enqueue(JobKind.PREVIEW, None, {})
        await await_until(lambda: job_status(job.id) == JobStatus.FAILED.value)
        assert load_job(job.id).error["code"] == "internal_error"
    finally:
        await m.stop()


async def test_progress_from_threads_is_throttled() -> None:
    class Spammy(FakeRunner):
        async def run(self, handle: JobHandle) -> dict[str, Any]:
            handle.set_stages([("s", "S")])
            handle.start_stage("s")
            prog = handle.progress_fn("s")

            def spam() -> None:
                for i in range(2000):
                    prog(i / 2000, "")
                    if i % 100 == 0:
                        time.sleep(0.05)  # ~1 s total

            threads = [threading.Thread(target=spam) for _ in range(3)]
            for t in threads:
                t.start()
            await asyncio.to_thread(lambda: [t.join() for t in threads])
            handle.finish_stage("s", StageStatus.DONE)
            return {}

    m = await start_manager(Spammy())
    q = bus.subscribe()
    try:
        t0 = time.monotonic()
        job = m.enqueue(JobKind.PREVIEW, None, {})
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
        elapsed = time.monotonic() - t0
        events = 0
        while not q.empty():
            ev = q.get_nowait()
            if ev["type"] == "job.updated" and ev["data"]["id"] == job.id:
                events += 1
        # throttled updates ≤ 4/s + a handful of immediate state transitions
        assert events <= 4 * elapsed + 8, (events, elapsed)
    finally:
        bus.unsubscribe(q)
        await m.stop()


async def test_restart_recovery_requeues_running_jobs() -> None:
    pid = make_project(ProjectStatus.PROCESSING.value)
    with session_scope() as s:
        job = Job(kind=JobKind.PIPELINE.value, project_id=pid, status=JobStatus.RUNNING.value,
                  stages=[{"key": "one", "label": "One", "status": "done", "progress": 1.0},
                          {"key": "two", "label": "Two", "status": "running", "progress": 0.4}])
        s.add(job)
        s.commit()
        job_id = job.id
    stale_tmp = tmp_root() / "leftover"
    stale_tmp.mkdir(parents=True)
    runner = FakeRunner()
    m = await start_manager(runner)
    try:
        assert not stale_tmp.exists()  # tmp root cleaned on startup
        await await_until(lambda: job_status(job_id) == JobStatus.SUCCEEDED.value)
        final = load_job(job_id)
        assert final.attempts == 1
        assert project_status(pid) == ProjectStatus.READY.value
    finally:
        await m.stop()


async def test_recovery_stops_auto_resuming_a_crash_looping_job() -> None:
    from app.services.jobs import CRASH_RESUMES_KEY, MAX_CRASH_RESUMES

    pid = make_project(ProjectStatus.PROCESSING.value)
    with session_scope() as s:
        job = Job(kind=JobKind.PIPELINE.value, project_id=pid, status=JobStatus.RUNNING.value,
                  payload={CRASH_RESUMES_KEY: MAX_CRASH_RESUMES})
        s.add(job)
        s.commit()
        job_id = job.id
    m = await start_manager(FakeRunner())
    try:
        await asyncio.sleep(0.1)
        j = load_job(job_id)
        assert j.status == JobStatus.INTERRUPTED.value
        assert j.error["code"] == "interrupted" and j.error["details"]["crashes"] == MAX_CRASH_RESUMES + 1
        assert "retry it manually" in j.error["message"].lower()
        m.retry(job_id)  # a manual retry still works and resets the budget
        await await_until(lambda: job_status(job_id) == JobStatus.SUCCEEDED.value)
        assert CRASH_RESUMES_KEY not in (load_job(job_id).payload or {})
    finally:
        await m.stop()


async def test_recovery_without_auto_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("CLIPPER_AUTO_RESUME", "false")
    get_settings.cache_clear()
    pid = make_project(ProjectStatus.PROCESSING.value)
    with session_scope() as s:
        job = Job(kind=JobKind.PIPELINE.value, project_id=pid, status=JobStatus.RUNNING.value)
        s.add(job)
        s.commit()
        job_id = job.id
    m = await start_manager(FakeRunner())
    try:
        await asyncio.sleep(0.1)
        j = load_job(job_id)
        assert j.status == JobStatus.INTERRUPTED.value
        assert j.error["code"] == "interrupted"
        assert project_status(pid) == ProjectStatus.INTERRUPTED.value
        m.retry(job_id)
        await await_until(lambda: job_status(job_id) == JobStatus.SUCCEEDED.value)
    finally:
        await m.stop()


async def test_stop_interrupts_running_and_next_start_resumes() -> None:
    runner = FakeRunner()
    runner.block_stage = "two"
    m = await start_manager(runner)
    pid = make_project()
    job = m.enqueue(JobKind.PIPELINE, pid, {})
    await await_until(lambda: load_job(job.id).current_stage == "two")
    await m.stop()
    j = load_job(job.id)
    assert j.status == JobStatus.INTERRUPTED.value
    assert j.error["details"]["resume"] is True
    runner2 = FakeRunner()
    m2 = await start_manager(runner2)
    try:
        await await_until(lambda: job_status(job.id) == JobStatus.SUCCEEDED.value)
    finally:
        await m2.stop()


async def test_ml_lock_is_a_single_slot_semaphore() -> None:
    m = await start_manager(FakeRunner())
    try:
        async with m.ml_lock:
            assert m.ml_lock.locked()
        assert not m.ml_lock.locked()
    finally:
        await m.stop()


def test_tmp_root_path_is_under_data_dir(app_env: Path) -> None:
    assert tmp_root().is_relative_to(app_env)
