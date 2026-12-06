"""Exhaustive stress unit tests for RetentionReaper, ClipLeaseManager, and NTP/quota guards."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.database import SqliteDatabase
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import LockQuotaPolicy, RecordingStatus
from app.domain.errors import ValidationError
from app.domain.models import (
    CameraRecord,
    DiskUsageStats,
    MountEntry,
    RecordingClip,
    RetentionPolicy,
)
from app.services.recording_indexer import sidecar_path_for_clip, write_lock_sidecar
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper, SystemClock


class _FakeClock:
    """Deterministic Clock for testing NTP unsynced boots, age windows, and TTL leases."""

    def __init__(self, epoch_sec: int, mono_sec: float = 1000.0) -> None:
        self.epoch_sec = epoch_sec
        self.mono_sec = mono_sec

    def now_epoch_sec(self) -> int:
        return self.epoch_sec

    def monotonic(self) -> float:
        return self.mono_sec


class _FakeInspector:
    """Controllable MountInspector reporting synthetic disk capacity."""

    def __init__(self, total_bytes: int, free_bytes: int) -> None:
        self._usage = DiskUsageStats(total_bytes, total_bytes - free_bytes, free_bytes)

    def read_mounts(self) -> list[MountEntry]:  # pragma: no cover
        return []

    def stat_device_id(self, path: Path) -> int:  # pragma: no cover
        return 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return self._usage


def _make_clip(
    clip_id: str,
    camera_id: str,
    start_utc: str,
    end_utc: str,
    file_path: Path,
    size_bytes: int = 1000,
    is_locked: bool = False,
) -> RecordingClip:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"X" * min(size_bytes, 64))
    return RecordingClip(
        id=clip_id,
        camera_id=camera_id,
        start_utc=start_utc,
        end_utc=end_utc,
        duration_sec=180.0,
        size_bytes=size_bytes,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=True,
        file_path=str(file_path),
        is_locked=is_locked,
        status=RecordingStatus.COMPLETE.value,
    )


@pytest.mark.unit
def test_system_clock_and_clip_lease_manager_stress(tmp_path: Path) -> None:
    """Covers lease acquire/release, monotonic expiry, corrupt lease cleanup, and validation."""
    sys_clk = SystemClock()
    assert sys_clk.now_epoch_sec() > 0
    assert sys_clk.monotonic() >= 0.0

    # Default clock branch works cleanly
    assert ClipLeaseManager(tmp_path / "default_leases").active_leased_ids() == set()

    clock = _FakeClock(epoch_sec=1796479200, mono_sec=500.0)
    leases_dir = tmp_path / "leases"
    mgr = ClipLeaseManager(leases_dir, clock=clock)

    # Non-existent leases directory returns empty cleanly
    assert mgr.active_leased_ids() == set()

    # Validation guards
    for bad_id in ("", "../evil", "clip.with.dot", "a" * 129):
        with pytest.raises(ValidationError):
            mgr.acquire(bad_id)
    for bad_ttl in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            mgr.acquire("clip_1", ttl_sec=bad_ttl)

    # Acquire two leases and verify active set
    l1 = mgr.acquire("clip_1", ttl_sec=60.0)
    l2 = mgr.acquire("clip_2", ttl_sec=10.0)
    assert mgr.active_leased_ids() == {"clip_1", "clip_2"}

    # Inject corrupt/malformed/non-finite/directory lease entries -> safely skipped/cleaned
    (leases_dir / "bad_name.lease").write_text("9999.0", encoding="utf-8")
    (leases_dir / "clip_3.tok.lease").write_text("not_a_float", encoding="utf-8")
    (leases_dir / "clip_4.tok.lease").write_text("nan", encoding="utf-8")
    (leases_dir / "dir_not_file.lease").mkdir()

    # Advance monotonic clock past l2 expiry (10s) but before l1 (60s)
    clock.mono_sec = 520.0
    assert mgr.active_leased_ids() == {"clip_1"}
    assert not l2.exists()
    assert not (leases_dir / "bad_name.lease").exists()
    assert not (leases_dir / "clip_3.tok.lease").exists()
    assert not (leases_dir / "clip_4.tok.lease").exists()

    mgr.release(l1)
    assert mgr.active_leased_ids() == set()


@pytest.mark.unit
def test_retention_reaper_ntp_guard_age_leases_sidecars_and_validation(tmp_path: Path) -> None:
    """Proves NTP year<2026 guard, per-cam override, leases, sidecar safety, and dir pruning."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteRecordingRepository(db)
    rec_root = tmp_path / "recordings"
    rec_root.mkdir()
    cam1 = CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:a", retention_days_override=3)
    cam2 = CameraRecord("2", "Cam 2", "6116915405", 0, "admin", "v1:b")

    # Clips across old/new, leased, sidecar-protected, locked, and out-of-root path escape
    c_old = _make_clip(
        "c_old", "1", "2026-12-01T00:00:00Z", "2026-12-01T00:03:00Z",
        rec_root / "cam_1" / "2026-12-01" / "old.mp4", 1000,
    )
    c_leased = _make_clip(
        "c_leased", "1", "2026-12-01T01:00:00Z", "2026-12-01T01:03:00Z",
        rec_root / "cam_1" / "2026-12-01" / "leased.mp4", 1000,
    )
    c_sidecar = _make_clip(
        "c_sidecar", "1", "2026-12-01T02:00:00Z", "2026-12-01T02:03:00Z",
        rec_root / "cam_1" / "2026-12-01" / "sidecar.mp4", 1000, is_locked=False,
    )
    write_lock_sidecar(Path(c_sidecar.file_path))
    c_fresh = _make_clip(
        "c_fresh", "1", "2026-12-09T00:00:00Z", "2026-12-09T00:03:00Z",
        rec_root / "cam_1" / "2026-12-09" / "fresh.mp4", 1000,
    )
    c_cam2_old = _make_clip(
        "c_cam2_old", "2", "2026-12-01T00:00:00Z", "2026-12-01T00:03:00Z",
        rec_root / "cam_2" / "2026-12-01" / "old2.mp4", 1000,
    )
    outside_file = tmp_path / "outside.mp4"
    c_escape = _make_clip(
        "c_escape", "1", "2026-12-01T00:00:00Z", "2026-12-01T00:03:00Z",
        outside_file, 1000,
    )
    for clip in (c_old, c_leased, c_sidecar, c_fresh, c_cam2_old, c_escape):
        repo.upsert_clip(clip)

    # 1. Invalid policies rejected
    unsynced_clock = _FakeClock(int(datetime(1970, 1, 2, tzinfo=UTC).timestamp()))
    leases = ClipLeaseManager(tmp_path / "leases", clock=unsynced_clock)
    reaper = RetentionReaper(
        rec_root, repo, _FakeInspector(10**11, 5 * 10**10), leases, clock=unsynced_clock
    )
    for bad_policy in (
        RetentionPolicy(default_retention_days=0),
        RetentionPolicy(default_retention_days=7, max_storage_gb=-1.0),
        RetentionPolicy(default_retention_days=7, min_free_disk_gb=-0.5),
        RetentionPolicy(default_retention_days=7, max_locked_quota_pct=101),
    ):
        with pytest.raises(ValidationError):
            reaper.run_once([cam1], bad_policy)

    # 2. Unsynced clock (1970) skips age expiry completely
    summary_unsynced = reaper.run_once([cam1, cam2], RetentionPolicy(default_retention_days=7))
    assert summary_unsynced.skipped_clock_unsynced is True
    assert summary_unsynced.expired_deleted == 0
    assert Path(c_old.file_path).exists()

    # 3. Synced clock (2026-12-10) expires cam1 (>3d) & cam2 (>7d), respects lease/sidecar/escape
    unsynced_clock.epoch_sec = int(datetime(2026, 12, 10, 12, 0, tzinfo=UTC).timestamp())
    leases.acquire("c_leased", ttl_sec=600.0)
    summary_age = reaper.run_once([cam1, cam2], RetentionPolicy(default_retention_days=7))
    assert summary_age.skipped_clock_unsynced is False
    assert summary_age.expired_deleted == 2  # c_old + c_cam2_old
    assert summary_age.leased_skipped == 1
    assert summary_age.freed_bytes == 2000
    assert summary_age.dirs_pruned >= 1  # empty cam_2/2026-12-01 (and cam_2) pruned
    assert not Path(c_old.file_path).exists()
    assert not Path(c_cam2_old.file_path).exists()
    assert Path(c_leased.file_path).exists()
    assert Path(c_sidecar.file_path).exists()
    assert Path(c_fresh.file_path).exists()
    assert outside_file.exists()  # Escape row refused safely!


@pytest.mark.unit
def test_retention_reaper_locked_quota_policies_and_disk_floor_eviction(tmp_path: Path) -> None:
    """Covers BLOCK_NEW_LOCKS vs UNPIN_OLDEST, max_storage_gb, free-disk floor, and loop guard."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteRecordingRepository(db)
    rec_root = tmp_path / "recordings"
    rec_root.mkdir()
    cam1 = CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:a")
    clock = _FakeClock(int(datetime(2026, 12, 10, 12, 0, tzinfo=UTC).timestamp()))
    leases = ClipLeaseManager(tmp_path / "leases", clock=clock)

    gb = AppConstants.BYTES_PER_GB
    cam_dir = rec_root / "cam_1"
    # 4 locked clips (1 GB each = 4 GB locked) + 2 unlocked + 1 sidecar-protected unlocked
    l1 = _make_clip(
        "l1", "1", "2026-12-09T01:00:00Z", "2026-12-09T01:03:00Z", cam_dir / "l1.mp4", gb, True
    )
    l2 = _make_clip(
        "l2", "1", "2026-12-09T02:00:00Z", "2026-12-09T02:03:00Z", cam_dir / "l2.mp4", gb, True
    )
    l3 = _make_clip(
        "l3", "1", "2026-12-09T03:00:00Z", "2026-12-09T03:03:00Z", cam_dir / "l3.mp4", gb, True
    )
    l4 = _make_clip(
        "l4", "1", "2026-12-09T03:30:00Z", "2026-12-09T03:33:00Z", cam_dir / "l4.mp4", gb, True
    )
    u1 = _make_clip(
        "u1", "1", "2026-12-09T04:00:00Z", "2026-12-09T04:03:00Z", cam_dir / "u1.mp4", gb, False
    )
    u_sc = _make_clip(
        "u_sc", "1", "2026-12-09T04:30:00Z", "2026-12-09T04:33:00Z", cam_dir / "usc.mp4", gb, False
    )
    u2 = _make_clip(
        "u2", "1", "2026-12-09T05:00:00Z", "2026-12-09T05:03:00Z", cam_dir / "u2.mp4", gb, False
    )
    for clip in (l1, l2, l3, l4, u1, u_sc, u2):
        repo.upsert_clip(clip)
    for pinned in (l1, l2, l3, l4, u_sc):
        write_lock_sidecar(Path(pinned.file_path))

    # Policy: max_storage_gb=6.0, max_locked_quota_pct=25 -> max_locked=1.5 GB (4 GB locked!)
    # 1. BLOCK_NEW_LOCKS flags locked_quota_exceeded without unpinning, deletes u1 to hit 6 GB
    reaper = RetentionReaper(rec_root, repo, _FakeInspector(10 * gb, 8 * gb), leases, clock=clock)
    res_block = reaper.run_once(
        [cam1],
        RetentionPolicy(
            default_retention_days=7,
            max_storage_gb=6.0,
            min_free_disk_gb=2.0,
            max_locked_quota_pct=25,
            lock_quota_policy=LockQuotaPolicy.BLOCK_NEW_LOCKS,
        ),
    )
    assert res_block.locked_quota_exceeded is True
    assert res_block.locked_unpinned == 0
    assert res_block.quota_deleted == 1  # u1 deleted to bring 7GB -> 6GB
    assert not Path(u1.file_path).exists()

    # 2. Lease l1 and u2, switch to UNPIN_OLDEST + max_locked=2.0 GB (8 GB * 25%):
    #    l1 is leased (skipped), l2 + l3 unpinned (4->2 GB, breaking BEFORE l4!),
    #    u_sc has .locked sidecar (protected!), l2 + l3 deleted to raise free 1GB -> 3GB!
    leases.acquire("l1", ttl_sec=600.0)
    leases.acquire("u2", ttl_sec=600.0)
    reaper_low_free = RetentionReaper(
        rec_root, repo, _FakeInspector(10 * gb, 1 * gb), leases, clock=clock
    )
    res_unpin = reaper_low_free.run_once(
        [cam1],
        RetentionPolicy(
            default_retention_days=7,
            max_storage_gb=8.0,
            min_free_disk_gb=3.0,
            max_locked_quota_pct=25,
            lock_quota_policy=LockQuotaPolicy.UNPIN_OLDEST,
        ),
    )
    assert res_unpin.locked_quota_exceeded is True
    assert res_unpin.locked_unpinned == 2  # l2 and l3 unpinned, loop stopped before l4
    assert sidecar_path_for_clip(Path(l4.file_path)).exists()
    assert not sidecar_path_for_clip(Path(l2.file_path)).exists()
    assert Path(u_sc.file_path).exists()  # Sidecar-protected even during quota reclaim!
    assert res_unpin.quota_deleted == 2  # l2 and l3 deleted to raise free 1GB -> 3GB
    assert res_unpin.leased_skipped == 1  # l1 skipped in lock phase; loop stopped before u2

    # 3. Remaining unlocked clips (u_sc sidecar-locked, u2 leased) cannot be deleted,
    #    and max_locked_quota_pct=0 with l1 leased exhausts the lock loop cleanly.
    res_stuck = reaper_low_free.run_once(
        [cam1],
        RetentionPolicy(
            default_retention_days=7,
            max_storage_gb=0.0,
            min_free_disk_gb=9.0,
            max_locked_quota_pct=0,
            lock_quota_policy=LockQuotaPolicy.UNPIN_OLDEST,
        ),
    )
    assert res_stuck.quota_deleted == 1  # l4 unpinned & deleted; u_sc & u2 preserved!
    assert res_stuck.leased_skipped >= 2  # l1 in lock phase + u2 in quota phase
    assert Path(u_sc.file_path).exists()
    assert Path(u2.file_path).exists()

    # Run once more when ZERO deletable clips remain -> loop terminates immediately
    res_noop = reaper_low_free.run_once(
        [cam1],
        RetentionPolicy(
            default_retention_days=7,
            max_storage_gb=0.0,
            min_free_disk_gb=9.0,
            max_locked_quota_pct=0,
            lock_quota_policy=LockQuotaPolicy.UNPIN_OLDEST,
        ),
    )
    assert res_noop.quota_deleted == 0
    assert res_noop.leased_skipped == 2  # l1 + u2

    # 4. Missing recordings_root + default SystemClock path returns dirs_pruned == 0 cleanly
    missing_reaper = RetentionReaper(
        tmp_path / "missing_rec_root", repo, _FakeInspector(10 * gb, 9 * gb), leases
    )
    assert missing_reaper.run_once([], RetentionPolicy(7, 0.0, 0.0)).dirs_pruned == 0
