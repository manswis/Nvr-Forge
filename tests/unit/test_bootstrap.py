"""Exhaustive unit tests for composition root app/bootstrap.py."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from app import recorder_main, supervisor_main, web_main
from app.bootstrap import (
    build_process_supervisor,
    build_recorder_manager,
    build_web_app,
    load_runtime_settings,
    prepare_mediamtx_config,
)
from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.domain.enums import CameraDriver, NetworkScope
from app.domain.models import CameraRecord, RtspSourceConfig
from app.services.providers.rtsp_provider import serialize_rtsp_source_config
from app.services.vault import AesGcmVault, load_or_create_master_key


@pytest.mark.unit
def test_bootstrap_settings_mediamtx_config_and_wiring(tmp_path: Path) -> None:
    """Verifies env loading, repr redaction, 0600 mediamtx.yml rendering, and wiring."""
    data_dir = tmp_path / "data"
    storage_dir = tmp_path / "storage"
    leases_dir = tmp_path / "leases"
    sock = tmp_path / "recorder.sock"

    settings = load_runtime_settings(
        {
            "NVR_DATA_DIR": str(data_dir),
            "NVR_STORAGE_DIR": str(storage_dir),
            "NVR_LEASES_DIR": str(leases_dir),
            "NVR_IPC_SOCKET": str(sock),
            "NVR_SEGMENT_SEC": "300",
            "NVR_RETENTION_DAYS": "14",
            "NVR_MAX_STORAGE_GB": "100",
            "NVR_MIN_FREE_DISK_GB": "5",
            "NVR_REQUIRE_SEPARATE_USB_MOUNT": "false",
            "NVR_WEBRTC_ADDITIONAL_HOSTS": "192.168.1.50",
            "NVR_MEDIAMTX_INTERNAL_PASS": "super-secret-mtx-pass",
            "NVR_HEALTHCHECKS_URL": "https://hc-ping.com/secret-uuid",
        }
    )
    assert settings.segment_sec == 300
    assert settings.require_separate_usb_mount is False
    assert "super-secret-mtx-pass" not in repr(settings)
    assert "secret-uuid" not in repr(settings)

    # Default env loading (empty dict & implicit os.environ) uses safe defaults & per-boot secret
    defaults = load_runtime_settings({})
    assert defaults.segment_sec == AppConstants.DEFAULT_SEGMENT_SEC
    assert defaults.require_separate_usb_mount is True
    assert len(defaults.mediamtx_internal_password) >= 24
    os_defaults = load_runtime_settings()
    assert os_defaults.segment_sec > 0
    assert callable(recorder_main.run_recorder_daemon)
    assert callable(supervisor_main.run_supervisor_daemon)
    assert callable(web_main.run_web_server)

    # Seed DB with 1 KP2P camera (with segment override) + 1 local RTSP camera
    db = SqliteDatabase(data_dir / AppConstants.DB_FILENAME)
    db.initialize()
    vault = AesGcmVault(load_or_create_master_key(data_dir))
    cam_repo = SqliteCameraRepository(db)
    cam_repo.upsert(
        CameraRecord(
            "1",
            "50ft Road",
            "6233744713",
            0,
            "admin",
            vault.encrypt("pw1"),
            segment_sec_override=600,
        )
    )
    rtsp_json = serialize_rtsp_source_config(
        RtspSourceConfig(main_rtsp_url="rtsp://admin:pw@192.168.1.50:554/s1")
    )
    cam_repo.upsert(
        CameraRecord(
            "2",
            "Driveway",
            "rtsp:0123456789abcdef",
            0,
            "admin",
            vault.encrypt("pw2"),
            driver=CameraDriver.RTSP.value,
            source_config_enc=vault.encrypt(rtsp_json),
            network_scope=NetworkScope.LAN.value,
        )
    )

    cfg_path = prepare_mediamtx_config(settings)
    assert cfg_path.is_file()
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    rendered = cfg_path.read_text(encoding="utf-8")
    assert "recordSegmentDuration: 300s" in rendered
    assert "recordSegmentDuration: 600s" in rendered
    assert "rtsp://admin:pw@192.168.1.50:554/s1" in rendered
    assert "runOnRecordSegmentComplete:" in rendered
    assert "-m app.segment_hook --socket" in rendered

    mgr = build_recorder_manager(settings)
    assert mgr.storage_healthy is True

    sup = build_process_supervisor(settings, mediamtx_binary="/usr/local/bin/mediamtx")
    assert list(sup.states().keys()) == ["mediamtx", "nvr-recorder"]

    sup_full = build_process_supervisor(
        settings, mediamtx_binary="/usr/local/bin/mediamtx", include_web=True
    )
    assert list(sup_full.states().keys()) == ["mediamtx", "nvr-recorder", "nvr-web"]

    web_app = build_web_app(settings)
    assert web_app.title == "NVR-Forge Control API"
