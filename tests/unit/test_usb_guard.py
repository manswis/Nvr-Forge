"""Exhaustive stress unit tests for UsbStorageGuard, mount parsing, and remount-ro detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import CameraEventType, StorageHealthReason
from app.domain.errors import StorageUnavailableError
from app.domain.models import DiskUsageStats, MountEntry
from app.services.usb_guard import (
    PosixMountInspector,
    UsbStorageGuard,
    parse_proc_mounts,
    resolve_mount_for_path,
)


class _StubMountInspector:
    """Controllable MountInspector simulating mount tables, st_dev IDs, and disk errors."""

    def __init__(
        self,
        mounts: list[MountEntry],
        dev_ids: dict[Path, int] | None = None,
        usage: DiskUsageStats | None = None,
        stat_error: Exception | None = None,
        usage_error: Exception | None = None,
    ) -> None:
        self._mounts = mounts
        self._dev_ids = dev_ids or {}
        self._usage = usage or DiskUsageStats(100_000, 20_000, 80_000)
        self._stat_error = stat_error
        self._usage_error = usage_error

    def read_mounts(self) -> list[MountEntry]:
        return list(self._mounts)

    def stat_device_id(self, path: Path) -> int:
        if self._stat_error is not None:
            raise self._stat_error
        return self._dev_ids.get(path, 1)

    def disk_usage(self, path: Path) -> DiskUsageStats:
        if self._usage_error is not None:
            raise self._usage_error
        return self._usage


@pytest.mark.unit
def test_parse_proc_mounts_and_boundary_resolution(tmp_path: Path) -> None:
    """Parses escaped mount entries, ignores malformed rows, and enforces exact path boundaries."""
    raw = (
        "\n"
        "malformed_short_line only_two\n"
        "/dev/sda1 / ext4 rw,relatime 0 1\n"
        "/dev/sdb1 /mnt/usb\\040drive\\011x ext4 rw,noatime 0 0\n"
        "/dev/sdc1 /storage ext4 rw,errors=remount-ro 0 0\n"
        "/dev/sdd1 /storage/nested/sub xfs ro,nosuid 0 0\n"
        "/dev/sde1 /weird\\012line\\134dir btrfs rw 0 0\n"
    )
    mounts = parse_proc_mounts(raw)
    assert len(mounts) == 5
    assert mounts[1].mount_point == "/mnt/usb drive\tx"
    assert mounts[4].mount_point == "/weird\nline\\dir"

    # Deepest match wins, and /storage2 does NOT falsely match /storage
    assert resolve_mount_for_path(Path("/storage/recordings/cam_1"), mounts) == mounts[2]
    assert resolve_mount_for_path(Path("/storage/nested/sub/a"), mounts) == mounts[3]
    assert resolve_mount_for_path(Path("/storage2/other"), mounts) == mounts[0]
    assert resolve_mount_for_path(tmp_path, []) is None


@pytest.mark.unit
def test_posix_mount_inspector_real_and_missing_mounts_file(tmp_path: Path) -> None:
    """Reads fake /proc/mounts file, returns empty on missing file, and stats real temp dir."""
    fake_mounts = tmp_path / "proc_mounts"
    fake_mounts.write_text("/dev/sda1 / ext4 rw,relatime 0 0\n", encoding="utf-8")
    inspector = PosixMountInspector(mounts_path=fake_mounts)
    entries = inspector.read_mounts()
    assert len(entries) == 1
    assert entries[0].fs_type == "ext4"
    assert inspector.stat_device_id(tmp_path) == tmp_path.stat().st_dev
    usage = inspector.disk_usage(tmp_path)
    assert usage.total_bytes > 0 and usage.free_bytes >= 0

    missing_inspector = PosixMountInspector(mounts_path=tmp_path / "does_not_exist")
    assert missing_inspector.read_mounts() == []


@pytest.mark.unit
def test_usb_storage_guard_all_failure_modes_and_event_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stress-tests every storage fault, recovery, deduplicated USB_OFFLINE events, and cleanup."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    ev_repo = SqliteEventRepository(db)

    root_dir = tmp_path / "root"
    root_dir.mkdir()
    storage_dir = tmp_path / "storage"

    # 1. Missing directory
    guard_missing = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector([]),
        event_repo=ev_repo,
        utc_now=lambda: "2026-12-05T10:00:00Z",
        root_path=root_dir,
    )
    assert guard_missing.storage_dir == storage_dir
    st = guard_missing.check_health()
    assert not st.healthy and st.reason == StorageHealthReason.MISSING_DIR

    # 2. Path exists as a regular file instead of a directory
    storage_dir.write_text("not a dir", encoding="utf-8")
    assert guard_missing.check_health().reason == StorageHealthReason.MISSING_DIR
    storage_dir.unlink()

    # 3. Missing .nvr_usb_mounted sentinel
    storage_dir.mkdir()
    with pytest.raises(StorageUnavailableError):
        guard_missing.assert_healthy()
    # Second identical failure deduplicates event emission
    with pytest.raises(StorageUnavailableError):
        guard_missing.assert_healthy()
    assert len(ev_repo.list_events()) == 1
    assert ev_repo.list_events()[0].event_type == CameraEventType.USB_OFFLINE.value

    # Create sentinel for remaining checks
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).write_text("ok\n", encoding="utf-8")

    # 4. Same st_dev as root (USB unmounted -> would write onto rootfs!) + event_repo=None branch
    guard_same_dev = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector([], dev_ids={storage_dir: 7, root_dir: 7}),
        root_path=root_dir,
    )
    assert guard_same_dev.check_health().reason == StorageHealthReason.SAME_DEVICE_AS_ROOT
    with pytest.raises(StorageUnavailableError):
        guard_same_dev.assert_healthy()

    # Default PosixMountInspector constructor branch
    assert UsbStorageGuard(storage_dir=tmp_path / "absent").check_health().reason == (
        StorageHealthReason.MISSING_DIR
    )

    # 5. stat_device_id OSError
    guard_stat_err = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector([], stat_error=OSError("stale NFS/USB handle")),
        root_path=root_dir,
    )
    assert guard_stat_err.check_health().reason == StorageHealthReason.WRITE_PROBE_FAILED

    # 6. Forbidden non-POSIX filesystems (exfat, vfat, ntfs, fuseblk)
    resolved_storage = str(storage_dir.resolve())
    for bad_fs in AppConstants.USB_FORBIDDEN_FILESYSTEMS:
        g_fs = UsbStorageGuard(
            storage_dir=storage_dir,
            mount_inspector=_StubMountInspector(
                [MountEntry("/dev/sdb1", resolved_storage, bad_fs, ("rw",))],
                dev_ids={storage_dir: 2, root_dir: 1},
            ),
            root_path=root_dir,
        )
        res = g_fs.check_health()
        assert not res.healthy
        assert res.reason == StorageHealthReason.UNSUPPORTED_FS
        assert res.fs_type == bad_fs

    # 7. Read-only remount (errors=remount-ro)
    g_ro = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector(
            [MountEntry("/dev/sdb1", resolved_storage, "ext4", ("ro", "relatime"))],
            dev_ids={storage_dir: 2, root_dir: 1},
        ),
        root_path=root_dir,
    )
    res_ro = g_ro.check_health()
    assert not res_ro.healthy and res_ro.reason == StorageHealthReason.READ_ONLY_MOUNT

    # 8. Write probe OSError & disk_usage OSError
    g_usage_err = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector(
            [MountEntry("/dev/sdb1", resolved_storage, "ext4", ("rw",))],
            dev_ids={storage_dir: 2, root_dir: 1},
            usage_error=OSError("I/O error"),
        ),
        root_path=root_dir,
    )
    assert g_usage_err.check_health().reason == StorageHealthReason.WRITE_PROBE_FAILED

    def _boom_open(self: Path, *args: object, **kwargs: object) -> object:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "open", _boom_open)
    g_write_err = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector(
            [MountEntry("/dev/sdb1", resolved_storage, "ext4", ("rw",))],
            dev_ids={storage_dir: 2, root_dir: 1},
        ),
        root_path=root_dir,
    )
    assert g_write_err.check_health().reason == StorageHealthReason.WRITE_PROBE_FAILED
    monkeypatch.undo()

    # 9. Healthy path (separate mount + ext4 + rw + write probe cleanup + event reset on recovery)
    healthy_inspector = _StubMountInspector(
        [MountEntry("/dev/sdb1", resolved_storage, "ext4", ("rw", "noatime"))],
        dev_ids={storage_dir: 2, root_dir: 1},
        usage=DiskUsageStats(1_000_000, 100_000, 900_000),
    )
    guard_ok = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=healthy_inspector,
        event_repo=ev_repo,
        root_path=root_dir,
    )
    ok_status = guard_ok.assert_healthy()
    assert ok_status.healthy is True
    assert ok_status.reason == StorageHealthReason.OK
    assert ok_status.fs_type == "ext4"
    assert ok_status.free_bytes == 900_000
    # Verify no leftover probe files remain
    assert list(storage_dir.glob(f"{AppConstants.USB_WRITE_PROBE_PREFIX}*")) == []

    # 10. require_separate_mount=False + default inspector/utc_now works on local dev mounts
    guard_relaxed = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector([]),
        require_separate_mount=False,
    )
    relaxed = guard_relaxed.assert_healthy()
    assert relaxed.healthy is True and relaxed.fs_type is None

    # Trigger default utc_now + event_repo path on fault without custom clock
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).unlink()
    guard_default_clock = UsbStorageGuard(
        storage_dir=storage_dir,
        mount_inspector=_StubMountInspector([]),
        event_repo=ev_repo,
        require_separate_mount=False,
    )
    with pytest.raises(StorageUnavailableError):
        guard_default_clock.assert_healthy()
    assert len(ev_repo.list_events()) == 2
