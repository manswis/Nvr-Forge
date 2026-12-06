"""Exhaustive stress unit tests for BoundedIdrFrameQueue and CameraStreamWorker."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import (
    CameraDriver,
    CameraSessionOutcome,
    MediaCodec,
    MediaFrameType,
    NetworkScope,
    StreamProfile,
    WorkerState,
)
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord, MediaFrame
from app.services.kp2p.frame_queue import BoundedIdrFrameQueue
from app.services.kp2p.stream_worker import (
    CameraStreamWorker,
    compute_backoff_sec,
    compute_startup_jitter_sec,
    detect_pts_drift_ms,
)


class _FakeClock:
    def __init__(self, epoch_sec: int, mono_sec: float = 100.0) -> None:
        self.epoch_sec = epoch_sec
        self.mono_sec = mono_sec

    def now_epoch_sec(self) -> int:
        return self.epoch_sec

    def monotonic(self) -> float:
        return self.mono_sec


def _frame(ftype: MediaFrameType, pts_ms: int, payload_len: int = 16) -> MediaFrame:
    codec = MediaCodec.AAC1 if ftype == MediaFrameType.AUDIO else MediaCodec.H265
    return MediaFrame(
        codec=codec,
        frame_type=ftype,
        channel=0,
        pts_ms=pts_ms,
        frame_len=payload_len,
        fps_or_rate=15,
        width_or_bits=800,
        height_or_channels=448,
        payload=b"\x01" * payload_len,
    )


@pytest.mark.unit
def test_bounded_idr_frame_queue_all_backpressure_branches() -> None:
    """Proves strict cap, IDR flush, mid-buffer IDR trim, non-IDR drop, and clear."""
    with pytest.raises(ValidationError):
        BoundedIdrFrameQueue(max_frames=0)

    q = BoundedIdrFrameQueue(max_frames=4)
    assert q.max_frames == 4
    assert q.pop() is None

    # Fill: [IDR(1), P(2), IDR(3), P(4)]
    assert q.push(_frame(MediaFrameType.VIDEO_IDR, 1)) == 0
    assert q.push(_frame(MediaFrameType.VIDEO_P, 2)) == 0
    assert q.push(_frame(MediaFrameType.VIDEO_IDR, 3)) == 0
    assert q.push(_frame(MediaFrameType.VIDEO_P, 4)) == 0
    assert q.size == 4

    # Push P(5) while full -> trims [IDR(1), P(2)], advances to IDR(3)
    assert q.push(_frame(MediaFrameType.VIDEO_P, 5)) == 2
    assert q.size == 3 and q.dropped_frames == 2
    assert q.push(_frame(MediaFrameType.AUDIO, 6)) == 0
    assert q.size == 4

    # Push P(7) while full with NO newer IDR after idx 0 -> drops incoming P(7)
    assert q.push(_frame(MediaFrameType.VIDEO_P, 7)) == 1
    assert q.size == 4 and q.dropped_frames == 3

    # Push fresh IDR(8) while full -> flushes all 4 stale frames and keeps fresh IDR(8)
    assert q.push(_frame(MediaFrameType.VIDEO_IDR, 8)) == 4
    assert q.size == 1 and q.dropped_frames == 7
    popped = q.pop()
    assert popped is not None and popped.pts_ms == 8

    assert q.push(_frame(MediaFrameType.VIDEO_IDR, 9)) == 0
    assert q.clear() == 1 and q.size == 0


@pytest.mark.unit
def test_backoff_startup_jitter_and_pts_drift_math() -> None:
    """Covers BACKOFF_STEPS_SEC clamping, jitter bounds, linear startup stagger, and PTS drift."""
    assert [compute_backoff_sec(i) for i in range(6)] == [8.0, 15.0, 30.0, 60.0, 60.0, 60.0]
    assert compute_backoff_sec(0, jitter_ratio=0.25) == 10.0
    assert compute_backoff_sec(0, jitter_ratio=-0.25) == 6.0
    with pytest.raises(ValidationError):
        compute_backoff_sec(-1)
    with pytest.raises(ValidationError):
        compute_backoff_sec(0, jitter_ratio=0.5)

    assert compute_startup_jitter_sec(0, 1) == AppConstants.STARTUP_JITTER_MIN_SEC
    assert compute_startup_jitter_sec(0, 3) == AppConstants.STARTUP_JITTER_MIN_SEC
    assert compute_startup_jitter_sec(2, 3) == AppConstants.STARTUP_JITTER_MAX_SEC
    assert compute_startup_jitter_sec(9, 3) == AppConstants.STARTUP_JITTER_MAX_SEC
    with pytest.raises(ValidationError):
        compute_startup_jitter_sec(-1, 2)
    with pytest.raises(ValidationError):
        compute_startup_jitter_sec(0, 0)

    assert detect_pts_drift_ms(10_000, 15_000) is None
    assert detect_pts_drift_ms(10_000, 15_001) == 5001


@pytest.mark.unit
def test_camera_stream_worker_4g_policies_pause_outcomes_and_rtsp(tmp_path: Path) -> None:
    """Stress-tests 4G vs LAN guardrails, pause persistence, HD revert, cap, drift, and outcomes."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)

    base_epoch = int(datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC).timestamp())
    clock = _FakeClock(epoch_sec=base_epoch, mono_sec=100.0)

    cam_4g = CameraRecord(
        id="1",
        name="50ft Road",
        device_id="6233744713",
        channel=0,
        username="admin",
        password_enc="v1:pw",
        default_stream=1,
        auto_revert_min=15,
        monthly_cap_gb=1.0,
        driver=CameraDriver.KP2P_CLOUD.value,
        network_scope=NetworkScope.WAN_4G.value,
    )
    cam_lan = CameraRecord(
        id="2",
        name="Driveway PoE",
        device_id="rtsp:0123456789abcdef",
        channel=0,
        username="admin",
        password_enc="v1:pw",
        default_stream=0,
        auto_revert_min=15,
        monthly_cap_gb=1.0,
        driver=CameraDriver.RTSP.value,
        network_scope=NetworkScope.LAN.value,
    )
    cam_repo.upsert(cam_4g)
    cam_repo.upsert(cam_lan)

    w_4g = CameraStreamWorker(cam_4g, cam_repo, ev_repo, clock=clock)
    w_lan = CameraStreamWorker(cam_lan, cam_repo, ev_repo, clock=clock)
    assert w_4g.camera == cam_4g
    assert w_4g.frame_queue.max_frames == AppConstants.MAX_QUEUE_FRAMES
    assert w_4g.is_wan_4g is True and w_lan.is_wan_4g is False
    assert w_lan.is_paused() is False

    # 1. Pause 15m (App): validation, monotonic expiry, resume, and restart persistence
    with pytest.raises(ValidationError):
        w_4g.pause_for_app(0)
    until_iso = w_4g.pause_for_app(15)
    assert until_iso == "2026-12-05T10:15:00Z"
    assert w_4g.is_paused() is True
    clock.mono_sec = 100.0 + 15 * 60 + 1.0
    assert w_4g.is_paused() is False

    w_4g.pause_for_app(5)
    w_4g.resume_from_pause()
    assert w_4g.telemetry().state == WorkerState.IDLE
    w_4g.resume_from_pause()  # Idempotent when already IDLE

    # Simulate container restart restoring persisted paused_until_utc (active, expired, malformed)
    restarted_active = CameraStreamWorker(
        CameraRecord(
            "1",
            "50ft",
            "6233744713",
            0,
            "admin",
            "v1:pw",
            paused_until_utc="2026-12-05T10:10:00Z",
        ),
        cam_repo,
        ev_repo,
        clock=clock,
    )
    assert restarted_active.is_paused() is True
    clock.epoch_sec = base_epoch + 700
    assert restarted_active.is_paused() is False

    restarted_bad = CameraStreamWorker(
        CameraRecord("1", "50ft", "6233744713", 0, "admin", "v1:pw", paused_until_utc="bad-date"),
        cam_repo,
        ev_repo,
        clock=clock,
    )
    assert restarted_bad.is_paused() is False

    # 2. HD Auto-Revert applies ONLY to wan_4g cameras
    w_4g.request_stream_switch(StreamProfile.MAIN_HD)
    assert w_4g.check_hd_auto_revert() is False
    clock.mono_sec += 15 * 60 + 1.0
    assert w_4g.check_hd_auto_revert() is True
    assert w_4g.telemetry().active_stream == int(StreamProfile.SUB_SD)
    w_4g.request_stream_switch(StreamProfile.SUB_SD)

    w_lan.request_stream_switch(StreamProfile.MAIN_HD)
    clock.mono_sec += 3600.0
    assert w_lan.check_hd_auto_revert() is False  # LAN stays HD permanently

    # 3. Monthly 4G GB Cap applies ONLY to wan_4g cameras with monthly_cap_gb > 0
    assert w_lan.is_monthly_cap_exceeded() is False
    w_uncapped = CameraStreamWorker(
        CameraRecord("3", "Uncapped", "6233744714", 0, "admin", "v1:pw", monthly_cap_gb=None),
        cam_repo,
        ev_repo,
        clock=clock,
    )
    assert w_uncapped.is_monthly_cap_exceeded() is False
    assert w_4g.is_monthly_cap_exceeded() is False
    ev_repo.add_bandwidth_usage("2026-12-05", "1", AppConstants.BYTES_PER_GB)
    assert w_4g.is_monthly_cap_exceeded() is True
    assert w_4g.telemetry().state == WorkerState.CAP_REACHED

    # 4. Media frame buffering + PTS drift detection
    assert w_4g.record_media_frame(_frame(MediaFrameType.VIDEO_IDR, clock.epoch_sec * 1000)) is None
    drift = w_4g.record_media_frame(
        _frame(MediaFrameType.VIDEO_P, (clock.epoch_sec + 12) * 1000, payload_len=32)
    )
    assert drift == 12_000
    assert w_4g.telemetry().pts_drift_warnings == 1
    assert w_4g.telemetry().bytes_rx == 48
    w_4g.record_transport_bytes(0)
    w_4g.record_transport_bytes(188)
    assert w_4g.telemetry().bytes_rx == 236
    assert w_4g.telemetry().state == WorkerState.STREAMING

    # 5. Session outcomes: offline backoff, slot busy, auth lockout (no retry), completed reset
    assert w_4g.handle_session_outcome(CameraSessionOutcome.CAMERA_OFFLINE, "ecode=-1003") == 8.0
    assert w_4g.handle_session_outcome(CameraSessionOutcome.STREAM_STALLED, "stall") == 15.0
    assert w_4g.handle_session_outcome(CameraSessionOutcome.SLOT_BUSY) == 8.0
    assert w_4g.handle_session_outcome(CameraSessionOutcome.STREAMING_COMPLETED) == 0.0
    assert w_4g.telemetry().reconnect_attempts == 0
    assert w_4g.handle_session_outcome(CameraSessionOutcome.AUTH_FAILED, "result=-20") is None
    assert w_4g.telemetry().state == WorkerState.AUTH_LOCKED

    # 6. RTSP pull path health inspection (continuous vs allow_idle on-demand)
    assert (
        w_lan.evaluate_rtsp_path_health(
            {"items": ["junk", {"name": "cam_2", "ready": True}]}
        )
        is True
    )
    assert w_lan.telemetry().state == WorkerState.STREAMING
    assert w_lan.evaluate_rtsp_path_health({"items": [{"name": "cam_2", "ready": False}]}) is False
    assert w_lan.evaluate_rtsp_path_health({"items": [{"name": "other", "ready": True}]}) is False
    assert w_lan.evaluate_rtsp_path_health({"items": "bad"}) is False
    assert w_lan.evaluate_rtsp_path_health({"items": []}, allow_idle=True) is False
    assert w_lan.telemetry().state == WorkerState.IDLE
    assert w_lan.evaluate_rtsp_path_health({}, allow_idle=True) is False
    assert w_lan.telemetry().state == WorkerState.IDLE

    # 7. Phase R3 worker helpers: live lease, observed-write tracking, update_camera, idle/waking
    w_4g.update_camera(w_4g.camera)
    assert w_4g.has_active_live_lease() is False
    deadline = w_4g.grant_live_lease(30.0)
    assert deadline == w_4g.live_lease_until_mono
    assert w_4g.has_active_live_lease() is True
    clamped = w_4g.clamp_live_lease(10.0)
    assert clamped < deadline
    w_4g.set_connecting()
    assert w_4g.telemetry().state == WorkerState.CONNECTING
    w_4g.mark_recording_enabled(True)
    started_at = w_4g.telemetry().recording_started_mono
    assert started_at is not None and w_4g.telemetry().mediamtx_recording is True
    w_4g.mark_recording_enabled(True)  # Keeps original recording_started_mono
    assert w_4g.telemetry().recording_started_mono == started_at
    w_4g.mark_segment_written()
    assert w_4g.telemetry().last_segment_write_mono is not None
    w_4g.mark_recording_enabled(False)
    assert w_4g.telemetry().recording_started_mono is None
    assert w_4g.telemetry().mediamtx_recording is False
    # Trailing flushed segment after recording disabled must NOT re-enable mediamtx_recording
    w_4g.mark_segment_written()
    assert w_4g.telemetry().recording_started_mono is None
    assert w_4g.telemetry().mediamtx_recording is False
    w_4g.mark_idle()
    assert w_4g.telemetry().state == WorkerState.IDLE

    w_4g.stop()
    assert w_4g.telemetry().state == WorkerState.STOPPED

    # Default SystemClock constructor path
    assert CameraStreamWorker(cam_lan, cam_repo, ev_repo).telemetry().camera_id == "2"
