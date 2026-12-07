"""USB external storage mount verification, POSIX filesystem guard, and remount-ro watchdog.

Architectural Layer: Application Service / Storage Infrastructure Guard.
Security & Safety Invariant: Prevents silent rootfs filling when an external USB drive
disconnects or remounts read-only (``errors=remount-ro``).
"""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import CameraEventType, StorageHealthReason
from app.domain.errors import StorageUnavailableError
from app.domain.interfaces import EventRepository, MountInspector
from app.domain.models import DiskUsageStats, MountEntry, StorageHealthStatus

_MIN_MOUNT_FIELDS = 4
_PROBE_TOKEN_BYTES = 8
_PROBE_PAYLOAD = b"nvr-forge-usb-probe"


def _unescape_mount_field(raw: str) -> str:
    """Decode Linux ``/proc/mounts`` octal escape sequences cleanly."""
    return (
        raw.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def parse_proc_mounts(content: str) -> list[MountEntry]:
    """Parse Linux ``/proc/mounts`` text into immutable MountEntry records."""
    entries: list[MountEntry] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < _MIN_MOUNT_FIELDS:
            continue
        device = _unescape_mount_field(parts[0])
        mount_point = _unescape_mount_field(parts[1])
        fs_type = parts[2].lower()
        options = tuple(opt.strip() for opt in parts[3].split(",") if opt.strip())
        entries.append(
            MountEntry(device=device, mount_point=mount_point, fs_type=fs_type, options=options)
        )
    return entries


def resolve_mount_for_path(target_path: Path, mounts: list[MountEntry]) -> MountEntry | None:
    """Return the deepest MountEntry matching ``target_path`` on exact path boundaries."""
    target = str(target_path.resolve())
    best: MountEntry | None = None
    best_len = -1
    for entry in mounts:
        normalized_mp = entry.mount_point.rstrip("/") or "/"
        is_match = (
            normalized_mp == "/"
            or target == normalized_mp
            or target.startswith(f"{normalized_mp}/")
        )
        if is_match and len(normalized_mp) >= best_len:
            best = entry
            best_len = len(normalized_mp)
    return best


class PosixMountInspector:
    """Real OS implementation of MountInspector reading ``/proc/mounts`` and POSIX stat."""

    def __init__(self, mounts_path: Path = Path(AppConstants.USB_PROC_MOUNTS_PATH)) -> None:
        self._mounts_path = mounts_path

    def read_mounts(self) -> list[MountEntry]:
        """Read and parse mount table; returns empty list when unavailable on non-Linux hosts."""
        try:
            content = self._mounts_path.read_text(encoding="utf-8")
        except OSError:
            return []
        return parse_proc_mounts(content)

    def stat_device_id(self, path: Path) -> int:
        """Return POSIX ``st_dev`` device ID for ``path``."""
        return path.stat().st_dev

    def disk_usage(self, path: Path) -> DiskUsageStats:
        """Return filesystem capacity metrics for ``path``."""
        usage = shutil.disk_usage(path)
        return DiskUsageStats(
            total_bytes=int(usage.total),
            used_bytes=int(usage.used),
            free_bytes=int(usage.free),
        )


def _default_utc_iso() -> str:
    """Return canonical UTC ISO-8601 timestamp string."""
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class UsbStorageGuard:
    """Verifies external USB recording storage health, sentinel, filesystem, and writability."""

    def __init__(
        self,
        storage_dir: Path,
        mount_inspector: MountInspector | None = None,
        event_repo: EventRepository | None = None,
        utc_now: Callable[[], str] | None = None,
        root_path: Path = Path(AppConstants.USB_ROOT_MOUNT_PATH),
        require_separate_mount: bool = True,
    ) -> None:
        self._storage_dir = storage_dir
        self._inspector = mount_inspector or PosixMountInspector()
        self._event_repo = event_repo
        self._utc_now = utc_now or _default_utc_iso
        self._root_path = root_path
        self._require_separate_mount = require_separate_mount
        self._last_unhealthy_reason: StorageHealthReason | None = None

    @property
    def storage_dir(self) -> Path:
        """Return monitored recording storage root path."""
        return self._storage_dir

    def _run_write_probe(self) -> None:
        """Write, fsync, and unlink a tiny probe file inside ``storage_dir``."""
        probe_name = f"{AppConstants.USB_WRITE_PROBE_PREFIX}{secrets.token_hex(_PROBE_TOKEN_BYTES)}"
        probe_path = self._storage_dir / probe_name
        try:
            with probe_path.open("wb") as handle:
                handle.write(_PROBE_PAYLOAD)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            probe_path.unlink(missing_ok=True)

    def check_health(self) -> StorageHealthStatus:
        """Execute full storage health checks without raising on storage faults."""
        if not self._storage_dir.exists() or not self._storage_dir.is_dir():
            return StorageHealthStatus(
                healthy=False,
                reason=StorageHealthReason.MISSING_DIR,
                detail=f"Storage directory missing: {self._storage_dir}",
            )

        sentinel = self._storage_dir / AppConstants.USB_SENTINEL_FILENAME
        if not sentinel.is_file():
            return StorageHealthStatus(
                healthy=False,
                reason=StorageHealthReason.SENTINEL_MISSING,
                detail=f"USB mount sentinel missing: {sentinel}",
            )

        if self._require_separate_mount:
            try:
                storage_dev = self._inspector.stat_device_id(self._storage_dir)
                root_dev = self._inspector.stat_device_id(self._root_path)
            except OSError as exc:
                return StorageHealthStatus(
                    healthy=False,
                    reason=StorageHealthReason.WRITE_PROBE_FAILED,
                    detail=f"Failed to stat storage/root device IDs: {exc}",
                )
            if storage_dev == root_dev:
                return StorageHealthStatus(
                    healthy=False,
                    reason=StorageHealthReason.SAME_DEVICE_AS_ROOT,
                    detail=f"Storage path {self._storage_dir} is on root filesystem (unmounted USB)",
                )

        mount = resolve_mount_for_path(self._storage_dir, self._inspector.read_mounts())
        fs_type = mount.fs_type if mount is not None else None
        if mount is not None:
            if mount.fs_type in AppConstants.USB_FORBIDDEN_FILESYSTEMS:
                return StorageHealthStatus(
                    healthy=False,
                    reason=StorageHealthReason.UNSUPPORTED_FS,
                    detail=f"Forbidden non-POSIX USB filesystem {mount.fs_type!r} (format as ext4)",
                    fs_type=mount.fs_type,
                )
            if "ro" in mount.options:
                return StorageHealthStatus(
                    healthy=False,
                    reason=StorageHealthReason.READ_ONLY_MOUNT,
                    detail=f"USB storage mounted read-only at {mount.mount_point} (remount-ro)",
                    fs_type=mount.fs_type,
                )

        try:
            self._run_write_probe()
            usage = self._inspector.disk_usage(self._storage_dir)
        except OSError as exc:
            return StorageHealthStatus(
                healthy=False,
                reason=StorageHealthReason.WRITE_PROBE_FAILED,
                detail=f"Storage write/stat probe failed: {exc}",
                fs_type=fs_type,
            )

        return StorageHealthStatus(
            healthy=True,
            reason=StorageHealthReason.OK,
            detail="Storage healthy and writable",
            fs_type=fs_type,
            free_bytes=usage.free_bytes,
            total_bytes=usage.total_bytes,
        )

    def assert_healthy(self) -> StorageHealthStatus:
        """Verify storage health, emitting deduplicated USB_OFFLINE events and raising on fault."""
        status = self.check_health()
        if status.healthy:
            self._last_unhealthy_reason = None
            return status

        if self._event_repo is not None and status.reason != self._last_unhealthy_reason:
            self._event_repo.append_event(
                ts_utc=self._utc_now(),
                camera_id=None,
                event_type=CameraEventType.USB_OFFLINE.value,
                detail=f"{status.reason.value}: {status.detail}",
            )
        self._last_unhealthy_reason = status.reason
        raise StorageUnavailableError(status.detail)
