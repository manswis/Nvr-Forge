"""End-to-end integration test uniting Part A (MediaMTX), Part B (TrueCloud), and Part C (Vault+DB)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import AppConstants, SpikeTargetConfig
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.provider_repo import SqliteProviderAccountRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import CameraDriver, CameraSessionOutcome, NetworkScope, RecordingStatus
from app.domain.interfaces import BinaryStreamTransport
from app.domain.models import (
    CameraRecord,
    ProviderAccountRecord,
    RecordingClip,
    RelayEndpoint,
    RtspSourceConfig,
)
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.mediamtx_manager import (
    detect_webrtc_ice_hosts,
    generate_internal_secret,
    render_mediamtx_config,
)
from app.services.providers.registry import build_default_provider_registry
from app.services.providers.rtsp_provider import (
    parse_rtsp_source_config,
    serialize_rtsp_source_config,
)
from app.services.vault import AesGcmVault, load_or_create_master_key
from tests.conftest import MemoryTsSink
from tests.mocks.mock_kp2p_relay import MockKp2pRelayServer, MockRelayBehavior


class _LoopbackRelayFactory(WebSocketsTransportFactory):
    """Redirect resolved relay URLs cleanly onto in-process MockKp2pRelayServer."""

    def __init__(self, target_port: int) -> None:
        self._target_port = target_port

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        rewritten = url.replace(":19000/", f":{self._target_port}/")
        return await super().connect(rewritten, headers, use_tls=False, timeout_sec=timeout_sec)


class _StubTrueCloudHttp:
    """Simulates TrueCloud OpenAPI for integration discovery tests."""

    def __init__(self, device_pw: str) -> None:
        self._device_pw = device_pw

    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        if "/message/nonce" in url:
            return 200, json.dumps({"nonce": "n1", "request_id": "r1"})
        if "/device/device" in url:
            return 200, json.dumps(
                {
                    "list": [
                        {
                            "eseeid": "6233744713",
                            "serial_id": "JAS5D86233744713",
                            "nickname": "Cam 1",
                            "device_user": "admin",
                            "device_password": self._device_pw,
                            "monopoly": "1",
                            "channel_count": 1,
                            "status": 1,
                        }
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        return 200, json.dumps({"access_token": "tok_live", "esee_user": "manoj", "expires_in": 3600})

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError


@pytest.mark.integration
async def test_integration_truecloud_discovery_vault_sqlite_stream_and_mediamtx(
    tmp_path: Path,
) -> None:
    """Proves TrueCloud -> Vault -> SQLite WAL -> Mock KP2P stream -> MediaMTX & Recording index."""
    # 1. Discover both a TrueCloud 4G camera and a local LAN RTSP camera via ProviderRegistry
    raw_pw = "62)fa31b85"
    registry = build_default_provider_registry(http_client=_StubTrueCloudHttp(raw_pw))
    discovered_cloud = await registry.get(AppConstants.PROVIDER_ID_TRUECLOUD).discover_cameras(
        {"account": "user@example.com", "password": "portal-pw"}
    )
    discovered_lan = await registry.get(AppConstants.PROVIDER_ID_LOCAL_RTSP).discover_cameras(
        {
            "name": "Driveway PoE",
            "main_rtsp_url": "rtsp://admin:lanpass@192.168.1.50:554/stream1",
            "sub_rtsp_url": "rtsp://admin:lanpass@192.168.1.50:554/stream2",
        }
    )
    assert len(discovered_cloud) == 1 and len(discovered_lan) == 1
    cam_disc = discovered_cloud[0]
    lan_disc = discovered_lan[0]
    assert cam_disc.device_password == raw_pw
    assert lan_disc.source_config is not None

    # 2. Initialize Vault & SQLite WAL v2 DB cleanly, sealing credentials & RTSP URLs at rest
    data_dir = tmp_path / "data"
    master_key = load_or_create_master_key(data_dir)
    vault = AesGcmVault(master_key)
    db = SqliteDatabase(data_dir / AppConstants.DB_FILENAME)
    db.initialize()
    prov_repo = SqliteProviderAccountRepository(db)
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)

    prov_repo.upsert(
        ProviderAccountRecord(
            id="prov_tc_1",
            provider_type=AppConstants.PROVIDER_ID_TRUECLOUD,
            display_name="Farm TrueCloud",
            account_label="user@example.com",
            credentials_enc=None,
            created_at="2026-12-03T14:00:00Z",
        )
    )
    cam_repo.upsert(
        CameraRecord(
            id="1",
            name=cam_disc.nickname,
            device_id=cam_disc.numeric_id,
            channel=0,
            username=cam_disc.device_user,
            password_enc=vault.encrypt(cam_disc.device_password),
            driver=CameraDriver.KP2P_CLOUD.value,
            provider_account_id="prov_tc_1",
            network_scope=NetworkScope.WAN_4G.value,
        )
    )
    lan_src_json = serialize_rtsp_source_config(
        RtspSourceConfig(
            main_rtsp_url=lan_disc.source_config["main_rtsp_url"],
            sub_rtsp_url=lan_disc.source_config["sub_rtsp_url"],
        )
    )
    cam_repo.upsert(
        CameraRecord(
            id="2",
            name=lan_disc.nickname,
            device_id=lan_disc.numeric_id,
            channel=0,
            username=lan_disc.device_user,
            password_enc=vault.encrypt(lan_disc.device_password),
            driver=CameraDriver.RTSP.value,
            provider_account_id=None,
            source_config_enc=vault.encrypt(lan_src_json),
            network_scope=NetworkScope.LAN.value,
        )
    )
    ev_repo.append_audit("2026-12-03T14:00:00Z", "admin", "import_truecloud", "1", "imported cam")

    persisted = cam_repo.get_by_id("1")
    persisted_lan = cam_repo.get_by_id("2")
    assert persisted is not None and persisted_lan is not None
    assert raw_pw not in persisted.password_enc
    assert persisted_lan.source_config_enc is not None
    assert "lanpass" not in persisted_lan.source_config_enc
    decrypted_pw = vault.decrypt(persisted.password_enc)
    decrypted_lan_cfg = parse_rtsp_source_config(vault.decrypt(persisted_lan.source_config_enc))

    # 3. Render unified MediaMTX config with BOTH KP2P publisher (cam_1) and RTSP pull (cam_2)
    mtx_cfg = render_mediamtx_config(
        camera_ids=[persisted.id, persisted_lan.id],
        internal_password=generate_internal_secret(),
        storage_dir=tmp_path / "storage",
        webrtc_ice_hosts=detect_webrtc_ice_hosts("192.168.1.50", []),
        pull_sources={persisted_lan.id: decrypted_lan_cfg.main_rtsp_url},
    )
    assert "cam_1:" in mtx_cfg and "cam_2:" in mtx_cfg and "192.168.1.50" in mtx_cfg
    assert "sourceOnDemand: no" in mtx_cfg and "rtspTransport: tcp" in mtx_cfg

    # 5. Stream via KP2P using vaulted credentials and persist resulting segment metadata
    endpoint = RelayEndpoint("127.0.0.1", 19000, 19001, 657328313, 523936411, 523944099, 523940255, True)
    async with MockKp2pRelayServer(MockRelayBehavior(expected_password=decrypted_pw)) as relay:
        client = Kp2pRelayClient(transport_factory=_LoopbackRelayFactory(relay.port))
        sink = MemoryTsSink()
        target = SpikeTargetConfig(
            device_id=persisted.device_id,
            username=persisted.username,
            password=decrypted_pw,
            duration_sec=0.5,
            probe_setup=True,
        )
        metrics = await client.run_spike_session(endpoint, target, sink)
        assert metrics.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value
        assert len(sink.data) > 70_000

    rec_repo.upsert_clip(
        RecordingClip(
            id="seg_1",
            camera_id=persisted.id,
            start_utc="2026-12-03T14:00:00Z",
            end_utc="2026-12-03T14:03:00Z",
            duration_sec=180.0,
            size_bytes=len(sink.data),
            stream_type=1,
            codec=metrics.first_video_codec or "H265",
            width=800,
            height=448,
            has_audio=True,
            file_path=str(tmp_path / "storage" / "recordings" / "cam_1" / "seg_1.mp4"),
            is_locked=False,
            status=RecordingStatus.COMPLETE.value,
        )
    )
    clips = rec_repo.list_in_range("1", "2026-12-03T14:00:00Z", "2026-12-03T14:05:00Z")
    assert len(clips) == 1
    assert clips[0].codec == "H265"
