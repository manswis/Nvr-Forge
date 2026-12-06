"""Bounded IDR-drop media frame backpressure queue for KP2P stream workers.

Architectural Layer: Domain / Protocol Core (Zero network or disk I/O).
Safety Invariant: Queue length never exceeds ``max_frames``; under downstream USB or
FFmpeg stalls, non-keyframe frames are dropped cleanly to advance to the freshest IDR.
"""

from __future__ import annotations

from collections import deque

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.domain.models import MediaFrame


class BoundedIdrFrameQueue:
    """Fixed-capacity frame buffer enforcing IDR-aligned backpressure dropping."""

    def __init__(self, max_frames: int = AppConstants.MAX_QUEUE_FRAMES) -> None:
        if max_frames <= 0:
            raise ValidationError(f"max_frames must be positive, got {max_frames}")
        self._max_frames = max_frames
        self._buf: deque[MediaFrame] = deque()
        self._dropped_frames = 0

    @property
    def max_frames(self) -> int:
        """Return configured hard frame capacity."""
        return self._max_frames

    @property
    def size(self) -> int:
        """Return current number of buffered frames."""
        return len(self._buf)

    @property
    def dropped_frames(self) -> int:
        """Return cumulative number of frames dropped due to backpressure."""
        return self._dropped_frames

    def push(self, frame: MediaFrame) -> int:
        """Enqueue one MediaFrame, dropping stale frames on overflow; returns drop delta."""
        if len(self._buf) < self._max_frames:
            self._buf.append(frame)
            return 0

        if frame.is_keyframe:
            dropped = len(self._buf)
            self._buf.clear()
            self._buf.append(frame)
            self._dropped_frames += dropped
            return dropped

        # Search for the newest IDR strictly after index 0 so we can advance cleanly.
        newest_idr_idx = -1
        for idx in range(len(self._buf) - 1, 0, -1):
            if self._buf[idx].is_keyframe:
                newest_idr_idx = idx
                break

        if newest_idr_idx > 0:
            for _ in range(newest_idr_idx):
                self._buf.popleft()
            self._buf.append(frame)
            self._dropped_frames += newest_idr_idx
            return newest_idr_idx

        # No newer IDR is buffered; drop the incoming non-keyframe to preserve current GOP.
        self._dropped_frames += 1
        return 1

    def pop(self) -> MediaFrame | None:
        """Pop the oldest buffered MediaFrame or return None when empty."""
        if not self._buf:
            return None
        return self._buf.popleft()

    def clear(self) -> int:
        """Clear all buffered frames and return how many were discarded."""
        count = len(self._buf)
        self._buf.clear()
        return count
