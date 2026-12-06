"""End-to-end async FastAPI integration tests for Phase 2 Batch 2 routes & RBAC."""

from __future__ import annotations

import asyncio
import io
import zipfile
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
from app.domain.enums import RecordingStatus
from app.domain.errors import MediaServerError
from app.domain.models import CameraRecord, DiskUsageStats, MountEntry, RecordingClip
from app.schemas.system import SseEventEnvelope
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


class _Inspector:
    def __init__(self, storage_dir: Path) -> None:
        self._dir = storage_dir

    def read_mounts(self) -> list[MountEntry]:
        return [MountEntry("/dev/sdb1", str(self._dir.resolve()), "ext4", ("rw",))]

    def stat_device_id(self, path: Path) -> int:
        return 2 if path == self._dir else 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        return DiskUsageStats(10**11, 10**10, 9 * 10**10)


class _StubProxyHttp:
    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:
        if url.endswith("/whep"):
            return (
                201,
                {"content-type": "application/sdp", "location": "/cam_1_live/whep/s-123"},
                b"v=0\r\n",
            )
        if "/whep/" in url:
            return 204, {}, b""
        return 200, {"content-type": "application/vnd.apple.mpegurl"}, b"#EXTM3U\n"


class _StubTranscoder:
    def __init__(self) -> None:
        self.fail_concat = False

    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"H264:" + src_path.read_bytes())

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        if self.fail_concat:
            raise MediaServerError("concat boom")
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"".join(p.read_bytes() for p in source_paths))

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"\xff\xd8\xff\xd9")


class _StubNetSdk:
    async def send_setup_rpc(
        self, camera: CameraRecord, password: str, request_body: dict[str, object]
    ) -> dict[str, object]:
        return {"ok": True, "method": request_body.get("Method")}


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
    ) -> tuple[int, str]:
        return 200, "ok"


@pytest.mark.integration
async def test_phase2_batch2_streams_vod_rpc_settings_and_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end test of WHEP/HLS proxy, Range 206, compat, ZIP, concat, RPC, settings & SSE."""
    monkeypatch.setattr(AppConstants, "SSE_HEARTBEAT_SEC", 0.02)
    root_dir = tmp_path / "root"
    root_dir.mkdir()
    storage_dir = tmp_path / "storage"
    rec_root = storage_dir / "recordings"
    cam_dir = rec_root / "cam_1"
    cam_dir.mkdir(parents=True)
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).write_text("ok\n", encoding="utf-8")

    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    settings_repo = SqliteSettingsRepository(db)

    master_key = b"B" * AppConstants.VAULT_KEY_BYTES
    vault = AesGcmVault(master_key)
    cam_repo.upsert(CameraRecord("1", "50ft Road", "6233744713", 0, "admin", vault.encrypt("pw1")))
    ev_repo.append_event("2026-12-05T10:00:00Z", "1", "online", "booted")

    f1 = cam_dir / "clip1.mp4"
    f2 = cam_dir / "clip2.mp4"
    f1.write_bytes(b"0123456789ABCDEF")
    f2.write_bytes(b"GHIJKLMNOPQRSTUV")
    rec_repo.upsert_clip(
        RecordingClip(
            "c1", "1", "2026-12-05T10:00:00Z", "2026-12-05T10:05:00Z",
            300.0, 16, 1, "H265", 800, 448, True, str(f1), False, RecordingStatus.COMPLETE.value,
        )
    )
    rec_repo.upsert_clip(
        RecordingClip(
            "c2", "1", "2026-12-05T10:05:00Z", "2026-12-05T10:10:00Z",
            300.0, 16, 1, "H265", 800, 448, True, str(f2), False, RecordingStatus.COMPLETE.value,
        )
    )

    transcoder = _StubTranscoder()
    event_bus = EventBus()
    container = WebAppContainer(
        auth_service=AuthService(auth_repo, ev_repo, SessionTokenSigner(master_key)),
        provider_service=ProviderService(
            build_default_provider_registry(), prov_repo, cam_repo, ev_repo, vault
        ),
        camera_service=CameraService(cam_repo, ev_repo, vault),
        usb_guard=UsbStorageGuard(storage_dir, _Inspector(storage_dir), ev_repo, root_path=root_dir),
        stream_proxy=StreamProxyService(cam_repo, "mtx-pw", http_client=_StubProxyHttp()),
        vod_service=VodService(
            rec_repo,
            cam_repo,
            ev_repo,
            rec_root,
            ClipLeaseManager(tmp_path / "leases"),
            compat_cache_dir=tmp_path / "compat",
            transcoder=transcoder,
        ),
        netsdk_client=NetSdkClient(cam_repo, ev_repo, vault, transport=_StubNetSdk()),
        settings_service=SettingsService(
            settings_repo,
            ev_repo,
            cam_repo,
            vault,
            WebhookNotifier(http_client=_StubWebhookHttp()),
            transcoder,
            tmp_path / "snaps",
            "mtx-pw",
        ),
        event_bus=event_bus,
    )
    app = create_web_app(container)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Unauthenticated stream access blocked (401)
        assert (await client.post("/stream/1_live/whep", content=b"sdp")).status_code == 401
        assert (await client.get("/stream/1/hls/index.m3u8")).status_code == 401

        # Bootstrap admin
        assert (
            await client.post(
                "/api/auth/setup",
                json={"username": "admin", "password": "AdminPassword123"},
            )
        ).status_code == 201

        # 1. Authenticated WHEP (Location rewrite, PATCH, DELETE) & HLS proxy
        whep = await client.post("/stream/1_live/whep", content=b"v=0\r\n")
        assert whep.status_code == 201
        assert whep.headers["location"] == "/stream/1_live/whep/s-123"
        assert (await client.patch("/stream/1_live/whep/s-123", content=b"ice")).status_code == 204
        assert (await client.delete("/stream/1_live/whep/s-123")).status_code == 204
        hls = await client.get("/stream/1/hls/index.m3u8")
        assert hls.status_code == 200 and b"#EXTM3U" in hls.content

        # 2. VOD listing, 200 full stream, 206 Partial Content, 416 bad Range, ?compat=h264
        listed = await client.get(
            "/api/recordings",
            params={
                "camera_id": "1",
                "start_utc": "2026-12-05T00:00:00Z",
                "end_utc": "2026-12-05T23:59:59Z",
            },
        )
        assert listed.status_code == 200 and len(listed.json()) == 2
        assert "file_path" not in listed.text

        full = await client.get("/api/recordings/c1/stream")
        assert full.status_code == 200 and full.content == b"0123456789ABCDEF"

        partial = await client.get("/api/recordings/c1/stream", headers={"Range": "bytes=4-9"})
        assert partial.status_code == 206
        assert partial.headers["content-range"] == "bytes 4-9/16"
        assert partial.content == b"456789"

        bad_range = await client.get("/api/recordings/c1/stream", headers={"Range": "bytes=99-120"})
        assert bad_range.status_code == 416

        compat = await client.get("/api/recordings/c1/stream", params={"compat": "h264"})
        assert compat.status_code == 200 and compat.content.startswith(b"H264:")

        # 3. Streaming ZIP & lossless range concat (plus error cleanup)
        z_resp = await client.get("/api/recordings/download-zip", params={"ids": "c1,c2"})
        assert z_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(z_resp.content), "r") as zf:
            assert zf.testzip() is None and len(zf.namelist()) == 2

        concat = await client.get(
            "/api/recordings/export-range",
            params={
                "camera_id": "1",
                "start_utc": "2026-12-05T10:00:00Z",
                "end_utc": "2026-12-05T10:10:00Z",
            },
        )
        assert concat.status_code == 200 and concat.content == b"0123456789ABCDEFGHIJKLMNOPQRSTUV"

        transcoder.fail_concat = True
        assert (
            await client.get(
                "/api/recordings/export-range",
                params={
                    "camera_id": "1",
                    "start_utc": "2026-12-05T10:00:00Z",
                    "end_utc": "2026-12-05T10:10:00Z",
                },
            )
        ).status_code == 502
        transcoder.fail_concat = False

        # 4. Clip lock -> 409 on delete -> unlock -> 204 delete
        lock_r = await client.post("/api/recordings/c2/lock", json={"locked": True})
        assert lock_r.status_code == 200
        assert (await client.delete("/api/recordings/c2")).status_code == 409
        unlock_r = await client.post("/api/recordings/c2/lock", json={"locked": False})
        assert unlock_r.status_code == 200
        assert (await client.delete("/api/recordings/c2")).status_code == 204

        # 5. Camera snapshot + IPCam capabilities/settings/raw-rpc
        snap = await client.get("/api/cameras/1/snapshot")
        assert snap.status_code == 200 and snap.content.startswith(b"\xff\xd8")
        assert (await client.get("/api/cameras/1/capabilities")).status_code == 200
        assert (await client.get("/api/cameras/1/settings")).status_code == 200
        assert (
            await client.patch(
                "/api/cameras/1/settings",
                json={"ipcam": {"SystemOperation": {"Reboot": True}}, "confirm_destructive": False},
            )
        ).status_code == 422
        assert (
            await client.patch(
                "/api/cameras/1/settings",
                json={"ipcam": {"SystemOperation": {"Reboot": True}}, "confirm_destructive": True},
            )
        ).status_code == 200
        # Raw RPC disabled by default -> 403
        assert (
            await client.post("/api/cameras/1/raw-rpc", json={"body": {"IPCam": {}}})
        ).status_code == 403

        # 6. Settings + encrypted webhook test + enable raw-rpc + audit log
        assert (await client.get("/api/settings")).status_code == 200
        upd = await client.patch(
            "/api/settings",
            json={
                "segment_sec": 600,
                "enable_raw_rpc": True,
                "webhook_kind": "ntfy",
                "webhook_url": "https://ntfy.sh/my-secret-nvr",
            },
        )
        assert upd.status_code == 200 and "my-secret-nvr" not in upd.text
        assert (await client.post("/api/settings/webhook/test")).json() == {"delivered": True}
        assert (
            await client.post("/api/cameras/1/raw-rpc", json={"body": {"IPCam": {}}})
        ).status_code == 200
        assert len((await client.get("/api/audit-log")).json()) >= 4

        # 7. Events history & SSE stream (heartbeat keepalive + real published event)
        assert len((await client.get("/api/events")).json()) >= 1

        async def _publish_soon() -> None:
            await asyncio.sleep(0.05)
            event_bus.publish(
                SseEventEnvelope(
                    event="recording_closed",
                    ts_utc="2026-12-05T10:10:00Z",
                    data={"clip_id": "c1"},
                )
            )

        pub_task = asyncio.create_task(_publish_soon())
        sse_resp = await client.get("/api/events/stream", params={"max_events": 1})
        await pub_task
        assert sse_resp.status_code == 200
        assert ": connected" in sse_resp.text
        assert ": keepalive" in sse_resp.text
        assert "event: recording_closed" in sse_resp.text
        assert event_bus.subscriber_count == 0
