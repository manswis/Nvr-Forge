"""Exhaustive unit & Hypothesis property tests for recording_index domain, repos, and service."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import CameraEventType, RecordingStatus, UserRole
from app.domain.errors import AuthorizationError, ResourceNotFoundError, ValidationError
from app.domain.models import AuthPrincipal, CameraRecord, EventEntry, RecordingClip
from app.domain.recording_index import (
    TrickplayMeta,
    day_bounds,
    extract_local_footage_days,
    find_gaps,
    format_utc_iso,
    merge_coverage_spans,
    month_query_bounds,
    normalize_clips,
    parse_local_date,
    parse_local_month,
    parse_utc_iso,
    resolve_timezone,
)
from app.schemas.recordings import NormalizedClipResponse
from app.services.recording_index_service import RecordingIndexService, _in_day_recorded_sec
from app.services.recording_indexer import sidecar_path_for_clip, write_lock_sidecar
from app.services.retention_reaper import ClipLeaseManager


class _FakeClock:
    """Deterministic clock for testing now_utc clamping and audit timestamps."""

    def __init__(self, epoch_sec: int, mono_sec: float = 100.0) -> None:
        self.epoch_sec = epoch_sec
        self.mono_sec = mono_sec

    def now_epoch_sec(self) -> int:
        return self.epoch_sec

    def monotonic(self) -> float:
        return self.mono_sec


def _make_clip(
    clip_id: str,
    camera_id: str,
    start_utc: str,
    end_utc: str,
    file_path: Path,
    *,
    duration_sec: float = 300.0,
    size_bytes: int = 1024,
    is_locked: bool = False,
    create_file: bool = True,
) -> RecordingClip:
    if create_file:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(b"FMP4" * 16)
    return RecordingClip(
        id=clip_id,
        camera_id=camera_id,
        start_utc=start_utc,
        end_utc=end_utc,
        duration_sec=duration_sec,
        size_bytes=size_bytes,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=True,
        file_path=str(file_path),
        is_locked=is_locked,
        status=RecordingStatus.COMPLETE.value,
    )


def _make_camera(cam_id: str, name: str = "50ft Road") -> CameraRecord:
    return CameraRecord(
        id=cam_id,
        name=name,
        device_id=f"DEV_{cam_id}",
        channel=0,
        username="admin",
        password_enc="v1:enc",
        timezone="America/Toronto",
    )


@pytest.mark.unit
def test_timezone_date_month_and_utc_parsers_positive_and_negative() -> None:
    """Covers valid/invalid IANA zones, calendar dates, months, ISO timestamps, and sub-seconds."""
    assert resolve_timezone("America/Toronto").key == "America/Toronto"
    for bad_tz in ("", "   ", "Mars/Olympus_Mons", "../etc/passwd"):
        with pytest.raises(ValidationError):
            resolve_timezone(bad_tz)

    assert parse_local_date("2026-12-07") == date(2026, 12, 7)
    for bad_date in ("", "2026-12-7", "2026/12/07", "2026-02-30", "invalid"):
        with pytest.raises(ValidationError):
            parse_local_date(bad_date)

    assert parse_local_month("2026-12") == (2026, 12)
    for bad_month in ("", "2026-1", "2026-00", "2026-13", "2026/12"):
        with pytest.raises(ValidationError):
            parse_local_month(bad_month)

    parsed_z = parse_utc_iso("2026-12-07T05:00:00Z")
    assert parsed_z == datetime(2026, 12, 7, 5, 0, 0, tzinfo=UTC)
    parsed_off = parse_utc_iso("2026-12-07T00:00:00-05:00")
    assert parsed_off == parsed_z
    assert format_utc_iso(parsed_z) == "2026-12-07T05:00:00Z"
    assert format_utc_iso(parsed_z.replace(microsecond=250000)) == "2026-12-07T05:00:00.250000Z"

    for bad_ts in ("", "   ", "not-a-timestamp", "2026-12-07T05:00:00"):
        with pytest.raises(ValidationError):
            parse_utc_iso(bad_ts)


@pytest.mark.unit
def test_day_bounds_and_month_bounds_dst_and_havana_midnight() -> None:
    """Proves 23h/24h/25h DST days, Havana nonexistent midnight, Apia skipped day, and months."""
    # Standard winter day in America/Toronto (UTC-5): exact 24h from 05:00Z to 05:00Z
    s_std, e_std = day_bounds(date(2026, 12, 7), "America/Toronto")
    assert format_utc_iso(s_std) == "2026-12-07T05:00:00Z"
    assert format_utc_iso(e_std) == "2026-12-08T05:00:00Z"
    assert (e_std - s_std) == timedelta(hours=24)

    # Spring-forward 23h day in America/Toronto (2026-03-08)
    s_spr, e_spr = day_bounds(date(2026, 3, 8), "America/Toronto")
    assert (e_spr - s_spr) == timedelta(hours=23)

    # Fall-back 25h day in America/Toronto (2026-11-01)
    s_fall, e_fall = day_bounds(date(2026, 11, 1), "America/Toronto")
    assert (e_fall - s_fall) == timedelta(hours=25)

    # Nonexistent midnight spring-forward in America/Havana (2026-03-08: 00:00 -> 01:00)
    _s_prev, e_hav_prev = day_bounds(date(2026, 3, 7), "America/Havana")
    s_hav_dst, e_hav_dst = day_bounds(date(2026, 3, 8), "America/Havana")
    assert e_hav_prev == s_hav_dst
    assert (e_hav_dst - s_hav_dst) == timedelta(hours=23)

    # Skipped calendar day in Pacific/Apia (2011-12-30 crossed International Date Line)
    s_apia, e_apia = day_bounds(date(2011, 12, 30), "Pacific/Apia")
    assert s_apia == e_apia

    # Month bounds cover Feb non-leap, leap year, and Dec->Jan rollover cleanly
    m_feb_s, m_feb_e = month_query_bounds(2026, 2, "UTC")
    assert (m_feb_e - m_feb_s) == timedelta(days=28)
    m_leap_s, m_leap_e = month_query_bounds(2028, 2, "UTC")
    assert (m_leap_e - m_leap_s) == timedelta(days=29)
    m_dec_s, m_dec_e = month_query_bounds(2026, 12, "America/Toronto")
    assert format_utc_iso(m_dec_s) == "2026-12-01T05:00:00Z"
    assert format_utc_iso(m_dec_e) == "2027-01-01T05:00:00Z"


@pytest.mark.unit
def test_normalize_clips_overlap_trimming_shadow_drop_and_schema_dto(tmp_path: Path) -> None:
    """Verifies overlap trimming, media_offset_sec math, invalid clip filtering, and DTOs."""
    clips = [
        _make_clip(
            "zero",
            "cam_1",
            "2026-12-07T06:00:00Z",
            "2026-12-07T06:00:00Z",
            tmp_path / "zero.mp4",
            duration_sec=0.0,
            create_file=False,
        ),
        _make_clip(
            "inverted",
            "cam_1",
            "2026-12-07T06:10:00Z",
            "2026-12-07T06:05:00Z",
            tmp_path / "inv.mp4",
            duration_sec=10.0,
            create_file=False,
        ),
        _make_clip(
            "c2",
            "cam_1",
            "2026-12-07T19:00:23Z",
            "2026-12-07T19:05:18Z",
            tmp_path / "c2.mp4",
            duration_sec=295.0,
            create_file=False,
        ),
        _make_clip(
            "c1",
            "cam_1",
            "2026-12-07T18:55:28Z",
            "2026-12-07T19:00:28Z",
            tmp_path / "c1.mp4",
            duration_sec=300.0,
            create_file=False,
        ),
        _make_clip(
            "shadow",
            "cam_1",
            "2026-12-07T18:56:00Z",
            "2026-12-07T18:59:00Z",
            tmp_path / "sh.mp4",
            duration_sec=180.0,
            create_file=False,
        ),
    ]
    norm = normalize_clips(clips)
    assert [n.clip.id for n in norm] == ["c1", "c2"]
    assert norm[0].media_offset_sec == 0.0
    assert norm[0].trimmed_duration_sec == 300.0
    assert norm[0].tp is None
    assert norm[1].trimmed_start_utc == "2026-12-07T19:00:28Z"
    assert norm[1].media_offset_sec == 5.0
    assert norm[1].trimmed_duration_sec == 290.0

    dto_r1 = NormalizedClipResponse.from_domain(norm[1])
    assert dto_r1.media_offset_sec == 5.0
    assert dto_r1.tp is None
    with_tp = norm[1].__class__(
        clip=norm[1].clip,
        trimmed_start_utc=norm[1].trimmed_start_utc,
        trimmed_end_utc=norm[1].trimmed_end_utc,
        trimmed_duration_sec=norm[1].trimmed_duration_sec,
        media_offset_sec=norm[1].media_offset_sec,
        tp=TrickplayMeta(
            url="/api/recordings/c2/sprite.jpg",
            interval_ms=15000,
            cols=6,
            count=20,
            w=160,
            h=90,
        ),
    )
    dto_r2 = NormalizedClipResponse.from_domain(with_tp)
    assert dto_r2.tp is not None
    assert dto_r2.tp.cols == 6


@given(
    intervals=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=3600),
            st.integers(min_value=-10, max_value=600),
        ),
        max_size=25,
    )
)
@settings(max_examples=80)
@pytest.mark.unit
def test_normalize_clips_property_monotonic_non_overlapping_and_idempotent(
    intervals: list[tuple[int, int]],
) -> None:
    """Hypothesis property test proving monotonicity, non-overlap, and idempotency."""
    base = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    clips: list[RecordingClip] = []
    for idx, (offset, dur) in enumerate(intervals):
        start_dt = base + timedelta(seconds=offset)
        end_dt = start_dt + timedelta(seconds=dur)
        clips.append(
            RecordingClip(
                id=f"c_{idx}",
                camera_id="cam_1",
                start_utc=format_utc_iso(start_dt),
                end_utc=format_utc_iso(end_dt),
                duration_sec=float(dur),
                size_bytes=512,
                stream_type=1,
                codec="H265",
                width=800,
                height=448,
                has_audio=True,
                file_path=f"/storage/recordings/c_{idx}.mp4",
                is_locked=False,
                status=RecordingStatus.COMPLETE.value,
            )
        )

    norm = normalize_clips(clips)
    for idx, item in enumerate(norm):
        assert item.media_offset_sec >= 0.0
        assert item.trimmed_duration_sec > 0.0
        assert parse_utc_iso(item.trimmed_start_utc) < parse_utc_iso(item.trimmed_end_utc)
        if idx > 0:
            prev_end = parse_utc_iso(norm[idx - 1].trimmed_end_utc)
            cur_start = parse_utc_iso(item.trimmed_start_utc)
            assert prev_end <= cur_start

    rebuilt = [
        RecordingClip(
            id=n.clip.id,
            camera_id=n.clip.camera_id,
            start_utc=n.trimmed_start_utc,
            end_utc=n.trimmed_end_utc,
            duration_sec=n.trimmed_duration_sec,
            size_bytes=n.clip.size_bytes,
            stream_type=n.clip.stream_type,
            codec=n.clip.codec,
            width=n.clip.width,
            height=n.clip.height,
            has_audio=n.clip.has_audio,
            file_path=n.clip.file_path,
            is_locked=n.clip.is_locked,
            status=n.clip.status,
        )
        for n in norm
    ]
    again = normalize_clips(rebuilt)
    assert len(again) == len(norm)
    assert all(a.media_offset_sec == 0.0 for a in again)
    assert [(a.trimmed_start_utc, a.trimmed_end_utc) for a in again] == [
        (n.trimmed_start_utc, n.trimmed_end_utc) for n in norm
    ]


@pytest.mark.unit
def test_find_gaps_and_merge_coverage_spans_all_attribution_branches(tmp_path: Path) -> None:
    """Covers future clamping, sub-threshold holes, expected/fault events, online reset, merges."""
    day_start = datetime(2026, 12, 7, 5, 0, 0, tzinfo=UTC)
    day_end = datetime(2026, 12, 8, 5, 0, 0, tzinfo=UTC)

    # Future day -> zero gaps
    assert find_gaps((), day_start, day_end, day_start - timedelta(minutes=1), ()) == ()

    # Empty clips with empty events -> single unknown_offline gap covering [day_start, now]
    empty_gaps = find_gaps((), day_start, day_end, day_start + timedelta(minutes=1), ())
    assert len(empty_gaps) == 1
    assert empty_gaps[0].reason == "unknown_offline"

    raw_clips = [
        _make_clip(
            "before",
            "cam_1",
            "2026-12-07T04:00:00Z",
            "2026-12-07T04:30:00Z",
            tmp_path / "b.mp4",
            create_file=False,
        ),
        _make_clip(
            "c1",
            "cam_1",
            "2026-12-07T05:10:00Z",
            "2026-12-07T05:15:00Z",
            tmp_path / "c1.mp4",
            create_file=False,
        ),
        _make_clip(
            "c2",
            "cam_1",
            "2026-12-07T05:15:01Z",
            "2026-12-07T05:20:00Z",
            tmp_path / "c2.mp4",
            create_file=False,
        ),
        _make_clip(
            "c3",
            "cam_1",
            "2026-12-07T05:20:00Z",
            "2026-12-07T05:25:00Z",
            tmp_path / "c3.mp4",
            is_locked=True,
            create_file=False,
        ),
        _make_clip(
            "c4",
            "cam_1",
            "2026-12-07T05:25:20Z",
            "2026-12-07T05:30:00Z",
            tmp_path / "c4.mp4",
            create_file=False,
        ),
        _make_clip(
            "c5",
            "cam_1",
            "2026-12-07T05:30:30Z",
            "2026-12-07T05:35:00Z",
            tmp_path / "c5.mp4",
            create_file=False,
        ),
        _make_clip(
            "c6",
            "cam_1",
            "2026-12-07T05:35:30Z",
            "2026-12-07T05:40:00Z",
            tmp_path / "c6.mp4",
            create_file=False,
        ),
    ]
    norm = normalize_clips(raw_clips)
    events = [
        EventEntry(
            1, "2026-12-07T04:50:00Z", "cam_1", CameraEventType.SCHEDULE_WINDOW_END.value, ""
        ),
        EventEntry(
            2, "2026-12-07T05:05:00Z", "cam_1", CameraEventType.CAMERA_TIME_SYNCED.value, ""
        ),
        EventEntry(3, "2026-12-07T05:25:05Z", None, CameraEventType.USB_OFFLINE.value, "ro"),
        EventEntry(4, "2026-12-07T05:26:00Z", "cam_1", CameraEventType.ONLINE.value, ""),
        EventEntry(
            5, "2026-12-07T05:34:59Z", "cam_1", CameraEventType.OFFLINE_ECODE.value, "-1003"
        ),
        EventEntry(6, "2026-12-07T05:42:00Z", "cam_1", CameraEventType.PAUSED_FOR_APP.value, ""),
    ]

    # Case A: now_utc is 2 seconds after c6 end -> trailing tail < 5s is ignored
    now_short_tail = datetime(2026, 12, 7, 5, 40, 2, tzinfo=UTC)
    gaps_a = find_gaps(norm, day_start, day_end, now_short_tail, events)
    assert [(g.category, g.reason) for g in gaps_a] == [
        ("expected", "schedule_window_end"),
        ("fault", "usb_offline"),
        ("fault", "unknown_offline"),
        ("fault", "offline_ecode"),
    ]

    # Case B: now_utc is 05:45:00 -> trailing gap 05:40 -> 05:45 also emitted
    now_with_tail = datetime(2026, 12, 7, 5, 45, 0, tzinfo=UTC)
    gaps_b = find_gaps(norm, day_start, day_end, now_with_tail, events)
    assert len(gaps_b) == 5
    assert gaps_b[-1].start_utc == "2026-12-07T05:40:00Z"
    assert gaps_b[-1].end_utc == "2026-12-07T05:45:00Z"

    # Case C: now_utc == c6 end -> cursor reaches effective_end cleanly (no trailing tail)
    now_exact_end = datetime(2026, 12, 7, 5, 40, 0, tzinfo=UTC)
    gaps_c = find_gaps(norm, day_start, day_end, now_exact_end, events)
    assert len(gaps_c) == 4

    spans = merge_coverage_spans(norm, gaps_a, day_start, day_end)
    assert [s.kind for s in spans] == [
        "footage",
        "locked",
        "fault",
        "footage",
        "fault",
        "footage",
        "fault",
        "footage",
    ]
    assert spans[0].start_utc == "2026-12-07T05:10:00Z"
    assert spans[0].end_utc == "2026-12-07T05:20:00Z"
    assert _in_day_recorded_sec(norm, day_start, day_end) == 1719.0


@pytest.mark.unit
def test_extract_local_footage_days_midnight_and_month_boundaries() -> None:
    """Proves exact local-midnight end does not light up next day while real crossings do."""
    intervals = [
        ("2026-12-07T04:55:00Z", "2026-12-07T05:00:00Z"),
        ("2026-12-08T05:00:00Z", "2026-12-08T05:00:00Z"),
        ("2027-01-01T04:58:00Z", "2027-01-01T05:03:00Z"),
        ("2026-12-01T04:58:00Z", "2026-12-01T05:02:00Z"),
    ]
    days = extract_local_footage_days(intervals, 2026, 12, "America/Toronto")
    assert days == ("2026-12-01", "2026-12-06", "2026-12-08", "2026-12-31")


@pytest.mark.unit
def test_repository_batch_queries_and_event_range_queries(tmp_path: Path) -> None:
    """Covers summarize_in_range, batch clip & event queries, and interval projections."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)

    day_s = "2026-12-07T05:00:00Z"
    day_e = "2026-12-08T05:00:00Z"
    assert rec_repo.list_in_range_for_cameras([], day_s, day_e) == {}
    assert rec_repo.list_intervals_in_range([], day_s, day_e) == []
    assert ev_repo.list_events_in_range_for_cameras([], day_s, day_e) == {}

    c1 = _make_clip(
        "c1", "cam_1", "2026-12-07T05:00:00Z", "2026-12-07T05:05:00Z",
        tmp_path / "1.mp4", size_bytes=100, is_locked=True,
    )
    c2 = _make_clip(
        "c2", "cam_1", "2026-12-07T05:05:00Z", "2026-12-07T05:10:00Z",
        tmp_path / "2.mp4", size_bytes=200,
    )
    c3 = _make_clip(
        "c3", "cam_2", "2026-12-07T06:00:00Z", "2026-12-07T06:05:00Z",
        tmp_path / "3.mp4", size_bytes=300,
    )
    for clip in (c1, c2, c3):
        rec_repo.upsert_clip(clip)

    assert rec_repo.summarize_in_range("cam_1", day_s, day_e) == (2, 300, 600.0)
    assert rec_repo.summarize_in_range("cam_1", day_s, day_e, locked_only=True) == (1, 100, 300.0)

    grouped = rec_repo.list_in_range_for_cameras(["cam_1", "cam_2", "cam_3"], day_s, day_e)
    assert [c.id for c in grouped["cam_1"]] == ["c1", "c2"]
    assert [c.id for c in grouped["cam_2"]] == ["c3"]
    assert grouped["cam_3"] == []

    assert len(rec_repo.list_intervals_in_range(None, day_s, day_e)) == 3
    assert len(rec_repo.list_intervals_in_range(["cam_2"], day_s, day_e)) == 1

    ev_repo.append_event("2026-12-07T05:01:00Z", "cam_1", "offline_ecode", "c1")
    ev_repo.append_event("2026-12-07T05:02:00Z", None, "usb_offline", "sys")
    ev_repo.append_event("2026-12-07T05:03:00Z", "cam_2", "offline_ecode", "other cam")
    ev_single = ev_repo.list_events_in_range("cam_1", "2026-12-07T05:00:00Z", "2026-12-07T06:00:00Z")
    assert [(e.camera_id, e.event_type) for e in ev_single] == [
        ("cam_1", "offline_ecode"),
        (None, "usb_offline"),
    ]
    ev_batch = ev_repo.list_events_in_range_for_cameras(
        ["cam_1", "cam_2"],
        "2026-12-07T05:00:00Z",
        "2026-12-07T06:00:00Z",
    )
    assert [e.event_type for e in ev_batch["cam_1"]] == ["offline_ecode", "usb_offline"]
    assert [e.event_type for e in ev_batch["cam_2"]] == ["usb_offline", "offline_ecode"]


@pytest.mark.unit
def test_recording_index_service_pagination_coverage_rbac_and_range_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stress-tests RecordingIndexService: pagination, caps, RBAC, locks, leases, path escape."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)
    cam_repo.upsert(_make_camera("cam_1"))
    cam_repo.upsert(_make_camera("cam_2", "30ft Road1"))

    rec_root = tmp_path / "recordings"
    rec_root.mkdir()
    clock = _FakeClock(epoch_sec=int(datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC).timestamp()))
    leases = ClipLeaseManager(tmp_path / "leases", clock=clock)
    svc = RecordingIndexService(rec_repo, cam_repo, ev_repo, rec_root, leases, clock)

    admin = AuthPrincipal(
        user_id="u_admin", username="admin", role=UserRole.ADMIN, auth_method="cookie"
    )
    viewer = AuthPrincipal(
        user_id="u_viewer", username="viewer", role=UserRole.VIEWER, auth_method="cookie"
    )

    p1 = rec_root / "cam_1" / "c1.mp4"
    p2 = rec_root / "cam_1" / "c2.mp4"
    p3 = rec_root / "cam_1" / "c3.mp4"
    p4 = rec_root / "cam_1" / "c4.mp4"
    p_missing = rec_root / "cam_1" / "missing.mp4"
    seeded = (
        _make_clip(
            "c1", "cam_1", "2026-12-07T06:00:00Z", "2026-12-07T06:05:00Z", p1, size_bytes=100
        ),
        _make_clip(
            "c2", "cam_1", "2026-12-07T06:05:00Z", "2026-12-07T06:10:00Z",
            p2, size_bytes=200, is_locked=True,
        ),
        _make_clip(
            "c3", "cam_1", "2026-12-07T06:10:00Z", "2026-12-07T06:15:00Z", p3, size_bytes=300
        ),
        _make_clip(
            "c4", "cam_1", "2026-12-07T06:15:00Z", "2026-12-07T06:20:00Z", p4, size_bytes=400
        ),
        _make_clip(
            "c5", "cam_1", "2026-12-07T06:20:00Z", "2026-12-07T06:25:00Z",
            p_missing, size_bytes=500, create_file=False,
        ),
    )
    for clip in seeded:
        rec_repo.upsert_clip(clip)
    write_lock_sidecar(p3)
    lease_path = leases.acquire("c4")

    with pytest.raises(ResourceNotFoundError):
        svc.get_day_index("unknown", "2026-12-07", "America/Toronto")
    with pytest.raises(ValidationError):
        svc.get_day_index("cam_1", "2026-12-07", "America/Toronto", page=0)
    with pytest.raises(ValidationError):
        svc.get_day_index(
            "cam_1",
            "2026-12-07",
            "America/Toronto",
            page_size=AppConstants.RECORDING_INDEX_MAX_PAGE_SIZE + 1,
        )

    paged = svc.get_day_index("cam_1", "2026-12-07", "America/Toronto", page=1, page_size=2)
    assert paged.totals.clip_count == 5
    assert len(paged.clips) == 2

    locked_idx = svc.get_day_index(
        "cam_1", "2026-12-07", "America/Toronto", locked_only=True, page=1
    )
    assert locked_idx.totals.clip_count == 1
    assert [c.clip.id for c in locked_idx.clips] == ["c2"]

    future_idx = svc.get_day_index("cam_1", "2026-12-09", "America/Toronto", page_size=10)
    assert future_idx.gaps == ()

    with pytest.raises(ValidationError):
        svc.get_multi_camera_coverage([], "2026-12-07", "America/Toronto")
    with pytest.raises(ValidationError):
        svc.get_multi_camera_coverage(
            [f"cam_{i}" for i in range(AppConstants.TIMELINE_MAX_CAMERA_IDS + 1)],
            "2026-12-07",
            "America/Toronto",
        )
    cov_future = svc.get_multi_camera_coverage(
        ["cam_1"], "2026-12-09", "America/Toronto", {"cam_1"}
    )
    assert cov_future.cameras["cam_1"].is_recording_now is True
    assert cov_future.cameras["cam_1"].fault_count == 0

    with pytest.raises(ValidationError):
        svc.get_footage_days(
            "2026-12",
            "America/Toronto",
            camera_ids=[f"c_{i}" for i in range(AppConstants.TIMELINE_MAX_CAMERA_IDS + 1)],
        )
    assert svc.get_footage_days("2026-12", "America/Toronto", camera_ids=["cam_1"]) == (
        "2026-12-07",
    )

    r_start = "2026-12-07T06:00:00Z"
    r_end = "2026-12-07T06:25:00Z"
    with pytest.raises(AuthorizationError):
        svc.bulk_set_lock(viewer, "cam_1", r_start, r_end, True)
    with pytest.raises(AuthorizationError):
        svc.delete_range(viewer, "cam_1", r_start, r_end, dry_run=True)
    with pytest.raises(ValidationError):
        svc.delete_range(admin, "cam_1", r_end, r_end)

    lock_res = svc.bulk_set_lock(admin, "cam_1", r_start, r_end, True)
    assert lock_res.matched_count == 5
    assert lock_res.updated_count == 4
    assert lock_res.skipped_count == 1
    assert sidecar_path_for_clip(p1).is_file()

    unlock_c1 = svc.bulk_set_lock(admin, "cam_1", r_start, "2026-12-07T06:05:00Z", False)
    assert unlock_c1.clip_ids == ("c1",)
    assert not sidecar_path_for_clip(p1).is_file()
    assert sidecar_path_for_clip(p2).is_file()

    svc.bulk_set_lock(admin, "cam_1", "2026-12-07T06:15:00Z", "2026-12-07T06:20:00Z", False)
    rec_repo.set_locked("c3", False)

    lock_missing = svc.bulk_set_lock(admin, "cam_1", "2026-12-07T06:20:00Z", r_end, True)
    assert lock_missing.updated_count == 0
    assert lock_missing.skipped_count == 1

    preview = svc.delete_range(admin, "cam_1", r_start, r_end, dry_run=True)
    assert preview.dry_run is True
    assert preview.matched_count == 5
    assert preview.deletable_count == 2
    assert preview.deleted_count == 0
    assert preview.skipped_locked_count == 2
    assert preview.skipped_leased_count == 1
    assert preview.snapped_start_utc == r_start
    assert preview.snapped_end_utc == r_end
    assert p1.is_file()

    executed = svc.delete_range(admin, "cam_1", r_start, r_end, dry_run=False)
    assert executed.deleted_count == 2
    assert not p1.is_file()
    assert p2.is_file() and p3.is_file() and p4.is_file()
    assert rec_repo.get_by_id("c1") is None
    assert rec_repo.get_by_id("c2") is not None
    assert rec_repo.get_by_id("c3") is not None
    assert rec_repo.get_by_id("c4") is not None

    noop = svc.delete_range(admin, "cam_1", r_start, r_end, dry_run=False)
    assert noop.deletable_count == 0
    assert noop.deleted_count == 0
    assert noop.snapped_start_utc is None

    monkeypatch.setattr(AppConstants, "RECORDING_RANGE_MAX_BULK_CLIPS", 2)
    with pytest.raises(ValidationError, match="limited to 2 clips"):
        svc.delete_range(admin, "cam_1", r_start, r_end, dry_run=True)

    monkeypatch.setattr(AppConstants, "RECORDING_RANGE_MAX_BULK_CLIPS", 500)
    escape_path = tmp_path / "outside.mp4"
    escape_path.write_bytes(b"SECRET")
    rec_repo.upsert_clip(
        _make_clip(
            "escape",
            "cam_1",
            "2026-12-07T07:00:00Z",
            "2026-12-07T07:05:00Z",
            escape_path,
            create_file=False,
        )
    )
    with pytest.raises(ValidationError, match="escapes"):
        svc.delete_range(
            admin, "cam_1", "2026-12-07T07:00:00Z", "2026-12-07T07:05:00Z", dry_run=True
        )
    leases.release(lease_path)
