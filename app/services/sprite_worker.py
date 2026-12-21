"""Non-blocking background queue generating keyframe-only trickplay JPEG sprite sheets.

Architectural Layer: Application Service / Media Trickplay Pipeline (Phase R2).
Stability Invariant: Bounded asyncio queue with concurrency=1, OS nice=15, and strict
FFmpeg timeout so sprite generation never starves live ingest or HTTP workers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
from typing import Protocol

from app.config import AppConstants
from app.domain.interfaces import RecordingRepository
from app.domain.models import RecordingClip
from app.services.recording_indexer import sprite_path_for_clip

logger = logging.getLogger(__name__)


class SpriteCommandRunner(Protocol):
    """Subprocess execution contract enabling pure deterministic unit testing."""

    async def run(self, cmd: list[str], timeout_sec: float) -> int:
        """Execute ``cmd`` with ``timeout_sec`` cap; return exit code or raise TimeoutError."""
        ...


class SubprocessSpriteRunner:
    """Default asyncio subprocess runner executing low-priority FFmpeg commands."""

    async def run(self, cmd: list[str], timeout_sec: float) -> int:
        """Spawn command without shell, enforce timeout, and kill cleanly on overrun."""
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return int(await asyncio.wait_for(proc.wait(), timeout=timeout_sec))
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise


def compute_sprite_dimensions(
    duration_sec: float,
    *,
    interval_sec: int = AppConstants.SPRITE_INTERVAL_SEC,
    width_px: int = AppConstants.SPRITE_WIDTH_PX,
    cols: int = AppConstants.SPRITE_COLS,
    aspect_ratio: float = AppConstants.SPRITE_ASPECT_RATIO,
) -> tuple[int, int, int, int]:
    """Compute ``(count, rows, width, height)`` with even height for JPEG encoders."""
    count = max(1, math.ceil(duration_sec / interval_sec))
    rows = max(1, math.ceil(count / cols))
    height = max(2, round(width_px / aspect_ratio / 2) * 2)
    return count, rows, width_px, height


def build_sprite_ffmpeg_cmd(
    src_path: Path,
    tmp_path: Path,
    *,
    rows: int,
    interval_sec: int = AppConstants.SPRITE_INTERVAL_SEC,
    width_px: int = AppConstants.SPRITE_WIDTH_PX,
    cols: int = AppConstants.SPRITE_COLS,
    jpeg_quality: int = AppConstants.SPRITE_JPEG_QUALITY,
    nice_level: int = AppConstants.SPRITE_NICE_LEVEL,
) -> list[str]:
    """Build keyframe-only low-priority FFmpeg command writing a tiled JPEG sprite."""
    return [
        "nice",
        "-n",
        str(nice_level),
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-skip_frame",
        "nokey",
        "-i",
        str(src_path),
        "-vf",
        f"fps=1/{interval_sec},scale={width_px}:-2,tile={cols}x{rows}",
        "-frames:v",
        "1",
        "-an",
        "-q:v",
        str(jpeg_quality),
        "-y",
        str(tmp_path),
    ]


class SpriteWorkerQueue:
    """Single-worker bounded background queue producing ``.sprite.jpg`` sidecars."""

    def __init__(
        self,
        recordings_root: Path,
        recording_repo: RecordingRepository,
        runner: SpriteCommandRunner | None = None,
        max_queue_size: int = AppConstants.SPRITE_QUEUE_MAX,
        timeout_sec: float = AppConstants.SPRITE_FFMPEG_TIMEOUT_SEC,
    ) -> None:
        self._recordings_root = recordings_root.resolve()
        self._repo = recording_repo
        self._runner: SpriteCommandRunner = runner or SubprocessSpriteRunner()
        self._queue: asyncio.Queue[RecordingClip] = asyncio.Queue(maxsize=max_queue_size)
        self._timeout_sec = timeout_sec
        self._worker_task: asyncio.Task[None] | None = None
        self._queued_ids: set[str] = set()

    @property
    def pending_count(self) -> int:
        """Return number of clips waiting in the bounded queue."""
        return self._queue.qsize()

    def start(self) -> None:
        """Start the single background consumer task if not already running."""
        if self._worker_task is not None and not self._worker_task.done():
            return
        self._worker_task = asyncio.create_task(self._worker_loop(), name="sprite-worker")

    async def stop(self) -> None:
        """Cancel and await the background consumer task cleanly on shutdown."""
        if self._worker_task is None:
            return
        self._worker_task.cancel()
        try:
            await self._worker_task
        except asyncio.CancelledError:
            pass
        finally:
            self._worker_task = None
            self._queued_ids.clear()

    def enqueue(self, clip: RecordingClip) -> bool:
        """Enqueue one clip without blocking; returns False if full, duplicate, or too short."""
        if clip.duration_sec < AppConstants.SPRITE_MIN_CLIP_DURATION_SEC:
            return False
        if clip.sprite_rel_path is not None or clip.id in self._queued_ids:
            return False
        try:
            self._queue.put_nowait(clip)
        except asyncio.QueueFull:
            logger.warning("Sprite queue full; skipping clip %s", clip.id)
            return False
        self._queued_ids.add(clip.id)
        return True

    def enqueue_missing_sprites(self, limit: int = AppConstants.SPRITE_BACKFILL_LIMIT) -> int:
        """Enqueue recent indexed clips missing sprites for low-priority backfill."""
        clips = self._repo.list_missing_sprites(limit)
        return sum(1 for clip in clips if self.enqueue(clip))

    async def _worker_loop(self) -> None:
        """Drain queued clips sequentially (concurrency=1)."""
        while True:
            clip = await self._queue.get()
            try:
                await self.generate_for_clip(clip)
            finally:
                self._queued_ids.discard(clip.id)
                self._queue.task_done()

    async def generate_for_clip(self, clip: RecordingClip) -> bool:
        """Generate one sprite atomically and persist metadata; never raises on media failure."""
        if clip.duration_sec < AppConstants.SPRITE_MIN_CLIP_DURATION_SEC:
            return False
        src_path = Path(clip.file_path).resolve()
        if not src_path.is_relative_to(self._recordings_root) or not src_path.is_file():
            logger.warning("Sprite source missing or outside root for clip %s", clip.id)
            return False

        dst_path = sprite_path_for_clip(src_path)
        tmp_path = Path(f"{src_path}{AppConstants.SPRITE_TMP_SUFFIX}")
        count, rows, width_px, height_px = compute_sprite_dimensions(clip.duration_sec)
        cmd = build_sprite_ffmpeg_cmd(src_path, tmp_path, rows=rows, width_px=width_px)

        try:
            rc = await self._runner.run(cmd, self._timeout_sec)
        except (OSError, TimeoutError) as exc:
            logger.warning("Sprite generation failed for %s: %s", clip.id, exc)
            tmp_path.unlink(missing_ok=True)
            return False

        if rc != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            logger.warning("Sprite FFmpeg exit=%s or empty output for %s", rc, clip.id)
            tmp_path.unlink(missing_ok=True)
            return False

        os.replace(tmp_path, dst_path)
        rel_path = dst_path.relative_to(self._recordings_root).as_posix()
        meta = {
            "interval_ms": AppConstants.SPRITE_INTERVAL_SEC * 1000,
            "cols": AppConstants.SPRITE_COLS,
            "count": count,
            "w": width_px,
            "h": height_px,
        }
        self._repo.set_sprite_metadata(clip.id, rel_path, json.dumps(meta, separators=(",", ":")))
        return True
