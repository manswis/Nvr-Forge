"""Composition root wiring NVR-Forge headless recorder and PID-1 supervisor graphs.

Architectural Layer: Composition Root (Application Startup Wiring).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI

from app.config import AppConstants
from app.db.auth_repo import SqliteAuthRepository
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.db.settings_repo import SqliteSettingsRepository
from app.db.telemetry_repo import SqliteTelemetryRepository
from app.domain.enums import CameraDriver
from app.domain.models import ProcessSpec, RetentionPolicy
from app.domain.schedule import compute_effective_state
from app.segment_hook import build_segment_complete_command
from app.services.auth_service import AuthService, SessionTokenSigner
from app.services.camera_service import CameraService
from app.services.clock_sync import SntpAndKernelClockSyncChecker
from app.services.event_bus import EventBus
from app.services.hardware_service import HardwareSettingsService
from app.services.kp2p.netsdk_client import Kp2pNetSdkTransport, NetSdkClient
from app.services.kp2p.srt_publisher import reap_orphan_ffmpeg_processes
from app.services.kp2p.ws_client import InBandRpcChannel
from app.services.mediamtx_manager import (
    MediaMtxControlClient,
    detect_webrtc_ice_hosts,
    generate_internal_secret,
    render_mediamtx_config,
)
from app.services.process_supervisor import ProcessSupervisor
from app.services.provider_service import ProviderService
from app.services.providers.registry import build_default_provider_registry
from app.services.providers.rtsp_provider import parse_rtsp_source_config
from app.services.recorder_manager import (
    RecorderManager,
    build_live_idle_rpc_executor,
    build_live_kp2p_session_runner,
)
from app.services.recording_indexer import RecordingIndexer
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper
from app.services.settings_service import SettingsService
from app.services.sprite_worker import SpriteWorkerQueue
from app.services.stream_proxy import StreamProxyService
from app.services.telemetry_sampler import TelemetrySampler
from app.services.telemetry_service import TelemetryService
from app.services.usb_guard import PosixMountInspector, UsbStorageGuard
from app.services.vault import AesGcmVault, load_or_create_master_key
from app.services.vod_service import FfmpegMediaTranscoder, VodService
from app.services.webhook_notifier import WebhookNotifier
from app.web.app_factory import create_web_app
from app.web.container import UdsRecorderIpcClient, WebAppContainer

_MEDIAMTX_DRAIN_ORDER = 10
_RECORDER_DRAIN_ORDER = 20
_WEB_DRAIN_ORDER = 30
_MEDIAMTX_CONFIG_FILENAME = "mediamtx.yml"
_MEDIAMTX_SECRET_ENV = "NVR_MEDIAMTX_INTERNAL_PASS"


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    """Typed runtime environment settings for headless recorder & PID-1 supervisor."""

    data_dir: Path
    storage_dir: Path
    leases_dir: Path
    ipc_socket_path: Path
    segment_sec: int
    retention_days: int
    max_storage_gb: float
    min_free_disk_gb: float
    require_separate_usb_mount: bool
    webrtc_extra_hosts: str
    mediamtx_internal_password: str
    master_key_env: str | None = None
    deadman_url: str | None = None
    web_host: str = AppConstants.WEB_DEFAULT_HOST
    web_port: int = AppConstants.WEB_DEFAULT_PORT
    allow_no_auth: bool = False
    enable_web: bool = True

    def __repr__(self) -> str:
        """Return safe representation redacting master key, internal secret, and URLs."""
        return (
            f"RuntimeSettings(data_dir={str(self.data_dir)!r}, "
            f"storage_dir={str(self.storage_dir)!r}, segment_sec={self.segment_sec}, "
            f"retention_days={self.retention_days})"
        )


def _parse_bool_env(raw: str | None, default: bool) -> bool:
    """Parse boolean environment variable safely."""
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def load_runtime_settings(env: Mapping[str, str] | None = None) -> RuntimeSettings:
    """Load typed RuntimeSettings from process environment with safe defaults."""
    source = env if env is not None else os.environ
    internal_pw = source.get(_MEDIAMTX_SECRET_ENV, "").strip() or generate_internal_secret()
    deadman_raw = source.get("NVR_HEALTHCHECKS_URL", "").strip()
    return RuntimeSettings(
        data_dir=Path(source.get("NVR_DATA_DIR", AppConstants.DEFAULT_DATA_DIR)),
        storage_dir=Path(source.get("NVR_STORAGE_DIR", AppConstants.DEFAULT_STORAGE_DIR)),
        leases_dir=Path(source.get("NVR_LEASES_DIR", AppConstants.LEASES_DIR_DEFAULT)),
        ipc_socket_path=Path(source.get("NVR_IPC_SOCKET", AppConstants.RECORDER_UDS_DEFAULT_PATH)),
        segment_sec=int(source.get("NVR_SEGMENT_SEC", str(AppConstants.DEFAULT_SEGMENT_SEC))),
        retention_days=int(
            source.get("NVR_RETENTION_DAYS", str(AppConstants.DEFAULT_RETENTION_DAYS))
        ),
        max_storage_gb=float(
            source.get("NVR_MAX_STORAGE_GB", str(AppConstants.RETENTION_DEFAULT_MAX_STORAGE_GB))
        ),
        min_free_disk_gb=float(
            source.get("NVR_MIN_FREE_DISK_GB", str(AppConstants.MIN_FREE_DISK_GB))
        ),
        require_separate_usb_mount=_parse_bool_env(
            source.get("NVR_REQUIRE_SEPARATE_USB_MOUNT"),
            default=True,
        ),
        webrtc_extra_hosts=source.get("NVR_WEBRTC_ADDITIONAL_HOSTS", ""),
        mediamtx_internal_password=internal_pw,
        master_key_env=source.get("NVR_MASTER_KEY") or None,
        deadman_url=deadman_raw or None,
        web_host=source.get("NVR_HOST", AppConstants.WEB_DEFAULT_HOST),
        web_port=int(source.get("NVR_PORT", str(AppConstants.WEB_DEFAULT_PORT))),
        allow_no_auth=_parse_bool_env(source.get("NVR_ALLOW_NO_AUTH"), default=False),
        enable_web=_parse_bool_env(source.get("NVR_ENABLE_WEB"), default=True),
    )


def prepare_mediamtx_config(settings: RuntimeSettings) -> Path:
    """Initialize SQLite DB, render locked-down ``mediamtx.yml``, and write with 0600 perms."""
    db = SqliteDatabase(settings.data_dir / AppConstants.DB_FILENAME)
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    master_key = load_or_create_master_key(
        settings.data_dir, env_master_key=settings.master_key_env
    )
    vault = AesGcmVault(master_key)

    enabled = [c for c in cam_repo.list_all() if c.enabled]
    pull_sources: dict[str, str] = {}
    seg_overrides: dict[str, int] = {}
    rec_enabled: dict[str, bool] = {}
    sod_enabled: dict[str, bool] = {}
    now_utc = datetime.now(tz=UTC)
    for cam in enabled:
        eff = compute_effective_state(
            cam, None, True, now_utc, 0.0, default_segment_sec=settings.segment_sec
        )
        rec_enabled[cam.id] = eff.should_record
        if cam.segment_sec_override is not None:
            seg_overrides[cam.id] = cam.segment_sec_override
        if cam.driver == CameraDriver.RTSP.value and cam.source_config_enc:
            rtsp_cfg = parse_rtsp_source_config(vault.decrypt(cam.source_config_enc))
            pull_sources[cam.id] = rtsp_cfg.main_rtsp_url
            sod_enabled[cam.id] = not eff.should_record

    ice_hosts = detect_webrtc_ice_hosts(extra_hosts_csv=settings.webrtc_extra_hosts)
    hook_cmd = build_segment_complete_command(settings.ipc_socket_path)
    yaml_text = render_mediamtx_config(
        camera_ids=[c.id for c in enabled],
        internal_password=settings.mediamtx_internal_password,
        storage_dir=settings.storage_dir,
        segment_sec=settings.segment_sec,
        webrtc_ice_hosts=ice_hosts,
        segment_complete_cmd=hook_cmd,
        pull_sources=pull_sources,
        camera_segment_overrides=seg_overrides,
        camera_record_enabled=rec_enabled,
        camera_source_on_demand=sod_enabled,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = settings.data_dir / _MEDIAMTX_CONFIG_FILENAME
    cfg_path.write_text(yaml_text, encoding="utf-8")
    cfg_path.chmod(AppConstants.SECRET_FILE_MODE)
    return cfg_path


def build_recorder_manager(settings: RuntimeSettings) -> RecorderManager:
    """Wire full production dependency graph for the headless ``nvr-recorder`` daemon."""
    db = SqliteDatabase(settings.data_dir / AppConstants.DB_FILENAME)
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)

    master_key = load_or_create_master_key(
        settings.data_dir, env_master_key=settings.master_key_env
    )
    vault = AesGcmVault(master_key)
    inspector = PosixMountInspector()
    usb_guard = UsbStorageGuard(
        storage_dir=settings.storage_dir,
        mount_inspector=inspector,
        event_repo=ev_repo,
        require_separate_mount=settings.require_separate_usb_mount,
    )
    rec_root = settings.storage_dir / AppConstants.RECORDINGS_SUBDIR
    indexer = RecordingIndexer(recordings_root=rec_root, recording_repo=rec_repo)
    leases = ClipLeaseManager(leases_dir=settings.leases_dir)
    reaper = RetentionReaper(
        recordings_root=rec_root,
        recording_repo=rec_repo,
        mount_inspector=inspector,
        lease_manager=leases,
    )
    mediamtx = MediaMtxControlClient(internal_password=settings.mediamtx_internal_password)
    notifier = WebhookNotifier()
    rpc_channels: dict[str, InBandRpcChannel] = {}
    runner = build_live_kp2p_session_runner(
        internal_user=AppConstants.MEDIAMTX_INTERNAL_USER,
        internal_password=settings.mediamtx_internal_password,
        rpc_channels=rpc_channels,
    )
    policy = RetentionPolicy(
        default_retention_days=settings.retention_days,
        max_storage_gb=settings.max_storage_gb,
        min_free_disk_gb=settings.min_free_disk_gb,
        max_locked_quota_pct=AppConstants.MAX_LOCKED_QUOTA_PCT,
    )
    sprite_worker = SpriteWorkerQueue(recordings_root=rec_root, recording_repo=rec_repo)
    tel_repo = SqliteTelemetryRepository(db)
    telemetry_sampler = TelemetrySampler(telemetry_repo=tel_repo)
    return RecorderManager(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        usb_guard=usb_guard,
        indexer=indexer,
        reaper=reaper,
        mediamtx=mediamtx,
        notifier=notifier,
        session_runner=runner,
        retention_policy=policy,
        deadman_url=settings.deadman_url,
        ipc_socket_path=settings.ipc_socket_path,
        rpc_channels=rpc_channels,
        idle_rpc_executor=build_live_idle_rpc_executor(),
        sprite_worker=sprite_worker,
        telemetry_sampler=telemetry_sampler,
    )


def build_web_container(settings: RuntimeSettings) -> WebAppContainer:
    """Wire full production dependency graph for the ``nvr-web`` FastAPI server."""
    db = SqliteDatabase(settings.data_dir / AppConstants.DB_FILENAME)
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    prov_repo = SqliteProviderAccountRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    settings_repo = SqliteSettingsRepository(db)

    master_key = load_or_create_master_key(
        settings.data_dir, env_master_key=settings.master_key_env
    )
    vault = AesGcmVault(master_key)
    signer = SessionTokenSigner(master_key)
    auth_service = AuthService(
        auth_repo=auth_repo,
        event_repo=ev_repo,
        signer=signer,
        allow_no_auth=settings.allow_no_auth,
        bind_host=settings.web_host,
    )
    mediamtx = MediaMtxControlClient(internal_password=settings.mediamtx_internal_password)
    ipc_client = UdsRecorderIpcClient(settings.ipc_socket_path)
    provider_service = ProviderService(
        registry=build_default_provider_registry(),
        provider_repo=prov_repo,
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        mediamtx=mediamtx,
        ipc_client=ipc_client,
    )
    camera_service = CameraService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        mediamtx=mediamtx,
        ipc_client=ipc_client,
    )
    usb_guard = UsbStorageGuard(
        storage_dir=settings.storage_dir,
        mount_inspector=PosixMountInspector(),
        event_repo=ev_repo,
        require_separate_mount=settings.require_separate_usb_mount,
    )
    transcoder = FfmpegMediaTranscoder()
    stream_proxy = StreamProxyService(
        camera_repo=cam_repo,
        internal_password=settings.mediamtx_internal_password,
        ipc_client=ipc_client,
        mediamtx=mediamtx,
    )
    vod_service = VodService(
        recording_repo=rec_repo,
        camera_repo=cam_repo,
        event_repo=ev_repo,
        recordings_root=settings.storage_dir / AppConstants.RECORDINGS_SUBDIR,
        lease_manager=ClipLeaseManager(leases_dir=settings.leases_dir),
        transcoder=transcoder,
    )
    netsdk_client = NetSdkClient(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        transport=Kp2pNetSdkTransport(ipc_client=ipc_client),
    )
    settings_service = SettingsService(
        settings_repo=settings_repo,
        event_repo=ev_repo,
        camera_repo=cam_repo,
        vault=vault,
        notifier=WebhookNotifier(),
        transcoder=transcoder,
        snapshots_dir=settings.data_dir / AppConstants.SNAPSHOT_SUBDIR,
        mediamtx_internal_password=settings.mediamtx_internal_password,
    )
    hardware_service = HardwareSettingsService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        ipc_client=ipc_client,
        clock_sync_checker=SntpAndKernelClockSyncChecker(),
    )
    tel_repo = SqliteTelemetryRepository(db)
    telemetry_service = TelemetryService(
        telemetry_repo=tel_repo,
        recording_repo=rec_repo,
        camera_repo=cam_repo,
        event_repo=ev_repo,
        settings_service=settings_service,
        usb_guard=usb_guard,
        ipc_client=ipc_client,
    )
    return WebAppContainer(
        auth_service=auth_service,
        provider_service=provider_service,
        camera_service=camera_service,
        usb_guard=usb_guard,
        stream_proxy=stream_proxy,
        vod_service=vod_service,
        netsdk_client=netsdk_client,
        settings_service=settings_service,
        event_bus=EventBus(),
        ipc_client=ipc_client,
        hardware_service=hardware_service,
        telemetry_service=telemetry_service,
    )


def build_web_app(settings: RuntimeSettings) -> FastAPI:
    """Construct production FastAPI control-plane application wired to SQLite & UDS IPC."""
    return create_web_app(build_web_container(settings))


def build_supervisor_specs(
    mediamtx_config_path: Path,
    mediamtx_binary: str = "mediamtx",
    include_web: bool = False,
) -> list[ProcessSpec]:
    """Build ordered ProcessSpecs (MediaMTX starts first and drains last)."""
    specs = [
        ProcessSpec(
            name="mediamtx",
            command=(mediamtx_binary, str(mediamtx_config_path)),
            drain_order=_MEDIAMTX_DRAIN_ORDER,
            critical=True,
        ),
        ProcessSpec(
            name="nvr-recorder",
            command=(sys.executable, "-m", "app.recorder_main"),
            drain_order=_RECORDER_DRAIN_ORDER,
            critical=True,
        ),
    ]
    if include_web:
        specs.append(
            ProcessSpec(
                name="nvr-web",
                command=(sys.executable, "-m", "app.web_main"),
                drain_order=_WEB_DRAIN_ORDER,
                critical=True,
            )
        )
    return specs


def build_process_supervisor(
    settings: RuntimeSettings,
    mediamtx_binary: str = "mediamtx",
    include_web: bool = False,
) -> ProcessSupervisor:
    """Prepare MediaMTX config and wire PID-1 ProcessSupervisor with orphan FFmpeg reaper."""
    cfg_path = prepare_mediamtx_config(settings)
    specs = build_supervisor_specs(
        cfg_path,
        mediamtx_binary=mediamtx_binary,
        include_web=include_web,
    )
    return ProcessSupervisor(specs=specs, orphan_reaper=reap_orphan_ffmpeg_processes)
