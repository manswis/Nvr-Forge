"""Zero-transcode FFmpeg loopback SRT publisher sink and orphan FFmpeg reaper.

Architectural Layer: Media Infrastructure Adapter.
Security Invariant: Publishes strictly to authenticated loopback SRT (127.0.0.1:8890)
and orphan reaping only targets NVR-Forge loopback SRT ffmpeg processes reparented to PID 1.
"""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Callable
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import ValidationError

_CONTROL_OR_SPACE_MAX_ORD = 32
_SRT_URL_PREFIX = "srt://"
_CLOSE_GRACE_SEC = 3.0
_PROC_STAT_PPID_INDEX = 1


def build_srt_ffmpeg_command(srt_publish_url: str) -> tuple[str, ...]:
    """Construct zero-re-encode FFmpeg command piping MPEG-TS stdin into loopback SRT."""
    clean = srt_publish_url.strip()
    if not clean.startswith(_SRT_URL_PREFIX) or any(
        ord(ch) <= _CONTROL_OR_SPACE_MAX_ORD for ch in clean
    ):
        raise ValidationError("Invalid SRT publish URL for FFmpeg command")
    return (
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "+genpts",
        "-analyzeduration",
        str(AppConstants.MEDIAMTX_FFMPEG_PROBE_US),
        "-probesize",
        str(AppConstants.MEDIAMTX_FFMPEG_PROBESIZE_BYTES),
        "-f",
        "mpegts",
        "-i",
        "pipe:0",
        "-c",
        "copy",
        "-f",
        "mpegts",
        clean,
    )


class FfmpegSrtPublisher:
    """Async FFmpeg subprocess sink implementing Domain TsPacketSink for loopback SRT."""

    def __init__(self, srt_publish_url: str) -> None:
        self._cmd = build_srt_ffmpeg_command(srt_publish_url)
        self._proc: asyncio.subprocess.Process | None = None
        self._bytes_written = 0
        self._broken_pipe = False

    @property
    def bytes_written(self) -> int:
        """Return total MPEG-TS bytes written to FFmpeg stdin."""
        return self._bytes_written

    @property
    def broken_pipe(self) -> bool:
        """Return True if FFmpeg closed stdin prematurely."""
        return self._broken_pipe

    async def start(self) -> None:
        """Launch FFmpeg subprocess ready to receive MPEG-TS packets on stdin."""
        if self._proc is not None and self._proc.returncode is None:
            return
        self._broken_pipe = False
        self._proc = await asyncio.create_subprocess_exec(
            *self._cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

    def write(self, chunk: bytes) -> None:
        """Write 188-byte MPEG-TS chunk into FFmpeg stdin buffer."""
        if not chunk or self._broken_pipe or self._proc is None or self._proc.stdin is None:
            return
        if self._proc.stdin.is_closing():
            self._broken_pipe = True
            return
        try:
            self._proc.stdin.write(chunk)
            self._bytes_written += len(chunk)
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            self._broken_pipe = True

    def flush(self) -> None:
        """No-op sync flush hook fulfilling TsPacketSink protocol."""

    async def close(self, timeout_sec: float = _CLOSE_GRACE_SEC) -> int | None:
        """Close stdin cleanly so MediaMTX finalizes fMP4, escalating to SIGTERM/SIGKILL."""
        proc = self._proc
        self._proc = None
        if proc is None:
            return None

        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        try:
            return await asyncio.wait_for(proc.wait(), timeout=timeout_sec)
        except TimeoutError:
            proc.terminate()
        try:
            return await asyncio.wait_for(proc.wait(), timeout=timeout_sec)
        except TimeoutError:
            proc.kill()
            return await proc.wait()


def _parse_proc_ppid(stat_text: str) -> int | None:
    """Extract parent PID from Linux ``/proc/<pid>/stat`` safely handling spaces in comm."""
    rparen = stat_text.rfind(")")
    if rparen < 0:
        return None
    fields = stat_text[rparen + 1 :].split()
    if len(fields) <= _PROC_STAT_PPID_INDEX:
        return None
    try:
        return int(fields[_PROC_STAT_PPID_INDEX])
    except ValueError:
        return None


def reap_orphan_ffmpeg_processes(
    proc_root: Path = Path("/proc"),
    killer: Callable[[int, int], None] = os.kill,
) -> int:
    """Terminate orphaned NVR-Forge loopback SRT ``ffmpeg`` processes reparented to PID 1."""
    if not proc_root.is_dir():
        return 0
    needle = f"{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_SRT_PORT}"
    reaped = 0
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
            if comm != "ffmpeg":
                continue
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
            if _parse_proc_ppid(stat_text) != 1:
                continue
            cmdline = (entry / "cmdline").read_text(encoding="utf-8", errors="ignore")
            if needle not in cmdline:
                continue
            killer(pid, signal.SIGTERM)
            reaped += 1
        except OSError:
            continue
    return reaped
