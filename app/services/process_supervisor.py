"""PID-1 process supervisor orchestrating MediaMTX, nvr-recorder, and graceful SIGTERM drain.

Architectural Layer: Infrastructure / Process Orchestration.
Safety Invariant: Shuts down publishers before MediaMTX in reverse drain_order so active
fMP4 recording segments flush cleanly to disk before exit, then reaps any orphan FFmpeg jobs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from app.config import AppConstants
from app.domain.enums import ProcessState
from app.domain.errors import ValidationError
from app.domain.interfaces import Clock, ManagedProcess, ProcessLauncher
from app.domain.models import DrainReport, ProcessSpec
from app.services.retention_reaper import SystemClock


class AsyncioManagedProcess:
    """Thin production adapter wrapping ``asyncio.subprocess.Process``."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc

    @property
    def pid(self) -> int:
        """Return OS PID of child process."""
        return int(self._proc.pid)

    @property
    def returncode(self) -> int | None:
        """Return exit status code or None while running."""
        return self._proc.returncode

    def send_sigterm(self) -> None:
        """Deliver SIGTERM to child process."""
        self._proc.terminate()

    def send_sigkill(self) -> None:
        """Deliver SIGKILL to unresponsive child process."""
        self._proc.kill()

    async def wait(self, timeout_sec: float) -> int | None:
        """Await exit up to ``timeout_sec``, returning exit code or None on timeout."""
        try:
            return await asyncio.wait_for(self._proc.wait(), timeout=timeout_sec)
        except TimeoutError:
            return None


class AsyncioProcessLauncher:
    """Real ProcessLauncher spawning child processes via ``asyncio.create_subprocess_exec``."""

    async def spawn(self, spec: ProcessSpec) -> ManagedProcess:
        """Spawn ``spec.command`` without shell interpolation."""
        if not spec.command:
            raise ValidationError(f"ProcessSpec {spec.name!r} has empty command")
        proc = await asyncio.create_subprocess_exec(*spec.command)
        return AsyncioManagedProcess(proc)


class ProcessSupervisor:
    """Supervises ordered container child processes with crash backoff and graceful drain."""

    def __init__(
        self,
        specs: list[ProcessSpec],
        launcher: ProcessLauncher | None = None,
        clock: Clock | None = None,
        drain_grace_sec: float = AppConstants.SUPERVISOR_DRAIN_GRACE_SEC,
        kill_grace_sec: float = AppConstants.SUPERVISOR_KILL_GRACE_SEC,
        orphan_reaper: Callable[[], int] | None = None,
    ) -> None:
        if not specs:
            raise ValidationError("ProcessSupervisor requires at least one ProcessSpec")
        if drain_grace_sec <= 0.0 or kill_grace_sec <= 0.0:
            raise ValidationError("drain_grace_sec and kill_grace_sec must be positive")

        seen: set[str] = set()
        for spec in specs:
            if not spec.name.strip() or not spec.command:
                raise ValidationError("Each ProcessSpec requires non-empty name and command")
            if spec.name in seen:
                raise ValidationError(f"Duplicate ProcessSpec name: {spec.name!r}")
            seen.add(spec.name)

        self._specs = sorted(specs, key=lambda s: (s.drain_order, s.name))
        self._launcher = launcher or AsyncioProcessLauncher()
        self._clock = clock or SystemClock()
        self._drain_grace_sec = drain_grace_sec
        self._kill_grace_sec = kill_grace_sec
        self._orphan_reaper = orphan_reaper

        self._procs: dict[str, ManagedProcess] = {}
        self._states: dict[str, ProcessState] = {s.name: ProcessState.STOPPED for s in self._specs}
        self._restart_counts: dict[str, int] = {s.name: 0 for s in self._specs}
        self._next_restart_mono: dict[str, float] = {}
        self._draining = False

    def states(self) -> dict[str, ProcessState]:
        """Return shallow copy of current lifecycle states per supervised process."""
        return dict(self._states)

    def restart_counts(self) -> dict[str, int]:
        """Return cumulative crash-restart counts per supervised process."""
        return dict(self._restart_counts)

    async def start_all(self) -> None:
        """Spawn all configured child processes in ascending ``drain_order``."""
        self._draining = False
        for spec in self._specs:
            existing = self._procs.get(spec.name)
            if existing is not None and existing.returncode is None:
                continue
            self._states[spec.name] = ProcessState.STARTING
            proc = await self._launcher.spawn(spec)
            self._procs[spec.name] = proc
            self._states[spec.name] = ProcessState.RUNNING
            self._next_restart_mono.pop(spec.name, None)

    async def check_and_restart_crashed(self) -> list[str]:
        """Detect exited critical processes and restart them after monotonic crash backoff."""
        if self._draining:
            return []
        now_mono = self._clock.monotonic()
        restarted: list[str] = []

        for spec in self._specs:
            proc = self._procs.get(spec.name)
            if proc is None or proc.returncode is None:
                continue

            self._states[spec.name] = ProcessState.FAILED
            if not spec.critical:
                continue

            due_mono = self._next_restart_mono.get(spec.name)
            if due_mono is None:
                steps = AppConstants.SUPERVISOR_RESTART_BACKOFF_SEC
                delay = steps[min(self._restart_counts[spec.name], len(steps) - 1)]
                self._next_restart_mono[spec.name] = now_mono + delay
                continue
            if now_mono < due_mono:
                continue

            self._states[spec.name] = ProcessState.STARTING
            new_proc = await self._launcher.spawn(spec)
            self._procs[spec.name] = new_proc
            self._states[spec.name] = ProcessState.RUNNING
            self._restart_counts[spec.name] += 1
            self._next_restart_mono.pop(spec.name, None)
            restarted.append(spec.name)

        return restarted

    async def drain_and_stop(self) -> DrainReport:
        """Stop children in reverse ``drain_order`` (publishers before MediaMTX) and reap orphans."""
        self._draining = True
        stopped: list[str] = []
        force_killed: list[str] = []

        for spec in reversed(self._specs):
            proc = self._procs.get(spec.name)
            if proc is None or proc.returncode is not None:
                self._states[spec.name] = ProcessState.STOPPED
                continue

            self._states[spec.name] = ProcessState.DRAINING
            proc.send_sigterm()
            rc = await proc.wait(self._drain_grace_sec)
            if rc is None:
                proc.send_sigkill()
                await proc.wait(self._kill_grace_sec)
                force_killed.append(spec.name)
            else:
                stopped.append(spec.name)
            self._states[spec.name] = ProcessState.STOPPED

        orphans = self._orphan_reaper() if self._orphan_reaper is not None else 0
        return DrainReport(
            stopped_names=tuple(stopped),
            force_killed_names=tuple(force_killed),
            orphan_reaped_count=orphans,
        )
