"""Exhaustive unit tests for RecorderManager orchestrator and live KP2P runner wiring."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants, SpikeTargetConfig
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    CameraSessionOutcome,
    ConnectionIndicator,
    NetworkScope,
    RecordingIndicator,
    RecordingMode,
    StreamProfile,
    UserRole,
    WebhookKind,
    WorkerState,
)
from app.domain.errors import RelayLookupError, ValidationError
from app.domain.interfaces import TsPacketSink
from app.domain.models import (
    AuthPrincipal,
    CameraRecord,
    DiskUsageStats,
    EffectiveCameraState,
    MountEntry,
    ProbedMediaInfo,
    RelayEndpoint,
    RetentionPolicy,
    RtspSourceConfig,
    SpikeMetrics,
    WebhookTarget,
)
from app.domain.schedule import (
    ScheduleInterval,
    WeeklySchedule,
    compute_effective_state,
    serialize_schedule_json,
)
from app.services.camera_service import CameraCreateParams, CameraService
from app.services.http_client import HttpTransportError
from app.services.kp2p.srt_publisher import FfmpegSrtPublisher
from app.services.kp2p.stream_worker import CameraStreamWorker
from app.services.kp2p.ws_client import InBandRpcChannel
from app.services.mediamtx_manager import MediaMtxControlClient
from app.services.provider_service import ProviderService
from app.services.providers.registry import build_default_provider_registry
from app.services.providers.rtsp_provider import serialize_rtsp_source_config
from app.services.recorder_ipc import send_recorder_ipc_command
from app.services.recorder_manager import (
    RecorderManager,
    _count_path_readers,
    _is_in_preroll,
    build_live_kp2p_session_runner,
)
from app.services.recording_indexer import RecordingIndexer
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper
from app.services.usb_guard import UsbStorageGuard
from app.services.vault import AesGcmVault, load_or_create_master_key
from app.services.webhook_notifier import WebhookNotifier


class _Clock:
    def __init__(self, epoch: int, mono: float = 100.0) -> None:
        self.epoch = epoch
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return self.mono


class _Inspector:
    def __init__(self, storage_dir: Path) -> None:
        self._dir = storage_dir

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._dir.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 2 if path == self._dir else 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return DiskUsageStats(10**11, 10**10, 9 * 10**10)


class _StubHttp:
    def __init__(self, fail_mtx: bool = False) -> None:
        self.fail_mtx = fail_mtx
        self.calls: list[tuple[str, str, dict[str, object] | None]] = []

    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        self.calls.append(("GET", url, None))
        if self.fail_mtx and "/v3/paths/list" in url:
            return 500, "mtx down"
        if "/v3/paths/list" in url:
            return 200, json.dumps({"items": [{"name": "cam_2", "ready": True}]})
        return 200, "OK"

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        self.calls.append((method, url, body))
        if self.fail_mtx and "/v3/config/paths" in url:
            return 500, "booting"
        return 200, "{}"


class _StubProber:
    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        return ProbedMediaInfo(300.0, AppConstants.CODEC_H265, 800, 448, True)


@pytest.mark.unit
async def test_recorder_manager_sync_cycles_watchdog_ipc_and_lifecycle(tmp_path: Path) -> None:
    """Covers multi-driver sync, KP2P/RTSP cycles, storage guard alerts, IPC, and start/stop."""
    root_dir = tmp_path / "root"
    root_dir.mkdir()
    storage_dir = tmp_path / "storage"
    rec_root = storage_dir / AppConstants.RECORDINGS_SUBDIR
    (rec_root / "cam_1").mkdir(parents=True)
    sentinel = storage_dir / AppConstants.USB_SENTINEL_FILENAME
    sentinel.write_text("ok\n", encoding="utf-8")

    db = SqliteDatabase(tmp_path / "data" / AppConstants.DB_FILENAME)
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(load_or_create_master_key(tmp_path / "data"))

    cam1 = CameraRecord("1", "50ft Road", "6233744713", 0, "admin", vault.encrypt("pw1"))
    rtsp_json = serialize_rtsp_source_config(
        RtspSourceConfig(
            main_rtsp_url="rtsp://admin:pw@192.168.1.50:554/s1",
            sub_rtsp_url="rtsp://admin:pw@192.168.1.50:554/s2",
        )
    )
    cam2 = CameraRecord(
        "2",
        "Driveway",
        "rtsp:0123456789abcdef",
        0,
        "admin",
        vault.encrypt("pw2"),
        driver=CameraDriver.RTSP.value,
        default_stream=0,
        source_config_enc=vault.encrypt(rtsp_json),
        network_scope=NetworkScope.LAN.value,
        segment_sec_override=600,
    )
    cam_disabled = CameraRecord(
        "3", "Off", "6116915405", 0, "admin", vault.encrypt("pw3"), enabled=False
    )
    for c in (cam1, cam2, cam_disabled):
        cam_repo.upsert(c)

    clock = _Clock(int(datetime(2026, 12, 5, 12, 0, tzinfo=UTC).timestamp()))
    http = _StubHttp()
    inspector = _Inspector(storage_dir)
    guard = UsbStorageGuard(storage_dir, inspector, ev_repo, root_path=root_dir)
    indexer = RecordingIndexer(rec_root, rec_repo, prober=_StubProber())
    leases = ClipLeaseManager(tmp_path / "l", clock)
    reaper = RetentionReaper(rec_root, rec_repo, inspector, leases, clock)
    mtx = MediaMtxControlClient("boot-secret", http_client=http)
    notifier = WebhookNotifier(http_client=http, clock=clock)

    outcomes = [
        CameraSessionOutcome.CAMERA_OFFLINE,
        CameraSessionOutcome.STREAMING_COMPLETED,
        CameraSessionOutcome.AUTH_FAILED,
    ]

    async def _fake_runner(
        cam: CameraRecord,
        pw: str,
        profile: StreamProfile,
        worker: CameraStreamWorker,
        stop_ev: asyncio.Event,
    ) -> CameraSessionOutcome:
        if outcomes:
            return outcomes.pop(0)
        return CameraSessionOutcome.AUTH_FAILED

    async def _fast_sleep(_sec: float) -> None:
        await asyncio.sleep(0)

    sock_path = tmp_path / "recorder.sock"
    mgr = RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=guard,
        indexer=indexer,
        reaper=reaper,
        mediamtx=mtx,
        notifier=notifier,
        session_runner=_fake_runner,
        retention_policy=RetentionPolicy(default_retention_days=7, min_free_disk_gb=1.0),
        clock=clock,
        webhook_target=WebhookTarget(WebhookKind.GENERIC_JSON, "https://alerts.local/hook"),
        deadman_url="https://hc-ping.com/abc",
        ipc_socket_path=sock_path,
        sleep_fn=_fast_sleep,
        watchdog_interval_sec=0.01,
        retention_interval_sec=0.01,
        rtsp_poll_interval_sec=0.01,
    )

    # 1. sync_cameras_from_db handles both KP2P and RTSP + cold-boot MediaServerError tolerance
    http.fail_mtx = True
    assert await mgr.sync_cameras_from_db() == ["1", "2"]
    http.fail_mtx = False
    assert await mgr.sync_cameras_from_db() == ["1", "2"]

    with pytest.raises(ValidationError):
        mgr.worker_for("unknown")

    # 2. Missing source_config_enc on RTSP camera raises ValidationError cleanly
    bad_rtsp = CameraRecord(
        "4", "Bad", "rtsp:aaa", 0, "u", vault.encrypt("p"), driver=CameraDriver.RTSP.value
    )
    with pytest.raises(ValidationError, match="missing source_config_enc"):
        mgr._decrypt_rtsp_pull_url(bad_rtsp, StreamProfile.MAIN_HD)

    # 3. Single camera cycles: KP2P offline -> 8.0s, RTSP ready -> 0.01s, RTSP error -> offline
    assert await mgr.run_camera_cycle("1") == 8.0
    assert await mgr.run_camera_cycle("2") == 0.01
    assert mgr.worker_for("2").telemetry().state == WorkerState.STREAMING
    http.fail_mtx = True
    assert await mgr.run_camera_cycle("2") == 0.01
    assert mgr.worker_for("2").telemetry().state == WorkerState.OFFLINE_BACKOFF
    http.fail_mtx = False

    # 4. Storage watchdog detects missing sentinel -> sets storage_healthy=False + webhook alert
    sentinel.unlink()
    assert await mgr.run_storage_watchdog_once() is False
    assert mgr.storage_healthy is False
    assert await mgr.run_camera_cycle("1") == 1.0  # Paused while storage unhealthy
    sentinel.write_text("ok\n", encoding="utf-8")
    assert await mgr.run_storage_watchdog_once() is True

    # 5. Maintenance cycle runs reconcile + retention + dead-man ping
    _rec_s, _reap_s, deadman_ok = await mgr.run_maintenance_once()
    assert deadman_ok is True

    # 6. Start full daemon -> verify all IPC handlers live -> stop cleanly
    await mgr.start()
    try:
        h = await send_recorder_ipc_command(sock_path, "health")
        assert h["ok"] is True
        p = await send_recorder_ipc_command(sock_path, "pause_15m", {"camera_id": "1", "minutes": 5})
        assert p["ok"] is True
        r = await send_recorder_ipc_command(sock_path, "resume", {"camera_id": "1"})
        assert r["ok"] is True
        sw_bad = await send_recorder_ipc_command(
            sock_path, "switch_stream", {"camera_id": "2", "stream": 9}
        )
        assert sw_bad["ok"] is False
        sw_sub = await send_recorder_ipc_command(
            sock_path, "switch_stream", {"camera_id": "2", "stream": 1}
        )
        assert sw_sub["ok"] is True
        sw_kp2p = await send_recorder_ipc_command(
            sock_path, "switch_stream", {"camera_id": "1", "stream": 0}
        )
        assert sw_kp2p["ok"] is True

        clip_f = rec_root / "cam_1" / "2026-12-05_12-00-00-000000.mp4"
        clip_f.parent.mkdir(parents=True, exist_ok=True)
        clip_f.write_bytes(b"M" * 4096)
        idx_bad = await send_recorder_ipc_command(sock_path, "index_segment", {"camera_id": "1"})
        assert idx_bad["ok"] is False
        idx_ok = await send_recorder_ipc_command(
            sock_path, "index_segment", {"camera_id": "1", "file_path": str(clip_f)}
        )
        assert idx_ok["ok"] is True
        assert (await send_recorder_ipc_command(sock_path, "reconcile_now"))["ok"] is True
        assert (await send_recorder_ipc_command(sock_path, "reap_now"))["ok"] is True

        # Hot-add cam_3 via DB + reload_cameras IPC (spawns new loop without stopping existing)
        cam_repo.upsert(CameraRecord("3", "Backyard", "6116915405", 0, "admin", vault.encrypt("p")))
        rel_add = await send_recorder_ipc_command(sock_path, "reload_cameras")
        assert rel_add["ok"] is True
        rel_add_data = rel_add["data"]
        assert isinstance(rel_add_data, dict)
        assert set(rel_add_data["active_camera_ids"]) == {"1", "2", "3"}

        # Disable cam_2 & delete cam_3 -> reload_cameras cancels stale loops cleanly
        cam_repo.upsert(
            CameraRecord(
                "2",
                "Driveway",
                "rtsp:0123456789abcdef",
                0,
                "admin",
                vault.encrypt("pw2"),
                enabled=False,
            )
        )
        cam_repo.delete("3")
        rel_rm = await send_recorder_ipc_command(sock_path, "reload_cameras")
        assert rel_rm["ok"] is True
        rel_rm_data = rel_rm["data"]
        assert isinstance(rel_rm_data, dict)
        assert rel_rm_data["active_camera_ids"] == ["1"]
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()
    await mgr.stop()  # Idempotent stop with empty tasks & no IPC server
    assert await mgr.reload_cameras() == ["1"]  # Safe when manager is not running

    # Cover optional-none branches (no webhook, no deadman, no IPC, NvrError inside _camera_loop)
    sentinel.unlink()
    mgr_minimal = RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=guard,
        indexer=indexer,
        reaper=reaper,
        mediamtx=mtx,
        notifier=notifier,
        session_runner=_fake_runner,
        retention_policy=RetentionPolicy(default_retention_days=7, min_free_disk_gb=1.0),
        clock=clock,
        sleep_fn=_fast_sleep,
        watchdog_interval_sec=0.01,
        retention_interval_sec=0.01,
    )
    assert await mgr_minimal.run_storage_watchdog_once() is False
    _, _, dm_none = await mgr_minimal.run_maintenance_once()
    assert dm_none is True
    await mgr_minimal.start()
    # Direct _camera_loop NvrError resilience check + _periodic_loop stop-in-action check
    err_task = asyncio.create_task(mgr_minimal._camera_loop("missing_cam", 0.0))

    async def _stop_in_action() -> None:
        mgr_minimal._stop_event.set()

    await asyncio.sleep(0.02)
    await mgr_minimal._periodic_loop(1.0, _stop_in_action)
    await mgr_minimal.stop()
    await asyncio.gather(err_task, return_exceptions=True)


@pytest.mark.unit
async def test_build_live_kp2p_session_runner_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers RelayLookupError, normal outcome return, and stop_event cancellation in live runner."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam = CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:pw")
    worker = CameraStreamWorker(cam, SqliteCameraRepository(db), SqliteEventRepository(db))

    class _FailLocator:
        async def locate(self, _dev_id: str) -> RelayEndpoint:
            raise RelayLookupError("dns failed")

    fail_loc: object = _FailLocator()
    runner_fail = build_live_kp2p_session_runner(
        "u", "p", locator=fail_loc  # type: ignore[arg-type]
    )
    assert (
        await runner_fail(cam, "pw", StreamProfile.SUB_SD, worker, asyncio.Event())
        == CameraSessionOutcome.CAMERA_OFFLINE
    )

    class _OkLocator:
        async def locate(self, _dev_id: str) -> RelayEndpoint:
            return RelayEndpoint("127.0.0.1", 19000, 19001, 1, 2, 3, 4, True)

    class _FakeClient:
        def __init__(self, hang: bool = False) -> None:
            self._hang = hang

        async def run_spike_session(
            self, ep: RelayEndpoint, target: SpikeTargetConfig, sink: TsPacketSink
        ) -> SpikeMetrics:
            sink.write(b"\x47" * 188)
            sink.flush()
            if self._hang:
                await asyncio.sleep(30)
            return SpikeMetrics(CameraSessionOutcome.CAMERA_OFFLINE.value, 0, 0, 0, 0, 0, 0, 0.1)

    async def _noop_start(self: FfmpegSrtPublisher) -> None:
        return None

    async def _noop_close(self: FfmpegSrtPublisher, timeout_sec: float = 3.0) -> int | None:
        return 0

    monkeypatch.setattr(FfmpegSrtPublisher, "start", _noop_start)
    monkeypatch.setattr(FfmpegSrtPublisher, "close", _noop_close)

    ok_loc: object = _OkLocator()
    c_done: object = _FakeClient(hang=False)
    runner_done = build_live_kp2p_session_runner(
        "u", "p", locator=ok_loc, relay_client=c_done  # type: ignore[arg-type]
    )
    assert (
        await runner_done(cam, "pw", StreamProfile.SUB_SD, worker, asyncio.Event())
        == CameraSessionOutcome.CAMERA_OFFLINE
    )
    assert worker.telemetry().bytes_rx == 188

    stop_ev = asyncio.Event()
    stop_ev.set()
    c_hang: object = _FakeClient(hang=True)
    runner_cancel = build_live_kp2p_session_runner(
        "u", "p", locator=ok_loc, relay_client=c_hang  # type: ignore[arg-type]
    )
    assert (
        await runner_cancel(cam, "pw", StreamProfile.SUB_SD, worker, stop_ev)
        == CameraSessionOutcome.STREAMING_COMPLETED
    )


@pytest.mark.unit
async def test_services_notify_recorder_reload_best_effort(tmp_path: Path) -> None:
    """Covers CameraService & ProviderService hot-reload IPC notifications and OSError fallback."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    vault = AesGcmVault(load_or_create_master_key(tmp_path))
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")

    actions: list[str] = []

    class _RecordingIpc:
        def __init__(self, fail: bool = False) -> None:
            self._fail = fail

        async def call(
            self, action: str, params: dict[str, object] | None = None
        ) -> dict[str, object]:
            actions.append(action)
            if self._fail:
                raise OSError("recorder restarting")
            return {"ok": True, "data": {}}

    cam_svc = CameraService(cam_repo, ev_repo, vault, ipc_client=_RecordingIpc(fail=False))
    created = await cam_svc.create_camera(
        admin,
        CameraCreateParams(name="Front", device_id="6233744713", password="pw"),
    )
    assert actions == ["reload_cameras"]

    cam_svc_err = CameraService(cam_repo, ev_repo, vault, ipc_client=_RecordingIpc(fail=True))
    await cam_svc_err.delete_camera(admin, created.id)
    assert actions == ["reload_cameras", "reload_cameras"]

    prov_svc_ok = ProviderService(
        build_default_provider_registry(),
        prov_repo,
        cam_repo,
        ev_repo,
        vault,
        ipc_client=_RecordingIpc(fail=False),
    )
    await prov_svc_ok.import_from_provider(
        admin,
        "local_rtsp",
        {"name": "Gate", "main_rtsp_url": "rtsp://u:p@192.168.1.50:554/s1"},
    )
    assert actions[-1] == "reload_cameras"

    prov_svc_err = ProviderService(
        build_default_provider_registry(),
        prov_repo,
        cam_repo,
        ev_repo,
        vault,
        ipc_client=_RecordingIpc(fail=True),
    )
    await prov_svc_err._notify_recorder_reload()
    assert len(actions) == 4


@pytest.mark.unit
async def test_recorder_manager_setup_rpc_ipc_and_channel_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers setup_rpc UDS IPC validation, offline fallback, active in-band execution & cleanup."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    vault = AesGcmVault(load_or_create_master_key(tmp_path))
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)
    cam = CameraRecord("c1", "Road", "6233744713", 0, "admin", vault.encrypt("pw"))
    cam_repo.upsert(cam)

    channels: dict[str, InBandRpcChannel] = {}

    async def _noop_runner(*_args: object) -> CameraSessionOutcome:  # pragma: no cover
        return CameraSessionOutcome.STREAMING_COMPLETED

    mgr = RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=UsbStorageGuard(tmp_path, _Inspector(tmp_path), ev_repo),
        indexer=RecordingIndexer(tmp_path / "recordings", rec_repo),
        reaper=RetentionReaper(
            tmp_path / "recordings",
            rec_repo,
            _Inspector(tmp_path),
            ClipLeaseManager(tmp_path / "leases"),
        ),
        mediamtx=MediaMtxControlClient("pw", http_client=_StubHttp()),
        notifier=WebhookNotifier(http_client=_StubHttp()),
        session_runner=_noop_runner,
        retention_policy=RetentionPolicy(default_retention_days=7),
        clock=_Clock(1_800_000_000),
        rpc_channels=channels,
    )
    handlers = mgr.ipc_handlers()
    setup_rpc = handlers["setup_rpc"]

    # Invalid params -> ValidationError
    with pytest.raises(ValidationError):
        await setup_rpc({"camera_id": "", "request_body": {}})
    with pytest.raises(ValidationError):
        await setup_rpc({"camera_id": "c1", "request_body": "not-a-dict"})

    # No active streaming channel -> in_band=False
    assert await setup_rpc({"camera_id": "c1", "request_body": {"Method": "set"}}) == {
        "in_band": False
    }

    # Active channel executes and returns in_band=True
    active_ch = InBandRpcChannel()
    channels["c1"] = active_ch

    async def _resolve_soon() -> None:
        await asyncio.sleep(0.01)
        for _body, fut in active_ch.drain_outgoing():
            fut.set_result({"option": "success"})

    resolver = asyncio.create_task(_resolve_soon())
    res = await setup_rpc({"camera_id": "c1", "request_body": {"IPCam": {}}})
    await resolver
    assert res == {"in_band": True, "reply": {"option": "success"}}

    # Verify build_live_kp2p_session_runner registers & cleans up rpc_channels entry
    class _FakeLocator:
        async def locate(self, _dev_id: str) -> RelayEndpoint:
            return RelayEndpoint(
                ipv4="1.2.3.4",
                tcp_port=19000,
                ssl_port=19001,
                sid=1,
                apconv=2,
                amconv=3,
                adconv=4,
                force_tcp=False,
                raw_extconv=(5,),
            )

    seen_channels: list[InBandRpcChannel | None] = []

    class _FakeRelayClient:
        async def run_spike_session(
            self,
            _ep: RelayEndpoint,
            _target: SpikeTargetConfig,
            _sink: TsPacketSink,
            rpc_channel: InBandRpcChannel | None = None,
        ) -> SpikeMetrics:
            seen_channels.append(rpc_channel)
            assert rpc_channel is not None and channels.get("c1") is rpc_channel
            return SpikeMetrics(
                outcome=CameraSessionOutcome.STREAMING_COMPLETED.value,
                video_frames=1,
                audio_frames=0,
                bytes_received=10,
                bytes_muxed_ts=188,
                keepalives_sent=0,
                keepalive_acks=0,
                elapsed_sec=0.1,
            )

    async def _fake_start(self: FfmpegSrtPublisher) -> None:
        return None

    async def _fake_close(self: FfmpegSrtPublisher, timeout_sec: float = 3.0) -> int:
        return 0

    monkeypatch.setattr(FfmpegSrtPublisher, "start", _fake_start)
    monkeypatch.setattr(FfmpegSrtPublisher, "close", _fake_close)
    channels.clear()
    runner = build_live_kp2p_session_runner(
        internal_user="nvr_internal",
        internal_password="pw",
        locator=_FakeLocator(),  # type: ignore[arg-type]
        relay_client=_FakeRelayClient(),  # type: ignore[arg-type]
        rpc_channels=channels,
    )
    worker = CameraStreamWorker(cam, cam_repo, ev_repo, clock=_Clock(1_800_000_000))
    outcome = await runner(cam, "pw", StreamProfile.SUB_SD, worker, asyncio.Event())
    assert outcome == CameraSessionOutcome.STREAMING_COMPLETED
    assert len(seen_channels) == 1 and "c1" not in channels

    # Verify cancelling outer task immediately cancels inner KP2P session_task (no zombie stream)
    session_cancelled = False

    class _BlockingRelayClient:
        async def run_spike_session(
            self,
            _ep: RelayEndpoint,
            _target: SpikeTargetConfig,
            _sink: TsPacketSink,
            rpc_channel: InBandRpcChannel | None = None,
        ) -> SpikeMetrics:
            nonlocal session_cancelled
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                session_cancelled = True
                raise
            raise AssertionError("unreachable")  # pragma: no cover

    cancel_runner = build_live_kp2p_session_runner(
        internal_user="nvr_internal",
        internal_password="pw",
        locator=_FakeLocator(),  # type: ignore[arg-type]
        relay_client=_BlockingRelayClient(),  # type: ignore[arg-type]
        rpc_channels=channels,
    )
    async def _run_cancel() -> CameraSessionOutcome:
        return await cancel_runner(cam, "pw", StreamProfile.SUB_SD, worker, asyncio.Event())

    running: asyncio.Task[CameraSessionOutcome] = asyncio.create_task(_run_cancel())
    await asyncio.sleep(0.02)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert session_cancelled is True
    assert "c1" not in channels


@pytest.mark.unit
async def test_phase_r3_scheduler_preroll_leases_rtsp_rule_and_failsafe_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers KP2P leases, pre-roll, missed-window events, RTSP Phase R0 rule, and isolation."""
    # Monday 2026-12-07 08:59:40 UTC -> 20s before 09:00 window start (inside 30s pre-roll!)
    pre_epoch = int(datetime(2026, 12, 7, 8, 59, 40, tzinfo=UTC).timestamp())
    in_epoch = int(datetime(2026, 12, 7, 9, 5, 0, tzinfo=UTC).timestamp())
    after_epoch = int(datetime(2026, 12, 7, 17, 5, 0, tzinfo=UTC).timestamp())
    clock = _Clock(epoch=pre_epoch, mono=100.0)

    db = SqliteDatabase(tmp_path / "r3_mgr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    vault = AesGcmVault(b"M" * AppConstants.VAULT_KEY_BYTES)
    root_dir = tmp_path / "root"
    storage_dir = tmp_path / "storage"
    root_dir.mkdir()
    storage_dir.mkdir()
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).write_text("ok\n", encoding="utf-8")
    inspector = _Inspector(storage_dir)
    usb_guard = UsbStorageGuard(storage_dir, inspector, ev_repo, root_path=root_dir)
    indexer = RecordingIndexer(storage_dir / "recordings", rec_repo, prober=_StubProber())
    reaper = RetentionReaper(
        storage_dir / "recordings", rec_repo, inspector, ClipLeaseManager(tmp_path / "leases")
    )

    work_json = serialize_schedule_json(
        WeeklySchedule.from_intervals([ScheduleInterval("w", 540, 1020, (0,))])
    )
    full_json = serialize_schedule_json(
        WeeklySchedule.from_intervals([ScheduleInterval("f", 0, 1440, (0, 1, 2, 3, 4, 5, 6))])
    )
    cam_live = CameraRecord(
        "k_live",
        "LiveOnly",
        "1000000001",
        0,
        "admin",
        vault.encrypt("pw"),
        recording_mode=RecordingMode.LIVE_ONLY.value,
    )
    cam_sched = CameraRecord(
        "k_sched",
        "SchedCam",
        "1000000002",
        0,
        "admin",
        vault.encrypt("pw"),
        timezone="UTC",
        recording_mode=RecordingMode.SCHEDULED.value,
        recording_schedule_json=work_json,
    )
    cam_rtsp = CameraRecord(
        "r_sched",
        "RtspSched",
        "rtsp:1111",
        0,
        "admin",
        vault.encrypt("pw"),
        driver=CameraDriver.RTSP.value,
        source_config_enc=vault.encrypt(
            serialize_rtsp_source_config(RtspSourceConfig("rtsp://u:p@192.168.1.9:554/s1"))
        ),
        network_scope=NetworkScope.LAN.value,
        timezone="UTC",
        recording_mode=RecordingMode.SCHEDULED.value,
        recording_schedule_json=work_json,
    )
    cam_bad_tz = CameraRecord(
        "k_badtz",
        "BadTzCam",
        "1000000003",
        0,
        "admin",
        vault.encrypt("pw"),
        timezone="Mars/Olympus",
        recording_mode=RecordingMode.SCHEDULED.value,
        recording_schedule_json=work_json,
    )
    for c in (cam_live, cam_sched, cam_rtsp, cam_bad_tz):
        cam_repo.upsert(c)

    # Pure helper edge checks (_count_path_readers & _is_in_preroll with full week)
    assert _count_path_readers({"items": "bad"}, "k_live") == 0
    assert _count_path_readers(
        {
            "items": [
                "junk",
                {"name": "cam_other", "readers": [{"type": "webRTCSession", "id": "r0"}]},
                {
                    "name": "cam_k_live",
                    "readers": [{"type": "rtspSession", "id": "internal_ffmpeg"}],
                },
                {"name": "cam_k_live_audio", "readers": [{"type": "webRTCSession", "id": "r1"}]},
                {"name": "cam_k_live_live", "readers": "not-list"},
            ]
        },
        "k_live",
    ) == 1
    full_cam = CameraRecord(
        "k_full",
        "Full",
        "1000000009",
        0,
        "admin",
        "v1:pw",
        recording_mode=RecordingMode.SCHEDULED.value,
        recording_schedule_json=full_json,
    )
    full_eff = compute_effective_state(
        full_cam, None, True, datetime(2026, 12, 7, 9, 0, tzinfo=UTC), 100.0
    )
    assert _is_in_preroll(full_cam, full_eff, datetime(2026, 12, 7, 9, 0, tzinfo=UTC)) is False
    # Also test _is_in_preroll when should_record=False and next_transition_utc is None
    no_nxt_eff = EffectiveCameraState(
        ConnectionIndicator.OFFLINE, RecordingIndicator.SCHEDULED_IDLE, False, None, None
    )
    assert _is_in_preroll(full_cam, no_nxt_eff, datetime(2026, 12, 7, 9, 0, tzinfo=UTC)) is False

    class _DynamicMtxHttp:
        def __init__(self) -> None:
            self.paths_payload: dict[str, object] = {"items": []}
            self.fail_list = False
            self.fail_patch = False
            self.patches: list[tuple[str, dict[str, object] | None]] = []

        async def get_json(
            self, _u: str, _h: dict[str, str], _t: float
        ) -> tuple[int, str]:
            if self.fail_list:
                raise HttpTransportError("list down")
            return 200, json.dumps(self.paths_payload)

        async def post_form(
            self, _u: str, _f: dict[str, str], _h: dict[str, str], _t: float
        ) -> tuple[int, str]:  # pragma: no cover
            raise NotImplementedError

        async def request_json(
            self,
            method: str,
            url: str,
            body: dict[str, object] | None,
            _h: dict[str, str],
            _t: float,
        ) -> tuple[int, str]:
            self.patches.append((url, body))
            if self.fail_patch and method == "PATCH":
                raise HttpTransportError("patch down")
            return 200, "{}"

    mtx_http = _DynamicMtxHttp()
    mtx = MediaMtxControlClient("pw", http_client=mtx_http)
    outcomes: list[CameraSessionOutcome] = [
        CameraSessionOutcome.SLOT_BUSY,
        CameraSessionOutcome.SLOT_BUSY,
        CameraSessionOutcome.CAMERA_OFFLINE,
        CameraSessionOutcome.STREAMING_COMPLETED,
    ]

    async def _runner(
        _cam: CameraRecord,
        _pw: str,
        _prof: StreamProfile,
        _w: CameraStreamWorker,
        _stop: asyncio.Event,
    ) -> CameraSessionOutcome:
        return outcomes.pop(0) if outcomes else CameraSessionOutcome.STREAMING_COMPLETED

    mgr = RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=usb_guard,
        indexer=indexer,
        reaper=reaper,
        mediamtx=mtx,
        notifier=WebhookNotifier(),
        session_runner=_runner,
        retention_policy=RetentionPolicy(default_retention_days=7),
        clock=clock,
        sleep_fn=lambda _s: asyncio.sleep(0.0),
    )
    await mgr.sync_cameras_from_db()
    # Second sync exercises update_camera + existing RTSP sourceOnDemand preservation
    await mgr.sync_cameras_from_db()

    # 1. Pre-roll tick (08:59:40 UTC): k_sched wakes in pre-roll, k_live sleeps, k_badtz fails safe
    decisions = await mgr.run_scheduler_tick_once()
    assert decisions["k_sched"] is True
    assert decisions["k_live"] is False
    assert decisions["k_badtz"] is True
    # Repeat tick within cooldown suppresses duplicate degraded audit
    await mgr.run_scheduler_tick_once()
    assert len(ev_repo.list_audit(limit=10)) == 1

    # 2. KP2P live_only sleeps; request_live wakes; reader extends lease; release clamps
    assert await mgr.run_camera_cycle("k_live") == AppConstants.SCHEDULE_IDLE_POLL_SEC
    assert mgr.worker_for("k_live").telemetry().state == WorkerState.IDLE

    handlers = mgr.ipc_handlers()
    req_waking = await handlers["request_live"]({"camera_id": "k_live"})
    assert req_waking["status"] == "waking"
    assert mgr.worker_for("k_live").has_active_live_lease() is True

    # Storage unhealthy still allows live view while lease is active
    mgr._storage_healthy = False
    assert await mgr.run_camera_cycle("k_live") == 8.0  # SLOT_BUSY popped from outcomes
    mgr._storage_healthy = True

    # Busy worker returns status="busy"; paused worker returns status="paused"; streaming -> "live"
    assert (await handlers["request_live"]({"camera_id": "k_live"}))["status"] == "busy"
    mgr.worker_for("k_live").pause_for_app(5)
    assert await mgr.run_camera_cycle("k_live") == 1.0
    assert (await handlers["request_live"]({"camera_id": "k_live"}))["status"] == "paused"
    mgr.worker_for("k_live").resume_from_pause()
    mgr.worker_for("k_live").record_transport_bytes(188)
    assert (await handlers["request_live"]({"camera_id": "k_live"}))["status"] == "live"

    # Shared /v3/paths/list reader extends lease; release_live clamps; expiry stops session
    mtx_http.paths_payload = {
        "items": [
            {"name": "cam_k_live_audio", "ready": True, "readers": [{"id": "v1"}]},
            {"name": "cam_r_sched", "ready": True, "readers": [{"id": "v2"}]},
        ]
    }
    clock.mono = 120.0
    await mgr.run_scheduler_tick_once()
    assert mgr.worker_for("k_live").live_lease_until_mono >= 135.0
    rel = await handlers["release_live"]({"camera_id": "k_live"})
    assert rel["lease_until_mono"] == 135.0

    # 3. Enter scheduled window (09:05 UTC): hot-patches record=True for KP2P & RTSP
    clock.epoch = in_epoch
    clock.mono = 200.0
    mtx_http.paths_payload = {
        "items": [{"name": "cam_r_sched", "ready": True, "readers": [{"id": "v2"}]}]
    }
    await mgr.run_scheduler_tick_once()
    assert mgr.worker_for("k_sched").telemetry().mediamtx_recording is True
    assert mgr.worker_for("r_sched").telemetry().mediamtx_recording is True

    # index_segment IPC marks last_segment_write_mono cleanly (and ignores deleted_corrupt)
    seg_file = storage_dir / "recordings" / "cam_k_sched" / "2026-12-07_09-05-00-000000.mp4"
    seg_file.parent.mkdir(parents=True, exist_ok=True)
    seg_file.write_bytes(b"\x00" * 1024)
    idx_res = await handlers["index_segment"](
        {"camera_id": "k_sched", "file_path": str(seg_file)}
    )
    assert idx_res["action"] == "indexed_complete"
    assert mgr.worker_for("k_sched").telemetry().last_segment_write_mono == 200.0
    zero_file = storage_dir / "recordings" / "cam_k_sched" / "2026-12-07_09-06-00-000000.mp4"
    zero_file.write_bytes(b"")
    bad_idx = await handlers["index_segment"](
        {"camera_id": "k_sched", "file_path": str(zero_file)}
    )
    assert bad_idx["clip_id"] is None

    # Missed-window contention during scheduled window (SLOT_BUSY + CAMERA_OFFLINE + COMPLETED)
    await mgr.run_camera_cycle("k_sched")  # SLOT_BUSY -> schedule_missed_busy
    await mgr.run_camera_cycle("k_sched")  # CAMERA_OFFLINE -> schedule_missed_offline
    await mgr.run_camera_cycle("k_sched")  # STREAMING_COMPLETED -> no missed event
    sched_ev_types = [e.event_type for e in ev_repo.list_events(camera_id="k_sched", limit=20)]
    assert CameraEventType.SCHEDULE_MISSED_BUSY.value in sched_ev_types
    assert CameraEventType.SCHEDULE_MISSED_OFFLINE.value in sched_ev_types

    # 4. Exit scheduled window (17:05 UTC): emits schedule_window_end; RTSP keeps
    #    sourceOnDemand=False while reader attached (Phase R0 rule), flips True at 0 readers
    clock.epoch = after_epoch
    clock.mono = 300.0
    mtx_http.patches.clear()
    await mgr.run_scheduler_tick_once()
    rtsp_patch_with_reader = [b for u, b in mtx_http.patches if u.endswith("/cam_r_sched")]
    assert rtsp_patch_with_reader[-1] == {"record": False, "sourceOnDemand": False}
    assert any(
        e.event_type == CameraEventType.SCHEDULE_WINDOW_END.value
        for e in ev_repo.list_events(camera_id="k_sched", limit=20)
    )

    # Now reader leaves -> RTSP patches sourceOnDemand=True + 15s closeAfter
    mtx_http.paths_payload = {"items": [{"name": "cam_r_sched", "ready": False, "readers": []}]}
    mtx_http.patches.clear()
    await mgr.run_scheduler_tick_once()
    rtsp_patch_idle = [b for u, b in mtx_http.patches if u.endswith("/cam_r_sched")]
    assert rtsp_patch_idle[-1] == {
        "record": False,
        "sourceOnDemand": True,
        "sourceOnDemandCloseAfter": AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER,
    }
    assert await mgr.run_camera_cycle("r_sched") == mgr._rtsp_poll_interval_sec
    assert mgr.worker_for("r_sched").telemetry().state == WorkerState.IDLE

    # 5. Failure isolation: list_paths err, patch_path_recording err, per-cam exception
    mtx_http.fail_list = True
    mtx_http.fail_patch = True
    clock.epoch = in_epoch  # Force record change attempt on both KP2P and RTSP while PATCH fails
    await mgr.run_scheduler_tick_once()
    mtx_http.fail_list = False
    mtx_http.fail_patch = False

    orig_reconcile = mgr._reconcile_camera_policy

    async def _boom_one(
        cid: str,
        worker: CameraStreamWorker,
        paths: dict[str, object],
        now_utc: datetime,
        now_mono: float,
    ) -> bool:
        if cid == "k_badtz":
            raise RuntimeError("isolated camera bug")
        return await orig_reconcile(cid, worker, paths, now_utc, now_mono)

    monkeypatch.setattr(mgr, "_reconcile_camera_policy", _boom_one)
    isolated = await mgr.run_scheduler_tick_once()
    assert "k_badtz" not in isolated and "k_sched" in isolated

    # Verify _wait_camera_delay wakes immediately when wake event is set AND times out cleanly
    mgr._custom_sleep = False
    mgr._camera_wake_events["k_live"].set()
    await mgr._wait_camera_delay("k_live", 5.0)
    await mgr._wait_camera_delay("k_live", 0.01)

    # Health IPC includes now_mono
    health_reply = await handlers["health"]({})
    assert health_reply["now_mono"] == clock.monotonic()
