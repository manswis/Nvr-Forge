"""End-to-end FastAPI integration tests for Phase H1 hardware endpoints & HTTP status matrix."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import (
    CameraEventType,
    FieldStatus,
    HwApplyMode,
    HwRiskTier,
    UserRole,
)
from app.domain.hw_registry import HW_MODEL_PROFILES, HwField
from app.domain.models import ClockSyncStatus, ProbedMediaInfo
from app.services.hardware_service import HardwareSettingsService
from app.services.mediamtx_manager import render_mediamtx_config
from app.services.recorder_ipc import RecorderIpcServer
from app.services.recording_indexer import RecordingIndexer
from app.services.vault import AesGcmVault
from app.web.app_factory import create_web_app
from app.web.container import UdsRecorderIpcClient
from tests.integration.test_web_api_batch1 import _build_test_container

_FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / AppConstants.HW_FIXTURE_DIR_RELATIVE
    / "c3-q-aps-4g__4.6.24.5.json"
)


class _OkClockChecker:
    async def check(self) -> ClockSyncStatus:
        return ClockSyncStatus(True, "sntp", -0.0007, "SNTP verified")


@pytest.mark.integration
async def test_phase_h1_hardware_api_http_status_matrix_rbac_and_reboot_grace(
    tmp_path: Path,
) -> None:
    """Verifies GET/PATCH/sync-time/actions HTTP 200/202/403/409/422/503 and reboot persistence."""
    fixture = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))
    cap_reply = json.loads(json.dumps(fixture["capability_probe"]))
    cap_reply["IPCam"]["DeviceInfo"]["MAC"] = "AA:BB:CC:DD:EE:FF"
    cap_reply["IPCam"]["DeviceInfo"]["IP"] = "10.99.88.77"
    nodes = json.loads(json.dumps(fixture["nodes"]))
    force_busy = {"active": False}

    async def _run_rpc_handler(params: dict[str, object]) -> dict[str, object]:
        if force_busy["active"]:
            return {"status": "busy", "reason": "slot_busy"}
        body = params["request_body"]
        assert isinstance(body, dict)
        if body.get("Method") == "get":
            if "CapabilitySet" in body:
                return {"status": "ok", "in_band": True, "reply": cap_reply, "rtt_sec": 0.1}
            ipcam = body.get("IPCam")
            assert isinstance(ipcam, dict)
            for key, node_key in (
                ("ModeSetting", "ModeSetting"),
                ("AlarmSetting", "AlarmSetting.MotionDetection"),
                ("PromptSounds", "PromptSounds"),
                ("VideoManager", "VideoManager"),
                ("V2", "V2.System"),
                ("SystemOperation", "SystemOperation.TimeSync"),
                ("TfcardManager", "TfcardManager"),
                ("ChannelStatus", "ChannelStatus"),
                ("DeviceInfo", "DeviceInfo"),
            ):
                if key in ipcam:
                    return {
                        "status": "ok",
                        "in_band": True,
                        "reply": nodes[node_key],
                        "rtt_sec": 0.1,
                    }
            return {"status": "ok", "in_band": True, "reply": {"IPCam": {}}, "rtt_sec": 0.1}
        patch = body.get("IPCam")
        assert isinstance(patch, dict)
        if "ModeSetting" in patch and isinstance(patch["ModeSetting"], dict):
            nodes["ModeSetting"]["IPCam"]["ModeSetting"].update(patch["ModeSetting"])
        return {"status": "ok", "in_band": True, "reply": {"option": "success"}, "rtt_sec": 0.1}

    async def _health_handler(_p: dict[str, object]) -> dict[str, object]:
        return {"storage_healthy": True, "now_mono": 500.0, "workers": {}}

    async def _reload_handler(_p: dict[str, object]) -> dict[str, object]:
        return {"active_camera_ids": []}

    sock_path = tmp_path / "h1_recorder.sock"
    ipc_server = RecorderIpcServer(
        sock_path,
        {"run_rpc": _run_rpc_handler, "health": _health_handler, "reload_cameras": _reload_handler},
    )
    await ipc_server.start()
    try:
        base_container, _ = _build_test_container(tmp_path, sock_path=sock_path)
        # First verify unconfigured hardware_service guard -> 502
        app_unwired = create_web_app(base_container)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_unwired), base_url="http://testserver"
        ) as c0:
            await c0.post(
                "/api/auth/setup", json={"username": "admin", "password": "AdminPassword123"}
            )
            assert (await c0.get("/api/cameras/any/hardware")).status_code == 502

        db = SqliteDatabase(tmp_path / "nvr.db")
        cam_repo = SqliteCameraRepository(db)
        ev_repo = SqliteEventRepository(db)
        vault = AesGcmVault(b"W" * AppConstants.VAULT_KEY_BYTES)
        base_prof = HW_MODEL_PROFILES[0]
        reboot_field = HwField(
            key="test.reboot_opt",
            section="advanced",
            label="Reboot Opt",
            query_node="ModeSetting",
            read_path=("IPCam", "ModeSetting", "LedEnabled"),
            write_path=("ModeSetting", "LedEnabled"),
            allowed=frozenset({False, True}),
            writable=True,
            apply=HwApplyMode.REBOOT,
            settle_schedule=(0.0,),
            risk=HwRiskTier.DISRUPTIVE,
            min_role=UserRole.ADMIN,
        )
        hw_svc = HardwareSettingsService(
            camera_repo=cam_repo,
            event_repo=ev_repo,
            vault=vault,
            ipc_client=UdsRecorderIpcClient(sock_path),
            clock_sync_checker=_OkClockChecker(),
            profiles=(replace(base_prof, fields=base_prof.fields + (reboot_field,)),),
            retry_cooldown_sec=3.0,
        )
        container = replace(base_container, hardware_service=hw_svc)
        app = create_web_app(container)
        transport = httpx.ASGITransport(app=app)

        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as admin_c,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as viewer_c,
        ):
            assert (
                await admin_c.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "AdminPassword123"},
                )
            ).status_code == 200
            assert (
                await admin_c.post(
                    "/api/auth/users",
                    json={"username": "viewer1", "password": "ViewerPassword123", "role": "viewer"},
                )
            ).status_code == 201
            assert (
                await viewer_c.post(
                    "/api/auth/login",
                    json={"username": "viewer1", "password": "ViewerPassword123"},
                )
            ).status_code == 200

            create_resp = await admin_c.post(
                "/api/cameras",
                json={
                    "name": "50ft Road",
                    "device_id": "6233744713",
                    "username": "admin",
                    "password": "CamPassword123",
                    "timezone": "America/Toronto",
                },
            )
            assert create_resp.status_code == 201
            cam_id = create_resp.json()["id"]

            # 1. GET never-probed, then live ?refresh=true, then viewer RBAC hides MAC/IP
            empty = (await admin_c.get(f"/api/cameras/{cam_id}/hardware")).json()
            assert empty["never_probed"] is True

            live = (await admin_c.get(f"/api/cameras/{cam_id}/hardware?refresh=true")).json()
            assert live["settings_version"] == 1
            assert live["mac_address"] == "AA:BB:CC:DD:EE:FF"
            assert live["signal_strength"] == 100

            v_cached = (await viewer_c.get(f"/api/cameras/{cam_id}/hardware")).json()
            assert v_cached["mac_address"] is None and v_cached["carrier_or_local_ip"] is None
            assert v_cached["signal_strength"] is None

            # 2. PATCH status matrix: 403, 422, 409 stale, 200 ok, 202 pending_reboot
            r403 = await viewer_c.patch(
                f"/api/cameras/{cam_id}/hardware",
                json={"expected_version": 1, "fields": {"mode.led_enabled": False}},
            )
            assert r403.status_code == 403 and r403.json()["code"] == "forbidden"

            r422 = await admin_c.patch(
                f"/api/cameras/{cam_id}/hardware",
                json={"expected_version": 1, "fields": {"unknown.field": True}},
            )
            assert r422.status_code == 422 and r422.json()["code"] == "invalid_request"

            r409 = await admin_c.patch(
                f"/api/cameras/{cam_id}/hardware",
                json={"expected_version": 0, "fields": {"mode.led_enabled": False}},
            )
            assert r409.status_code == 409 and r409.json()["code"] == "stale"
            assert r409.json()["snapshot"]["settings_version"] == 1

            r200 = await admin_c.patch(
                f"/api/cameras/{cam_id}/hardware",
                headers={"X-Forwarded-For": "192.168.86.77"},
                json={"expected_version": 1, "fields": {"mode.led_enabled": False}},
            )
            assert r200.status_code == 200
            assert r200.json()["results"][0]["status"] == FieldStatus.APPLIED.value
            ver = r200.json()["settings_version"]

            r202 = await admin_c.patch(
                f"/api/cameras/{cam_id}/hardware",
                json={
                    "expected_version": ver,
                    "fields": {"test.reboot_opt": True},
                    "confirm_reboot": True,
                },
            )
            assert r202.status_code == 202
            assert r202.json()["results"][0]["status"] == FieldStatus.PENDING_REBOOT.value

            # 3. sync-time, format_tf, raw_inspect, factory_reset, reboot + /api/health grace
            sync_r = await admin_c.post(f"/api/cameras/{cam_id}/sync-time")
            assert sync_r.status_code == 200 and sync_r.json()["ntp_verified"] is True

            assert (
                await admin_c.post(
                    f"/api/cameras/{cam_id}/hardware/actions/factory_reset", json={}
                )
            ).status_code == 422
            assert (
                await admin_c.post(
                    f"/api/cameras/{cam_id}/hardware/actions/format_tf", json={"confirm": "NO"}
                )
            ).status_code == 422
            assert (
                await admin_c.post(
                    f"/api/cameras/{cam_id}/hardware/actions/format_tf", json={"confirm": "FORMAT"}
                )
            ).status_code == 200

            assert (
                await admin_c.post(
                    f"/api/cameras/{cam_id}/hardware/actions/raw_inspect",
                    json={"sections": ["DeviceInfo"]},
                )
            ).status_code == 403
            await admin_c.patch("/api/settings", json={"enable_raw_rpc": True})
            raw_r = await admin_c.post(
                f"/api/cameras/{cam_id}/hardware/actions/raw_inspect",
                json={"sections": ["DeviceInfo"]},
            )
            assert raw_r.status_code == 200
            assert raw_r.json()["data"]["IPCam"]["DeviceInfo"]["MAC"] == (
                AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
            )

            reb_r = await admin_c.post(
                f"/api/cameras/{cam_id}/hardware/actions/reboot", json={}
            )
            assert reb_r.status_code == 200
            assert reb_r.json()["expected_offline_until_utc"] is not None
            # /api/health honors persisted reboot grace -> WAKING + STARTING (not FAULT)
            health_r = (await admin_c.get("/api/health")).json()
            assert health_r["camera_states"][cam_id]["connection"] == "waking"
            assert health_r["camera_states"][cam_id]["recording"] == "starting"

            # 4. 503 busy + Retry-After header when cooldown active
            force_busy["active"] = True
            r503 = await admin_c.get(f"/api/cameras/{cam_id}/hardware?refresh=true")
            assert r503.status_code == 503 and r503.json()["code"] == "busy"
            assert int(r503.headers["retry-after"]) >= 1
    finally:
        await ipc_server.stop()


class _MutableClock:
    """Deterministic clock allowing DST boundary verification in integration tests."""

    def __init__(self, epoch: int, mono: float = 200.0) -> None:
        self.epoch = epoch
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return self.mono


class _StubSegmentProber:
    """Fixed-duration MediaProber simulating 180s HEVC+AAC MediaMTX fMP4 segments."""

    def probe(self, file_path: Path) -> ProbedMediaInfo:
        return ProbedMediaInfo(
            duration_sec=180.0,
            codec=AppConstants.CODEC_H265,
            width=800,
            height=448,
            has_audio=True,
        )


@pytest.mark.integration
async def test_phase_h3_mid_recording_sync_time_preserves_segment_ordering_and_path(
    tmp_path: Path,
) -> None:
    """Mid-recording Sync Time updates camera OSD only — zero MediaMTX segment rename/disorder."""
    storage_dir = tmp_path / "storage"
    recordings_root = storage_dir / "recordings"
    sent_timesync_payloads: list[dict[str, object]] = []

    async def _run_rpc_handler(params: dict[str, object]) -> dict[str, object]:
        body = params["request_body"]
        assert isinstance(body, dict)
        if body.get("Method") == "set":
            ipcam = body.get("IPCam")
            if isinstance(ipcam, dict) and "SystemOperation" in ipcam:
                sent_timesync_payloads.append(ipcam)
        return {"status": "ok", "in_band": True, "reply": {"option": "success"}, "rtt_sec": 0.08}

    async def _health_handler(_p: dict[str, object]) -> dict[str, object]:
        return {"storage_healthy": True, "now_mono": 500.0, "workers": {}}

    async def _reload_handler(_p: dict[str, object]) -> dict[str, object]:
        return {"active_camera_ids": []}

    sock_path = tmp_path / "h3_sync_recorder.sock"
    ipc_server = RecorderIpcServer(
        sock_path,
        {"run_rpc": _run_rpc_handler, "health": _health_handler, "reload_cameras": _reload_handler},
    )
    await ipc_server.start()
    try:
        base_container, _ = _build_test_container(tmp_path, sock_path=sock_path)
        db = SqliteDatabase(tmp_path / "nvr.db")
        cam_repo = SqliteCameraRepository(db)
        ev_repo = SqliteEventRepository(db)
        rec_repo = SqliteRecordingRepository(db)
        vault = AesGcmVault(b"W" * AppConstants.VAULT_KEY_BYTES)
        winter_epoch = int(datetime(2026, 12, 6, 12, 2, 15, tzinfo=UTC).timestamp())
        clock = _MutableClock(epoch=winter_epoch)

        hw_svc = HardwareSettingsService(
            camera_repo=cam_repo,
            event_repo=ev_repo,
            vault=vault,
            ipc_client=UdsRecorderIpcClient(sock_path),
            clock_sync_checker=_OkClockChecker(),
            clock=clock,
        )
        container = replace(base_container, hardware_service=hw_svc)
        app = create_web_app(container)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (
                await client.post(
                    "/api/auth/setup",
                    json={"username": "admin", "password": "AdminPassword123"},
                )
            ).status_code == 201
            cam_r = await client.post(
                "/api/cameras",
                json={
                    "name": "50ft Road",
                    "device_id": "6233744713",
                    "username": "admin",
                    "password": "CamPassword123",
                    "timezone": "America/Toronto",
                },
            )
            assert cam_r.status_code == 201
            cam_id = cam_r.json()["id"]

            # 1. MediaMTX YAML anchors recordPath to host UTC clock (%Y-%m-%d_%H-%M-%S-%f)
            yaml_cfg = render_mediamtx_config([cam_id], "secretpass", storage_dir=storage_dir)
            assert "%Y-%m-%d_%H-%M-%S-%f" in yaml_cfg

            # 2. Index segment 1 before mid-recording Sync Time
            cam_dir = recordings_root / f"cam_{cam_id}"
            cam_dir.mkdir(parents=True, exist_ok=True)
            seg1 = cam_dir / "2026-12-06_12-00-00-000000.mp4"
            seg1.write_bytes(b"ftypmp42-seg1")
            indexer = RecordingIndexer(recordings_root, rec_repo, prober=_StubSegmentProber())
            idx1 = indexer.index_segment(cam_id, seg1)
            assert idx1.clip is not None and idx1.action == "indexed_complete"
            seg1_bytes_before = seg1.read_bytes()

            # 3. Execute Sync Time mid-recording (EST = -500) -> updates OSD only
            sync_winter = await client.post(f"/api/cameras/{cam_id}/sync-time")
            assert sync_winter.status_code == 200
            winter_body = sync_winter.json()
            assert winter_body["status"] == FieldStatus.APPLIED.value
            assert winter_body["ntp_verified"] is True
            assert winter_body["applied_tz_code"] == -500
            assert seg1.is_file() and seg1.read_bytes() == seg1_bytes_before

            # 4. Subsequent segments continue monotonically anchored to NVR host UTC clock
            seg2 = cam_dir / "2026-12-06_12-03-00-000000.mp4"
            seg3 = cam_dir / "2026-12-06_12-06-00-000000.mp4"
            seg2.write_bytes(b"ftypmp42-seg2")
            seg3.write_bytes(b"ftypmp42-seg3")
            assert indexer.index_segment(cam_id, seg2).action == "indexed_complete"
            assert indexer.index_segment(cam_id, seg3).action == "indexed_complete"

            clips = rec_repo.list_in_range(
                cam_id, "2026-12-06T00:00:00Z", "2026-12-06T23:59:59Z"
            )
            assert [c.file_path for c in clips] == [
                str(seg1.resolve()),
                str(seg2.resolve()),
                str(seg3.resolve()),
            ]
            assert [c.start_utc for c in clips] == [
                "2026-12-06T12:00:00Z",
                "2026-12-06T12:03:00Z",
                "2026-12-06T12:06:00Z",
            ]
            assert [c.end_utc for c in clips] == [
                "2026-12-06T12:03:00Z",
                "2026-12-06T12:06:00Z",
                "2026-12-06T12:09:00Z",
            ]

            # 5. Verify camera_time_synced event emitted and DST spring-forward yields EDT (-400)
            events = ev_repo.list_events(camera_id=cam_id, limit=20)
            assert any(ev.event_type == CameraEventType.CAMERA_TIME_SYNCED.value for ev in events)

            clock.epoch = int(datetime(2026, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp())
            sync_dst = await client.post(f"/api/cameras/{cam_id}/sync-time")
            assert sync_dst.status_code == 200
            assert sync_dst.json()["applied_tz_code"] == -400
            assert len(sent_timesync_payloads) == 2
    finally:
        await ipc_server.stop()
