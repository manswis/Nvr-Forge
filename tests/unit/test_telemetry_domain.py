"""Exhaustive unit tests for pure Phase T1 Telemetry domain logic."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.enums import CameraEventType
from app.domain.errors import ValidationError
from app.domain.models import EventEntry
from app.domain.telemetry import (
    DailyCameraVolume,
    IncidentNoteRecord,
    IncidentRecord,
    TelemetrySampleRow,
    align_samples_grid,
    bucket_utc_floor,
    build_incidents_and_ladder,
    compute_availability_pct,
    compute_bitrate_quantiles,
    evaluate_alert_rules,
    format_bucket_utc,
    project_storage_days_left,
)


@pytest.mark.unit
def test_bucket_floor_availability_and_bitrate_quantiles() -> None:
    """Covers bucket rounding, idle exclusion, empty sets, and p10/p90 bounds."""
    with pytest.raises(ValidationError):
        bucket_utc_floor(datetime.now(tz=UTC), bucket_sec=0)

    dt = datetime(2026, 12, 28, 12, 7, 45, tzinfo=UTC)
    floored = bucket_utc_floor(dt)
    assert format_bucket_utc(floored) == "2026-12-28T12:05:00Z"

    # All idle -> 100% availability and 0 quantiles
    assert compute_availability_pct(["idle", "idle"]) == 100.0
    assert compute_bitrate_quantiles([0.0, 0.0], ["idle", "idle"]) == (0.0, 0.0)

    # Mixed states: idle excluded from denominator
    states = ["idle", "rec", "rec", "missed", "gap"]
    assert compute_availability_pct(states) == 50.0
    bitrates = [0.0, 500.0, 1000.0, 0.0, 0.0]
    p10, p90 = compute_bitrate_quantiles(bitrates, states)
    assert (p10, p90) == (500.0, 1000.0)


@pytest.mark.unit
def test_align_samples_grid_and_host_metrics() -> None:
    """Covers invalid bucket_count, sparse sample filling, and host row alignment."""
    end_dt = datetime(2026, 12, 28, 12, 10, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        align_samples_grid([], ["cam_1"], end_dt, bucket_count=0)

    samples = [
        TelemetrySampleRow(
            ts_bucket_utc="2026-12-28T12:05:00Z",
            camera_id="cam_1",
            state="rec",
            bitrate_kbps=950.123,
            fps=15.0,
            loss_pct=0.25,
            signal_dbm=-85.0,
        ),
        TelemetrySampleRow(
            ts_bucket_utc="2026-12-28T12:10:00Z",
            camera_id="__host__",
            state="host",
            disk_write_p95_ms=22.0,
            cpu_pct=19.0,
            ai_p95_ms=None,
            dropped_frames=2,
        ),
    ]
    keys, cam_map, host = align_samples_grid(samples, ["cam_1"], end_dt, bucket_count=2)
    assert keys == ("2026-12-28T12:05:00Z", "2026-12-28T12:10:00Z")
    assert cam_map["cam_1"].states == ("rec", "idle")
    assert cam_map["cam_1"].bitrates_kbps == (950.12, 0.0)
    assert cam_map["cam_1"].signal_dbms == (-85.0, None)
    assert host.disk_write_p95_ms == (None, 22.0)
    assert host.dropped_frames == (0, 2)


@pytest.mark.unit
def test_evaluate_alert_rules_all_ok_and_all_firing() -> None:
    """Tests both threshold boundaries (just OK vs strictly firing) and optional signal rule."""
    ok_rules = evaluate_alert_rules(
        max_offline_min=5,
        free_gb=10.0,
        floor_gb=10.0,
        disk_write_p95_ms=100.0,
        ai_p95_ms=None,
        dropped_frames_last=3,
        coverage_24h_pct=95.0,
        min_signal_dbm=None,
    )
    assert len(ok_rules) == 6
    assert all(not r.firing for r in ok_rules)

    firing_rules = evaluate_alert_rules(
        max_offline_min=10,
        free_gb=9.5,
        floor_gb=10.0,
        disk_write_p95_ms=140.0,
        ai_p95_ms=42.0,
        dropped_frames_last=4,
        coverage_24h_pct=90.0,
        min_signal_dbm=-105.0,
    )
    assert len(firing_rules) == 7
    assert all(r.firing for r in firing_rules)


@pytest.mark.unit
def test_build_incidents_and_ladder_all_branches_and_projection() -> None:
    """Covers empty keys, inferred stages (auth/stall/off/gap), recorder override, ack, and days left."""
    assert build_incidents_and_ladder((), {}, (), {}, {}) == ()

    keys = (
        "2026-12-28T10:00:00Z",
        "2026-12-28T10:05:00Z",
        "2026-12-28T10:10:00Z",
        "2026-12-28T10:15:00Z",
        "2026-12-28T10:20:00Z",
    )
    _, series_map, _ = align_samples_grid(
        [
            TelemetrySampleRow("2026-12-28T10:00:00Z", "c_auth", "off"),
            TelemetrySampleRow("2026-12-28T10:05:00Z", "c_auth", "rec"),
            TelemetrySampleRow("2026-12-28T10:00:00Z", "c_stall", "gap"),
            TelemetrySampleRow("2026-12-28T10:05:00Z", "c_stall", "rec"),
            TelemetrySampleRow("2026-12-28T10:15:00Z", "c_live", "missed"),
            TelemetrySampleRow("2026-12-28T10:20:00Z", "c_live", "missed"),
        ],
        ["c_auth", "c_stall", "c_live"],
        datetime(2026, 12, 28, 10, 20, 0, tzinfo=UTC),
        bucket_count=5,
    )
    events = [
        EventEntry(1, "2026-12-28T10:01:00Z", "c_auth", CameraEventType.AUTH_FAILED.value, "bad pw"),
        EventEntry(2, "2026-12-28T10:01:00Z", "c_stall", CameraEventType.STALL_2X_SEGMENT.value, ""),
    ]
    persisted = {
        "c_live:2026-12-28T10:15:00Z": IncidentRecord(
            incident_key="c_live:2026-12-28T10:15:00Z",
            camera_id="c_live",
            started_at_utc="2026-12-28T10:15:00Z",
            failed_stage=1,
            diagnosed=True,
            cause="TCP 554 refused",
            ack_at_utc="2026-12-28T10:18:00Z",
            ack_by="admin",
        )
    }
    notes: dict[str, tuple[IncidentNoteRecord, ...]] = {
        "c_live:2026-12-28T10:15:00Z": (
            IncidentNoteRecord(
                1, "c_live:2026-12-28T10:15:00Z", "2026-12-28T10:19:00Z", "admin", "Checked"
            ),
        )
    }
    incs = build_incidents_and_ladder(keys, series_map, events, persisted, notes)
    by_cam = {item.camera_id: item for item in incs}

    assert by_cam["c_auth"].failed_stage == 2
    assert by_cam["c_auth"].ongoing is False
    assert by_cam["c_stall"].failed_stage == 3
    assert by_cam["c_stall"].title == "Recording gap"
    assert by_cam["c_live"].ongoing is True
    assert by_cam["c_live"].diagnosed is True
    assert by_cam["c_live"].failed_stage == 1
    assert by_cam["c_live"].lost_minutes == 10
    assert by_cam["c_live"].ack_by == "admin"
    assert len(by_cam["c_live"].notes) == 1

    # Direct _infer_stage_from_events branches (unrelated event -> off vs gap)
    from app.domain.telemetry import _infer_stage_from_events

    unrelated = [EventEntry(3, "2026-12-28T10:01:00Z", "c", CameraEventType.ONLINE.value, "")]
    assert _infer_stage_from_events(["off"], unrelated) == 0
    assert _infer_stage_from_events(["gap"], []) == 3

    # Storage projection edge cases (empty, 0B/day, positive rate)
    assert project_storage_days_left(100, 10, []) == (0.0, None)
    assert project_storage_days_left(100, 10, [DailyCameraVolume("2026-12-28", "c1", 0)]) == (
        0.0,
        None,
    )
    gb = 1024**3
    rate, days = project_storage_days_left(
        50 * gb,
        10 * gb,
        [DailyCameraVolume("2026-12-28", "c1", 4 * gb)],
    )
    assert rate == 4.0
    assert days == 10.0
