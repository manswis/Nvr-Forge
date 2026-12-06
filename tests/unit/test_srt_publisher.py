"""Exhaustive unit tests for FfmpegSrtPublisher and orphan FFmpeg process reaping."""

from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.services.kp2p.srt_publisher import (
    FfmpegSrtPublisher,
    build_srt_ffmpeg_command,
    reap_orphan_ffmpeg_processes,
)


@pytest.mark.unit
def test_build_srt_ffmpeg_command_validation() -> None:
    """Builds zero-transcode SRT command and rejects invalid or shell-injected URLs."""
    url = "srt://127.0.0.1:8890?streamid=publish:cam_1:user:pass"
    cmd = build_srt_ffmpeg_command(url)
    assert cmd[0] == "ffmpeg" and "-c" in cmd and "copy" in cmd and cmd[-1] == url
    assert "-analyzeduration" in cmd and str(AppConstants.MEDIAMTX_FFMPEG_PROBE_US) in cmd
    assert "-probesize" in cmd and str(AppConstants.MEDIAMTX_FFMPEG_PROBESIZE_BYTES) in cmd

    for bad in ("", "rtsp://127.0.0.1:8554/cam_1", "srt://127.0.0.1:8890 bad", "srt://a\nb"):
        with pytest.raises(ValidationError):
            build_srt_ffmpeg_command(bad)


@pytest.mark.unit
async def test_ffmpeg_srt_publisher_write_broken_pipe_and_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests start, idempotent start, write, broken pipe, EOF close, and SIGTERM/SIGKILL."""
    pub = FfmpegSrtPublisher("srt://127.0.0.1:8890?streamid=publish:cam_1:u:p")
    pub.write(b"ignored_before_start")
    pub.flush()
    assert pub.bytes_written == 0
    assert await pub.close() is None

    # 1. Real stdin-reading child process exits cleanly on stdin EOF
    cat_script = "import sys; sys.stdin.buffer.read()"
    orig_exec = asyncio.create_subprocess_exec

    async def _spawn_cat(*_args: object, **kwargs: object) -> asyncio.subprocess.Process:
        return await orig_exec(sys.executable, "-c", cat_script, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn_cat)
    await pub.start()
    await pub.start()  # Idempotent when already running
    pub.write(b"\x47" * 188)
    assert pub.bytes_written == 188 and not pub.broken_pipe
    rc = await pub.close(timeout_sec=2.0)
    assert rc == 0

    # 2. Child ignoring stdin EOF but obeying SIGTERM exercises EOF-timeout -> SIGTERM exit
    sleep_script = "import time; time.sleep(30)"

    async def _spawn_sleep(*_args: object, **kwargs: object) -> asyncio.subprocess.Process:
        return await orig_exec(
            sys.executable, "-c", sleep_script, **kwargs  # type: ignore[arg-type]
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn_sleep)
    pub_term = FfmpegSrtPublisher("srt://127.0.0.1:8890?streamid=publish:cam_t:u:p")
    await pub_term.start()
    assert await pub_term.close(timeout_sec=0.05) is not None

    # 3. Stubborn child ignoring stdin EOF AND SIGTERM exercises SIGTERM -> SIGKILL escalation
    ready_file = Path("/tmp/nvr_test_srt_ready")
    ready_file.unlink(missing_ok=True)
    stubborn_script = (
        "import pathlib, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(ready_file)!r}).write_text('ok'); "
        "time.sleep(30)"
    )

    async def _spawn_stubborn(*_args: object, **kwargs: object) -> asyncio.subprocess.Process:
        return await orig_exec(
            sys.executable, "-c", stubborn_script, **kwargs  # type: ignore[arg-type]
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn_stubborn)
    pub2 = FfmpegSrtPublisher("srt://127.0.0.1:8890?streamid=publish:cam_2:u:p")
    await pub2.start()
    for _ in range(100):
        if ready_file.exists():
            break
        await asyncio.sleep(0.02)
    ready_file.unlink(missing_ok=True)
    assert pub2._proc is not None and pub2._proc.stdin is not None
    # Simulate BrokenPipeError on write
    def _raise_pipe(_data: bytes) -> None:
        raise BrokenPipeError("broken")

    monkeypatch.setattr(pub2._proc.stdin, "write", _raise_pipe)
    pub2.write(b"\x47" * 188)
    assert pub2.broken_pipe is True

    # Simulate already-closing stdin branch
    pub2._broken_pipe = False
    monkeypatch.setattr(pub2._proc.stdin, "is_closing", lambda: True)
    pub2.write(b"\x47" * 188)
    assert pub2.broken_pipe is True

    rc2 = await pub2.close(timeout_sec=0.05)
    assert rc2 is not None


@pytest.mark.unit
def test_reap_orphan_ffmpeg_processes_filters_strictly(tmp_path: Path) -> None:
    """Reaps ONLY ppid==1 ffmpeg processes targeting loopback SRT; ignores unrelated processes."""
    assert reap_orphan_ffmpeg_processes(proc_root=tmp_path / "no_proc") == 0

    proc_dir = tmp_path / "proc"
    proc_dir.mkdir()
    (proc_dir / "not_a_pid").mkdir()

    srt_host = f"{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_SRT_PORT}"

    def _make_proc(pid: str, comm: str, stat_line: str, cmdline: str) -> None:
        p = proc_dir / pid
        p.mkdir()
        (p / "comm").write_text(comm + "\n", encoding="utf-8")
        (p / "stat").write_text(stat_line, encoding="utf-8")
        (p / "cmdline").write_text(cmdline, encoding="utf-8")

    # Matching orphan NVR-Forge SRT ffmpeg (ppid=1) -> REAPED
    _make_proc(
        "101", "ffmpeg", "101 (ffmpeg) S 1 1 1", f"ffmpeg\x00-f\x00mpegts\x00srt://{srt_host}"
    )
    # Matching orphan whose kill raises ProcessLookupError (already exited) -> ignored cleanly
    _make_proc("102", "ffmpeg", "102 (ffmpeg) S 1 1 1", f"ffmpeg\x00srt://{srt_host}")
    # Non-ffmpeg process -> ignored
    _make_proc("103", "python3", "103 (python3) S 1 1 1", f"python3\x00{srt_host}")
    # ffmpeg with ppid != 1 (still owned by active recorder) -> ignored
    _make_proc("104", "ffmpeg", "104 (ffmpeg) S 42 42 42", f"ffmpeg\x00srt://{srt_host}")
    # ffmpeg with ppid == 1 but unrelated target -> ignored
    _make_proc("105", "ffmpeg", "105 (ffmpeg) S 1 1 1", "ffmpeg\x00-i\x00movie.mkv")
    # Malformed stat files -> ignored safely
    _make_proc("106", "ffmpeg", "106 malformed_no_rparen", f"ffmpeg\x00srt://{srt_host}")
    _make_proc("107", "ffmpeg", "107 (ffmpeg) S", f"ffmpeg\x00srt://{srt_host}")
    _make_proc("108", "ffmpeg", "108 (ffmpeg) S bad_ppid", f"ffmpeg\x00srt://{srt_host}")

    killed: list[tuple[int, int]] = []

    def _fake_kill(pid: int, sig: int) -> None:
        if pid == 102:
            raise ProcessLookupError("already gone")
        killed.append((pid, sig))

    reaped = reap_orphan_ffmpeg_processes(proc_root=proc_dir, killer=_fake_kill)
    assert reaped == 1
    assert killed == [(101, signal.SIGTERM)]
