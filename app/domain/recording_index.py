"""Pure domain logic for local-day bounds, clip normalization, gap attribution, and coverage.

Architectural Layer: Domain Core (100% pure, deterministic, zero I/O).
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import AppConstants
from app.domain.enums import CameraEventType
from app.domain.errors import ValidationError
from app.domain.models import EventEntry, RecordingClip

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_ROUND_DECIMALS = 3

_EXPECTED_GAP_LABELS: dict[str, str] = {
    CameraEventType.SCHEDULE_WINDOW_END.value: "Scheduled idle",
    CameraEventType.MODE_LIVE_ONLY.value: "Live-only mode",
    CameraEventType.CAMERA_DISABLED.value: "Camera disabled",
    CameraEventType.PAUSED_FOR_APP.value: "Paused for mobile app",
    CameraEventType.CAMERA_REBOOT.value: "Camera rebooting",
}

_FAULT_GAP_LABELS: dict[str, str] = {
    CameraEventType.SCHEDULE_MISSED_BUSY.value: "Camera busy (mobile app)",
    CameraEventType.SLOT_BUSY.value: "Camera busy (mobile app)",
    CameraEventType.SCHEDULE_MISSED_OFFLINE.value: "Camera offline",
    CameraEventType.OFFLINE_ECODE.value: "Camera offline",
    CameraEventType.USB_OFFLINE.value: "Storage offline",
    CameraEventType.AUTH_FAILED.value: "Camera authentication failed",
    CameraEventType.STALL_2X_SEGMENT.value: "Recorder stream stalled",
}

_DEFAULT_UNKNOWN_GAP_REASON = "unknown_offline"
_DEFAULT_UNKNOWN_GAP_LABEL = "Offline / unexpected gap"


@dataclass(frozen=True, slots=True)
class TrickplayMeta:
    """Phase R2 scrub sprite metadata descriptor (None in Phase R1)."""

    url: str
    interval_ms: int
    cols: int
    count: int
    w: int
    h: int


@dataclass(frozen=True, slots=True)
class NormalizedClip:
    """Overlap-trimmed playback slice derived from a physical ``RecordingClip``."""

    clip: RecordingClip
    trimmed_start_utc: str
    trimmed_end_utc: str
    trimmed_duration_sec: float
    media_offset_sec: float
    tp: TrickplayMeta | None = None


@dataclass(frozen=True, slots=True)
class TimelineGap:
    """Attributed gap on a camera timeline (never extends past ``now_utc``)."""

    start_utc: str
    end_utc: str
    duration_sec: float
    category: Literal["expected", "fault"]
    reason: str
    label: str


@dataclass(frozen=True, slots=True)
class CoverageSpan:
    """Merged interval block for lightweight multi-camera lane rendering."""

    start_utc: str
    end_utc: str
    kind: Literal["footage", "locked", "fault"]


@dataclass(frozen=True, slots=True)
class DayTotals:
    """Aggregate clip counts and storage totals decoupled from pagination."""

    clip_count: int
    total_bytes: int
    total_duration_sec: float


def resolve_timezone(tz_name: str) -> ZoneInfo:
    """Validate and resolve a canonical IANA timezone name."""
    cleaned = tz_name.strip()
    if not cleaned:
        raise ValidationError("Timezone name cannot be empty")
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(f"Unknown or invalid IANA timezone: {tz_name!r}") from exc


def parse_local_date(date_str: str) -> date:
    """Strictly parse a ``YYYY-MM-DD`` calendar date string."""
    cleaned = date_str.strip()
    if not _ISO_DATE_RE.fullmatch(cleaned):
        raise ValidationError(f"Date must use YYYY-MM-DD format, got {date_str!r}")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"Invalid calendar date: {date_str!r}") from exc


def parse_local_month(month_str: str) -> tuple[int, int]:
    """Strictly parse a ``YYYY-MM`` calendar month string into ``(year, month)``."""
    cleaned = month_str.strip()
    if not _ISO_MONTH_RE.fullmatch(cleaned):
        raise ValidationError(f"Month must use YYYY-MM format, got {month_str!r}")
    year = int(cleaned[0:4])
    month = int(cleaned[5:7])
    if month < 1 or month > 12:
        raise ValidationError(f"Month out of range 01..12: {month_str!r}")
    return year, month


def parse_utc_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp with explicit timezone into aware UTC ``datetime``."""
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError("UTC timestamp cannot be empty")
    normalized = f"{cleaned[:-1]}+00:00" if cleaned.endswith("Z") else cleaned
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(f"Malformed ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"Timestamp must include explicit timezone offset: {value!r}")
    return parsed.astimezone(UTC)


def format_utc_iso(dt: datetime) -> str:
    """Format an aware ``datetime`` as canonical UTC ISO-8601 ending with ``Z``."""
    utc = dt.astimezone(UTC)
    if utc.microsecond:
        return utc.isoformat().replace("+00:00", "Z")
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def day_bounds(local_date: date, tz_name: str) -> tuple[datetime, datetime]:
    """Compute exact UTC ``[start_utc, end_utc)`` for one local calendar date in ``tz_name``.

    Uses ``fold=0`` so spring-forward nonexistent midnights (e.g. ``America/Havana``)
    and fall-back ambiguous midnights map continuously with zero gaps or overlaps across
    consecutive days (yielding 23h, 24h, or 25h spans naturally).
    """
    tz = resolve_timezone(tz_name)
    next_date = local_date + timedelta(days=1)
    start_utc = datetime(
        local_date.year,
        local_date.month,
        local_date.day,
        0,
        0,
        0,
        tzinfo=tz,
        fold=0,
    ).astimezone(UTC)
    end_utc = datetime(
        next_date.year,
        next_date.month,
        next_date.day,
        0,
        0,
        0,
        tzinfo=tz,
        fold=0,
    ).astimezone(UTC)
    return start_utc, end_utc


def month_query_bounds(year: int, month: int, tz_name: str) -> tuple[datetime, datetime]:
    """Compute exact UTC ``[start_utc, end_utc)`` covering a local calendar month."""
    first_day = date(year, month, 1)
    last_dom = calendar.monthrange(year, month)[1]
    next_month_first = date(year, month, last_dom) + timedelta(days=1)
    start_utc, _ = day_bounds(first_day, tz_name)
    end_utc, _ = day_bounds(next_month_first, tz_name)
    return start_utc, end_utc


def normalize_clips(clips: Sequence[RecordingClip]) -> tuple[NormalizedClip, ...]:
    """Sort clips deterministically and trim overlaps while recording ``media_offset_sec``.

    Guarantees:
    - Strictly monotonic, non-overlapping output (``prev.trimmed_end_utc <= next.trimmed_start_utc``).
    - Zero/negative duration and completely shadowed clips are dropped cleanly.
    - ``media_offset_sec >= 0.0`` enables exact seeking inside overlap-trimmed segments.
    """
    parsed_rows: list[tuple[datetime, datetime, str, RecordingClip]] = []
    for clip in clips:
        if clip.duration_sec <= 0.0:
            continue
        start_dt = parse_utc_iso(clip.start_utc)
        end_dt = parse_utc_iso(clip.end_utc)
        if end_dt <= start_dt:
            continue
        parsed_rows.append((start_dt, end_dt, clip.id, clip))

    parsed_rows.sort(key=lambda row: (row[0], row[1], row[2]))

    result: list[NormalizedClip] = []
    watermark: datetime | None = None
    for start_dt, end_dt, _clip_id, clip in parsed_rows:
        trimmed_start = start_dt
        media_offset = 0.0
        if watermark is not None and start_dt < watermark:
            if end_dt <= watermark:
                continue
            trimmed_start = watermark
            media_offset = (watermark - start_dt).total_seconds()

        trimmed_dur = (end_dt - trimmed_start).total_seconds()
        watermark = end_dt
        result.append(
            NormalizedClip(
                clip=clip,
                trimmed_start_utc=format_utc_iso(trimmed_start),
                trimmed_end_utc=format_utc_iso(end_dt),
                trimmed_duration_sec=round(trimmed_dur, _ROUND_DECIMALS),
                media_offset_sec=round(media_offset, _ROUND_DECIMALS),
                tp=None,
            )
        )
    return tuple(result)


def _attribute_gap(
    gap_start: datetime,
    gap_end: datetime,
    parsed_events: Sequence[tuple[datetime, str]],
) -> tuple[Literal["expected", "fault"], str, str]:
    """Attribute one timeline gap using inverted fault-by-default semantics."""
    # Explicit fault events occurring during the gap take precedence.
    for ev_ts, ev_type in parsed_events:
        if ev_ts < gap_start:
            continue
        if ev_ts > gap_end:
            break
        if ev_type in _FAULT_GAP_LABELS:
            return "fault", ev_type, _FAULT_GAP_LABELS[ev_type]

    # Otherwise check the latest state-setting event at or before gap_start.
    latest_type: str | None = None
    for ev_ts, ev_type in parsed_events:
        if ev_ts > gap_start:
            break
        if (
            ev_type in _EXPECTED_GAP_LABELS
            or ev_type in _FAULT_GAP_LABELS
            or ev_type == CameraEventType.ONLINE.value
        ):
            latest_type = ev_type

    if latest_type is not None:
        if latest_type in _EXPECTED_GAP_LABELS:
            return "expected", latest_type, _EXPECTED_GAP_LABELS[latest_type]
        if latest_type in _FAULT_GAP_LABELS:
            return "fault", latest_type, _FAULT_GAP_LABELS[latest_type]
    return "fault", _DEFAULT_UNKNOWN_GAP_REASON, _DEFAULT_UNKNOWN_GAP_LABEL


def find_gaps(
    clips: Sequence[NormalizedClip],
    day_start_utc: datetime,
    day_end_utc: datetime,
    now_utc: datetime,
    events: Sequence[EventEntry],
    min_gap_sec: float = AppConstants.TIMELINE_MIN_GAP_SEC,
) -> tuple[TimelineGap, ...]:
    """Identify and attribute gaps in ``[day_start_utc, min(day_end_utc, now_utc)]``."""
    effective_end = min(day_end_utc, now_utc)
    if effective_end <= day_start_utc:
        return ()

    parsed_events = sorted(
        ((parse_utc_iso(ev.ts_utc), ev.event_type) for ev in events),
        key=lambda row: row[0],
    )

    gaps: list[TimelineGap] = []
    cursor = day_start_utc
    for item in clips:
        c_start = max(parse_utc_iso(item.trimmed_start_utc), day_start_utc)
        c_end = min(parse_utc_iso(item.trimmed_end_utc), effective_end)
        if c_end <= c_start:
            continue
        if c_start > cursor:
            span_sec = (c_start - cursor).total_seconds()
            if span_sec >= min_gap_sec:
                cat, reason, label = _attribute_gap(cursor, c_start, parsed_events)
                gaps.append(
                    TimelineGap(
                        start_utc=format_utc_iso(cursor),
                        end_utc=format_utc_iso(c_start),
                        duration_sec=round(span_sec, _ROUND_DECIMALS),
                        category=cat,
                        reason=reason,
                        label=label,
                    )
                )
        cursor = max(cursor, c_end)

    if effective_end > cursor:
        tail_sec = (effective_end - cursor).total_seconds()
        if tail_sec >= min_gap_sec:
            cat, reason, label = _attribute_gap(cursor, effective_end, parsed_events)
            gaps.append(
                TimelineGap(
                    start_utc=format_utc_iso(cursor),
                    end_utc=format_utc_iso(effective_end),
                    duration_sec=round(tail_sec, _ROUND_DECIMALS),
                    category=cat,
                    reason=reason,
                    label=label,
                )
            )

    return tuple(gaps)


def merge_coverage_spans(
    clips: Sequence[NormalizedClip],
    gaps: Sequence[TimelineGap],
    day_start_utc: datetime,
    day_end_utc: datetime,
    tolerance_sec: float = AppConstants.TIMELINE_COVERAGE_MERGE_TOLERANCE_SEC,
) -> tuple[CoverageSpan, ...]:
    """Merge contiguous clip blocks and fault gaps into lightweight overview lane spans."""
    raw_clip_spans: list[tuple[datetime, datetime, Literal["footage", "locked"]]] = []
    for item in clips:
        c_start = max(parse_utc_iso(item.trimmed_start_utc), day_start_utc)
        c_end = min(parse_utc_iso(item.trimmed_end_utc), day_end_utc)
        if c_end <= c_start:
            continue
        kind: Literal["footage", "locked"] = "locked" if item.clip.is_locked else "footage"
        if (
            raw_clip_spans
            and raw_clip_spans[-1][2] == kind
            and (c_start - raw_clip_spans[-1][1]).total_seconds() <= tolerance_sec
        ):
            prev_start, prev_end, _ = raw_clip_spans[-1]
            raw_clip_spans[-1] = (prev_start, max(prev_end, c_end), kind)
        else:
            raw_clip_spans.append((c_start, c_end, kind))

    combined: list[tuple[datetime, datetime, Literal["footage", "locked", "fault"]]] = [
        (s, e, k) for s, e, k in raw_clip_spans
    ]
    for gap in gaps:
        if gap.category == "fault":
            combined.append((parse_utc_iso(gap.start_utc), parse_utc_iso(gap.end_utc), "fault"))

    combined.sort(key=lambda row: (row[0], row[1]))
    return tuple(
        CoverageSpan(
            start_utc=format_utc_iso(s),
            end_utc=format_utc_iso(e),
            kind=k,
        )
        for s, e, k in combined
    )


def extract_local_footage_days(
    clip_intervals: Sequence[tuple[str, str]],
    year: int,
    month: int,
    tz_name: str,
) -> tuple[str, ...]:
    """Project UTC clip intervals into sorted unique ``YYYY-MM-DD`` dates in ``tz_name``."""
    tz = resolve_timezone(tz_name)
    days_found: set[str] = set()
    for start_iso, end_iso in clip_intervals:
        start_dt = parse_utc_iso(start_iso)
        end_dt = parse_utc_iso(end_iso)
        start_local = start_dt.astimezone(tz).date()
        # Subtract 1 microsecond from exact local midnight ends so a clip
        # ending cleanly at 00:00:00 local does not falsely light up the next day.
        end_local_dt = end_dt.astimezone(tz)
        if (
            end_local_dt.hour == 0
            and end_local_dt.minute == 0
            and end_local_dt.second == 0
            and end_local_dt.microsecond == 0
            and end_dt > start_dt
        ):
            end_local = (end_dt - timedelta(microseconds=1)).astimezone(tz).date()
        else:
            end_local = end_local_dt.date()

        cur = start_local
        while cur <= end_local:
            if cur.year == year and cur.month == month:
                days_found.add(cur.isoformat())
            cur += timedelta(days=1)
    return tuple(sorted(days_found))
