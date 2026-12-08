"""WebSocket ``/api/ws``: forwards bus events (``job.updated``, ``clip.updated``…) as JSON.

A ``{"type": "ping", "data": {}}`` message is sent every 20 s of inactivity so proxies keep the socket open and
clients can detect dead connections. Client messages are read (and ignored) only to notice disconnects.
A client that falls more than 1000 events behind is disconnected with code 1013 so it reconnects and refetches.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.events import OVERFLOW_EVENT_TYPE, bus

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["events"])

PING_INTERVAL_S = 20.0
CLOSE_TRY_AGAIN_LATER = 1013  # the client fell too far behind: reconnect and refetch


async def _receiver(ws: WebSocket) -> None:
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            await ws.receive_text()


@router.websocket("/ws")
async def events_ws(ws: WebSocket) -> None:
    """Real-time events: ``{"type": "job.updated", "data": JobRead}``, ``project.updated``, ``clip.updated``…"""
    await ws.accept()
    queue: asyncio.Queue[dict[str, Any]] = bus.subscribe()
    receiver = asyncio.create_task(_receiver(ws))
    try:
        while not receiver.done():
            getter = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({getter, receiver}, timeout=PING_INTERVAL_S,
                                         return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                event = getter.result()
                if event.get("type") == OVERFLOW_EVENT_TYPE:
                    log.warning("closing websocket of a slow client so it resyncs")
                    await ws.close(code=CLOSE_TRY_AGAIN_LATER, reason="Too many pending events; reconnect")
                    break
                await ws.send_json(event)
                continue
            getter.cancel()
            if receiver in done:
                break
            await ws.send_json({"type": "ping", "data": {}})
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception:
        log.exception("websocket error")
    finally:
        bus.unsubscribe(queue)
        receiver.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await receiver
        with contextlib.suppress(Exception):
            await ws.close()
