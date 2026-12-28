"""Exhaustive unit tests for v7 migration, SqliteTelemetryRepository, and daily volume SQL."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.database import SqliteDatabase
from app.db.recording_repo import SqliteRecordingRepository
from app.db.telemetry_repo import SqliteTelemetryRepository
from app.domain.errors import ValidationError
from app.domain.models import RecordingClip
from app.domain.telemetry import IncidentRecord, TelemetrySampleRow


@pytest.mark.unit
def test_telemetry_repository_samples_incidents_notes_and_volume(tmp_path: Path) -> None:
    """Covers v7 schema, upsert/list/prune samples, FK-safe incident notes, ack, and 14d SQL."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteTelemetryRepository(db)
    rec_repo = SqliteRecordingRepository(db)

    # Empty guards
    repo.upsert_samples([])
    assert repo.list_notes_for_incidents([]) == {}

    # Sample upsert, conflict update, range query, and prune
    s1 = TelemetrySampleRow(
        ts_bucket_utc="2026-12-28T10:00:00Z",
        camera_id="cam_1",
        state="rec",
        bitrate_kbps=900.0,
        fps=15.0,
        loss_pct=0.1,
        signal_dbm=-82.0,
    )
    s_host = TelemetrySampleRow(
        ts_bucket_utc="2026-12-28T10:05:00Z",
        camera_id=AppConstants.TELEMETRY_HOST_ENTITY_ID,
        state="host",
        disk_write_p95_ms=18.0,
        cpu_pct=22.0,
        mem_used_mb=412.0,
        mem_total_mb=2048.0,
        temp_c=54.0,
        ai_p95_ms=None,
        dropped_frames=1,
    )
    repo.upsert_samples([s1, s_host])
    repo.upsert_samples([
        TelemetrySampleRow(
            ts_bucket_utc="2026-12-28T10:00:00Z",
            camera_id="cam_1",
            state="rec",
            bitrate_kbps=1100.0,
        )
    ])

    listed = repo.list_samples_in_range("2026-12-28T09:00:00Z", "2026-12-28T11:00:00Z")
    assert len(listed) == 2
    assert listed[0].bitrate_kbps == 1100.0
    assert listed[1].disk_write_p95_ms == 18.0
    assert repo.prune_samples_before("2026-12-28T10:05:00Z") == 1

    # Incidents: ensure_incident_exists + upsert preserving ack + notes validation
    inc_key = "cam_1:2026-12-28T10:00:00Z"
    repo.ensure_incident_exists(inc_key, "cam_1", "2026-12-28T10:00:00Z")
    assert repo.set_incident_ack(inc_key, "2026-12-28T10:06:00Z", "admin") is True
    assert repo.set_incident_ack("missing", None, None) is False

    repo.upsert_incident(
        IncidentRecord(
            incident_key=inc_key,
            camera_id="cam_1",
            started_at_utc="2026-12-28T10:00:00Z",
            ended_at_utc="2026-12-28T10:10:00Z",
            failed_stage=0,
            diagnosed=True,
            cause="Ping failed",
        )
    )
    inc_list = repo.list_incidents_in_range("2026-12-28T09:00:00Z", "2026-12-28T11:00:00Z")
    assert len(inc_list) == 1
    assert inc_list[0].ack_by == "admin"
    assert inc_list[0].diagnosed is True
    assert inc_list[0].cause == "Ping failed"

    with pytest.raises(ValidationError):
        repo.add_incident_note(inc_key, "2026-12-28T10:07:00Z", "admin", "   ")
    with pytest.raises(ValidationError):
        repo.add_incident_note(
            inc_key,
            "2026-12-28T10:07:00Z",
            "admin",
            "x" * (AppConstants.TELEMETRY_INCIDENT_NOTE_MAX_LEN + 1),
        )
    note = repo.add_incident_note(inc_key, "2026-12-28T10:07:00Z", "admin", "Rebooted LTE")
    assert note.note_text == "Rebooted LTE"
    grouped_notes = repo.list_notes_for_incidents([inc_key])
    assert len(grouped_notes[inc_key]) == 1

    # Single-query 14-day daily volume aggregate
    rec_repo.upsert_clip(
        RecordingClip(
            id="c1",
            camera_id="cam_1",
            start_utc="2026-12-28T08:00:00Z",
            end_utc="2026-12-28T08:03:00Z",
            duration_sec=180.0,
            size_bytes=5000,
            stream_type=1,
            codec="H265",
            width=800,
            height=448,
            has_audio=True,
            file_path="/storage/cam_1/a.mp4",
            is_locked=False,
            status="complete",
        )
    )
    vols = rec_repo.summarize_daily_volume_by_camera(
        "2026-12-14T00:00:00Z", "2026-12-29T00:00:00Z"
    )
    assert len(vols) == 1
    assert (vols[0].day_utc, vols[0].camera_id, vols[0].total_bytes) == ("2026-12-28", "cam_1", 5000)
