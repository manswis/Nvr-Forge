"""End-to-end async FastAPI integration tests for Phase R1.1-R1.2 Recordings Index & Range APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
from app.domain.enums import CameraEventType, RecordingStatus, UserRole
from app.domain.models import AuthPrincipal, CameraRecord, DiskUsageStats, MountEntry, RecordingClip
from app.services.auth_service import AuthService, SessionTokenSigner
from app.services.camera_service import CameraService
from app.services.event_bus import EventBus
from app.services.kp2p.netsdk_client import NetSdkClient
from app.services.provider_service import ProviderService
from app.services.providers.registry import build_default_provider_registry
from app.services.retention_reaper import ClipLeaseManager
from app.services.settings_service import SettingsService
from app.services.stream_proxy import StreamProxyService
from app.services.usb_guard import UsbStorageGuard
from app.services.vault import AesGcmVault
from app.services.vod_service import VodService
from app.services.webhook_notifier import WebhookNotifier
from app.web.app_factory import create_web_app
from app.web.container import WebAppContainer


class _FixedClock:
    def __init__(self, dt_utc: datetime) -> None:
        self._epoch = int(dt_utc.timestamp())

    def now_epoch_sec(self) -> int:
        return self._epoch

    def monotonic(self) -> float:
        return 100.0


class _StubInspector:
    def __init__(self, storage_dir: Path) -> None:
        self._dir = storage_dir

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._dir.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 2 if path == self._dir else 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return DiskUsageStats(10**11, 10**10, 9 * 10**10)


class _StubIpcClient:
    def __init__(self, response: dict[str, object] | Exception) -> None:
        self.response = response

    async def call(
        self,
        action: str,
        params: dict[str, object] | None = None,
    ) -> dict[str, object]:
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class _StubProxyHttp:
    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:  # pragma: no cover
        return 200, {}, b""


class _StubTranscoder:
    async def transcode_compat_h264(
        self, src_path: Path, dst_path: Path
    ) -> None:  # pragma: no cover
        dst_path.write_bytes(src_path.read_bytes())

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        dst_path.write_bytes(b"".join(p.read_bytes() for p in source_paths))

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:  # pragma: no cover
        dst_path.write_bytes(b"\xff\xd8\xff\xd9")


class _StubNetSdk:
    async def send_setup_rpc(
        self, camera: CameraRecord, password: str, request_body: dict[str, object]
    ) -> dict[str, object]:  # pragma: no cover
        return {}


class _StubWebhookHttp:
    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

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
    ) -> tuple[int, str]:  # pragma: no cover
        return 200, "{}"


def _build_env(
    tmp_path: Path,
    *,
    now_utc: datetime,
    ipc_client: _StubIpcClient | None = None,
) -> tuple[
    httpx.ASGITransport,
    SqliteCameraRepository,
    SqliteRecordingRepository,
    SqliteEventRepository,
    AuthService,
    Path,
]:
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    settings_repo = SqliteSettingsRepository(db)

    master_key = b"K" * 32
    vault = AesGcmVault(master_key)
    storage_dir = tmp_path / "storage"
    rec_root = storage_dir / "recordings"
    rec_root.mkdir(parents=True)
    clock = _FixedClock(now_utc)
    auth_service = AuthService(
        auth_repo=auth_repo,
        event_repo=ev_repo,
        signer=SessionTokenSigner(master_key),
        clock=clock,
        allow_no_auth=False,
    )
    leases = ClipLeaseManager(tmp_path / "leases", clock=clock)

    transcoder = _StubTranscoder()
    container = WebAppContainer(
        auth_service=auth_service,
        provider_service=ProviderService(
            provider_repo=prov_repo,
            camera_repo=cam_repo,
            event_repo=ev_repo,
            vault=vault,
            registry=build_default_provider_registry(),
        ),
        camera_service=CameraService(cam_repo, ev_repo, vault),
        usb_guard=UsbStorageGuard(storage_dir, _StubInspector(storage_dir), ev_repo),
        stream_proxy=StreamProxyService(
            camera_repo=cam_repo,
            internal_password="pw",
            http_client=_StubProxyHttp(),
        ),
        vod_service=VodService(
            recording_repo=rec_repo,
            camera_repo=cam_repo,
            event_repo=ev_repo,
            recordings_root=rec_root,
            lease_manager=leases,
            compat_cache_dir=tmp_path / "compat",
            transcoder=transcoder,
            clock=clock,
        ),
        netsdk_client=NetSdkClient(cam_repo, ev_repo, vault, _StubNetSdk()),
        settings_service=SettingsService(
            settings_repo=settings_repo,
            event_repo=ev_repo,
            camera_repo=cam_repo,
            vault=vault,
            notifier=WebhookNotifier(_StubWebhookHttp()),
            transcoder=transcoder,
            snapshots_dir=tmp_path / "snaps",
            mediamtx_internal_password="pw",
            clock=clock,
        ),
        event_bus=EventBus(),
        ipc_client=ipc_client,
    )
    app = create_web_app(container)
    return httpx.ASGITransport(app=app), cam_repo, rec_repo, ev_repo, auth_service, rec_root


def _seed_clip(
    rec_repo: SqliteRecordingRepository,
    rec_root: Path,
    clip_id: str,
    cam_id: str,
    start_dt: datetime,
    dur_sec: int,
    *,
    size_bytes: int = 2048,
    is_locked: bool = False,
) -> Path:
    path = rec_root / cam_id / f"{clip_id}.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MP4DATA_" + clip_id.encode())
    rec_repo.upsert_clip(
        RecordingClip(
            id=clip_id,
            camera_id=cam_id,
            start_utc=start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            end_utc=(start_dt + timedelta(seconds=dur_sec)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            duration_sec=float(dur_sec),
            size_bytes=size_bytes,
            stream_type=1,
            codec="H265",
            width=800,
            height=448,
            has_audio=True,
            file_path=str(path),
            is_locked=is_locked,
            status=RecordingStatus.COMPLETE.value,
        )
    )
    return path


@pytest.mark.integration
async def test_recordings_index_50_clips_toronto_day_media_offset_and_tp_null(
    tmp_path: Path,
) -> None:
    """Proves zero 20-clip truncation, Toronto local-day bounds, media_offset_sec, and tp: null."""
    now_utc = datetime(2026, 12, 8, 6, 0, 0, tzinfo=UTC)
    transport, cam_repo, rec_repo, ev_repo, auth_svc, rec_root = _build_env(
        tmp_path, now_utc=now_utc
    )
    cam_repo.upsert(CameraRecord("cam_1", "50ft Road", "6233744713", 0, "admin", "v1:x"))
    auth_svc.bootstrap_admin("admin", "StrongPass123!")
    _, admin_cookie = auth_svc.authenticate_password("admin", "StrongPass123!")

    # Prior local day (Dec 6 18:55 Toronto = Dec 6 23:55Z) -> MUST NOT appear in Dec 7
    _seed_clip(
        rec_repo, rec_root, "prev_day", "cam_1", datetime(2026, 12, 6, 23, 55, 0, tzinfo=UTC), 300
    )

    # Seed 50 clips inside Dec 7 Toronto (starting 05:00Z = 00:00 Toronto)
    base = datetime(2026, 12, 7, 5, 0, 0, tzinfo=UTC)
    _seed_clip(rec_repo, rec_root, "c_00", "cam_1", base, 300)
    _seed_clip(rec_repo, rec_root, "c_01", "cam_1", base + timedelta(seconds=295), 300)
    for i in range(2, 50):
        _seed_clip(rec_repo, rec_root, f"c_{i:02d}", "cam_1", base + timedelta(minutes=i * 5), 300)

    # Late Dec 7 local clip (23:55 Toronto = Dec 8 04:55Z) -> MUST appear in Dec 7
    _seed_clip(
        rec_repo, rec_root, "late_dec7", "cam_1", datetime(2026, 12, 8, 4, 55, 0, tzinfo=UTC), 300
    )

    # First clip of Dec 8 Toronto (00:00 Toronto = Dec 8 05:00Z) -> MUST NOT appear in Dec 7
    _seed_clip(
        rec_repo, rec_root, "next_day", "cam_1", datetime(2026, 12, 8, 5, 0, 0, tzinfo=UTC), 300
    )

    ev_repo.append_event(
        "2026-12-07T09:10:00Z", "cam_1", CameraEventType.SCHEDULE_WINDOW_END.value, "window end"
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("nvr_session", admin_cookie)
        res = await client.get(
            "/api/recordings/index",
            params={"camera_id": "cam_1", "date": "2026-12-07", "tz": "America/Toronto"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["day_start_utc"] == "2026-12-07T05:00:00Z"
        assert body["day_end_utc"] == "2026-12-08T05:00:00Z"
        assert body["totals"]["clip_count"] == 51
        assert len(body["clips"]) == 51
        assert body["clips"][0]["id"] == "c_00"
        assert body["clips"][1]["media_offset_sec"] == 5.0
        assert all(c["tp"] is None for c in body["clips"])
        assert body["clips"][-1]["id"] == "late_dec7"
        assert any(
            g["reason"] == "schedule_window_end" and g["category"] == "expected"
            for g in body["gaps"]
        )

        paged = await client.get(
            "/api/recordings/index",
            params={
                "camera_id": "cam_1",
                "date": "2026-12-07",
                "tz": "America/Toronto",
                "page": 2,
                "page_size": 20,
            },
        )
        assert paged.status_code == 200
        assert paged.json()["totals"]["clip_count"] == 51
        assert len(paged.json()["clips"]) == 20

        days_all = await client.get(
            "/api/recordings/days",
            params={"month": "2026-12", "tz": "America/Toronto"},
        )
        assert days_all.status_code == 200
        assert days_all.json()["days_with_footage"] == ["2026-12-06", "2026-12-07", "2026-12-08"]

        days_filtered = await client.get(
            "/api/recordings/days",
            params={"month": "2026-12", "tz": "America/Toronto", "camera_ids": "cam_1"},
        )
        assert days_filtered.status_code == 200
        assert days_filtered.json()["days_with_footage"] == [
            "2026-12-06",
            "2026-12-07",
            "2026-12-08",
        ]


@pytest.mark.integration
async def test_recordings_coverage_20_cameras_and_ipc_variants(tmp_path: Path) -> None:
    """Verifies 20-camera single-batch coverage endpoint and all recorder IPC live-tail branches."""
    now_utc = datetime(2026, 12, 7, 15, 0, 0, tzinfo=UTC)
    ipc = _StubIpcClient(
        {
            "ok": True,
            "data": {
                "workers": {
                    "cam_0": {"mediamtx_recording": True},
                    "cam_1": {"mediamtx_recording": False},
                    "cam_bad": "not-a-dict",
                }
            },
        }
    )
    transport, cam_repo, rec_repo, _ev, auth_svc, rec_root = _build_env(
        tmp_path, now_utc=now_utc, ipc_client=ipc
    )
    auth_svc.bootstrap_admin("admin", "StrongPass123!")
    _, admin_cookie = auth_svc.authenticate_password("admin", "StrongPass123!")

    cam_ids = [f"cam_{i}" for i in range(20)]
    for cid in cam_ids:
        cam_repo.upsert(CameraRecord(cid, f"Cam {cid}", f"DEV{cid}", 0, "admin", "v1:x"))
    _seed_clip(
        rec_repo, rec_root, "k0", "cam_0", datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC), 300
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("nvr_session", admin_cookie)
        res = await client.get(
            "/api/recordings/coverage",
            params={"camera_ids": ",".join(cam_ids), "date": "2026-12-07", "tz": "America/Toronto"},
        )
        assert res.status_code == 200
        data = res.json()
        assert len(data["cameras"]) == 20
        assert data["cameras"]["cam_0"]["is_recording_now"] is True
        assert data["cameras"]["cam_0"]["recorded_sec"] == 300.0
        assert data["cameras"]["cam_1"]["is_recording_now"] is False

        degraded_replies: tuple[dict[str, object] | Exception, ...] = (
            OSError("ipc down"),
            {"ok": False},
            {"ok": True, "data": {"workers": "bad"}},
        )
        for bad_ipc in degraded_replies:
            ipc.response = bad_ipc
            res_deg = await client.get(
                "/api/recordings/coverage",
                params={"camera_ids": "cam_0", "date": "2026-12-07", "tz": "America/Toronto"},
            )
            assert res_deg.status_code == 200
            assert res_deg.json()["cameras"]["cam_0"]["is_recording_now"] is False

    t_no_ipc, cam2, _r2, _e2, auth2, _root2 = _build_env(
        tmp_path / "no_ipc", now_utc=now_utc, ipc_client=None
    )
    cam2.upsert(CameraRecord("cam_0", "Cam 0", "DEV0", 0, "admin", "v1:x"))
    auth2.bootstrap_admin("admin", "StrongPass123!")
    _, cookie2 = auth2.authenticate_password("admin", "StrongPass123!")
    async with httpx.AsyncClient(transport=t_no_ipc, base_url="http://test") as client2:
        client2.cookies.set("nvr_session", cookie2)
        res_none = await client2.get(
            "/api/recordings/coverage",
            params={"camera_ids": "cam_0", "date": "2026-12-07", "tz": "America/Toronto"},
        )
        assert res_none.status_code == 200
        assert res_none.json()["cameras"]["cam_0"]["is_recording_now"] is False


@pytest.mark.integration
async def test_recordings_range_lock_delete_rbac_and_legacy_routes_preserved(
    tmp_path: Path,
) -> None:
    """Verifies Guardrail G4 (Admin RBAC, dry_run, locked clip survival) and legacy endpoints."""
    now_utc = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    transport, cam_repo, rec_repo, _ev, auth_svc, rec_root = _build_env(
        tmp_path, now_utc=now_utc
    )
    cam_repo.upsert(CameraRecord("cam_1", "50ft Road", "6233744713", 0, "admin", "v1:x"))
    admin_user = auth_svc.bootstrap_admin("admin", "StrongPass123!")
    admin_principal = AuthPrincipal(
        user_id=admin_user.id, username="admin", role=UserRole.ADMIN, auth_method="cookie"
    )
    auth_svc.create_user(admin_principal, "viewer", "ViewerPass123!", UserRole.VIEWER)
    _, admin_cookie = auth_svc.authenticate_password("admin", "StrongPass123!")
    _, viewer_cookie = auth_svc.authenticate_password("viewer", "ViewerPass123!")

    p1 = _seed_clip(
        rec_repo, rec_root, "clip_unlocked", "cam_1",
        datetime(2026, 12, 7, 8, 0, 0, tzinfo=UTC), 300,
    )
    p2 = _seed_clip(
        rec_repo, rec_root, "clip_locked", "cam_1",
        datetime(2026, 12, 7, 8, 5, 0, tzinfo=UTC), 300, is_locked=True,
    )

    range_payload = {
        "camera_id": "cam_1",
        "start_utc": "2026-12-07T08:00:00Z",
        "end_utc": "2026-12-07T08:10:00Z",
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as v_client:
        v_client.cookies.set("nvr_session", viewer_cookie)
        r_lock_v = await v_client.post(
            "/api/recordings/range/lock",
            json={**range_payload, "locked": True},
        )
        assert r_lock_v.status_code == 403
        r_del_v = await v_client.post(
            "/api/recordings/range/delete",
            json={**range_payload, "dry_run": True},
        )
        assert r_del_v.status_code == 403

        r_zip = await v_client.get(
            "/api/recordings/download-zip",
            params={"ids": "clip_unlocked,clip_locked"},
        )
        assert r_zip.status_code == 200
        assert r_zip.headers["content-type"] == "application/zip"

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as a_client:
        a_client.cookies.set("nvr_session", admin_cookie)
        r_lock = await a_client.post(
            "/api/recordings/range/lock",
            json={
                "camera_id": "cam_1",
                "start_utc": "2026-12-07T08:05:00Z",
                "end_utc": "2026-12-07T08:10:00Z",
                "locked": True,
            },
        )
        assert r_lock.status_code == 200
        assert r_lock.json()["clip_ids"] == ["clip_locked"]

        r_preview = await a_client.post(
            "/api/recordings/range/delete",
            json={**range_payload, "dry_run": True},
        )
        assert r_preview.status_code == 200
        prev = r_preview.json()
        assert prev["deletable_count"] == 1
        assert prev["skipped_locked_count"] == 1
        assert prev["deleted_count"] == 0
        assert p1.is_file() and p2.is_file()

        r_exec = await a_client.post(
            "/api/recordings/range/delete",
            json={**range_payload, "dry_run": False},
        )
        assert r_exec.status_code == 200
        assert r_exec.json()["deleted_count"] == 1
        assert r_exec.json()["skipped_locked_count"] == 1
        assert not p1.is_file()
        assert p2.is_file()

        r_legacy = await a_client.get("/api/recordings", params=range_payload)
        assert r_legacy.status_code == 200
        assert [c["id"] for c in r_legacy.json()] == ["clip_locked"]

        r_stream = await a_client.get(
            "/api/recordings/clip_locked/stream",
            headers={"Range": "bytes=0-7"},
        )
        assert r_stream.status_code == 206
        assert r_stream.content == b"MP4DATA_"


@pytest.mark.integration
async def test_recordings_sprite_endpoint_and_index_tp_hydration(tmp_path: Path) -> None:
    """Verifies GET /api/recordings/{id}/sprite.jpg headers/404s and /index tp hydration."""
    now_utc = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    transport, cam_repo, rec_repo, _ev, auth_svc, rec_root = _build_env(
        tmp_path, now_utc=now_utc
    )
    cam_repo.upsert(CameraRecord("cam_1", "50ft Road", "6233744713", 0, "admin", "v1:x"))
    auth_svc.bootstrap_admin("admin", "StrongPass!1")
    _, viewer_cookie = auth_svc.authenticate_password("admin", "StrongPass!1")

    cam_dir = rec_root / "cam_cam_1"
    cam_dir.mkdir(parents=True)
    mp4_path = cam_dir / "clip_sp.mp4"
    mp4_path.write_bytes(b"MP4")
    sprite_path = cam_dir / "clip_sp.mp4.sprite.jpg"
    sprite_path.write_bytes(b"\xff\xd8\xff\xe0TESTJPG")

    rec_repo.upsert_clip(
        RecordingClip(
            id="clip_sp",
            camera_id="cam_1",
            start_utc="2026-12-07T08:00:00Z",
            end_utc="2026-12-07T08:03:00Z",
            duration_sec=180.0,
            size_bytes=3,
            stream_type=1,
            codec="H265",
            width=800,
            height=448,
            has_audio=True,
            file_path=str(mp4_path),
            is_locked=False,
            status="complete",
            sprite_rel_path="cam_cam_1/clip_sp.mp4.sprite.jpg",
            sprite_meta_json='{"interval_ms":15000,"cols":6,"count":12,"w":160,"h":90}',
        )
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("nvr_session", viewer_cookie)

        r_idx = await client.get(
            "/api/recordings/index",
            params={"camera_id": "cam_1", "date": "2026-12-07", "tz": "America/Toronto"},
        )
        assert r_idx.status_code == 200
        tp = r_idx.json()["clips"][0]["tp"]
        assert tp == {
            "url": "/api/recordings/clip_sp/sprite.jpg",
            "interval_ms": 15000,
            "cols": 6,
            "count": 12,
            "w": 160,
            "h": 90,
        }

        r_sprite = await client.get("/api/recordings/clip_sp/sprite.jpg")
        assert r_sprite.status_code == 200
        assert r_sprite.headers["content-type"] == "image/jpeg"
        assert r_sprite.headers["cache-control"] == "private, max-age=86400"
        assert r_sprite.content == b"\xff\xd8\xff\xe0TESTJPG"

        r_missing = await client.get("/api/recordings/missing_clip/sprite.jpg")
        assert r_missing.status_code == 404
