"""End-to-end FastAPI integration tests for Phase R2 recording modes, schedules, and health."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.domain.enums import ConnectionIndicator, RecordingIndicator, RecordingMode
from app.services.recorder_ipc import RecorderIpcServer
from app.web.app_factory import create_web_app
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
