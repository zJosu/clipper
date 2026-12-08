"""In-process event bus that fans out events to WebSocket subscribers.

Thread-safe: ``publish`` may be called from worker threads; delivery happens on the asyncio loop.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)

# Put into a subscriber's queue when it overflowed and was dropped: the WebSocket handler closes the socket so the
# client reconnects (and refetches what it missed) instead of waiting forever on an orphaned queue.
OVERFLOW_EVENT_TYPE = "_overflow"


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _deliver(self, event: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("dropping slow websocket subscriber")
                self._subscribers.discard(q)
                while not q.empty():  # nothing queued matters any more: the client will resync
                    q.get_nowait()
                q.put_nowait({"type": OVERFLOW_EVENT_TYPE, "data": {}})

    def publish(self, type_: str, data: dict[str, Any]) -> None:
        event = {"type": type_, "data": data}
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._deliver(event)
        else:
            loop.call_soon_threadsafe(self._deliver, event)


bus = EventBus()
