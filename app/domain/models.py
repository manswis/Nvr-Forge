"""Immutable domain value objects for relay discovery, wire headers, and media frames.

Architectural Layer: Domain Core (Zero side effects or I/O).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import MediaCodec, MediaFrameType


def _format_relay_hostname(ipv4: str) -> str:
    """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
    dashed_ip = ipv4.replace(".", "-")
    return f"{dashed_ip}.kp2p.dvr163.com"


@dataclass(frozen=True, slots=True)
class RelayEndpoint:
    """Resolved KP2P Stage 1 dispatcher coordinates and session tokens from clientV2."""

    ipv4: str
    tcp_port: int
    ssl_port: int
    sid: int
    apconv: int
    amconv: int
    adconv: int
    force_tcp: bool
    raw_extconv: tuple[int, ...] = ()

    @property
    def relay_hostname(self) -> str:
        """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
        return _format_relay_hostname(self.ipv4)


@dataclass(frozen=True, slots=True)
class MediaRelayTarget:
    """Stage 2 KP2P media relay host and port returned by Dispatcher cmd=0x10."""

    ipv4: str
    port: int

    @property
    def relay_hostname(self) -> str:
        """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
        return _format_relay_hostname(self.ipv4)


@dataclass(frozen=True, slots=True)
class IotPacket:
    """Decoded outer 0xABBCCDDE KP2P transport packet."""

    cmd: int
    version: int
    seq: int
    sid: int
    reserved: int
    ecode: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class P2pkPacket:
    """Decoded inner P2PK (0x4B503250) control packet."""

    version: int
    req_id: int
    cmd: int
    result: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class MediaFrame:
    """Decoded video or audio frame extracted cleanly from MARF + 64."""

    codec: MediaCodec
    frame_type: MediaFrameType
    channel: int
    pts_ms: int
    frame_len: int
    fps_or_rate: int
    width_or_bits: int
    height_or_channels: int
    payload: bytes

    @property
    def is_video(self) -> bool:
        """Return True if this frame carries compressed video."""
        return self.frame_type in (MediaFrameType.VIDEO_IDR, MediaFrameType.VIDEO_P)

    @property
    def is_keyframe(self) -> bool:
        """Return True if this frame is a video IDR keyframe."""
        return self.frame_type == MediaFrameType.VIDEO_IDR


@dataclass(frozen=True, slots=True)
class SpikeMetrics:
    """Summary telemetry produced by a Phase 0b spike session."""

    outcome: str
    video_frames: int
    audio_frames: int
    bytes_received: int
    bytes_muxed_ts: int
    keepalives_sent: int
    keepalive_acks: int
    elapsed_sec: float
    used_setup_mode: str | None = None
    capabilities: dict[str, object] | None = None
    first_video_codec: str | None = None
    first_resolution: str | None = None
    first_fps: int | None = None
    error_detail: str | None = None


@dataclass(frozen=True, slots=True)
class TrueCloudSession:
    """Ephemeral session returned by TrueCloud login_v2 for one-time camera sync."""

    access_token: str
    refresh_token: str
    esee_user: str
    nickname: str
    expires_in: int

    def __repr__(self) -> str:
        """Return safe representation redacting cloud bearer tokens."""
        return (
            f"TrueCloudSession(esee_user={self.esee_user!r}, "
            f"nickname={self.nickname!r}, expires_in={self.expires_in}, access_token='***')"
        )


@dataclass(frozen=True, slots=True)
class DiscoveredCamera:
    """Bound camera discovered from TrueCloud list_v3 with decrypted device password."""

    esee_id: str
    numeric_id: str
    nickname: str
    device_user: str
    device_password: str
    channel_count: int
    device_type: str
    status: int
    monopoly: bool

    def __repr__(self) -> str:
        """Return safe representation with masked device password."""
        return (
            f"DiscoveredCamera(esee_id={self.esee_id!r}, numeric_id={self.numeric_id!r}, "
            f"nickname={self.nickname!r}, device_user={self.device_user!r}, "
            f"device_password='***', channel_count={self.channel_count}, status={self.status})"
        )


@dataclass(frozen=True, slots=True)
class CameraRecord:
    """Persisted camera row stored on internal control-plane SQLite DB."""

    id: str
    name: str
    device_id: str
    channel: int
    username: str
    password_enc: str
    relay_mode: str = "cloud_tcp"
    default_stream: int = 1
    record_audio: bool = True
    auto_revert_min: int = 15
    monthly_cap_gb: float | None = None
    retention_days_override: int | None = None
    segment_sec_override: int | None = None
    timezone: str = "UTC"
    enabled: bool = True
    capabilities_json: str | None = None
    last_seen_at: str | None = None
    paused_until_utc: str | None = None
    last_error_code: str | None = None
    last_snapshot_path: str | None = None

    def __repr__(self) -> str:
        """Return safe representation redacting encrypted secret blob."""
        return (
            f"CameraRecord(id={self.id!r}, name={self.name!r}, "
            f"device_id={self.device_id!r}, channel={self.channel}, enabled={self.enabled})"
        )


@dataclass(frozen=True, slots=True)
class RecordingClip:
    """Indexed fMP4 recording clip tracked in SQLite and stored on USB /storage."""

    id: str
    camera_id: str
    start_utc: str
    end_utc: str
    duration_sec: float
    size_bytes: int
    stream_type: int
    codec: str
    width: int
    height: int
    has_audio: bool
    file_path: str
    is_locked: bool
    status: str


@dataclass(frozen=True, slots=True)
class EventEntry:
    """Immutable camera lifecycle/storage event row."""

    id: int
    ts_utc: str
    camera_id: str | None
    event_type: str
    detail: str


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Immutable security audit trail record for admin/device mutations."""

    id: int
    ts_utc: str
    actor: str
    action: str
    target: str
    detail: str


@dataclass(frozen=True, slots=True)
class UserRecord:
    """Persisted NVR-Forge web user record."""

    id: str
    username: str
    password_hash: str
    role: str
    created_at: str

    def __repr__(self) -> str:
        """Return safe representation omitting password hash."""
        return f"UserRecord(id={self.id!r}, username={self.username!r}, role={self.role!r})"
