"""Phase H3 fixture-driven matrix, RBAC, cooldown, FW invalidation, and PII gate tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import FieldStatus, HwRiskTier, UserRole
from app.domain.errors import AuthorizationError, HardwareBusyError
from app.domain.hw_registry import HW_ACTION_REGISTRY, resolve_model_profile, validate_field_value
from app.domain.ipcam_sanitizer import scan_fixture_hygiene
from app.domain.models import AuthPrincipal, CameraRecord, ClockSyncStatus
from app.services.hardware_service import HardwareSettingsService
from app.services.vault import AesGcmVault

_FIXTURE_DIR = Path(__file__).resolve().parents[2] / AppConstants.HW_FIXTURE_DIR_RELATIVE
_H0A_FIXTURE = _FIXTURE_DIR / "c3-q-aps-4g__4.6.24.5.json"
_H0B_REPORT = _FIXTURE_DIR / "c3-q-aps-4g__4.6.24.5__h0b_write_report.json"


class _FixedClock:
    def __init__(self, epoch: int = 1_796_601_381, mono: float = 500.0) -> None:
        self.epoch = epoch
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return self.mono


class _VerifiedClockChecker:
    async def check(self) -> ClockSyncStatus:
        return ClockSyncStatus(True, "sntp", 0.001, "SNTP verified")


class _FixtureIpc:
    """In-memory IPC stub driven directly by the committed H0a capture fixture."""

    def __init__(self) -> None:
        fixture = json.loads(_H0A_FIXTURE.read_text(encoding="utf-8"))
        self.cap_reply: dict[str, object] = json.loads(json.dumps(fixture["capability_probe"]))
        cap_ipcam = self.cap_reply["IPCam"]
        assert isinstance(cap_ipcam, dict)
        dev = cap_ipcam["DeviceInfo"]
        assert isinstance(dev, dict)
        dev["MAC"] = "9C:A3:A9:A0:21:C7"
        dev["IP"] = "192.168.1.3"
        self.nodes: dict[str, dict[str, object]] = json.loads(json.dumps(fixture["nodes"]))
        self.calls: list[dict[str, object]] = []
        self.next_status: str | None = None

    async def call(
        self, action: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        assert action == "run_rpc" and params is not None
        body = params["request_body"]
        assert isinstance(body, dict)
        self.calls.append(body)
        if self.next_status is not None:
            st = self.next_status
            self.next_status = None
            return {"ok": True, "data": {"status": st, "reason": f"forced_{st}"}}
        if body.get("Method") == "get":
            if "CapabilitySet" in body:
                return {
                    "ok": True,
                    "data": {"status": "ok", "reply": self.cap_reply, "rtt_sec": 0.1},
                }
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
                        "ok": True,
                        "data": {"status": "ok", "reply": self.nodes[node_key], "rtt_sec": 0.1},
                    }
            return {"ok": True, "data": {"status": "ok", "reply": {"IPCam": {}}, "rtt_sec": 0.1}}
        # Method == "set" -> persist duration changes into fixture state for settle read-back
        ipcam = body.get("IPCam")
        assert isinstance(ipcam, dict)
        alarm_patch = ipcam.get("AlarmSetting")
        if isinstance(alarm_patch, dict):
            md_patch = alarm_patch.get("MotionDetection")
            if isinstance(md_patch, dict):
                node_md = self.nodes["AlarmSetting.MotionDetection"]["IPCam"]
                assert isinstance(node_md, dict)
                alarm_node = node_md["AlarmSetting"]
                assert isinstance(alarm_node, dict)
                md_node = alarm_node["MotionDetection"]
                assert isinstance(md_node, dict)
                if "Duration" in md_patch:
                    md_node["Duration"] = md_patch["Duration"]
                la_patch = md_patch.get("LightAlarm")
                if isinstance(la_patch, dict):
                    la_node = md_node["LightAlarm"]
                    assert isinstance(la_node, dict)
                    la_node.update(la_patch)
        return {"ok": True, "data": {"status": "ok", "reply": {"option": "success"}, "rtt_sec": 0.1}}


@pytest.mark.unit
def test_phase_h3_h0b_write_report_matches_backend_registry_100_percent() -> None:
    """Cross-checks committed H0b empirical probe report against canonical HwField registry."""
    report = json.loads(_H0B_REPORT.read_text(encoding="utf-8"))
    profile = resolve_model_profile(
        report["capability_model"], report["device_model"], report["firmware_version"]
    )
    assert profile is not None
    by_key = {f.key: f for f in profile.fields}

    # Reboot timing calibration check against empirical 57.75s return
    reboot_sec = float(report["reboot_return_sec"])
    assert 0.0 < reboot_sec < AppConstants.HW_REBOOT_EXPECTED_OFFLINE_SEC
    assert abs(AppConstants.HW_REBOOT_ESTIMATED_PAUSE_SEC - reboot_sec) <= 5.0

    # Every H0b field's accepted values pass validate_field_value; coerced values fail closed!
    for summary in report["field_summaries"]:
        fkey = str(summary["field_key"])
        if fkey == "system.time_sync":
            continue
        assert fkey in by_key, f"H0b verified field missing from registry: {fkey}"
        field = by_key[fkey]
        assert field.apply.value == summary["apply_mode"]
        assert field.settle_schedule[0] == float(summary["recommended_settle_sec"])
        for accepted in summary["accepted_values"]:
            assert validate_field_value(field, accepted) is True, (
                f"Registry rejected H0b-accepted value {accepted!r} for {fkey}"
            )
        for coerced in summary["coerced_entries"]:
            cand = coerced["candidate"]
            assert validate_field_value(field, cand) is False, (
                f"Registry failed to reject H0b-coerced candidate {cand!r} for {fkey}"
            )

    # PII scanner allows 4-part firmware versions while flagging raw IP/MAC/IMEI/ICCID
    assert scan_fixture_hygiene({"FWVersion": "4.6.24.5", "Model": "T18185-A"}) == []
    assert len(scan_fixture_hygiene({"Note": "192.168.1.3"})) > 0
    assert len(scan_fixture_hygiene({"Note": "9C:A3:A9:A0:21:C7"})) > 0


@pytest.mark.unit
async def test_phase_h3_rbac_all_tiers_durations_noop_hash_cooldown_and_fw_invalidation(
    tmp_path: Path,
) -> None:
    """Covers viewer RBAC across all tiers, duration fields, failure-only cooldown & FW bump."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(b"H" * AppConstants.VAULT_KEY_BYTES)
    cam_repo.upsert(
        CameraRecord(
            id="c50",
            name="50ft Road",
            device_id="6233744713",
            channel=0,
            username="admin",
            password_enc=vault.encrypt("pw"),
            timezone="Asia/Kolkata",
        )
    )
    admin = AuthPrincipal("u_adm", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u_vw", "viewer", UserRole.VIEWER, "cookie")
    clock = _FixedClock()
    ipc = _FixtureIpc()
    svc = HardwareSettingsService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        ipc_client=ipc,
        clock_sync_checker=_VerifiedClockChecker(),
        clock=clock,
        retry_cooldown_sec=5.0,
    )

    # 1. Initial live load -> version 1; no-op live refresh keeps version == 1 (content_hash!)
    st1 = await svc.get_hardware_state(admin, "c50", refresh=True)
    assert st1.settings_version == 1
    assert st1.supported_for_edit is True
    st2 = await svc.get_hardware_state(admin, "c50", refresh=True)
    assert st2.settings_version == 1

    # 2. Viewer RBAC across ALL risk tiers (safe, disruptive, destructive) & all HwAction keys
    for field_key, val in (
        ("alarm.siren_duration_sec", 30),  # safe
        ("alarm.siren_enabled", True),  # disruptive
        ("system.network_mode", "Wifi"),  # destructive
    ):
        with pytest.raises(AuthorizationError):
            await svc.apply_patch(
                viewer, "c50", expected_version=1, fields={field_key: val}
            )
    for action_key in HW_ACTION_REGISTRY:
        with pytest.raises(AuthorizationError):
            await svc.execute_action(
                viewer, "c50", action_key, confirm="FORMAT", sections=["DeviceInfo"]
            )
    with pytest.raises(AuthorizationError):
        await svc.sync_time(viewer, "c50")

    # Viewer state hides MAC/IP and exposes only admin-gated action descriptors
    v_state = await svc.get_hardware_state(viewer, "c50", refresh=False)
    assert v_state.mac_address is None
    assert v_state.carrier_or_local_ip is None
    assert v_state.signal_strength is None
    assert all(a.min_role == UserRole.ADMIN.value for a in v_state.actions)
    assert any(f.risk == HwRiskTier.DISRUPTIVE.value for f in v_state.fields)

    # 3. Blocked system.network_mode -> REJECTED with ZERO transport calls & ZERO version bump
    calls_before = len(ipc.calls)
    blk = await svc.apply_patch(
        admin, "c50", expected_version=1, fields={"system.network_mode": "Wifi"}
    )
    assert len(ipc.calls) == calls_before
    assert blk.settings_version == 1
    assert blk.results[0].status == FieldStatus.REJECTED

    # 4. Siren & White Light duration round-trip + zero cooldown after success!
    ok1 = await svc.apply_patch(
        admin,
        "c50",
        expected_version=1,
        fields={"alarm.siren_duration_sec": 30, "alarm.white_light_duration_sec": 60},
        source_ip="192.168.86.10",
    )
    assert [r.status for r in ok1.results] == [FieldStatus.APPLIED, FieldStatus.APPLIED]
    assert ok1.settings_version == 2
    # Immediate follow-up save at exact same clock.mono succeeds (failure-only cooldown!)
    ok2 = await svc.apply_patch(
        admin,
        "c50",
        expected_version=2,
        fields={"alarm.siren_duration_sec": 120, "alarm.white_light_duration_sec": 10},
    )
    assert ok2.settings_version == 3
    assert [r.value for r in ok2.results] == [120, 10]
    # Invalid duration value rejected with zero transport calls
    calls_pre_inv = len(ipc.calls)
    inv = await svc.apply_patch(
        admin, "c50", expected_version=3, fields={"alarm.siren_duration_sec": 15}
    )
    assert len(ipc.calls) == calls_pre_inv
    assert inv.results[0].status == FieldStatus.REJECTED

    # 5. Failure activates Retry-After cooldown -> next call raises 503 HardwareBusyError
    ipc.next_status = "busy"
    fail_r = await svc.apply_patch(
        admin, "c50", expected_version=3, fields={"alarm.siren_duration_sec": 10}
    )
    assert fail_r.results[0].status == FieldStatus.BUSY
    with pytest.raises(HardwareBusyError) as exc_info:
        await svc.apply_patch(
            admin, "c50", expected_version=3, fields={"alarm.siren_duration_sec": 10}
        )
    assert exc_info.value.retry_after_sec >= 1

    # Advance past cooldown and simulate FWVersion bump -> auto-invalidates cache & fails closed
    clock.mono += 10.0
    cap_ipcam = ipc.cap_reply["IPCam"]
    assert isinstance(cap_ipcam, dict)
    dev_info = cap_ipcam["DeviceInfo"]
    assert isinstance(dev_info, dict)
    dev_info["FWVersion"] = "4.6.25.0"
    upgraded = await svc.get_hardware_state(admin, "c50", refresh=True)
    assert upgraded.firmware_version == "4.6.25.0"
    assert upgraded.supported_for_edit is False
    assert upgraded.read_only_notice is not None and "read-only" in upgraded.read_only_notice
    calls_pre_ro = len(ipc.calls)
    ro_patch = await svc.apply_patch(
        admin,
        "c50",
        expected_version=upgraded.settings_version,
        fields={"alarm.siren_duration_sec": 30},
    )
    assert len(ipc.calls) == calls_pre_ro
    assert ro_patch.results[0].status == FieldStatus.REJECTED
