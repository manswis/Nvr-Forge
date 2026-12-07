"""End-to-end FastAPI integration tests for Phase H1 hardware endpoints & HTTP status matrix."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import FieldStatus, HwApplyMode, HwRiskTier, UserRole
from app.domain.hw_registry import HW_MODEL_PROFILES, HwField
from app.domain.models import ClockSyncStatus
from app.services.hardware_service import HardwareSettingsService
from app.services.recorder_ipc import RecorderIpcServer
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
