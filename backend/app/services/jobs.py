"""Persistent job queue with two lanes, measured progress, cancellation and restart recovery.

* **Pipeline lane** (``PIPELINE``, ``REANALYZE``): at most ``settings.max_pipeline_jobs`` concurrently, and never
  two jobs of the same project at once.
* **Render lane** (``PREVIEW``, ``EXPORT``): at most ``settings.max_render_jobs`` concurrently.
* ``ml_lock``: global semaphore so Whisper and the LLM never run at the same time (stages acquire it).

The queue lives in the ``jobs`` table; a dispatcher coroutine picks queued jobs in creation order. The actual
work is delegated to a :class:`JobRunner` (``app.pipeline.orchestrator.PipelineRunner`` in production) which
reports progress through a :class:`JobHandle`. Progress may be reported from worker threads: state is guarded by
a lock and DB writes + ``job.updated`` events are throttled to ≤ 4 per second per job, while state transitions
(stage start/finish, job status) are flushed immediately.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from sqlmodel import col, select

from app.config import get_settings
from app.core.errors import AppError, ErrorCode, not_found
from app.core.paths import tmp_root
from app.core.power import SleepGuard
from app.core.proc import CancelToken, ProgressFn
from app.db import session_scope
from app.logging_setup import ctx
from app.models.tables import Clip, Job, Project, utcnow
from app.schemas.api import ErrorInfo, StageState
from app.schemas.common import JobKind, JobStatus, ProjectStatus, StageStatus
from app.services.clips import effective_config, publish_job, set_project_status

log = logging.getLogger(__name__)

PIPELINE_KINDS = frozenset({JobKind.PIPELINE, JobKind.REANALYZE})
RENDER_KINDS = frozenset({JobKind.PREVIEW, JobKind.EXPORT})
# v2: LLM-only jobs (serialized with Whisper/LLM work by ``ml_lock``) run in their own lane, so they never block
# renders/exports nor the project's pipeline lane. Their runner is registered with ``register_job_handler``.
AI_KINDS = frozenset({JobKind.PUBLISH_TEXTS})
ACTIVE_STATUSES = frozenset({JobStatus.QUEUED, JobStatus.RUNNING})
RETRYABLE_STATUSES = frozenset(
    {JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.INTERRUPTED, JobStatus.NEEDS_ATTENTION}
)
ATTENTION_CODES = frozenset({ErrorCode.LLM_UNAVAILABLE, ErrorCode.MODEL_NOT_INSTALLED})
# A job found ``running`` at startup means the process died while running it (crash, OOM kill, kill -9). It is
# auto-resumed at most this many consecutive times; after that the user must retry it by hand, so a job that
# kills the backend cannot crash-loop it on every start.
MAX_CRASH_RESUMES = 2
CRASH_RESUMES_KEY = "_crash_resumes"
FLUSH_INTERVAL_S = 0.25  # ≤ 4 throttled writes/events per second per job


class JobRunner(Protocol):
    def plan_stages(self, kind: JobKind, payload: dict[str, Any]) -> list[tuple[str, str]]:
        """Stages ``(key, label)`` shown while the job is queued."""
        ...

    async def run(self, handle: JobHandle) -> dict[str, Any]:
        """Execute the job; return the ``result`` dict. Raise ``AppError`` on failure."""
        ...


def _now() -> datetime:
    return utcnow()


# v2: runners of job kinds handled outside the pipeline runner (registered by their feature module at import).
_EXTRA_RUNNERS: dict[JobKind, JobRunner] = {}


def register_job_handler(kind: JobKind, runner: JobRunner) -> None:
    """Route jobs of ``kind`` to ``runner`` (its ``plan_stages`` / ``run``) instead of the pipeline runner."""
    _EXTRA_RUNNERS[kind] = runner


@dataclass
class _Active:
    job_id: str
    kind: JobKind
    project_id: str | None
    token: CancelToken
    stages: list[StageState] = field(default_factory=list)
    current_stage: str | None = None
    message: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_flush: float = 0.0
    timer: asyncio.TimerHandle | None = None

    def overall(self) -> float:
        if not self.stages:
            return 0.0
        total = 0.0
        for st in self.stages:
            if st.status in (StageStatus.DONE, StageStatus.SKIPPED):
                total += 1.0
            elif st.status == StageStatus.RUNNING:
                total += st.progress
        return max(0.0, min(1.0, total / len(self.stages)))


class JobHandle:
    """What a running job sees: payload, cancel token, ``ml_lock`` and progress reporting."""

    def __init__(self, manager: JobManager, active: _Active, payload: dict[str, Any], attempts: int) -> None:
        self._m = manager
        self._a = active
        self.job_id = active.job_id
        self.kind = active.kind
        self.project_id = active.project_id
        self.payload = payload
        self.attempts = attempts
        self.token = active.token

    @property
    def ml_lock(self) -> asyncio.Semaphore:
        return self._m.ml_lock

    @property
    def current_stage(self) -> str | None:
        return self._a.current_stage

    def set_stages(self, stages: list[tuple[str, str]]) -> None:
        with self._a.lock:
            self._a.stages = [StageState(key=k, label=lbl) for k, lbl in stages]
            self._a.current_stage = None
        self._m._request_flush(self.job_id, immediate=True)

    def _find(self, key: str) -> StageState:
        for st in self._a.stages:
            if st.key == key:
                return st
        raise KeyError(f"unknown stage '{key}'")

    def start_stage(self, key: str, message: str = "") -> None:
        with self._a.lock:
            st = self._find(key)
            st.status = StageStatus.RUNNING
            st.progress = 0.0
            st.message = message
            st.error = None
            st.started_at = _now()
            st.finished_at = None
            self._a.current_stage = key
            self._a.message = message or st.label
        self._m._request_flush(self.job_id, immediate=True)

    def stage_progress(self, key: str, fraction: float, message: str = "") -> None:
        """Thread-safe; throttled."""
        with self._a.lock:
            st = self._find(key)
            if st.status != StageStatus.RUNNING:
                return
            st.progress = max(st.progress, max(0.0, min(1.0, fraction)))  # monotonic within a stage
            if message:
                st.message = message
                self._a.message = message
        self._m._request_flush(self.job_id, immediate=False)

    def progress_fn(self, key: str) -> ProgressFn:
        def _fn(fraction: float, message: str = "") -> None:
            self.stage_progress(key, fraction, message)

        return _fn

    def finish_stage(
        self,
        key: str,
        status: StageStatus,
        message: str = "",
        error: AppError | None = None,
    ) -> None:
        with self._a.lock:
            st = self._find(key)
            st.status = status
            if status == StageStatus.DONE:
                st.progress = 1.0
            if message:
                st.message = message
            st.error = ErrorInfo(**error.to_dict()) if error else None
            st.finished_at = _now()
        self._m._request_flush(self.job_id, immediate=True)

    def set_message(self, message: str) -> None:
        with self._a.lock:
            self._a.message = message
        self._m._request_flush(self.job_id, immediate=False)

    def set_result(self, result: dict[str, Any]) -> None:
        with self._a.lock:
            self._a.result = dict(result)


class _Lane:
    def __init__(self, name: str, kinds: frozenset[JobKind], limit: int) -> None:
        self.name = name
        self.kinds = kinds
        self.limit = max(1, limit)
        self.running: set[str] = set()


class JobManager:
    def __init__(self, runner: JobRunner | None = None) -> None:
        settings = get_settings()
        self._runner = runner
        self._lanes = [
            _Lane("pipeline", PIPELINE_KINDS, settings.max_pipeline_jobs),
            _Lane("render", RENDER_KINDS, settings.max_render_jobs),
            _Lane("ai", AI_KINDS, 1),
        ]
        self._active: dict[str, _Active] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._dispatcher: asyncio.Task[None] | None = None
        self._stopping = False
        self._ml_lock: asyncio.Semaphore | None = None
        self._power = SleepGuard(settings.prevent_idle_sleep)

    # ------------------------------------------------------------------ lifecycle
    @property
    def ml_lock(self) -> asyncio.Semaphore:
        if self._ml_lock is None:
            self._ml_lock = asyncio.Semaphore(1)
        return self._ml_lock

    @property
    def runner(self) -> JobRunner:
        if self._runner is None:
            from app.pipeline.orchestrator import PipelineRunner

            self._runner = PipelineRunner()
        return self._runner

    async def start(self, *, recover: bool = True) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._ml_lock = asyncio.Semaphore(1)
        self._stopping = False
        self._clean_tmp_root()
        if recover:
            self.recover()
        self._dispatcher = asyncio.create_task(self._dispatch_loop(), name="job-dispatcher")
        self._wake.set()
        log.info("job manager started", extra=ctx(lanes={ln.name: ln.limit for ln in self._lanes}))

    async def stop(self, timeout: float = 10.0) -> None:
        """Cancel running jobs (they become ``interrupted`` and are resumed at next start when enabled)."""
        self._stopping = True
        tasks = []
        for active in list(self._active.values()):
            active.token.cancel()
            if active.task is not None:
                active.task.cancel()
                tasks.append(active.task)
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
        if self._dispatcher is not None:
            self._dispatcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dispatcher
        self._power.set_busy(False)
        log.info("job manager stopped", extra=ctx(interrupted=len(tasks)))

    def _clean_tmp_root(self) -> None:
        root = tmp_root()
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    def recover(self) -> list[str]:
        """Startup recovery: ``running`` jobs → ``interrupted``; requeue them when auto-resume is enabled.

        Jobs interrupted by a graceful shutdown (flag ``details.resume``) are resumed as well. A job found running
        (the process died under it) is auto-resumed at most ``MAX_CRASH_RESUMES`` consecutive times.
        Returns the ids of the requeued jobs.
        """
        requeued: list[str] = []
        with session_scope() as s:
            auto_resume = effective_config(s).auto_resume
            jobs = s.exec(
                select(Job).where(col(Job.status).in_([JobStatus.RUNNING.value, JobStatus.INTERRUPTED.value]))
            ).all()
            for job in jobs:
                was_running = job.status == JobStatus.RUNNING.value
                flagged = bool(((job.error or {}).get("details") or {}).get("resume"))
                if not (was_running or flagged):
                    continue
                resume = auto_resume
                if was_running:
                    payload = dict(job.payload or {})
                    crashes = int(payload.get(CRASH_RESUMES_KEY) or 0) + 1
                    payload[CRASH_RESUMES_KEY] = crashes
                    job.payload = payload
                    job.status = JobStatus.INTERRUPTED.value
                    if crashes > MAX_CRASH_RESUMES:
                        resume = False
                        job.error = AppError(
                            ErrorCode.INTERRUPTED,
                            f"The app stopped {crashes} times in a row while running this job, so it was not "
                            "resumed automatically. Retry it manually (closing other heavy apps may help).",
                            recoverable=True,
                            details={"crashes": crashes},
                        ).to_dict()
                    else:
                        job.error = AppError(
                            ErrorCode.INTERRUPTED, "The app stopped while this job was running", recoverable=True
                        ).to_dict()
                    job.finished_at = _now()
                    job.stages = _close_stages(job.stages, StageStatus.FAILED, job.error)
                    job.updated_at = _now()
                    s.add(job)
                    s.commit()
                    if job.kind in PIPELINE_KINDS:
                        set_project_status(s, job.project_id, ProjectStatus.INTERRUPTED, error=job.error)
                if resume:
                    self._requeue(s, job, attempts_inc=1)
                    requeued.append(job.id)
                log.info("recovered job", extra=ctx(job_id=job.id, kind=job.kind, resumed=resume))
        return requeued

    # ------------------------------------------------------------------ public API
    def enqueue(
        self,
        kind: JobKind,
        project_id: str | None,
        payload: dict[str, Any] | None = None,
        title: str = "",
    ) -> Job:
        payload = dict(payload or {})
        try:
            planned = _EXTRA_RUNNERS.get(kind, self.runner).plan_stages(kind, payload)
        except Exception as exc:  # planning is cosmetic; never block enqueueing
            log.warning("could not plan stages", extra=ctx(kind=kind.value, error=str(exc)))
            planned = []
        with session_scope() as s:
            job = Job(
                kind=kind.value,
                project_id=project_id,
                title=title or kind.value.capitalize(),
                payload=payload,
                stages=[StageState(key=k, label=lbl).model_dump(mode="json") for k, lbl in planned],
                status=JobStatus.QUEUED.value,
            )
            s.add(job)
            s.commit()
            if kind in PIPELINE_KINDS and project_id:
                project = s.get(Project, project_id)
                if project is not None:
                    project.last_job_id = job.id
                    s.add(project)
                    s.commit()
                set_project_status(s, project_id, ProjectStatus.QUEUED)
            s.refresh(job)
        publish_job(job)
        log.info("job enqueued", extra=ctx(job_id=job.id, kind=kind.value, project_id=project_id))
        self._poke()
        return job

    def get(self, job_id: str) -> Job:
        with session_scope() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise not_found("Job", job_id)
            return job

    def is_running(self, job_id: str) -> bool:
        return job_id in self._active

    def active_job_for_project(self, project_id: str, kinds: frozenset[JobKind] = PIPELINE_KINDS) -> Job | None:
        with session_scope() as s:
            return s.exec(
                select(Job)
                .where(Job.project_id == project_id)
                .where(col(Job.kind).in_([k.value for k in kinds]))
                .where(col(Job.status).in_([st.value for st in ACTIVE_STATUSES] + [JobStatus.NEEDS_ATTENTION.value]))
                .order_by(col(Job.created_at).desc())
            ).first()

    async def cancel(self, job_id: str, timeout: float = 15.0) -> Job:
        active = self._active.get(job_id)
        if active is not None:
            with session_scope() as s:
                job = s.get(Job, job_id)
                if job is not None:
                    job.cancel_requested = True
                    s.add(job)
                    s.commit()
            log.info("cancelling running job", extra=ctx(job_id=job_id))
            active.token.cancel()
            if active.task is not None and not active.task.done():
                active.task.cancel()
                await asyncio.wait([active.task], timeout=timeout)
            return self.get(job_id)

        with session_scope() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise not_found("Job", job_id)
            status = JobStatus(job.status)
            if status not in (JobStatus.QUEUED, JobStatus.NEEDS_ATTENTION, JobStatus.INTERRUPTED):
                raise AppError(ErrorCode.CONFLICT, f"Job is {status.value} and cannot be cancelled")
            job.status = JobStatus.CANCELLED.value
            job.cancel_requested = True
            job.finished_at = _now()
            job.updated_at = _now()
            job.error = None
            job.stages = _close_stages(job.stages, StageStatus.CANCELLED, None, only_running=False)
            s.add(job)
            s.commit()
            self._update_project_after(s, job, JobStatus.CANCELLED, None)
            s.refresh(job)
        shutil.rmtree(tmp_root() / job_id, ignore_errors=True)
        publish_job(job)
        log.info("job cancelled", extra=ctx(job_id=job_id, previous=status.value))
        return job

    def retry(self, job_id: str) -> Job:
        return self._resume(job_id, allowed=RETRYABLE_STATUSES, options=None)

    def continue_without_llm(self, job_id: str) -> Job:
        return self._resume(job_id, allowed=frozenset({JobStatus.NEEDS_ATTENTION}), options={"skip_llm": True})

    def _resume(self, job_id: str, *, allowed: frozenset[JobStatus], options: dict[str, Any] | None) -> Job:
        if job_id in self._active:
            raise AppError(ErrorCode.CONFLICT, "Job is already running")
        with session_scope() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise not_found("Job", job_id)
            status = JobStatus(job.status)
            if status not in allowed:
                raise AppError(ErrorCode.CONFLICT, f"Job is {status.value}; this action is not available")
            if job.kind in PIPELINE_KINDS and job.project_id:
                project = s.get(Project, job.project_id)
                if project is None:
                    raise not_found("Project", job.project_id)
                other = s.exec(
                    select(Job)
                    .where(Job.project_id == job.project_id)
                    .where(Job.id != job.id)
                    .where(col(Job.kind).in_([k.value for k in PIPELINE_KINDS]))
                    .where(col(Job.status).in_([st.value for st in ACTIVE_STATUSES]))
                ).first()
                if other is not None:
                    raise AppError(ErrorCode.CONFLICT, "Another processing job is active for this project")
            payload = dict(job.payload or {})
            payload.pop(CRASH_RESUMES_KEY, None)  # a manual retry restarts the crash-loop budget
            if options:
                payload["options"] = {**(payload.get("options") or {}), **options}
            job.payload = payload
            self._requeue(s, job, attempts_inc=1)
            s.refresh(job)
        self._poke()
        return job

    def _requeue(self, s: Any, job: Job, *, attempts_inc: int) -> None:
        job.status = JobStatus.QUEUED.value
        job.attempts = (job.attempts or 0) + attempts_inc
        job.error = None
        job.cancel_requested = False
        job.finished_at = None
        job.message = "Queued"
        job.updated_at = _now()
        stages = []
        for raw in job.stages or []:
            st = dict(raw)
            if st.get("status") != StageStatus.DONE.value:
                st.update(status=StageStatus.PENDING.value, progress=0.0, error=None, finished_at=None)
            stages.append(st)
        job.stages = stages
        s.add(job)
        s.commit()
        if job.kind in PIPELINE_KINDS:
            set_project_status(s, job.project_id, ProjectStatus.QUEUED, error=None)
        s.refresh(job)
        publish_job(job)
        log.info("job requeued", extra=ctx(job_id=job.id, attempts=job.attempts))

    # ------------------------------------------------------------------ dispatcher
    def _poke(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            wake.set()
        else:
            loop.call_soon_threadsafe(wake.set)

    async def _dispatch_loop(self) -> None:
        assert self._wake is not None
        while not self._stopping:
            await self._wake.wait()
            self._wake.clear()
            try:
                self._fill_lanes()
            except Exception:
                log.exception("job dispatcher error")

    def _fill_lanes(self) -> None:
        if self._stopping:
            return
        for lane in self._lanes:
            while len(lane.running) < lane.limit:
                job = self._next_queued(lane)
                if job is None:
                    break
                self._launch(lane, job)

    def _next_queued(self, lane: _Lane) -> Job | None:
        busy_projects = {
            a.project_id for a in self._active.values() if a.kind in lane.kinds and a.project_id
        } if lane.kinds == PIPELINE_KINDS else set()
        with session_scope() as s:
            candidates = s.exec(
                select(Job)
                .where(Job.status == JobStatus.QUEUED.value)
                .where(col(Job.kind).in_([k.value for k in lane.kinds]))
                .order_by(col(Job.created_at))
            ).all()
            for job in candidates:
                if job.id in self._active:
                    continue
                if job.project_id and job.project_id in busy_projects:
                    continue
                return job
        return None

    def _launch(self, lane: _Lane, job: Job) -> None:
        active = _Active(
            job_id=job.id,
            kind=JobKind(job.kind),
            project_id=job.project_id,
            token=CancelToken(),
            stages=[st for raw in job.stages or [] if (st := _stage(raw)) is not None],
        )
        self._active[job.id] = active
        lane.running.add(job.id)
        self._power.set_busy(True)
        handle = JobHandle(self, active, dict(job.payload or {}), job.attempts)
        active.task = asyncio.create_task(self._run(lane, handle), name=f"job-{job.id}")
        active.task.add_done_callback(functools.partial(self._on_task_done, lane, job.id))

    def _on_task_done(self, lane: _Lane, job_id: str, _task: asyncio.Task[None] | None = None) -> None:
        """Safety net: a task cancelled before its first step never runs ``_run``'s ``finally``."""
        current = self._active.get(job_id)
        if current is not None and _task is not None and current.task is not None and current.task is not _task:
            return  # the job was already re-launched (retry / continue): this callback is for the old task
        active = self._active.pop(job_id, None)
        lane.running.discard(job_id)
        self._power.set_busy(bool(self._active))
        if active is None:
            return
        final = JobStatus.INTERRUPTED if self._stopping else JobStatus.CANCELLED
        error = (AppError(ErrorCode.INTERRUPTED, "The app was stopped while this job was running",
                          recoverable=True, details={"resume": True}) if self._stopping else None)
        try:
            self._finalize(active, final, error, active.result)
        except Exception:
            log.exception("could not finalize job", extra=ctx(job_id=job_id))
        shutil.rmtree(tmp_root() / job_id, ignore_errors=True)
        self._poke()

    # ------------------------------------------------------------------ execution
    async def _run(self, lane: _Lane, handle: JobHandle) -> None:
        active = self._active[handle.job_id]
        job_id = handle.job_id
        t0 = time.monotonic()
        final = JobStatus.FAILED
        error: AppError | None = None
        result: dict[str, Any] = {}
        try:
            with session_scope() as s:
                job = s.get(Job, job_id)
                if job is None:
                    return
                job.status = JobStatus.RUNNING.value
                job.started_at = _now()
                job.finished_at = None
                job.error = None
                job.message = "Starting"
                job.updated_at = _now()
                s.add(job)
                s.commit()
                if handle.kind in PIPELINE_KINDS:
                    set_project_status(s, handle.project_id, ProjectStatus.PROCESSING, error=None)
                s.refresh(job)
            publish_job(job)
            log.info("job started", extra=ctx(job_id=job_id, kind=handle.kind.value, attempts=handle.attempts))
            result = await _EXTRA_RUNNERS.get(handle.kind, self.runner).run(handle) or {}
            final = JobStatus.SUCCEEDED
        except asyncio.CancelledError:
            final = JobStatus.INTERRUPTED if self._stopping else JobStatus.CANCELLED
        except AppError as exc:
            if handle.token.cancelled or exc.code == ErrorCode.CANCELLED:
                final = JobStatus.INTERRUPTED if self._stopping else JobStatus.CANCELLED
            elif (
                handle.kind in PIPELINE_KINDS
                and exc.code in ATTENTION_CODES
                and active.current_stage == "analyze"
            ):
                final = JobStatus.NEEDS_ATTENTION
                error = AppError(exc.code, exc.message, recoverable=True, details=exc.details)
            else:
                final = JobStatus.FAILED
                error = exc
        except Exception as exc:
            log.exception("job crashed", extra=ctx(job_id=job_id))
            final = JobStatus.FAILED
            error = AppError(ErrorCode.INTERNAL, f"Unexpected error: {exc}", recoverable=True,
                             details={"type": type(exc).__name__})
        finally:
            if final == JobStatus.INTERRUPTED:
                error = AppError(ErrorCode.INTERRUPTED, "The app was stopped while this job was running",
                                 recoverable=True, details={"resume": True})
            try:
                self._finalize(active, final, error, result or active.result)
            except Exception:
                log.exception("could not finalize job", extra=ctx(job_id=job_id))
            shutil.rmtree(tmp_root() / job_id, ignore_errors=True)
            if active.timer is not None:
                active.timer.cancel()
            self._active.pop(job_id, None)
            lane.running.discard(job_id)
            self._power.set_busy(bool(self._active))
            log.info(
                "job finished",
                extra=ctx(job_id=job_id, kind=handle.kind.value, status=final.value,
                          seconds=round(time.monotonic() - t0, 2), error=error.code.value if error else None),
            )
            self._poke()

    def _finalize(self, active: _Active, final: JobStatus, error: AppError | None, result: dict[str, Any]) -> None:
        stage_status = {
            JobStatus.SUCCEEDED: StageStatus.DONE,
            JobStatus.CANCELLED: StageStatus.CANCELLED,
            JobStatus.INTERRUPTED: StageStatus.FAILED,
        }.get(final, StageStatus.FAILED)
        with active.lock:
            for st in active.stages:
                if st.status == StageStatus.RUNNING:
                    st.status = stage_status
                    st.finished_at = _now()
                    if error and stage_status == StageStatus.FAILED:
                        st.error = ErrorInfo(**error.to_dict())
            stages = [st.model_dump(mode="json") for st in active.stages]
            progress = 1.0 if final == JobStatus.SUCCEEDED else active.overall()
            message = {
                JobStatus.SUCCEEDED: "Completed",
                JobStatus.CANCELLED: "Cancelled",
                JobStatus.INTERRUPTED: "Interrupted",
            }.get(final, error.message if error else active.message)
        with session_scope() as s:
            job = s.get(Job, active.job_id)
            if job is None:
                return
            job.status = final.value
            job.stages = stages
            job.progress = progress
            job.message = message
            job.error = error.to_dict() if error else None
            job.result = result or {}
            job.finished_at = _now() if final != JobStatus.NEEDS_ATTENTION else None
            job.updated_at = _now()
            s.add(job)
            s.commit()
            self._update_project_after(s, job, final, error)
            s.refresh(job)
        publish_job(job)

    def _update_project_after(self, s: Any, job: Job, final: JobStatus, error: AppError | None) -> None:
        if JobKind(job.kind) not in PIPELINE_KINDS or not job.project_id:
            return
        err = error.to_dict() if error else None
        if final == JobStatus.SUCCEEDED:
            set_project_status(s, job.project_id, ProjectStatus.READY, error=None)
        elif final == JobStatus.NEEDS_ATTENTION:
            set_project_status(s, job.project_id, ProjectStatus.PROCESSING, error=err)
        elif final == JobStatus.INTERRUPTED:
            set_project_status(s, job.project_id, ProjectStatus.INTERRUPTED, error=err)
        elif final == JobStatus.CANCELLED:
            status = ProjectStatus.CANCELLED
            if JobKind(job.kind) == JobKind.REANALYZE:
                # a cancelled re-analysis keeps the project usable with the clips it already had
                has_clips = s.exec(select(Clip.id).where(Clip.project_id == job.project_id)).first() is not None
                status = ProjectStatus.READY if has_clips else ProjectStatus.CANCELLED
            set_project_status(s, job.project_id, status, error=None)
        else:
            set_project_status(s, job.project_id, ProjectStatus.FAILED, error=err)

    # ------------------------------------------------------------------ throttled flushing
    def _request_flush(self, job_id: str, *, immediate: bool) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._schedule_flush(job_id, immediate)
        else:
            loop.call_soon_threadsafe(self._schedule_flush, job_id, immediate)

    def _schedule_flush(self, job_id: str, immediate: bool) -> None:
        active = self._active.get(job_id)
        if active is None:
            return
        now = time.monotonic()
        if immediate or now - active.last_flush >= FLUSH_INTERVAL_S:
            if active.timer is not None:
                active.timer.cancel()
                active.timer = None
            self._flush(active)
            return
        if active.timer is None:
            assert self._loop is not None
            delay = FLUSH_INTERVAL_S - (now - active.last_flush)
            active.timer = self._loop.call_later(delay, self._timer_flush, job_id)

    def _timer_flush(self, job_id: str) -> None:
        active = self._active.get(job_id)
        if active is None:
            return
        active.timer = None
        self._flush(active)

    def _flush(self, active: _Active) -> None:
        active.last_flush = time.monotonic()
        with active.lock:
            stages = [st.model_dump(mode="json") for st in active.stages]
            current = active.current_stage
            progress = active.overall()
            message = active.message
        try:
            with session_scope() as s:
                job = s.get(Job, active.job_id)
                if job is None or job.status != JobStatus.RUNNING.value:
                    return
                job.stages = stages
                job.current_stage = current
                job.progress = progress
                job.message = message
                job.updated_at = _now()
                s.add(job)
                s.commit()
                s.refresh(job)
            publish_job(job)
        except Exception:
            log.exception("could not flush job progress", extra=ctx(job_id=active.job_id))


# --------------------------------------------------------------------------- helpers
def _stage(raw: dict[str, Any]) -> StageState | None:
    try:
        return StageState.model_validate(raw)
    except Exception:
        return None


def _close_stages(
    raw_stages: list[dict[str, Any]] | None,
    status: StageStatus,
    error: dict[str, Any] | None,
    *,
    only_running: bool = True,
) -> list[dict[str, Any]]:
    out = []
    for raw in raw_stages or []:
        st = dict(raw)
        current = st.get("status")
        if current == StageStatus.RUNNING.value or (
            not only_running and current == StageStatus.PENDING.value
        ):
            st["status"] = status.value
            st["finished_at"] = _now().isoformat()
            if error:
                st["error"] = error
        out.append(st)
    return out


# --------------------------------------------------------------------------- singleton
_manager: JobManager | None = None


def set_job_manager(manager: JobManager | None) -> None:
    global _manager
    _manager = manager


def get_job_manager() -> JobManager:
    if _manager is None:
        raise AppError(ErrorCode.INTERNAL, "Job manager is not running")
    return _manager

