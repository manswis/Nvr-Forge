"""Retention reaper and monotonic active-download clip lease manager.

Architectural Layer: Application Service / Storage Lifecycle.
Safety Invariants:
- Sole owner of clip deletions (MediaMTX uses ``recordDeleteAfter: 0s``).
- Guards age-based expiry behind NTP clock sanity (``year >= 2026``).
- Respects ``is_locked``, ``.locked`` sidecars, and monotonic TTL download leases.
"""

from __future__ import annotations

import math
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import LockQuotaPolicy
from app.domain.errors import ValidationError
from app.domain.interfaces import Clock, MountInspector, RecordingRepository
from app.domain.models import (
    CameraRecord,
    RecordingClip,
    RetentionPolicy,
    RetentionRunSummary,
)
from app.services.recording_indexer import (
    remove_lock_sidecar,
    remove_sprite_sidecar,
    sidecar_path_for_clip,
)

_SAFE_RECORDING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_LEASE_TOKEN_BYTES = 8
_LEASE_PARTS_EXPECTED = 3
_PERCENT_DIVISOR = 100.0


class SystemClock:
    """Default production Clock backed by wall-clock epoch and monotonic timer."""

    def now_epoch_sec(self) -> int:
        """Return current Unix epoch seconds."""
        return int(time.time())

    def monotonic(self) -> float:
        """Return monotonic seconds unaffected by NTP/wall-clock jumps."""
        return time.monotonic()


class ClipLeaseManager:
    """Manages self-expiring monotonic TTL lease files protecting active clip exports."""

    def __init__(self, leases_dir: Path, clock: Clock | None = None) -> None:
        self._leases_dir = leases_dir
        self._clock = clock or SystemClock()

    def acquire(
        self,
        recording_id: str,
        ttl_sec: float = AppConstants.CLIP_LEASE_DEFAULT_TTL_SEC,
    ) -> Path:
        """Create a monotonic TTL lease file protecting ``recording_id`` from reaping."""
        clean_id = recording_id.strip()
        if not _SAFE_RECORDING_ID_RE.fullmatch(clean_id):
            raise ValidationError(f"Unsafe recording_id for lease file: {recording_id!r}")
        if not math.isfinite(ttl_sec) or ttl_sec <= 0.0:
            raise ValidationError(f"Lease ttl_sec must be finite and positive, got {ttl_sec}")

        self._leases_dir.mkdir(parents=True, exist_ok=True)
        token = secrets.token_hex(_LEASE_TOKEN_BYTES)
        lease_path = self._leases_dir / f"{clean_id}.{token}{AppConstants.CLIP_LEASE_SUFFIX}"
        expiry = self._clock.monotonic() + ttl_sec
        lease_path.write_text(f"{expiry:.6f}\n", encoding="utf-8")
        return lease_path

    def release(self, lease_path: Path) -> None:
        """Release an acquired lease file safely."""
        lease_path.unlink(missing_ok=True)

    def active_leased_ids(self) -> set[str]:
        """Return recording IDs with non-expired leases and clean expired/malformed files."""
        if not self._leases_dir.is_dir():
            return set()
        now_mono = self._clock.monotonic()
        active: set[str] = set()
        for entry in sorted(self._leases_dir.glob(f"*{AppConstants.CLIP_LEASE_SUFFIX}")):
            if not entry.is_file():
                continue
            parts = entry.name.split(".")
            if len(parts) != _LEASE_PARTS_EXPECTED:
                entry.unlink(missing_ok=True)
                continue
            rec_id = parts[0]
            try:
                expiry = float(entry.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                entry.unlink(missing_ok=True)
                continue
            if not math.isfinite(expiry) or expiry <= now_mono:
                entry.unlink(missing_ok=True)
                continue
            active.add(rec_id)
        return active


def _validate_policy(policy: RetentionPolicy) -> None:
    """Validate retention policy thresholds before running any destructive step."""
    if policy.default_retention_days <= 0:
        raise ValidationError(
            f"default_retention_days must be positive, got {policy.default_retention_days}"
        )
    if policy.max_storage_gb < 0.0:
        raise ValidationError(f"max_storage_gb cannot be negative, got {policy.max_storage_gb}")
    if policy.min_free_disk_gb < 0.0:
        raise ValidationError(
            f"min_free_disk_gb cannot be negative, got {policy.min_free_disk_gb}"
        )
    if not (0 <= policy.max_locked_quota_pct <= int(_PERCENT_DIVISOR)):
        raise ValidationError(
            f"max_locked_quota_pct must be in 0..100, got {policy.max_locked_quota_pct}"
        )


class RetentionReaper:
    """Enforces age expiry, locked-clip quota cap, disk-space floor, and empty-dir cleanup."""

    def __init__(
        self,
        recordings_root: Path,
        recording_repo: RecordingRepository,
        mount_inspector: MountInspector,
        lease_manager: ClipLeaseManager,
        clock: Clock | None = None,
    ) -> None:
        self._recordings_root = recordings_root
        self._repo = recording_repo
        self._inspector = mount_inspector
        self._leases = lease_manager
        self._clock = clock or SystemClock()

    def _delete_clip_file(self, clip: RecordingClip) -> bool:
        """Delete an unlocked clip file safely if contained under root and lacking .locked pin."""
        root_resolved = self._recordings_root.resolve()
        candidate = Path(clip.file_path).resolve()
        if not candidate.is_relative_to(root_resolved):
            return False
        if sidecar_path_for_clip(candidate).is_file():
            return False
        candidate.unlink(missing_ok=True)
        remove_sprite_sidecar(candidate)
        return True

    def _prune_empty_dirs(self) -> int:
        """Remove empty subdirectories beneath ``recordings_root`` bottom-up."""
        if not self._recordings_root.is_dir():
            return 0
        pruned = 0
        subdirs = [p for p in self._recordings_root.rglob("*") if p.is_dir()]
        for directory in sorted(subdirs, key=lambda p: len(p.parts), reverse=True):
            try:
                directory.rmdir()
                pruned += 1
            except OSError:
                continue
        return pruned

    def _expire_by_age(
        self,
        cameras: list[CameraRecord],
        policy: RetentionPolicy,
        now_dt: datetime,
        leased_ids: set[str],
    ) -> tuple[int, int, int]:
        """Delete unlocked clips past per-camera or global retention window."""
        expired_deleted = 0
        leased_skipped = 0
        freed_bytes = 0
        to_remove_ids: list[str] = []

        for cam in cameras:
            days = (
                cam.retention_days_override
                if cam.retention_days_override is not None
                else policy.default_retention_days
            )
            effective_days = max(1, days)
            cutoff_utc = (now_dt - timedelta(days=effective_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            for clip in self._repo.list_expired_unlocked(cam.id, cutoff_utc):
                if clip.id in leased_ids:
                    leased_skipped += 1
                    continue
                if self._delete_clip_file(clip):
                    to_remove_ids.append(clip.id)
                    expired_deleted += 1
                    freed_bytes += clip.size_bytes

        self._repo.delete_by_ids(to_remove_ids)
        return expired_deleted, leased_skipped, freed_bytes

    def _enforce_locked_quota(
        self,
        policy: RetentionPolicy,
        quota_base_bytes: int,
        leased_ids: set[str],
    ) -> tuple[bool, int, int]:
        """Check locked storage cap and optionally unpin oldest locked clips."""
        _, locked_bytes = self._repo.total_bytes_summary()
        max_locked_bytes = int(quota_base_bytes * (policy.max_locked_quota_pct / _PERCENT_DIVISOR))
        if locked_bytes <= max_locked_bytes:
            return False, 0, 0
        if policy.lock_quota_policy != LockQuotaPolicy.UNPIN_OLDEST:
            return True, 0, 0

        unpinned = 0
        leased_skipped = 0
        for clip in self._repo.list_oldest_locked(AppConstants.RETENTION_REAPER_BATCH_SIZE):
            if locked_bytes <= max_locked_bytes:
                break
            if clip.id in leased_ids:
                leased_skipped += 1
                continue
            remove_lock_sidecar(Path(clip.file_path))
            self._repo.set_locked(clip.id, False)
            locked_bytes -= clip.size_bytes
            unpinned += 1
        return True, unpinned, leased_skipped

    def _prune_by_disk_quota(
        self,
        max_storage_bytes: int,
        min_free_bytes: int,
        initial_free_bytes: int,
        leased_ids: set[str],
    ) -> tuple[int, int, int]:
        """Delete oldest unlocked clips until storage cap and free-disk floor are satisfied."""
        quota_deleted = 0
        leased_skipped = 0
        freed_bytes = 0
        current_free = initial_free_bytes
        total_bytes, _ = self._repo.total_bytes_summary()

        def _needs_reclaim() -> bool:
            over_cap = max_storage_bytes > 0 and total_bytes > max_storage_bytes
            below_floor = min_free_bytes > 0 and current_free < min_free_bytes
            return over_cap or below_floor

        while _needs_reclaim():
            candidates = self._repo.list_oldest_unlocked(AppConstants.RETENTION_REAPER_BATCH_SIZE)
            batch_ids: list[str] = []
            for clip in candidates:
                if not _needs_reclaim():
                    break
                if clip.id in leased_ids:
                    leased_skipped += 1
                    continue
                if self._delete_clip_file(clip):
                    batch_ids.append(clip.id)
                    quota_deleted += 1
                    freed_bytes += clip.size_bytes
                    total_bytes -= clip.size_bytes
                    current_free += clip.size_bytes
            if not batch_ids:
                break
            self._repo.delete_by_ids(batch_ids)

        return quota_deleted, leased_skipped, freed_bytes

    def run_once(
        self,
        cameras: list[CameraRecord],
        policy: RetentionPolicy,
    ) -> RetentionRunSummary:
        """Execute one deterministic retention cycle across age, locked cap, and disk floor."""
        _validate_policy(policy)
        now_dt = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)
        clock_synced = now_dt.year >= AppConstants.MIN_RETENTION_VALID_YEAR
        leased_ids = self._leases.active_leased_ids()

        expired_deleted = 0
        leased_skipped = 0
        freed_bytes = 0
        if clock_synced:
            expired_deleted, exp_leased, exp_freed = self._expire_by_age(
                cameras, policy, now_dt, leased_ids
            )
            leased_skipped += exp_leased
            freed_bytes += exp_freed

        disk = self._inspector.disk_usage(self._recordings_root)
        max_storage_bytes = int(policy.max_storage_gb * AppConstants.BYTES_PER_GB)
        min_free_bytes = int(policy.min_free_disk_gb * AppConstants.BYTES_PER_GB)
        quota_base = max_storage_bytes if max_storage_bytes > 0 else disk.total_bytes

        locked_exceeded, locked_unpinned, lock_leased = self._enforce_locked_quota(
            policy, quota_base, leased_ids
        )
        leased_skipped += lock_leased

        quota_deleted, quota_leased, quota_freed = self._prune_by_disk_quota(
            max_storage_bytes=max_storage_bytes,
            min_free_bytes=min_free_bytes,
            initial_free_bytes=disk.free_bytes + freed_bytes,
            leased_ids=leased_ids,
        )
        leased_skipped += quota_leased
        freed_bytes += quota_freed
        dirs_pruned = self._prune_empty_dirs()

        return RetentionRunSummary(
            skipped_clock_unsynced=not clock_synced,
            expired_deleted=expired_deleted,
            quota_deleted=quota_deleted,
            locked_unpinned=locked_unpinned,
            leased_skipped=leased_skipped,
            freed_bytes=freed_bytes,
            dirs_pruned=dirs_pruned,
            locked_quota_exceeded=locked_exceeded,
        )
