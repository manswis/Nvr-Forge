"""Pure weekly recording schedule evaluator and effective camera state computation.

Architectural Layer: Domain Core (Zero external I/O, zero logging, 100% deterministic).
Design Invariants:
  - Intervals snap to 5-minute wall-clock slots (288/day, 2016/week).
  - Overnight wrap-around (``start_min > end_min``) wraps natively into ``(day + 1) % 7``
    including Sunday night into Monday morning, and ``end_min == 1440`` covers midnight
    with zero 1-minute blind spot.
  - Overlap rejection is scoped per ``kind`` so future motion intervals may coexist inside
    continuous windows while catching same-kind typos across weekday boundaries.
  - ``compute_effective_state()`` strictly separates recording intent from observed disk
    writes and skips schedule/timezone parsing when ``recording_mode != 'scheduled'``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import AppConstants
from app.domain.enums import (
    ConnectionIndicator,
    RecordingIndicator,
    RecordingMode,
    WorkerState,
)
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord, EffectiveCameraState, WorkerTelemetry

_WEEKDAY_LABELS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MINUTES_PER_HOUR = 60
_NOON_HOUR = 12


def _format_minutes_12h(minutes: int) -> str:
    """Format minute offset ``0..1440`` as concise 12-hour wall-clock label for errors."""
    norm = minutes % AppConstants.SCHEDULE_MINUTES_PER_DAY
    hour24, minute = divmod(norm, _MINUTES_PER_HOUR)
    period = "AM" if hour24 < _NOON_HOUR else "PM"
    hour12 = hour24 % _NOON_HOUR or _NOON_HOUR
    return f"{hour12:02d}:{minute:02d} {period}"


def _require_strict_int(value: object, field_name: str) -> int:
    """Reject booleans and non-integers strictly when parsing schedule fields."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer")
    return value


def slot_index(local_dt: datetime) -> int:
    """Map a camera-local wall-clock datetime onto the 5-minute weekly slot ``0..2015``."""
    minute_of_day = local_dt.hour * _MINUTES_PER_HOUR + local_dt.minute
    return (
        local_dt.weekday() * AppConstants.SCHEDULE_SLOTS_PER_DAY
        + minute_of_day // AppConstants.SCHEDULE_SLOT_MIN
    )


def floor_to_slot(local_dt: datetime) -> datetime:
    """Floor ``local_dt`` down to its containing 5-minute wall-clock slot boundary."""
    step = AppConstants.SCHEDULE_SLOT_MIN
    floored_min = (local_dt.minute // step) * step
    return local_dt.replace(minute=floored_min, second=0, microsecond=0)


@dataclass(frozen=True, slots=True)
class ScheduleInterval:
    """Validated 5-minute-aligned recurring recording window (supports overnight ``+1d``)."""

    id: str
    start_min: int
    end_min: int
    days: tuple[int, ...]
    kind: str = AppConstants.SCHEDULE_DEFAULT_KIND

    @property
    def is_overnight(self) -> bool:
        """Return True when the window wraps past midnight into the following weekday."""
        return self.start_min > self.end_min

    @property
    def duration_min(self) -> int:
        """Return interval duration in minutes (always a positive multiple of 5)."""
        if self.end_min > self.start_min:
            return self.end_min - self.start_min
        return (AppConstants.SCHEDULE_MINUTES_PER_DAY - self.start_min) + self.end_min

    def display_range(self) -> str:
        """Return human-readable range label (appending ``(+1d)`` for overnight spans)."""
        suffix = " (+1d)" if self.is_overnight else ""
        return f"{_format_minutes_12h(self.start_min)} – {_format_minutes_12h(self.end_min)}{suffix}"

    def expand_slots(self) -> tuple[int, ...]:
        """Expand interval into ordered weekly 5-minute slot indices in ``0..2015``."""
        step_count = self.duration_min // AppConstants.SCHEDULE_SLOT_MIN
        start_slot = self.start_min // AppConstants.SCHEDULE_SLOT_MIN
        slots: list[int] = []
        for day in self.days:
            base = day * AppConstants.SCHEDULE_SLOTS_PER_DAY + start_slot
            for offset in range(step_count):
                slots.append((base + offset) % AppConstants.SCHEDULE_SLOTS_PER_WEEK)
        return tuple(slots)


def validate_schedule_interval(interval: ScheduleInterval) -> ScheduleInterval:
    """Validate and normalize one ``ScheduleInterval`` returning a canonical frozen copy."""
    clean_id = interval.id.strip()
    if not clean_id or len(clean_id) > AppConstants.SCHEDULE_MAX_INTERVAL_ID_LEN:
        raise ValidationError(
            f"Schedule interval id must be 1..{AppConstants.SCHEDULE_MAX_INTERVAL_ID_LEN} chars"
        )

    start = _require_strict_int(interval.start_min, "start_min")
    end = _require_strict_int(interval.end_min, "end_min")
    if start % AppConstants.SCHEDULE_SLOT_MIN != 0 or end % AppConstants.SCHEDULE_SLOT_MIN != 0:
        raise ValidationError(
            f"Schedule times must be multiples of {AppConstants.SCHEDULE_SLOT_MIN} minutes"
        )
    if not (0 <= start < AppConstants.SCHEDULE_MINUTES_PER_DAY):
        raise ValidationError(f"start_min must be in 0..1435, got {start}")
    if not (AppConstants.SCHEDULE_SLOT_MIN <= end <= AppConstants.SCHEDULE_MINUTES_PER_DAY):
        raise ValidationError(f"end_min must be in 5..1440, got {end}")
    if start == end:
        raise ValidationError("Schedule start_min and end_min must differ")

    clean_kind = interval.kind.strip().lower()
    if clean_kind not in AppConstants.SCHEDULE_ALLOWED_KINDS:
        raise ValidationError(f"Unsupported schedule interval kind: {interval.kind!r}")

    if not interval.days:
        raise ValidationError("Select at least one day of the week")
    normalized_days: set[int] = set()
    for raw_day in interval.days:
        day = _require_strict_int(raw_day, "days[]")
        if not (0 <= day < AppConstants.SCHEDULE_DAYS_PER_WEEK):
            raise ValidationError(f"Weekday index must be in 0..6, got {day}")
        normalized_days.add(day)

    return ScheduleInterval(
        id=clean_id,
        start_min=start,
        end_min=end,
        days=tuple(sorted(normalized_days)),
        kind=clean_kind,
    )


def _localize_naive_wall_clock(
    naive_dt: datetime,
    tz: ZoneInfo,
    after_utc: datetime,
) -> datetime | None:
    """Attach ``tz`` to naive local wall-clock time, skipping DST gaps and past folds."""
    for fold in (0, 1):
        aware = naive_dt.replace(tzinfo=tz, fold=fold)
        roundtrip = aware.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
        if roundtrip == naive_dt and aware.astimezone(UTC) > after_utc:
            return aware
    return None


@dataclass(frozen=True, slots=True)
class WeeklySchedule:
    """Compiled weekly recording schedule with O(1) slot lookup and DST-safe transitions."""

    intervals: tuple[ScheduleInterval, ...]
    slots: frozenset[int]

    @classmethod
    def empty(cls) -> WeeklySchedule:
        """Return an empty schedule matching zero weekly slots."""
        return cls(intervals=(), slots=frozenset())

    @classmethod
    def from_intervals(cls, intervals: Sequence[ScheduleInterval]) -> WeeklySchedule:
        """Validate intervals, reject same-kind overlaps, and compile the 2016-slot set."""
        if len(intervals) > AppConstants.SCHEDULE_MAX_INTERVALS:
            raise ValidationError(
                f"Maximum {AppConstants.SCHEDULE_MAX_INTERVALS} schedule intervals per camera"
            )
        normalized = [validate_schedule_interval(item) for item in intervals]
        occupied_by_kind: dict[str, dict[int, ScheduleInterval]] = {}
        all_slots: set[int] = set()

        for item in normalized:
            kind_map = occupied_by_kind.setdefault(item.kind, {})
            for slot in item.expand_slots():
                existing = kind_map.get(slot)
                if existing is not None:
                    day_label = _WEEKDAY_LABELS[slot // AppConstants.SCHEDULE_SLOTS_PER_DAY]
                    raise ValidationError(
                        f"Interval {item.display_range()} overlaps with "
                        f"{existing.display_range()} on {day_label}"
                    )
                kind_map[slot] = item
                all_slots.add(slot)

        ordered = tuple(
            sorted(normalized, key=lambda it: (it.start_min, it.end_min, it.days, it.kind, it.id))
        )
        return cls(intervals=ordered, slots=frozenset(all_slots))

    def contains(self, local_dt: datetime) -> bool:
        """Return True if camera-local ``local_dt`` falls inside any scheduled slot."""
        return slot_index(local_dt) in self.slots

    def next_transition(self, local_dt: datetime) -> datetime | None:
        """Return next camera-local wall-clock instant where membership flips, or None.

        Performs arithmetic in naive local wall-clock space before re-localizing so DST
        spring-forward gaps are skipped cleanly (consistent with wall-clock policy).
        """
        if not self.slots or len(self.slots) == AppConstants.SCHEDULE_SLOTS_PER_WEEK:
            return None

        cur_slot = slot_index(local_dt)
        inside = cur_slot in self.slots
        naive_base = floor_to_slot(local_dt).replace(tzinfo=None)
        tz = local_dt.tzinfo
        max_steps = AppConstants.SCHEDULE_SLOTS_PER_WEEK + AppConstants.SCHEDULE_SLOTS_PER_DAY

        step = 0
        while True:
            step += 1
            if step > max_steps:  # pragma: no cover
                return None
            candidate_slot = (cur_slot + step) % AppConstants.SCHEDULE_SLOTS_PER_WEEK
            if (candidate_slot in self.slots) == inside:
                continue
            naive_target = naive_base + timedelta(minutes=AppConstants.SCHEDULE_SLOT_MIN * step)
            if isinstance(tz, ZoneInfo):
                localized = _localize_naive_wall_clock(
                    naive_target, tz, local_dt.astimezone(UTC)
                )
                if localized is None:
                    # Target sits inside a nonexistent spring-forward hour; advance past gap.
                    continue
                return localized
            return naive_target.replace(tzinfo=tz)


def parse_schedule_json(raw_json: str | None) -> WeeklySchedule:
    """Parse and strictly validate persisted ``recording_schedule_json`` into WeeklySchedule."""
    if raw_json is None or not raw_json.strip():
        return WeeklySchedule.empty()
    encoded = raw_json.encode("utf-8")
    if len(encoded) > AppConstants.SCHEDULE_MAX_JSON_BYTES:
        raise ValidationError(
            f"Schedule JSON exceeds {AppConstants.SCHEDULE_MAX_JSON_BYTES} byte limit"
        )
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Malformed recording_schedule_json: {exc}") from exc
    if not isinstance(parsed, list):
        raise ValidationError("recording_schedule_json must be a JSON array")

    items: list[ScheduleInterval] = []
    for idx, entry in enumerate(parsed):
        if not isinstance(entry, dict):
            raise ValidationError(f"Schedule entry #{idx} must be a JSON object")
        raw_days = entry.get("days")
        if not isinstance(raw_days, list):
            raise ValidationError(f"Schedule entry #{idx} 'days' must be a list")
        items.append(
            ScheduleInterval(
                id=str(entry.get("id", f"sch_{idx + 1:02d}")),
                start_min=_require_strict_int(entry.get("start_min"), "start_min"),
                end_min=_require_strict_int(entry.get("end_min"), "end_min"),
                days=tuple(_require_strict_int(d, "days[]") for d in raw_days),
                kind=str(entry.get("kind", AppConstants.SCHEDULE_DEFAULT_KIND)),
            )
        )
    return WeeklySchedule.from_intervals(items)


def serialize_schedule_json(schedule: WeeklySchedule) -> str:
    """Serialize a validated ``WeeklySchedule`` into compact canonical JSON."""
    payload = [
        {
            "id": item.id,
            "start_min": item.start_min,
            "end_min": item.end_min,
            "days": list(item.days),
            "kind": item.kind,
        }
        for item in schedule.intervals
    ]
    raw = json.dumps(payload, separators=(",", ":"))
    if len(raw.encode("utf-8")) > AppConstants.SCHEDULE_MAX_JSON_BYTES:
        raise ValidationError(
            f"Serialized schedule JSON exceeds {AppConstants.SCHEDULE_MAX_JSON_BYTES} byte limit"
        )
    return raw


def _is_paused_at(camera: CameraRecord, worker: WorkerTelemetry | None, now_utc: datetime) -> bool:
    """Return True when camera is yielded to mobile app via worker state or DB deadline."""
    if worker is not None and worker.state == WorkerState.PAUSED_FOR_APP:
        return True
    if not camera.paused_until_utc:
        return False
    try:
        until = datetime.fromisoformat(camera.paused_until_utc)
        return until > now_utc
    except (ValueError, TypeError):
        return False


def _is_expected_offline_at(camera: CameraRecord, now_utc: datetime) -> bool:
    """Return True when camera is inside its persisted bounded reboot expected-offline window."""
    if not camera.expected_offline_until_utc:
        return False
    try:
        until = datetime.fromisoformat(camera.expected_offline_until_utc)
        return until > now_utc
    except (ValueError, TypeError):
        return False


def _resolve_connection(worker: WorkerTelemetry | None) -> ConnectionIndicator:
    """Map worker telemetry state to normalized dashboard ``ConnectionIndicator``."""
    if worker is None:
        return ConnectionIndicator.OFFLINE
    if worker.state == WorkerState.STREAMING:
        return ConnectionIndicator.LIVE
    if worker.state == WorkerState.CONNECTING:
        return ConnectionIndicator.WAKING
    if worker.state == WorkerState.SLOT_BUSY:
        return ConnectionIndicator.BUSY
    return ConnectionIndicator.OFFLINE


def _resolve_recording_indicator(
    should_record: bool,
    mode: RecordingMode,
    storage_healthy: bool,
    worker: WorkerTelemetry | None,
    now_mono: float,
    stale_sec: float,
) -> RecordingIndicator:
    """Derive truthful observed-write ``RecordingIndicator`` from intent and telemetry."""
    if not should_record:
        if mode == RecordingMode.SCHEDULED:
            return RecordingIndicator.SCHEDULED_IDLE
        return RecordingIndicator.LIVE_ONLY
    if not storage_healthy or worker is None or worker.state != WorkerState.STREAMING:
        return RecordingIndicator.FAULT
    if (
        worker.last_segment_write_mono is not None
        and (now_mono - worker.last_segment_write_mono) <= stale_sec
    ):
        return RecordingIndicator.RECORDING
    if (
        worker.recording_started_mono is not None
        and (now_mono - worker.recording_started_mono) <= stale_sec
    ):
        return (
            RecordingIndicator.RECORDING
            if worker.mediamtx_recording
            else RecordingIndicator.STARTING
        )
    return RecordingIndicator.FAULT


def _evaluate_recording_intent(
    camera: CameraRecord,
    now_utc: datetime,
) -> tuple[RecordingMode, bool, str | None, datetime | None]:
    """Compute ``(mode, should_record, degraded_reason, next_transition_utc)`` purely."""
    try:
        mode = RecordingMode(camera.recording_mode)
    except ValueError:
        # Fail-safe toward recording if DB holds an unrecognized mode string.
        return RecordingMode.CONTINUOUS, True, "invalid_recording_mode", None

    if mode == RecordingMode.CONTINUOUS:
        return mode, True, None, None
    if mode == RecordingMode.LIVE_ONLY:
        return mode, False, None, None

    # Only resolve timezone and parse schedule JSON when mode is SCHEDULED.
    try:
        tz = ZoneInfo(camera.timezone)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return mode, True, "bad_timezone", None

    try:
        schedule = parse_schedule_json(camera.recording_schedule_json)
    except ValidationError:
        return mode, True, "corrupt_schedule", None
    if not schedule.intervals:
        return mode, True, "corrupt_schedule", None

    local_now = now_utc.astimezone(tz)
    should_record = schedule.contains(local_now)
    next_local = schedule.next_transition(local_now)
    next_utc = next_local.astimezone(UTC) if next_local is not None else None
    return mode, should_record, None, next_utc


def compute_effective_state(
    camera: CameraRecord,
    worker: WorkerTelemetry | None,
    storage_healthy: bool,
    now_utc: datetime,
    now_mono: float,
    default_segment_sec: int = AppConstants.DEFAULT_SEGMENT_SEC,
) -> EffectiveCameraState:
    """Pure single source of truth for connection, observed recording, and degraded state."""
    if not camera.enabled:
        return EffectiveCameraState(
            connection=ConnectionIndicator.DISABLED,
            recording=RecordingIndicator.STOPPED,
            should_record=False,
        )

    if _is_paused_at(camera, worker, now_utc):
        return EffectiveCameraState(
            connection=ConnectionIndicator.PAUSED,
            recording=RecordingIndicator.STOPPED,
            should_record=False,
        )

    mode, should_record, degraded_reason, next_transition_utc = _evaluate_recording_intent(
        camera, now_utc
    )
    effective_seg = camera.segment_sec_override or default_segment_sec
    stale_sec = float(effective_seg) + AppConstants.RECORDING_STALE_MARGIN_SEC
    in_reboot_grace = (
        _is_expected_offline_at(camera, now_utc)
        and (worker is None or worker.state != WorkerState.STREAMING)
    )
    connection = (
        ConnectionIndicator.WAKING if in_reboot_grace else _resolve_connection(worker)
    )
    recording = (
        RecordingIndicator.STARTING
        if (in_reboot_grace and should_record and storage_healthy)
        else _resolve_recording_indicator(
            should_record=should_record,
            mode=mode,
            storage_healthy=storage_healthy,
            worker=worker,
            now_mono=now_mono,
            stale_sec=stale_sec,
        )
    )
    return EffectiveCameraState(
        connection=connection,
        recording=recording,
        should_record=should_record,
        degraded_reason=degraded_reason,
        next_transition_utc=next_transition_utc,
    )
