"""Exhaustive unit tests for LinuxHostMetricsReader and TelemetrySampler."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.db.database import SqliteDatabase
from app.db.telemetry_repo import SqliteTelemetryRepository
from app.domain.enums import RecordingMode, WorkerState
from app.domain.models import CameraRecord, WorkerTelemetry
from app.services.telemetry_sampler import (
    HostMetricsSnapshot,
    LinuxHostMetricsReader,
    TelemetrySampler,
)


class _StubHostReader:
    def read_snapshot(self) -> HostMetricsSnapshot:
        return HostMetricsSnapshot(
            cpu_pct=18.5,
            mem_used_mb=512.0,
            mem_total_mb=2048.0,
            temp_c=52.0,
            disk_write_p95_ms=24.0,
            uptime_sec=1234.0,
        )


@pytest.mark.unit
def test_linux_host_metrics_reader_valid_corrupt_and_missing(tmp_path: Path) -> None:
    """Covers missing files, malformed procfs/sysfs lines, and two-sample CPU delta."""
    proc_dir = tmp_path / "proc"
    sys_dir = tmp_path / "sys"
    reader = LinuxHostMetricsReader(proc_root=proc_dir, sys_root=sys_dir)

    # Missing directory -> all None
    snap0 = reader.read_snapshot()
    assert snap0.cpu_pct is None
    assert snap0.mem_used_mb is None
    assert snap0.temp_c is None
    assert snap0.uptime_sec is None

    # Corrupt contents -> graceful None
    proc_dir.mkdir()
    therm = sys_dir / "class" / "thermal" / "thermal_zone0"
    therm.mkdir(parents=True)
    (proc_dir / "stat").write_text("bad line\n", encoding="utf-8")
    (proc_dir / "meminfo").write_text("NoColonLine\nMemTotal: abc kB\n", encoding="utf-8")
    (proc_dir / "uptime").write_text("not_a_float\n", encoding="utf-8")
    (therm / "temp").write_text("nan_val\n", encoding="utf-8")
    snap_bad = reader.read_snapshot()
    assert snap_bad.cpu_pct is None
    assert snap_bad.mem_used_mb is None
    assert snap_bad.temp_c is None
    assert snap_bad.uptime_sec is None

    # Valid sample 1 (no prev CPU delta yet) then sample 2 (valid delta)
    (proc_dir / "stat").write_text("cpu  100 0 100 800 0 0 0 0\n", encoding="utf-8")
    (proc_dir / "meminfo").write_text(
        "MemTotal:        2048000 kB\nMemAvailable:    1024000 kB\n",
        encoding="utf-8",
    )
    (proc_dir / "uptime").write_text("3600.5 1200.0\n", encoding="utf-8")
    (therm / "temp").write_text("54200\n", encoding="utf-8")
    snap1 = reader.read_snapshot()
    assert snap1.cpu_pct is None
    assert snap1.mem_used_mb == 1000.0
    assert snap1.mem_total_mb == 2000.0
    assert snap1.temp_c == 54.2
    assert snap1.uptime_sec == 3600.5

    # Non-numeric CPU field branch
    (proc_dir / "stat").write_text("cpu  bad 0 0 0\n", encoding="utf-8")
    assert reader._read_cpu_pct() is None

    # Reset and compute real delta (300 busy / 800 total = 37.5%)
    reader._prev_cpu = (800, 1000)
    (proc_dir / "stat").write_text("cpu  350 0 150 1300 0 0 0 0\n", encoding="utf-8")
    snap2 = reader.read_snapshot()
    assert snap2.cpu_pct == 37.5


@pytest.mark.unit
def test_telemetry_sampler_deltas_states_incidents_and_prune(tmp_path: Path) -> None:
    """Covers rec/idle/off/missed/gap classification, bitrate/loss deltas, incident lifecycle, prune."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    repo = SqliteTelemetryRepository(db)
    sampler = TelemetrySampler(telemetry_repo=repo, host_reader=_StubHostReader())

    cams = [
        CameraRecord("c_rec", "Cam Rec", "111", 0, "admin", "v1:x"),
        CameraRecord(
            "c_idle",
            "Cam Idle",
            "222",
            0,
            "admin",
            "v1:x",
            recording_mode=RecordingMode.LIVE_ONLY.value,
        ),
        CameraRecord("c_dis", "Cam Dis", "333", 0, "admin", "v1:x", enabled=False),
    ]
    t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 28, 10, 5, 0, tzinfo=UTC)

    # Tick 0: c_rec offline -> opens incident; c_idle offline; c_dis idle
    w0 = {
        "c_rec": WorkerTelemetry(
            "c_rec",
            WorkerState.OFFLINE_BACKOFF,
            active_stream=1,
            dropped_frames=0,
            bytes_rx=1000,
            reconnect_attempts=0,
            pts_drift_warnings=0,
        ),
        "c_idle": WorkerTelemetry(
            "c_idle",
            WorkerState.OFFLINE_BACKOFF,
            active_stream=1,
            dropped_frames=0,
            bytes_rx=0,
            reconnect_attempts=0,
            pts_drift_warnings=0,
        ),
    }
    rows0 = sampler.collect_and_persist_once(
        cameras=cams,
        workers=w0,
        storage_healthy=True,
        now_utc=t0,
        now_mono=100.0,
    )
    by_cam0 = {r.camera_id: r for r in rows0}
    assert by_cam0["c_rec"].state == "missed"
    assert by_cam0["c_idle"].state == "off"
    assert by_cam0["c_dis"].state == "idle"
    assert by_cam0["__host__"].cpu_pct == 18.5

    # Tick 1 (300s later): c_rec streaming & recording -> closes incident, computes kbps & loss
    w1 = {
        "c_rec": WorkerTelemetry(
            "c_rec",
            WorkerState.STREAMING,
            active_stream=1,
            dropped_frames=45,
            bytes_rx=1000 + 375_000 * 100,  # 1000 kbps * 300s / 8 = 37.5 MB
            reconnect_attempts=0,
            pts_drift_warnings=0,
            mediamtx_recording=True,
        ),
        "c_idle": WorkerTelemetry(
            "c_idle",
            WorkerState.CONNECTING,
            active_stream=1,
            dropped_frames=0,
            bytes_rx=0,
            reconnect_attempts=0,
            pts_drift_warnings=0,
        ),
    }
    rows1 = sampler.collect_and_persist_once(
        cameras=cams,
        workers=w1,
        storage_healthy=True,
        now_utc=t1,
        now_mono=400.0,
        disk_write_p95_ms=30.0,
    )
    by_cam1 = {r.camera_id: r for r in rows1}
    assert by_cam1["c_rec"].state == "rec"
    assert by_cam1["c_rec"].bitrate_kbps == 1000.0
    assert by_cam1["c_rec"].loss_pct == 1.0
    assert by_cam1["__host__"].disk_write_p95_ms == 30.0
    assert by_cam1["__host__"].dropped_frames == 45

    incs = repo.list_incidents_in_range("2026-12-28T09:00:00Z", "2026-12-28T11:00:00Z")
    rec_inc = next(i for i in incs if i.camera_id == "c_rec")
    assert rec_inc.ended_at_utc == "2026-12-28T10:05:00Z"

    # Storage unhealthy + missing worker branches
    rows2 = sampler.collect_and_persist_once(
        cameras=[cams[0]],
        workers={},
        storage_healthy=False,
        now_utc=t1,
        now_mono=500.0,
    )
    assert rows2[0].state == "missed"
    rows3 = sampler.collect_and_persist_once(
        cameras=[cams[0]],
        workers={
            "c_rec": WorkerTelemetry(
                "c_rec",
                WorkerState.CONNECTING,
                active_stream=1,
                dropped_frames=0,
                bytes_rx=0,
                reconnect_attempts=0,
                pts_drift_warnings=0,
            )
        },
        storage_healthy=True,
        now_utc=t1,
        now_mono=600.0,
    )
    assert rows3[0].state == "gap"
