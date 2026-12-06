"""End-to-end FastAPI integration tests for Phase R2 recording modes, schedules, and health."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.domain.enums import ConnectionIndicator, RecordingIndicator, RecordingMode
from app.services.recorder_ipc import RecorderIpcServer
from app.services.stream_proxy import StreamProxyService
from app.web.app_factory import create_web_app
from app.web.container import UdsRecorderIpcClient, WebAppContainer
from tests.integration.test_web_api_batch1 import _build_test_container


@pytest.mark.integration
async def test_phase_r2_recording_modes_schedule_validation_copy_and_health_api(
    tmp_path: Path,
) -> None:
    """Tests validate-schedule, mode/schedule CRUD, atomic copy, RBAC, and /api/health states."""
    sock_path = tmp_path / "r2_recorder.sock"
    ipc_payload: dict[str, object] = {
        "storage_healthy": True,
        "now_mono": 1000.0,
        "workers": {},
    }

    async def _health_h(_p: dict[str, object]) -> dict[str, object]:
        return dict(ipc_payload)

    async def _reload_h(_p: dict[str, object]) -> dict[str, object]:
        return {"reloaded": True}

    ipc_server = RecorderIpcServer(
        sock_path,
        {"health": _health_h, "reload_cameras": _reload_h},
    )
    await ipc_server.start()
    try:
        container, _ = _build_test_container(tmp_path, sock_path=sock_path)
        app = create_web_app(container)
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as admin_c:
            assert (
                await admin_c.post(
                    "/api/auth/setup",
                    json={"username": "admin", "password": "AdminPassword123"},
                )
            ).status_code == 201
            assert (
                await admin_c.post(
                    "/api/auth/users",
                    json={
                        "username": "viewer1",
                        "password": "ViewerPassword123",
                        "role": "viewer",
                    },
                )
            ).status_code == 201

            # 1. Canonical schedule validation endpoint (valid + conflict + unaligned)
            valid_resp = await admin_c.post(
                "/api/cameras/validate-schedule",
                json={
                    "intervals": [
                        {"id": "night", "start_min": 1320, "end_min": 360, "days": [4]},
                        {"id": "work", "start_min": 540, "end_min": 1020, "days": [0, 1]},
                    ]
                },
            )
            assert valid_resp.status_code == 200
            v_data = valid_resp.json()
            assert v_data["valid"] is True
            assert [it["id"] for it in v_data["intervals"]] == ["work", "night"]
            assert v_data["total_hours_per_week"] == 24.0

            overlap_resp = await admin_c.post(
                "/api/cameras/validate-schedule",
                json={
                    "intervals": [
                        {"id": "fri", "start_min": 1320, "end_min": 360, "days": [4]},
                        {"id": "sat", "start_min": 300, "end_min": 540, "days": [5]},
                    ]
                },
            )
            assert overlap_resp.status_code == 200
            assert overlap_resp.json()["valid"] is False
            assert "Sat" in str(overlap_resp.json()["error"])

            # 2. Create cameras (reject empty scheduled; accept continuous, live_only, scheduled)
            assert (
                await admin_c.post(
                    "/api/cameras",
                    json={
                        "name": "RejectEmpty",
                        "device_id": "6000000001",
                        "recording_mode": "scheduled",
                        "recording_schedule": [],
                    },
                )
            ).status_code == 422

            c1 = (
                await admin_c.post(
                    "/api/cameras",
                    json={
                        "name": "50ft Road",
                        "device_id": "6233744713",
                        "timezone": "UTC",
                        "recording_mode": "scheduled",
                        "recording_schedule": [
                            {
                                "id": "day",
                                "start_min": 540,
                                "end_min": 1020,
                                "days": [0, 1, 2, 3, 4, 5, 6],
                            }
                        ],
                    },
                )
            ).json()
            c2 = (
                await admin_c.post(
                    "/api/cameras",
                    json={
                        "name": "30ft Road",
                        "device_id": "6116915405",
                        "timezone": "Asia/Kolkata",
                        "recording_mode": "live_only",
                    },
                )
            ).json()
            c3 = (
                await admin_c.post(
                    "/api/cameras",
                    json={
                        "name": "Backyard",
                        "device_id": "6116915406",
                        "timezone": "UTC",
                        "enabled": False,
                    },
                )
            ).json()
            assert c1["recording_mode"] == RecordingMode.SCHEDULED.value
            assert len(c1["recording_schedule"]) == 1
            assert c2["recording_mode"] == RecordingMode.LIVE_ONLY.value

            # 3. PATCH mode/schedule + preserve across disable -> re-enable
            patched = await admin_c.patch(
                f"/api/cameras/{c1['id']}",
                json={"enabled": False},
            )
            assert patched.status_code == 200
            assert patched.json()["enabled"] is False
            assert patched.json()["recording_mode"] == RecordingMode.SCHEDULED.value
            assert len(patched.json()["recording_schedule"]) == 1
            assert (
                await admin_c.patch(
                    f"/api/cameras/{c1['id']}",
                    json={
                        "enabled": True,
                        "recording_schedule": [
                            {
                                "id": "day",
                                "start_min": 540,
                                "end_min": 1020,
                                "days": [0, 1, 2, 3, 4, 5, 6],
                            }
                        ],
                    },
                )
            ).status_code == 200

            # 4. Atomic copy-recording-config (admin succeeds w/ TZ warning; viewer gets 403)
            copy_resp = await admin_c.post(
                f"/api/cameras/{c1['id']}/copy-recording-config",
                json={"target_camera_ids": [c2["id"], c3["id"]]},
            )
            assert copy_resp.status_code == 200
            c_body = copy_resp.json()
            assert c_body["source_camera_id"] == c1["id"]
            assert c_body["recording_mode"] == RecordingMode.SCHEDULED.value
            assert c_body["interval_count"] == 1
            assert c_body["updated_camera_ids"] == [c2["id"], c3["id"]]
            assert len(c_body["timezone_warnings"]) == 1
            assert "Asia/Kolkata" in c_body["timezone_warnings"][0]

            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as viewer_c:
                assert (
                    await viewer_c.post(
                        "/api/auth/login",
                        json={"username": "viewer1", "password": "ViewerPassword123"},
                    )
                ).status_code == 200
                # Read-only validate-schedule succeeds for viewer; copy-recording-config is 403
                assert (
                    await viewer_c.post("/api/cameras/validate-schedule", json={"intervals": []})
                ).status_code == 200
                assert (
                    await viewer_c.post(
                        f"/api/cameras/{c1['id']}/copy-recording-config",
                        json={"target_camera_ids": [c2["id"]]},
                    )
                ).status_code == 403

            # 5. /api/health effective_state projection (observed writes + malformed worker guard)
            await admin_c.patch(
                f"/api/cameras/{c2['id']}",
                json={"recording_mode": "live_only"},
            )
            ipc_payload["workers"] = {
                c1["id"]: {
                    "state": "streaming",
                    "active_stream": 1,
                    "dropped_frames": 0,
                    "bytes_rx": 2048,
                    "reconnect_attempts": 0,
                    "pts_drift_warnings": 0,
                    "last_error": None,
                    "recording_started_mono": 980.0,
                    "last_segment_write_mono": 995.0,
                    "mediamtx_recording": True,
                },
                c2["id"]: {
                    "state": "streaming",
                    "active_stream": True,  # bool rejected safely by _parse_int
                    "last_error": "transient",
                    "last_segment_write_mono": True,  # bool safely ignored
                },
                c3["id"]: "not-a-dict",
                "unknown_state_cam": {"state": "bogus_state"},
            }
            h_ok = (await admin_c.get("/api/health")).json()
            assert h_ok["status"] == "ok"
            assert h_ok["degraded_cameras"] == {}
            st_c1 = h_ok["camera_states"][c1["id"]]
            st_c2 = h_ok["camera_states"][c2["id"]]
            st_c3 = h_ok["camera_states"][c3["id"]]
            assert st_c1["connection"] == ConnectionIndicator.LIVE.value
            assert st_c1["next_transition_utc"] is not None
            assert st_c2["recording"] == RecordingIndicator.LIVE_ONLY.value
            assert st_c3["connection"] == ConnectionIndicator.DISABLED.value

            # Also verify unknown worker state & missing now_mono fallback cleanly
            ipc_payload["now_mono"] = None
            ipc_payload["workers"] = {c1["id"]: {"state": "bogus_state"}}
            h_unknown = (await admin_c.get("/api/health")).json()
            assert h_unknown["camera_states"][c1["id"]]["connection"] == (
                ConnectionIndicator.OFFLINE.value
            )

            # 6. Degraded camera (corrupt TZ in DB on scheduled camera) surfaces in /api/health
            cam_repo = SqliteCameraRepository(SqliteDatabase(tmp_path / "nvr.db"))
            bad_c1 = cam_repo.get_by_id(c1["id"])
            assert bad_c1 is not None
            cam_repo.upsert(replace(bad_c1, timezone="Mars/Olympus"))
            h_deg = (await admin_c.get("/api/health")).json()
            assert h_deg["status"] == "degraded"
            assert h_deg["degraded_cameras"] == {c1["id"]: "bad_timezone"}
            assert h_deg["camera_states"][c1["id"]]["degraded_reason"] == "bad_timezone"
            assert h_deg["camera_states"][c1["id"]]["should_record"] is True
    finally:
        await ipc_server.stop()


@pytest.mark.integration
async def test_phase_r5_end_to_end_recording_modes_wake_lease_and_observed_writes(
    tmp_path: Path,
) -> None:
    """End-to-end Phase R5 sign-off for disable, live_only wake, scheduled, REC Fault & copy."""
    sock_path = tmp_path / "r5_recorder.sock"
    ipc_actions: list[tuple[str, dict[str, object]]] = []
    wake_mode: dict[str, str] = {"mode": "ok"}
    path_ready: dict[str, bool] = {"ready": True}
    ipc_state: dict[str, Any] = {
        "storage_healthy": True,
        "now_mono": 2000.0,
        "workers": {},
    }

    async def _health_h(_p: dict[str, object]) -> dict[str, object]:
        return dict(ipc_state)

    async def _reload_h(params: dict[str, object]) -> dict[str, object]:
        ipc_actions.append(("reload_cameras", dict(params)))
        return {"reloaded": True}

    async def _req_live_h(params: dict[str, object]) -> dict[str, object]:
        ipc_actions.append(("request_live", dict(params)))
        if wake_mode["mode"] == "busy":
            return {"status": "busy"}
        return {"status": "waking"}

    async def _rel_live_h(params: dict[str, object]) -> dict[str, object]:
        ipc_actions.append(("release_live", dict(params)))
        return {"released": True}

    class _StubWhepHttp:
        async def forward(
            self,
            method: str,
            url: str,
            headers: dict[str, str],
            body: bytes = b"",
            timeout_sec: float = 10.0,
        ) -> tuple[int, dict[str, str], bytes]:
            if method == "POST":
                return (
                    201,
                    {
                        "content-type": "application/sdp",
                        "location": f"/{url.split('/')[3]}/whep/sess_r5",
                    },
                    b"v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
                )
            return 200, {"content-type": "text/plain"}, b"ok"

    class _StubMtx:
        async def get_path(self, _path_name: str) -> dict[str, object] | None:
            return {"ready": path_ready["ready"]}

    class _FastClock:
        def __init__(self) -> None:
            self._t = 0.0

        def monotonic(self) -> float:
            self._t += 1.0
            return self._t

        def now_epoch_sec(self) -> int:
            return 1700000000

    async def _noop_sleep(_sec: float) -> None:
        return None

    ipc_server = RecorderIpcServer(
        sock_path,
        {
            "health": _health_h,
            "reload_cameras": _reload_h,
            "request_live": _req_live_h,
            "release_live": _rel_live_h,
        },
    )
    await ipc_server.start()
    try:
        base, sentinel_path = _build_test_container(tmp_path, sock_path=sock_path)
        cam_repo = SqliteCameraRepository(SqliteDatabase(tmp_path / "nvr.db"))
        proxy = StreamProxyService(
            camera_repo=cam_repo,
            internal_password="r5_secret_password",
            http_client=_StubWhepHttp(),
            ipc_client=UdsRecorderIpcClient(sock_path),
            mediamtx=_StubMtx(),  # type: ignore[arg-type]
            sleep_fn=_noop_sleep,
            clock=_FastClock(),
        )
        container = WebAppContainer(
            auth_service=base.auth_service,
            provider_service=base.provider_service,
            camera_service=base.camera_service,
            usb_guard=base.usb_guard,
            stream_proxy=proxy,
            vod_service=base.vod_service,
            netsdk_client=base.netsdk_client,
            settings_service=base.settings_service,
            event_bus=base.event_bus,
            ipc_client=base.ipc_client,
        )
        app = create_web_app(container)
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            assert (
                await c.post(
                    "/api/auth/setup",
                    json={"username": "admin", "password": "AdminPassword123"},
                )
            ).status_code == 201

            cam1 = (
                await c.post(
                    "/api/cameras",
                    json={
                        "name": "50ft Road",
                        "device_id": "6233744713",
                        "timezone": "UTC",
                        "recording_mode": "continuous",
                    },
                )
            ).json()
            cam2 = (
                await c.post(
                    "/api/cameras",
                    json={
                        "name": "30ft Road1",
                        "device_id": "6116915405",
                        "timezone": "America/New_York",
                        "enabled": False,
                    },
                )
            ).json()

            # 1. Disable camera -> WHEP returns 409 X-NVR-Wake-Status: disabled, event logged
            assert (
                await c.patch(f"/api/cameras/{cam1['id']}", json={"enabled": False})
            ).status_code == 200
            dis_whep = await c.post(
                f"/stream/{cam1['id']}/whep",
                content=b"v=0\r\n",
                headers={"content-type": "application/sdp"},
            )
            assert dis_whep.status_code == 409
            assert dis_whep.headers["x-nvr-wake-status"] == "disabled"
            health_dis = (await c.get("/api/health")).json()
            assert health_dis["camera_states"][cam1["id"]]["connection"] == "disabled"
            assert health_dis["camera_states"][cam1["id"]]["recording"] == "stopped"

            # 2. Re-enable & switch to Live Only -> on-demand wake + release, never reports REC
            assert (
                await c.patch(
                    f"/api/cameras/{cam1['id']}",
                    json={"enabled": True, "recording_mode": "live_only"},
                )
            ).status_code == 200
            ipc_state["workers"] = {
                cam1["id"]: {
                    "state": "streaming",
                    "active_stream": 1,
                    "bytes_rx": 4096,
                    "mediamtx_recording": False,
                }
            }
            wake_ok = await c.post(
                f"/stream/{cam1['id']}/whep",
                content=b"v=0\r\n",
                headers={"content-type": "application/sdp"},
            )
            assert wake_ok.status_code == 201
            assert wake_ok.headers["location"] == f"/stream/{cam1['id']}/whep/sess_r5"
            assert any(act == "request_live" for act, _ in ipc_actions)
            health_live = (await c.get("/api/health")).json()
            assert health_live["camera_states"][cam1["id"]]["connection"] == "live"
            assert health_live["camera_states"][cam1["id"]]["recording"] == "live_only"

            assert (await c.delete(f"/stream/{cam1['id']}/whep/sess_r5")).status_code == 200
            assert any(act == "release_live" for act, _ in ipc_actions)

            # 3. Busy & Wake Timeout typed headers
            wake_mode["mode"] = "busy"
            busy_r = await c.post(
                f"/stream/{cam1['id']}/whep",
                content=b"v=0\r\n",
                headers={"content-type": "application/sdp"},
            )
            assert busy_r.status_code == 409
            assert busy_r.headers["x-nvr-wake-status"] == "busy"

            wake_mode["mode"] = "ok"
            path_ready["ready"] = False
            to_r = await c.post(
                f"/stream/{cam1['id']}/whep",
                content=b"v=0\r\n",
                headers={"content-type": "application/sdp"},
            )
            assert to_r.status_code == 504
            assert to_r.headers["x-nvr-wake-status"] == "timeout"

            # 4. Scheduled (daytime + overnight +1d), observed REC vs REC Fault, and atomic copy
            sched_intervals = [
                {
                    "id": "day",
                    "start_min": 540,
                    "end_min": 1020,
                    "days": [0, 1, 2, 3, 4, 5, 6],
                },
                {
                    "id": "night",
                    "start_min": 1320,
                    "end_min": 360,
                    "days": [0, 1, 2, 3, 4, 5, 6],
                },
            ]
            val_r = await c.post(
                "/api/cameras/validate-schedule",
                json={"intervals": sched_intervals},
            )
            assert val_r.status_code == 200 and val_r.json()["valid"] is True
            assert (
                await c.patch(
                    f"/api/cameras/{cam1['id']}",
                    json={
                        "recording_mode": "scheduled",
                        "recording_schedule": sched_intervals,
                    },
                )
            ).status_code == 200

            # Active continuous mode verifies observed REC vs REC Fault when USB degrades
            assert (
                await c.patch(
                    f"/api/cameras/{cam1['id']}",
                    json={"recording_mode": "continuous"},
                )
            ).status_code == 200
            ipc_state["workers"] = {
                cam1["id"]: {
                    "state": "streaming",
                    "active_stream": 1,
                    "bytes_rx": 8192,
                    "recording_started_mono": 1950.0,
                    "last_segment_write_mono": 1995.0,
                    "mediamtx_recording": True,
                }
            }
            h_rec = (await c.get("/api/health")).json()
            assert h_rec["camera_states"][cam1["id"]]["recording"] == "recording"

            sentinel_path.unlink()
            h_fault = (await c.get("/api/health")).json()
            assert h_fault["storage_healthy"] is False
            assert h_fault["camera_states"][cam1["id"]]["connection"] == "live"
            assert h_fault["camera_states"][cam1["id"]]["recording"] == "fault"
            sentinel_path.write_text("ok\n", encoding="utf-8")

            # Restore scheduled & atomically copy to 30ft Road1 with TZ mismatch warning
            assert (
                await c.patch(
                    f"/api/cameras/{cam1['id']}",
                    json={"recording_mode": "scheduled"},
                )
            ).status_code == 200
            copy_r = await c.post(
                f"/api/cameras/{cam1['id']}/copy-recording-config",
                json={"target_camera_ids": [cam2["id"]]},
            )
            assert copy_r.status_code == 200
            copy_body = copy_r.json()
            assert copy_body["interval_count"] == 2
            assert copy_body["updated_camera_ids"] == [cam2["id"]]
            assert any("America/New_York" in w for w in copy_body["timezone_warnings"])

            # Verify expected-gap events were emitted for Timeline attribution
            events = (await c.get(f"/api/events?camera_id={cam1['id']}")).json()
            ev_types = {ev["event_type"] for ev in events}
            assert "camera_disabled" in ev_types
            assert "mode_live_only" in ev_types
    finally:
        await ipc_server.stop()
