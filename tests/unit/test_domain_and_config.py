"""Exhaustive unit tests for AppConstants, domain models, enums, and errors."""

from __future__ import annotations

import pytest

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import (
    CameraSessionOutcome,
    MediaCodec,
    MediaFrameType,
    SetupRpcMode,
    StreamAction,
    StreamProfile,
)
from app.domain.errors import (
    CameraOfflineError,
    MuxerError,
    NvrError,
    ProtocolParseError,
    RelayAuthError,
    RelayLookupError,
    SlotBusyError,
    ValidationError,
)
from app.domain.models import MediaFrame, RelayEndpoint


@pytest.mark.unit
def test_app_constants_invariants() -> None:
    """All wire and timing constants match verified specification invariants."""
    assert AppConstants.MARF_HEADER_BYTES == 64
    assert AppConstants.MARF_PAYLOAD_OFFSET == 64
    assert AppConstants.IOT_HEADER_BYTES == 32
    assert AppConstants.P2PK_HEADER_BYTES == 24
    assert AppConstants.TS_PACKET_BYTES == 188
    assert AppConstants.TS_SYNC_BYTE == 0x47
    assert AppConstants.MAX_FRAME_BYTES == 4 * 1024 * 1024
    assert AppConstants.KEEPALIVE_INTERVAL_SEC == 10.0
    assert AppConstants.BACKOFF_STEPS_SEC == (8, 15, 30, 60)
    assert len(AppConstants.KP2P_AES_KEY) == 16


@pytest.mark.unit
def test_spike_target_config_masks_password_in_repr() -> None:
    """Secret password is never leaked when SpikeTargetConfig is formatted or logged."""
    cfg = SpikeTargetConfig(
        device_id="JAS5D86233744713",
        username="admin",
        password="UltraSecretPassword!123",
    )
    rendered = repr(cfg)
    assert "UltraSecretPassword!123" not in rendered
    assert "password='***'" in rendered
    assert cfg.stream_profile == 1


@pytest.mark.unit
def test_relay_endpoint_dashed_hostname(sample_endpoint: RelayEndpoint) -> None:
    """Dashed IPv4 transforms cleanly to *.kp2p.dvr163.com Host/SNI domain."""
    assert sample_endpoint.relay_hostname == "161-118-184-0.kp2p.dvr163.com"
    assert sample_endpoint.force_tcp is True


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ftype", "expected_video", "expected_key"),
    [
        (MediaFrameType.VIDEO_IDR, True, True),
        (MediaFrameType.VIDEO_P, True, False),
        (MediaFrameType.AUDIO, False, False),
    ],
)
def test_media_frame_properties(
    ftype: MediaFrameType,
    expected_video: bool,
    expected_key: bool,
) -> None:
    """MediaFrame classification helpers distinguish IDR, P-frame, and AAC audio."""
    codec = MediaCodec.AAC1 if ftype == MediaFrameType.AUDIO else MediaCodec.H265
    frame = MediaFrame(
        codec=codec,
        frame_type=ftype,
        channel=0,
        pts_ms=1000,
        frame_len=4,
        fps_or_rate=15,
        width_or_bits=800,
        height_or_channels=448,
        payload=b"\x01\x02\x03\x04",
    )
    assert frame.is_video is expected_video
    assert frame.is_keyframe is expected_key


@pytest.mark.unit
def test_domain_errors_hierarchy_and_attributes() -> None:
    """All domain exceptions preserve diagnostic codes and inherit NvrError."""
    offline = CameraOfflineError(-1003)
    auth = RelayAuthError(-1)
    busy = SlotBusyError("busy")
    for err in (
        offline,
        auth,
        busy,
        ValidationError("v"),
        ProtocolParseError("p"),
        RelayLookupError("l"),
        MuxerError("m"),
    ):
        assert isinstance(err, NvrError)
    assert offline.ecode == -1003
    assert "-1003" in str(offline)
    assert auth.result_code == -1
    assert "-1" in str(auth)
    assert busy.reason == "busy"


@pytest.mark.unit
def test_enums_values() -> None:
    """Stream and setup enums encode exact protocol values."""
    assert int(StreamProfile.MAIN_HD) == 0
    assert int(StreamProfile.SUB_SD) == 1
    assert int(StreamAction.CLOSE) == 1
    assert int(StreamAction.OPEN) == 2
    assert SetupRpcMode.SPLIT_CONTROL_APCONV.value == "apconv"
    assert CameraSessionOutcome.CAMERA_OFFLINE.value == "camera_offline"
