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
