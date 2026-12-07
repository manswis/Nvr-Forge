"""Canonical backend HwField & HwAction registries, firmware resolver, and clock math.

Architectural Layer: Domain Core (zero external I/O imports).
Single Source of Truth: Allowed enums/ranges, settle schedules, apply modes,
risk tiers, and RBAC rules are derived directly from the H0b Verified Firmware
Schema Matrix. Unknown (model, firmware) combinations fail closed to read-only.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import AppConstants
from app.domain.enums import HwApplyMode, HwRiskTier, UserRole
from app.domain.errors import ValidationError
from app.domain.ipcam_sanitizer import sanitize_ipcam_payload

AllowedValues = frozenset[str] | frozenset[int] | frozenset[bool] | range | None

_BOOL_ALLOWED: frozenset[bool] = frozenset({False, True})
_H0B_LIVE_SETTLE: tuple[float, ...] = (0.0, 0.5)
_FORBIDDEN_ACTION_KEYS: frozenset[str] = frozenset({"factory_reset", "reset_default"})


@dataclass(frozen=True, slots=True)
class HwField:
    """Backend-enforced capability descriptor for one physical camera setting."""

    key: str
    section: str
    label: str
    query_node: str
    read_path: tuple[str, ...]
    write_path: tuple[str, ...]
    allowed: AllowedValues
    writable: bool
    apply: HwApplyMode
    settle_schedule: tuple[float, ...]
    risk: HwRiskTier
    min_role: UserRole
    sibling_group: str | None = None
    capability_flag: str | None = None


@dataclass(frozen=True, slots=True)
class HwAction:
    """Backend-enforced safety descriptor for a non-field hardware action."""

    key: str
    label: str
    min_role: UserRole
    confirm_token: str | None
    timeout_sec: float
    expected_offline_sec: float
    risk: HwRiskTier
    idempotent: bool


@dataclass(frozen=True, slots=True)
class HwModelProfile:
    """Verified hardware field schema bound to a camera model and firmware set."""

    capability_model: str
    device_model: str
    verified_fw: frozenset[str]
    fields: tuple[HwField, ...]


_C3_Q_APS_4G_FIELDS: tuple[HwField, ...] = (
    # --- Camera Alerts (TrueCloud App & Deterrence) ---
    HwField(
        key="alarm.motion_enabled",
        section="alerts",
        label="Motion Detection Alert",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "Enabled"),
        write_path=("AlarmSetting", "MotionDetection", "Enabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="alarm.sensitivity",
        section="alerts",
        label="Detection Sensitivity",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "SensitivityLevel"),
        write_path=("AlarmSetting", "MotionDetection", "SensitivityLevel"),
        allowed=frozenset({"lowest", "low", "normal", "high", "highest"}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="alarm.humanoid_enabled",
        section="alerts",
        label="Humanoid Detection",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "HumanoidDetection", "enable"),
        write_path=("AlarmSetting", "HumanoidDetection", "enable"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="alarm.siren_enabled",
        section="alerts",
        label="Siren Alarm",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "MotionWarningTone"),
        write_path=("AlarmSetting", "MotionDetection", "MotionWarningTone"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.DISRUPTIVE,
        min_role=UserRole.ADMIN,
        capability_flag="spAlarmSound",
    ),
    HwField(
        key="mode.alarm_volume",
        section="alerts",
        label="Siren Volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AlarmVolume"),
        write_path=("ModeSetting", "AudioVolume", "AlarmVolume"),
        allowed=range(101),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="spAlarmSound",
    ),
    HwField(
        key="alarm.siren_duration_sec",
        section="alerts",
        label="Siren Alarm Duration",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "Duration"),
        write_path=("AlarmSetting", "MotionDetection", "Duration"),
        allowed=frozenset({10, 30, 60, 120}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="spAlarmSound",
    ),
    HwField(
        key="alarm.white_light_enabled",
        section="alerts",
        label="White Light Alarm",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "LightAlarm", "Enabled"),
        write_path=("AlarmSetting", "MotionDetection", "LightAlarm", "Enabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.DISRUPTIVE,
        min_role=UserRole.ADMIN,
        capability_flag="spAlarmWhiteLight",
    ),
    HwField(
        key="alarm.white_light_duration_sec",
        section="alerts",
        label="White Light Duration",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "LightAlarm", "DurationSec"),
        write_path=("AlarmSetting", "MotionDetection", "LightAlarm", "DurationSec"),
        allowed=frozenset({10, 30, 60, 120}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="spAlarmWhiteLight",
    ),
    # --- Screen & Sound ---
    HwField(
        key="mode.ir_cut_filter",
        section="screen_sound",
        label="Night Vision Mode",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "IRCutFilterMode"),
        write_path=("ModeSetting", "IRCutFilterMode"),
        allowed=frozenset({"smart", "daylight", "night", "ir", "light"}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="mode.audio_output_volume",
        section="screen_sound",
        label="Speaker Volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AudioOutputVolume"),
        write_path=("ModeSetting", "AudioVolume", "AudioOutputVolume"),
        allowed=range(101),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="audioOutput",
    ),
    HwField(
        key="mode.audio_input_volume",
        section="screen_sound",
        label="Microphone Volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AudioInputVolume"),
        write_path=("ModeSetting", "AudioVolume", "AudioInputVolume"),
        allowed=range(101),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="audioInput",
    ),
    HwField(
        key="system.power_frequency",
        section="screen_sound",
        label="Anti-Flicker Frequency",
        query_node="V2.System",
        read_path=("IPCam", "V2", "System", "PowerFrequency"),
        write_path=("V2", "System", "PowerFrequency"),
        allowed=frozenset({0, 50, 60}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        capability_flag="antiFlicker",
    ),
    HwField(
        key="video.flip_enabled",
        section="screen_sound",
        label="Vertical Image Flip",
        query_node="VideoManager",
        read_path=("IPCam", "videoManager", "flipEnabled"),
        write_path=("videoManager", "flipEnabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        sibling_group="video_orientation",
    ),
    HwField(
        key="video.mirror_enabled",
        section="screen_sound",
        label="Horizontal Image Mirror",
        query_node="VideoManager",
        read_path=("IPCam", "videoManager", "mirrorEnabled"),
        write_path=("videoManager", "mirrorEnabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
        sibling_group="video_orientation",
    ),
    # --- Advanced Device Settings ---
    HwField(
        key="mode.led_enabled",
        section="advanced",
        label="Status Indicator LED",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "LedEnabled"),
        write_path=("ModeSetting", "LedEnabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="mode.convenient_setting",
        section="advanced",
        label="Scene Mode",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "ConvenientSetting"),
        write_path=("ModeSetting", "ConvenientSetting"),
        allowed=frozenset({"outside", "inside"}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="prompt.enabled",
        section="advanced",
        label="Device Voice Prompts",
        query_node="PromptSounds",
        read_path=("IPCam", "PromptSounds", "Enabled"),
        write_path=("PromptSounds", "Enabled"),
        allowed=_BOOL_ALLOWED,
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="prompt.type",
        section="advanced",
        label="Voice Prompt Language",
        query_node="PromptSounds",
        read_path=("IPCam", "PromptSounds", "Type"),
        write_path=("PromptSounds", "Type"),
        allowed=frozenset({"english", "chinese", "japanese"}),
        writable=True,
        apply=HwApplyMode.LIVE,
        settle_schedule=_H0B_LIVE_SETTLE,
        risk=HwRiskTier.SAFE,
        min_role=UserRole.ADMIN,
    ),
    HwField(
        key="system.network_mode",
        section="advanced",
        label="Network Mode",
        query_node="V2.System",
        read_path=("IPCam", "V2", "System", "NetworkMode"),
        write_path=("V2", "System", "NetworkMode"),
        allowed=None,
        writable=False,
        apply=HwApplyMode.LIVE,
        settle_schedule=(),
        risk=HwRiskTier.DESTRUCTIVE,
        min_role=UserRole.ADMIN,
    ),
)

HW_MODEL_PROFILES: tuple[HwModelProfile, ...] = (
    HwModelProfile(
        capability_model="C3-Q-APS-4G",
        device_model="T18185-A",
        verified_fw=frozenset({"4.6.24.5"}),
        fields=_C3_Q_APS_4G_FIELDS,
    ),
)

HW_ACTION_REGISTRY: dict[str, HwAction] = {
    "reboot": HwAction(
        key="reboot",
        label="Reboot Camera",
        min_role=UserRole.ADMIN,
        confirm_token=None,
        timeout_sec=AppConstants.HW_RPC_ACTION_TIMEOUT_SEC,
        expected_offline_sec=AppConstants.HW_REBOOT_EXPECTED_OFFLINE_SEC,
        risk=HwRiskTier.DISRUPTIVE,
        idempotent=False,
    ),
    "format_tf": HwAction(
        key="format_tf",
        label="Format TF Card",
        min_role=UserRole.ADMIN,
        confirm_token=AppConstants.HW_ACTION_FORMAT_CONFIRM_TOKEN,
        timeout_sec=AppConstants.HW_RPC_ACTION_TIMEOUT_SEC,
        expected_offline_sec=0.0,
        risk=HwRiskTier.DESTRUCTIVE,
        idempotent=False,
    ),
    "sync_time": HwAction(
        key="sync_time",
        label="Sync Device Time Now",
        min_role=UserRole.ADMIN,
        confirm_token=None,
        timeout_sec=AppConstants.HW_RPC_ACTION_TIMEOUT_SEC,
        expected_offline_sec=0.0,
        risk=HwRiskTier.SAFE,
        idempotent=True,
    ),
    "raw_inspect": HwAction(
        key="raw_inspect",
        label="Raw JSON Inspector (Read-Only)",
        min_role=UserRole.ADMIN,
        confirm_token=None,
        timeout_sec=AppConstants.HW_RPC_ACTION_TIMEOUT_SEC,
        expected_offline_sec=0.0,
        risk=HwRiskTier.SAFE,
        idempotent=True,
    ),
}


def validate_registry_integrity(
    profiles: Sequence[HwModelProfile] = HW_MODEL_PROFILES,
    actions: dict[str, HwAction] | None = None,
) -> None:
    """Self-check enforcing Rev 4 invariants on all registered HwField & HwAction records."""
    action_map = HW_ACTION_REGISTRY if actions is None else actions
    for action_key, action in action_map.items():
        if action_key.strip().lower() in _FORBIDDEN_ACTION_KEYS:
            raise ValidationError(f"Forbidden stranding action registered: {action_key!r}")
        if action.key != action_key:
            raise ValidationError(f"Mismatched action key {action_key!r} != {action.key!r}")
        if action_key == "format_tf" and (
            action.confirm_token != AppConstants.HW_ACTION_FORMAT_CONFIRM_TOKEN
        ):
            raise ValidationError("format_tf action must enforce server-side FORMAT confirm_token")

    for profile in profiles:
        if not profile.verified_fw:
            raise ValidationError(f"Model {profile.capability_model!r} must list verified_fw")
        seen_keys: set[str] = set()
        for field in profile.fields:
            if field.key in seen_keys:
                raise ValidationError(f"Duplicate HwField key {field.key!r}")
            seen_keys.add(field.key)
            if any(seg.lower() == "resetdefault" for seg in field.write_path):
                raise ValidationError(f"Forbidden ResetDefault field registered: {field.key!r}")
            if field.key == "system.network_mode" and field.writable:
                raise ValidationError("system.network_mode must remain read-only")
            if field.writable:
                if field.allowed is None:
                    raise ValidationError(f"Writable HwField {field.key!r} must define allowed")
                if not field.settle_schedule or any(d < 0.0 for d in field.settle_schedule):
                    raise ValidationError(
                        f"Writable HwField {field.key!r} must define non-empty settle_schedule"
                    )


def resolve_model_profile(
    capability_model: str | None,
    device_model: str | None,
    firmware_version: str | None,
    profiles: Sequence[HwModelProfile] = HW_MODEL_PROFILES,
) -> HwModelProfile | None:
    """Resolve H0b-verified profile for ``(model, firmware_version)``, or ``None`` (read-only)."""
    fw = (firmware_version or "").strip()
    cap_m = (capability_model or "").strip()
    dev_m = (device_model or "").strip()
    if not fw or (not cap_m and not dev_m):
        return None
    for profile in profiles:
        if fw not in profile.verified_fw:
            continue
        if cap_m == profile.capability_model or dev_m == profile.device_model:
            return profile
    return None


def validate_field_value(field: HwField, value: object) -> bool:
    """Strictly validate *value* against *field.allowed* (never conflating bool with int)."""
    allowed = field.allowed
    if not field.writable or allowed is None:
        return False
    if isinstance(allowed, range):
        return not isinstance(value, bool) and isinstance(value, int) and value in allowed
    if allowed == _BOOL_ALLOWED:
        return isinstance(value, bool)
    return any(type(value) is type(item) and value == item for item in allowed)


def serialize_allowed_options(allowed: AllowedValues) -> dict[str, object] | None:
    """Convert ``HwField.allowed`` into a JSON-serializable DTO descriptor for Tab 2."""
    if allowed is None:
        return None
    if isinstance(allowed, range):
        return {"kind": "range", "min": allowed.start, "max": allowed.stop - 1}
    if allowed == _BOOL_ALLOWED:
        return {"kind": "bool"}
    items = sorted(
        allowed,
        key=lambda item: (
            type(item).__name__,
            item if isinstance(item, int) else 0,
            str(item),
        ),
    )
    return {"kind": "enum", "values": items}


def compute_canonical_bundle_hash(snapshot: dict[str, object]) -> str:
    """Return deterministic SHA-256 hex digest of a hardware values snapshot."""
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_ipcam_timezone_code(tz_name: str, at_utc: datetime) -> int:
    """Derive signed IPCam ``TimeZone`` integer ``HH*100 + MM`` from IANA *tz_name* at *at_utc*."""
    try:
        tz = ZoneInfo(tz_name.strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(f"Invalid IANA timezone: {tz_name!r}") from exc
    offset = at_utc.astimezone(tz).utcoffset()
    if offset is None:  # pragma: no cover - ZoneInfo always defines utcoffset
        return 0
    total_minutes = int(offset.total_seconds() // AppConstants.SECONDS_PER_MINUTE)
    sign = -1 if total_minutes < 0 else 1
    abs_min = abs(total_minutes)
    hours, minutes = divmod(abs_min, AppConstants.MINUTES_PER_HOUR)
    return sign * (hours * 100 + minutes)


def compute_clock_drift_sec(
    device_utc_sec: int,
    nvr_utc_sec: float,
    rtt_sec: float = 0.0,
) -> float:
    """Return half-RTT-compensated clock drift ``device_utc - (nvr_utc - rtt/2)`` in seconds."""
    half_rtt = max(0.0, rtt_sec) / 2.0
    return round(float(device_utc_sec) - (nvr_utc_sec - half_rtt), 3)


def redact_audit_value(key: str, value: object) -> object:
    """Redact sensitive values via the canonical allowlist sanitizer before audit persistence."""
    sanitized = sanitize_ipcam_payload({key: value})
    if isinstance(sanitized, dict):
        return sanitized.get(key)
    return AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN  # pragma: no cover
