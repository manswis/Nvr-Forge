"""Exhaustive unit tests for pure Phase H0b write-probe spec & restore domain logic."""

from __future__ import annotations

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.domain.hw_probe_spec import (
    DEFAULT_H0B_FIELD_SPECS,
    CandidateProbeOutcome,
    WriteProbeFieldSpec,
    assert_safe_probe_specs,
    build_nested_patch,
    build_restore_patch,
    build_time_sync_value,
    extract_nested_value,
    filter_probe_specs,
    is_write_reply_accepted,
    summarize_field_outcomes,
    validate_snapshot_document,
    values_match,
)


@pytest.mark.unit
def test_default_specs_are_safe_and_gate_audible_fields() -> None:
    """Default specs pass safety validation and exclude audible fields unless opted in."""
    assert_safe_probe_specs(DEFAULT_H0B_FIELD_SPECS)

    silent = filter_probe_specs(DEFAULT_H0B_FIELD_SPECS, allow_audible=False)
    all_specs = filter_probe_specs(DEFAULT_H0B_FIELD_SPECS, allow_audible=True)
    silent_keys = {s.key for s in silent}
    all_keys = {s.key for s in all_specs}

    assert "alarm.siren_enabled" not in silent_keys
    assert "alarm.white_light_enabled" not in silent_keys
    assert "alarm.siren_enabled" in all_keys
    assert "alarm.white_light_enabled" in all_keys

    subset = filter_probe_specs(
        DEFAULT_H0B_FIELD_SPECS,
        allow_audible=False,
        only_keys=frozenset({"mode.ir_cut_filter", "alarm.siren_enabled"}),
    )
    assert [s.key for s in subset] == ["mode.ir_cut_filter"]

    with pytest.raises(ValidationError, match="Unknown H0b field key"):
        filter_probe_specs(
            DEFAULT_H0B_FIELD_SPECS,
            allow_audible=False,
            only_keys=frozenset({"does.not.exist"}),
        )


@pytest.mark.unit
def test_assert_safe_probe_specs_rejects_duplicates_incomplete_and_forbidden() -> None:
    """Safety validator rejects duplicate keys, empty paths/candidates, and stranding nodes."""
    good = WriteProbeFieldSpec(
        key="k1",
        query_node="ModeSetting",
        read_path=("IPCam", "ModeSetting", "LedEnabled"),
        write_path=("ModeSetting", "LedEnabled"),
        candidates=(True,),
        restore_strategy="replay",
    )
    with pytest.raises(ValidationError, match="Duplicate"):
        assert_safe_probe_specs([good, good])

    incomplete = WriteProbeFieldSpec(
        key="k2",
        query_node="ModeSetting",
        read_path=(),
        write_path=("ModeSetting", "LedEnabled"),
        candidates=(True,),
        restore_strategy="replay",
    )
    with pytest.raises(ValidationError, match="Incomplete"):
        assert_safe_probe_specs([incomplete])

    for forbidden_seg in ("NetworkMode", "ResetDefault", "Format"):
        bad = WriteProbeFieldSpec(
            key="k3",
            query_node="V2.System",
            read_path=("IPCam", "V2", "System", forbidden_seg),
            write_path=("V2", "System", forbidden_seg),
            candidates=("Wifi",),
            restore_strategy="replay",
        )
        with pytest.raises(ValidationError, match="Forbidden destructive/stranding"):
            assert_safe_probe_specs([bad])


@pytest.mark.unit
def test_nested_extract_patch_and_restore_strategies() -> None:
    """Nested extraction, patching, replay restore, and resync_clock restore behave accurately."""
    reply: dict[str, object] = {"IPCam": {"ModeSetting": {"LedEnabled": True}}}
    assert extract_nested_value(reply, ("IPCam", "ModeSetting", "LedEnabled")) == (True, True)
    assert extract_nested_value(reply, ("IPCam", "ModeSetting", "Missing")) == (False, None)
    assert extract_nested_value(reply, ("IPCam", "ModeSetting", "LedEnabled", "Sub")) == (
        False,
        None,
    )

    assert build_nested_patch(("V2", "System", "PowerFrequency"), 50) == {
        "V2": {"System": {"PowerFrequency": 50}}
    }
    with pytest.raises(ValidationError, match="must not be empty"):
        build_nested_patch((), 1)

    replay_spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "mode.led_enabled")
    assert build_restore_patch(replay_spec, False, now_epoch_sec=1_800_000_000.0) == {
        "ModeSetting": {"LedEnabled": False}
    }

    clock_spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "system.time_sync")
    restored_clock = build_restore_patch(
        clock_spec,
        {"TimeZone": 530, "UTCTime": "1700000000"},
        now_epoch_sec=1_800_000_123.9,
    )
    assert restored_clock == {
        "SystemOperation": {
            "TimeSync": {
                "UTCTime": "1800000123",
                "LocalTime": "1800000123",
                "TimeZone": 530,
            }
        }
    }
    assert build_time_sync_value(None, now_epoch_sec=1_800_000_200.0) == {
        "UTCTime": "1800000200",
        "LocalTime": "1800000200",
    }


@pytest.mark.unit
def test_values_match_clock_bool_and_scalar_rules() -> None:
    """Value matcher enforces strict bool types and bounded clock-drift tolerance."""
    clock_spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "system.time_sync")
    bool_spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "mode.led_enabled")
    str_spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "mode.ir_cut_filter")

    assert values_match(
        clock_spec,
        {"UTCTime": "1800000100", "TimeZone": 530},
        {"UTCTime": "1800000102", "TimeZone": 530},
    )
    assert values_match(
        clock_spec,
        {"UTCTime": "1800000100"},
        {"UTCTime": "1800000100"},
    )
    assert not values_match(clock_spec, "not-a-dict", {"UTCTime": "1800000100"})
    assert not values_match(clock_spec, {"UTCTime": "bad"}, {"UTCTime": "1800000100"})
    assert not values_match(
        clock_spec,
        {"UTCTime": "1800000100", "TimeZone": 530},
        {"UTCTime": "1800000200", "TimeZone": 530},
    )
    assert not values_match(
        clock_spec,
        {"UTCTime": "1800000100", "TimeZone": 530},
        {"UTCTime": "1800000100", "TimeZone": -500},
    )

    assert values_match(bool_spec, True, True)
    assert not values_match(bool_spec, True, 1)
    assert not values_match(bool_spec, 0, False)
    assert values_match(str_spec, "smart", "smart")
    assert not values_match(str_spec, "smart", "auto")


@pytest.mark.unit
def test_write_reply_acceptance_and_outcome_summarization() -> None:
    """Reply acceptance detects errors; summary classifies live, coerced, and unsupported."""
    assert is_write_reply_accepted({"option": "success"}) is True
    assert is_write_reply_accepted({"_p2pk_result": AppConstants.P2PK_RESULT_OK}) is True
    unsupported_reply: dict[str, object] = {
        "_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE
    }
    assert is_write_reply_accepted(unsupported_reply) is False
    assert is_write_reply_accepted({"option": "failed"}) is False
    assert is_write_reply_accepted({"option": "error"}) is False

    spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "alarm.sensitivity")
    ok_reply: dict[str, object] = {"option": "success"}
    live_summary = summarize_field_outcomes(
        spec,
        "normal",
        [
            CandidateProbeOutcome("low", True, "low", True, False, 0.5, ok_reply),
            CandidateProbeOutcome("normal", True, "normal", True, False, None, ok_reply),
            CandidateProbeOutcome("medium", True, "normal", False, True, None, ok_reply),
        ],
        restored_ok=True,
    )
    assert live_summary.apply_mode == "live"
    assert live_summary.accepted_values == ("low", "normal")
    assert live_summary.coerced_entries == ({"candidate": "medium", "readback_value": "normal"},)
    assert live_summary.recommended_settle_sec == 0.5

    coerced_only = summarize_field_outcomes(
        spec,
        "normal",
        [CandidateProbeOutcome("medium", True, "normal", False, True, None, ok_reply)],
        restored_ok=True,
    )
    assert coerced_only.apply_mode == "coerced_or_reboot"
    assert coerced_only.recommended_settle_sec is None

    unsupported = summarize_field_outcomes(
        spec,
        "normal",
        [CandidateProbeOutcome("x", False, None, False, False, None, {"_p2pk_result": -70})],
        restored_ok=False,
    )
    assert unsupported.apply_mode == "unsupported"
    assert unsupported.restored_ok is False


@pytest.mark.unit
def test_validate_snapshot_document_positive_and_negative() -> None:
    """Snapshot validator accepts valid schema and rejects malformed documents."""
    valid = {
        "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
        "fields": {
            "mode.led_enabled": {
                "found": True,
                "original_value": True,
                "restore_strategy": "replay",
            },
            "system.time_sync": {
                "found": True,
                "original_value": {"TimeZone": 530, "UTCTime": "1796601371"},
                "restore_strategy": "resync_clock",
            },
        },
    }
    assert validate_snapshot_document(valid) is valid

    for bad in (
        "not-a-dict",
        {"schema_version": 999, "fields": {"a": {"restore_strategy": "replay"}}},
        {"schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION, "fields": {}},
        {"schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION, "fields": {"a": "bad"}},
        {
            "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
            "fields": {"a": {"restore_strategy": "bogus"}},
        },
    ):
        with pytest.raises(ValidationError):
            validate_snapshot_document(bad)
