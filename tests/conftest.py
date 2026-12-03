"""Shared deterministic fixtures, fake clocks, and MARF frame builders for tests."""

from __future__ import annotations

import struct
from io import BytesIO

import pytest

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType
from app.domain.models import RelayEndpoint


class FakeClock:
    """Deterministic manual Clock avoiding real sleeps in unit tests."""

    def __init__(self, epoch_sec: int = 1796262823, monotonic_sec: float = 100.0) -> None:
        self.epoch_sec = epoch_sec
        self.monotonic_sec = monotonic_sec

    def now_epoch_sec(self) -> int:
        return self.epoch_sec

    def monotonic(self) -> float:
        return self.monotonic_sec

    def advance(self, seconds: float) -> None:
        self.monotonic_sec += seconds
        self.epoch_sec += int(seconds)


class MemoryTsSink:
    """In-memory TsPacketSink capturing muxed 188-byte MPEG-TS streams."""

    def __init__(self) -> None:
        self.buffer = BytesIO()
        self.flushed = False

    def write(self, chunk: bytes) -> None:
        self.buffer.write(chunk)

    def flush(self) -> None:
        self.flushed = True

    @property
    def data(self) -> bytes:
        return self.buffer.getvalue()


def build_raw_marf_packet(
    payload: bytes,
    codec: MediaCodec = MediaCodec.H265,
    frame_type: MediaFrameType = MediaFrameType.VIDEO_IDR,
    pts_ms: int = 1796262823534,
    channel: int = 0,
    fps_or_rate: int = 15,
    width_or_bits: int = 800,
    height_or_channels: int = 448,
    narf_bytes: int = 36,
    declared_len: int | None = None,
) -> bytes:
    """Construct a byte-accurate NARF+MARF media payload for deterministic tests."""
    frame_len = len(payload) if declared_len is None else declared_len
    marf_hdr = bytearray(AppConstants.MARF_HEADER_BYTES)
    struct.pack_into(
        "<4sIIIQII8sIII",
        marf_hdr,
        0,
        AppConstants.MARF_MAGIC_BYTES,
        1,
        AppConstants.MARF_HEAD_TYPE_MEDIA,
        frame_len,
        pts_ms,
        int(frame_type),
        channel,
        codec.value.encode("ascii").ljust(8, b"\x00"),
        fps_or_rate,
        width_or_bits,
        height_or_channels,
    )
    narf = b"NARF" + (b"\x00" * max(0, narf_bytes - 4)) if narf_bytes > 0 else b""
    return narf + bytes(marf_hdr) + payload


@pytest.fixture
def sample_endpoint() -> RelayEndpoint:
    """Canonical test RelayEndpoint matching capture topology."""
    return RelayEndpoint(
        ipv4="161.118.184.0",
        tcp_port=19000,
        ssl_port=19001,
        sid=657328313,
        apconv=523936411,
        amconv=523944099,
        adconv=523940255,
        force_tcp=True,
        raw_extconv=(523947943, 523951787, 523955631),
    )
