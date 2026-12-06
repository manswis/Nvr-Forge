"""Exhaustive unit tests for PID-1 ProcessSupervisor, crash backoff, and graceful SIGTERM drain."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from app.domain.enums import ProcessState
from app.domain.errors import ValidationError
from app.domain.models import ProcessSpec
from app.services.process_supervisor import (
    AsyncioProcessLauncher,
    ProcessSupervisor,
)


class _FakeClock:
    def __init__(self, mono: float = 100.0) -> None:
        self.mono = mono

    def now_epoch_sec(self) -> int:  # pragma: no cover
        return 1796479200

    def monotonic(self) -> float:
        return self.mono


class _FakeManagedProcess:
    """Deterministic fake process supporting clean exit, SIGTERM hang, and simulated crash."""

    def __init__(
        self,
        name: str,
        pid: int,
        events_log: list[str],
        hang_on_sigterm: bool = False,
    ) -> None:
        self._name = name
        self._pid = pid
        self._events = events_log
        self._hang = hang_on_sigterm
        self._rc: int | None = None

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def returncode(self) -> int | None:
        return self._rc

    def crash(self, code: int = 137) -> None:
        self._rc = code

    def send_sigterm(self) -> None:
        self._events.append(f"sigterm:{self._name}")
        if not self._hang:
            self._rc = 0

    def send_sigkill(self) -> None:
        self._events.append(f"sigkill:{self._name}")
        self._rc = -9

    async def wait(self, timeout_sec: float) -> int | None:
        assert timeout_sec > 0
        return self._rc


class _FakeLauncher:
    def __init__(
        self,
        events_log: list[str],
        hang_names: set[str] | None = None,
    ) -> None:
        self._events = events_log
        self._hang_names = hang_names or set()
        self._next_pid = 1000
        self.spawned: dict[str, list[_FakeManagedProcess]] = {}

    async def spawn(self, spec: ProcessSpec) -> _FakeManagedProcess:
        self._events.append(f"spawn:{spec.name}")
        self._next_pid += 1
        proc = _FakeManagedProcess(
            spec.name,
            self._next_pid,
            self._events,
            hang_on_sigterm=spec.name in self._hang_names,
        )
        self.spawned.setdefault(spec.name, []).append(proc)
        return proc


@pytest.mark.unit
async def test_asyncio_process_launcher_real_subprocess_sigterm_and_sigkill(
    tmp_path: Path,
) -> None:
    """Exercises real AsyncioProcessLauncher & AsyncioManagedProcess wait, SIGTERM, and SIGKILL."""
    launcher = AsyncioProcessLauncher()
    with pytest.raises(ValidationError):
        await launcher.spawn(ProcessSpec("bad", (), drain_order=1))

    # Wait until child installs SIG_IGN before sending SIGTERM (eliminates startup race)
    ready_file = tmp_path / "ready"
    ignore_sigterm_code = (
        "import pathlib, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(ready_file)!r}).write_text('ok'); "
        "time.sleep(30)"
    )
    proc = await launcher.spawn(
        ProcessSpec("stubborn", (sys.executable, "-c", ignore_sigterm_code), drain_order=1)
    )
    for _ in range(100):
        if ready_file.exists():
            break
        await asyncio.sleep(0.02)
    assert ready_file.exists()
    assert proc.pid > 0
    assert proc.returncode is None
    proc.send_sigterm()
    assert await proc.wait(timeout_sec=0.05) is None
    proc.send_sigkill()
    rc = await proc.wait(timeout_sec=2.0)
    assert rc is not None


@pytest.mark.unit
async def test_process_supervisor_ordering_backoff_drain_and_validation() -> None:
    """Covers startup order, reverse drain order, SIGKILL fallback, crash backoff, and orphans."""
    with pytest.raises(ValidationError):
        ProcessSupervisor([])
    with pytest.raises(ValidationError):
        ProcessSupervisor([ProcessSpec("a", ("x",), 1)], drain_grace_sec=0.0)
    with pytest.raises(ValidationError):
        ProcessSupervisor([ProcessSpec("", ("x",), 1)])
    with pytest.raises(ValidationError):
        ProcessSupervisor([ProcessSpec("a", ("x",), 1), ProcessSpec("a", ("y",), 2)])

    # Default launcher/clock constructor + never-started check & drain (orphan_reaper=None)
    idle_sup = ProcessSupervisor([ProcessSpec("a", ("x",), 1)])
    assert idle_sup.states() == {"a": ProcessState.STOPPED}
    assert await idle_sup.check_and_restart_crashed() == []
    idle_report = await idle_sup.drain_and_stop()
    assert idle_report.orphan_reaped_count == 0

    events: list[str] = []
    launcher = _FakeLauncher(events, hang_names={"mediamtx"})
    clock = _FakeClock(mono=100.0)
    specs = [
        ProcessSpec("nvr-web", ("uvicorn",), drain_order=30, critical=False),
        ProcessSpec("mediamtx", ("mediamtx",), drain_order=10, critical=True),
        ProcessSpec("nvr-recorder", ("recorder",), drain_order=20, critical=True),
    ]
    supervisor = ProcessSupervisor(
        specs,
        launcher=launcher,
        clock=clock,
        orphan_reaper=lambda: 2,
    )

    # 1. start_all launches strictly in ascending drain_order (mediamtx -> recorder -> web)
    await supervisor.start_all()
    assert events == ["spawn:mediamtx", "spawn:nvr-recorder", "spawn:nvr-web"]
    await supervisor.start_all()  # Idempotent when already running
    assert len(events) == 3

    # 2. Crash both non-critical web and critical recorder
    assert await supervisor.check_and_restart_crashed() == []
    launcher.spawned["nvr-web"][0].crash(1)
    launcher.spawned["nvr-recorder"][0].crash(137)

    # First check arms 1.0s monotonic backoff for recorder; non-critical web stays FAILED
    assert await supervisor.check_and_restart_crashed() == []
    assert supervisor.states()["nvr-web"] == ProcessState.FAILED
    assert supervisor.states()["nvr-recorder"] == ProcessState.FAILED

    # Still within backoff -> not restarted yet
    clock.mono = 100.5
    assert await supervisor.check_and_restart_crashed() == []

    # Past 1.0s backoff -> recorder restarts cleanly; web stays FAILED (critical=False)
    clock.mono = 101.2
    restarted = await supervisor.check_and_restart_crashed()
    assert restarted == ["nvr-recorder"]
    assert supervisor.restart_counts()["nvr-recorder"] == 1
    assert supervisor.states()["nvr-recorder"] == ProcessState.RUNNING

    # 3. Graceful SIGTERM drain stops in REVERSE drain_order (recorder BEFORE mediamtx),
    #    skips already-exited web, force-kills hung mediamtx, and reaps 2 orphan ffmpeg jobs
    events.clear()
    report = await supervisor.drain_and_stop()
    assert report.stopped_names == ("nvr-recorder",)
    assert report.force_killed_names == ("mediamtx",)
    assert report.orphan_reaped_count == 2
    assert events == ["sigterm:nvr-recorder", "sigterm:mediamtx", "sigkill:mediamtx"]
    assert all(st == ProcessState.STOPPED for st in supervisor.states().values())

    # Draining suppresses any further crash restarts
    assert await supervisor.check_and_restart_crashed() == []
