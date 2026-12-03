"""Pure-Python ISO/IEC 13818-1 MPEG-TS muxer for H.265/H.264 video and AAC ADTS audio.

Architectural Layer: Domain Protocol Core (zero I/O, deterministic, 33-bit PTS safe).
"""

from __future__ import annotations

import struct

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType
from app.domain.errors import MuxerError
from app.domain.models import MediaFrame

_CRC32_MPEG2_POLY = 0x04C11DB7
_PES_PREFIX = b"\x00\x00\x01"
_PCR_BASE_HEADER_BYTES = 8  # 1B af_len + 1B flags + 6B PCR


def crc32_mpeg2(data: bytes) -> int:
    """Compute big-endian MPEG-2 PSI CRC-32 (non-reflected, no final XOR)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ _CRC32_MPEG2_POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def _encode_pts_33bit(pts_90k: int) -> bytes:
    """Encode a 33-bit 90 kHz PTS into 5 ISO/IEC 13818-1 PES timestamp bytes."""
    masked = pts_90k & AppConstants.TS_PTS_BITS_MASK
    b0 = 0x21 | (((masked >> 30) & 0x07) << 1)
    b1 = (masked >> 22) & 0xFF
    b2 = 0x01 | (((masked >> 15) & 0x7F) << 1)
    b3 = (masked >> 7) & 0xFF
    b4 = 0x01 | ((masked & 0x7F) << 1)
    return bytes((b0, b1, b2, b3, b4))


def _encode_pcr_42bit(pcr_90k: int) -> bytes:
    """Encode 33-bit PCR base (90 kHz) with 0 extension into 6 adaptation bytes."""
    masked = pcr_90k & AppConstants.TS_PTS_BITS_MASK
    b0 = (masked >> 25) & 0xFF
    b1 = (masked >> 17) & 0xFF
    b2 = (masked >> 9) & 0xFF
    b3 = (masked >> 1) & 0xFF
    b4 = ((masked & 0x01) << 7) | 0x7E
    return bytes((b0, b1, b2, b3, b4, 0x00))


def _ts_header(pid: int, pusi: bool, afc: int, continuity_counter: int) -> bytes:
    """Build 4-byte MPEG-TS transport packet header."""
    b1 = (0x40 if pusi else 0x00) | ((pid >> 8) & 0x1F)
    b2 = pid & 0xFF
    b3 = ((afc & 0x03) << 4) | (continuity_counter & 0x0F)
    return bytes((AppConstants.TS_SYNC_BYTE, b1, b2, b3))


def _build_adaptation_field(
    payload_len: int,
    pcr_90k: int | None,
    random_access: bool,
) -> bytes:
    """Build adaptation field guaranteeing exact 188-byte packet alignment."""
    if pcr_90k is not None:
        stuff_bytes = AppConstants.TS_MAX_PAYLOAD_BYTES - _PCR_BASE_HEADER_BYTES - payload_len
        flags = (0x40 if random_access else 0x00) | 0x10
        af_len = 1 + 6 + stuff_bytes
        return bytes((af_len, flags)) + _encode_pcr_42bit(pcr_90k) + (
            bytes((AppConstants.TS_STUFFING_BYTE,)) * stuff_bytes
        )

    stuff_total = AppConstants.TS_MAX_PAYLOAD_BYTES - payload_len
    if stuff_total == 1:
        return b"\x00"
    flags = 0x40 if random_access else 0x00
    return bytes((stuff_total - 1, flags)) + (
        bytes((AppConstants.TS_STUFFING_BYTE,)) * (stuff_total - 2)
    )


def _pad_psi_section(section_with_crc: bytes) -> bytes:
    """Wrap a PSI section with 0x00 pointer field and 0xFF stuffing to 184 payload bytes."""
    body = b"\x00" + section_with_crc
    pad_len = AppConstants.TS_MAX_PAYLOAD_BYTES - len(body)
    return body + (bytes((AppConstants.TS_STUFFING_BYTE,)) * pad_len)


class MpegTsMuxer:
    """Deterministic MPEG-TS packetizer converting MARF H.265/H.264/AAC frames to 188 B TS."""

    def __init__(self, video_codec: MediaCodec = MediaCodec.H265, include_audio: bool = True) -> None:
        """Initialize muxer state with video stream type and audio track toggle."""
        if video_codec not in (MediaCodec.H265, MediaCodec.H264):
            raise MuxerError(f"Unsupported video codec for MPEG-TS muxer: {video_codec}")
        self._video_codec = video_codec
        self._include_audio = include_audio
        self._base_pts_ms: int | None = None
        self._frame_count: int = 0
        self._cc: dict[int, int] = {
            AppConstants.TS_PID_PAT: 0,
            AppConstants.TS_PID_PMT: 0,
            AppConstants.TS_PID_VIDEO: 0,
            AppConstants.TS_PID_AUDIO: 0,
        }

    def _next_cc(self, pid: int) -> int:
        """Return and advance continuity counter modulo 16 for ``pid``."""
        current = self._cc[pid]
        self._cc[pid] = (current + 1) % AppConstants.TS_CONTINUITY_MOD
        return current

    def build_pat_packet(self) -> bytes:
        """Build 188-byte Program Association Table (PAT) pointing Program 1 to PMT PID."""
        section_len = 5 + 4 + 4
        head = struct.pack(">BH", 0x00, 0xB000 | section_len)
        table = head + struct.pack(">HBBBHH", 1, 0xC1, 0, 0, 1, 0xE000 | AppConstants.TS_PID_PMT)
        crc = struct.pack(">I", crc32_mpeg2(table))
        payload = _pad_psi_section(table + crc)
        return _ts_header(
            pid=AppConstants.TS_PID_PAT,
            pusi=True,
            afc=1,
            continuity_counter=self._next_cc(AppConstants.TS_PID_PAT),
        ) + payload

    def build_pmt_packet(self) -> bytes:
        """Build 188-byte Program Map Table (PMT) advertising configured video and audio PIDs."""
        video_type = (
            AppConstants.TS_STREAM_TYPE_H265
            if self._video_codec == MediaCodec.H265
            else AppConstants.TS_STREAM_TYPE_H264
        )
        descriptors = bytearray()
        descriptors += struct.pack(">BHH", video_type, 0xE000 | AppConstants.TS_PID_VIDEO, 0xF000)
        if self._include_audio:
            descriptors += struct.pack(
                ">BHH",
                AppConstants.TS_STREAM_TYPE_AAC_ADTS,
                0xE000 | AppConstants.TS_PID_AUDIO,
                0xF000,
            )

        section_len = 9 + len(descriptors) + 4
        table = struct.pack(
            ">BHHBBBHH",
            0x02,
            0xB000 | section_len,
            1,
            0xC1,
            0,
            0,
            0xE000 | AppConstants.TS_PID_VIDEO,
            0xF000,
        ) + bytes(descriptors)
        crc = struct.pack(">I", crc32_mpeg2(table))
        payload = _pad_psi_section(table + crc)
        return _ts_header(
            pid=AppConstants.TS_PID_PMT,
            pusi=True,
            afc=1,
            continuity_counter=self._next_cc(AppConstants.TS_PID_PMT),
        ) + payload

    def _compute_pts_90k(self, pts_ms: int) -> int:
        """Convert camera epoch milliseconds to wrapped 33-bit 90 kHz clock ticks."""
        if self._base_pts_ms is None:
            self._base_pts_ms = pts_ms
        delta_ms = max(0, pts_ms - self._base_pts_ms)
        return (delta_ms * AppConstants.TS_KHZ_PER_MS) & AppConstants.TS_PTS_BITS_MASK

    def _build_pes_packet(self, frame: MediaFrame, pts_90k: int) -> bytes:
        """Prepend ISO/IEC 13818-1 PES header and encoded 33-bit PTS to frame bytes."""
        is_video = frame.is_video
        stream_id = (
            AppConstants.TS_PES_STREAM_ID_VIDEO
            if is_video
            else AppConstants.TS_PES_STREAM_ID_AUDIO
        )
        pts_bytes = _encode_pts_33bit(pts_90k)
        optional_header = b"\x80\x80\x05" + pts_bytes

        if is_video:
            pes_len = AppConstants.TS_PES_UNBOUNDED_LENGTH
        else:
            pes_len = len(optional_header) + len(frame.payload)
            if pes_len > AppConstants.TS_PES_MAX_LENGTH:
                raise MuxerError(f"Audio PES length exceeds 65535 bytes: {pes_len}")

        return _PES_PREFIX + struct.pack(">BH", stream_id, pes_len) + optional_header + frame.payload

    def _packetize_pes(
        self,
        pid: int,
        pes_bytes: bytes,
        pcr_90k: int | None,
        random_access: bool,
    ) -> bytes:
        """Split a complete PES buffer into exact 188-byte MPEG-TS packets."""
        out = bytearray()
        offset = 0
        total = len(pes_bytes)

        while offset < total:
            is_first = offset == 0
            include_pcr = pcr_90k if is_first else None
            max_chunk = (
                AppConstants.TS_MAX_PAYLOAD_BYTES - _PCR_BASE_HEADER_BYTES
                if include_pcr is not None
                else AppConstants.TS_MAX_PAYLOAD_BYTES
            )
            chunk = pes_bytes[offset : offset + max_chunk]
            need_af = include_pcr is not None or len(chunk) < AppConstants.TS_MAX_PAYLOAD_BYTES
            afc = 3 if need_af else 1
            header = _ts_header(
                pid=pid,
                pusi=is_first,
                afc=afc,
                continuity_counter=self._next_cc(pid),
            )
            out += header
            if need_af:
                out += _build_adaptation_field(
                    payload_len=len(chunk),
                    pcr_90k=include_pcr,
                    random_access=(random_access and is_first),
                )
            out += chunk
            offset += len(chunk)

        return bytes(out)

    def mux_frame(self, frame: MediaFrame) -> bytes:
        """Mux one MediaFrame into 188-byte aligned MPEG-TS packets.

        Args:
            frame: Validated H.265, H.264, or AAC1 frame decoded from MARF + 64.

        Returns:
            Contiguous byte sequence whose length is an exact multiple of 188.

        Raises:
            MuxerError: If frame payload is empty or carries an incompatible codec.
        """
        if not frame.payload:
            raise MuxerError("Cannot mux empty frame payload")

        if frame.frame_type == MediaFrameType.AUDIO:
            if not self._include_audio or frame.codec != MediaCodec.AAC1:
                return b""
            pts_90k = self._compute_pts_90k(frame.pts_ms)
            pes = self._build_pes_packet(frame, pts_90k)
            return self._packetize_pes(AppConstants.TS_PID_AUDIO, pes, None, False)

        if frame.codec != self._video_codec:
            raise MuxerError(
                f"Frame codec {frame.codec.value} mismatches muxer {self._video_codec.value}"
            )

        out = bytearray()
        should_emit_psi = (
            self._frame_count == 0
            or frame.is_keyframe
            or (self._frame_count % AppConstants.TS_PSI_CADENCE_FRAMES == 0)
        )
        if should_emit_psi:
            out += self.build_pat_packet()
            out += self.build_pmt_packet()

        pts_90k = self._compute_pts_90k(frame.pts_ms)
        pes = self._build_pes_packet(frame, pts_90k)
        out += self._packetize_pes(
            pid=AppConstants.TS_PID_VIDEO,
            pes_bytes=pes,
            pcr_90k=pts_90k,
            random_access=frame.is_keyframe,
        )
        self._frame_count += 1
        return bytes(out)
