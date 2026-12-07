"""Exhaustive unit tests for SQLite WAL database, pre-migration backups, and all repositories."""

from __future__ import annotations

import sqlite3
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import (
    _SCHEMA_MIGRATIONS_DDL,
    _V1_MIGRATION_SQL,
    _V2_MIGRATION_SQL,
    SqliteDatabase,
)
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.db.settings_repo import SqliteSettingsRepository
from app.domain.enums import CameraDriver, NetworkScope, RecordingMode
from app.domain.errors import DatabaseError, ValidationError
from app.domain.models import CameraRecord, ProviderAccountRecord, RecordingClip, UserRecord


@pytest.mark.unit
def test_sqlite_database_init_wal_permissions_and_backup_guard(tmp_path: Path) -> None:
    """Proves WAL activation, 0600 permissions, idempotency, pre-migration backup, and errors."""
    db_file = tmp_path / "control" / AppConstants.DB_FILENAME
    db = SqliteDatabase(db_file, utc_now=lambda: "2026-12-03T12:00:00Z")

    # Initial creation on empty path produces no pre-migration backup
    assert db.initialize() is None
    assert db.db_path == db_file
    assert stat.S_IMODE(db_file.stat().st_mode) == 0o600
    assert db.initialize() is None  # Already migrated -> fast no-op

    # Verify WAL + foreign_keys enabled
    with db.transaction() as tx:
        mode = tx.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

    # Simulate an existing DB needing a pending migration -> must create .pre_migration.bak
    existing_db = tmp_path / "existing.db"
    raw_conn = sqlite3.connect(existing_db)
    raw_conn.execute("CREATE TABLE legacy_marker (v INTEGER);")
    raw_conn.execute("INSERT INTO legacy_marker VALUES (1);")
    raw_conn.commit()
    raw_conn.close()

    upgraded = SqliteDatabase(existing_db, utc_now=lambda: "2026-12-03T12:05:00Z")
    bak = upgraded.initialize()
    assert bak is not None and bak.exists()
    assert bak.name == f"existing.db{AppConstants.DB_BACKUP_SUFFIX}"

    # Error handling: directory path triggers DatabaseError on connect/init; bad SQL triggers transaction error
    dir_as_db = tmp_path / "is_a_dir"
    dir_as_db.mkdir()
    bad_db = SqliteDatabase(dir_as_db)
    with pytest.raises(DatabaseError):
        bad_db.connect()
    with pytest.raises(DatabaseError):
        bad_db.initialize()

    with pytest.raises(DatabaseError), db.transaction() as tx:
        tx.execute("SELECT * FROM non_existent_table_xyz;")

    # Force SQL failure inside schema_migrations inspection
    corrupt_db = SqliteDatabase(tmp_path / "corrupt.db")
    c_conn = sqlite3.connect(corrupt_db.db_path)
    c_conn.execute("CREATE TABLE schema_migrations (wrong_col TEXT);")
    c_conn.commit()
    c_conn.close()
    with pytest.raises(DatabaseError, match="Failed inspecting schema_migrations"):
        corrupt_db.initialize()


@pytest.mark.unit
def test_camera_repository_crud_upsert_and_sql_injection_safety(tmp_path: Path) -> None:
    """Covers CameraRecord insert, conflict update, coalesce state updates, injection literal, and delete."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteCameraRepository(db)

    assert repo.list_all() == []
    assert repo.get_by_id("missing") is None
    assert repo.delete("missing") is False

    cam1 = CameraRecord(
        id="cam_1",
        name="Front Gate",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:abc",
        monthly_cap_gb=250.5,
        retention_days_override=14,
        segment_sec_override=180,
    )
    cam2 = CameraRecord(
        id="cam_2",
        name="Backyard'; DROP TABLE cameras; --",
        device_id="6116915405",
        channel=0,
        username="admin",
        password_enc="v1:def",
    )
    repo.upsert(cam1)
    repo.upsert(cam2)

    all_cams = repo.list_all()
    assert len(all_cams) == 2
    assert all_cams[0].id == "cam_2"  # Ordered alphabetically by name
    assert repo.get_by_id("cam_1") == cam1

    # Re-upsert same (device_id, channel) updates existing metadata cleanly
    updated_cam1 = CameraRecord(
        id="new_id_ignored_on_conflict",
        name="Front Driveway",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:rotated",
        default_stream=0,
        record_audio=False,
        enabled=False,
    )
    repo.upsert(updated_cam1)
    fetched = repo.get_by_id("cam_1")
    assert fetched is not None
    assert fetched.name == "Front Driveway"
    assert fetched.password_enc == "v1:rotated"
    assert fetched.default_stream == 0
    assert fetched.record_audio is False
    assert fetched.enabled is False

    # Partial runtime state update preserves omitted COALESCE fields
    repo.update_runtime_state(
        "cam_1",
        last_seen_at="2026-12-03T12:10:00Z",
        paused_until_utc="2026-12-03T12:25:00Z",
        last_error_code="offline_ecode",
        capabilities_json='{"sdCard":true}',
        last_snapshot_path="/app/data/snapshots/cam_1.jpg",
    )
    repo.update_runtime_state("cam_1", last_seen_at=None, paused_until_utc=None, last_error_code=None)
    after = repo.get_by_id("cam_1")
    assert after is not None
    assert after.last_seen_at == "2026-12-03T12:10:00Z"
    assert after.paused_until_utc is None
    assert after.capabilities_json == '{"sdCard":true}'
    assert after.last_snapshot_path == "/app/data/snapshots/cam_1.jpg"

    assert repo.delete("cam_1") is True
    assert repo.get_by_id("cam_1") is None


@pytest.mark.unit
def test_recording_repository_range_lock_and_retention_queries(tmp_path: Path) -> None:
    """Covers overlap ranges, MAX(is_locked) upsert safety, expiration, oldest pruning, and delete."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteRecordingRepository(db)

    assert repo.get_by_id("missing") is None
    assert repo.set_locked("missing", True) is False
    assert repo.delete_by_ids([]) == 0
    with pytest.raises(ValidationError):
        repo.list_oldest_unlocked(0)

    c1 = RecordingClip(
        id="clip_1",
        camera_id="cam_1",
        start_utc="2026-12-03T10:00:00Z",
        end_utc="2026-12-03T10:03:00Z",
        duration_sec=180.0,
        size_bytes=5_400_000,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=True,
        file_path="/storage/cam_1/10-00-00Z.mp4",
        is_locked=True,
        status="complete",
    )
    c2 = RecordingClip(
        id="clip_2",
        camera_id="cam_1",
        start_utc="2026-12-03T10:03:00Z",
        end_utc="2026-12-03T10:06:00Z",
        duration_sec=180.0,
        size_bytes=5_200_000,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=True,
        file_path="/storage/cam_1/10-03-00Z.mp4",
        is_locked=False,
        status="complete",
    )
    c3 = RecordingClip(
        id="clip_3",
        camera_id="cam_1",
        start_utc="2026-12-03T10:06:00Z",
        end_utc="2026-12-03T10:07:30Z",
        duration_sec=90.0,
        size_bytes=2_100_000,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=False,
        file_path="/storage/cam_1/10-06-00Z.mp4",
        is_locked=False,
        status="partial",
    )
    for clip in (c1, c2, c3):
        repo.upsert_clip(clip)

    # Re-upserting a locked clip with is_locked=False MUST preserve is_locked=True
    reindexed_c1 = replace(c1, is_locked=False, size_bytes=5_400_100)
    repo.upsert_clip(reindexed_c1)
    loaded_c1 = repo.get_by_id("clip_1")
    assert loaded_c1 is not None
    assert loaded_c1.is_locked is True
    assert loaded_c1.size_bytes == 5_400_100

    # Range overlap returns clip_2 + clip_3 when querying 10:03:01..10:06:30
    in_range = repo.list_in_range("cam_1", "2026-12-03T10:03:01Z", "2026-12-03T10:06:30Z")
    assert [c.id for c in in_range] == ["clip_2", "clip_3"]

    # Expired before 10:07:00 excludes locked clip_1 and excludes newer clip_3
    expired = repo.list_expired_unlocked("cam_1", "2026-12-03T10:07:00Z")
    assert [c.id for c in expired] == ["clip_2"]

    oldest = repo.list_oldest_unlocked(5)
    assert [c.id for c in oldest] == ["clip_2", "clip_3"]

    oldest_locked = repo.list_oldest_locked(5)
    assert [c.id for c in oldest_locked] == ["clip_1"]
    with pytest.raises(ValidationError):
        repo.list_oldest_locked(0)

    total_b, locked_b = repo.total_bytes_summary()
    assert total_b == 5_400_100 + 5_200_000 + 2_100_000
    assert locked_b == 5_400_100

    assert repo.set_locked("clip_1", False) is True
    assert repo.delete_by_ids(["clip_2", "clip_3"]) == 2
    assert repo.get_by_id("clip_2") is None


@pytest.mark.unit
def test_event_bandwidth_and_settings_repositories(tmp_path: Path) -> None:
    """Covers events, audit_log, bandwidth aggregation, settings KV, and users."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    ev_repo = SqliteEventRepository(db)
    cfg_repo = SqliteSettingsRepository(db)

    ev_repo.append_event("2026-12-03T10:00:00Z", "cam_1", "offline_ecode", "ecode=-1003")
    ev_repo.append_event("2026-12-03T10:01:00Z", None, "usb_offline", "sentinel missing")
    assert len(ev_repo.list_events(camera_id="cam_1", limit=10)) == 1
    assert len(ev_repo.list_events(camera_id=None, limit=10)) == 2
    with pytest.raises(ValidationError):
        ev_repo.list_events(limit=0)

    ev_repo.append_audit("2026-12-03T10:02:00Z", "admin", "set_timesync", "cam_1", "ok")
    audits = ev_repo.list_audit(limit=5)
    assert len(audits) == 1
    assert audits[0].action == "set_timesync"
    with pytest.raises(ValidationError):
        ev_repo.list_audit(limit=-1)

    assert ev_repo.sum_bandwidth_since("cam_1", "2026-12-01") == 0
    ev_repo.add_bandwidth_usage("2026-12-01", "cam_1", 1000, clips_delta=1)
    ev_repo.add_bandwidth_usage("2026-12-03", "cam_1", 2500, clips_delta=2)
    ev_repo.add_bandwidth_usage("2026-12-03", "cam_1", 500, clips_delta=1)
    assert ev_repo.sum_bandwidth_since("cam_1", "2026-12-02") == 3000
    assert ev_repo.sum_bandwidth_since("cam_1", "2026-12-01") == 4000
    with pytest.raises(ValidationError):
        ev_repo.add_bandwidth_usage("2026-12-03", "cam_1", -1)

    assert cfg_repo.get_setting("missing") is None
    cfg_repo.set_setting("webhook.config", '{"enabled":true}', "2026-12-03T10:00:00Z")
    cfg_repo.set_setting("webhook.config", '{"enabled":false}', "2026-12-03T10:05:00Z")
    assert cfg_repo.get_setting("webhook.config") == '{"enabled":false}'

    assert cfg_repo.count_users() == 0
    assert cfg_repo.get_user_by_username("manoj") is None
    usr = UserRecord("u_1", "manoj", "$argon2id$h1", "admin", "2026-12-03T10:00:00Z")
    cfg_repo.upsert_user(usr)
    cfg_repo.upsert_user(UserRecord("u_1", "manoj", "$argon2id$h2", "viewer", "2026-12-03T10:00:00Z"))
    assert cfg_repo.count_users() == 1
    loaded_u = cfg_repo.get_user_by_username("manoj")
    assert loaded_u is not None
    assert loaded_u.password_hash == "$argon2id$h2"
    assert loaded_u.role == "viewer"


@pytest.mark.unit
def test_provider_account_repository_and_camera_multi_provider_linkage(tmp_path: Path) -> None:
    """Covers provider_accounts CRUD, opt-in credentials, camera linking, and ON DELETE SET NULL."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    prov_repo = SqliteProviderAccountRepository(db)
    cam_repo = SqliteCameraRepository(db)

    assert prov_repo.list_all() == []
    assert prov_repo.get_by_id("missing") is None
    assert prov_repo.mark_synced("missing", "2026-12-05T10:00:00Z") is False
    assert prov_repo.delete("missing") is False

    # Validation guards
    with pytest.raises(ValidationError):
        prov_repo.upsert(ProviderAccountRecord("", "truecloud", "Farm", "+91"))
    with pytest.raises(ValidationError):
        prov_repo.upsert(ProviderAccountRecord("p1", "", "Farm", "+91"))
    with pytest.raises(ValidationError):
        prov_repo.upsert(ProviderAccountRecord("p1", "truecloud", "   ", "+91"))
    with pytest.raises(ValidationError):
        prov_repo.mark_synced("p1", "   ")

    acc1 = ProviderAccountRecord(
        id="prov_farm",
        provider_type="truecloud",
        display_name="Farm TrueCloud",
        account_label="+919986027635",
        credentials_enc=None,
        created_at="2026-12-05T09:00:00Z",
    )
    acc2 = ProviderAccountRecord(
        id="prov_home",
        provider_type="truecloud",
        display_name="Alpha Home Account",
        account_label="home@example.com",
        credentials_enc="v1:optin_secret",
        created_at="2026-12-05T09:01:00Z",
    )
    prov_repo.upsert(acc1)
    prov_repo.upsert(acc2)
    listed = prov_repo.list_all()
    assert [a.id for a in listed] == ["prov_home", "prov_farm"]
    assert prov_repo.get_by_id("prov_farm") == acc1

    # Opt-in credential update & mark_synced
    prov_repo.upsert(replace(acc1, credentials_enc="v1:now_saved"))
    assert prov_repo.mark_synced("prov_farm", "2026-12-05T10:15:00Z") is True
    synced = prov_repo.get_by_id("prov_farm")
    assert synced is not None
    assert synced.credentials_enc == "v1:now_saved"
    assert synced.last_sync_at == "2026-12-05T10:15:00Z"

    # Link both a cloud camera and a local RTSP camera
    cam_cloud = CameraRecord(
        id="cam_cloud",
        name="50ft Road",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:cam_pw",
        driver=CameraDriver.KP2P_CLOUD.value,
        provider_account_id="prov_farm",
        network_scope=NetworkScope.WAN_4G.value,
    )
    cam_lan = CameraRecord(
        id="cam_lan",
        name="Driveway PoE",
        device_id="rtsp:0123456789abcdef",
        channel=0,
        username="admin",
        password_enc="v1:rtsp_pw",
        driver=CameraDriver.RTSP.value,
        provider_account_id=None,
        source_config_enc="v1:rtsp_src_json",
        network_scope=NetworkScope.LAN.value,
    )
    cam_repo.upsert(cam_cloud)
    cam_repo.upsert(cam_lan)
    assert [c.id for c in cam_repo.list_by_provider_account("prov_farm")] == ["cam_cloud"]
    loaded_lan = cam_repo.get_by_id("cam_lan")
    assert loaded_lan is not None
    assert loaded_lan.driver == CameraDriver.RTSP.value
    assert loaded_lan.source_config_enc == "v1:rtsp_src_json"
    assert loaded_lan.network_scope == NetworkScope.LAN.value

    # Deleting provider account detaches camera cleanly via ON DELETE SET NULL
    assert prov_repo.delete("prov_farm") is True
    detached = cam_repo.get_by_id("cam_cloud")
    assert detached is not None
    assert detached.provider_account_id is None
    assert cam_repo.list_by_provider_account("prov_farm") == []


@pytest.mark.unit
def test_v2_to_v3_migration_and_recording_schedule_constraints(tmp_path: Path) -> None:
    """Proves v2->v3 upgrade preserves rows with defaults and enforces schedule DB constraints."""
    db_file = tmp_path / "upgrade_v2_to_v3.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(_SCHEMA_MIGRATIONS_DDL)
    conn.executescript(_V1_MIGRATION_SQL)
    conn.executescript(_V2_MIGRATION_SQL)
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (1, '2026-12-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (2, '2026-12-02T00:00:00Z')"
    )
    conn.execute(
        """
        INSERT INTO cameras (
            id, name, device_id, channel, username, password_enc
        ) VALUES ('cam_v2', '50ft Road', '6233744713', 0, 'admin', 'v1:legacy')
        """
    )
    conn.commit()
    conn.close()

    db = SqliteDatabase(db_file, utc_now=lambda: "2026-12-06T12:00:00Z")
    bak = db.initialize()
    assert bak is not None and bak.exists()
    with db.transaction() as tx:
        versions = [r[0] for r in tx.execute("SELECT version FROM schema_migrations ORDER BY 1")]
    assert versions == list(range(1, AppConstants.DB_LATEST_SCHEMA_VERSION + 1))

    repo = SqliteCameraRepository(db)
    migrated = repo.get_by_id("cam_v2")
    assert migrated is not None
    assert migrated.recording_mode == RecordingMode.CONTINUOUS.value
    assert migrated.recording_schedule_json == "[]"
    assert migrated.expected_offline_until_utc is None

    repo.set_expected_offline_until("cam_v2", "2026-12-06T12:01:30Z")
    with_grace = repo.get_by_id("cam_v2")
    assert with_grace is not None
    assert with_grace.expected_offline_until_utc == "2026-12-06T12:01:30Z"
    repo.set_expected_offline_until("cam_v2", None)
    cleared = repo.get_by_id("cam_v2")
    assert cleared is not None and cleared.expected_offline_until_utc is None

    # Updating recording_mode + recording_schedule_json via upsert persists cleanly
    sched_json = (
        '[{"id":"w1","start_min":540,"end_min":1020,"days":[0,1,2,3,4],"kind":"continuous"}]'
    )
    repo.upsert(
        replace(
            migrated,
            recording_mode=RecordingMode.SCHEDULED.value,
            recording_schedule_json=sched_json,
        )
    )
    updated = repo.get_by_id("cam_v2")
    assert updated is not None
    assert updated.recording_mode == RecordingMode.SCHEDULED.value
    assert updated.recording_schedule_json == sched_json

    # Invalid recording_mode fails application-level ValidationError before touching SQLite
    with pytest.raises(ValidationError, match="Unsupported recording_mode"):
        repo.upsert(replace(updated, recording_mode="bogus_mode"))

    # Malformed JSON and >8192-byte JSON are rejected by SQLite v3 CHECK constraint
    with pytest.raises(DatabaseError):
        repo.upsert(replace(updated, recording_schedule_json="{not-valid-json"))
    oversized = "[" + (" " * AppConstants.SCHEDULE_MAX_JSON_BYTES) + "]"
    with pytest.raises(DatabaseError):
        repo.upsert(replace(updated, recording_schedule_json=oversized))

    # Batch atomic recording config update: empty, invalid mode, multi-row success, and rollback
    cam_b = CameraRecord(
        id="cam_b",
        name="30ft Road",
        device_id="6116915405",
        channel=0,
        username="admin",
        password_enc="v1:b",
    )
    repo.upsert(cam_b)
    assert repo.update_recording_config_batch([], RecordingMode.LIVE_ONLY.value, "[]") == 0
    with pytest.raises(ValidationError, match="Unsupported recording_mode"):
        repo.update_recording_config_batch(["cam_v2"], "bogus", "[]")
    assert (
        repo.update_recording_config_batch(
            ["cam_v2", "cam_b"], RecordingMode.LIVE_ONLY.value, sched_json
        )
        == 2
    )
    loaded_b = repo.get_by_id("cam_b")
    assert loaded_b is not None
    assert loaded_b.recording_mode == RecordingMode.LIVE_ONLY.value
    assert loaded_b.recording_schedule_json == sched_json
    with pytest.raises(DatabaseError):
        repo.update_recording_config_batch(["cam_v2", "cam_b"], RecordingMode.CONTINUOUS.value, "{")
    after_rollback = repo.get_by_id("cam_b")
    assert after_rollback is not None
    assert after_rollback.recording_mode == RecordingMode.LIVE_ONLY.value
