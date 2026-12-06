"""Exhaustive unit tests for ProviderService and CameraService application layers."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    RecordingMode,
    StreamProfile,
    UserRole,
)
from app.domain.errors import (
    AuthorizationError,
    ConflictError,
    MediaServerError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.models import (
    AuthPrincipal,
    DiscoveredCamera,
    ProviderAccountRecord,
    ProviderDescriptor,
)
from app.domain.schedule import ScheduleInterval
from app.schemas.cameras import CameraResponse
from app.services.camera_service import CameraCreateParams, CameraService, CameraUpdateParams
from app.services.mediamtx_manager import MediaMtxControlClient
from app.services.provider_service import ProviderService
from app.services.providers.registry import CameraProviderRegistry
from app.services.providers.rtsp_provider import RtspProviderPlugin
from app.services.providers.truecloud_provider import _TRUECLOUD_DESCRIPTOR
from app.services.vault import AesGcmVault


class _FakeTrueCloudPlugin:
    def __init__(self, cams: list[DiscoveredCamera]) -> None:
        self._cams = cams

    @property
    def descriptor(self) -> ProviderDescriptor:
        return _TRUECLOUD_DESCRIPTOR

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:
        acc = inputs.get("account", "").strip()
        pw = inputs.get("password", "")
        if not acc or not pw:
            raise ValidationError("account and password required")
        return {"account": acc, "password": pw}

    async def discover_cameras(self, inputs: dict[str, str]) -> list[DiscoveredCamera]:
        self.validate_inputs(inputs)
        return list(self._cams)


class _StubHttp:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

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
        if self.fail:
            return 500, "mtx down"
        return 200, "{}"


class _StubIpc:
    def __init__(self, response: dict[str, object] | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object] | None]] = []

    async def call(
        self, action: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        self.calls.append((action, params))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.unit
async def test_provider_service_discovery_import_resync_and_rbac(tmp_path: Path) -> None:
    """Covers catalog, transient discover, opt-in vaulted save, re-sync, and RBAC errors."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"V" * AppConstants.VAULT_KEY_BYTES)
    http = _StubHttp()
    mtx = MediaMtxControlClient("secret", http_client=http)

    fake_cams = [
        DiscoveredCamera(
            "JAS5D86233744713", "6233744713", "50ft Road", "admin", "pw1", 1, "4g", 1, False
        ),
        DiscoveredCamera(
            "JAS5D86116915405", "6116915405", "30ft Road", "admin", "pw2", 1, "4g", 0, False
        ),
    ]
    registry = CameraProviderRegistry()
    registry.register(_FakeTrueCloudPlugin(fake_cams))
    registry.register(RtspProviderPlugin())
    svc = ProviderService(registry, prov_repo, cam_repo, ev_repo, vault, mediamtx=mtx)

    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    assert [d.provider_id for d in svc.list_catalog()] == ["truecloud", "local_rtsp"]
    discovered = await svc.discover("truecloud", {"account": "+9199", "password": "secret"})
    assert len(discovered) == 2 and svc.list_accounts() == []

    # Viewer forbidden on import/resync/delete
    with pytest.raises(AuthorizationError):
        await svc.import_from_provider(viewer, "truecloud", {"account": "+9199", "password": "pw"})
    with pytest.raises(AuthorizationError):
        await svc.resync_account(viewer, "acc1")
    with pytest.raises(AuthorizationError):
        svc.delete_account(viewer, "acc1")

    # Local RTSP does not support save_credentials=True
    with pytest.raises(ValidationError, match="does not support saving"):
        await svc.import_from_provider(
            admin,
            "local_rtsp",
            {"name": "Gate", "main_rtsp_url": "rtsp://u:p@192.168.1.5:554/s1"},
            save_credentials=True,
        )

    # Import Local RTSP (credentials_enc stays None, LAN defaults to MAIN_HD)
    rtsp_acc, rtsp_cams = await svc.import_from_provider(
        admin,
        "local_rtsp",
        {
            "name": "Gate",
            "main_rtsp_url": "rtsp://u:p@192.168.1.5:554/s1",
            "sub_rtsp_url": "rtsp://u:p@192.168.1.5:554/s2",
        },
    )
    assert rtsp_acc.credentials_enc is None and len(rtsp_cams) == 1
    assert rtsp_cams[0].default_stream == int(StreamProfile.MAIN_HD)
    with pytest.raises(ValidationError, match="does not support re-sync"):
        await svc.resync_account(admin, rtsp_acc.id)

    # Import TrueCloud with selected_device_ids + save_credentials=False (default)
    acc_nosave, cams_one = await svc.import_from_provider(
        admin,
        "truecloud",
        {"account": "+9199", "password": "pw"},
        selected_device_ids=["6233744713"],
        save_credentials=False,
    )
    assert acc_nosave.credentials_enc is None and len(cams_one) == 1
    first_id = cams_one[0].id
    with pytest.raises(ValidationError, match="no saved credentials"):
        await svc.resync_account(admin, acc_nosave.id)

    # Re-sync with one-time inputs preserves existing camera ID and adds Cam 2
    http.fail = True  # Verify MediaServerError tolerance during hot-sync
    _, resynced = await svc.resync_account(
        admin, acc_nosave.id, one_time_inputs={"account": "+9199", "password": "pw"}
    )
    http.fail = False
    assert len(resynced) == 2
    assert any(c.id == first_id for c in resynced)

    # Import TrueCloud with save_credentials=True -> 1-click resync works without one-time inputs
    acc_saved, _ = await svc.import_from_provider(
        admin,
        "truecloud",
        {"account": "+9199", "password": "pw"},
        save_credentials=True,
    )
    assert acc_saved.credentials_enc is not None
    _, resynced_saved = await svc.resync_account(admin, acc_saved.id)
    assert len(resynced_saved) == 2

    # Corrupt stored credentials JSON raises ValidationError
    prov_repo.upsert(
        ProviderAccountRecord(
            id="corrupt_acc",
            provider_type="truecloud",
            display_name="Bad",
            account_label="x",
            credentials_enc=vault.encrypt("[]"),
            created_at="2026-12-05T00:00:00Z",
        )
    )
    with pytest.raises(ValidationError, match="malformed"):
        await svc.resync_account(admin, "corrupt_acc")

    with pytest.raises(ResourceNotFoundError):
        await svc.resync_account(admin, "missing")
    with pytest.raises(ResourceNotFoundError):
        svc.delete_account(admin, "missing")

    # Also test _sync_mediamtx_best_effort branches (disabled camera + RTSP without passed pull_url)
    await svc._sync_mediamtx_best_effort(rtsp_cams[0], None)
    disabled_cam = cam_repo.get_by_id(rtsp_cams[0].id)
    assert disabled_cam is not None
    cam_repo.upsert(replace(disabled_cam, enabled=False))
    disabled_saved = cam_repo.get_by_id(rtsp_cams[0].id)
    assert disabled_saved is not None
    await svc._sync_mediamtx_best_effort(disabled_saved, None)
    no_cfg = replace(rtsp_cams[0], source_config_enc=None)
    await svc._sync_mediamtx_best_effort(no_cfg, None)

    svc.delete_account(admin, acc_saved.id)
    assert len(svc.list_accounts()) == 3  # rtsp_acc, acc_nosave, corrupt_acc


@pytest.mark.unit
async def test_camera_service_crud_validation_masking_and_ipc_controls(tmp_path: Path) -> None:
    """Covers CameraService CRUD, RTSP masking, validation guards, MediaMTX sync, and UDS IPC."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"C" * AppConstants.VAULT_KEY_BYTES)
    http = _StubHttp()
    mtx = MediaMtxControlClient("secret", http_client=http)
    ipc = _StubIpc({"ok": True, "data": {"status": "applied"}})
    svc = CameraService(cam_repo, ev_repo, vault, mediamtx=mtx, ipc_client=ipc)

    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # Viewer RBAC rejections
    with pytest.raises(AuthorizationError):
        await svc.create_camera(viewer, CameraCreateParams(name="Cam", device_id="123"))
    with pytest.raises(AuthorizationError):
        await svc.update_camera(viewer, "id", CameraUpdateParams(name="X"))
    with pytest.raises(AuthorizationError):
        await svc.delete_camera(viewer, "id")
    with pytest.raises(AuthorizationError):
        await svc.pause_for_app(viewer, "id", 10)
    with pytest.raises(AuthorizationError):
        await svc.resume_camera(viewer, "id")
    with pytest.raises(AuthorizationError):
        await svc.switch_stream(viewer, "id", StreamProfile.MAIN_HD)

    # Validation edge cases on create
    for bad_params in (
        CameraCreateParams(name="  ", device_id="1"),
        CameraCreateParams(name="Cam", device_id="1", channel=-1),
        CameraCreateParams(name="Cam", device_id="", driver=CameraDriver.KP2P_CLOUD),
        CameraCreateParams(name="Cam", driver=CameraDriver.RTSP, main_rtsp_url=None),
        CameraCreateParams(name="Cam", device_id="1", retention_days_override=0),
        CameraCreateParams(name="Cam", device_id="1", segment_sec_override=5),
        CameraCreateParams(name="Cam", device_id="1", monthly_cap_gb=0.0),
        CameraCreateParams(name="Cam", device_id="1", auto_revert_min=-1),
    ):
        with pytest.raises(ValidationError):
            await svc.create_camera(admin, bad_params)

    # Create KP2P + Local RTSP cameras
    kp2p = await svc.create_camera(
        admin,
        CameraCreateParams(
            name="50ft Road",
            device_id="6233744713",
            username="admin",
            password="secret_device_pw",
            monthly_cap_gb=10.0,
            retention_days_override=14,
            segment_sec_override=600,
        ),
    )
    assert svc.masked_rtsp_urls(kp2p) == (None, None)
    with pytest.raises(ConflictError):
        await svc.create_camera(admin, CameraCreateParams(name="Dup", device_id="6233744713"))

    rtsp = await svc.create_camera(
        admin,
        CameraCreateParams(
            name="Driveway",
            driver=CameraDriver.RTSP,
            main_rtsp_url="rtsp://admin:SuperSecret@192.168.1.50:554/s1",
            sub_rtsp_url="rtsp://admin:SuperSecret@192.168.1.50:554/s2",
            default_stream=0,
        ),
    )
    main_m, sub_m = svc.masked_rtsp_urls(rtsp)
    assert main_m is not None and "SuperSecret" not in main_m
    assert sub_m is not None and "SuperSecret" not in sub_m

    # Update KP2P (valid + clear overrides + reject RTSP URL on KP2P)
    with pytest.raises(ValidationError, match="only be configured on RTSP"):
        await svc.update_camera(
            admin, kp2p.id, CameraUpdateParams(main_rtsp_url="rtsp://192.168.1.5:554/s1")
        )
    updated_kp2p = await svc.update_camera(
        admin,
        kp2p.id,
        CameraUpdateParams(
            name="50ft Road Updated",
            username="root",
            password="new_password",
            default_stream=0,
            record_audio=False,
            auto_revert_min=20,
            clear_monthly_cap=True,
            clear_retention_override=True,
            clear_segment_override=True,
            timezone="America/Toronto",
            enabled=False,
        ),
    )
    assert updated_kp2p.name == "50ft Road Updated" and updated_kp2p.enabled is False
    assert updated_kp2p.monthly_cap_gb is None and updated_kp2p.segment_sec_override is None

    # Update RTSP (both with and without RTSP URL changes + MediaMTX failure tolerance)
    http.fail = True
    await svc.update_camera(admin, rtsp.id, CameraUpdateParams(name="Driveway Renamed"))
    await svc.update_camera(
        admin,
        rtsp.id,
        CameraUpdateParams(sub_rtsp_url="rtsp://admin:NewPw@192.168.1.50:554/s3"),
    )
    # RTSP row missing source_config_enc still allows setting main_rtsp_url cleanly
    cam_repo.upsert(replace(rtsp, source_config_enc=None))
    rtsp_single = await svc.update_camera(
        admin,
        rtsp.id,
        CameraUpdateParams(main_rtsp_url="rtsp://admin:NewPw@192.168.1.50:554/s4"),
    )
    assert svc.masked_rtsp_urls(rtsp_single)[1] is None
    http.fail = False

    # Runtime IPC actions (pause, resume, stream switch + error modes)
    with pytest.raises(ValidationError):
        await svc.pause_for_app(admin, kp2p.id, 0)
    assert await svc.pause_for_app(admin, kp2p.id, 15) == {"status": "applied"}
    assert await svc.resume_camera(admin, kp2p.id) == {"status": "applied"}
    assert await svc.switch_stream(admin, kp2p.id, StreamProfile.MAIN_HD) == {"status": "applied"}

    # Non-dict data returns {}
    ipc.response = {"ok": True, "data": None}
    assert await svc.resume_camera(admin, kp2p.id) == {}
    # ok=False raises ValidationError
    ipc.response = {"ok": False, "error": "worker stopped"}
    with pytest.raises(ValidationError, match="worker stopped"):
        await svc.resume_camera(admin, kp2p.id)
    # OSError raises MediaServerError
    ipc.response = ConnectionRefusedError("no sock")
    with pytest.raises(MediaServerError):
        await svc.resume_camera(admin, kp2p.id)
    # No IPC / no MediaMTX configured
    svc_bare = CameraService(cam_repo, ev_repo, vault, mediamtx=None, ipc_client=None)
    with pytest.raises(MediaServerError, match="not configured"):
        await svc_bare.resume_camera(admin, kp2p.id)
    await svc_bare._sync_mediamtx(kp2p, None)

    # Delete camera (positive + MediaMTX fail tolerance + missing -> 404)
    http.fail = True
    await svc.delete_camera(admin, rtsp.id)
    http.fail = False
    await svc_bare.delete_camera(admin, kp2p.id)
    with pytest.raises(ResourceNotFoundError):
        svc.get_camera("nonexistent")


@pytest.mark.unit
async def test_camera_service_recording_modes_schedule_copy_and_gap_events(tmp_path: Path) -> None:
    """Covers Phase R2 schedule guards, disabled preservation, expected-gap events, & copy."""
    db = SqliteDatabase(tmp_path / "r2.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"R" * AppConstants.VAULT_KEY_BYTES)
    ipc = _StubIpc({"ok": True, "data": {}})
    svc = CameraService(cam_repo, ev_repo, vault, ipc_client=ipc)

    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")
    work_win = (ScheduleInterval("work", 540, 1020, (0, 1, 2, 3, 4)),)

    # Empty-schedule & bad-timezone guards on create
    with pytest.raises(ValidationError, match="at least one time interval"):
        await svc.create_camera(
            admin,
            CameraCreateParams(
                name="BadSched", device_id="1000000001", recording_mode=RecordingMode.SCHEDULED
            ),
        )
    with pytest.raises(ValidationError, match="Invalid IANA timezone"):
        await svc.create_camera(
            admin,
            CameraCreateParams(
                name="BadTz",
                device_id="1000000002",
                timezone="Mars/Olympus",
                recording_mode=RecordingMode.SCHEDULED,
                recording_schedule=work_win,
            ),
        )

    # Create scheduled camera + two target cameras (same TZ & different TZ)
    src = await svc.create_camera(
        admin,
        CameraCreateParams(
            name="50ft Road",
            device_id="6233744713",
            timezone="Asia/Kolkata",
            recording_mode=RecordingMode.SCHEDULED,
            recording_schedule=work_win,
        ),
    )
    tgt_same = await svc.create_camera(
        admin,
        CameraCreateParams(name="30ft Road", device_id="6116915405", timezone="Asia/Kolkata"),
    )
    tgt_diff = await svc.create_camera(
        admin,
        CameraCreateParams(
            name="Garage",
            device_id="6116915406",
            timezone="America/New_York",
            enabled=False,
        ),
    )

    # Reject invalid timezone update while scheduled; allow valid timezone & schedule-only update
    with pytest.raises(ValidationError, match="Invalid IANA timezone"):
        await svc.update_camera(admin, src.id, CameraUpdateParams(timezone="Invalid/Zone"))
    src_tz = await svc.update_camera(admin, src.id, CameraUpdateParams(timezone="Asia/Kolkata"))
    assert src_tz.recording_mode == RecordingMode.SCHEDULED.value
    src_sched_only = await svc.update_camera(
        admin,
        src.id,
        CameraUpdateParams(recording_schedule=(ScheduleInterval("night", 1320, 360, (4,)),)),
    )
    assert "1320" in src_sched_only.recording_schedule_json

    # Switching to scheduled without schedule on a camera with empty saved schedule fails
    with pytest.raises(ValidationError, match="at least one time interval"):
        await svc.update_camera(
            admin, tgt_same.id, CameraUpdateParams(recording_mode=RecordingMode.SCHEDULED)
        )

    # Disable preserves mode + schedule and emits camera_disabled; re-enable restores cleanly
    disabled = await svc.update_camera(admin, src.id, CameraUpdateParams(enabled=False))
    assert disabled.enabled is False
    assert disabled.recording_mode == RecordingMode.SCHEDULED.value
    assert disabled.recording_schedule_json == src_sched_only.recording_schedule_json
    reenabled = await svc.update_camera(admin, src.id, CameraUpdateParams(enabled=True))
    assert reenabled.enabled is True
    assert reenabled.recording_mode == RecordingMode.SCHEDULED.value

    # Switching enabled camera to live_only emits mode_live_only; switching again does not
    live_only = await svc.update_camera(
        admin, tgt_same.id, CameraUpdateParams(recording_mode=RecordingMode.LIVE_ONLY)
    )
    assert live_only.recording_mode == RecordingMode.LIVE_ONLY.value
    await svc.update_camera(
        admin, tgt_same.id, CameraUpdateParams(recording_mode=RecordingMode.LIVE_ONLY)
    )
    src_events = [e.event_type for e in ev_repo.list_events(camera_id=src.id, limit=10)]
    tgt_events = [e.event_type for e in ev_repo.list_events(camera_id=tgt_same.id, limit=10)]
    assert CameraEventType.CAMERA_DISABLED.value in src_events
    assert tgt_events.count(CameraEventType.MODE_LIVE_ONLY.value) == 1

    # Canonical validate_schedule delegates to domain
    assert len(svc.validate_schedule(work_win).intervals) == 1

    # Copy RBAC, validation, atomic missing-target, and empty-source guards
    with pytest.raises(AuthorizationError):
        await svc.copy_recording_config(viewer, src.id, [tgt_same.id])
    with pytest.raises(ValidationError, match="at least one target"):
        await svc.copy_recording_config(admin, src.id, ["  "])
    with pytest.raises(ValidationError, match="cannot include the source"):
        await svc.copy_recording_config(admin, src.id, [src.id])
    with pytest.raises(ResourceNotFoundError):
        await svc.copy_recording_config(admin, src.id, [tgt_same.id, "missing_cam"])
    # Atomicity: tgt_same was NOT mutated when missing_cam failed pre-flight
    assert svc.get_camera(tgt_same.id).recording_mode == RecordingMode.LIVE_ONLY.value

    # Copy scheduled config to both targets -> warns only on tgt_diff timezone mismatch
    copy_res = await svc.copy_recording_config(
        admin, src.id, [tgt_same.id, tgt_diff.id, tgt_same.id]
    )
    assert copy_res.recording_mode == RecordingMode.SCHEDULED
    assert copy_res.interval_count == 1
    assert copy_res.updated_camera_ids == (tgt_same.id, tgt_diff.id)
    assert len(copy_res.timezone_warnings) == 1
    assert "America/New_York" in copy_res.timezone_warnings[0]

    # Copy live_only emits mode_live_only only on enabled non-live_only targets (skips disabled)
    await svc.update_camera(
        admin, src.id, CameraUpdateParams(recording_mode=RecordingMode.LIVE_ONLY)
    )
    await svc.copy_recording_config(admin, src.id, [tgt_same.id, tgt_diff.id])
    assert (
        [e.event_type for e in ev_repo.list_events(camera_id=tgt_same.id, limit=10)].count(
            CameraEventType.MODE_LIVE_ONLY.value
        )
        == 2
    )
    assert ev_repo.list_events(camera_id=tgt_diff.id, limit=10) == []

    # Already-live_only target does not emit duplicate event on repeat copy
    await svc.copy_recording_config(admin, src.id, [tgt_same.id])
    assert (
        [e.event_type for e in ev_repo.list_events(camera_id=tgt_same.id, limit=10)].count(
            CameraEventType.MODE_LIVE_ONLY.value
        )
        == 2
    )

    # Corrupt scheduled camera with empty intervals cannot be copied
    cam_repo.upsert(
        replace(
            svc.get_camera(src.id),
            recording_mode=RecordingMode.SCHEDULED.value,
            recording_schedule_json="[]",
        )
    )
    with pytest.raises(ValidationError, match="no intervals to copy"):
        await svc.copy_recording_config(admin, src.id, [tgt_same.id])

    # CameraResponse degrades safely to [] when schedule JSON fails domain validation
    corrupt_rec = replace(svc.get_camera(src.id), recording_schedule_json='[{"bad":true}]')
    assert CameraResponse.from_record(corrupt_rec).recording_schedule == []
