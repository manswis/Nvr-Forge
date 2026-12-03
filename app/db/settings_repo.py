"""Parameterized SQLite repository for key/value settings and local web users.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

from app.db.database import SqliteDatabase
from app.domain.models import UserRecord


class SqliteSettingsRepository:
    """SQLite WAL repository implementing Domain SettingsRepository."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def get_setting(self, key: str) -> str | None:
        """Fetch raw setting JSON or ciphertext token for ``key``."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value_json"]) if row is not None else None

    def set_setting(self, key: str, value_json: str, updated_at: str) -> None:
        """Upsert raw setting JSON or encrypted secret value for ``key``."""
        sql = """
        INSERT INTO settings (key, value_json, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at;
        """
        with self._db.transaction() as tx:
            tx.execute(sql, (key, value_json, updated_at))

    def upsert_user(self, user: UserRecord) -> None:
        """Insert or update a local NVR-Forge web user."""
        sql = """
        INSERT INTO users (id, username, password_hash, role, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            password_hash = excluded.password_hash,
            role = excluded.role;
        """
        with self._db.transaction() as tx:
            tx.execute(sql, (user.id, user.username, user.password_hash, user.role, user.created_at))

    def get_user_by_username(self, username: str) -> UserRecord | None:
        """Return matching UserRecord or None."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            return None
        return UserRecord(
            id=str(row["id"]),
            username=str(row["username"]),
            password_hash=str(row["password_hash"]),
            role=str(row["role"]),
            created_at=str(row["created_at"]),
        )

    def count_users(self) -> int:
        """Return total number of local web accounts."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        assert row is not None
        return int(row["cnt"])
