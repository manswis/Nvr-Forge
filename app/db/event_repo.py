"""Parameterized SQLite repository for events, audit_log, and daily bandwidth.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.db.database import SqliteDatabase
from app.domain.errors import ValidationError
from app.domain.models import AuditEntry, EventEntry


class SqliteEventRepository:
    """SQLite WAL repository implementing Domain EventRepository."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def append_event(
        self,
        ts_utc: str,
        camera_id: str | None,
        event_type: str,
        detail: str,
    ) -> None:
        """Insert one operational event row."""
        with self._db.transaction() as tx:
            tx.execute(
                "INSERT INTO events (ts_utc, camera_id, event_type, detail) VALUES (?, ?, ?, ?)",
                (ts_utc, camera_id, event_type, detail),
            )

    def list_events(self, camera_id: str | None = None, limit: int = 100) -> list[EventEntry]:
        """Return newest events optionally scoped to a single camera."""
        if limit <= 0:
            raise ValidationError(f"limit must be positive, got {limit}")
        with self._db.transaction() as tx:
            if camera_id is None:
                rows = tx.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = tx.execute(
                    "SELECT * FROM events WHERE camera_id = ? ORDER BY id DESC LIMIT ?",
                    (camera_id, limit),
                ).fetchall()
        return [
            EventEntry(
                id=int(r["id"]),
                ts_utc=str(r["ts_utc"]),
                camera_id=str(r["camera_id"]) if r["camera_id"] is not None else None,
                event_type=str(r["event_type"]),
                detail=str(r["detail"]),
            )
            for r in rows
        ]

    def list_events_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
    ) -> list[EventEntry]:
        """Return chronological camera and system-wide events inside ``[start_utc, end_utc]``."""
        sql = """
        SELECT * FROM events
        WHERE (camera_id = ? OR camera_id IS NULL) AND ts_utc >= ? AND ts_utc <= ?
        ORDER BY ts_utc ASC, id ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (camera_id, start_utc, end_utc)).fetchall()
        return [
            EventEntry(
                id=int(r["id"]),
                ts_utc=str(r["ts_utc"]),
                camera_id=str(r["camera_id"]) if r["camera_id"] is not None else None,
                event_type=str(r["event_type"]),
                detail=str(r["detail"]),
            )
            for r in rows
        ]

    def list_events_in_range_for_cameras(
        self,
        camera_ids: Sequence[str],
        start_utc: str,
        end_utc: str,
    ) -> dict[str, list[EventEntry]]:
        """Batch-fetch camera and system-wide events for multiple cameras in one SQL query."""
        unique_ids = list(dict.fromkeys(camera_ids))
        grouped: dict[str, list[EventEntry]] = {cid: [] for cid in unique_ids}
        if not unique_ids:
            return grouped
        placeholders = ",".join("?" for _ in unique_ids)
        sql = f"""
        SELECT * FROM events
        WHERE (camera_id IN ({placeholders}) OR camera_id IS NULL)
          AND ts_utc >= ? AND ts_utc <= ?
        ORDER BY ts_utc ASC, id ASC;
        """
        params: tuple[str, ...] = (*unique_ids, start_utc, end_utc)
        with self._db.transaction() as tx:
            rows = tx.execute(sql, params).fetchall()
        for r in rows:
            entry = EventEntry(
                id=int(r["id"]),
                ts_utc=str(r["ts_utc"]),
                camera_id=str(r["camera_id"]) if r["camera_id"] is not None else None,
                event_type=str(r["event_type"]),
                detail=str(r["detail"]),
            )
            if entry.camera_id is None:
                for cid in unique_ids:
                    grouped[cid].append(entry)
            else:
                grouped[entry.camera_id].append(entry)
        return grouped

    def append_audit(
        self,
        ts_utc: str,
        actor: str,
        action: str,
        target: str,
        detail: str,
    ) -> None:
        """Append an immutable security/admin mutation audit log entry."""
        with self._db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO audit_log (ts_utc, actor, action, target, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ts_utc, actor, action, target, detail),
            )

    def list_audit(self, limit: int = 100) -> list[AuditEntry]:
        """Return newest security audit entries."""
        if limit <= 0:
            raise ValidationError(f"limit must be positive, got {limit}")
        with self._db.transaction() as tx:
            rows = tx.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            AuditEntry(
                id=int(r["id"]),
                ts_utc=str(r["ts_utc"]),
                actor=str(r["actor"]),
                action=str(r["action"]),
                target=str(r["target"]),
                detail=str(r["detail"]),
            )
            for r in rows
        ]

    def add_bandwidth_usage(
        self,
        day_utc: str,
        camera_id: str,
        bytes_rx: int,
        clips_delta: int = 0,
    ) -> None:
        """Atomically accumulate daily cellular bandwidth bytes and clip counts."""
        if bytes_rx < 0:
            raise ValidationError(f"bytes_rx cannot be negative, got {bytes_rx}")
        sql = """
        INSERT INTO bandwidth_daily (day_utc, camera_id, bytes_rx, clips_written)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(day_utc, camera_id) DO UPDATE SET
            bytes_rx = bandwidth_daily.bytes_rx + excluded.bytes_rx,
            clips_written = bandwidth_daily.clips_written + excluded.clips_written;
        """
        with self._db.transaction() as tx:
            tx.execute(sql, (day_utc, camera_id, bytes_rx, clips_delta))

    def sum_bandwidth_since(self, camera_id: str, start_day_utc: str) -> int:
        """Return cumulative bytes_rx for ``camera_id`` from ``start_day_utc`` inclusive."""
        with self._db.transaction() as tx:
            row = tx.execute(
                """
                SELECT COALESCE(SUM(bytes_rx), 0) AS total
                FROM bandwidth_daily
                WHERE camera_id = ? AND day_utc >= ?
                """,
                (camera_id, start_day_utc),
            ).fetchone()
        assert row is not None
        return int(row["total"])
