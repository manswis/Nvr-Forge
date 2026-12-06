"""End-to-end async FastAPI integration tests for Phase 2 Batch 1 control plane & RBAC."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import AppConstants
from app.db.auth_repo import SqliteAuthRepository
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.db.settings_repo import SqliteSettingsRepository
from app.domain.errors import NvrError
from app.domain.models import (
    AuditEntry,
    DiscoveredCamera,
    DiskUsageStats,
    MountEntry,
    ProviderDescriptor,
    RecordingClip,
)
from app.schemas.system import AuditEntryResponse, RecordingResponse, SseEventEnvelope
from app.services.auth_service import AuthService, SessionTokenSigner
from app.services.camera_service import CameraService
from app.services.event_bus import EventBus
from app.services.kp2p.netsdk_client import NetSdkClient
from app.services.provider_service import ProviderService
from app.services.providers.registry import CameraProviderRegistry
from app.services.providers.rtsp_provider import RtspProviderPlugin
from app.services.providers.truecloud_provider import _TRUECLOUD_DESCRIPTOR
from app.services.recorder_ipc import RecorderIpcServer
from app.services.retention_reaper import ClipLeaseManager
from app.services.settings_service import SettingsService
from app.services.stream_proxy import StreamProxyService
from app.services.usb_guard import UsbStorageGuard
from app.services.vault import AesGcmVault
from app.services.vod_service import FfmpegMediaTranscoder, VodService
from app.services.webhook_notifier import WebhookNotifier
from app.web.app_factory import create_web_app
from app.web.container import UdsRecorderIpcClient, WebAppContainer


class _Inspector:
    def __init__(self, storage_dir: Path) -> None:
        self._dir = storage_dir

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._dir.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 2 if path == self._dir else 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return DiskUsageStats(10**11, 10**10, 9 * 10**10)


class _StubTrueCloud:
    @property
    def descriptor(self) -> ProviderDescriptor:
        return _TRUECLOUD_DESCRIPTOR

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:
        return {"account": inputs["account"], "password": inputs["password"]}

    async def discover_cameras(self, inputs: dict[str, str]) -> list[DiscoveredCamera]:
        return [
            DiscoveredCamera(
                "JAS5D86233744713",
                "6233744713",
                "50ft Road",
                "admin",
                "TopSecretCamPw!",
                1,
                "4g",
                1,
                False,
            )
        ]


def _build_test_container(
    tmp_path: Path,
    sock_path: Path | None = None,
    allow_no_auth: bool = False,
) -> tuple[WebAppContainer, Path]:
    root_dir = tmp_path / "root"
    root_dir.mkdir(parents=True, exist_ok=True)
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    sentinel = storage_dir / AppConstants.USB_SENTINEL_FILENAME
    sentinel.write_text("ok\n", encoding="utf-8")

    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    settings_repo = SqliteSettingsRepository(db)
    master_key = b"W" * AppConstants.VAULT_KEY_BYTES
    vault = AesGcmVault(master_key)
    signer = SessionTokenSigner(master_key)
    auth_svc = AuthService(
        auth_repo,
        ev_repo,
        signer,
        allow_no_auth=allow_no_auth,
        bind_host="0.0.0.0",
    )
    registry = CameraProviderRegistry()
    registry.register(_StubTrueCloud())
    registry.register(RtspProviderPlugin())
    ipc = UdsRecorderIpcClient(sock_path) if sock_path is not None else None
    prov_svc = ProviderService(registry, prov_repo, cam_repo, ev_repo, vault)
    cam_svc = CameraService(cam_repo, ev_repo, vault, ipc_client=ipc)
    usb_guard = UsbStorageGuard(storage_dir, _Inspector(storage_dir), ev_repo, root_path=root_dir)
    transcoder = FfmpegMediaTranscoder()
    return (
        WebAppContainer(
            auth_service=auth_svc,
            provider_service=prov_svc,
            camera_service=cam_svc,
            usb_guard=usb_guard,
            stream_proxy=StreamProxyService(cam_repo, "boot-pw"),
            vod_service=VodService(
                rec_repo,
                cam_repo,
                ev_repo,
                storage_dir / "recordings",
                ClipLeaseManager(tmp_path / "leases"),
                transcoder=transcoder,
            ),
            netsdk_client=NetSdkClient(cam_repo, ev_repo, vault),
            settings_service=SettingsService(
                settings_repo,
                ev_repo,
                cam_repo,
                vault,
                WebhookNotifier(),
                transcoder,
                tmp_path / "snaps",
                "boot-pw",
            ),
            event_bus=EventBus(),
            ipc_client=ipc,
        ),
        sentinel,
    )


@pytest.mark.integration
async def test_phase2_batch1_end_to_end_auth_rbac_providers_cameras_and_ipc(
    tmp_path: Path,
) -> None:
    """Tests full HTTP API lifecycle, RBAC boundaries, secret masking, and live UDS IPC."""
    sock_path = tmp_path / "recorder.sock"
    health_mode = {"mode": "ok"}

    async def _health_h(_p: dict[str, object]) -> dict[str, object]:
        if health_mode["mode"] == "no_workers":
            return {"storage_healthy": True, "workers": "unexpected"}
        if health_mode["mode"] == "err":
            raise NvrError("recorder busy")
        return {"storage_healthy": True, "workers": {"1": {"state": "streaming"}}}

    async def _action_h(p: dict[str, object]) -> dict[str, object]:
        return {"echo": p}

    ipc_server = RecorderIpcServer(
        sock_path,
        {
            "health": _health_h,
            "pause_15m": _action_h,
            "resume": _action_h,
            "switch_stream": _action_h,
        },
    )
    await ipc_server.start()
    try:
        container, sentinel = _build_test_container(tmp_path, sock_path=sock_path)
        app = create_web_app(container)

        @app.get("/api/_test_unmapped_error")
        async def _boom() -> dict[str, str]:
            raise NvrError("unexpected internal domain error")

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Public health + security headers + IPC edge modes
            h_resp = await client.get("/api/health")
            assert h_resp.status_code == 200
            assert h_resp.headers["X-Content-Type-Options"] == "nosniff"
            assert h_resp.headers["X-Frame-Options"] == "SAMEORIGIN"
            h_json = h_resp.json()
            assert h_json["status"] == "ok" and h_json["recorder_connected"] is True
            assert h_json["workers"] == {"1": {"state": "streaming"}}

            health_mode["mode"] = "no_workers"
            h_nw = (await client.get("/api/health")).json()
            assert h_nw["recorder_connected"] is True and h_nw["workers"] == {}
            health_mode["mode"] = "err"
            assert (await client.get("/api/health")).json()["recorder_connected"] is False
            health_mode["mode"] = "ok"

            st = (await client.get("/api/auth/status")).json()
            assert st["needs_setup"] is True and st["authenticated"] is False

            # Protected endpoints reject unauthenticated requests (401)
            assert (await client.get("/api/cameras")).status_code == 401
            assert (
                await client.get("/api/cameras", headers={"Authorization": "Basic abc"})
            ).status_code == 401
            assert (
                await client.get("/api/cameras", headers={"Authorization": "Bearer   "})
            ).status_code == 401
            assert (await client.get("/api/auth/me")).status_code == 401

            # 2. First-run admin setup (with X-Forwarded-Proto: https) & login/logout
            setup_resp = await client.post(
                "/api/auth/setup",
                json={"username": "admin", "password": "AdminPassword123"},
                headers={"x-forwarded-proto": "https"},
            )
            assert setup_resp.status_code == 201
            assert "password" not in setup_resp.text
            assert "Secure" in setup_resp.headers.get("set-cookie", "")

            assert (await client.post("/api/auth/logout")).status_code == 204
            login_resp = await client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "AdminPassword123"},
            )
            assert login_resp.status_code == 200
            assert (await client.get("/api/auth/me")).json()["role"] == "admin"
            assert (await client.get("/api/auth/status")).json()["authenticated"] is True

            # 3. Admin user & Bearer API key management
            viewer_resp = await client.post(
                "/api/auth/users",
                json={"username": "viewer1", "password": "ViewerPassword123", "role": "viewer"},
            )
            assert viewer_resp.status_code == 201
            viewer_id = viewer_resp.json()["id"]
            assert len((await client.get("/api/auth/users")).json()) == 2

            key_resp = await client.post("/api/auth/api-keys", json={"name": "CI", "role": "admin"})
            assert key_resp.status_code == 201
            admin_bearer = key_resp.json()["plaintext_key"]
            key_id = key_resp.json()["api_key"]["id"]
            assert len((await client.get("/api/auth/api-keys")).json()) == 1

            # 4. Multi-provider catalog, discover, import, resync, delete + TrueCloud alias
            cat = (await client.get("/api/providers/catalog")).json()
            assert [p["provider_id"] for p in cat] == ["truecloud", "local_rtsp"]
            disc = await client.post(
                "/api/providers/discover",
                json={"provider_id": "truecloud", "inputs": {"account": "+9199", "password": "pw"}},
            )
            assert disc.status_code == 200
            assert "TopSecretCamPw!" not in disc.text

            imp = await client.post(
                "/api/providers/import",
                json={
                    "provider_id": "truecloud",
                    "inputs": {"account": "+9199", "password": "pw"},
                    "save_credentials": True,
                },
            )
            assert imp.status_code == 201
            assert "TopSecretCamPw!" not in imp.text
            acc_id = imp.json()["account"]["id"]
            cam1_id = imp.json()["cameras"][0]["id"]
            assert imp.json()["cameras"][0]["password_masked"] == AppConstants.VAULT_MASKED_DISPLAY
            assert len((await client.get("/api/providers/accounts")).json()) == 1

            resync_resp = await client.post(f"/api/providers/accounts/{acc_id}/resync", json={})
            assert resync_resp.status_code == 200
            assert (await client.delete(f"/api/providers/accounts/{acc_id}")).status_code == 204

            tc_alias = await client.post(
                "/api/cameras/import-truecloud",
                json={"account": "+9199", "password": "pw"},
            )
            assert tc_alias.status_code == 201

            # 5. Camera CRUD + RTSP secret redaction + live UDS controls
            rtsp_create = await client.post(
                "/api/cameras",
                json={
                    "name": "Driveway PoE",
                    "driver": "rtsp",
                    "main_rtsp_url": "rtsp://admin:HiddenRtspPw@192.168.1.50:554/s1",
                    "sub_rtsp_url": "rtsp://admin:HiddenRtspPw@192.168.1.50:554/s2",
                },
            )
            assert rtsp_create.status_code == 201
            assert "HiddenRtspPw" not in rtsp_create.text
            rtsp_id = rtsp_create.json()["id"]

            assert len((await client.get("/api/cameras")).json()) == 2
            assert (await client.get(f"/api/cameras/{rtsp_id}")).status_code == 200
            assert (
                await client.patch(f"/api/cameras/{rtsp_id}", json={"segment_sec_override": 600})
            ).status_code == 200
            assert (
                await client.post(f"/api/cameras/{cam1_id}/pause-app", json={"minutes": 10})
            ).status_code == 200
            assert (await client.post(f"/api/cameras/{cam1_id}/resume")).status_code == 200
            assert (
                await client.post(f"/api/cameras/{cam1_id}/stream-switch", json={"stream": 0})
            ).status_code == 200

            # 6. Viewer RBAC enforcement over HTTP (read=200, mutate=403)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as viewer_client:
                assert (
                    await viewer_client.post(
                        "/api/auth/login",
                        json={"username": "viewer1", "password": "ViewerPassword123"},
                    )
                ).status_code == 200
                assert (await viewer_client.get("/api/cameras")).status_code == 200
                assert (await viewer_client.get("/api/providers/catalog")).status_code == 200
                assert (
                    await viewer_client.post(
                        "/api/cameras", json={"name": "Nope", "device_id": "999"}
                    )
                ).status_code == 403
                assert (await viewer_client.delete(f"/api/cameras/{rtsp_id}")).status_code == 403
                assert (await viewer_client.get("/api/auth/users")).status_code == 403

            # 7. Bearer API key auth + revocation + delete camera/user + unmapped 500 handler
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as bearer_client:
                assert (
                    await bearer_client.get(
                        "/api/cameras", headers={"Authorization": f"Bearer {admin_bearer}"}
                    )
                ).status_code == 200
                assert (await client.delete(f"/api/auth/api-keys/{key_id}")).status_code == 204
                assert (
                    await bearer_client.get(
                        "/api/cameras", headers={"Authorization": f"Bearer {admin_bearer}"}
                    )
                ).status_code == 401

            assert (await client.delete(f"/api/cameras/{rtsp_id}")).status_code == 204
            assert (await client.delete(f"/api/auth/users/{viewer_id}")).status_code == 204
            assert (await client.get("/api/_test_unmapped_error")).status_code == 500

        sentinel.unlink()
    finally:
        await ipc_server.stop()

    # Degraded USB storage + unreachable IPC socket on /api/health
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as post_client:
        degraded = (await post_client.get("/api/health")).json()
        assert degraded["status"] == "degraded" and degraded["recorder_connected"] is False

    # No-auth mode returns synthetic local admin without cookie/key
    no_auth_dir = tmp_path / "noauth"
    no_auth_container, _ = _build_test_container(no_auth_dir, sock_path=None, allow_no_auth=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_web_app(no_auth_container)),
        base_url="http://testserver",
    ) as no_auth_client:
        assert (await no_auth_client.get("/api/auth/me")).json()["role"] == "admin"
        assert (await no_auth_client.get("/api/health")).json()["recorder_connected"] is False

    # Phase 1.5 frozen system DTO conversion checks
    clip_dto = RecordingResponse.from_clip(
        RecordingClip(
            "r1",
            "1",
            "2026-12-05T00:00:00Z",
            "2026-12-05T00:05:00Z",
            300.0,
            1024,
            1,
            "H265",
            800,
            448,
            True,
            "/storage/secret.mp4",
            False,
            "complete",
        )
    )
    assert "file_path" not in clip_dto.model_dump()
    audit_dto = AuditEntryResponse.from_entry(
        AuditEntry(1, "2026-12-05T00:00:00Z", "admin", "camera.create", "camera:1", "ok")
    )
    assert audit_dto.actor == "admin"
    sse = SseEventEnvelope(event="camera_state", ts_utc="2026-12-05T00:00:00Z", data={"id": "1"})
    assert sse.event == "camera_state"
