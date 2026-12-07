"""Container-safe NVR host NTP verification (SNTP UDP primary + Linux adjtimex fallback).

Architectural Layer: Security & Time Infrastructure Adapter implementing ClockSyncChecker.
"""

from __future__ import annotations

import asyncio
import ctypes
import socket
import struct
import time
from collections.abc import Callable
from datetime import UTC, datetime

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.domain.interfaces import Clock
from app.domain.models import ClockSyncStatus
from app.services.retention_reaper import SystemClock

_SNTP_LI_VN_MODE_CLIENT = 0x1B
_SNTP_FRAC_SCALE = float(1 << 32)
_SNTP_TIMESTAMPS_OFFSET = 32
_SNTP_UNPACK_FMT = "!IIII"
_STA_UNSYNC = 0x0040
_TIMEX_BUFFER_LONGS = 32
_TIMEX_STATUS_INDEX = 4  # struct timex.status offset on 64-bit Linux


def build_sntp_packet() -> bytes:
    """Build a 48-byte RFC 4330 SNTP client request datagram."""
    pkt = bytearray(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
    pkt[0] = _SNTP_LI_VN_MODE_CLIENT
    return bytes(pkt)


def parse_sntp_reply(raw: bytes, t1_unix: float, t4_unix: float) -> tuple[float, float]:
    """Compute ``(rtt_sec, offset_sec)`` from a 48-byte RFC 4330 SNTP reply."""
    if len(raw) < AppConstants.HW_PROBE_SNTP_PACKET_BYTES:
        raise ValidationError("Truncated SNTP reply packet")
    t2_sec, t2_frac, t3_sec, t3_frac = struct.unpack_from(
        _SNTP_UNPACK_FMT, raw, _SNTP_TIMESTAMPS_OFFSET
    )
    if t2_sec == 0 or t3_sec == 0:
        raise ValidationError("SNTP server returned zero timestamp")
    delta = AppConstants.HW_PROBE_SNTP_NTP_EPOCH_DELTA
    t2_unix = (t2_sec - delta) + (t2_frac / _SNTP_FRAC_SCALE)
    t3_unix = (t3_sec - delta) + (t3_frac / _SNTP_FRAC_SCALE)
    rtt = (t4_unix - t1_unix) - (t3_unix - t2_unix)
    offset = ((t2_unix - t1_unix) + (t3_unix - t4_unix)) / 2.0
    return (rtt, offset)


def query_sntp_udp(
    host: str = AppConstants.HW_PROBE_SNTP_HOST,
    port: int = AppConstants.HW_PROBE_SNTP_PORT,
    timeout_sec: float = AppConstants.HW_PROBE_SNTP_TIMEOUT_SEC,
) -> tuple[float, float]:  # pragma: no cover - live UDP network call
    """Execute one blocking read-only SNTP UDP 123 query."""
    req = build_sntp_packet()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout_sec)
        t1 = time.time()
        sock.sendto(req, (host, port))
        raw, _addr = sock.recvfrom(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
        t4 = time.time()
    return parse_sntp_reply(raw, t1, t4)


def check_kernel_adjtimex_synced() -> bool | None:  # pragma: no cover - Linux syscall fallback
    """Read Linux ``adjtimex`` ``STA_UNSYNC`` bit; return ``None`` if unavailable or blocked."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        adjtimex = getattr(libc, "adjtimex", None)
        if adjtimex is None:
            return None
        buf = (ctypes.c_long * _TIMEX_BUFFER_LONGS)()
        rc = int(adjtimex(ctypes.byref(buf)))
        if rc < 0:
            return None
        status_bits = int(buf[_TIMEX_STATUS_INDEX])
        return (status_bits & _STA_UNSYNC) == 0
    except OSError:
        return None


class SntpAndKernelClockSyncChecker:
    """Verifies NVR host NTP sync via read-only SNTP UDP with Linux ``adjtimex`` fallback."""

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        sntp_query_fn: Callable[[], tuple[float, float]] | None = None,
        kernel_sync_fn: Callable[[], bool | None] | None = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._sntp_query_fn = sntp_query_fn or query_sntp_udp
        self._kernel_sync_fn = kernel_sync_fn or check_kernel_adjtimex_synced

    async def check(self) -> ClockSyncStatus:
        """Check wall-clock sanity, SNTP offset, and fallback kernel sync state."""
        now_dt = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)
        if now_dt.year < AppConstants.MIN_RETENTION_VALID_YEAR:
            return ClockSyncStatus(
                verified=False,
                source="wall_clock",
                offset_sec=None,
                detail=f"NVR host clock year {now_dt.year} is below minimum valid year",
            )

        try:
            _rtt, offset = await asyncio.to_thread(self._sntp_query_fn)
            rounded = round(offset, 4)
            if abs(offset) <= AppConstants.HOST_NTP_MAX_OFFSET_SEC:
                return ClockSyncStatus(
                    verified=True,
                    source="sntp",
                    offset_sec=rounded,
                    detail=f"SNTP verified (offset {rounded:+.3f}s)",
                )
            return ClockSyncStatus(
                verified=False,
                source="sntp",
                offset_sec=rounded,
                detail=f"NVR host clock offset {rounded:+.3f}s exceeds safe limit",
            )
        except (OSError, TimeoutError, ValidationError):
            pass

        kernel_synced = await asyncio.to_thread(self._kernel_sync_fn)
        if kernel_synced is True:
            return ClockSyncStatus(
                verified=True,
                source="adjtimex",
                offset_sec=None,
                detail="Kernel NTP clock synchronized",
            )
        if kernel_synced is False:
            return ClockSyncStatus(
                verified=False,
                source="adjtimex",
                offset_sec=None,
                detail="NVR host NTP unverified (kernel STA_UNSYNC set)",
            )
        return ClockSyncStatus(
            verified=False,
            source="unavailable",
            offset_sec=None,
            detail="NVR host NTP unverified",
        )
