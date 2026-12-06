"""Parameterized SQLite repository implementing Domain AuthRepository.

Architectural Layer: Persistence Infrastructure.
Security Invariant: All queries are strictly parameterized and never log password/key hashes.
"""

from __future__ import annotations

import sqlite3

from app.db.database import SqliteDatabase
from app.domain.models import ApiKeyRecord, UserRecord


def _row_to_user(row: sqlite3.Row) -> UserRecord:
    """Map one SQLite ``users`` row onto an immutable UserRecord."""
    return UserRecord(
        id=str(row["id"]),
        username=str(row["username"]),
        password_hash=str(row["password_hash"]),
        role=str(row["role"]),
        created_at=str(row["created_at"]),
    )


def _row_to_api_key(row: sqlite3.Row) -> ApiKeyRecord:
    """Map one SQLite ``api_keys`` row onto an immutable ApiKeyRecord."""
    return ApiKeyRecord(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        name=str(row["name"]),
        key_prefix=str(row["key_prefix"]),
        key_hash=str(row["key_hash"]),
        role=str(row["role"]),
        created_at=str(row["created_at"]),
        last_used_at=str(row["last_used_at"]) if row["last_used_at"] is not None else None,
        revoked_at=str(row["revoked_at"]) if row["revoked_at"] is not None else None,
    )


class SqliteAuthRepository:
    """SQLite WAL repository managing local web users and hashed Bearer API keys."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def upsert_user(self, user: UserRecord) -> None:
        """Insert or update a local web user keyed cleanly on unique username."""
        sql = """
        INSERT INTO users (id, username, password_hash, role, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            password_hash = excluded.password_hash,
            role = excluded.role;
        """
        with self._db.transaction() as tx:
            tx.execute(sql, (user.id, user.username, user.password_hash, user.role, user.created_at))

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        """Fetch one user by ID or return None if absent."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row) if row is not None else None

    def get_user_by_username(self, username: str) -> UserRecord | None:
        """Fetch one user by exact unique username or return None if absent."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return _row_to_user(row) if row is not None else None

    def list_users(self) -> list[UserRecord]:
        """Return all local web users ordered deterministically by username."""
        with self._db.transaction() as tx:
            rows = tx.execute("SELECT * FROM users ORDER BY username ASC").fetchall()
        return [_row_to_user(r) for r in rows]

    def delete_user(self, user_id: str) -> bool:
        """Delete a user row by ID and return True if removed."""
        with self._db.transaction() as tx:
            cur = tx.execute("DELETE FROM users WHERE id = ?", (user_id,))
            return cur.rowcount > 0

    def count_users(self) -> int:
        """Return total number of local web accounts."""
        with self._db.transaction() as tx:
            row = tx.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        assert row is not None
        return int(row["cnt"])

    def insert_api_key(self, record: ApiKeyRecord) -> None:
        """Persist a newly minted hashed Bearer API key."""
        sql = """
        INSERT INTO api_keys (
            id, user_id, name, key_prefix, key_hash, role, created_at, last_used_at, revoked_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    record.id,
                    record.user_id,
                    record.name,
                    record.key_prefix,
                    record.key_hash,
                    record.role,
                    record.created_at,
                    record.last_used_at,
                    record.revoked_at,
                ),
            )

    def get_api_key_by_hash(self, key_hash: str) -> ApiKeyRecord | None:
        """Fetch API key metadata matching SHA-256 ``key_hash`` or None."""
        with self._db.transaction() as tx:
            row = tx.execute(
                "SELECT * FROM api_keys WHERE key_hash = ?",
                (key_hash,),
            ).fetchone()
        return _row_to_api_key(row) if row is not None else None

    def list_api_keys(self, user_id: str | None = None) -> list[ApiKeyRecord]:
        """List API keys ordered newest-first, optionally scoped to one user."""
        with self._db.transaction() as tx:
            if user_id is None:
                rows = tx.execute(
                    "SELECT * FROM api_keys ORDER BY created_at DESC, name ASC"
                ).fetchall()
            else:
                rows = tx.execute(
                    "SELECT * FROM api_keys WHERE user_id = ? ORDER BY created_at DESC, name ASC",
                    (user_id,),
                ).fetchall()
        return [_row_to_api_key(r) for r in rows]

    def touch_api_key(self, key_id: str, used_at_utc: str) -> None:
        """Record latest usage timestamp for an active API key."""
        with self._db.transaction() as tx:
            tx.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE id = ?",
                (used_at_utc, key_id),
            )

    def revoke_api_key(self, key_id: str, revoked_at_utc: str) -> bool:
        """Mark an active API key revoked; returns True if an unrevoked key was updated."""
        with self._db.transaction() as tx:
            cur = tx.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (revoked_at_utc, key_id),
            )
            return cur.rowcount > 0
