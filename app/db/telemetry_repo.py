"""Parameterized SQLite repository implementing Domain TelemetryRepository.

Architectural Layer: Persistence Infrastructure (Phase T1).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from app.config import AppConstants
from app.db.database import SqliteDatabase
from app.domain.errors import ValidationError
from app.domain.telemetry import (
    IncidentNoteRecord,
    IncidentRecord,
    TelemetrySampleRow,
)


def _row_to_sample(row: sqlite3.Row) -> TelemetrySampleRow:
    """Convert SQLite row into immutable ``TelemetrySampleRow``."""
    return TelemetrySampleRow(
        ts_bucket_utc=str(row["ts_bucket_utc"]),
        camera_id=str(row["camera_id"]),
        state=str(row["state"]),
        bitrate_kbps=float(row["bitrate_kbps"]),
        fps=float(row["fps"]),
        loss_pct=float(row["loss_pct"]),
        signal_dbm=(float(row["signal_dbm"]) if row["signal_dbm"] is not None else None),
        disk_write_p95_ms=(
            float(row["disk_write_p95_ms"]) if row["disk_write_p95_ms"] is not None else None
        ),
        cpu_pct=(float(row["cpu_pct"]) if row["cpu_pct"] is not None else None),
        mem_used_mb=(float(row["mem_used_mb"]) if row["mem_used_mb"] is not None else None),
        mem_total_mb=(float(row["mem_total_mb"]) if row["mem_total_mb"] is not None else None),
        temp_c=(float(row["temp_c"]) if row["temp_c"] is not None else None),
        ai_p95_ms=(float(row["ai_p95_ms"]) if row["ai_p95_ms"] is not None else None),
        dropped_frames=int(row["dropped_frames"]),
    )


def _row_to_incident(row: sqlite3.Row) -> IncidentRecord:
    """Convert SQLite row into immutable ``IncidentRecord``."""
    return IncidentRecord(
        incident_key=str(row["incident_key"]),
        camera_id=str(row["camera_id"]),
        started_at_utc=str(row["started_at_utc"]),
        ended_at_utc=(str(row["ended_at_utc"]) if row["ended_at_utc"] is not None else None),
        failed_stage=(int(row["failed_stage"]) if row["failed_stage"] is not None else None),
        diagnosed=bool(row["diagnosed"]),
        cause=str(row["cause"]),
        ack_at_utc=(str(row["ack_at_utc"]) if row["ack_at_utc"] is not None else None),
        ack_by=(str(row["ack_by"]) if row["ack_by"] is not None else None),
    )


def _row_to_note(row: sqlite3.Row) -> IncidentNoteRecord:
    """Convert SQLite row into immutable ``IncidentNoteRecord``."""
    return IncidentNoteRecord(
        id=int(row["id"]),
        incident_key=str(row["incident_key"]),
        created_at_utc=str(row["created_at_utc"]),
        author=str(row["author"]),
        note_text=str(row["note_text"]),
    )


class SqliteTelemetryRepository:
    """SQLite WAL repository for 5-min telemetry ring buffer and shared incident triage."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def upsert_samples(self, samples: Sequence[TelemetrySampleRow]) -> None:
        """Insert or replace 5-minute bucketed samples in one atomic transaction."""
        if not samples:
            return
        sql = """
        INSERT INTO telemetry_samples (
            ts_bucket_utc, camera_id, state, bitrate_kbps, fps, loss_pct,
            signal_dbm, disk_write_p95_ms, cpu_pct, mem_used_mb, mem_total_mb,
            temp_c, ai_p95_ms, dropped_frames
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ts_bucket_utc, camera_id) DO UPDATE SET
            state = excluded.state,
            bitrate_kbps = excluded.bitrate_kbps,
            fps = excluded.fps,
            loss_pct = excluded.loss_pct,
            signal_dbm = excluded.signal_dbm,
            disk_write_p95_ms = excluded.disk_write_p95_ms,
            cpu_pct = excluded.cpu_pct,
            mem_used_mb = excluded.mem_used_mb,
            mem_total_mb = excluded.mem_total_mb,
            temp_c = excluded.temp_c,
            ai_p95_ms = excluded.ai_p95_ms,
            dropped_frames = excluded.dropped_frames;
        """
        rows = [
            (
                s.ts_bucket_utc,
                s.camera_id,
                s.state,
                s.bitrate_kbps,
                s.fps,
                s.loss_pct,
                s.signal_dbm,
                s.disk_write_p95_ms,
                s.cpu_pct,
                s.mem_used_mb,
                s.mem_total_mb,
                s.temp_c,
                s.ai_p95_ms,
                s.dropped_frames,
            )
            for s in samples
        ]
        with self._db.transaction() as tx:
            tx.executemany(sql, rows)

    def list_samples_in_range(self, start_utc: str, end_utc: str) -> list[TelemetrySampleRow]:
        """Return chronologically ordered samples within ``[start_utc, end_utc]``."""
        sql = """
        SELECT * FROM telemetry_samples
        WHERE ts_bucket_utc >= ? AND ts_bucket_utc <= ?
        ORDER BY ts_bucket_utc ASC, camera_id ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (start_utc, end_utc)).fetchall()
        return [_row_to_sample(r) for r in rows]

    def prune_samples_before(self, cutoff_utc: str) -> int:
        """Delete samples older than ``cutoff_utc``; returns removed row count."""
        with self._db.transaction() as tx:
            cur = tx.execute("DELETE FROM telemetry_samples WHERE ts_bucket_utc < ?", (cutoff_utc,))
            return int(cur.rowcount)

    def upsert_incident(self, incident: IncidentRecord) -> None:
        """Insert or update outage incident while preserving existing admin ack metadata."""
        sql = """
        INSERT INTO incidents (
            incident_key, camera_id, started_at_utc, ended_at_utc,
            failed_stage, diagnosed, cause, ack_at_utc, ack_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(incident_key) DO UPDATE SET
            ended_at_utc = COALESCE(excluded.ended_at_utc, incidents.ended_at_utc),
            failed_stage = COALESCE(excluded.failed_stage, incidents.failed_stage),
            diagnosed = MAX(incidents.diagnosed, excluded.diagnosed),
            cause = CASE WHEN excluded.cause != '' THEN excluded.cause ELSE incidents.cause END;
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    incident.incident_key,
                    incident.camera_id,
                    incident.started_at_utc,
                    incident.ended_at_utc,
                    incident.failed_stage,
                    int(incident.diagnosed),
                    incident.cause,
                    incident.ack_at_utc,
                    incident.ack_by,
                ),
            )

    def ensure_incident_exists(
        self,
        incident_key: str,
        camera_id: str,
        started_at_utc: str,
    ) -> None:
        """Ensure parent incident row exists before attaching notes or acks (FK safety)."""
        sql = """
        INSERT INTO incidents (incident_key, camera_id, started_at_utc)
        VALUES (?, ?, ?)
        ON CONFLICT(incident_key) DO NOTHING;
        """
        with self._db.transaction() as tx:
            tx.execute(sql, (incident_key, camera_id, started_at_utc))

    def set_incident_ack(
        self,
        incident_key: str,
        ack_at_utc: str | None,
        ack_by: str | None,
    ) -> bool:
        """Set or clear acknowledgement metadata on an incident row."""
        with self._db.transaction() as tx:
            cur = tx.execute(
                "UPDATE incidents SET ack_at_utc = ?, ack_by = ? WHERE incident_key = ?",
                (ack_at_utc, ack_by, incident_key),
            )
            return cur.rowcount > 0

    def list_incidents_in_range(self, start_utc: str, end_utc: str) -> list[IncidentRecord]:
        """Return persisted incidents overlapping ``[start_utc, end_utc]``."""
        sql = """
        SELECT * FROM incidents
        WHERE started_at_utc <= ? AND (ended_at_utc IS NULL OR ended_at_utc >= ?)
        ORDER BY started_at_utc DESC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (end_utc, start_utc)).fetchall()
        return [_row_to_incident(r) for r in rows]

    def add_incident_note(
        self,
        incident_key: str,
        created_at_utc: str,
        author: str,
        note_text: str,
    ) -> IncidentNoteRecord:
        """Validate length bounds and append one investigation note."""
        clean = note_text.strip()
        if not clean or len(clean) > AppConstants.TELEMETRY_INCIDENT_NOTE_MAX_LEN:
            raise ValidationError(
                f"Incident note must be 1..{AppConstants.TELEMETRY_INCIDENT_NOTE_MAX_LEN} chars"
            )
        sql = """
        INSERT INTO incident_notes (incident_key, created_at_utc, author, note_text)
        VALUES (?, ?, ?, ?);
        """
        with self._db.transaction() as tx:
            cur = tx.execute(sql, (incident_key, created_at_utc, author, clean))
            note_id = int(cur.lastrowid or 0)
        return IncidentNoteRecord(
            id=note_id,
            incident_key=incident_key,
            created_at_utc=created_at_utc,
            author=author,
            note_text=clean,
        )

    def list_notes_for_incidents(
        self,
        incident_keys: Sequence[str],
    ) -> dict[str, list[IncidentNoteRecord]]:
        """Batch-fetch investigation notes grouped by ``incident_key``."""
        unique = list(dict.fromkeys(k for k in incident_keys if k))
        grouped: dict[str, list[IncidentNoteRecord]] = {k: [] for k in unique}
        if not unique:
            return grouped
        placeholders = ",".join("?" for _ in unique)
        sql = f"""
        SELECT * FROM incident_notes
        WHERE incident_key IN ({placeholders})
        ORDER BY id ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, tuple(unique)).fetchall()
        for row in rows:
            note = _row_to_note(row)
            grouped[note.incident_key].append(note)
        return grouped
