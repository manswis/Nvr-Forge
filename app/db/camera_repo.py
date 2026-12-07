"""Parameterized SQLite repository implementing Domain CameraRepository.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from app.db.database import SqliteDatabase
from app.domain.enums import RecordingMode
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord


def _row_to_camera(row: sqlite3.Row) -> CameraRecord:
    """Map one SQLite row onto an immutable CameraRecord."""
    return CameraRecord(
        id=str(row["id"]),
        name=str(row["name"]),
        device_id=str(row["device_id"]),
        channel=int(row["channel"]),
        username=str(row["username"]),
        password_enc=str(row["password_enc"]),
        relay_mode=str(row["relay_mode"]),
        default_stream=int(row["default_stream"]),
        record_audio=bool(row["record_audio"]),
        auto_revert_min=int(row["auto_revert_min"]),
        monthly_cap_gb=(
            float(row["monthly_cap_gb"]) if row["monthly_cap_gb"] is not None else None
        ),
        retention_days_override=(
            int(row["retention_days_override"])
            if row["retention_days_override"] is not None
            else None
        ),
        segment_sec_override=(
            int(row["segment_sec_override"])
            if row["segment_sec_override"] is not None
            else None
        ),
        timezone=str(row["timezone"]),
        enabled=bool(row["enabled"]),
        capabilities_json=(
            str(row["capabilities_json"]) if row["capabilities_json"] is not None else None
        ),
        last_seen_at=str(row["last_seen_at"]) if row["last_seen_at"] is not None else None,
        paused_until_utc=(
            str(row["paused_until_utc"]) if row["paused_until_utc"] is not None else None
        ),
        last_error_code=(
            str(row["last_error_code"]) if row["last_error_code"] is not None else None
        ),
        last_snapshot_path=(
            str(row["last_snapshot_path"]) if row["last_snapshot_path"] is not None else None
        ),
        driver=str(row["driver"]),
        provider_account_id=(
            str(row["provider_account_id"]) if row["provider_account_id"] is not None else None
        ),
        source_config_enc=(
            str(row["source_config_enc"]) if row["source_config_enc"] is not None else None
        ),
        network_scope=str(row["network_scope"]),
        recording_mode=str(row["recording_mode"]),
        recording_schedule_json=str(row["recording_schedule_json"]),
        expected_offline_until_utc=(
            str(row["expected_offline_until_utc"])
            if row["expected_offline_until_utc"] is not None
            else None
        ),
        timezone_confirmed=bool(row["timezone_confirmed"]),
    )


class SqliteCameraRepository:
    """SQLite WAL repository for managing persisted KP2P cameras."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def upsert(self, camera: CameraRecord) -> None:
        """Insert or update a camera row keyed cleanly on unique (device_id, channel)."""
        try:
            RecordingMode(camera.recording_mode)
        except ValueError as exc:
            raise ValidationError(f"Unsupported recording_mode: {camera.recording_mode!r}") from exc
        sql = """
        INSERT INTO cameras (
            id, name, device_id, channel, username, password_enc,
            relay_mode, default_stream, record_audio, auto_revert_min,
            monthly_cap_gb, retention_days_override, segment_sec_override,
            timezone, enabled, capabilities_json, last_seen_at,
            paused_until_utc, last_error_code, last_snapshot_path,
            driver, provider_account_id, source_config_enc, network_scope,
            recording_mode, recording_schedule_json, expected_offline_until_utc,
            timezone_confirmed
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        ON CONFLICT(device_id, channel) DO UPDATE SET
            name = excluded.name,
            username = excluded.username,
            password_enc = excluded.password_enc,
            relay_mode = excluded.relay_mode,
            default_stream = excluded.default_stream,
            record_audio = excluded.record_audio,
            auto_revert_min = excluded.auto_revert_min,
            monthly_cap_gb = excluded.monthly_cap_gb,
            retention_days_override = excluded.retention_days_override,
            segment_sec_override = excluded.segment_sec_override,
            timezone = excluded.timezone,
            enabled = excluded.enabled,
            capabilities_json = excluded.capabilities_json,
            last_seen_at = excluded.last_seen_at,
            paused_until_utc = excluded.paused_until_utc,
            last_error_code = excluded.last_error_code,
            last_snapshot_path = excluded.last_snapshot_path,
            driver = excluded.driver,
            provider_account_id = excluded.provider_account_id,
            source_config_enc = excluded.source_config_enc,
            network_scope = excluded.network_scope,
            recording_mode = excluded.recording_mode,
            recording_schedule_json = excluded.recording_schedule_json,
            expected_offline_until_utc = excluded.expected_offline_until_utc,
            timezone_confirmed = excluded.timezone_confirmed;
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    camera.id,
                    camera.name,
                    camera.device_id,
                    camera.channel,
                    camera.username,
                    camera.password_enc,
                    camera.relay_mode,
                    camera.default_stream,
                    int(camera.record_audio),
                    camera.auto_revert_min,
                    camera.monthly_cap_gb,
                    camera.retention_days_override,
                    camera.segment_sec_override,
                    camera.timezone,
                    int(camera.enabled),
                    camera.capabilities_json,
                    camera.last_seen_at,
                    camera.paused_until_utc,
                    camera.last_error_code,
                    camera.last_snapshot_path,
                    camera.driver,
                    camera.provider_account_id,
                    camera.source_config_enc,
                    camera.network_scope,
                    camera.recording_mode,
                    camera.recording_schedule_json,
                    camera.expected_offline_until_utc,
                    int(camera.timezone_confirmed),
                ),
            )

    def get_by_id(self, camera_id: str) -> CameraRecord | None:
        """Fetch one camera by ID or return None if absent."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
        return _row_to_camera(row) if row is not None else None

    def list_all(self) -> list[CameraRecord]:
        """Return all configured cameras ordered deterministically."""
        with self._db.transaction() as tx:
            rows = tx.execute(
                "SELECT * FROM cameras ORDER BY name ASC, device_id ASC, channel ASC"
            ).fetchall()
        return [_row_to_camera(r) for r in rows]

    def list_by_provider_account(self, provider_account_id: str) -> list[CameraRecord]:
        """Return all cameras linked to a specific configured provider account."""
        with self._db.transaction() as tx:
            rows = tx.execute(
                "SELECT * FROM cameras WHERE provider_account_id = ? "
                "ORDER BY name ASC, device_id ASC, channel ASC",
                (provider_account_id,),
            ).fetchall()
        return [_row_to_camera(r) for r in rows]

    def update_runtime_state(
        self,
        camera_id: str,
        last_seen_at: str | None = None,
        paused_until_utc: str | None = None,
        last_error_code: str | None = None,
        capabilities_json: str | None = None,
        last_snapshot_path: str | None = None,
    ) -> None:
        """Update non-credential operational state columns using fixed parameterized SQL."""
        sql = """
        UPDATE cameras
        SET last_seen_at = COALESCE(?, last_seen_at),
            paused_until_utc = ?,
            last_error_code = ?,
            capabilities_json = COALESCE(?, capabilities_json),
            last_snapshot_path = COALESCE(?, last_snapshot_path)
        WHERE id = ?;
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    last_seen_at,
                    paused_until_utc,
                    last_error_code,
                    capabilities_json,
                    last_snapshot_path,
                    camera_id,
                ),
            )

    def update_recording_config_batch(
        self,
        camera_ids: Sequence[str],
        recording_mode: str,
        recording_schedule_json: str,
    ) -> int:
        """Atomically apply recording mode and schedule JSON to all target cameras."""
        try:
            RecordingMode(recording_mode)
        except ValueError as exc:
            raise ValidationError(f"Unsupported recording_mode: {recording_mode!r}") from exc
        if not camera_ids:
            return 0
        sql = """
        UPDATE cameras
        SET recording_mode = ?,
            recording_schedule_json = ?
        WHERE id = ?;
        """
        updated = 0
        with self._db.transaction() as tx:
            for cam_id in camera_ids:
                cur = tx.execute(sql, (recording_mode, recording_schedule_json, cam_id))
                updated += cur.rowcount
        return updated

    def set_expected_offline_until(
        self,
        camera_id: str,
        expected_offline_until_utc: str | None,
    ) -> None:
        """Persist or clear bounded reboot expected-offline grace deadline in SQLite."""
        sql = "UPDATE cameras SET expected_offline_until_utc = ? WHERE id = ?;"
        with self._db.transaction() as tx:
            tx.execute(sql, (expected_offline_until_utc, camera_id))

    def delete(self, camera_id: str) -> bool:
        """Delete camera row by ID and return True when a row was removed."""
        with self._db.transaction() as tx:
            cur = tx.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            return cur.rowcount > 0
