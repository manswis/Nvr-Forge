"""Operational events history and live SSE ``/api/events/stream`` router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from app.config import AppConstants
from app.schemas.settings import EventEntryResponse
from app.services.event_bus import format_sse_frame
from app.web.dependencies import ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/events", tags=["events"])


@router.get("", response_model=list[EventEntryResponse])
async def list_events(
    container: ContainerDep,
    _actor: PrincipalDep,
    camera_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[EventEntryResponse]:
    """Return newest operational camera/storage events."""
    entries = container.settings_service.list_events(camera_id=camera_id, limit=limit)
    return [EventEntryResponse.from_entry(e) for e in entries]


@router.get("/stream")
async def stream_events(
    container: ContainerDep,
    _actor: PrincipalDep,
    max_events: int | None = Query(default=None, ge=1, le=100),
) -> StreamingResponse:
    """Stream real-time Server-Sent Events (SSE) with periodic keepalive comments."""
    queue = container.event_bus.subscribe()

    async def _generator() -> AsyncIterator[str]:
        sent = 0
        try:
            yield ": connected\n\n"
            while max_events is None or sent < max_events:
                try:
                    env = await asyncio.wait_for(
                        queue.get(),
                        timeout=AppConstants.SSE_HEARTBEAT_SEC,
                    )
                    sent += 1
                    yield format_sse_frame(env)
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            container.event_bus.unsubscribe(queue)

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
