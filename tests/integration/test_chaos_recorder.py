"""Chaos & end-to-end integration tests for Batch 2 Streaming, Supervision, IPC, and Alerts."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import (
    CameraSessionOutcome,
    MediaCodec,
    MediaFrameType,
    ProcessState,
    StreamProfile,
    WebhookKind,
    WorkerState,
)
from app.domain.models import (
    AlertMessage,
    CameraRecord,
    MediaFrame,
    ProcessSpec,
    WebhookTarget,
)
from app.services.kp2p.stream_worker import CameraStreamWorker
from app.services.process_supervisor import ProcessSupervisor
from app.services.recorder_ipc import RecorderIpcServer, send_recorder_ipc_command
from app.services.webhook_notifier import WebhookNotifier


class _ChaosClock:
    def __init__(self, epoch_sec: int, mono: float = 500.0) -> None:
        self.epoch_sec = epoch_sec
        self.mono = mono

    def now_epoch_sec(self) -> int:
        return self.epoch_sec

    def monotonic(self) -> float:
        return self.mono


class _ChaosHttp:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:  # pragma: no cover
        return 200, "OK"

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        self.sent.append(body or {})
        return 200, "ok"


class _ChaosProc:
    def __init__(self, name: str, pid: int, log: list[str]) -> None:
        self._name = name
        self._pid = pid
        self._log = log
        self._rc: int | None = None

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def returncode(self) -> int | None:
        return self._rc

    def send_sigterm(self) -> None:
        self._log.append(f"stop:{self._name}")
        self._rc = 0

    def send_sigkill(self) -> None:  # pragma: no cover
        self._rc = -9

    async def wait(self, timeout_sec: float) -> int | None:
        return self._rc


class _ChaosLauncher:
    def __init__(self, log: list[str]) -> None:
        self._log = log
        self._pid = 2000
        self.procs: dict[str, list[_ChaosProc]] = {}

    async def spawn(self, spec: ProcessSpec) -> _ChaosProc:
        self._pid += 1
        self._log.append(f"start:{spec.name}")
        p = _ChaosProc(spec.name, self._pid, self._log)
        self.procs.setdefault(spec.name, []).append(p)
        return p


@pytest.mark.integration
async def test_chaos_mediamtx_crash_backpressure_ipc_and_graceful_drain(tmp_path: Path) -> None:
    """Simulates MediaMTX kill, 200-frame USB stall flood, UDS IPC pause, and SIGTERM drain."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)

    now_epoch = int(datetime(2026, 12, 5, 14, 0, 0, tzinfo=UTC).timestamp())
    clock = _ChaosClock(epoch_sec=now_epoch, mono=500.0)
    cam = CameraRecord("1", "50ft Road", "6233744713", 0, "admin", "v1:pw", auto_revert_min=15)
    cam_repo.upsert(cam)
    worker = CameraStreamWorker(cam, cam_repo, ev_repo, clock=clock)

    # 1. USB stall backpressure flood: 200 frames pushed without consumer draining
    for idx in range(200):
        ftype = MediaFrameType.VIDEO_IDR if idx % 30 == 0 else MediaFrameType.VIDEO_P
        worker.record_media_frame(
            MediaFrame(
                codec=MediaCodec.H265,
                frame_type=ftype,
                channel=0,
                pts_ms=now_epoch * 1000 + idx * 66,
                frame_len=256,
                fps_or_rate=15,
                width_or_bits=800,
                height_or_channels=448,
                payload=b"\x02" * 256,
            )
        )
    assert worker.frame_queue.size <= AppConstants.MAX_QUEUE_FRAMES
    assert worker.telemetry().dropped_frames > 0
    first_out = worker.frame_queue.pop()
    assert first_out is not None and first_out.is_keyframe is True

    # 2. Live UDS IPC control commands from simulated nvr-web
    sock = tmp_path / "recorder.sock"

    async def _handle_pause(params: dict[str, object]) -> dict[str, object]:
        mins = int(str(params.get("minutes", AppConstants.PAUSE_APP_DEFAULT_MIN)))
        until = worker.pause_for_app(mins)
        return {"paused_until_utc": until}

    async def _handle_switch(params: dict[str, object]) -> dict[str, object]:
        profile = StreamProfile(int(str(params.get("stream", 1))))
        worker.request_stream_switch(profile)
        return {"active_stream": worker.telemetry().active_stream}

    ipc = RecorderIpcServer(sock, {"pause_15m": _handle_pause, "switch_stream": _handle_switch})
    await ipc.start()
    try:
        sw_res = await send_recorder_ipc_command(sock, "switch_stream", {"stream": 0})
        assert sw_res == {"ok": True, "data": {"active_stream": 0}}
        p_res = await send_recorder_ipc_command(sock, "pause_15m", {"minutes": 15})
        assert p_res["ok"] is True
        persisted = cam_repo.get_by_id("1")
        assert persisted is not None and persisted.paused_until_utc == "2026-12-05T14:15:00Z"
    finally:
        await ipc.stop()

    # 3. MediaMTX mid-stream crash -> supervisor restarts + WebhookNotifier delivers alert
    log: list[str] = []
    launcher = _ChaosLauncher(log)
    supervisor = ProcessSupervisor(
        [
            ProcessSpec("mediamtx", ("mediamtx",), drain_order=10, critical=True),
            ProcessSpec("nvr-recorder", ("recorder",), drain_order=20, critical=True),
        ],
        launcher=launcher,
        clock=clock,
        orphan_reaper=lambda: 1,
    )
    await supervisor.start_all()
    launcher.procs["mediamtx"][0]._rc = 139  # Simulated SIGSEGV crash
    assert await supervisor.check_and_restart_crashed() == []
    assert supervisor.states()["mediamtx"] == ProcessState.FAILED

    http_stub = _ChaosHttp()
    notifier = WebhookNotifier(http_client=http_stub, clock=clock)
    alert_res = await notifier.notify(
        WebhookTarget(WebhookKind.GENERIC_JSON, "https://alerts.local/hook"),
        AlertMessage("mediamtx_crash", "MediaMTX Crashed", "Restarting media core"),
    )
    assert alert_res.sent is True and len(http_stub.sent) == 1

    clock.mono += 2.0
    assert await supervisor.check_and_restart_crashed() == ["mediamtx"]
    assert supervisor.states()["mediamtx"] == ProcessState.RUNNING

    # Worker handles reconnect cleanly after MediaMTX comes back
    worker.resume_from_pause()
    assert worker.handle_session_outcome(CameraSessionOutcome.STREAMING_COMPLETED) == 0.0
    assert worker.telemetry().state == WorkerState.IDLE

    # 4. Graceful SIGTERM drain stops recorder BEFORE mediamtx and reaps orphan FFmpeg
    log.clear()
    drain = await supervisor.drain_and_stop()
    assert drain.stopped_names == ("nvr-recorder", "mediamtx")
    assert drain.orphan_reaped_count == 1
    assert log == ["stop:nvr-recorder", "stop:mediamtx"]
