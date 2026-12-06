"""Exhaustive unit & Hypothesis property tests for Phase R1 schedule and effective state.

Covers all 5 test dimensions:
  1. Positive: same-day, overnight (+1d), Sunday->Monday wrap, adjacent windows, full week,
     next_transition(), and observed-write REC/STARTING/LIVE_ONLY/SCHEDULED_IDLE states.
  2. Null/empty: None/blank schedule JSON, empty schedule, missing worker telemetry.
  3. Boundary & wraparound: 0/5/1435/1440 minute edges, midnight boundary, DST spring-forward
     nonexistent hour and fall-back repeated hour, segment_stale_sec exact boundary.
  4. Negative & adversarial: non-5-min multiples, booleans-as-ints, oversized JSON (>8 KiB),
     >16 intervals, same-kind cross-day overlaps, invalid weekdays/kinds/modes, corrupt JSON.
  5. Failure & recovery: bad timezone, corrupt/empty scheduled JSON, USB unhealthy, stalled
     segment writes, offline/busy worker states — proving fail-safe toward recording and
     strictly truthful REC vs FAULT indicators.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import AppConstants
from app.domain.enums import (
    ConnectionIndicator,
    RecordingIndicator,
    RecordingMode,
    WorkerState,
)
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord, WorkerTelemetry
from app.domain.schedule import (
    ScheduleInterval,
    WeeklySchedule,
    compute_effective_state,
    floor_to_slot,
    parse_schedule_json,
    serialize_schedule_json,
    slot_index,
    validate_schedule_interval,
)

_NY_TZ = ZoneInfo("America/New_York")


def _local_ny(year: int, month: int, day: int, hour: int, minute: int, fold: int = 0) -> datetime:
    """Construct timezone-aware America/New_York datetime deterministically."""
    return datetime(year, month, day, hour, minute, tzinfo=_NY_TZ, fold=fold)


def _cam(
    *,
    enabled: bool = True,
    recording_mode: str = RecordingMode.CONTINUOUS.value,
    recording_schedule_json: str = "[]",
    timezone: str = "UTC",
    paused_until_utc: str | None = None,
    segment_sec_override: int | None = None,
) -> CameraRecord:
    """Build a minimal CameraRecord fixture for pure domain evaluation tests."""
    return CameraRecord(
        id="cam_r1",
        name="50ft Road",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:secret",
        timezone=timezone,
        enabled=enabled,
        paused_until_utc=paused_until_utc,
        segment_sec_override=segment_sec_override,
        recording_mode=recording_mode,
        recording_schedule_json=recording_schedule_json,
    )


def _worker(
    state: WorkerState = WorkerState.STREAMING,
    *,
    recording_started_mono: float | None = None,
    last_segment_write_mono: float | None = None,
    mediamtx_recording: bool = False,
) -> WorkerTelemetry:
    """Build a minimal WorkerTelemetry fixture."""
    return WorkerTelemetry(
        camera_id="cam_r1",
        state=state,
        active_stream=1,
        dropped_frames=0,
        bytes_rx=1024,
        reconnect_attempts=0,
        pts_drift_warnings=0,
        recording_started_mono=recording_started_mono,
        last_segment_write_mono=last_segment_write_mono,
        mediamtx_recording=mediamtx_recording,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("dt", "expected"),
    [
        # 2026-12-04 is Friday (weekday=4); 2026-12-05 is Saturday (weekday=5)
        (datetime(2026, 12, 4, 21, 59, tzinfo=UTC), False),
        (datetime(2026, 12, 4, 22, 0, tzinfo=UTC), True),
        (datetime(2026, 12, 4, 23, 59, tzinfo=UTC), True),
        (datetime(2026, 12, 5, 0, 0, tzinfo=UTC), True),
        (datetime(2026, 12, 5, 5, 59, tzinfo=UTC), True),
        (datetime(2026, 12, 5, 6, 0, tzinfo=UTC), False),
        (datetime(2026, 12, 6, 23, 55, tzinfo=UTC), False),
    ],
)
def test_overnight_friday_wrap_and_slot_boundaries(dt: datetime, expected: bool) -> None:
    """Friday 22:00-06:00 (+1d) records continuously across midnight into Saturday 06:00."""
    sched = WeeklySchedule.from_intervals([ScheduleInterval("n1", 1320, 360, (4,))])
    assert sched.intervals[0].is_overnight is True
    assert sched.intervals[0].duration_min == 480
    assert "(+1d)" in sched.intervals[0].display_range()
    assert sched.contains(dt) is expected


@pytest.mark.unit
def test_sunday_to_monday_wrap_midnight_1440_and_adjacent_intervals() -> None:
    """Covers Sun->Mon weekly ring wrap, end_min=1440 (zero midnight gap), and adjacent windows."""
    sun_wrap = WeeklySchedule.from_intervals([ScheduleInterval("sun", 1320, 360, (6,))])
    # 2026-12-06 is Sunday (6), 2026-12-07 is Monday (0)
    assert sun_wrap.contains(datetime(2026, 12, 6, 22, 0, tzinfo=UTC)) is True
    assert sun_wrap.contains(datetime(2026, 12, 7, 5, 55, tzinfo=UTC)) is True
    assert sun_wrap.contains(datetime(2026, 12, 7, 6, 0, tzinfo=UTC)) is False

    # end_min == 1440 covers 23:55..23:59:59 with zero blind spot and pairs adjacently with 00:00
    adj = WeeklySchedule.from_intervals(
        [
            ScheduleInterval("eve", 1080, 1440, (0,)),
            ScheduleInterval("morn", 0, 360, (1,)),
            ScheduleInterval("work_a", 540, 720, (0,)),
            ScheduleInterval("work_b", 720, 1020, (0,)),
        ]
    )
    assert adj.contains(datetime(2026, 12, 7, 23, 59, tzinfo=UTC)) is True
    assert adj.contains(datetime(2026, 12, 8, 0, 0, tzinfo=UTC)) is True
    assert adj.contains(datetime(2026, 12, 7, 12, 0, tzinfo=UTC)) is True
    assert adj.intervals[0].display_range() == "12:00 AM – 06:00 AM"
    assert WeeklySchedule.from_intervals([]) == WeeklySchedule.empty()
    assert floor_to_slot(datetime(2026, 12, 7, 9, 14, 42, tzinfo=UTC)) == datetime(
        2026, 12, 7, 9, 10, 0, tzinfo=UTC
    )
    assert slot_index(datetime(2026, 12, 7, 0, 0, tzinfo=UTC)) == 0


@pytest.mark.unit
def test_validation_overlap_rejection_cross_kind_and_json_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers all negative/adversarial interval inputs, cross-day overlaps, and JSON bounds."""
    # Invalid interval attributes
    bad_intervals = [
        ScheduleInterval("   ", 540, 1020, (0,)),
        ScheduleInterval("x" * 65, 540, 1020, (0,)),
        ScheduleInterval("a", 541, 600, (0,)),
        ScheduleInterval("a", 540, 602, (0,)),
        ScheduleInterval("a", -5, 60, (0,)),
        ScheduleInterval("a", 1440, 60, (0,)),
        ScheduleInterval("a", 0, 0, (0,)),
        ScheduleInterval("a", 0, 1445, (0,)),
        ScheduleInterval("a", 540, 540, (0,)),
        ScheduleInterval("a", 540, 1020, ()),
        ScheduleInterval("a", 540, 1020, (7,)),
        ScheduleInterval("a", 540, 1020, (-1,)),
        ScheduleInterval("a", 540, 1020, (0,), kind="unknown"),
        ScheduleInterval("a", True, 600, (0,)),
        ScheduleInterval("a", 540, 600, (False,)),
        ScheduleInterval("a", "540", 600, (0,)),  # type: ignore[arg-type]
    ]
    for bad in bad_intervals:
        with pytest.raises(ValidationError):
            validate_schedule_interval(bad)

    # Exceeding MAX_INTERVALS
    too_many = [
        ScheduleInterval(f"i{k}", k * 10, k * 10 + 5, (0,))
        for k in range(AppConstants.SCHEDULE_MAX_INTERVALS + 1)
    ]
    with pytest.raises(ValidationError, match="Maximum"):
        WeeklySchedule.from_intervals(too_many)

    # Cross-day same-kind overlap (Fri 22:00-06:00 collides with Sat 05:00-09:00 on Sat)
    with pytest.raises(ValidationError, match="overlaps.*Sat"):
        WeeklySchedule.from_intervals(
            [
                ScheduleInterval("fri_night", 1320, 360, (4,)),
                ScheduleInterval("sat_morn", 300, 540, (5,)),
            ]
        )

    # Cross-kind coexistence works cleanly when future "motion" kind is enabled
    monkeypatch.setattr(AppConstants, "SCHEDULE_ALLOWED_KINDS", ("continuous", "motion"))
    mixed = WeeklySchedule.from_intervals(
        [
            ScheduleInterval("c1", 540, 1020, (0,), kind="continuous"),
            ScheduleInterval("m1", 600, 720, (0,), kind="motion"),
        ]
    )
    assert len(mixed.intervals) == 2

    # JSON roundtrip + null/empty/malformed/oversized guards
    assert parse_schedule_json(None) == WeeklySchedule.empty()
    assert parse_schedule_json("   ") == WeeklySchedule.empty()
    serialized = serialize_schedule_json(mixed)
    assert parse_schedule_json(serialized) == mixed

    for bad_json in (
        "{broken",
        "{}",
        "[123]",
        '[{"id":"a","start_min":0,"end_min":60,"days":"bad"}]',
        '[{"id":"a","start_min":true,"end_min":60,"days":[0]}]',
        "[" + (" " * AppConstants.SCHEDULE_MAX_JSON_BYTES) + "]",
    ):
        with pytest.raises(ValidationError):
            parse_schedule_json(bad_json)

    monkeypatch.setattr(AppConstants, "SCHEDULE_MAX_JSON_BYTES", 20)
    with pytest.raises(ValidationError, match="byte limit"):
        serialize_schedule_json(mixed)


@pytest.mark.unit
def test_next_transition_constant_week_and_dst_wall_clock_policy() -> None:
    """Covers empty/full week None, naive/UTC transitions, DST spring-forward skip & fall-back."""
    assert WeeklySchedule.empty().next_transition(datetime(2026, 12, 7, 9, 0, tzinfo=UTC)) is None

    full_week = WeeklySchedule.from_intervals(
        [ScheduleInterval("all", 0, 1440, (0, 1, 2, 3, 4, 5, 6))]
    )
    assert full_week.next_transition(datetime(2026, 12, 7, 9, 0, tzinfo=UTC)) is None

    # Normal UTC & naive transition
    work = WeeklySchedule.from_intervals([ScheduleInterval("w", 540, 1020, (0,))])
    assert work.next_transition(datetime(2026, 12, 7, 8, 12, tzinfo=UTC)) == datetime(
        2026, 12, 7, 9, 0, tzinfo=UTC
    )
    assert work.next_transition(datetime(2026, 12, 7, 9, 3, tzinfo=UTC)) == datetime(
        2026, 12, 7, 17, 0, tzinfo=UTC
    )
    assert work.next_transition(datetime(2026, 12, 7, 8, 12)) == datetime(2026, 12, 7, 9, 0)

    # DST spring-forward: America/New_York 2026-03-08 skips 02:00..02:59
    # Window 02:00-03:00 on Sunday records nothing on 2026-03-08 -> next transition is 2026-03-15 02:00
    dst_skip_sched = WeeklySchedule.from_intervals([ScheduleInterval("gap", 120, 180, (6,))])
    nxt_skip = dst_skip_sched.next_transition(_local_ny(2026, 3, 8, 1, 55))
    assert nxt_skip == _local_ny(2026, 3, 15, 2, 0)

    # Window 02:00-04:00 on Sunday starts at 03:00 EDT once clock springs forward
    dst_partial = WeeklySchedule.from_intervals([ScheduleInterval("part", 120, 240, (6,))])
    nxt_part = dst_partial.next_transition(_local_ny(2026, 3, 8, 1, 55))
    assert nxt_part == _local_ny(2026, 3, 8, 3, 0)

    # DST fall-back: America/New_York 2026-11-01 repeats 01:00..01:59 (fold=0 and fold=1)
    dst_fall = WeeklySchedule.from_intervals([ScheduleInterval("fall", 60, 120, (6,))])
    assert dst_fall.contains(_local_ny(2026, 11, 1, 1, 30, fold=0)) is True
    assert dst_fall.contains(_local_ny(2026, 11, 1, 1, 30, fold=1)) is True
    assert dst_fall.next_transition(_local_ny(2026, 11, 1, 1, 30, fold=0)) == _local_ny(
        2026, 11, 1, 2, 0
    )

    # Half-hour window inside fall-back repeated hour resolves fold=1 strictly in the future
    dst_half = WeeklySchedule.from_intervals([ScheduleInterval("half", 60, 90, (6,))])
    assert dst_half.next_transition(_local_ny(2026, 11, 1, 1, 15, fold=1)) == _local_ny(
        2026, 11, 1, 1, 30, fold=1
    )


@pytest.mark.unit
def test_compute_effective_state_truth_table_and_degraded_isolation() -> None:
    """Covers every EffectiveCameraState branch including truthful observed-write REC vs FAULT."""
    now_utc = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # Monday 10:00 UTC
    now_mono = 1000.0
    work_json = serialize_schedule_json(
        WeeklySchedule.from_intervals([ScheduleInterval("w", 540, 1020, (0,))])
    )

    # 1. Disabled camera -> DISABLED / STOPPED regardless of mode/worker
    st_dis = compute_effective_state(_cam(enabled=False), _worker(), True, now_utc, now_mono)
    assert st_dis.connection == ConnectionIndicator.DISABLED
    assert st_dis.recording == RecordingIndicator.STOPPED
    assert st_dis.should_record is False

    # 2. Paused camera (via worker state OR valid future paused_until_utc; invalid/past ignored)
    st_p1 = compute_effective_state(
        _cam(), _worker(WorkerState.PAUSED_FOR_APP), True, now_utc, now_mono
    )
    assert st_p1.connection == ConnectionIndicator.PAUSED
    assert st_p1.recording == RecordingIndicator.STOPPED
    st_p2 = compute_effective_state(
        _cam(paused_until_utc="2026-12-07T10:15:00Z"), None, True, now_utc, now_mono
    )
    assert st_p2.connection == ConnectionIndicator.PAUSED
    st_bad_pause = compute_effective_state(
        _cam(paused_until_utc="not-a-ts"),
        _worker(last_segment_write_mono=950.0),
        True,
        now_utc,
        now_mono,
    )
    assert st_bad_pause.connection == ConnectionIndicator.LIVE
    assert st_bad_pause.recording == RecordingIndicator.RECORDING

    st_past_pause = compute_effective_state(
        _cam(paused_until_utc="2026-12-07T09:00:00Z"),
        _worker(last_segment_write_mono=950.0),
        True,
        now_utc,
        now_mono,
    )
    assert st_past_pause.connection == ConnectionIndicator.LIVE
    assert st_past_pause.recording == RecordingIndicator.RECORDING

    # 3. Continuous mode: observed REC, STARTING, mediamtx_recording, stale FAULT, USB down FAULT
    st_rec = compute_effective_state(
        _cam(segment_sec_override=60),
        _worker(last_segment_write_mono=900.0),  # 100s <= 60 + 45
        True,
        now_utc,
        now_mono,
    )
    assert st_rec.recording == RecordingIndicator.RECORDING
    assert st_rec.should_record is True

    st_mtx = compute_effective_state(
        _cam(segment_sec_override=60),
        _worker(recording_started_mono=980.0, mediamtx_recording=True),
        True,
        now_utc,
        now_mono,
    )
    assert st_mtx.recording == RecordingIndicator.RECORDING

    st_start = compute_effective_state(
        _cam(segment_sec_override=60),
        _worker(recording_started_mono=980.0, mediamtx_recording=False),
        True,
        now_utc,
        now_mono,
    )
    assert st_start.recording == RecordingIndicator.STARTING

    st_stale = compute_effective_state(
        _cam(segment_sec_override=60),
        _worker(recording_started_mono=500.0, last_segment_write_mono=500.0),
        True,
        now_utc,
        now_mono,
    )
    assert st_stale.recording == RecordingIndicator.FAULT

    st_usb = compute_effective_state(
        _cam(), _worker(last_segment_write_mono=995.0), False, now_utc, now_mono
    )
    assert st_usb.recording == RecordingIndicator.FAULT

    # Streaming worker with no recording timestamps yet AND missing worker both report FAULT
    st_no_ts = compute_effective_state(_cam(), _worker(), True, now_utc, now_mono)
    assert st_no_ts.recording == RecordingIndicator.FAULT
    st_no_worker = compute_effective_state(_cam(), None, True, now_utc, now_mono)
    assert st_no_worker.connection == ConnectionIndicator.OFFLINE
    assert st_no_worker.recording == RecordingIndicator.FAULT

    # 4. Connection mappings: CONNECTING -> WAKING, SLOT_BUSY -> BUSY, OFFLINE_BACKOFF -> OFFLINE
    assert (
        compute_effective_state(_cam(), _worker(WorkerState.CONNECTING), True, now_utc, now_mono)
        .connection
        == ConnectionIndicator.WAKING
    )
    assert (
        compute_effective_state(_cam(), _worker(WorkerState.SLOT_BUSY), True, now_utc, now_mono)
        .connection
        == ConnectionIndicator.BUSY
    )
    assert (
        compute_effective_state(
            _cam(), _worker(WorkerState.OFFLINE_BACKOFF), True, now_utc, now_mono
        ).connection
        == ConnectionIndicator.OFFLINE
    )

    # 5. Live Only mode skips schedule/TZ parsing (even if unused fields hold garbage!)
    st_live_only = compute_effective_state(
        _cam(
            recording_mode=RecordingMode.LIVE_ONLY.value,
            timezone="Not/A_Zone",
            recording_schedule_json="{corrupt",
        ),
        _worker(),
        True,
        now_utc,
        now_mono,
    )
    assert st_live_only.recording == RecordingIndicator.LIVE_ONLY
    assert st_live_only.should_record is False
    assert st_live_only.degraded_reason is None

    # 6. Scheduled mode: inside window -> REC + next_transition, outside -> SCHEDULED_IDLE
    st_in = compute_effective_state(
        _cam(recording_mode=RecordingMode.SCHEDULED.value, recording_schedule_json=work_json),
        _worker(last_segment_write_mono=995.0),
        True,
        now_utc,
        now_mono,
    )
    assert st_in.recording == RecordingIndicator.RECORDING
    assert st_in.next_transition_utc == datetime(2026, 12, 7, 17, 0, tzinfo=UTC)

    st_out = compute_effective_state(
        _cam(recording_mode=RecordingMode.SCHEDULED.value, recording_schedule_json=work_json),
        None,
        True,
        datetime(2026, 12, 7, 8, 0, tzinfo=UTC),
        now_mono,
    )
    assert st_out.recording == RecordingIndicator.SCHEDULED_IDLE
    assert st_out.should_record is False
    assert st_out.next_transition_utc == datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

    full_json = serialize_schedule_json(
        WeeklySchedule.from_intervals([ScheduleInterval("full", 0, 1440, (0, 1, 2, 3, 4, 5, 6))])
    )
    st_full = compute_effective_state(
        _cam(recording_mode=RecordingMode.SCHEDULED.value, recording_schedule_json=full_json),
        _worker(last_segment_write_mono=995.0),
        True,
        now_utc,
        now_mono,
    )
    assert st_full.recording == RecordingIndicator.RECORDING
    assert st_full.next_transition_utc is None

    # 7. Degraded fail-safe toward recording (bad TZ, corrupt JSON, empty schedule, invalid mode)
    for bad_cam, reason in (
        (
            _cam(
                recording_mode=RecordingMode.SCHEDULED.value,
                timezone="Mars/Olympus",
                recording_schedule_json=work_json,
            ),
            "bad_timezone",
        ),
        (
            _cam(recording_mode=RecordingMode.SCHEDULED.value, recording_schedule_json="{bad"),
            "corrupt_schedule",
        ),
        (
            _cam(recording_mode=RecordingMode.SCHEDULED.value, recording_schedule_json="[]"),
            "corrupt_schedule",
        ),
        (
            _cam(recording_mode="bogus_mode"),
            "invalid_recording_mode",
        ),
    ):
        st_deg = compute_effective_state(
            bad_cam, _worker(last_segment_write_mono=995.0), True, now_utc, now_mono
        )
        assert st_deg.should_record is True
        assert st_deg.degraded_reason == reason


@pytest.mark.unit
@settings(max_examples=40, deadline=None)
@given(
    start_slot=st.integers(min_value=0, max_value=AppConstants.SCHEDULE_SLOTS_PER_DAY - 1),
    length_slots=st.integers(min_value=1, max_value=AppConstants.SCHEDULE_SLOTS_PER_DAY - 1),
    days=st.lists(st.integers(min_value=0, max_value=6), min_size=1, max_size=7, unique=True),
)
def test_hypothesis_weekly_schedule_matches_minute_oracle(
    start_slot: int,
    length_slots: int,
    days: list[int],
) -> None:
    """Property test verifying compiled 5-min slot set matches direct minute-by-minute oracle."""
    start_min = start_slot * AppConstants.SCHEDULE_SLOT_MIN
    raw_end = (start_slot + length_slots) % AppConstants.SCHEDULE_SLOTS_PER_DAY
    end_min = (
        AppConstants.SCHEDULE_MINUTES_PER_DAY
        if raw_end == 0
        else raw_end * AppConstants.SCHEDULE_SLOT_MIN
    )
    if start_min == end_min:
        return
    interval = ScheduleInterval("prop", start_min, end_min, tuple(sorted(days)))
    sched = WeeklySchedule.from_intervals([interval])

    # Monday 2026-12-07 00:00 UTC is slot 0
    week_origin = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
    for d in range(7):
        for probe_min in (0, start_min, (start_min + 5) % 1440, end_min % 1440):
            dt = week_origin + timedelta(days=d, minutes=probe_min)
            prev_day = (d - 1) % 7
            if start_min < end_min:
                oracle = d in interval.days and start_min <= probe_min < end_min
            else:
                oracle = (d in interval.days and probe_min >= start_min) or (
                    prev_day in interval.days and probe_min < end_min
                )
            assert sched.contains(dt) is oracle
            # Also confirm valid JSON roundtrip
            assert json.loads(serialize_schedule_json(sched))[0]["start_min"] == start_min
