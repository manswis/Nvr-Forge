"""Exhaustive unit tests for NetSdkClient, SettingsService, and bounded SSE EventBus."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.settings_repo import SqliteSettingsRepository
from app.domain.enums import CameraDriver, LockQuotaPolicy, UserRole, WebhookKind
from app.domain.errors import (
    AuthorizationError,
    MediaServerError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.models import AuthPrincipal, CameraRecord
from app.schemas.system import SseEventEnvelope
from app.services.event_bus import EventBus, format_sse_frame
from app.services.kp2p.netsdk_client import (
    Kp2pNetSdkTransport,
    NetSdkClient,
    detect_destructive_nodes,
)
from app.services.settings_service import GlobalSettingsUpdate, SettingsService
from app.services.vault import AesGcmVault
from app.services.webhook_notifier import WebhookNotifier


class _StubNetSdkTransport:
    def __init__(self, reply: dict[str, object]) -> None:
        self.reply = reply
        self.sent: list[dict[str, object]] = []

    async def send_setup_rpc(
        self,
        camera: CameraRecord,
        password: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:
        self.sent.append(request_body)
        return self.reply


class _StubHttp:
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


class _StubTranscoder:
    async def transcode_compat_h264(
        self, src_path: Path, dst_path: Path
    ) -> None:  # pragma: no cover
        raise NotImplementedError

    async def concat_clips(
        self, source_paths: list[Path], dst_path: Path
    ) -> None:  # pragma: no cover
        raise NotImplementedError

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        assert rtsp_url.startswith("rtsp://nvr_internal:")
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"\xff\xd8\xff\xd9")


@pytest.mark.unit
async def test_netsdk_client_capabilities_settings_destructive_guard_and_raw_rpc(
    tmp_path: Path,
) -> None:
    """Covers CapabilitySet caching, -70 tolerance, destructive confirmation, and raw RPC gate."""
    assert detect_destructive_nodes({"IPCam": {"TfcardManager": [{"Format": True}]}}) == ["Format"]
    assert detect_destructive_nodes({"IPCam": {"VideoManager": {"flip": True}}}) == []

    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"N" * AppConstants.VAULT_KEY_BYTES)
    cam_repo.upsert(CameraRecord("1", "Cam 1", "6233744713", 0, "admin", vault.encrypt("pw1")))
    cam_repo.upsert(
        CameraRecord(
            "2",
            "RTSP",
            "rtsp:1234",
            0,
            "admin",
            vault.encrypt("pw2"),
            driver=CameraDriver.RTSP.value,
        )
    )

    transport = _StubNetSdkTransport({"CapabilitySet": {"ptz": True}})
    client = NetSdkClient(cam_repo, ev_repo, vault, transport=transport)
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # Missing camera & unsupported RTSP driver
    with pytest.raises(ResourceNotFoundError):
        await client.probe_capabilities("missing")
    with pytest.raises(ValidationError, match="unsupported for driver"):
        await client.probe_capabilities("2")

    # Probe capabilities caches JSON on camera row
    caps = await client.probe_capabilities("1")
    assert caps["supported"] is True
    stored = cam_repo.get_by_id("1")
    assert stored is not None and stored.capabilities_json is not None

    # Firmware -70 tolerated cleanly without throwing (force_refresh bypasses DB cache)
    transport.reply = {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
    assert (await client.probe_capabilities("1", force_refresh=True))["supported"] is False
    assert (await client.get_settings("1", {"PTZ": {}}))["result_code"] == -70
    with pytest.raises(ValidationError):
        await client.get_settings("1", {})

    # Patch settings RBAC, validation, destructive guard, and audit log
    transport.reply = {"IPCam": {"VideoManager": {"flip": True}}}
    with pytest.raises(AuthorizationError):
        await client.patch_settings(viewer, "1", {"VideoManager": {}})
    with pytest.raises(ValidationError):
        await client.patch_settings(admin, "1", {})
    with pytest.raises(ValidationError, match="confirm_destructive"):
        await client.patch_settings(admin, "1", {"SystemOperation": {"Reboot": True}})
    patched = await client.patch_settings(
        admin, "1", {"SystemOperation": {"Reboot": True}}, confirm_destructive=True
    )
    assert patched["supported"] is True

    # Raw RPC hard gate, destructive guard, and audit log
    with pytest.raises(AuthorizationError):
        await client.execute_raw_rpc(viewer, "1", {"IPCam": {}}, raw_rpc_enabled=True)
    with pytest.raises(AuthorizationError, match="disabled"):
        await client.execute_raw_rpc(admin, "1", {"IPCam": {}}, raw_rpc_enabled=False)
    with pytest.raises(ValidationError):
        await client.execute_raw_rpc(admin, "1", {}, raw_rpc_enabled=True)
    with pytest.raises(ValidationError, match="confirm_destructive"):
        await client.execute_raw_rpc(
            admin, "1", {"IPCam": {"Format": True}}, raw_rpc_enabled=True
        )
    raw_ok = await client.execute_raw_rpc(
        admin,
        "1",
        {"Method": "set", "IPCam": {"Format": True}},
        raw_rpc_enabled=True,
        confirm_destructive=True,
    )
    assert raw_ok["supported"] is True
    assert len(ev_repo.list_audit()) == 2


@pytest.mark.unit
async def test_settings_service_and_sse_event_bus(tmp_path: Path) -> None:
    """Covers SettingsService persistence, webhook masking/testing, snapshots, and EventBus."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    s_repo = SqliteSettingsRepository(db)
    ev_repo = SqliteEventRepository(db)
    cam_repo = SqliteCameraRepository(db)
    vault = AesGcmVault(b"S" * AppConstants.VAULT_KEY_BYTES)
    cam_repo.upsert(CameraRecord("1", "Cam 1", "6233744713", 0, "admin", vault.encrypt("pw1")))
    ev_repo.append_event("2026-12-05T00:00:00Z", "1", "online", "connected")

    svc = SettingsService(
        s_repo,
        ev_repo,
        cam_repo,
        vault,
        WebhookNotifier(http_client=_StubHttp()),
        _StubTranscoder(),
        tmp_path / "snaps",
        "mtx-secret",
    )
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # Defaults + corrupt JSON fallback
    assert svc.get_settings().segment_sec == AppConstants.DEFAULT_SEGMENT_SEC
    s_repo.set_setting(AppConstants.SETTINGS_KEY_GLOBAL, "{bad-json", "2026-12-05T00:00:00Z")
    assert svc.get_settings().segment_sec == AppConstants.DEFAULT_SEGMENT_SEC
    s_repo.set_setting(AppConstants.SETTINGS_KEY_GLOBAL, "[]", "2026-12-05T00:00:00Z")
    assert svc.get_settings().segment_sec == AppConstants.DEFAULT_SEGMENT_SEC

    # RBAC & validation errors
    with pytest.raises(AuthorizationError):
        svc.update_settings(viewer, GlobalSettingsUpdate(retention_days=14))
    with pytest.raises(AuthorizationError):
        await svc.test_webhook(viewer)
    with pytest.raises(AuthorizationError):
        svc.list_audit_log(viewer)
    with pytest.raises(ValidationError):
        await svc.test_webhook(admin)
    for bad in (
        GlobalSettingsUpdate(retention_days=0),
        GlobalSettingsUpdate(max_storage_gb=-1.0),
        GlobalSettingsUpdate(min_free_disk_gb=-1.0),
        GlobalSettingsUpdate(segment_sec=5),
    ):
        with pytest.raises(ValidationError):
            svc.update_settings(admin, bad)

    # Update global settings + encrypted webhook + test delivery + kind change + clear
    snap = svc.update_settings(
        admin,
        GlobalSettingsUpdate(
            segment_sec=600,
            retention_days=14,
            max_storage_gb=250.0,
            min_free_disk_gb=15.0,
            lock_quota_policy=LockQuotaPolicy.UNPIN_OLDEST,
            timezone="America/Toronto",
            enable_raw_rpc=True,
            webhook_kind=WebhookKind.NTFY,
            webhook_url="https://ntfy.sh/secret-topic",
        ),
    )
    assert snap.segment_sec == 600 and snap.enable_raw_rpc is True
    assert snap.webhook_url_masked == AppConstants.VAULT_MASKED_DISPLAY
    assert await svc.test_webhook(admin) is True

    snap2 = svc.update_settings(admin, GlobalSettingsUpdate(webhook_kind=WebhookKind.DISCORD))
    assert snap2.webhook_kind == WebhookKind.DISCORD.value
    snap3 = svc.update_settings(admin, GlobalSettingsUpdate(clear_webhook=True))
    assert snap3.webhook_url_masked == "" and snap3.webhook_kind is None
    snap4 = svc.update_settings(admin, GlobalSettingsUpdate(timezone="UTC"))
    assert snap4.timezone == "UTC"

    assert len(svc.list_audit_log(admin)) >= 4
    assert len(svc.list_events(camera_id="1")) == 1

    # Snapshot capture
    with pytest.raises(ResourceNotFoundError):
        await svc.capture_snapshot("missing")
    jpg = await svc.capture_snapshot("1")
    assert jpg.is_file() and jpg.read_bytes().startswith(b"\xff\xd8")

    # EventBus bounded backpressure + SSE wire format
    with pytest.raises(ValidationError):
        EventBus(max_queue_size=0)
    bus = EventBus(max_queue_size=2)
    q = bus.subscribe()
    assert bus.subscriber_count == 1
    for i in range(3):
        bus.publish(
            SseEventEnvelope(event="camera_state", ts_utc="2026-12-05T00:00:00Z", data={"seq": i})
        )
    # Oldest (seq=0) evicted when queue reached capacity=2
    first = q.get_nowait()
    assert first.data == {"seq": 1}
    frame = format_sse_frame(first)
    assert frame.startswith("event: camera_state\ndata: ") and frame.endswith("\n\n")
    bus.unsubscribe(q)
    assert bus.subscriber_count == 0


@pytest.mark.unit
async def test_kp2p_netsdk_transport_prefers_serialized_run_rpc() -> None:
    """Kp2pNetSdkTransport routes through RecorderManager run_rpc and falls back to setup_rpc."""

    class _Ipc:
        def __init__(self, responses: dict[str, dict[str, object] | Exception]) -> None:
            self._responses = responses

        async def call(
            self, action: str, params: dict[str, object] | None = None
        ) -> dict[str, object]:
            res = self._responses[action]
            if isinstance(res, Exception):
                raise res
            return res

    # 1. run_rpc ok
    t_ok = Kp2pNetSdkTransport(
        ipc_client=_Ipc({"run_rpc": {"ok": True, "data": {"status": "ok", "reply": {"k": 1}}}})
    )
    assert await t_ok._try_inband_rpc("c1", {"Method": "get"}) == {"k": 1}

    # 2. run_rpc busy raises MediaServerError (never falls through to competing socket!)
    t_busy = Kp2pNetSdkTransport(
        ipc_client=_Ipc({"run_rpc": {"ok": True, "data": {"status": "busy", "reason": "slot"}}})
    )
    with pytest.raises(MediaServerError, match="Recorder RPC busy"):
        await t_busy._try_inband_rpc("c1", {"Method": "get"})

    # 3. run_rpc IPC error falls back cleanly to legacy setup_rpc
    t_fb = Kp2pNetSdkTransport(
        ipc_client=_Ipc(
            {
                "run_rpc": OSError("unknown action"),
                "setup_rpc": {"ok": True, "data": {"in_band": True, "reply": {"ok": 2}}},
            }
        )
    )
    assert await t_fb._try_inband_rpc("c1", {"Method": "get"}) == {"ok": 2}
