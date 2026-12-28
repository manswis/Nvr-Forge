"""Parameterized SQLite repository implementing Domain RecordingRepository.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from app.db.database import SqliteDatabase
from app.domain.errors import ValidationError
from app.domain.models import RecordingClip
from app.domain.telemetry import DailyCameraVolume


def _row_to_clip(row: sqlite3.Row) -> RecordingClip:
    """Convert SQLite row into immutable RecordingClip."""
    return RecordingClip(
        id=str(row["id"]),
        camera_id=str(row["camera_id"]),
        start_utc=str(row["start_utc"]),
        end_utc=str(row["end_utc"]),
        duration_sec=float(row["duration_sec"]),
        size_bytes=int(row["size_bytes"]),
        stream_type=int(row["stream_type"]),
        codec=str(row["codec"]),
        width=int(row["width"]),
        height=int(row["height"]),
        has_audio=bool(row["has_audio"]),
        file_path=str(row["file_path"]),
        is_locked=bool(row["is_locked"]),
        status=str(row["status"]),
        sprite_rel_path=(
            str(row["sprite_rel_path"]) if row["sprite_rel_path"] is not None else None
        ),
        sprite_meta_json=(
            str(row["sprite_meta_json"]) if row["sprite_meta_json"] is not None else None
        ),
    )


class SqliteRecordingRepository:
    """SQLite WAL repository for fMP4 segment metadata, range queries, and retention."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def upsert_clip(self, clip: RecordingClip) -> None:
        """Insert or update recording metadata keyed on unique ``file_path``."""
        sql = """
        INSERT INTO recordings (
            id, camera_id, start_utc, end_utc, duration_sec, size_bytes,
            stream_type, codec, width, height, has_audio, file_path, is_locked, status,
            sprite_rel_path, sprite_meta_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(file_path) DO UPDATE SET
            duration_sec = excluded.duration_sec,
            size_bytes = excluded.size_bytes,
            end_utc = excluded.end_utc,
            is_locked = MAX(recordings.is_locked, excluded.is_locked),
            status = excluded.status,
            sprite_rel_path = COALESCE(excluded.sprite_rel_path, recordings.sprite_rel_path),
            sprite_meta_json = COALESCE(excluded.sprite_meta_json, recordings.sprite_meta_json);
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    clip.id,
                    clip.camera_id,
                    clip.start_utc,
                    clip.end_utc,
                    clip.duration_sec,
                    clip.size_bytes,
                    clip.stream_type,
                    clip.codec,
                    clip.width,
                    clip.height,
                    int(clip.has_audio),
                    clip.file_path,
                    int(clip.is_locked),
                    clip.status,
                    clip.sprite_rel_path,
                    clip.sprite_meta_json,
                ),
            )

    def get_by_id(self, clip_id: str) -> RecordingClip | None:
        """Return recording clip by ID or None if missing."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT * FROM recordings WHERE id = ?", (clip_id,)).fetchone()
        return _row_to_clip(row) if row is not None else None

    def list_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
    ) -> list[RecordingClip]:
        """Return chronologically ordered clips intersecting ``[start_utc, end_utc]``."""
        sql = """
        SELECT * FROM recordings
        WHERE camera_id = ? AND end_utc >= ? AND start_utc <= ?
        ORDER BY start_utc ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (camera_id, start_utc, end_utc)).fetchall()
        return [_row_to_clip(r) for r in rows]

    def summarize_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        locked_only: bool = False,
    ) -> tuple[int, int, float]:
        """Return SQL aggregate ``(count, bytes, duration_sec)`` in ``[start, end)``."""
        lock_clause = " AND is_locked = 1" if locked_only else ""
        sql = f"""
        SELECT
            COUNT(*) AS clip_count,
            COALESCE(SUM(size_bytes), 0) AS total_bytes,
            COALESCE(SUM(duration_sec), 0.0) AS total_duration_sec
        FROM recordings
        WHERE camera_id = ? AND end_utc > ? AND start_utc < ?{lock_clause};
        """
        with self._db.transaction() as tx:
            row = tx.execute(sql, (camera_id, start_utc, end_utc)).fetchone()
        return int(row["clip_count"]), int(row["total_bytes"]), float(row["total_duration_sec"])

    def list_in_range_for_cameras(
        self,
        camera_ids: Sequence[str],
        start_utc: str,
        end_utc: str,
    ) -> dict[str, list[RecordingClip]]:
        """Batch-fetch clips strictly overlapping ``[start_utc, end_utc)`` in one SQL query."""
        unique_ids = list(dict.fromkeys(camera_ids))
        grouped: dict[str, list[RecordingClip]] = {cid: [] for cid in unique_ids}
        if not unique_ids:
            return grouped
        placeholders = ",".join("?" for _ in unique_ids)
        sql = f"""
        SELECT * FROM recordings
        WHERE camera_id IN ({placeholders}) AND end_utc > ? AND start_utc < ?
        ORDER BY camera_id ASC, start_utc ASC;
        """
        params: tuple[str, ...] = (*unique_ids, start_utc, end_utc)
        with self._db.transaction() as tx:
            rows = tx.execute(sql, params).fetchall()
        for row in rows:
            clip = _row_to_clip(row)
            grouped[clip.camera_id].append(clip)
        return grouped

    def list_intervals_in_range(
        self,
        camera_ids: Sequence[str] | None,
        start_utc: str,
        end_utc: str,
    ) -> list[tuple[str, str]]:
        """Return lightweight ``(start_utc, end_utc)`` pairs overlapping ``[start_utc, end_utc)``."""
        if camera_ids is not None:
            unique_ids = list(dict.fromkeys(camera_ids))
            if not unique_ids:
                return []
            placeholders = ",".join("?" for _ in unique_ids)
            sql = f"""
            SELECT start_utc, end_utc FROM recordings
            WHERE camera_id IN ({placeholders}) AND end_utc > ? AND start_utc < ?
            ORDER BY start_utc ASC;
            """
            params: tuple[str, ...] = (*unique_ids, start_utc, end_utc)
        else:
            sql = """
            SELECT start_utc, end_utc FROM recordings
            WHERE end_utc > ? AND start_utc < ?
            ORDER BY start_utc ASC;
            """
            params = (start_utc, end_utc)
        with self._db.transaction() as tx:
            rows = tx.execute(sql, params).fetchall()
        return [(str(r["start_utc"]), str(r["end_utc"])) for r in rows]

    def set_locked(self, clip_id: str, locked: bool) -> bool:
        """Set or clear the lock bit on a clip; returns True if clip existed."""
        with self._db.transaction() as tx:
            cur = tx.execute(
                "UPDATE recordings SET is_locked = ? WHERE id = ?",
                (int(locked), clip_id),
            )
            return cur.rowcount > 0

    def list_expired_unlocked(self, camera_id: str, cutoff_utc: str) -> list[RecordingClip]:
        """Return unlocked clips ending strictly before ``cutoff_utc`` oldest-first."""
        sql = """
        SELECT * FROM recordings
        WHERE camera_id = ? AND is_locked = 0 AND end_utc < ?
        ORDER BY end_utc ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (camera_id, cutoff_utc)).fetchall()
        return [_row_to_clip(r) for r in rows]

    def list_oldest_unlocked(self, limit: int) -> list[RecordingClip]:
        """Return up to ``limit`` oldest unlocked clips globally for free-space enforcement."""
        if limit <= 0:
            raise ValidationError(f"limit must be positive, got {limit}")
        sql = """
        SELECT * FROM recordings
        WHERE is_locked = 0
        ORDER BY end_utc ASC
        LIMIT ?;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (limit,)).fetchall()
        return [_row_to_clip(r) for r in rows]

    def list_oldest_locked(self, limit: int) -> list[RecordingClip]:
        """Return up to ``limit`` oldest locked clips globally for locked-quota enforcement."""
        if limit <= 0:
            raise ValidationError(f"limit must be positive, got {limit}")
        sql = """
        SELECT * FROM recordings
        WHERE is_locked = 1
        ORDER BY end_utc ASC
        LIMIT ?;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (limit,)).fetchall()
        return [_row_to_clip(r) for r in rows]

    def total_bytes_summary(self) -> tuple[int, int]:
        """Return ``(total_bytes, locked_bytes)`` across all indexed recordings."""
        sql = """
        SELECT
            COALESCE(SUM(size_bytes), 0) AS total_bytes,
            COALESCE(SUM(CASE WHEN is_locked = 1 THEN size_bytes ELSE 0 END), 0) AS locked_bytes
        FROM recordings;
        """
        with self._db.transaction() as tx:
            row = tx.execute(sql).fetchone()
        return int(row["total_bytes"]), int(row["locked_bytes"])

    def delete_by_ids(self, clip_ids: list[str]) -> int:
        """Delete recordings by parameterized ID list cleanly."""
        if not clip_ids:
            return 0
        placeholders = ",".join("?" for _ in clip_ids)
        sql = f"DELETE FROM recordings WHERE id IN ({placeholders})"
        with self._db.transaction() as tx:
            cur = tx.execute(sql, tuple(clip_ids))
            return int(cur.rowcount)

    def set_sprite_metadata(
        self,
        clip_id: str,
        sprite_rel_path: str | None,
        sprite_meta_json: str | None,
    ) -> bool:
        """Persist or clear trickplay sprite metadata for one recording clip."""
        with self._db.transaction() as tx:
            cur = tx.execute(
                "UPDATE recordings SET sprite_rel_path = ?, sprite_meta_json = ? WHERE id = ?",
                (sprite_rel_path, sprite_meta_json, clip_id),
            )
            return cur.rowcount > 0

    def list_missing_sprites(self, limit: int) -> list[RecordingClip]:
        """Return newest indexed clips missing a trickplay sprite sheet."""
        if limit <= 0:
            raise ValidationError(f"limit must be positive, got {limit}")
        sql = """
        SELECT * FROM recordings
        WHERE sprite_rel_path IS NULL
        ORDER BY end_utc DESC
        LIMIT ?;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (limit,)).fetchall()
        return [_row_to_clip(r) for r in rows]

    def summarize_daily_volume_by_camera(
        self,
        start_utc: str,
        end_utc: str,
    ) -> list[DailyCameraVolume]:
        """Return grouped daily byte totals per camera in one SQL query."""
        sql = """
        SELECT
            substr(start_utc, 1, 10) AS day_utc,
            camera_id,
            COALESCE(SUM(size_bytes), 0) AS total_bytes
        FROM recordings
        WHERE start_utc >= ? AND start_utc < ?
        GROUP BY substr(start_utc, 1, 10), camera_id
        ORDER BY day_utc ASC, camera_id ASC;
        """
        with self._db.transaction() as tx:
            rows = tx.execute(sql, (start_utc, end_utc)).fetchall()
        return [
            DailyCameraVolume(
                day_utc=str(r["day_utc"]),
                camera_id=str(r["camera_id"]),
                total_bytes=int(r["total_bytes"]),
            )
            for r in rows
        ]
