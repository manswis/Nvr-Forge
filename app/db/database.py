"""SQLite WAL database engine, schema migrations, and pre-migration backup guard.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import DatabaseError

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
"""

_V1_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    device_id TEXT NOT NULL,
    channel INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL,
    password_enc TEXT NOT NULL,
    relay_mode TEXT NOT NULL DEFAULT 'cloud_tcp',
    default_stream INTEGER NOT NULL DEFAULT 1,
    record_audio INTEGER NOT NULL DEFAULT 1,
    auto_revert_min INTEGER NOT NULL DEFAULT 15,
    monthly_cap_gb REAL,
    retention_days_override INTEGER,
    segment_sec_override INTEGER,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    enabled INTEGER NOT NULL DEFAULT 1,
    capabilities_json TEXT,
    last_seen_at TEXT,
    paused_until_utc TEXT,
    last_error_code TEXT,
    last_snapshot_path TEXT,
    UNIQUE(device_id, channel)
);

CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    stream_type INTEGER NOT NULL,
    codec TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    has_audio INTEGER NOT NULL DEFAULT 1,
    file_path TEXT NOT NULL UNIQUE,
    is_locked INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recordings_cam_time
    ON recordings (camera_id, start_utc, end_utc);
CREATE INDEX IF NOT EXISTS idx_recordings_retention
    ON recordings (is_locked, end_utc);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    camera_id TEXT,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_cam_ts ON events (camera_id, ts_utc);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log (ts_utc);

CREATE TABLE IF NOT EXISTS bandwidth_daily (
    day_utc TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    bytes_rx INTEGER NOT NULL DEFAULT 0,
    clips_written INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(day_utc, camera_id)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
"""

_V2_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS provider_accounts (
    id TEXT PRIMARY KEY,
    provider_type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    account_label TEXT NOT NULL DEFAULT '',
    credentials_enc TEXT,
    last_sync_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_provider_accounts_type
    ON provider_accounts (provider_type);

ALTER TABLE cameras ADD COLUMN driver TEXT NOT NULL DEFAULT 'kp2p_cloud';
ALTER TABLE cameras ADD COLUMN provider_account_id TEXT
    REFERENCES provider_accounts(id) ON DELETE SET NULL;
ALTER TABLE cameras ADD COLUMN source_config_enc TEXT;
ALTER TABLE cameras ADD COLUMN network_scope TEXT NOT NULL DEFAULT 'wan_4g';
CREATE INDEX IF NOT EXISTS idx_cameras_provider_account
    ON cameras (provider_account_id);
"""

_V3_MIGRATION_SQL = f"""
ALTER TABLE cameras
    ADD COLUMN recording_mode TEXT NOT NULL DEFAULT 'continuous';
ALTER TABLE cameras
    ADD COLUMN recording_schedule_json TEXT NOT NULL DEFAULT '[]'
    CHECK (
        json_valid(recording_schedule_json)
        AND length(recording_schedule_json) <= {AppConstants.SCHEDULE_MAX_JSON_BYTES}
    );
"""

_V4_MIGRATION_SQL = """
ALTER TABLE cameras
    ADD COLUMN expected_offline_until_utc TEXT;
"""

_V5_MIGRATION_SQL = """
ALTER TABLE cameras
    ADD COLUMN timezone_confirmed INTEGER NOT NULL DEFAULT 0;
UPDATE cameras
    SET timezone_confirmed = 1
    WHERE timezone != 'UTC';
"""

_V6_MIGRATION_SQL = """
ALTER TABLE recordings
    ADD COLUMN sprite_rel_path TEXT;
ALTER TABLE recordings
    ADD COLUMN sprite_meta_json TEXT;
"""

_V7_MIGRATION_SQL = f"""
CREATE TABLE IF NOT EXISTS telemetry_samples (
    ts_bucket_utc TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    state TEXT NOT NULL,
    bitrate_kbps REAL NOT NULL DEFAULT 0,
    fps REAL NOT NULL DEFAULT 0,
    loss_pct REAL NOT NULL DEFAULT 0,
    signal_dbm REAL,
    disk_write_p95_ms REAL,
    cpu_pct REAL,
    mem_used_mb REAL,
    mem_total_mb REAL,
    temp_c REAL,
    ai_p95_ms REAL,
    dropped_frames INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ts_bucket_utc, camera_id)
);
CREATE INDEX IF NOT EXISTS idx_telemetry_samples_ts
    ON telemetry_samples (ts_bucket_utc);

CREATE TABLE IF NOT EXISTS incidents (
    incident_key TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    ended_at_utc TEXT,
    failed_stage INTEGER,
    diagnosed INTEGER NOT NULL DEFAULT 0,
    cause TEXT NOT NULL DEFAULT '',
    ack_at_utc TEXT,
    ack_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_started
    ON incidents (started_at_utc DESC);

CREATE TABLE IF NOT EXISTS incident_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_key TEXT NOT NULL REFERENCES incidents(incident_key) ON DELETE CASCADE,
    created_at_utc TEXT NOT NULL,
    author TEXT NOT NULL,
    note_text TEXT NOT NULL CHECK (length(note_text) <= {AppConstants.TELEMETRY_INCIDENT_NOTE_MAX_LEN})
);
CREATE INDEX IF NOT EXISTS idx_incident_notes_key
    ON incident_notes (incident_key, id);
"""

_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, _V1_MIGRATION_SQL),
    (2, _V2_MIGRATION_SQL),
    (3, _V3_MIGRATION_SQL),
    (4, _V4_MIGRATION_SQL),
    (5, _V5_MIGRATION_SQL),
    (6, _V6_MIGRATION_SQL),
    (7, _V7_MIGRATION_SQL),
)


def _default_utc_iso() -> str:
    """Return canonical UTC ISO-8601 timestamp string."""
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class SqliteDatabase:
    """Manages SQLite WAL connections, backups, and idempotent schema migrations."""

    def __init__(
        self,
        db_path: Path,
        utc_now: Callable[[], str] | None = None,
    ) -> None:
        self._db_path = db_path
        self._utc_now = utc_now or _default_utc_iso

    @property
    def db_path(self) -> Path:
        """Return configured SQLite database file path."""
        return self._db_path

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured for WAL concurrency and integrity."""
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, timeout=AppConstants.DB_BUSY_TIMEOUT_MS / 1000.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(f"PRAGMA busy_timeout={AppConstants.DB_BUSY_TIMEOUT_MS};")
            conn.execute("PRAGMA foreign_keys=ON;")
            return conn
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to connect SQLite database: {exc}") from exc

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a transactional SQLite connection, committing cleanly or rolling back."""
        conn = self.connect()
        try:
            with conn:
                yield conn
        except sqlite3.Error as exc:
            raise DatabaseError(f"SQLite transaction error: {exc}") from exc
        finally:
            conn.close()

    def _create_pre_migration_backup(self) -> Path:
        """Checkpoint WAL and copy existing database before applying schema changes."""
        conn = self.connect()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            conn.close()
        backup_path = self._db_path.with_name(
            f"{self._db_path.name}{AppConstants.DB_BACKUP_SUFFIX}"
        )
        shutil.copy2(self._db_path, backup_path)
        return backup_path

    def initialize(self) -> Path | None:
        """Initialize schema tables and run pending migrations safely with backup guard."""
        existed_with_data = self._db_path.exists() and self._db_path.stat().st_size > 0
        conn = self.connect()
        try:
            conn.executescript(_SCHEMA_MIGRATIONS_DDL)
            rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
            applied = {int(row["version"]) for row in rows}
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed inspecting schema_migrations: {exc}") from exc
        finally:
            conn.close()

        pending = [(ver, sql) for ver, sql in _MIGRATIONS if ver not in applied]
        if not pending:
            return None

        backup_path = self._create_pre_migration_backup() if existed_with_data else None
        with self.transaction() as tx:
            for ver, sql in pending:
                tx.executescript(sql)
                tx.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (ver, self._utc_now()),
                )
        self._db_path.chmod(AppConstants.SECRET_FILE_MODE)
        return backup_path
