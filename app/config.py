"""Centralized configuration constants for NVR-Forge.

Architectural Layer: Configuration (Cross-Cutting Constants).
Zero magic numbers or un-named protocol literals belong outside this module.
"""

from __future__ import annotations

from dataclasses import dataclass


class AppConstants:
    """Immutable numeric, wire-protocol, timing, and storage constants."""

    # --- Relay Locator (ngw-cli-4.dvr163.com) ---
    NGW_BASE_URL: str = "http://ngw-cli-4.dvr163.com"
    NGW_CLIENT_V2_PATH: str = "/address/clientV2"
    NGW_USER_AGENT: str = "KP2P"
    NGW_SIGN_SALT: str = "9an-ngw$app&*"
    NGW_DEFAULT_CH_COUNT: int = 4
    NGW_DEFAULT_EXTCONV: int = 3
    NGW_SIGN_OFFSET_MOD: int = 10
    NGW_SIGN_LENGTH_MOD: int = 10
    NGW_SIGN_MIN_LENGTH: int = 1
    NGW_HTTP_TIMEOUT_SEC: float = 10.0

    # --- Device ID Normalization ---
    DEVICE_NUMERIC_ID_LEN: int = 10
    DEVICE_ID_PADDED_32_BYTES: int = 32
    DEVICE_ID_PADDED_96_BYTES: int = 96

    # --- Outer KP2P Header (0xABBCCDDE, 32 Bytes) ---
    IOT_MAGIC_BYTES: bytes = b"\xab\xbc\xcd\xde"
    IOT_HEADER_BYTES: int = 32
    IOT_VERSION_DEFAULT: int = 1

    IOT_CMD_PROBE_ONLINE: int = 0x10
    IOT_CMD_KEEPALIVE_REQ: int = 0x11
    IOT_CMD_KEEPALIVE_RSP: int = 0x12
    IOT_CMD_MEDIA_DATA: int = 0x13
    IOT_CMD_HELLO_REQ: int = 0x14
    IOT_CMD_HELLO_RSP: int = 0x15
    IOT_CMD_PROBE_OFFLINE_TAIL: int = 0x16
    IOT_CMD_BIND_SID_REQ: int = 0x24
    IOT_CMD_BIND_SID_RSP: int = 0x25
    IOT_CMD_DATA_PRIOR: int = 0x2B
    IOT_CMD_PROBE_REQ: int = 0x2D

    IOT_ECODE_OK: int = 0
    IOT_ECODE_CLIENT_INIT: int = -1
    IOT_ECODE_CAMERA_OFFLINE: int = -1003
    IOT_ECODE_OFFLINE_TAIL: int = -381

    IOT_PROBE_PAYLOAD_BYTES: int = 40
    IOT_PROBE_TRAILER_BYTES: bytes = b"\x01\x00\x00\x00\x01\x00\x00\x00"
    IOT_PROBE_RSP_MIN_BYTES: int = 64
    IOT_PROBE_RSP_FLAG_OFFSET: int = 36
    IOT_PROBE_RSP_IPV4_OFFSET: int = 40
    IOT_PROBE_RSP_IPV4_END: int = 44
    IOT_PROBE_RSP_PORT_OFFSET: int = 60
    IOT_PROBE_RSP_PORT_END: int = 64
    MAX_TCP_PORT: int = 65535
    IOT_HELLO_VERSION_BYTE: int = 0x10
    IOT_HELLO_PAYLOAD_BYTES: int = 8

    # --- Inner P2PK Header (24 Bytes LE) ---
    P2PK_MAGIC_INT: int = 0x4B503250
    P2PK_MAGIC_BYTES: bytes = b"P2PK"
    P2PK_HEADER_BYTES: int = 24
    P2PK_VERSION_DEFAULT: int = 1

    P2PK_CMD_AUTH_REQ: int = 0x0A
    P2PK_CMD_AUTH_RSP: int = 0x0B
    P2PK_CMD_LIVE_REQ: int = 0x1E
    P2PK_CMD_LIVE_RSP: int = 0x1F
    P2PK_CMD_PTZ_REQ: int = 0x20
    P2PK_CMD_PTZ_RSP: int = 0x21
    P2PK_CMD_SETUP_REQ: int = 0x50
    P2PK_CMD_SETUP_RSP: int = 0x51
    P2PK_CMD_SETUP2_REQ: int = 0x96
    P2PK_CMD_SETUP2_RSP: int = 0x97

    P2PK_RESULT_OK: int = 0
    P2PK_RESULT_SLOT_BUSY: int = -40
    P2PK_RESULT_UNSUPPORTED_NODE: int = -70

    # --- Device Auth (AES-128-ECB) ---
    KP2P_AES_KEY: bytes = b"~!JUAN*&Vision-="
    KP2P_AUTH_FIELD_BYTES: int = 32
    KP2P_AUTH_MAX_TEXT_BYTES: int = 31
    KP2P_AUTH_PAYLOAD_BYTES: int = 64

    # --- IPCam 2.1.0 Setup Payload ---
    P2PK_SETUP_BUFFER_BYTES: int = 2052
    P2PK_SETUP_LENGTH_PREFIX_BYTES: int = 4
    P2PK_SETUP_MAX_JSON_BYTES: int = 2047
    P2PK_SETUP_VERSION: str = "2.1.0"
    P2PK_MAX_SETUP_READ_ATTEMPTS: int = 10

    # --- Media Framing (NARF / MARF) ---
    NARF_MAGIC_BYTES: bytes = b"NARF"
    MARF_MAGIC_BYTES: bytes = b"MARF"
    NARF_OFFSET_CLOUD_BYTES: int = 36
    NARF_OFFSET_LAN_BYTES: int = 40
    MARF_HEADER_BYTES: int = 64
    MARF_LENGTH_OFFSET: int = 12
    MARF_PTS_MS_OFFSET: int = 16
    MARF_FRAME_TYPE_OFFSET: int = 24
    MARF_CHANNEL_OFFSET: int = 28
    MARF_CODEC_OFFSET: int = 32
    MARF_CODEC_BYTES: int = 8
    MARF_FPS_RATE_OFFSET: int = 40
    MARF_WIDTH_BITS_OFFSET: int = 44
    MARF_HEIGHT_CH_OFFSET: int = 48
    MARF_PAYLOAD_OFFSET: int = 64
    MARF_HEAD_TYPE_MEDIA: int = 0

    # --- Security & Wire Bounds ---
    MAX_FRAME_BYTES: int = 4 * 1024 * 1024
    MAX_REASSEMBLY_CHUNKS: int = 256
    MAX_CONTROL_MESSAGE_BYTES: int = 64 * 1024
    SOCKET_FRAME_TIMEOUT_SEC: float = 15.0
    HANDSHAKE_TIMEOUT_SEC: float = 15.0
    SPLIT_CONTROL_PROBE_TIMEOUT_SEC: float = 5.0

    # --- WebSocket Ports & Paths ---
    WS_PLAIN_PORT: int = 19000
    WS_TLS_PORT: int = 19001
    WS_RELAY_DOMAIN_SUFFIX: str = "kp2p.dvr163.com"
    WS_URL_TIMEOUT_SEC: int = 60
    WS_URL_VERSION: int = 2
    WS_PATH: str = "/index.html"

    # --- Timing, Keepalive & Recorder Invariants ---
    KEEPALIVE_INTERVAL_SEC: float = 10.0
    STALL_TIMEOUT_SEC: float = 8.0
    BUSY_RETRY_WAIT_SEC: float = 8.0
    BACKOFF_STEPS_SEC: tuple[int, ...] = (8, 15, 30, 60)
    STARTUP_JITTER_MIN_SEC: float = 0.5
    STARTUP_JITTER_MAX_SEC: float = 2.5
    MAX_QUEUE_FRAMES: int = 90
    PTS_DRIFT_WARN_MS: int = 5000
    DEFAULT_SEGMENT_SEC: int = 180
    DEFAULT_RETENTION_DAYS: int = 7
    MAX_LOCKED_QUOTA_PCT: int = 25
    MIN_FREE_DISK_GB: int = 10
    MIN_RETENTION_VALID_YEAR: int = 2026

    # --- MPEG-TS (ISO/IEC 13818-1) Constants ---
    TS_PACKET_BYTES: int = 188
    TS_SYNC_BYTE: int = 0x47
    TS_STUFFING_BYTE: int = 0xFF
    TS_HEADER_BYTES: int = 4
    TS_MAX_PAYLOAD_BYTES: int = 184
    TS_CONTINUITY_MOD: int = 16

    TS_PID_PAT: int = 0x0000
    TS_PID_PMT: int = 0x1000
    TS_PID_VIDEO: int = 0x0100
    TS_PID_AUDIO: int = 0x0101

    TS_STREAM_TYPE_H264: int = 0x1B
    TS_STREAM_TYPE_H265: int = 0x24
    TS_STREAM_TYPE_AAC_ADTS: int = 0x0F

    TS_PES_STREAM_ID_VIDEO: int = 0xE0
    TS_PES_STREAM_ID_AUDIO: int = 0xC0
    TS_PES_UNBOUNDED_LENGTH: int = 0
    TS_PES_MAX_LENGTH: int = 0xFFFF

    TS_CLOCK_HZ: int = 90000
    TS_KHZ_PER_MS: int = 90
    TS_PTS_BITS_MASK: int = 0x1FFFFFFFF
    TS_PSI_CADENCE_FRAMES: int = 15

    # --- Supported Codecs ---
    CODEC_H265: str = "H265"
    CODEC_H264: str = "H264"
    CODEC_AAC1: str = "AAC1"


@dataclass(frozen=True, slots=True)
class SpikeTargetConfig:
    """Configuration for executing a Phase 0b camera relay spike session.

    Args:
        device_id: Camera EseeID or 10-digit numeric ID.
        username: Camera device username (e.g. ``admin``).
        password: Camera device password (never logged).
        channel: Camera channel index (0-based).
        stream_profile: 0 for Main HD or 1 for Sub SD.
        use_tls: Whether to connect to ``wss://<dash-ip>.kp2p.dvr163.com:19001``.
        duration_sec: Target run duration in seconds (0 runs until cancelled).
        probe_setup: Whether to run IPCam 2.1.0 ``CapabilitySet`` probe after auth.
    """

    device_id: str
    username: str
    password: str
    channel: int = 0
    stream_profile: int = 1
    use_tls: bool = False
    duration_sec: float = 600.0
    probe_setup: bool = True

    def __repr__(self) -> str:
        """Return safe representation with masked credentials."""
        return (
            f"SpikeTargetConfig(device_id={self.device_id!r}, "
            f"username={self.username!r}, password='***', "
            f"channel={self.channel}, stream_profile={self.stream_profile}, "
            f"use_tls={self.use_tls}, duration_sec={self.duration_sec})"
        )
