"""Pure domain specification and restore-strategy logic for Phase H0b write-probing.

Architectural Layer: Domain Core (zero disk, network, or framework I/O).
Safety Invariants:
- ``NetworkMode`` and ``ResetDefault`` are structurally excluded from H0b sweeps.
- Audible/flashing fields (siren, white light) are marked ``audible=True`` and
  excluded unless explicitly opted in during a supervised on-site run.
- Clock fields use ``restore_strategy="resync_clock"`` so restoration always
  re-syncs to current NVR UTC rather than replaying a stale snapshot timestamp.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.config import AppConstants
from app.domain.errors import ValidationError

RestoreStrategy = Literal["replay", "resync_clock"]

_FORBIDDEN_WRITE_KEYS: frozenset[str] = frozenset({"networkmode", "resetdefault", "format"})


@dataclass(frozen=True, slots=True)
class WriteProbeFieldSpec:
    """Declarative specification for one controlled H0b write-probe field."""

    key: str
    query_node: str
    read_path: tuple[str, ...]
    write_path: tuple[str, ...]
    candidates: tuple[object, ...]
    restore_strategy: RestoreStrategy
    audible: bool = False


@dataclass(frozen=True, slots=True)
class CandidateProbeOutcome:
    """Measured result of writing one candidate value and polling read-back settle."""

    candidate: object
    accepted: bool
    readback_value: object | None
    matched_exact: bool
    coerced: bool
    settle_sec: float | None
    write_reply: dict[str, object]
    error: str | None = None


@dataclass(frozen=True, slots=True)
class FieldProbeSummary:
    """Aggregated H0b write-probe findings for a single camera field."""

    field_key: str
    original_value: object
    restore_strategy: RestoreStrategy
    audible: bool
    outcomes: tuple[CandidateProbeOutcome, ...]
    accepted_values: tuple[object, ...]
    coerced_entries: tuple[dict[str, object], ...]
    recommended_settle_sec: float | None
    apply_mode: Literal["live", "coerced_or_reboot", "unsupported"]
    restored_ok: bool


DEFAULT_H0B_FIELD_SPECS: tuple[WriteProbeFieldSpec, ...] = (
    WriteProbeFieldSpec(
        key="mode.led_enabled",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "LedEnabled"),
        write_path=("ModeSetting", "LedEnabled"),
        candidates=(False, True),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="mode.ir_cut_filter",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "IRCutFilterMode"),
        write_path=("ModeSetting", "IRCutFilterMode"),
        candidates=("smart", "auto", "daylight", "night", "ir", "fullcolor", "light"),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="mode.convenient_setting",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "ConvenientSetting"),
        write_path=("ModeSetting", "ConvenientSetting"),
        candidates=("outside", "inside", "indoor", "outdoor"),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="mode.audio_output_volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AudioOutputVolume"),
        write_path=("ModeSetting", "AudioVolume", "AudioOutputVolume"),
        candidates=(0, 50, 100),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="mode.audio_input_volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AudioInputVolume"),
        write_path=("ModeSetting", "AudioVolume", "AudioInputVolume"),
        candidates=(0, 50, 100),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="mode.alarm_volume",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "AudioVolume", "AlarmVolume"),
        write_path=("ModeSetting", "AudioVolume", "AlarmVolume"),
        candidates=(0, 50, 100),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="prompt.enabled",
        query_node="PromptSounds",
        read_path=("IPCam", "PromptSounds", "Enabled"),
        write_path=("PromptSounds", "Enabled"),
        candidates=(False, True),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="prompt.type",
        query_node="PromptSounds",
        read_path=("IPCam", "PromptSounds", "Type"),
        write_path=("PromptSounds", "Type"),
        candidates=("english", "chinese", "japanese", "invalid_probe"),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="alarm.motion_enabled",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "Enabled"),
        write_path=("AlarmSetting", "MotionDetection", "Enabled"),
        candidates=(False, True),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="alarm.sensitivity",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "SensitivityLevel"),
        write_path=("AlarmSetting", "MotionDetection", "SensitivityLevel"),
        candidates=("lowest", "low", "normal", "medium", "high", "highest"),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="alarm.humanoid_enabled",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "HumanoidDetection", "enable"),
        write_path=("AlarmSetting", "HumanoidDetection", "enable"),
        candidates=(True, False),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="video.flip_enabled",
        query_node="VideoManager",
        read_path=("IPCam", "videoManager", "flipEnabled"),
        write_path=("VideoManager", "flipEnabled"),
        candidates=(True, False),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="video.mirror_enabled",
        query_node="VideoManager",
        read_path=("IPCam", "videoManager", "mirrorEnabled"),
        write_path=("VideoManager", "mirrorEnabled"),
        candidates=(True, False),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="system.power_frequency",
        query_node="V2.System",
        read_path=("IPCam", "V2", "System", "PowerFrequency"),
        write_path=("V2", "System", "PowerFrequency"),
        candidates=(0, 50, 60),
        restore_strategy="replay",
    ),
    WriteProbeFieldSpec(
        key="system.time_sync",
        query_node="SystemOperation.TimeSync",
        read_path=("IPCam", "SystemOperation", "TimeSync"),
        write_path=("SystemOperation", "TimeSync"),
        candidates=("__RESYNC_NOW__",),
        restore_strategy="resync_clock",
    ),
    WriteProbeFieldSpec(
        key="alarm.siren_enabled",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "MotionWarningTone"),
        write_path=("AlarmSetting", "MotionDetection", "MotionWarningTone"),
        candidates=(True, False),
        restore_strategy="replay",
        audible=True,
    ),
    WriteProbeFieldSpec(
        key="alarm.white_light_enabled",
        query_node="AlarmSetting.MotionDetection",
        read_path=("IPCam", "AlarmSetting", "MotionDetection", "LightAlarm", "Enabled"),
        write_path=("AlarmSetting", "MotionDetection", "LightAlarm", "Enabled"),
        candidates=(True, False),
        restore_strategy="replay",
        audible=True,
    ),
)


def assert_safe_probe_specs(specs: Sequence[WriteProbeFieldSpec]) -> None:
    """Validate that no H0b spec targets forbidden stranding or destructive nodes."""
    seen: set[str] = set()
    for spec in specs:
        if spec.key in seen:
            raise ValidationError(f"Duplicate H0b probe spec key: {spec.key!r}")
        seen.add(spec.key)
        if not spec.read_path or not spec.write_path or not spec.candidates:
            raise ValidationError(f"Incomplete H0b probe spec: {spec.key!r}")
        for segment in spec.write_path:
            if segment.strip().lower() in _FORBIDDEN_WRITE_KEYS:
                raise ValidationError(
                    f"Forbidden destructive/stranding write path segment {segment!r} in {spec.key}"
                )


def filter_probe_specs(
    specs: Sequence[WriteProbeFieldSpec],
    *,
    allow_audible: bool,
    only_keys: frozenset[str] | None = None,
) -> tuple[WriteProbeFieldSpec, ...]:
    """Select active H0b specs, gating audible/flashing fields and validating requested keys."""
    assert_safe_probe_specs(specs)
    known_keys = {spec.key for spec in specs}
    if only_keys is not None:
        unknown = sorted(only_keys - known_keys)
        if unknown:
            raise ValidationError(f"Unknown H0b field key(s): {', '.join(unknown)}")
    selected: list[WriteProbeFieldSpec] = []
    for spec in specs:
        if only_keys is not None and spec.key not in only_keys:
            continue
        if spec.audible and not allow_audible:
            continue
        selected.append(spec)
    return tuple(selected)


def extract_nested_value(reply: dict[str, object], path: tuple[str, ...]) -> tuple[bool, object]:
    """Traverse *reply* along *path*, returning ``(found, value)``."""
    cursor: object = reply
    for key in path:
        if not isinstance(cursor, dict) or key not in cursor:
            return (False, None)
        cursor = cursor[key]
    return (True, cursor)


def build_nested_patch(path: tuple[str, ...], value: object) -> dict[str, object]:
    """Build a nested ``IPCam`` patch dictionary from *path* and leaf *value*."""
    if not path:
        raise ValidationError("Write path must not be empty")
    result: object = value
    for segment in reversed(path):
        result = {segment: result}
    assert isinstance(result, dict)
    return result


def build_time_sync_value(
    original_value: object,
    *,
    now_epoch_sec: float,
) -> dict[str, object]:
    """Construct a fresh ``SystemOperation.TimeSync`` payload anchored to *now_epoch_sec*."""
    epoch_str = str(int(now_epoch_sec))
    payload: dict[str, object] = {
        "UTCTime": epoch_str,
        "LocalTime": epoch_str,
    }
    if isinstance(original_value, dict) and "TimeZone" in original_value:
        payload["TimeZone"] = original_value["TimeZone"]
    return payload


def build_restore_patch(
    spec: WriteProbeFieldSpec,
    original_value: object,
    *,
    now_epoch_sec: float,
) -> dict[str, object]:
    """Build the ``IPCam`` restore patch honoring *spec.restore_strategy*."""
    if spec.restore_strategy == "resync_clock":
        value: object = build_time_sync_value(original_value, now_epoch_sec=now_epoch_sec)
    else:
        value = original_value
    return build_nested_patch(spec.write_path, value)


def values_match(spec: WriteProbeFieldSpec, expected: object, actual: object) -> bool:
    """Compare written *expected* value to read-back *actual* (clock- & bool-aware)."""
    if spec.restore_strategy == "resync_clock":
        if not isinstance(expected, dict) or not isinstance(actual, dict):
            return False
        try:
            exp_ts = int(str(expected.get("UTCTime", "")))
            act_ts = int(str(actual.get("UTCTime", "")))
        except ValueError:
            return False
        if abs(act_ts - exp_ts) > AppConstants.HW_PROBE_CLOCK_MATCH_TOLERANCE_SEC:
            return False
        return "TimeZone" not in expected or actual.get("TimeZone") == expected["TimeZone"]
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual
    return actual == expected


def is_write_reply_accepted(reply: dict[str, object]) -> bool:
    """Return ``True`` when an IPCam 2.1.0 ``Method='set'`` reply indicates acceptance."""
    p2pk_res = reply.get("_p2pk_result")
    if isinstance(p2pk_res, int) and p2pk_res != AppConstants.P2PK_RESULT_OK:
        return False
    option = reply.get("option")
    return not (
        isinstance(option, str) and option.strip().lower() in ("failed", "error", "denied")
    )


def summarize_field_outcomes(
    spec: WriteProbeFieldSpec,
    original_value: object,
    outcomes: Sequence[CandidateProbeOutcome],
    *,
    restored_ok: bool,
) -> FieldProbeSummary:
    """Summarize candidate probe results into accepted enums, coercions, and settle timing."""
    accepted_values: list[object] = []
    coerced_entries: list[dict[str, object]] = []
    settle_samples: list[float] = []
    any_accepted = False
    for out in outcomes:
        if out.accepted:
            any_accepted = True
        if out.matched_exact:
            accepted_values.append(out.candidate)
            if out.settle_sec is not None:
                settle_samples.append(out.settle_sec)
        elif out.coerced:
            coerced_entries.append(
                {"candidate": out.candidate, "readback_value": out.readback_value}
            )

    if accepted_values:
        apply_mode: Literal["live", "coerced_or_reboot", "unsupported"] = "live"
    elif any_accepted:
        apply_mode = "coerced_or_reboot"
    else:
        apply_mode = "unsupported"

    return FieldProbeSummary(
        field_key=spec.key,
        original_value=original_value,
        restore_strategy=spec.restore_strategy,
        audible=spec.audible,
        outcomes=tuple(outcomes),
        accepted_values=tuple(accepted_values),
        coerced_entries=tuple(coerced_entries),
        recommended_settle_sec=max(settle_samples) if settle_samples else None,
        apply_mode=apply_mode,
        restored_ok=restored_ok,
    )


def validate_snapshot_document(doc: object) -> dict[str, object]:
    """Validate a persisted H0b pre-probe snapshot JSON object before restoration."""
    if not isinstance(doc, dict):
        raise ValidationError("H0b snapshot must be a JSON object")
    if doc.get("schema_version") != AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported H0b snapshot schema_version={doc.get('schema_version')!r}"
        )
    fields = doc.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise ValidationError("H0b snapshot must contain a non-empty 'fields' mapping")
    for key, entry in fields.items():
        if not isinstance(entry, dict) or "restore_strategy" not in entry:
            raise ValidationError(f"Malformed H0b snapshot entry for field {key!r}")
        if entry["restore_strategy"] not in ("replay", "resync_clock"):
            raise ValidationError(
                f"Invalid restore_strategy {entry['restore_strategy']!r} for {key!r}"
            )
    return doc
