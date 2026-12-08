"""EventBus: fan-out and slow-subscriber overflow signalling."""

from __future__ import annotations

import asyncio

from app.core.events import OVERFLOW_EVENT_TYPE, EventBus


async def test_overflowing_subscriber_is_dropped_with_a_sentinel() -> None:
    bus = EventBus()
    bus.bind_loop(asyncio.get_running_loop())
    slow = bus.subscribe()
    fast = bus.subscribe()
    for i in range(slow.maxsize):
        bus.publish("job.updated", {"i": i})
        fast.get_nowait()  # the fast subscriber keeps up
    assert slow.full()
    bus.publish("job.updated", {"i": "overflow"})
    # the slow queue now holds only the sentinel and receives nothing else
    assert slow.qsize() == 1 and slow.get_nowait()["type"] == OVERFLOW_EVENT_TYPE
    bus.publish("job.updated", {"i": "after"})
    assert slow.empty()
    assert fast.get_nowait()["data"] == {"i": "overflow"} and fast.get_nowait()["data"] == {"i": "after"}
