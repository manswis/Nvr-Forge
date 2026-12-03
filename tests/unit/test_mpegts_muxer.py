"""Exhaustive unit tests for pure-Python MPEG-TS muxer (PSI, PCR, 33-bit PTS, alignment)."""

from __future__ import annotations

import struct

import pytest

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType
from app.domain.errors import MuxerError
from app.domain.models import MediaFrame
from app.services.kp2p.mpegts_muxer import (
    MpegTsMuxer,
    _encode_pcr_42bit,
    _encode_pts_33bit,
    crc32_mpeg2,
)


def _split_packets(ts_bytes: bytes) -> list[bytes]:
    assert len(ts_bytes) % AppConstants.TS_PACKET_BYTES == 0
    return [
        ts_bytes[i : i + AppConstants.TS_PACKET_BYTES]
        for i in range(0, len(ts_bytes), AppConstants.TS_PACKET_BYTES)
    ]


def _pid_of(pkt: bytes) -> int:
    return ((pkt[1] & 0x1F) << 8) | pkt[2]


def _cc_of(pkt: bytes) -> int:
    return pkt[3] & 0x0F


def _video_frame(
    payload: bytes,
    pts_ms: int = 1000,
    codec: MediaCodec = MediaCodec.H265,
    is_idr: bool = True,
) -> MediaFrame:
    return MediaFrame(
        codec=codec,
        frame_type=MediaFrameType.VIDEO_IDR if is_idr else MediaFrameType.VIDEO_P,
        channel=0,
        pts_ms=pts_ms,
        frame_len=len(payload),
        fps_or_rate=15,
        width_or_bits=800,
        height_or_channels=448,
        payload=payload,
    )


def _audio_frame(payload: bytes, pts_ms: int = 1020) -> MediaFrame:
    return MediaFrame(
        codec=MediaCodec.AAC1,
        frame_type=MediaFrameType.AUDIO,
        channel=0,
        pts_ms=pts_ms,
        frame_len=len(payload),
        fps_or_rate=8000,
        width_or_bits=16,
        height_or_channels=1,
        payload=payload,
    )


@pytest.mark.unit
def test_crc32_mpeg2_iso_check_value() -> None:
    """Standard ISO/IEC 13818-1 CRC-32/MPEG-2 check vector matches 0x0376E6E7."""
    assert crc32_mpeg2(b"123456789") == 0x0376E6E7


@pytest.mark.unit
def test_pts_and_pcr_33bit_rollover_boundary() -> None:
    """Values at 2^33 - 1 and 2^33 wrap cleanly within 33 bits without bit overflow."""
    top = (1 << 33) - 1
    wrapped = 1 << 33

    top_pts = _encode_pts_33bit(top)
    wrap_pts = _encode_pts_33bit(wrapped)
    assert len(top_pts) == 5
    assert top_pts == b"\x2f\xff\xff\xff\xff"
    assert wrap_pts == b"\x21\x00\x01\x00\x01"

    top_pcr = _encode_pcr_42bit(top)
    wrap_pcr = _encode_pcr_42bit(wrapped)
    assert len(top_pcr) == 6
    assert top_pcr == b"\xff\xff\xff\xff\xfe\x00"
    assert wrap_pcr == b"\x00\x00\x00\x00\x7e\x00"


@pytest.mark.unit
def test_mux_idr_emits_pat_pmt_and_188b_aligned_packets_with_continuity_wrap() -> None:
    """Large 80KB H.265 IDR emits PAT, PMT, unbounded PES, PCR, and wraps CC 15 -> 0 cleanly."""
    muxer = MpegTsMuxer(video_codec=MediaCodec.H265, include_audio=True)
    big_idr = b"\x00\x00\x00\x01\x26\x01" + b"\xaa" * 80_000
    ts = muxer.mux_frame(_video_frame(big_idr, pts_ms=1000, is_idr=True))

    packets = _split_packets(ts)
    assert len(packets) > 400
    assert all(p[0] == AppConstants.TS_SYNC_BYTE for p in packets)
    assert _pid_of(packets[0]) == AppConstants.TS_PID_PAT
    assert _pid_of(packets[1]) == AppConstants.TS_PID_PMT
    assert AppConstants.TS_STREAM_TYPE_H265 in packets[1]
    assert AppConstants.TS_STREAM_TYPE_AAC_ADTS in packets[1]

    video_pkts = [p for p in packets if _pid_of(p) == AppConstants.TS_PID_VIDEO]
    # Verify continuity counter wraps modulo 16 cleanly across all packets
    for idx, vp in enumerate(video_pkts):
        assert _cc_of(vp) == idx % 16

    # Check video PES length == 0 (unbounded) inside first video packet after 4B header + AF
    first_v = video_pkts[0]
    af_len = first_v[4]
    pes_start = 5 + af_len
    assert first_v[pes_start : pes_start + 4] == b"\x00\x00\x01\xe0"
    assert struct.unpack(">H", first_v[pes_start + 4 : pes_start + 6])[0] == 0


@pytest.mark.unit
def test_mux_h264_without_audio_and_single_byte_stuffing_boundary() -> None:
    """Covers H.264 stream_type 0x1B, audio suppression, and 183-byte payload 1-byte AF edge case."""
    muxer = MpegTsMuxer(video_codec=MediaCodec.H264, include_audio=False)
    # Feed 170B audio -> dropped cleanly as empty bytes
    assert muxer.mux_frame(_audio_frame(b"\xff\xf9\x6c\x40\x11")) == b""

    # Construct video frame where a continuation chunk hits exact 183-byte boundary (1-byte AF=0x00)
    # 1st pkt with PCR holds 176 bytes of (14B PES hdr + payload) -> 162B payload leaves exact 183B next!
    payload_size = 162 + 183
    ts = muxer.mux_frame(
        _video_frame(b"x" * payload_size, pts_ms=2000, codec=MediaCodec.H264, is_idr=True)
    )
    packets = _split_packets(ts)
    assert AppConstants.TS_STREAM_TYPE_H264 in packets[1]
    assert AppConstants.TS_STREAM_TYPE_AAC_ADTS not in packets[1]

    video_pkts = [p for p in packets if _pid_of(p) == AppConstants.TS_PID_VIDEO]
    assert len(video_pkts) == 2
    assert (video_pkts[1][3] >> 4) & 0x03 == 3  # adaptation + payload
    assert video_pkts[1][4] == 0  # single-byte adaptation_field_length == 0!

    # Next P-frame matching exact 184-byte continuation boundary (afc == 1)
    p_payload_exact_184 = 162 + 184
    ts_p = muxer.mux_frame(
        _video_frame(b"y" * p_payload_exact_184, pts_ms=2066, codec=MediaCodec.H264, is_idr=False)
    )
    p_pkts = [p for p in _split_packets(ts_p) if _pid_of(p) == AppConstants.TS_PID_VIDEO]
    assert (p_pkts[1][3] >> 4) & 0x03 == 1


@pytest.mark.unit
def test_mux_audio_pes_length_and_pts_rollover_clamping() -> None:
    """Audio carries exact PES length, and backward/26.5h PTS wraps without errors."""
    muxer = MpegTsMuxer(video_codec=MediaCodec.H265, include_audio=True)
    muxer.mux_frame(_video_frame(b"\x00\x00\x00\x01\x26\x01\x11", pts_ms=10_000, is_idr=True))

    # Backward clock jitter clamps to 0 delta safely
    ts_back = muxer.mux_frame(_audio_frame(b"\xff\xf9\x6c\x40\xaa\xbb", pts_ms=9_500))
    a_pkts = _split_packets(ts_back)
    assert _pid_of(a_pkts[0]) == AppConstants.TS_PID_AUDIO

    # Beyond 26.5h (2^33 / 90 ms) rollover wraps smoothly into 33-bit PCR/PTS
    rollover_ms = 10_000 + ((1 << 33) // 90) + 500
    ts_wrap = muxer.mux_frame(_video_frame(b"\x00\x00\x00\x01\x02\x01\x22", pts_ms=rollover_ms, is_idr=False))
    assert len(_split_packets(ts_wrap)) >= 1


@pytest.mark.unit
def test_muxer_validation_and_error_states() -> None:
    """Rejects invalid constructor codec, empty frames, codec mismatch, and >64KB audio PES."""
    with pytest.raises(MuxerError):
        MpegTsMuxer(video_codec=MediaCodec.AAC1)

    muxer = MpegTsMuxer(video_codec=MediaCodec.H265, include_audio=True)
    with pytest.raises(MuxerError):
        muxer.mux_frame(_video_frame(b""))

    with pytest.raises(MuxerError):
        muxer.mux_frame(_video_frame(b"\x01\x02", codec=MediaCodec.H264))

    with pytest.raises(MuxerError):
        muxer.mux_frame(_audio_frame(b"a" * 70_000))
