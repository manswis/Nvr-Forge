"""Bounded in-process pub/sub event bus powering SSE ``/api/events/stream``.

Architectural Layer: Application Service / Real-Time Telemetry Fan-Out.
Backpressure Invariant: Each subscriber gets a bounded ``asyncio.Queue``; if a slow browser
falls behind, the oldest queued event is evicted so memory stays strictly bounded.
"""

from __future__ import annotations

import asyncio

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.schemas.system import SseEventEnvelope


def format_sse_frame(envelope: SseEventEnvelope) -> str:
    """Serialize one frozen SseEventEnvelope into standard Server-Sent Events wire text."""
    return f"event: {envelope.event}\ndata: {envelope.model_dump_json()}\n\n"


class EventBus:
    """Bounded fan-out pub/sub bus delivering SseEventEnvelope frames to connected SSE clients."""

    def __init__(self, max_queue_size: int = AppConstants.SSE_QUEUE_MAX_EVENTS) -> None:
        if max_queue_size < 1:
            raise ValidationError("max_queue_size must be >= 1")
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[SseEventEnvelope]] = set()

    @property
    def subscriber_count(self) -> int:
        """Return count of active SSE subscribers."""
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[SseEventEnvelope]:
        """Register a new bounded subscriber queue."""
        queue: asyncio.Queue[SseEventEnvelope] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[SseEventEnvelope]) -> None:
        """Remove a subscriber queue cleanly on disconnect."""
        self._subscribers.discard(queue)

    def publish(self, envelope: SseEventEnvelope) -> int:
        """Broadcast ``envelope`` to all subscribers, evicting oldest event on full queues."""
        delivered = 0
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover
                    pass
            queue.put_nowait(envelope)
            delivered += 1
        return delivered
