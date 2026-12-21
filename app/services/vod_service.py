"""VOD playback, HTTP Range parsing, single-flight compat cache, concat, and lock service.

Architectural Layer: Application Service / Media VOD & Export.
Security Invariant: All clip file reads are canonicalized and strictly confined under
``recordings_root``; clip deletions respect both ``.locked`` sidecars and active download leases.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.errors import (
    AuthorizationError,
    ClipLockedError,
    MediaServerError,
    RangeNotSatisfiableError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    MediaTranscoder,
    RecordingRepository,
)
from app.domain.models import AuthPrincipal, RecordingClip
from app.services.recording_index_service import RecordingIndexService
from app.services.recording_indexer import (
    remove_lock_sidecar,
    remove_sprite_sidecar,
    write_lock_sidecar,
)
from app.services.retention_reaper import ClipLeaseManager, SystemClock

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 timestamp."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_http_byte_range(
    range_header: str | None,
    file_size: int,
) -> tuple[int, int] | None:
    """Parse RFC 9110 single HTTP byte range returning ``(start, end)`` inclusive or None."""
    if range_header is None or not range_header.strip():
        return None
    if file_size <= 0:
        raise RangeNotSatisfiableError("Cannot satisfy Range request on empty clip")
    match = _RANGE_RE.fullmatch(range_header.strip())
    if match is None:
        raise RangeNotSatisfiableError(f"Unsupported or malformed Range header: {range_header!r}")
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        raise RangeNotSatisfiableError("Empty byte range specification")

    if not start_s:
        suffix_len = int(end_s)
        if suffix_len <= 0:
            raise RangeNotSatisfiableError("Suffix byte length must be > 0")
        start = max(0, file_size - suffix_len)
        return start, file_size - 1

    start = int(start_s)
    end = int(end_s) if end_s else file_size - 1
    if start >= file_size or end < start:
        raise RangeNotSatisfiableError(f"Range {start}-{end} unsatisfiable for size {file_size}")
    return start, min(end, file_size - 1)


async def iter_file_range(
    file_path: Path,
    start: int,
    end: int,
    chunk_bytes: int = AppConstants.VOD_STREAM_CHUNK_BYTES,
) -> AsyncIterator[bytes]:
    """Stream exact inclusive byte span ``[start, end]`` from ``file_path`` asynchronously."""
    remaining = end - start + 1
    with file_path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            data = await asyncio.to_thread(fh.read, min(chunk_bytes, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


async def _run_ffmpeg(cmd: tuple[str, ...], timeout_sec: float) -> None:
    """Execute one bounded FFmpeg subprocess and raise MediaServerError on failure/timeout."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise MediaServerError(f"FFmpeg timed out after {timeout_sec}s") from exc
    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()[-200:]
        raise MediaServerError(f"FFmpeg exited rc={proc.returncode}: {detail}")


class FfmpegMediaTranscoder:
    """Production FFmpeg adapter implementing Domain MediaTranscoder."""

    def __init__(
        self,
        ffmpeg_binary: str = "ffmpeg",
        vod_timeout_sec: float = AppConstants.VOD_FFMPEG_TIMEOUT_SEC,
        snapshot_timeout_sec: float = AppConstants.SNAPSHOT_FFMPEG_TIMEOUT_SEC,
    ) -> None:
        self._ffmpeg = ffmpeg_binary
        self._vod_timeout = vod_timeout_sec
        self._snapshot_timeout = snapshot_timeout_sec

    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        """Transcode clip into seekable H.264/AAC MP4 atomically via temp file."""
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dst_path.with_suffix(".tmp.mp4")
        cmd = (
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src_path),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(tmp_path),
        )
        try:
            await _run_ffmpeg(cmd, self._vod_timeout)
            os.replace(tmp_path, dst_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        """Losslessly concatenate ordered MP4 clips via FFmpeg concat demuxer (``-c copy``)."""
        if not source_paths:
            raise ValidationError("concat_clips requires at least one source clip")
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        list_path = dst_path.with_suffix(".concat.txt")
        escaped = [str(p).replace("'", "'\\''") for p in source_paths]
        lines = [f"file '{item}'" for item in escaped]
        list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd = (
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-c",
            "copy",
            "-movflags",
            "+frag_keyframe+empty_moov",
            str(dst_path),
        )
        try:
            await _run_ffmpeg(cmd, self._vod_timeout)
        finally:
            list_path.unlink(missing_ok=True)

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        """Capture one keyframe-only JPEG snapshot from loopback RTSP atomically.

        Uses ``-skip_frame nokey`` before ``-i`` so live HEVC/H.264 RTSP streams never
        decode a mid-GOP P-frame against an empty reference buffer (grey image).
        """
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dst_path.with_suffix(".tmp.jpg")
        cmd = (
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-rtsp_transport",
            "tcp",
            "-skip_frame",
            "nokey",
            "-i",
            rtsp_url,
            "-frames:v",
            "1",
            "-update",
            "1",
            "-q:v",
            "2",
            str(tmp_path),
        )
        try:
            await _run_ffmpeg(cmd, self._snapshot_timeout)
            os.replace(tmp_path, dst_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise


class VodService:
    """Manages VOD clip queries, safe streaming leases, compat cache, locks, ZIP & concat."""

    def __init__(
        self,
        recording_repo: RecordingRepository,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        recordings_root: Path,
        lease_manager: ClipLeaseManager,
        compat_cache_dir: Path = Path(AppConstants.VOD_COMPAT_CACHE_DIR_DEFAULT),
        transcoder: MediaTranscoder | None = None,
        clock: Clock | None = None,
        max_compat_cache_bytes: int = AppConstants.VOD_COMPAT_CACHE_MAX_BYTES,
    ) -> None:
        self._recording_repo = recording_repo
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._recordings_root = recordings_root.resolve()
        self._leases = lease_manager
        self._compat_dir = compat_cache_dir
        self._transcoder = transcoder or FfmpegMediaTranscoder()
        self._clock = clock or SystemClock()
        self._max_compat_bytes = max_compat_cache_bytes
        self._compat_locks: dict[str, asyncio.Lock] = {}
        self.index_service = RecordingIndexService(
            recording_repo=recording_repo,
            camera_repo=camera_repo,
            event_repo=event_repo,
            recordings_root=self._recordings_root,
            lease_manager=lease_manager,
            clock=self._clock,
        )

    def _resolve_safe_clip_path(self, clip: RecordingClip) -> Path:
        """Resolve clip file path and enforce strict containment inside ``recordings_root``."""
        resolved = Path(clip.file_path).resolve()
        if not resolved.is_relative_to(self._recordings_root):
            raise ValidationError("Recording path escapes configured recordings directory")
        if not resolved.is_file():
            raise ResourceNotFoundError(f"Recording file missing on disk for clip {clip.id!r}")
        return resolved

    def _evict_compat_cache_lru(self) -> int:
        """Evict oldest cached compat MP4 files by mtime until within configured byte budget."""
        if not self._compat_dir.is_dir():
            return 0
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for item in self._compat_dir.glob("*.mp4"):
            if item.name.endswith(".tmp.mp4"):
                continue
            st = item.stat()
            total += st.st_size
            entries.append((st.st_mtime, st.st_size, item))
        entries.sort(key=lambda row: row[0])
        evicted = 0
        for _mtime, size, path in entries:
            if total <= self._max_compat_bytes:
                break
            path.unlink(missing_ok=True)
            total -= size
            evicted += 1
        return evicted

    async def _ensure_compat_h264(self, clip_id: str, src_path: Path) -> Path:
        """Return cached H.264 compat MP4 using single-flight locking per clip_id."""
        lock = self._compat_locks.setdefault(clip_id, asyncio.Lock())
        async with lock:
            cached = self._compat_dir / f"{clip_id}.mp4"
            if cached.is_file() and cached.stat().st_size > 0:
                os.utime(cached, None)
                return cached
            await self._transcoder.transcode_compat_h264(src_path, cached)
            self._evict_compat_cache_lru()
            return cached

    def list_recordings(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        locked_only: bool = False,
    ) -> list[RecordingClip]:
        """List chronological recordings overlapping ``[start_utc, end_utc]``."""
        if self._camera_repo.get_by_id(camera_id) is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        if not start_utc.strip() or not end_utc.strip() or start_utc > end_utc:
            raise ValidationError("Valid start_utc <= end_utc ISO timestamps are required")
        clips = self._recording_repo.list_in_range(camera_id, start_utc.strip(), end_utc.strip())
        if locked_only:
            return [c for c in clips if c.is_locked]
        return clips

    async def prepare_stream(
        self,
        clip_id: str,
        compat_h264: bool = False,
    ) -> tuple[RecordingClip, Path, Path]:
        """Acquire download lease and resolve source or compat-transcoded MP4 path."""
        clip = self._recording_repo.get_by_id(clip_id)
        if clip is None:
            raise ResourceNotFoundError(f"Recording clip {clip_id!r} not found")
        src_path = self._resolve_safe_clip_path(clip)
        lease_path = self._leases.acquire(clip.id)
        if not compat_h264:
            return clip, src_path, lease_path
        try:
            compat_path = await self._ensure_compat_h264(clip.id, src_path)
            return clip, compat_path, lease_path
        except Exception:
            self._leases.release(lease_path)
            raise

    def release_lease(self, lease_path: Path) -> None:
        """Release one active download lease cleanly."""
        self._leases.release(lease_path)

    def set_lock(self, actor: AuthPrincipal, clip_id: str, locked: bool) -> RecordingClip:
        """Pin or unpin a clip by updating both ``.locked`` sidecar and SQLite (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may lock or unlock recordings")
        clip = self._recording_repo.get_by_id(clip_id)
        if clip is None:
            raise ResourceNotFoundError(f"Recording clip {clip_id!r} not found")
        src_path = self._resolve_safe_clip_path(clip)
        if locked:
            write_lock_sidecar(src_path)
        else:
            remove_lock_sidecar(src_path)
        self._recording_repo.set_locked(clip.id, locked)
        updated = self._recording_repo.get_by_id(clip.id)
        assert updated is not None
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="recording.lock" if locked else "recording.unlock",
            target=f"recording:{clip.id}",
            detail=f"Set locked={locked} on {src_path.name}",
        )
        return updated

    def delete_clip(self, actor: AuthPrincipal, clip_id: str) -> None:
        """Delete an unlocked, unleased recording from disk and SQLite (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may delete recordings")
        clip = self._recording_repo.get_by_id(clip_id)
        if clip is None:
            raise ResourceNotFoundError(f"Recording clip {clip_id!r} not found")
        if clip.is_locked:
            raise ClipLockedError(f"Recording clip {clip.id!r} is locked; unlock before deleting")
        if clip.id in self._leases.active_leased_ids():
            raise ClipLockedError(f"Recording clip {clip.id!r} has an active download/export lease")
        src_path = self._resolve_safe_clip_path(clip)
        src_path.unlink(missing_ok=True)
        remove_sprite_sidecar(src_path)
        self._recording_repo.delete_by_ids([clip.id])
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="recording.delete",
            target=f"recording:{clip.id}",
            detail=f"Deleted recording {src_path.name}",
        )

    def prepare_zip_entries(
        self,
        clip_ids: list[str],
    ) -> tuple[list[tuple[str, Path]], list[Path]]:
        """Validate requested clip IDs, acquire leases, and return ``(zip_entries, leases)``."""
        unique_ids = [cid.strip() for cid in clip_ids if cid.strip()]
        if not unique_ids:
            raise ValidationError("At least one recording id is required for ZIP download")
        if len(unique_ids) > AppConstants.VOD_ZIP_MAX_CLIPS:
            raise ValidationError(f"ZIP export limited to {AppConstants.VOD_ZIP_MAX_CLIPS} clips")

        entries: list[tuple[str, Path]] = []
        leases: list[Path] = []
        try:
            for cid in unique_ids:
                clip = self._recording_repo.get_by_id(cid)
                if clip is None:
                    raise ResourceNotFoundError(f"Recording clip {cid!r} not found")
                path = self._resolve_safe_clip_path(clip)
                leases.append(self._leases.acquire(clip.id))
                entries.append((f"cam_{clip.camera_id}/{path.name}", path))
        except Exception:
            for lease in leases:
                self._leases.release(lease)
            raise
        return entries, leases

    async def export_concat_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        output_path: Path,
    ) -> tuple[Path, list[Path]]:
        """Merge contiguous clips in ``[start_utc, end_utc]`` into one lossless MP4."""
        clips = self.list_recordings(camera_id, start_utc, end_utc)
        if not clips:
            raise ResourceNotFoundError("No recordings found in requested time range")
        if len(clips) > AppConstants.VOD_CONCAT_MAX_CLIPS:
            raise ValidationError(
                f"Range export limited to {AppConstants.VOD_CONCAT_MAX_CLIPS} clips"
            )

        sources: list[Path] = []
        leases: list[Path] = []
        try:
            for clip in clips:
                sources.append(self._resolve_safe_clip_path(clip))
                leases.append(self._leases.acquire(clip.id))
            await self._transcoder.concat_clips(sources, output_path)
            return output_path, leases
        except Exception:
            for lease in leases:
                self._leases.release(lease)
            output_path.unlink(missing_ok=True)
            raise

    def storage_usage_summary(self) -> tuple[int, int]:
        """Return ``(total_recording_bytes, locked_recording_bytes)`` from indexed clips."""
        return self._recording_repo.total_bytes_summary()

    def resolve_sprite_path(self, clip_id: str) -> Path:
        """Return verified contained ``.sprite.jpg`` path or raise ResourceNotFoundError."""
        clip = self._recording_repo.get_by_id(clip_id)
        if clip is None or not clip.sprite_rel_path:
            raise ResourceNotFoundError(f"Sprite for recording {clip_id!r} not found")
        candidate = (self._recordings_root / clip.sprite_rel_path).resolve()
        if not candidate.is_relative_to(self._recordings_root):
            raise ValidationError("Sprite path escapes configured recordings directory")
        if not candidate.is_file():
            raise ResourceNotFoundError(f"Sprite file for recording {clip_id!r} not found")
        return candidate
