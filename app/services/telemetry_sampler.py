"""Periodic 5-minute recorder & host telemetry sampler writing to SQLite ring buffer.

Architectural Layer: Application Service / Telemetry Instrumentation (Phase T2).
Safety Invariants:
- Never wakes sleeping/idle 4G cameras to poll RSSI.
- Gracefully degrades missing Linux procfs/sysfs sensors to ``None`` in containers/macOS.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from app.config import AppConstants
from app.domain.enums import WorkerState
from app.domain.interfaces import TelemetryRepository
from app.domain.models import CameraRecord, EffectiveCameraState, WorkerTelemetry
from app.domain.schedule import compute_effective_state
from app.domain.telemetry import (
    IncidentRecord,
    TelemetrySampleRow,
    bucket_utc_floor,
    format_bucket_utc,
)

_MILLI_C_DIVISOR = 1000.0
_KB_PER_MB = 1024.0
_BITS_PER_BYTE = 8.0
_BITS_PER_KILOBIT = 1000.0
_PCT_MAX = 100.0
_MIN_INTERVAL_SEC = 1.0
_DEFAULT_FPS_ESTIMATE = 15.0


@dataclass(frozen=True, slots=True)
class HostMetricsSnapshot:
    """Point-in-time Linux host CPU, memory, thermal, and uptime snapshot."""

    cpu_pct: float | None = None
    mem_used_mb: float | None = None
    mem_total_mb: float | None = None
    temp_c: float | None = None
    disk_write_p95_ms: float | None = None
    uptime_sec: float | None = None


class HostMetricsReader(Protocol):
    """Hardware-abstracted host sensor reader for deterministic unit testing."""

    def read_snapshot(self) -> HostMetricsSnapshot:
        """Read current host metrics; unavailable sensors return None."""
        ...


class LinuxHostMetricsReader:
    """Procfs/sysfs host metrics reader with graceful None fallback outside Linux."""

    def __init__(self, proc_root: Path = Path("/proc"), sys_root: Path = Path("/sys")) -> None:
        self._proc_root = proc_root
        self._sys_root = sys_root
        self._prev_cpu: tuple[int, int] | None = None

    def _read_cpu_pct(self) -> float | None:
        stat_path = self._proc_root / "stat"
        try:
            first_line = stat_path.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError):
            return None
        parts = first_line.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return None
        try:
            nums = [int(x) for x in parts[1:]]
        except ValueError:
            return None
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        prev = self._prev_cpu
        self._prev_cpu = (idle, total)
        if prev is None or total <= prev[1]:
            return None
        d_total = total - prev[1]
        d_idle = idle - prev[0]
        return round(max(0.0, min(_PCT_MAX, ((d_total - d_idle) / float(d_total)) * _PCT_MAX)), 1)

    def _read_mem_mb(self) -> tuple[float | None, float | None]:
        mem_path = self._proc_root / "meminfo"
        try:
            lines = mem_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None, None
        parsed: dict[str, int] = {}
        for line in lines:
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            val_parts = rest.strip().split()
            if val_parts and val_parts[0].isdigit():
                parsed[key] = int(val_parts[0])
        total_kb = parsed.get("MemTotal")
        avail_kb = parsed.get("MemAvailable")
        if total_kb is None or avail_kb is None or total_kb <= 0:
            return None, None
        used_mb = round(max(0, total_kb - avail_kb) / _KB_PER_MB, 1)
        total_mb = round(total_kb / _KB_PER_MB, 1)
        return used_mb, total_mb

    def _read_temp_c(self) -> float | None:
        thermal_path = self._sys_root / "class" / "thermal" / "thermal_zone0" / "temp"
        try:
            raw = thermal_path.read_text(encoding="utf-8").strip()
            milli = float(raw)
        except (OSError, ValueError):
            return None
        return round(milli / _MILLI_C_DIVISOR, 1)

    def _read_uptime_sec(self) -> float | None:
        uptime_path = self._proc_root / "uptime"
        try:
            raw = uptime_path.read_text(encoding="utf-8").strip().split()[0]
            return float(raw)
        except (OSError, IndexError, ValueError):
            return None

    def read_snapshot(self) -> HostMetricsSnapshot:
        """Read current host metrics safely."""
        mem_used, mem_total = self._read_mem_mb()
        return HostMetricsSnapshot(
            cpu_pct=self._read_cpu_pct(),
            mem_used_mb=mem_used,
            mem_total_mb=mem_total,
            temp_c=self._read_temp_c(),
            uptime_sec=self._read_uptime_sec(),
        )


def _classify_camera_state(
    cam: CameraRecord,
    worker: WorkerTelemetry | None,
    eff: EffectiveCameraState,
    storage_healthy: bool,
) -> str:
    """Map camera schedule + worker telemetry to canonical ``rec|idle|off|missed|gap``."""
    if not cam.enabled or not eff.should_record:
        if worker is not None and worker.state in {
            WorkerState.OFFLINE_BACKOFF,
            WorkerState.SLOT_BUSY,
            WorkerState.AUTH_LOCKED,
        }:
            return "off"
        return "idle"
    if not storage_healthy:
        return "missed"
    if worker is None:
        return "off"
    if worker.state == WorkerState.STREAMING and worker.mediamtx_recording:
        return "rec"
    if worker.state in {
        WorkerState.OFFLINE_BACKOFF,
        WorkerState.SLOT_BUSY,
        WorkerState.AUTH_LOCKED,
        WorkerState.PAUSED_FOR_APP,
    }:
        return "missed"
    return "gap"


class TelemetrySampler:
    """Samples worker deltas + host sensors into 5-min ``telemetry_samples`` ring buffer."""

    def __init__(
        self,
        telemetry_repo: TelemetryRepository,
        host_reader: HostMetricsReader | None = None,
    ) -> None:
        self._repo = telemetry_repo
        self._host_reader: HostMetricsReader = host_reader or LinuxHostMetricsReader()
        self._prev_counters: dict[str, tuple[int, int, float]] = {}
        self._active_incidents: dict[str, str] = {}

    def collect_and_persist_once(
        self,
        *,
        cameras: Sequence[CameraRecord],
        workers: dict[str, WorkerTelemetry],
        storage_healthy: bool,
        now_utc: datetime,
        now_mono: float,
        disk_write_p95_ms: float | None = None,
    ) -> list[TelemetrySampleRow]:
        """Collect one aligned 5-minute snapshot batch, update incidents, and prune >7d."""
        bucket_dt = bucket_utc_floor(now_utc)
        bucket_ts = format_bucket_utc(bucket_dt)
        rows: list[TelemetrySampleRow] = []
        total_drops_delta = 0

        for cam in cameras:
            worker = workers.get(cam.id)
            eff = compute_effective_state(cam, worker, storage_healthy, now_utc, now_mono)
            state = _classify_camera_state(cam, worker, eff, storage_healthy)
            bitrate_kbps = 0.0
            loss_pct = _PCT_MAX if state in {"off", "missed"} else 0.0
            fps = _DEFAULT_FPS_ESTIMATE if state == "rec" else 0.0

            if worker is not None:
                prev = self._prev_counters.get(cam.id)
                self._prev_counters[cam.id] = (worker.bytes_rx, worker.dropped_frames, now_mono)
                if prev is not None and now_mono > prev[2]:
                    dt_sec = max(_MIN_INTERVAL_SEC, now_mono - prev[2])
                    bytes_delta = max(0, worker.bytes_rx - prev[0])
                    drops_delta = max(0, worker.dropped_frames - prev[1])
                    total_drops_delta += drops_delta
                    if state == "rec":
                        bitrate_kbps = round(
                            (bytes_delta * _BITS_PER_BYTE) / dt_sec / _BITS_PER_KILOBIT, 2
                        )
                        expected_frames = max(1.0, dt_sec * _DEFAULT_FPS_ESTIMATE)
                        loss_pct = round(min(_PCT_MAX, (drops_delta / expected_frames) * _PCT_MAX), 2)

            rows.append(
                TelemetrySampleRow(
                    ts_bucket_utc=bucket_ts,
                    camera_id=cam.id,
                    state=state,
                    bitrate_kbps=bitrate_kbps,
                    fps=fps,
                    loss_pct=loss_pct,
                )
            )
            self._track_incident_transition(cam.id, state, bucket_ts)

        host_snap = self._host_reader.read_snapshot()
        rows.append(
            TelemetrySampleRow(
                ts_bucket_utc=bucket_ts,
                camera_id=AppConstants.TELEMETRY_HOST_ENTITY_ID,
                state="host",
                disk_write_p95_ms=(
                    disk_write_p95_ms
                    if disk_write_p95_ms is not None
                    else host_snap.disk_write_p95_ms
                ),
                cpu_pct=host_snap.cpu_pct,
                mem_used_mb=host_snap.mem_used_mb,
                mem_total_mb=host_snap.mem_total_mb,
                temp_c=host_snap.temp_c,
                ai_p95_ms=None,
                dropped_frames=total_drops_delta,
            )
        )

        self._repo.upsert_samples(rows)
        cutoff = format_bucket_utc(
            bucket_dt - timedelta(days=AppConstants.TELEMETRY_RETENTION_DAYS)
        )
        self._repo.prune_samples_before(cutoff)
        return rows

    def _track_incident_transition(self, camera_id: str, state: str, bucket_ts: str) -> None:
        """Open or close persistent incident records on fault transitions."""
        is_fault = state in {"off", "missed", "gap"}
        active_start = self._active_incidents.get(camera_id)
        if is_fault and active_start is None:
            self._active_incidents[camera_id] = bucket_ts
            self._repo.upsert_incident(
                IncidentRecord(
                    incident_key=f"{camera_id}:{bucket_ts}",
                    camera_id=camera_id,
                    started_at_utc=bucket_ts,
                    ended_at_utc=None,
                    failed_stage=0 if state in {"off", "missed"} else 3,
                    diagnosed=True,
                )
            )
        elif not is_fault and active_start is not None:
            self._active_incidents.pop(camera_id, None)
            self._repo.upsert_incident(
                IncidentRecord(
                    incident_key=f"{camera_id}:{active_start}",
                    camera_id=camera_id,
                    started_at_utc=active_start,
                    ended_at_utc=bucket_ts,
                )
            )
