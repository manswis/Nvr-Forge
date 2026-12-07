"""Exhaustive unit tests for HwField/HwAction registries, clock math, SNTP checker, and grace."""

from __future__ import annotations

import struct
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.config import AppConstants
from app.domain.enums import (
    ConnectionIndicator,
    HwRiskTier,
    RecordingIndicator,
    RecordingMode,
    UserRole,
    WorkerState,
)
from app.domain.errors import ValidationError
from app.domain.hw_registry import (
    HW_ACTION_REGISTRY,
    HW_MODEL_PROFILES,
    HwAction,
    compute_canonical_bundle_hash,
    compute_clock_drift_sec,
    compute_ipcam_timezone_code,
    redact_audit_value,
    resolve_model_profile,
    serialize_allowed_options,
    validate_field_value,
    validate_registry_integrity,
)
from app.domain.models import CameraRecord, WorkerTelemetry
from app.domain.schedule import compute_effective_state
from app.services.clock_sync import (
    SntpAndKernelClockSyncChecker,
    build_sntp_packet,
    parse_sntp_reply,
)


class _FakeClock:
    def __init__(self, epoch: int, mono: float = 100.0) -> None:
        self._epoch = epoch
        self._mono = mono

    def now_epoch_sec(self) -> int:
        return self._epoch

    def monotonic(self) -> float:
        return self._mono


@pytest.mark.unit
def test_registry_integrity_self_checks() -> None:
    """Default registry passes; invalid or unsafe field/action definitions fail fast."""
    validate_registry_integrity()

    # Forbidden factory_reset action
    bad_actions = dict(HW_ACTION_REGISTRY)
    bad_actions["factory_reset"] = HwAction(
        "factory_reset", "Reset", UserRole.ADMIN, None, 10.0, 0.0, HwRiskTier.DESTRUCTIVE, False
    )
    with pytest.raises(ValidationError, match="Forbidden stranding action"):
        validate_registry_integrity(actions=bad_actions)

    # Mismatched action key
    mismatch_actions = {"other": HW_ACTION_REGISTRY["reboot"]}
    with pytest.raises(ValidationError, match="Mismatched action key"):
        validate_registry_integrity(actions=mismatch_actions)

    # format_tf without FORMAT confirm token
    bad_fmt = dict(HW_ACTION_REGISTRY)
    bad_fmt["format_tf"] = replace(HW_ACTION_REGISTRY["format_tf"], confirm_token=None)
    with pytest.raises(ValidationError, match="FORMAT confirm_token"):
        validate_registry_integrity(actions=bad_fmt)

    base_profile = HW_MODEL_PROFILES[0]
    with pytest.raises(ValidationError, match="verified_fw"):
        validate_registry_integrity(profiles=[replace(base_profile, verified_fw=frozenset())])

    dup_field = base_profile.fields[0]
    with pytest.raises(ValidationError, match="Duplicate HwField key"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(dup_field, dup_field))])

    reset_field = replace(dup_field, key="bad.reset", write_path=("SystemOperation", "ResetDefault"))
    with pytest.raises(ValidationError, match="ResetDefault"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(reset_field,))])

    writable_net = replace(dup_field, key="system.network_mode", writable=True)
    with pytest.raises(ValidationError, match="must remain read-only"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(writable_net,))])

    no_allowed = replace(dup_field, allowed=None, writable=True)
    with pytest.raises(ValidationError, match="must define allowed"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(no_allowed,))])

    no_settle = replace(dup_field, settle_schedule=(), writable=True)
    with pytest.raises(ValidationError, match="settle_schedule"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(no_settle,))])

    neg_settle = replace(dup_field, settle_schedule=(-0.1,), writable=True)
    with pytest.raises(ValidationError, match="settle_schedule"):
        validate_registry_integrity(profiles=[replace(base_profile, fields=(neg_settle,))])


@pytest.mark.unit
def test_profile_resolution_field_validation_and_serialization() -> None:
    """Model/FW resolution fails closed and field validator enforces strict scalar types."""
    prof = resolve_model_profile("C3-Q-APS-4G", "T18185-A", "4.6.24.5")
    assert prof is not None and prof.capability_model == "C3-Q-APS-4G"
    assert resolve_model_profile(None, "T18185-A", "4.6.24.5") is prof
    assert resolve_model_profile("C3-Q-APS-4G", "T18185-A", "4.6.25.0") is None
    assert resolve_model_profile("UNKNOWN", "UNKNOWN", "4.6.24.5") is None
    assert resolve_model_profile(None, None, "4.6.24.5") is None
    assert resolve_model_profile("C3-Q-APS-4G", None, "") is None

    by_key = {f.key: f for f in prof.fields}
    vol = by_key["mode.audio_output_volume"]
    assert validate_field_value(vol, 0) is True
    assert validate_field_value(vol, 100) is True
    assert validate_field_value(vol, -1) is False
    assert validate_field_value(vol, 101) is False
    assert validate_field_value(vol, True) is False

    led = by_key["mode.led_enabled"]
    assert validate_field_value(led, True) is True
    assert validate_field_value(led, 1) is False

    sens = by_key["alarm.sensitivity"]
    assert validate_field_value(sens, "normal") is True
    assert validate_field_value(sens, "medium") is False

    freq = by_key["system.power_frequency"]
    assert validate_field_value(freq, 50) is True
    assert validate_field_value(freq, False) is False

    siren_dur = by_key["alarm.siren_duration_sec"]
    light_dur = by_key["alarm.white_light_duration_sec"]
    assert validate_field_value(siren_dur, 30) is True
    assert validate_field_value(siren_dur, 120) is True
    assert validate_field_value(siren_dur, 15) is False
    assert validate_field_value(light_dur, 60) is True
    assert validate_field_value(light_dur, "60") is False
    assert by_key["mode.alarm_volume"].section == "alerts"

    net = by_key["system.network_mode"]
    assert validate_field_value(net, "Wifi") is False

    assert serialize_allowed_options(None) is None
    assert serialize_allowed_options(vol.allowed) == {"kind": "range", "min": 0, "max": 100}
    assert serialize_allowed_options(led.allowed) == {"kind": "bool"}
    assert serialize_allowed_options(freq.allowed) == {"kind": "enum", "values": [0, 50, 60]}
    assert serialize_allowed_options(siren_dur.allowed) == {
        "kind": "enum",
        "values": [10, 30, 60, 120],
    }
    assert serialize_allowed_options(sens.allowed) == {
        "kind": "enum",
        "values": ["high", "highest", "low", "lowest", "normal"],
    }


@pytest.mark.unit
def test_timezone_dst_derivation_drift_hash_and_redaction() -> None:
    """Timezone code handles DST spring-forward/fall-back & half-hour zones; drift uses RTT/2."""
    assert compute_ipcam_timezone_code("Asia/Kolkata", datetime(2026, 6, 1, tzinfo=UTC)) == 530
    assert compute_ipcam_timezone_code("America/Toronto", datetime(2026, 1, 15, tzinfo=UTC)) == -500
    assert compute_ipcam_timezone_code("America/Toronto", datetime(2026, 3, 9, tzinfo=UTC)) == -400
    assert compute_ipcam_timezone_code("America/Toronto", datetime(2026, 11, 2, tzinfo=UTC)) == -500
    assert compute_ipcam_timezone_code("America/St_Johns", datetime(2026, 1, 15, tzinfo=UTC)) == -330
    with pytest.raises(ValidationError, match="Invalid IANA timezone"):
        compute_ipcam_timezone_code("Mars/Olympus", datetime(2026, 1, 15, tzinfo=UTC))

    # Half-RTT compensation: device=1000, nvr=1001, rtt=2.0 -> nvr - rtt/2 = 1000 -> drift=0.0
    assert compute_clock_drift_sec(1000, 1001.0, 2.0) == 0.0
    assert compute_clock_drift_sec(1010, 1000.0, -5.0) == 10.0

    h1 = compute_canonical_bundle_hash({"b": 2, "a": 1})
    h2 = compute_canonical_bundle_hash({"a": 1, "b": 2})
    assert h1 == h2
    assert redact_audit_value("MAC", "AA:BB:CC:DD:EE:FF") == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC


@pytest.mark.unit
async def test_sntp_codec_and_clock_sync_checker_fallbacks() -> None:
    """ClockSyncChecker verifies SNTP offset, wall-clock sanity, and adjtimex fallback."""
    pkt = build_sntp_packet()
    assert len(pkt) == AppConstants.HW_PROBE_SNTP_PACKET_BYTES

    t1 = 1_796_600_000.0
    t2 = 1_796_600_000.25
    t3 = 1_796_600_000.26
    t4 = 1_796_600_000.11
    delta = AppConstants.HW_PROBE_SNTP_NTP_EPOCH_DELTA
    raw = bytearray(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
    struct.pack_into(
        "!IIII",
        raw,
        32,
        int(t2) + delta,
        int((t2 - int(t2)) * (1 << 32)),
        int(t3) + delta,
        int((t3 - int(t3)) * (1 << 32)),
    )
    rtt, offset = parse_sntp_reply(bytes(raw), t1, t4)
    assert rtt == pytest.approx(0.10, abs=1e-3)
    assert offset == pytest.approx(0.20, abs=1e-3)

    with pytest.raises(ValidationError, match="Truncated"):
        parse_sntp_reply(b"\x00" * 8, t1, t4)
    with pytest.raises(ValidationError, match="zero timestamp"):
        parse_sntp_reply(bytes(AppConstants.HW_PROBE_SNTP_PACKET_BYTES), t1, t4)

    # 1. Wall-clock year sanity failure
    old_clk = _FakeClock(epoch=1_577_836_800)  # 2020-01-01
    res_old = await SntpAndKernelClockSyncChecker(clock=old_clk).check()
    assert res_old.verified is False and res_old.source == "wall_clock"

    valid_clk = _FakeClock(epoch=1_796_600_000)  # 2026-12-06
    # 2. SNTP verified within bounds
    res_ok = await SntpAndKernelClockSyncChecker(
        clock=valid_clk, sntp_query_fn=lambda: (0.05, -0.01)
    ).check()
    assert res_ok.verified is True and res_ok.source == "sntp"

    # 3. SNTP offset exceeds bound
    res_drift = await SntpAndKernelClockSyncChecker(
        clock=valid_clk, sntp_query_fn=lambda: (0.05, 8.5)
    ).check()
    assert res_drift.verified is False and res_drift.source == "sntp"

    # 4. SNTP fails -> adjtimex True / False / None
    def _fail_sntp() -> tuple[float, float]:
        raise OSError("network unreachable")

    res_k_ok = await SntpAndKernelClockSyncChecker(
        clock=valid_clk, sntp_query_fn=_fail_sntp, kernel_sync_fn=lambda: True
    ).check()
    assert res_k_ok.verified is True and res_k_ok.source == "adjtimex"

    res_k_unsync = await SntpAndKernelClockSyncChecker(
        clock=valid_clk, sntp_query_fn=_fail_sntp, kernel_sync_fn=lambda: False
    ).check()
    assert res_k_unsync.verified is False and res_k_unsync.source == "adjtimex"

    res_k_none = await SntpAndKernelClockSyncChecker(
        clock=valid_clk, sntp_query_fn=_fail_sntp, kernel_sync_fn=lambda: None
    ).check()
    assert res_k_none.verified is False and res_k_none.source == "unavailable"


@pytest.mark.unit
def test_persisted_expected_offline_grace_suppresses_false_rec_fault() -> None:
    """Persisted expected_offline_until_utc holds rebooting camera in STARTING/WAKING."""
    now_utc = datetime(2026, 12, 6, 12, 0, 30, tzinfo=UTC)
    cam_in_grace = CameraRecord(
        id="c1",
        name="50ft",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:x",
        recording_mode=RecordingMode.CONTINUOUS.value,
        expected_offline_until_utc="2026-12-06T12:01:30Z",
    )
    # Even with worker=None (container restarted mid-reboot!), grace avoids false FAULT!
    eff_grace = compute_effective_state(cam_in_grace, None, True, now_utc, 100.0)
    assert eff_grace.connection == ConnectionIndicator.WAKING
    assert eff_grace.recording == RecordingIndicator.STARTING

    # Expired grace resumes truthful FAULT immediately
    expired_utc = datetime(2026, 12, 6, 12, 2, 0, tzinfo=UTC)
    eff_exp = compute_effective_state(cam_in_grace, None, True, expired_utc, 100.0)
    assert eff_exp.connection == ConnectionIndicator.OFFLINE
    assert eff_exp.recording == RecordingIndicator.FAULT

    # Malformed timestamp safely fails closed to normal FAULT
    cam_bad = replace(cam_in_grace, expected_offline_until_utc="not-a-timestamp")
    eff_bad = compute_effective_state(cam_bad, None, True, now_utc, 100.0)
    assert eff_bad.recording == RecordingIndicator.FAULT

    # Early reconnect resumes normal LIVE + RECORDING immediately
    streaming = WorkerTelemetry(
        camera_id="c1",
        state=WorkerState.STREAMING,
        active_stream=1,
        dropped_frames=0,
        bytes_rx=1000,
        reconnect_attempts=0,
        pts_drift_warnings=0,
        recording_started_mono=90.0,
        last_segment_write_mono=95.0,
        mediamtx_recording=True,
    )
    eff_live = compute_effective_state(cam_in_grace, streaming, True, now_utc, 100.0)
    assert eff_live.connection == ConnectionIndicator.LIVE
    assert eff_live.recording == RecordingIndicator.RECORDING
