"""Keep the Mac awake while jobs run.

A long pipeline (download, Whisper, LLM, renders) on a MacBook stalls completely when the machine idle-sleeps. While
at least one job is active we hold a ``caffeinate -i -w <backend pid>`` process (prevents *idle* system sleep only;
closing the lid still sleeps). ``-w`` makes caffeinate exit on its own if the backend dies.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading

from app.logging_setup import ctx

log = logging.getLogger(__name__)


class SleepGuard:
    def __init__(self, enabled: bool = True) -> None:
        self._binary = shutil.which("caffeinate") if sys.platform == "darwin" else None
        self.enabled = enabled and self._binary is not None
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def set_busy(self, busy: bool) -> None:
        """Hold the assertion when ``busy``; release it otherwise (idempotent)."""
        if not self.enabled:
            return
        with self._lock:
            if busy and not self.active:
                try:
                    self._proc = subprocess.Popen(
                        [str(self._binary), "-i", "-w", str(os.getpid())],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    log.info("idle sleep prevented while jobs run", extra=ctx(pid=self._proc.pid))
                except OSError as exc:
                    log.warning("could not start caffeinate", extra=ctx(error=str(exc)))
                    self.enabled = False
            elif not busy and self._proc is not None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait()
                self._proc = None
                log.info("idle sleep allowed again")
