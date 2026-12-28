"""Pure domain logic for 5-minute telemetry alignment, quantiles, alert rules, and incidents.

Architectural Layer: Domain Core (100% pure, deterministic, zero I/O).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.config import AppConstants
from app.domain.enums import CameraEventType
from app.domain.errors import ValidationError
from app.domain.models import EventEntry

_ROUND_DECIMALS = 2
_OFFLINE_STATES: frozenset[str] = frozenset({"off", "missed"})
_FAULT_STATES: frozenset[str] = frozenset({"off", "missed", "gap"})
_EXPECTED_AVAIL_STATES: frozenset[str] = frozenset({"rec", "missed", "gap"})
_DIAGNOSTIC_LADDER: tuple[str, ...] = ("Ping", "TCP :554", "Stream Probe", "First Keyframe")
_STAGE_CAUSES: tuple[str, ...] = (
    "Camera unreachable: network, relay, or power loss.",
    "Host reachable but stream socket refused or timed out.",
    "Stream setup or authentication rejected.",
    "Connected but no keyframe arrived: encoder stalled or bandwidth too low.",
)
_PCT_100 = 100.0
_P10_FRAC = 0.1
_P90_FRAC = 0.9
_SEVEN_DAYS_WINDOW = 7
_MINUTES_PER_BUCKET = AppConstants.TELEMETRY_BUCKET_SEC // AppConstants.SECONDS_PER_MINUTE


@dataclass(frozen=True, slots=True)
class TelemetrySampleRow:
    """Single 5-minute bucketed telemetry sample for one camera or ``__host__``."""

    ts_bucket_utc: str
    camera_id: str
    state: str
    bitrate_kbps: float = 0.0
    fps: float = 0.0
    loss_pct: float = 0.0
    signal_dbm: float | None = None
    disk_write_p95_ms: float | None = None
    cpu_pct: float | None = None
    mem_used_mb: float | None = None
    mem_total_mb: float | None = None
    temp_c: float | None = None
    ai_p95_ms: float | None = None
    dropped_frames: int = 0


@dataclass(frozen=True, slots=True)
class IncidentRecord:
    """Persistent outage incident record stored in SQLite."""

    incident_key: str
    camera_id: str
    started_at_utc: str
    ended_at_utc: str | None = None
    failed_stage: int | None = None
    diagnosed: bool = False
    cause: str = ""
    ack_at_utc: str | None = None
    ack_by: str | None = None


@dataclass(frozen=True, slots=True)
class IncidentNoteRecord:
    """Shared admin investigation note attached to an incident."""

    id: int
    incident_key: str
    created_at_utc: str
    author: str
    note_text: str


@dataclass(frozen=True, slots=True)
class AlertRuleStatus:
    """Evaluated threshold rule for the collapsible Alert Rules strip."""

    rule_id: str
    label: str
    value_label: str
    firing: bool


@dataclass(frozen=True, slots=True)
class AlignedCameraSeries:
    """Fixed-grid aligned 5-minute arrays for one camera across a query window."""

    camera_id: str
    states: tuple[str, ...]
    bitrates_kbps: tuple[float, ...]
    fps: tuple[float, ...]
    loss_pcts: tuple[float, ...]
    signal_dbms: tuple[float | None, ...]
    p10_kbps: float
    p90_kbps: float
    availability_pct: float


@dataclass(frozen=True, slots=True)
class AlignedHostSeries:
    """Fixed-grid aligned 5-minute host metric arrays."""

    disk_write_p95_ms: tuple[float | None, ...]
    cpu_pct: tuple[float | None, ...]
    ai_p95_ms: tuple[float | None, ...]
    dropped_frames: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class IncidentView:
    """Hydrated outage incident with 4-stage diagnostic ladder, notes, and ack state."""

    incident_key: str
    camera_id: str
    started_at_utc: str
    ended_at_utc: str | None
    ongoing: bool
    severity: str
    title: str
    missed_buckets: int
    lost_minutes: int
    failed_stage: int
    diagnosed: bool
    cause: str
    ladder_labels: tuple[str, ...]
    ack_at_utc: str | None
    ack_by: str | None
    notes: tuple[IncidentNoteRecord, ...]


@dataclass(frozen=True, slots=True)
class DailyCameraVolume:
    """Daily recorded byte total for one camera."""

    day_utc: str
    camera_id: str
    total_bytes: int


def bucket_utc_floor(dt: datetime, bucket_sec: int = AppConstants.TELEMETRY_BUCKET_SEC) -> datetime:
    """Floor an aware datetime to the start of its 5-minute UTC bucket."""
    if bucket_sec <= 0:
        raise ValidationError(f"bucket_sec must be positive, got {bucket_sec}")
    epoch = int(dt.astimezone(UTC).timestamp())
    floored = (epoch // bucket_sec) * bucket_sec
    return datetime.fromtimestamp(floored, tz=UTC)


def format_bucket_utc(dt: datetime) -> str:
    """Format UTC datetime in canonical ISO-8601 second precision."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_availability_pct(states: Sequence[str]) -> float:
    """Return recording availability percentage excluding off-schedule ``idle`` buckets."""
    expected = sum(1 for st in states if st in _EXPECTED_AVAIL_STATES)
    if expected == 0:
        return _PCT_100
    recorded = sum(1 for st in states if st == "rec")
    return round((recorded / expected) * _PCT_100, 1)


def compute_bitrate_quantiles(
    bitrates: Sequence[float],
    states: Sequence[str],
) -> tuple[float, float]:
    """Compute ``(p10, p90)`` bitrate percentiles across active ``rec`` buckets."""
    rec_vals = sorted(
        float(br)
        for br, st in zip(bitrates, states, strict=True)
        if st == "rec" and br > 0.0
    )
    if not rec_vals:
        return 0.0, 0.0
    p10_idx = int(len(rec_vals) * _P10_FRAC)
    p90_idx = min(len(rec_vals) - 1, int(len(rec_vals) * _P90_FRAC))
    return round(rec_vals[p10_idx], _ROUND_DECIMALS), round(rec_vals[p90_idx], _ROUND_DECIMALS)


def align_samples_grid(
    samples: Sequence[TelemetrySampleRow],
    camera_ids: Sequence[str],
    end_bucket_dt: datetime,
    bucket_count: int,
    bucket_sec: int = AppConstants.TELEMETRY_BUCKET_SEC,
) -> tuple[tuple[str, ...], dict[str, AlignedCameraSeries], AlignedHostSeries]:
    """Align sparse SQLite samples onto a uniform ``bucket_count`` UTC grid."""
    if bucket_count <= 0:
        raise ValidationError(f"bucket_count must be positive, got {bucket_count}")
    end_floor = bucket_utc_floor(end_bucket_dt, bucket_sec)
    start_floor = end_floor - timedelta(seconds=(bucket_count - 1) * bucket_sec)
    bucket_keys = tuple(
        format_bucket_utc(start_floor + timedelta(seconds=idx * bucket_sec))
        for idx in range(bucket_count)
    )
    by_entity_ts: dict[tuple[str, str], TelemetrySampleRow] = {
        (row.camera_id, row.ts_bucket_utc): row for row in samples
    }

    cam_series: dict[str, AlignedCameraSeries] = {}
    for cid in camera_ids:
        states: list[str] = []
        bitrates: list[float] = []
        fps_vals: list[float] = []
        losses: list[float] = []
        signals: list[float | None] = []
        for ts in bucket_keys:
            row = by_entity_ts.get((cid, ts))
            if row is None:
                states.append("idle")
                bitrates.append(0.0)
                fps_vals.append(0.0)
                losses.append(0.0)
                signals.append(None)
            else:
                states.append(row.state)
                bitrates.append(round(row.bitrate_kbps, _ROUND_DECIMALS))
                fps_vals.append(round(row.fps, _ROUND_DECIMALS))
                losses.append(round(row.loss_pct, _ROUND_DECIMALS))
                signals.append(row.signal_dbm)
        p10, p90 = compute_bitrate_quantiles(bitrates, states)
        cam_series[cid] = AlignedCameraSeries(
            camera_id=cid,
            states=tuple(states),
            bitrates_kbps=tuple(bitrates),
            fps=tuple(fps_vals),
            loss_pcts=tuple(losses),
            signal_dbms=tuple(signals),
            p10_kbps=p10,
            p90_kbps=p90,
            availability_pct=compute_availability_pct(states),
        )

    disk_vals: list[float | None] = []
    cpu_vals: list[float | None] = []
    ai_vals: list[float | None] = []
    drop_vals: list[int] = []
    for ts in bucket_keys:
        hrow = by_entity_ts.get((AppConstants.TELEMETRY_HOST_ENTITY_ID, ts))
        if hrow is None:
            disk_vals.append(None)
            cpu_vals.append(None)
            ai_vals.append(None)
            drop_vals.append(0)
        else:
            disk_vals.append(hrow.disk_write_p95_ms)
            cpu_vals.append(hrow.cpu_pct)
            ai_vals.append(hrow.ai_p95_ms)
            drop_vals.append(hrow.dropped_frames)

    return (
        bucket_keys,
        cam_series,
        AlignedHostSeries(
            disk_write_p95_ms=tuple(disk_vals),
            cpu_pct=tuple(cpu_vals),
            ai_p95_ms=tuple(ai_vals),
            dropped_frames=tuple(drop_vals),
        ),
    )


def evaluate_alert_rules(
    *,
    max_offline_min: int,
    free_gb: float,
    floor_gb: float,
    disk_write_p95_ms: float | None,
    ai_p95_ms: float | None,
    dropped_frames_last: int,
    coverage_24h_pct: float,
    min_signal_dbm: float | None,
) -> tuple[AlertRuleStatus, ...]:
    """Evaluate all threshold alert rules from canonical ``AppConstants`` bounds."""
    rules: list[AlertRuleStatus] = [
        AlertRuleStatus(
            rule_id="offline",
            label=f"Camera offline > {AppConstants.TELEMETRY_THR_OFFLINE_MIN} min",
            value_label=f"{max_offline_min} min",
            firing=max_offline_min > AppConstants.TELEMETRY_THR_OFFLINE_MIN,
        ),
        AlertRuleStatus(
            rule_id="storage_free",
            label=f"Storage free < {floor_gb:g} GB",
            value_label=f"{free_gb:.1f} GB",
            firing=free_gb < floor_gb,
        ),
        AlertRuleStatus(
            rule_id="usb_write_p95",
            label=f"USB write p95 > {AppConstants.TELEMETRY_THR_DISK_P95_MS:g} ms",
            value_label=f"{disk_write_p95_ms:.0f} ms" if disk_write_p95_ms is not None else "—",
            firing=(
                disk_write_p95_ms is not None
                and disk_write_p95_ms > AppConstants.TELEMETRY_THR_DISK_P95_MS
            ),
        ),
        AlertRuleStatus(
            rule_id="ai_p95",
            label=f"AI inference p95 > {AppConstants.TELEMETRY_THR_AI_P95_MS:g} ms",
            value_label=f"{ai_p95_ms:.0f} ms" if ai_p95_ms is not None else "—",
            firing=ai_p95_ms is not None and ai_p95_ms > AppConstants.TELEMETRY_THR_AI_P95_MS,
        ),
        AlertRuleStatus(
            rule_id="dropped_frames",
            label=f"Dropped frames > {AppConstants.TELEMETRY_THR_DROPS_PER_BUCKET} per 5 min",
            value_label=str(dropped_frames_last),
            firing=dropped_frames_last > AppConstants.TELEMETRY_THR_DROPS_PER_BUCKET,
        ),
        AlertRuleStatus(
            rule_id="coverage_24h",
            label=f"24h coverage < {AppConstants.TELEMETRY_THR_COVERAGE_PCT:g}%",
            value_label=f"{coverage_24h_pct:.1f}%",
            firing=coverage_24h_pct < AppConstants.TELEMETRY_THR_COVERAGE_PCT,
        ),
    ]
    if min_signal_dbm is not None:
        rules.append(
            AlertRuleStatus(
                rule_id="signal",
                label=f"Signal < {AppConstants.TELEMETRY_THR_SIGNAL_DBM:g} dBm",
                value_label=f"{min_signal_dbm:.0f} dBm",
                firing=min_signal_dbm < AppConstants.TELEMETRY_THR_SIGNAL_DBM,
            )
        )
    return tuple(rules)


def _infer_stage_from_events(run_states: Sequence[str], events: Sequence[EventEntry]) -> int:
    """Infer 4-stage diagnostic failure index (0..3) when recorder did not log one."""
    for ev in events:
        if ev.event_type == CameraEventType.AUTH_FAILED.value:
            return 2
        if ev.event_type == CameraEventType.STALL_2X_SEGMENT.value:
            return 3
    if any(st in _OFFLINE_STATES for st in run_states):
        return 0
    return 3


def build_incidents_and_ladder(
    bucket_keys: Sequence[str],
    series_by_cam: Mapping[str, AlignedCameraSeries],
    events: Sequence[EventEntry],
    persisted_by_key: Mapping[str, IncidentRecord],
    notes_by_key: Mapping[str, tuple[IncidentNoteRecord, ...]],
) -> tuple[IncidentView, ...]:
    """Group contiguous fault runs into incidents with 4-stage diagnostic ladders."""
    out: list[IncidentView] = []
    if not bucket_keys:
        return ()
    last_idx = len(bucket_keys) - 1

    for cam_id, series in series_by_cam.items():
        start_idx: int | None = None
        for idx, st in enumerate(series.states):
            is_fault = st in _FAULT_STATES
            if is_fault and start_idx is None:
                start_idx = idx
            if (not is_fault or idx == last_idx) and start_idx is not None:
                end_idx = idx if is_fault and idx == last_idx else idx - 1
                ongoing = is_fault and idx == last_idx
                run_states = series.states[start_idx : end_idx + 1]
                start_ts = bucket_keys[start_idx]
                end_ts = None if ongoing else bucket_keys[end_idx]
                key = f"{cam_id}:{start_ts}"
                stored = persisted_by_key.get(key)
                cam_events = [
                    ev
                    for ev in events
                    if ev.camera_id == cam_id and ev.ts_utc >= start_ts
                ]
                missed = sum(1 for s in run_states if s == "missed")
                has_off = any(s in _OFFLINE_STATES for s in run_states)
                stage = (
                    stored.failed_stage
                    if stored is not None and stored.failed_stage is not None
                    else _infer_stage_from_events(run_states, cam_events)
                )
                stage_clamped = max(0, min(len(_DIAGNOSTIC_LADDER) - 1, stage))
                cause = (
                    stored.cause
                    if stored is not None and stored.cause
                    else _STAGE_CAUSES[stage_clamped]
                )
                title = (
                    "Outage · recording lost"
                    if missed > 0
                    else ("Camera offline" if has_off else "Recording gap")
                )
                out.append(
                    IncidentView(
                        incident_key=key,
                        camera_id=cam_id,
                        started_at_utc=start_ts,
                        ended_at_utc=end_ts,
                        ongoing=ongoing,
                        severity="crit" if missed > 0 else "warn",
                        title=title,
                        missed_buckets=missed,
                        lost_minutes=missed * _MINUTES_PER_BUCKET,
                        failed_stage=stage_clamped,
                        diagnosed=stored.diagnosed if stored is not None else False,
                        cause=cause,
                        ladder_labels=_DIAGNOSTIC_LADDER,
                        ack_at_utc=stored.ack_at_utc if stored is not None else None,
                        ack_by=stored.ack_by if stored is not None else None,
                        notes=notes_by_key.get(key, ()),
                    )
                )
                start_idx = None

    out.sort(key=lambda item: item.started_at_utc, reverse=True)
    return tuple(out)


def project_storage_days_left(
    free_bytes: int,
    floor_bytes: int,
    daily_volumes: Sequence[DailyCameraVolume],
) -> tuple[float, float | None]:
    """Compute 7-day rolling GB/day ingest rate and projected days until floor."""
    by_day: dict[str, int] = {}
    for row in daily_volumes:
        by_day[row.day_utc] = by_day.get(row.day_utc, 0) + max(0, row.total_bytes)
    recent_days = sorted(by_day.keys())[-_SEVEN_DAYS_WINDOW:]
    if not recent_days:
        return 0.0, None
    total_recent_bytes = sum(by_day[d] for d in recent_days)
    avg_bytes_per_day = total_recent_bytes / float(len(recent_days))
    rate_gb_per_day = round(avg_bytes_per_day / float(AppConstants.BYTES_PER_GB), _ROUND_DECIMALS)
    headroom_bytes = max(0, free_bytes - floor_bytes)
    if avg_bytes_per_day <= 0.0:
        return rate_gb_per_day, None
    days_left = round(headroom_bytes / avg_bytes_per_day, 1)
    return rate_gb_per_day, days_left
