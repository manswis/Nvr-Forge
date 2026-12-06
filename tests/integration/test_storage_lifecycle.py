"""End-to-end integration test for Batch 1 Storage & Lifecycle pipeline.

Unites UsbStorageGuard, RecordingIndexer, ClipLeaseManager, RetentionReaper, and SQLite WAL.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import LockQuotaPolicy, RecordingStatus
from app.domain.models import (
    CameraRecord,
    DiskUsageStats,
    MountEntry,
    ProbedMediaInfo,
    RetentionPolicy,
)
from app.services.recording_indexer import RecordingIndexer, write_lock_sidecar
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper
from app.services.usb_guard import UsbStorageGuard


class _IntegrationMountInspector:
    """Simulates a mounted ext4 USB 3.0 volume on a separate device from root."""

    def __init__(
        self,
        storage_dir: Path,
        root_dir: Path,
        total_bytes: int,
        free_bytes: int,
    ) -> None:
        self._storage_dir = storage_dir
        self._root_dir = root_dir
        self._usage = DiskUsageStats(total_bytes, total_bytes - free_bytes, free_bytes)

    def read_mounts(self) -> list[MountEntry]:
        return [
            MountEntry("/dev/nvme0n1p1", str(self._root_dir.resolve()), "ext4", ("rw",)),
            MountEntry("/dev/sda1", str(self._storage_dir.resolve()), "ext4", ("rw", "noatime")),
        ]

    def stat_device_id(self, path: Path) -> int:
        return 200 if path == self._storage_dir else 100

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return self._usage


class _IntegrationClock:
    def __init__(self, epoch_sec: int, mono_sec: float = 100.0) -> None:
        self._epoch = epoch_sec
        self._mono = mono_sec

    def now_epoch_sec(self) -> int:
        return self._epoch

    def monotonic(self) -> float:
        return self._mono


class _IntegrationProber:
    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        if "08-06-00" in file_path.name:
            return None
        if "2026-12-10" in file_path.name:
            return ProbedMediaInfo(18.0, AppConstants.CODEC_H265, 800, 448, True)
        return ProbedMediaInfo(180.0, AppConstants.CODEC_H265, 800, 448, True)


@pytest.mark.integration
def test_storage_lifecycle_end_to_end_guard_index_lock_and_reap(tmp_path: Path) -> None:
    """Simulates USB mount check -> reconcile orphans + .locked -> lease export -> retention reap."""
    root_dir = tmp_path / "root"
    root_dir.mkdir()
    storage_dir = tmp_path / "usb_storage"
    rec_root = storage_dir / AppConstants.RECORDINGS_SUBDIR
    cam_dir = rec_root / "cam_1" / "2026-12-01"
    cam_dir.mkdir(parents=True)
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).write_text("mounted\n", encoding="utf-8")

    # 1. Initialize SQLite WAL DB on separate internal control dir
    db = SqliteDatabase(tmp_path / "data" / AppConstants.DB_FILENAME)
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)

    cam = CameraRecord(
        "1", "50ft Road", "6233744713", 0, "admin", "v1:pw", retention_days_override=7
    )
    cam_repo.upsert(cam)

    # 2. Verify USB storage health via UsbStorageGuard
    inspector = _IntegrationMountInspector(
        storage_dir, root_dir, total_bytes=10**11, free_bytes=8 * 10**10
    )
    guard = UsbStorageGuard(
        storage_dir, mount_inspector=inspector, event_repo=ev_repo, root_path=root_dir
    )
    assert guard.assert_healthy().healthy is True

    # 3. Populate recordings: expired unlocked, expired locked (.locked), partial, and corrupt
    expired_f = cam_dir / "2026-12-01_08-00-00-000000.mp4"
    locked_f = cam_dir / "2026-12-01_08-03-00-000000.mp4"
    corrupt_f = cam_dir / "2026-12-01_08-06-00-000000.mp4"
    fresh_dir = rec_root / "cam_1" / "2026-12-10"
    fresh_dir.mkdir(parents=True)
    partial_f = fresh_dir / "2026-12-10_08-00-00-000000.mp4"

    for path in (expired_f, locked_f, corrupt_f, partial_f):
        path.write_bytes(b"M" * 4096)
    write_lock_sidecar(locked_f)

    # 4. Reconcile storage: index valid clips, restore lock from sidecar, delete corrupt clip
    indexer = RecordingIndexer(rec_root, rec_repo, prober=_IntegrationProber())
    reconcile = indexer.reconcile_storage(cam_repo.list_all())
    assert reconcile.indexed == 3
    assert reconcile.deleted_empty == 1
    assert reconcile.locks_restored == 1
    assert not corrupt_f.exists()

    # Verify total_bytes_summary reflects 3 indexed clips (1 locked)
    total_b, locked_b = rec_repo.total_bytes_summary()
    assert total_b == 3 * 4096
    assert locked_b == 4096

    # 5. Run RetentionReaper on 2026-12-10: expire old unlocked clip, keep locked & partial
    clock = _IntegrationClock(int(datetime(2026, 12, 10, 12, 0, tzinfo=UTC).timestamp()))
    leases = ClipLeaseManager(tmp_path / "leases", clock=clock)
    reaper = RetentionReaper(rec_root, rec_repo, inspector, leases, clock=clock)
    reap = reaper.run_once(
        cam_repo.list_all(),
        RetentionPolicy(
            default_retention_days=7,
            max_storage_gb=0.0,
            min_free_disk_gb=10.0,
            max_locked_quota_pct=25,
            lock_quota_policy=LockQuotaPolicy.BLOCK_NEW_LOCKS,
        ),
    )
    assert reap.skipped_clock_unsynced is False
    assert reap.expired_deleted == 1
    assert not expired_f.exists()
    assert locked_f.exists()
    assert partial_f.exists()

    remaining = rec_repo.list_in_range("1", "2026-12-01T00:00:00Z", "2026-12-11T00:00:00Z")
    assert len(remaining) == 2
    assert {c.status for c in remaining} == {
        RecordingStatus.COMPLETE.value,
        RecordingStatus.PARTIAL.value,
    }
