"""Integration tests for Phase T2 Telemetry window, incident triage, RBAC, and export."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.db.auth_repo import SqliteAuthRepository
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.db.settings_repo import SqliteSettingsRepository
from app.db.telemetry_repo import SqliteTelemetryRepository
from app.domain.enums import UserRole
from app.domain.models import AuthPrincipal, CameraRecord, DiskUsageStats, MountEntry, RecordingClip
from app.domain.telemetry import TelemetrySampleRow
from app.services.auth_service import AuthService, SessionTokenSigner
from app.services.camera_service import CameraService
from app.services.event_bus import EventBus
from app.services.kp2p.netsdk_client import NetSdkClient
from app.services.provider_service import ProviderService
from app.services.providers.registry import build_default_provider_registry
from app.services.retention_reaper import ClipLeaseManager
from app.services.settings_service import SettingsService
from app.services.stream_proxy import StreamProxyService
from app.services.telemetry_service import TelemetryService
from app.services.usb_guard import UsbStorageGuard
from app.services.vault import AesGcmVault
from app.services.vod_service import VodService
from app.services.webhook_notifier import WebhookNotifier
from app.web.app_factory import create_web_app
from app.web.container import WebAppContainer


class _FixedClock:
    def __init__(self, dt: datetime) -> None:
        self._epoch = int(dt.timestamp())

    def now_epoch_sec(self) -> int:
        return self._epoch

    def monotonic(self) -> float:
        return float(self._epoch)


class _StubInspector:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._path.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        gb = 1024**3
        return DiskUsageStats(240 * gb, 180 * gb, 60 * gb)


class _StubProxyHttp:
    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:
        return 200, {}, b""


class _StubTranscoder:
    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        pass

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        pass

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        pass


class _StubNetSdk:
    async def send_setup_rpc(
        self, camera: CameraRecord, password: str, request_body: dict[str, object]
    ) -> dict[str, object]:
        return {}


class _StubWebhookHttp:
    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        raise NotImplementedError

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        raise NotImplementedError

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        return 200, "{}"


class _StubIpcClient:
    def __init__(self, ok: bool = True) -> None:
        self._ok = ok

    async def call(self, action: str, params: dict[str, object] | None = None) -> dict[str, object]:
        if not self._ok:
            raise TimeoutError("ipc down")
        return {
            "ok": True,
            "data": {
                "workers": {
                    "cam_1": {
                        "state": "streaming",
                        "active_stream": 1,
                        "dropped_frames": 0,
                        "bytes_rx": 12000,
                        "reconnect_attempts": 0,
                        "mediamtx_recording": True,
                    }
                }
            },
        }


def _build_env(
    tmp_path: Path,
    *,
    with_service: bool = True,
    ipc_ok: bool = True,
) -> tuple[httpx.ASGITransport, SqliteCameraRepository, SqliteRecordingRepository, SqliteTelemetryRepository, AuthService]:
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    settings_repo = SqliteSettingsRepository(db)
    tel_repo = SqliteTelemetryRepository(db)

    master_key = b"K" * 32
    vault = AesGcmVault(master_key)
    storage_dir = tmp_path / "storage"
    (storage_dir / "recordings").mkdir(parents=True)
    clock = _FixedClock(datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC))
    auth_svc = AuthService(auth_repo, ev_repo, SessionTokenSigner(master_key), clock=clock)
    usb_guard = UsbStorageGuard(storage_dir, _StubInspector(storage_dir), ev_repo)
    settings_svc = SettingsService(
        settings_repo,
        ev_repo,
        cam_repo,
        vault,
        WebhookNotifier(_StubWebhookHttp()),
        _StubTranscoder(),
        tmp_path / "snaps",
        "pw",
        clock=clock,
    )
    ipc = _StubIpcClient(ok=ipc_ok)
    tel_svc = (
        TelemetryService(
            telemetry_repo=tel_repo,
            recording_repo=rec_repo,
            camera_repo=cam_repo,
            event_repo=ev_repo,
            settings_service=settings_svc,
            usb_guard=usb_guard,
            clock=clock,
            ipc_client=ipc,
        )
        if with_service
        else None
    )
    container = WebAppContainer(
        auth_service=auth_svc,
        provider_service=ProviderService(build_default_provider_registry(), prov_repo, cam_repo, ev_repo, vault),
        camera_service=CameraService(cam_repo, ev_repo, vault),
        usb_guard=usb_guard,
        stream_proxy=StreamProxyService(
            camera_repo=cam_repo,
            internal_password="pw",
            http_client=_StubProxyHttp(),
        ),
        vod_service=VodService(
            recording_repo=rec_repo,
            camera_repo=cam_repo,
            event_repo=ev_repo,
            recordings_root=storage_dir / "recordings",
            lease_manager=ClipLeaseManager(tmp_path / "leases", clock=clock),
            compat_cache_dir=tmp_path / "compat",
            transcoder=_StubTranscoder(),
            clock=clock,
        ),
        netsdk_client=NetSdkClient(cam_repo, ev_repo, vault, _StubNetSdk()),
        settings_service=settings_svc,
        event_bus=EventBus(),
        ipc_client=ipc,
        telemetry_service=tel_svc,
    )
    return httpx.ASGITransport(app=create_web_app(container)), cam_repo, rec_repo, tel_repo, auth_svc


@pytest.mark.integration
async def test_telemetry_window_triage_rbac_and_export(tmp_path: Path) -> None:
    """Covers /window (live overlay + validation), /ack & /notes RBAC, and /export JSON."""
    transport, cam_repo, rec_repo, tel_repo, auth_svc = _build_env(tmp_path)
    cam_repo.upsert(CameraRecord("cam_1", "50ft Road", "6233744713", 0, "admin", "v1:x"))
    admin_user = auth_svc.bootstrap_admin("admin", "StrongPass123!")
    _, admin_cookie = auth_svc.authenticate_password("admin", "StrongPass123!")
    admin_principal = AuthPrincipal(
        actor_id=admin_user.id,
        username=admin_user.username,
        role=UserRole.ADMIN,
        auth_kind="session",
    )
    auth_svc.create_user(admin_principal, "viewer1", "StrongPass123!", UserRole.VIEWER)
    _, viewer_cookie = auth_svc.authenticate_password("viewer1", "StrongPass123!")

    tel_repo.upsert_samples([
        TelemetrySampleRow("2026-12-28T11:50:00Z", "cam_1", "missed", loss_pct=100.0, signal_dbm=-104.0),
        TelemetrySampleRow("2026-12-28T11:55:00Z", "cam_1", "rec", bitrate_kbps=950.0, fps=15.0, signal_dbm=-85.0),
        TelemetrySampleRow("2026-12-28T11:55:00Z", "__host__", "host", disk_write_p95_ms=22.0, cpu_pct=19.0, dropped_frames=1),
    ])
    rec_repo.upsert_clip(
        RecordingClip(
            "c1", "cam_1", "2026-12-28T08:00:00Z", "2026-12-28T08:03:00Z",
            180.0, 1024 * 1024 * 100, 1, "H265", 800, 448, True, "/storage/a.mp4", False, "complete",
        )
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as v_client:
        v_client.cookies.set("nvr_session", viewer_cookie)
        r_ack_v = await v_client.post(
            "/api/telemetry/incidents/cam_1:2026-12-28T11:50:00Z/ack",
            json={"acknowledged": True, "camera_id": "cam_1", "started_at_utc": "2026-12-28T11:50:00Z"},
        )
        assert r_ack_v.status_code == 403
        r_note_v = await v_client.post(
            "/api/telemetry/incidents/cam_1:2026-12-28T11:50:00Z/notes",
            json={"text": "hi", "camera_id": "cam_1", "started_at_utc": "2026-12-28T11:50:00Z"},
        )
        assert r_note_v.status_code == 403

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as a_client:
        a_client.cookies.set("nvr_session", admin_cookie)
        assert (await a_client.get("/api/telemetry/window", params={"hours": 99})).status_code == 422
        assert (await a_client.get("/api/telemetry/window", params={"tz": "Mars/Olympus"})).status_code == 422

        inc_key = "cam_1:2026-12-28T11:50:00Z"
        r_ack = await a_client.post(
            f"/api/telemetry/incidents/{inc_key}/ack",
            json={"acknowledged": True, "camera_id": "cam_1", "started_at_utc": "2026-12-28T11:50:00Z"},
        )
        assert r_ack.status_code == 200 and r_ack.json()["ack_at_utc"] is not None

        r_note = await a_client.post(
            f"/api/telemetry/incidents/{inc_key}/notes",
            json={"text": "Verified LTE recovery", "camera_id": "cam_1", "started_at_utc": "2026-12-28T11:50:00Z"},
        )
        assert r_note.status_code == 200 and r_note.json()["note_text"] == "Verified LTE recovery"

        r_win = await a_client.get(
            "/api/telemetry/window",
            params={"hours": 6, "tz": "America/Toronto"},
        )
        assert r_win.status_code == 200
        body = r_win.json()
        assert body["recorder_connected"] is True
        assert len(body["bucket_keys"]) == 72
        assert body["cameras"][0]["states"][-1] == "rec"  # Live IPC tail overlaid
        assert body["incidents"][0]["ack_by"] == "admin"
        assert body["incidents"][0]["notes"][0]["note_text"] == "Verified LTE recovery"
        assert len(body["volume_14d"]) == 1

        r_exp = await a_client.get("/api/telemetry/export", params={"hours": 6})
        assert r_exp.status_code == 200
        assert 'filename="nvr-telemetry.json"' in r_exp.headers["content-disposition"]

    # Unconfigured service & IPC timeout paths
    t_unconf, _, _, _, auth_u = _build_env(tmp_path / "u", with_service=False)
    auth_u.bootstrap_admin("admin", "StrongPass123!")
    _, c_u = auth_u.authenticate_password("admin", "StrongPass123!")
    async with httpx.AsyncClient(transport=t_unconf, base_url="http://test") as u_client:
        u_client.cookies.set("nvr_session", c_u)
        assert (await u_client.get("/api/telemetry/window")).status_code == 422

    t_down, _, _, _, auth_d = _build_env(tmp_path / "d", ipc_ok=False)
    auth_d.bootstrap_admin("admin", "StrongPass123!")
    _, c_d = auth_d.authenticate_password("admin", "StrongPass123!")
    async with httpx.AsyncClient(transport=t_down, base_url="http://test") as d_client:
        d_client.cookies.set("nvr_session", c_d)
        r_down = await d_client.get("/api/telemetry/window")
        assert r_down.status_code == 200 and r_down.json()["recorder_connected"] is False
