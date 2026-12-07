"""Unit tests for RecorderManager single-per-camera RPC lock, precedence, and run_rpc IPC."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import CameraSessionOutcome, RecordingMode, StreamProfile
from app.domain.errors import (
    CameraOfflineError,
    MediaServerError,
    ProtocolParseError,
    SlotBusyError,
    ValidationError,
)
from app.domain.models import CameraRecord, DiskUsageStats, MountEntry, RetentionPolicy
from app.services.kp2p.stream_worker import CameraStreamWorker
from app.services.kp2p.ws_client import InBandRpcChannel
from app.services.mediamtx_manager import MediaMtxControlClient
from app.services.recorder_manager import RecorderManager
from app.services.recording_indexer import RecordingIndexer
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper
from app.services.usb_guard import UsbStorageGuard
from app.services.vault import AesGcmVault
from app.services.webhook_notifier import WebhookNotifier


class _StubClock:
    def __init__(self, epoch: int = 1_796_600_000, mono: float = 100.0) -> None:
        self.epoch = epoch
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return self.mono


class _StubInspector:
    def __init__(self, root: Path) -> None:
        self._root = root

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._root.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 2 if path == self._root else 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return DiskUsageStats(10**11, 10**10, 9 * 10**10)


class _StubChannel(InBandRpcChannel):
    def __init__(self, outcome: dict[str, object] | Exception, delay_sec: float = 0.0) -> None:
        super().__init__()
        self.outcome = outcome
        self.delay_sec = delay_sec
        self.in_flight = 0
        self.max_in_flight = 0

    async def execute(
        self,
        request_body: dict[str, object],
        timeout_sec: float = AppConstants.INBAND_RPC_TIMEOUT_SEC,
    ) -> dict[str, object]:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay_sec > 0:
                await asyncio.sleep(self.delay_sec)
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome
        finally:
            self.in_flight -= 1


def _make_manager(
    tmp_path: Path,
    *,
    rpc_channels: dict[str, InBandRpcChannel] | None = None,
    idle_executor: object = None,
    lock_wait_sec: float = 0.5,
) -> tuple[RecorderManager, SqliteCameraRepository, AesGcmVault, _StubClock]:
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    vault = AesGcmVault(b"R" * AppConstants.VAULT_KEY_BYTES)
    clk = _StubClock()
    storage = tmp_path / "storage"
    storage.mkdir(exist_ok=True)
    (storage / AppConstants.USB_SENTINEL_FILENAME).write_text("ok\n", encoding="utf-8")
    inspector = _StubInspector(storage)
    usb_guard = UsbStorageGuard(storage, inspector, ev_repo, root_path=tmp_path / "root")
    indexer = RecordingIndexer(storage / "recordings", rec_repo)
    reaper = RetentionReaper(
        storage / "recordings", rec_repo, inspector, ClipLeaseManager(tmp_path / "leases")
    )

    async def _noop_session(
        _c: CameraRecord,
        _p: str,
        _s: StreamProfile,
        _w: CameraStreamWorker,
        _e: asyncio.Event,
    ) -> CameraSessionOutcome:
        return CameraSessionOutcome.STREAMING_COMPLETED  # pragma: no cover

    mgr = RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=usb_guard,
        indexer=indexer,
        reaper=reaper,
        mediamtx=MediaMtxControlClient("pw"),
        notifier=WebhookNotifier(),
        session_runner=_noop_session,
        retention_policy=RetentionPolicy(default_retention_days=7),
        clock=clk,
        rpc_channels=rpc_channels,
        idle_rpc_executor=idle_executor,  # type: ignore[arg-type]
        rpc_lock_wait_sec=lock_wait_sec,
    )
    return mgr, cam_repo, vault, clk


@pytest.mark.unit
async def test_recorder_rpc_lock_prevents_interleaving_and_enforces_timeout(
    tmp_path: Path,
) -> None:
    """Concurrent setup_rpc and run_rpc serialize strictly under one per-camera lock."""
    ch = _StubChannel({"option": "success"}, delay_sec=0.04)
    channels: dict[str, InBandRpcChannel] = {"c1": ch}
    mgr, cam_repo, vault, _clk = _make_manager(tmp_path, rpc_channels=channels, lock_wait_sec=0.5)
    cam = CameraRecord(
        "c1", "50ft", "6233744713", 0, "admin", vault.encrypt("pw"), recording_mode="live_only"
    )
    cam_repo.upsert(cam)
    handlers = mgr.ipc_handlers()

    r1, r2 = await asyncio.gather(
        handlers["setup_rpc"]({"camera_id": "c1", "request_body": {"Method": "get"}}),
        handlers["run_rpc"]({"camera_id": "c1", "request_body": {"Method": "get"}}),
    )
    assert r1["in_band"] is True
    assert r2["status"] == "ok" and r2["in_band"] is True
    assert ch.max_in_flight == 1

    # Lock timeout returns typed busy
    mgr_short, cam_repo2, vault2, _ = _make_manager(
        tmp_path / "t2",
        rpc_channels={"c1": _StubChannel({"ok": 1}, delay_sec=0.1)},
        lock_wait_sec=0.01,
    )
    cam_repo2.upsert(
        CameraRecord("c1", "50ft", "6233744713", 0, "admin", vault2.encrypt("pw"))
    )
    t_first = asyncio.create_task(mgr_short.execute_camera_rpc("c1", {"Method": "get"}))
    await asyncio.sleep(0.005)
    t_second = await mgr_short.execute_camera_rpc("c1", {"Method": "get"})
    await t_first
    assert t_second == {"status": "busy", "reason": "lock_timeout"}


@pytest.mark.unit
async def test_recorder_rpc_all_precedence_and_error_branches(tmp_path: Path) -> None:
    """Covers unknown camera, paused, in-band errors, precedence, worker states, and idle errors."""
    idle_result: list[dict[str, object] | Exception] = [{"IPCam": {"ModeSetting": {}}}]

    async def _idle_exec(
        _cam: CameraRecord, _pw: str, _body: dict[str, object]
    ) -> dict[str, object]:
        nxt = idle_result.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    channels: dict[str, InBandRpcChannel] = {}
    mgr, cam_repo, vault, _clk = _make_manager(
        tmp_path, rpc_channels=channels, idle_executor=_idle_exec
    )
    handlers = mgr.ipc_handlers()
    with pytest.raises(ValidationError, match="run_rpc requires"):
        await handlers["run_rpc"]({"camera_id": "", "request_body": {}})

    # Unknown camera
    assert await mgr.execute_camera_rpc("missing", {"Method": "get"}) == {
        "status": "offline",
        "reason": "camera_not_found",
    }

    cam = CameraRecord(
        "c1",
        "50ft",
        "6233744713",
        0,
        "admin",
        vault.encrypt("pw"),
        recording_mode=RecordingMode.LIVE_ONLY.value,
    )
    cam_repo.upsert(cam)
    worker = CameraStreamWorker(cam, cam_repo, mgr._event_repo, clock=mgr._clock)
    mgr._workers["c1"] = worker

    # 1. Idle live_only camera succeeds via idle_rpc_executor
    ok_idle = await mgr.execute_camera_rpc("c1", {"Method": "get"})
    assert ok_idle["status"] == "ok" and ok_idle["in_band"] is False

    # 2. Idle error mappings
    for exc, expected in (
        (SlotBusyError("busy"), "busy"),
        (CameraOfflineError(-1003), "offline"),
        (TimeoutError("t/o"), "timeout"),
        (ProtocolParseError("bad"), "offline"),
    ):
        idle_result.append(exc)
        res = await mgr.execute_camera_rpc("c1", {"Method": "get"})
        assert res["status"] == expected

    # 3. Worker mid-reconnect / backoff / slot_busy / paused
    worker.set_connecting()
    assert (await mgr.execute_camera_rpc("c1", {"Method": "get"}))["status"] == "offline"
    worker.handle_session_outcome(CameraSessionOutcome.SLOT_BUSY)
    assert (await mgr.execute_camera_rpc("c1", {"Method": "get"}))["status"] == "busy"
    worker.pause_for_app(15)
    assert (await mgr.execute_camera_rpc("c1", {"Method": "get"}))["status"] == "paused"
    worker.resume_from_pause()

    # 4. Recording precedence blocks idle RPC when continuous mode wants slot
    cont_cam = CameraRecord(
        "c1",
        "50ft",
        "6233744713",
        0,
        "admin",
        vault.encrypt("pw"),
        recording_mode=RecordingMode.CONTINUOUS.value,
    )
    worker.update_camera(cont_cam)
    worker.mark_idle()
    rec_busy = await mgr.execute_camera_rpc("c1", {"Method": "get"})
    assert rec_busy == {"status": "busy", "reason": "recording_precedence"}

    # 5. In-band channel error mappings
    inband_cases: tuple[tuple[Exception, str], ...] = (
        (SlotBusyError("busy"), "busy"),
        (CameraOfflineError(-1003), "offline"),
        (MediaServerError("t/o"), "timeout"),
        (ProtocolParseError("bad"), "offline"),
    )
    for inband_exc, expected in inband_cases:
        channels["c1"] = _StubChannel(inband_exc)
        res = await mgr.execute_camera_rpc("c1", {"Method": "get"})
        assert res["status"] == expected
    channels.clear()

    # 6. No idle transport configured
    mgr_no_idle, repo2, vault2, _ = _make_manager(tmp_path / "no_idle", idle_executor=None)
    repo2.upsert(
        CameraRecord("c2", "cam", "6116915405", 0, "admin", vault2.encrypt("pw"), enabled=False)
    )
    assert await mgr_no_idle.execute_camera_rpc("c2", {"Method": "get"}) == {
        "status": "offline",
        "reason": "no_idle_transport",
    }
