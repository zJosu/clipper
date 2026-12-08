"""SleepGuard: holds a caffeinate process only while busy."""

from __future__ import annotations

import sys

import pytest

from app.core.power import SleepGuard


def test_disabled_guard_is_noop() -> None:
    g = SleepGuard(enabled=False)
    g.set_busy(True)
    assert not g.active


@pytest.mark.skipif(sys.platform != "darwin", reason="caffeinate is macOS only")
def test_guard_starts_and_stops_caffeinate() -> None:
    g = SleepGuard()
    g.set_busy(True)
    assert g.active
    proc = g._proc
    g.set_busy(True)  # idempotent
    assert g._proc is proc
    g.set_busy(False)
    assert not g.active and proc is not None and proc.poll() is not None
