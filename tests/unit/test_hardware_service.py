"""Exhaustive fixture-driven unit tests for HardwareSettingsService (Phase H1)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    FieldStatus,
    HwApplyMode,
    HwRiskTier,
    UserRole,
)
from app.domain.errors import (
    AuthorizationError,
    HardwareBusyError,
    HardwareStaleVersionError,
    MediaServerError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.hw_registry import HW_MODEL_PROFILES, HwField
from app.domain.models import AuthPrincipal, CameraRecord, ClockSyncStatus
from app.services.hardware_service import HardwareSettingsService
from app.services.vault import AesGcmVault

_FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / AppConstants.HW_FIXTURE_DIR_RELATIVE
    / "c3-q-aps-4g__4.6.24.5.json"
)


class _FakeClock:
    def __init__(self, epoch: int = 1_796_601_381, mono: float = 100.0) -> None:
        self.epoch = epoch
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return self.mono


class _StubClockChecker:
    def __init__(self, verified: bool = True) -> None:
        self.verified = verified

    async def check(self) -> ClockSyncStatus:
        return ClockSyncStatus(
            verified=self.verified,
            source="sntp" if self.verified else "unavailable",
            offset_sec=-0.001 if self.verified else None,
            detail="SNTP verified" if self.verified else "NVR host NTP unverified",
        )


class _FakeRecorderIpc:
    """In-memory mock of RecorderManager UDS ``run_rpc`` backed by committed H0a fixture."""

    def __init__(self) -> None:
        fixture = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))
        self.cap_reply: dict[str, object] = json.loads(json.dumps(fixture["capability_probe"]))
        # Inject realistic MAC/IP to test admin-vs-viewer projection and raw redaction
        cap_ipcam = self.cap_reply["IPCam"]
        assert isinstance(cap_ipcam, dict)
        cap_dev = cap_ipcam["DeviceInfo"]
        assert isinstance(cap_dev, dict)
        cap_dev["MAC"] = "AA:BB:CC:DD:EE:FF"
        cap_dev["IP"] = "10.22.33.44"
        self.nodes: dict[str, dict[str, object]] = json.loads(json.dumps(fixture["nodes"]))
        self.calls: list[dict[str, object]] = []
        self.override_next_response: dict[str, object] | Exception | None = None
        self.override_write_reply: dict[str, object] | None = None
        self.coerce_sensitivity_to: str | None = None
        self.delay_settle_once: bool = False
        self.pending_led: bool | None = None
        self.rtt_sec: float = 0.20

    async def call(
        self, action: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        assert action == "run_rpc" and params is not None
        body = params["request_body"]
        assert isinstance(body, dict)
        self.calls.append(body)
        if self.override_next_response is not None:
            nxt = self.override_next_response
            self.override_next_response = None
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        if body.get("Method") == "get":
            if "CapabilitySet" in body:
                return {
                    "ok": True,
                    "data": {"status": "ok", "reply": self.cap_reply, "rtt_sec": self.rtt_sec},
                }
            ipcam = body.get("IPCam")
            assert isinstance(ipcam, dict)
            reply = self._read_node(ipcam)
            return {
                "ok": True,
                "data": {"status": "ok", "reply": reply, "rtt_sec": self.rtt_sec},
            }

        # Method == "set"
        if self.override_write_reply is not None:
            wr = self.override_write_reply
            self.override_write_reply = None
            return {"ok": True, "data": {"status": "ok", "reply": wr, "rtt_sec": self.rtt_sec}}
        ipcam_patch = body.get("IPCam")
        assert isinstance(ipcam_patch, dict)
        self._apply_write(ipcam_patch)
        return {
            "ok": True,
            "data": {"status": "ok", "reply": {"option": "success"}, "rtt_sec": self.rtt_sec},
        }

    def _read_node(self, query: dict[str, object]) -> dict[str, object]:
        if "ModeSetting" in query:
            if self.pending_led is not None:
                if self.delay_settle_once:
                    self.delay_settle_once = False
                else:
                    self.nodes["ModeSetting"]["IPCam"]["ModeSetting"]["LedEnabled"] = (  # type: ignore[index]
                        self.pending_led
                    )
                    self.pending_led = None
            return self.nodes["ModeSetting"]
        if "AlarmSetting" in query:
            return self.nodes["AlarmSetting.MotionDetection"]
        if "PromptSounds" in query:
            return self.nodes["PromptSounds"]
        if "VideoManager" in query:
            return self.nodes["VideoManager"]
        if "V2" in query:
            return self.nodes["V2.System"]
        if "SystemOperation" in query:
            return self.nodes["SystemOperation.TimeSync"]
        if "TfcardManager" in query:
            return self.nodes["TfcardManager"]
        if "ChannelStatus" in query:
            return self.nodes["ChannelStatus"]
        if "DeviceInfo" in query:
            return self.nodes["DeviceInfo"]
        return {"IPCam": {}}

    def _apply_write(self, patch: dict[str, object]) -> None:
        if "ModeSetting" in patch and isinstance(patch["ModeSetting"], dict):
            ms = patch["ModeSetting"]
            if "LedEnabled" in ms:
                if self.delay_settle_once:
                    self.pending_led = bool(ms["LedEnabled"])
                else:
                    self.nodes["ModeSetting"]["IPCam"]["ModeSetting"]["LedEnabled"] = ms[  # type: ignore[index]
                        "LedEnabled"
                    ]
            if "IRCutFilterMode" in ms:
                self.nodes["ModeSetting"]["IPCam"]["ModeSetting"]["IRCutFilterMode"] = ms[  # type: ignore[index]
                    "IRCutFilterMode"
                ]
        if "AlarmSetting" in patch and isinstance(patch["AlarmSetting"], dict):
            md = patch["AlarmSetting"].get("MotionDetection")
            if isinstance(md, dict) and "SensitivityLevel" in md:
                val = self.coerce_sensitivity_to or md["SensitivityLevel"]
                self.nodes["AlarmSetting.MotionDetection"]["IPCam"]["AlarmSetting"][  # type: ignore[index]
                    "MotionDetection"
                ]["SensitivityLevel"] = val
        if "videoManager" in patch and isinstance(patch["videoManager"], dict):
            vm_ipcam = self.nodes["VideoManager"].get("IPCam")
            if isinstance(vm_ipcam, dict) and isinstance(vm_ipcam.get("videoManager"), dict):
                vm_ipcam["videoManager"].update(patch["videoManager"])


def _build_env(
    tmp_path: Path,
    *,
    ipc: _FakeRecorderIpc | None = None,
    profiles: tuple[object, ...] | None = None,
    lock_wait_sec: float = 0.5,
) -> tuple[
    HardwareSettingsService,
    SqliteCameraRepository,
    SqliteEventRepository,
    _FakeRecorderIpc,
    _FakeClock,
    _StubClockChecker,
]:
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"H" * AppConstants.VAULT_KEY_BYTES)
    clk = _FakeClock()
    checker = _StubClockChecker(verified=True)
    fake_ipc = ipc if ipc is not None else _FakeRecorderIpc()
    cam_repo.upsert(
        CameraRecord(
            id="cam1",
            name="50ft Road",
            device_id="6233744713",
            channel=0,
            username="admin",
            password_enc=vault.encrypt("cam_pw"),
            timezone="America/Toronto",
        )
    )
    cam_repo.upsert(
        CameraRecord(
            id="cam_rtsp",
            name="LAN Cam",
            device_id="rtsp:1234",
            channel=0,
            username="admin",
            password_enc=vault.encrypt("pw"),
            driver=CameraDriver.RTSP.value,
        )
    )

    async def _no_sleep(_s: float) -> None:
        return None

    svc = HardwareSettingsService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        ipc_client=fake_ipc,
        clock_sync_checker=checker,
        clock=clk,
        sleep_fn=_no_sleep,
        profiles=profiles or HW_MODEL_PROFILES,  # type: ignore[arg-type]
        lock_wait_sec=lock_wait_sec,
        retry_cooldown_sec=5.0,
    )
    return svc, cam_repo, ev_repo, fake_ipc, clk, checker


@pytest.mark.unit
async def test_refresh_cache_honesty_rbac_drift_and_fw_invalidation(tmp_path: Path) -> None:
    """Tests never-probed empty state, live refresh, no-op version stability, RBAC, and FW bump."""
    svc, cam_repo, _ev, ipc, _clk, _chk = _build_env(tmp_path)
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # Non-existent and RTSP rejected
    with pytest.raises(ResourceNotFoundError):
        await svc.get_hardware_state(admin, "missing")
    with pytest.raises(ValidationError, match="unsupported for driver"):
        await svc.get_hardware_state(admin, "cam_rtsp")

    # Never-probed makes zero IPC calls
    empty = await svc.get_hardware_state(admin, "cam1", refresh=False)
    assert empty.never_probed is True and empty.settings_version == 0 and ipc.calls == []

    # Corrupt capabilities_json still handled gracefully as never-probed
    cam = cam_repo.get_by_id("cam1")
    assert cam is not None
    cam_repo.update_runtime_state("cam1", capabilities_json="{bad-json")
    assert (await svc.get_hardware_state(admin, "cam1", refresh=False)).never_probed is True

    # Live refresh populates fields, live signal, drift > 5s, admin MAC/IP, version=1
    live = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert live.never_probed is False and live.cached is False
    assert live.settings_version == 1
    assert live.supported_for_edit is True and live.read_only_notice is None
    assert live.signal_strength == 100 and live.signal_as_of_utc is not None
    assert live.mac_address == "AA:BB:CC:DD:EE:FF" and live.carrier_or_local_ip == "10.22.33.44"
    assert live.tf_card_status == "no_tfcard"
    assert live.clock_drift_sec is not None and live.clock_drift_warn is True

    # No-op live refresh MUST NOT bump settings_version!
    live2 = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert live2.settings_version == 1

    # Cached read hides live signal; viewer also hides MAC & IP and marks fields read-only
    cached_viewer = await svc.get_hardware_state(viewer, "cam1", refresh=False)
    assert cached_viewer.cached is True
    assert cached_viewer.signal_strength is None and cached_viewer.signal_as_of_utc is None
    assert cached_viewer.mac_address is None and cached_viewer.carrier_or_local_ip is None
    assert all(not f.writable for f in cached_viewer.fields)

    # Firmware version change invalidates cached capabilities and fails closed to read-only
    ipc.cap_reply["IPCam"]["DeviceInfo"]["FWVersion"] = "4.6.99.0"  # type: ignore[index]
    ts_node = ipc.nodes["SystemOperation.TimeSync"]["IPCam"]["SystemOperation"]  # type: ignore[index]
    ts_node["TimeSync"]["UTCTime"] = "bad-ts"
    ipc.nodes["ChannelStatus"] = {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
    upgraded = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert upgraded.supported_for_edit is False
    assert upgraded.read_only_notice is not None
    assert upgraded.clock_drift_sec is None and upgraded.clock_drift_warn is False
    assert upgraded.signal_strength is None
    assert upgraded.fields == []


@pytest.mark.unit
async def test_apply_patch_locking_version_sibling_coercion_cooldown_and_reboot_flow(
    tmp_path: Path,
) -> None:
    """Tests 422/403/409/503/200/202, sibling merge, settle retry, coercion, and cooldown."""
    # Add a synthetic apply=REBOOT field to verify 202 PENDING_REBOOT + reconnect verification
    base_prof = HW_MODEL_PROFILES[0]
    reboot_field = HwField(
        key="test.reboot_setting",
        section="advanced",
        label="Reboot Setting",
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
    ext_prof = replace(base_prof, fields=base_prof.fields + (reboot_field,))
    svc, cam_repo, ev_repo, ipc, clk, _chk = _build_env(tmp_path, profiles=(ext_prof,))
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # Initial refresh -> version=1
    state = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert state.settings_version == 1

    # 1. Empty fields / unknown key / stale version / viewer RBAC
    with pytest.raises(ValidationError, match="at least one"):
        await svc.apply_patch(admin, "cam1", expected_version=1, fields={})
    with pytest.raises(HardwareStaleVersionError) as stale_err:
        await svc.apply_patch(
            admin, "cam1", expected_version=99, fields={"mode.led_enabled": False}
        )
    assert stale_err.value.snapshot["settings_version"] == 1
    ipc.calls.clear()
    with pytest.raises(ValidationError, match="Unknown hardware field"):
        await svc.apply_patch(admin, "cam1", expected_version=1, fields={"bogus.field": 1})
    assert ipc.calls == []
    with pytest.raises(AuthorizationError):
        await svc.apply_patch(viewer, "cam1", expected_version=1, fields={"mode.led_enabled": False})
    assert ipc.calls == []

    # 2. Zero-transport-call rejections: read-only network_mode, out-of-range, unsupported cap
    ipc.cap_reply["CapabilitySet"]["spAlarmSound"] = False  # type: ignore[index]
    await svc.get_hardware_state(admin, "cam1", refresh=True)
    ipc.calls.clear()
    rej_res = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=1,
        fields={
            "system.network_mode": "Wifi",
            "mode.audio_output_volume": 999,
            "alarm.siren_enabled": True,
        },
    )
    assert ipc.calls == []  # ZERO transport calls!
    assert [r.status for r in rej_res.results] == [
        FieldStatus.REJECTED,
        FieldStatus.REJECTED,
        FieldStatus.UNSUPPORTED,
    ]

    # 3. Live write with delayed settle + sibling_group videoManager merge + success twice in a row
    ipc.delay_settle_once = True
    ipc.calls.clear()
    ok1 = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=1,
        fields={"mode.led_enabled": False, "video.flip_enabled": True},
        source_ip="192.168.86.10",
    )
    assert ok1.pending_reboot is False
    assert [r.status for r in ok1.results] == [FieldStatus.APPLIED, FieldStatus.APPLIED]
    assert ok1.settings_version == 2
    # Confirm videoManager sent BOTH flipEnabled and sibling mirrorEnabled together!
    vm_writes: list[object] = []
    for c in ipc.calls:
        c_ipcam = c.get("IPCam")
        if c.get("Method") == "set" and isinstance(c_ipcam, dict) and "videoManager" in c_ipcam:
            vm_writes.append(c_ipcam["videoManager"])
    assert vm_writes and vm_writes[0] == {"flipEnabled": True, "mirrorEnabled": False}
    # Second consecutive save succeeds immediately (cooldown is failure-only!)
    ok2 = await svc.apply_patch(
        admin, "cam1", expected_version=2, fields={"mode.led_enabled": True}
    )
    assert ok2.results[0].status == FieldStatus.APPLIED and ok2.settings_version == 3

    # 4. Firmware coercion -> VERIFIED_MISMATCH + reboot field skipped because live failed
    ipc.coerce_sensitivity_to = "lowest"
    coerced = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=3,
        fields={"alarm.sensitivity": "high", "test.reboot_setting": False},
        confirm_reboot=True,
    )
    assert coerced.results[0].status == FieldStatus.VERIFIED_MISMATCH
    assert coerced.results[0].value == "lowest"
    assert coerced.results[1].status == FieldStatus.REJECTED
    ipc.coerce_sensitivity_to = None

    # 5. Reboot field requires confirm_reboot=True, then returns PENDING_REBOOT (202)
    need_confirm = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=coerced.settings_version,
        fields={"test.reboot_setting": False},
        confirm_reboot=False,
    )
    assert need_confirm.results[0].status == FieldStatus.REJECTED

    accepted_reboot = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=need_confirm.settings_version,
        fields={"test.reboot_setting": False},
        confirm_reboot=True,
    )
    assert accepted_reboot.pending_reboot is True
    assert accepted_reboot.results[0].status == FieldStatus.PENDING_REBOOT

    # Next live refresh verifies pending_reboot_fields!
    after_reconnect = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert len(after_reconnect.reboot_verifications) == 1
    assert after_reconnect.reboot_verifications[0].status == FieldStatus.APPLIED

    # 6. Failure-only cooldown triggered on BUSY -> blocks next call with HardwareBusyError (503)
    ipc.override_next_response = {"ok": True, "data": {"status": "busy", "reason": "slot_busy"}}
    busy_res = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=after_reconnect.settings_version,
        fields={"mode.led_enabled": True},
    )
    assert busy_res.results[0].status == FieldStatus.BUSY
    with pytest.raises(HardwareBusyError) as busy_exc:
        await svc.apply_patch(
            admin,
            "cam1",
            expected_version=busy_res.settings_version,
            fields={"mode.led_enabled": True},
        )
    assert busy_exc.value.retry_after_sec >= 1
    clk.mono += 10.0  # Cooldown expires cleanly

    # 7. Audit log recorded source_ip and changes
    audits = ev_repo.list_audit(limit=20)
    assert any(a.action == "camera.hardware_patch" and "192.168.86.10" in a.detail for a in audits)

    # 8. Unsupported firmware PATCH rejects without transport calls (and viewer gets 403)
    ipc.cap_reply["IPCam"]["DeviceInfo"]["FWVersion"] = "9.9.9.9"  # type: ignore[index]
    ro_state = await svc.get_hardware_state(admin, "cam1", refresh=True)
    ipc.calls.clear()
    with pytest.raises(AuthorizationError):
        await svc.apply_patch(
            viewer,
            "cam1",
            expected_version=ro_state.settings_version,
            fields={"mode.led_enabled": True},
        )
    ro_patch = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=ro_state.settings_version,
        fields={"mode.led_enabled": True},
    )
    assert ro_patch.results[0].status == FieldStatus.REJECTED and ipc.calls == []
    assert cam_repo.get_by_id("cam1") is not None


@pytest.mark.unit
async def test_actions_time_sync_reboot_format_raw_inspect_and_error_edges(
    tmp_path: Path,
) -> None:
    """Tests sync_time, reboot grace persistence, format_tf token, raw_inspect, and RPC errors."""
    svc, cam_repo, ev_repo, ipc, clk, checker = _build_env(tmp_path)
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # 1. Factory reset is removed; viewer blocked on actions
    with pytest.raises(ValidationError, match="Unsupported or removed"):
        await svc.execute_action(admin, "cam1", "factory_reset")
    with pytest.raises(AuthorizationError):
        await svc.execute_action(viewer, "cam1", "reboot")

    # 2. sync_time (verified NTP + unverified NTP + transport failure + via execute_action)
    sync_ok = await svc.sync_time(admin, "cam1", source_ip="10.0.0.5")
    assert sync_ok.status == FieldStatus.APPLIED
    assert sync_ok.ntp_verified is True and sync_ok.applied_tz_code == -500
    cam_events = ev_repo.list_events("cam1")
    assert any(e.event_type == CameraEventType.CAMERA_TIME_SYNCED.value for e in cam_events)

    checker.verified = False
    via_action = await svc.execute_action(admin, "cam1", "sync_time", source_ip="10.0.0.5")
    assert via_action.status == FieldStatus.APPLIED and via_action.data["ntp_verified"] is False

    ipc.override_next_response = {"ok": True, "data": {"status": "paused", "reason": "app"}}
    sync_paused = await svc.sync_time(admin, "cam1")
    assert sync_paused.status == FieldStatus.PAUSED

    # 3. reboot persists expected_offline_until_utc + emits camera_reboot event
    reb_ok = await svc.execute_action(admin, "cam1", "reboot", source_ip="10.0.0.5")
    assert reb_ok.status == FieldStatus.APPLIED and reb_ok.expected_offline_until_utc is not None
    reloaded = cam_repo.get_by_id("cam1")
    assert reloaded is not None
    assert reloaded.expected_offline_until_utc == reb_ok.expected_offline_until_utc
    reb_events = ev_repo.list_events("cam1")
    assert any(e.event_type == CameraEventType.CAMERA_REBOOT.value for e in reb_events)

    ipc.override_next_response = {"ok": True, "data": {"status": "offline", "reason": "down"}}
    reb_fail = await svc.execute_action(admin, "cam1", "reboot")
    assert reb_fail.status == FieldStatus.OFFLINE
    clk.mono += 10.0

    # 4. format_tf enforces server-side confirm="FORMAT"
    with pytest.raises(ValidationError, match="FORMAT"):
        await svc.execute_action(admin, "cam1", "format_tf", confirm="YES")
    fmt_ok = await svc.execute_action(admin, "cam1", "format_tf", confirm="FORMAT")
    assert fmt_ok.status == FieldStatus.APPLIED
    ipc.override_next_response = {"ok": True, "data": {"status": "timeout", "reason": "t/o"}}
    fmt_to = await svc.execute_action(admin, "cam1", "format_tf", confirm="FORMAT")
    assert fmt_to.status == FieldStatus.TIMEOUT
    clk.mono += 10.0

    # 5. raw_inspect: disabled 403, empty/disallowed 422, allowlisted redacted + audited
    with pytest.raises(AuthorizationError, match="disabled"):
        await svc.execute_action(admin, "cam1", "raw_inspect", sections=["DeviceInfo"])
    with pytest.raises(ValidationError, match="at least one"):
        await svc.execute_action(admin, "cam1", "raw_inspect", sections=[], raw_rpc_enabled=True)
    with pytest.raises(ValidationError, match="not in read-only allowlist"):
        await svc.execute_action(
            admin, "cam1", "raw_inspect", sections=["Lte"], raw_rpc_enabled=True
        )
    raw_ok = await svc.execute_action(
        admin,
        "cam1",
        "raw_inspect",
        sections=["CapabilitySet", "DeviceInfo", "DeviceInfo"],
        raw_rpc_enabled=True,
        source_ip="10.0.0.9",
    )
    assert raw_ok.status == FieldStatus.APPLIED
    raw_dev = raw_ok.data["IPCam"]["DeviceInfo"]  # type: ignore[index]
    assert raw_dev["MAC"] == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
    raw_audits = ev_repo.list_audit(20)
    assert any(a.action == "camera.raw_inspect" and "10.0.0.9" in a.detail for a in raw_audits)

    # raw_inspect with only CapabilitySet and with RPC error
    ipc.override_next_response = {
        "ok": True,
        "data": {"status": "ok", "reply": {"_p2pk_result": -70}},
    }
    raw_unsup = await svc.execute_action(
        admin, "cam1", "raw_inspect", sections=["CapabilitySet"], raw_rpc_enabled=True
    )
    assert raw_unsup.status == FieldStatus.UNSUPPORTED

    # 6. Transport failure edge cases (Timeout, MediaServerError, ok=False, bad data, None ipc)
    for override, expected in (
        (TimeoutError("ipc"), FieldStatus.TIMEOUT),
        (MediaServerError("boom"), FieldStatus.OFFLINE),
        ({"ok": False, "error": "down"}, FieldStatus.OFFLINE),
        ({"ok": True, "data": "bad"}, FieldStatus.OFFLINE),
    ):
        ipc.override_next_response = override
        out = await svc._call_recorder_rpc("cam1", {"Method": "get"})
        assert out.error_status == expected

    svc_no_ipc = HardwareSettingsService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=AesGcmVault(b"H" * AppConstants.VAULT_KEY_BYTES),
        ipc_client=None,
        clock_sync_checker=checker,
        clock=clk,
    )
    assert (await svc_no_ipc._call_recorder_rpc("cam1", {"Method": "get"})).error_status == (
        FieldStatus.OFFLINE
    )


@pytest.mark.unit
async def test_hardware_service_additional_error_and_lock_timeout_branches(tmp_path: Path) -> None:
    """Covers refresh failure/lock timeout, write reject/readback error, and missing camera in lock."""
    base_prof = HW_MODEL_PROFILES[0]
    reboot_field = HwField(
        key="test.reboot_setting",
        section="advanced",
        label="Reboot Setting",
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
    ext_prof = replace(base_prof, fields=base_prof.fields + (reboot_field,))
    svc, cam_repo, _ev, ipc, clk, _chk = _build_env(
        tmp_path, profiles=(ext_prof,), lock_wait_sec=0.01
    )
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")

    # Refresh BUSY -> HardwareBusyError; refresh OFFLINE -> ValidationError
    ipc.override_next_response = {"ok": True, "data": {"status": "busy", "reason": "slot"}}
    with pytest.raises(HardwareBusyError):
        await svc.get_hardware_state(admin, "cam1", refresh=True)
    clk.mono += 10.0

    ipc.override_next_response = {"ok": True, "data": {"status": "offline", "reason": "down"}}
    with pytest.raises(ValidationError, match="Live hardware refresh failed"):
        await svc.get_hardware_state(admin, "cam1", refresh=True)
    clk.mono += 10.0

    # Lock timeout on both refresh and apply_patch
    lock = svc._patch_locks.setdefault("cam1", asyncio.Lock())
    await lock.acquire()
    try:
        with pytest.raises(HardwareBusyError, match="lock timeout"):
            await svc.get_hardware_state(admin, "cam1", refresh=True)
        with pytest.raises(HardwareBusyError, match="save lock busy"):
            await svc.apply_patch(
                admin, "cam1", expected_version=0, fields={"mode.led_enabled": True}
            )
    finally:
        lock.release()

    # Successful refresh -> test write rejected (option: failed), readback error, reboot error
    st = await svc.get_hardware_state(admin, "cam1", refresh=True)
    ipc.override_write_reply = {"option": "failed"}
    w_rej = await svc.apply_patch(
        admin, "cam1", expected_version=st.settings_version, fields={"mode.led_enabled": False}
    )
    assert w_rej.results[0].status == FieldStatus.VERIFIED_MISMATCH

    # Readback transport error after write succeeds
    orig_call = ipc.call
    call_count = 0

    async def _fail_second_call(
        action: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            return {"ok": True, "data": {"status": "timeout", "reason": "readback_to"}}
        return await orig_call(action, params)

    ipc.call = _fail_second_call  # type: ignore[method-assign]
    rb_err = await svc.apply_patch(
        admin, "cam1", expected_version=w_rej.settings_version, fields={"mode.led_enabled": False}
    )
    assert rb_err.results[0].status == FieldStatus.TIMEOUT
    ipc.call = orig_call  # type: ignore[method-assign]
    clk.mono += 10.0

    # Reboot field transport error
    ipc.override_next_response = {"ok": True, "data": {"status": "offline", "reason": "gone"}}
    reb_err = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=rb_err.settings_version,
        fields={"test.reboot_setting": False},
        confirm_reboot=True,
    )
    assert reb_err.results[0].status == FieldStatus.OFFLINE
    clk.mono += 10.0

    # Pending reboot mismatch verified on reconnect
    pend = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=reb_err.settings_version,
        fields={"test.reboot_setting": False},
        confirm_reboot=True,
    )
    assert pend.pending_reboot is True
    # Flip simulated camera back to True before reconnect refresh -> VERIFIED_MISMATCH
    ipc.nodes["ModeSetting"]["IPCam"]["ModeSetting"]["LedEnabled"] = True  # type: ignore[index]
    reconnected = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert reconnected.reboot_verifications[0].status == FieldStatus.VERIFIED_MISMATCH

    # Non-zero save_if_changed persist_even_unchanged=False branch & deleted camera in lock
    cam = cam_repo.get_by_id("cam1")
    assert cam is not None
    bundle = json.loads(cam.capabilities_json or "{}")["_hw_v1"]
    assert svc._save_bundle_if_changed(cam, bundle, persist_even_unchanged=False) == (
        reconnected.settings_version
    )

    # Edge refresh: missing node fields, missing UTCTime, non-int Signal, missing sibling/readback
    ipc.nodes["PromptSounds"] = {"IPCam": {}}
    ipc.nodes["SystemOperation.TimeSync"] = {"IPCam": {}}
    ipc.nodes["ChannelStatus"] = {"IPCam": {"ChannelStatus": [{"Channel": 0}]}}
    ipc.nodes["VideoManager"] = {"IPCam": {"videoManager": {"flipEnabled": False}}}
    edge_ref = await svc.get_hardware_state(admin, "cam1", refresh=True)
    assert edge_ref.signal_strength is None and edge_ref.clock_drift_sec is None
    # Write flip_enabled with mirror_enabled absent from cache + empty readback -> VERIFIED_MISMATCH
    ipc.nodes["VideoManager"] = {"IPCam": {}}
    miss_rb = await svc.apply_patch(
        admin,
        "cam1",
        expected_version=edge_ref.settings_version,
        fields={"video.flip_enabled": True},
    )
    assert miss_rb.results[0].status == FieldStatus.VERIFIED_MISMATCH

    cam_repo.delete("cam1")
    with pytest.raises(ResourceNotFoundError):
        await svc._apply_patch_locked(
            actor=admin,
            cam=cam,
            password="pw",
            expected_version=0,
            fields={"mode.led_enabled": True},
            confirm_reboot=False,
            source_ip="127.0.0.1",
        )
