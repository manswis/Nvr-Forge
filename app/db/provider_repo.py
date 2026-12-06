"""Parameterized SQLite repository implementing Domain ProviderAccountRepository.

Architectural Layer: Persistence Infrastructure.
"""

from __future__ import annotations

import sqlite3

from app.db.database import SqliteDatabase
from app.domain.errors import ValidationError
from app.domain.models import ProviderAccountRecord


def _row_to_provider_account(row: sqlite3.Row) -> ProviderAccountRecord:
    """Map one SQLite row onto an immutable ProviderAccountRecord."""
    return ProviderAccountRecord(
        id=str(row["id"]),
        provider_type=str(row["provider_type"]),
        display_name=str(row["display_name"]),
        account_label=str(row["account_label"]),
        credentials_enc=(
            str(row["credentials_enc"]) if row["credentials_enc"] is not None else None
        ),
        last_sync_at=str(row["last_sync_at"]) if row["last_sync_at"] is not None else None,
        enabled=bool(row["enabled"]),
        created_at=str(row["created_at"]),
    )


class SqliteProviderAccountRepository:
    """SQLite WAL repository for managing configured multi-provider accounts."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    def upsert(self, account: ProviderAccountRecord) -> None:
        """Insert or update a configured provider account row."""
        if not account.id.strip() or not account.provider_type.strip():
            raise ValidationError("Provider account id and provider_type must be non-empty")
        if not account.display_name.strip():
            raise ValidationError("Provider account display_name must be non-empty")
        sql = """
        INSERT INTO provider_accounts (
            id, provider_type, display_name, account_label,
            credentials_enc, last_sync_at, enabled, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            provider_type = excluded.provider_type,
            display_name = excluded.display_name,
            account_label = excluded.account_label,
            credentials_enc = excluded.credentials_enc,
            last_sync_at = excluded.last_sync_at,
            enabled = excluded.enabled;
        """
        with self._db.transaction() as tx:
            tx.execute(
                sql,
                (
                    account.id,
                    account.provider_type,
                    account.display_name,
                    account.account_label,
                    account.credentials_enc,
                    account.last_sync_at,
                    int(account.enabled),
                    account.created_at,
                ),
            )

    def get_by_id(self, account_id: str) -> ProviderAccountRecord | None:
        """Return provider account by ID or None if absent."""
        with self._db.transaction() as tx:
            row = tx.execute(
                "SELECT * FROM provider_accounts WHERE id = ?",
                (account_id,),
            ).fetchone()
        return _row_to_provider_account(row) if row is not None else None

    def list_all(self) -> list[ProviderAccountRecord]:
        """Return all provider accounts sorted deterministically by name and type."""
        with self._db.transaction() as tx:
            rows = tx.execute(
                "SELECT * FROM provider_accounts ORDER BY display_name ASC, provider_type ASC"
            ).fetchall()
        return [_row_to_provider_account(r) for r in rows]

    def mark_synced(self, account_id: str, synced_at_utc: str) -> bool:
        """Record latest sync timestamp for one provider account."""
        if not synced_at_utc.strip():
            raise ValidationError("synced_at_utc must be non-empty")
        with self._db.transaction() as tx:
            cur = tx.execute(
                "UPDATE provider_accounts SET last_sync_at = ? WHERE id = ?",
                (synced_at_utc, account_id),
            )
            return cur.rowcount > 0

    def delete(self, account_id: str) -> bool:
        """Delete a provider account row (linked cameras detach cleanly via ON DELETE SET NULL)."""
        with self._db.transaction() as tx:
            cur = tx.execute("DELETE FROM provider_accounts WHERE id = ?", (account_id,))
            return cur.rowcount > 0
