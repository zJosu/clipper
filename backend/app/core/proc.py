"""Cancellation tokens and subprocess helpers (FFmpeg runner with real progress).

Services receive a ``CancelToken`` and a ``ProgressFn``. CPU-bound loops call ``token.raise_if_cancelled()``
periodically; subprocesses are registered on the token so cancellation kills their whole process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Sequence

from app.config import get_settings
from app.core.errors import AppError, CancelledError, ErrorCode, FFmpegError

log = logging.getLogger(__name__)

ProgressFn = Callable[[float, str], None]
"""``progress(fraction 0-1, message)``. Must be safe to call from any thread."""


def noop_progress(_fraction: float, _message: str = "") -> None:
    return None


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._pids: set[int] = set()
        self._lock = threading.Lock()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            pids = list(self._pids)
        for pid in pids:
            kill_process_group(pid)

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError()

    def register(self, pid: int) -> None:
        with self._lock:
            self._pids.add(pid)
        if self.cancelled:
            kill_process_group(pid)

    def unregister(self, pid: int) -> None:
        with self._lock:
            self._pids.discard(pid)


def kill_process_group(pid: int) -> None:
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    # escalate shortly after if still alive
    def _escalate() -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(pid), signal.SIGKILL)

    t = threading.Timer(3.0, _escalate)
    t.daemon = True
    t.start()


# Global limit on concurrent FFmpeg processes (MacBook Air thermals)
_ffmpeg_slots = threading.BoundedSemaphore(get_settings().max_ffmpeg_procs)

_TIME_RE = re.compile(r"out_time_(?:us|ms)=(\d+)")


def run_ffmpeg(
    args: Sequence[str],
    *,
    duration: float | None = None,
    token: CancelToken | None = None,
    progress: ProgressFn = noop_progress,
    message: str = "",
    ffmpeg_bin: str | None = None,
) -> None:
    """Run FFmpeg synchronously (call via ``asyncio.to_thread``) reporting real progress from ``-progress``.

    ``args`` excludes the binary and global flags; ``duration`` is the expected output duration in seconds.
    """
    binary = ffmpeg_bin or get_settings().ffmpeg_bin
    cmd = [binary, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args]
    stderr_tail: deque[str] = deque(maxlen=60)
    with _ffmpeg_slots:
        if token:
            token.raise_if_cancelled()
        log.debug("ffmpeg", extra={"ctx": {"cmd": " ".join(cmd)}})
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise AppError(ErrorCode.FFMPEG_MISSING, f"FFmpeg not found at '{binary}'") from exc
        if token:
            token.register(proc.pid)

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_tail.append(line.rstrip())

        t = threading.Thread(target=_drain_stderr, daemon=True)
        t.start()
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                m = _TIME_RE.match(line.strip())
                if m and duration and duration > 0:
                    secs = int(m.group(1)) / 1_000_000
                    progress(max(0.0, min(1.0, secs / duration)), message)
            rc = proc.wait()
        finally:
            if token:
                token.unregister(proc.pid)
            t.join(timeout=2)
    if token and token.cancelled:
        raise CancelledError()
    if rc != 0:
        tail = "\n".join(stderr_tail)
        raise FFmpegError(f"FFmpeg failed (exit {rc}): {tail.splitlines()[-1] if tail else 'unknown error'}",
                          stderr_tail=tail, cmd=cmd)
    progress(1.0, message)


def run_command(
    cmd: Sequence[str],
    *,
    token: CancelToken | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a short command (ffprobe etc.), cancellable, capturing output."""
    proc = subprocess.Popen(
        list(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    )
    if token:
        token.register(proc.pid)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_group(proc.pid)
        out, err = proc.communicate()
    finally:
        if token:
            token.unregister(proc.pid)
    if token and token.cancelled:
        raise CancelledError()
    return subprocess.CompletedProcess(list(cmd), proc.returncode, out, err)


async def to_thread(func: Callable[..., object], *args: object, **kwargs: object) -> object:
    return await asyncio.to_thread(func, *args, **kwargs)
