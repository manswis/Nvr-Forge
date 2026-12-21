"""FFprobe-backed fMP4 segment indexer, empty-artifact cleaner, and sidecar reconciler.

Architectural Layer: Application Service / Storage Lifecycle.
Security Invariant: Enforces strict containment under recordings_root before any
read, probe, or unlink operation (zero path traversal).
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import RecordingStatus, StreamProfile
from app.domain.errors import ValidationError
from app.domain.interfaces import MediaProber, RecordingRepository
from app.domain.models import (
    CameraRecord,
    IndexResult,
    ProbedMediaInfo,
    ReconcileSummary,
    RecordingClip,
)

_CODEC_MAP: dict[str, str] = {
    "hevc": AppConstants.CODEC_H265,
    "h265": AppConstants.CODEC_H265,
    "h264": AppConstants.CODEC_H264,
    "avc": AppConstants.CODEC_H264,
}
_FILENAME_TS_FORMATS: tuple[str, ...] = ("%Y-%m-%d_%H-%M-%S-%f", "%Y-%m-%d_%H-%M-%S")


def sidecar_path_for_clip(clip_path: Path) -> Path:
    """Return canonical ``.locked`` sidecar path adjacent to an ``.mp4`` clip."""
    return Path(f"{clip_path}{AppConstants.CLIP_LOCKED_SIDECAR_SUFFIX}")


def write_lock_sidecar(clip_path: Path) -> Path:
    """Create the ``.locked`` sidecar marker alongside an existing clip file."""
    if not clip_path.is_file():
        raise ValidationError(f"Cannot lock non-existent clip file: {clip_path}")
    sidecar = sidecar_path_for_clip(clip_path)
    sidecar.write_text("locked\n", encoding="utf-8")
    return sidecar


def remove_lock_sidecar(clip_path: Path) -> None:
    """Remove ``.locked`` sidecar marker if present."""
    sidecar_path_for_clip(clip_path).unlink(missing_ok=True)


def sprite_path_for_clip(clip_path: Path) -> Path:
    """Return canonical ``.sprite.jpg`` path adjacent to an ``.mp4`` clip."""
    return Path(f"{clip_path}{AppConstants.SPRITE_SUFFIX}")


def remove_sprite_sidecar(clip_path: Path) -> None:
    """Remove ``.sprite.jpg`` trickplay sprite sheet if present."""
    sprite_path_for_clip(clip_path).unlink(missing_ok=True)


def _normalize_codec(raw_codec: object) -> str:
    """Map FFprobe codec_name values to canonical NVR-Forge codec tags."""
    if not isinstance(raw_codec, str) or not raw_codec.strip():
        return "UNKNOWN"
    lowered = raw_codec.strip().lower()
    return _CODEC_MAP.get(lowered, lowered.upper())


def _parse_positive_float(raw: object) -> float | None:
    """Parse a finite strictly positive float or return None."""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = float(str(raw))
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def _parse_non_negative_int(raw: object) -> int:
    """Parse a non-negative integer field safely, defaulting to 0."""
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, int):
        return max(0, raw)
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return 0


def parse_ffprobe_json(raw_json: str) -> ProbedMediaInfo | None:
    """Extract normalized video/audio metadata from ``ffprobe -print_format json`` output."""
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None

    streams = parsed.get("streams")
    if not isinstance(streams, list):
        return None

    video_stream: dict[str, object] | None = None
    has_audio = False
    for item in streams:
        if not isinstance(item, dict):
            continue
        codec_type = item.get("codec_type")
        if codec_type == "video" and video_stream is None:
            video_stream = item
        elif codec_type == "audio":
            has_audio = True

    if video_stream is None:
        return None

    fmt = parsed.get("format")
    fmt_duration = _parse_positive_float(fmt.get("duration")) if isinstance(fmt, dict) else None
    stream_duration = _parse_positive_float(video_stream.get("duration"))
    duration = fmt_duration if fmt_duration is not None else stream_duration
    if duration is None:
        return None

    return ProbedMediaInfo(
        duration_sec=duration,
        codec=_normalize_codec(video_stream.get("codec_name")),
        width=_parse_non_negative_int(video_stream.get("width")),
        height=_parse_non_negative_int(video_stream.get("height")),
        has_audio=has_audio,
    )


def parse_segment_start_utc(file_path: Path) -> datetime:
    """Parse UTC start time from MediaMTX filename stem, falling back to UTC file mtime."""
    stem = file_path.stem
    for fmt in _FILENAME_TS_FORMATS:
        try:
            return datetime.strptime(stem, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return datetime.fromtimestamp(file_path.stat().st_mtime, tz=UTC)


def _format_utc_iso(dt: datetime) -> str:
    """Format UTC datetime in canonical ISO-8601 second precision."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FfprobeMediaProber:
    """Subprocess-backed MediaProber executing ``ffprobe`` with strict timeout bounds."""

    def __init__(
        self,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        timeout_sec: float = AppConstants.CLIP_FFPROBE_TIMEOUT_SEC,
    ) -> None:
        self._runner = runner or subprocess.run
        self._timeout_sec = timeout_sec

    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        """Run ``ffprobe`` on ``file_path`` and return ProbedMediaInfo or None on failure."""
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(file_path),
        ]
        try:
            completed = self._runner(
                cmd,
                capture_output=True,
                text=True,
                timeout=self._timeout_sec,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0:
            return None
        return parse_ffprobe_json(completed.stdout)


class RecordingIndexer:
    """Indexes completed fMP4 clips, cleans empty/sub-1s artifacts, and restores .locked pins."""

    def __init__(
        self,
        recordings_root: Path,
        recording_repo: RecordingRepository,
        prober: MediaProber | None = None,
    ) -> None:
        self._recordings_root = recordings_root
        self._repo = recording_repo
        self._prober = prober or FfprobeMediaProber()

    def _assert_contained_path(self, file_path: Path) -> Path:
        """Resolve ``file_path`` and verify strict containment under ``recordings_root``."""
        root_resolved = self._recordings_root.resolve()
        candidate = file_path.resolve()
        if not candidate.is_relative_to(root_resolved):
            raise ValidationError(f"Clip path escapes recordings root: {file_path}")
        return candidate

    def _clip_id_for_resolved(self, resolved: Path) -> str:
        """Compute deterministic SHA-256 clip ID from canonical path under recordings root."""
        rel_posix = resolved.relative_to(self._recordings_root.resolve()).as_posix()
        return hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[
            : AppConstants.CLIP_ID_HASH_HEX_LEN
        ]

    def index_segment(
        self,
        camera_id: str,
        file_path: Path,
        stream_type: int = int(StreamProfile.SUB_SD),
        expected_segment_sec: int = AppConstants.DEFAULT_SEGMENT_SEC,
        *,
        skip_if_unchanged: bool = False,
    ) -> IndexResult:
        """Inspect and register one finished segment, deleting 0B or sub-1s corrupt artifacts."""
        clean_cam_id = camera_id.strip()
        if not clean_cam_id:
            raise ValidationError("camera_id must be non-empty")
        if expected_segment_sec <= 0:
            raise ValidationError(
                f"expected_segment_sec must be positive, got {expected_segment_sec}"
            )

        resolved = self._assert_contained_path(file_path)
        if not resolved.is_file():
            return IndexResult(None, "skipped_unreadable", f"File not found: {resolved.name}")

        size_bytes = resolved.stat().st_size
        if size_bytes == 0:
            resolved.unlink(missing_ok=True)
            return IndexResult(None, "deleted_empty", f"Deleted 0B artifact: {resolved.name}")

        clip_id = self._clip_id_for_resolved(resolved)
        is_locked = sidecar_path_for_clip(resolved).is_file()
        if skip_if_unchanged:
            existing = self._repo.get_by_id(clip_id)
            if (
                existing is not None
                and existing.size_bytes == size_bytes
                and existing.is_locked == is_locked
            ):
                return IndexResult(existing, "already_indexed", f"Unchanged {resolved.name}")

        probed = self._prober.probe(resolved)
        if probed is None or probed.duration_sec < AppConstants.CLIP_MIN_VALID_DURATION_SEC:
            resolved.unlink(missing_ok=True)
            return IndexResult(
                None,
                "deleted_empty",
                f"Deleted unreadable or sub-1s artifact: {resolved.name}",
            )

        start_dt = parse_segment_start_utc(resolved)
        end_dt = start_dt + timedelta(seconds=probed.duration_sec)
        complete_threshold = expected_segment_sec * AppConstants.CLIP_COMPLETE_DURATION_RATIO
        status = (
            RecordingStatus.COMPLETE.value
            if probed.duration_sec >= complete_threshold
            else RecordingStatus.PARTIAL.value
        )
        clip = RecordingClip(
            id=clip_id,
            camera_id=clean_cam_id,
            start_utc=_format_utc_iso(start_dt),
            end_utc=_format_utc_iso(end_dt),
            duration_sec=probed.duration_sec,
            size_bytes=size_bytes,
            stream_type=stream_type,
            codec=probed.codec,
            width=probed.width,
            height=probed.height,
            has_audio=probed.has_audio,
            file_path=str(resolved),
            is_locked=is_locked,
            status=status,
        )
        self._repo.upsert_clip(clip)
        action = (
            "indexed_complete" if status == RecordingStatus.COMPLETE.value else "indexed_partial"
        )
        return IndexResult(clip, action, f"Indexed {resolved.name} ({probed.duration_sec:.2f}s)")

    def reconcile_storage(self, cameras: list[CameraRecord]) -> ReconcileSummary:
        """Scan camera folders to index orphans, clean empty files, and restore .locked pins."""
        indexed = 0
        deleted_empty = 0
        locks_restored = 0
        skipped = 0

        for cam in cameras:
            cam_dir = self._recordings_root / f"{AppConstants.MEDIAMTX_PATH_PREFIX}{cam.id}"
            if not cam_dir.is_dir():
                continue
            expected_sec = cam.segment_sec_override or AppConstants.DEFAULT_SEGMENT_SEC
            mp4_files = sorted(cam_dir.rglob(f"*{AppConstants.CLIP_EXTENSION}"))
            for mp4_file in mp4_files:
                result = self.index_segment(
                    camera_id=cam.id,
                    file_path=mp4_file,
                    stream_type=cam.default_stream,
                    expected_segment_sec=expected_sec,
                    skip_if_unchanged=True,
                )
                if result.clip is not None:
                    indexed += 1
                    if result.clip.is_locked:
                        locks_restored += 1
                elif result.action == "deleted_empty":
                    deleted_empty += 1
                else:
                    skipped += 1
            # Reclaim orphaned .sprite.jpg sheets whose parent .mp4 no longer exists.
            for sprite_file in cam_dir.rglob(f"*{AppConstants.SPRITE_SUFFIX}"):
                parent_mp4 = Path(str(sprite_file).removesuffix(AppConstants.SPRITE_SUFFIX))
                if not parent_mp4.is_file():
                    sprite_file.unlink(missing_ok=True)

        return ReconcileSummary(
            indexed=indexed,
            deleted_empty=deleted_empty,
            locks_restored=locks_restored,
            skipped=skipped,
        )
