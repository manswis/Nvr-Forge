"""Per-camera ingest worker state machine, backoff policy, 4G guardrails, and drift checks.

Architectural Layer: Application Service / Ingest Control.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.config import AppConstants
from app.domain.enums import (
    CameraEventType,
    CameraSessionOutcome,
    NetworkScope,
    StreamProfile,
    WorkerState,
)
from app.domain.errors import ValidationError
from app.domain.interfaces import CameraRepository, Clock, EventRepository
from app.domain.models import CameraRecord, MediaFrame, WorkerTelemetry
from app.services.kp2p.frame_queue import BoundedIdrFrameQueue
from app.services.retention_reaper import SystemClock

_MAX_JITTER_ABS_RATIO = 0.25
_MS_PER_SEC = 1000


def compute_backoff_sec(attempt: int, jitter_ratio: float = 0.0) -> float:
    """Compute bounded exponential backoff from ``BACKOFF_STEPS_SEC`` with optional jitter."""
    if attempt < 0:
        raise ValidationError(f"attempt must be non-negative, got {attempt}")
    if not (-_MAX_JITTER_ABS_RATIO <= jitter_ratio <= _MAX_JITTER_ABS_RATIO):
        raise ValidationError(
            f"jitter_ratio must be within +/-{_MAX_JITTER_ABS_RATIO}, got {jitter_ratio}"
        )
    steps = AppConstants.BACKOFF_STEPS_SEC
    base = float(steps[min(attempt, len(steps) - 1)])
    return round(base * (1.0 + jitter_ratio), 3)


def compute_startup_jitter_sec(camera_index: int, total_cameras: int) -> float:
    """Spread camera startups linearly across ``STARTUP_JITTER_MIN_SEC..MAX_SEC``."""
    if camera_index < 0 or total_cameras <= 0:
        raise ValidationError("camera_index must be >= 0 and total_cameras must be >= 1")
    lo = AppConstants.STARTUP_JITTER_MIN_SEC
    hi = AppConstants.STARTUP_JITTER_MAX_SEC
    if total_cameras == 1:
        return lo
    clamped_idx = min(camera_index, total_cameras - 1)
    fraction = clamped_idx / float(total_cameras - 1)
    return round(lo + (hi - lo) * fraction, 3)


def detect_pts_drift_ms(frame_pts_ms: int, wall_epoch_ms: int) -> int | None:
    """Return absolute drift in milliseconds when exceeding ``PTS_DRIFT_WARN_MS``."""
    drift = abs(frame_pts_ms - wall_epoch_ms)
    if drift > AppConstants.PTS_DRIFT_WARN_MS:
        return drift
    return None


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 string."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_iso_epoch(raw_iso: str) -> int | None:
    """Parse canonical UTC ISO-8601 timestamp into epoch seconds or None on malformed input."""
    try:
        dt = datetime.strptime(raw_iso.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return int(dt.timestamp())


class CameraStreamWorker:
    """Manages lifecycle state, 4G safeguards, pause timers, and telemetry for one camera."""

    def __init__(
        self,
        camera: CameraRecord,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        clock: Clock | None = None,
        frame_queue: BoundedIdrFrameQueue | None = None,
    ) -> None:
        self._camera = camera
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._clock = clock or SystemClock()
        self._queue = frame_queue or BoundedIdrFrameQueue()
        self._state = WorkerState.IDLE
        self._active_stream = int(camera.default_stream)
        self._bytes_rx = 0
        self._reconnect_attempts = 0
        self._pts_drift_warnings = 0
        self._last_error: str | None = None
        self._hd_revert_deadline_mono: float | None = None
        self._pause_deadline_mono: float | None = None
        self._persisted_paused_until_utc: str | None = camera.paused_until_utc
        self._live_lease_until_mono: float = 0.0
        self._recording_started_mono: float | None = None
        self._last_segment_write_mono: float | None = None
        self._mediamtx_recording: bool = False

    @property
    def camera(self) -> CameraRecord:
        """Return associated CameraRecord."""
        return self._camera

    def update_camera(self, camera: CameraRecord) -> None:
        """Hot-refresh immutable CameraRecord fields while preserving live worker telemetry."""
        self._camera = camera

    @property
    def live_lease_until_mono(self) -> float:
        """Return monotonic deadline keeping an on-demand viewer stream alive."""
        return self._live_lease_until_mono

    def grant_live_lease(
        self,
        duration_sec: float = AppConstants.LIVE_ON_DEMAND_INITIAL_LEASE_SEC,
    ) -> float:
        """Extend monotonic on-demand live lease monotonically and return new deadline."""
        target = self._clock.monotonic() + max(0.0, duration_sec)
        self._live_lease_until_mono = max(self._live_lease_until_mono, target)
        return self._live_lease_until_mono

    def clamp_live_lease(
        self,
        grace_sec: float = AppConstants.LIVE_ON_DEMAND_GRACE_SEC,
    ) -> float:
        """Clamp active on-demand live lease to at most ``now + grace_sec`` on teardown."""
        ceiling = self._clock.monotonic() + max(0.0, grace_sec)
        self._live_lease_until_mono = min(self._live_lease_until_mono, ceiling)
        return self._live_lease_until_mono

    def has_active_live_lease(self) -> bool:
        """Return True while an active viewer lease keeps this camera awake."""
        return self._clock.monotonic() < self._live_lease_until_mono

    def set_connecting(self) -> None:
        """Mark worker as CONNECTING while establishing a new KP2P/SRT stream."""
        self._state = WorkerState.CONNECTING

    def mark_idle(self) -> None:
        """Transition worker to sleeping IDLE (on-demand or outside recording schedule)."""
        self._state = WorkerState.IDLE
        self._recording_started_mono = None
        self._mediamtx_recording = False

    def mark_recording_enabled(self, enabled: bool) -> None:
        """Record observed MediaMTX path ``record: yes/no`` state for truthful REC reporting."""
        if enabled:
            if self._recording_started_mono is None:
                self._recording_started_mono = self._clock.monotonic()
            self._mediamtx_recording = True
        else:
            self._recording_started_mono = None
            self._mediamtx_recording = False

    def mark_segment_written(self) -> None:
        """Record monotonic timestamp of a freshly indexed fMP4 segment write."""
        self._last_segment_write_mono = self._clock.monotonic()

    @property
    def frame_queue(self) -> BoundedIdrFrameQueue:
        """Return bounded IDR-drop frame queue for this camera."""
        return self._queue

    @property
    def is_wan_4g(self) -> bool:
        """Return True when camera operates on metered 4G cellular transport."""
        return self._camera.network_scope == NetworkScope.WAN_4G.value

    def is_paused(self) -> bool:
        """Return True when monotonic or persisted ``Pause 15m (App)`` window is active."""
        now_mono = self._clock.monotonic()
        if self._pause_deadline_mono is not None:
            if now_mono < self._pause_deadline_mono:
                return True
            self._pause_deadline_mono = None
            self._persisted_paused_until_utc = None
            return False

        if self._persisted_paused_until_utc is not None:
            until_epoch = _parse_utc_iso_epoch(self._persisted_paused_until_utc)
            if until_epoch is not None and self._clock.now_epoch_sec() < until_epoch:
                return True
            self._persisted_paused_until_utc = None
        return False

    def pause_for_app(self, minutes: int = AppConstants.PAUSE_APP_DEFAULT_MIN) -> str:
        """Yield camera relay slot to the mobile app and persist ``paused_until_utc``."""
        if minutes <= 0:
            raise ValidationError(f"Pause duration minutes must be positive, got {minutes}")
        now_epoch = self._clock.now_epoch_sec()
        duration_sec = minutes * AppConstants.SECONDS_PER_MINUTE
        until_dt = datetime.fromtimestamp(now_epoch, tz=UTC) + timedelta(seconds=duration_sec)
        until_iso = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        self._pause_deadline_mono = self._clock.monotonic() + float(duration_sec)
        self._persisted_paused_until_utc = until_iso
        self._state = WorkerState.PAUSED_FOR_APP
        self._queue.clear()
        self._camera_repo.update_runtime_state(
            self._camera.id,
            paused_until_utc=until_iso,
            last_error_code=None,
        )
        self._event_repo.append_event(
            ts_utc=_utc_iso(now_epoch),
            camera_id=self._camera.id,
            event_type=CameraEventType.PAUSED_FOR_APP.value,
            detail=f"Paused for {minutes}m until {until_iso}",
        )
        return until_iso

    def resume_from_pause(self) -> None:
        """Clear active app-yield pause and return worker to IDLE."""
        self._pause_deadline_mono = None
        self._persisted_paused_until_utc = None
        if self._state == WorkerState.PAUSED_FOR_APP:
            self._state = WorkerState.IDLE
        self._camera_repo.update_runtime_state(
            self._camera.id,
            paused_until_utc=None,
            last_error_code=self._last_error,
        )

    def request_stream_switch(self, profile: StreamProfile) -> None:
        """Switch target stream profile, arming HD auto-revert strictly for 4G cameras."""
        self._active_stream = int(profile)
        if (
            self.is_wan_4g
            and profile == StreamProfile.MAIN_HD
            and self._camera.auto_revert_min > 0
        ):
            revert_sec = float(self._camera.auto_revert_min * AppConstants.SECONDS_PER_MINUTE)
            self._hd_revert_deadline_mono = self._clock.monotonic() + revert_sec
        else:
            self._hd_revert_deadline_mono = None

    def check_hd_auto_revert(self) -> bool:
        """Revert a 4G camera from HD back to Sub SD once ``auto_revert_min`` elapses."""
        if (
            self._hd_revert_deadline_mono is not None
            and self._clock.monotonic() >= self._hd_revert_deadline_mono
        ):
            self._active_stream = int(StreamProfile.SUB_SD)
            self._hd_revert_deadline_mono = None
            return True
        return False

    def is_monthly_cap_exceeded(self) -> bool:
        """Enforce monthly 4G GB circuit breaker strictly on ``wan_4g`` cameras."""
        if not self.is_wan_4g:
            return False
        cap_gb = self._camera.monthly_cap_gb
        if cap_gb is None or cap_gb <= 0.0:
            return False
        now_dt = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)
        month_start = now_dt.strftime("%Y-%m-01")
        used_bytes = self._event_repo.sum_bandwidth_since(self._camera.id, month_start)
        cap_bytes = int(cap_gb * AppConstants.BYTES_PER_GB)
        if used_bytes >= cap_bytes:
            self._state = WorkerState.CAP_REACHED
            self._last_error = "monthly_4g_cap_reached"
            return True
        return False

    def record_media_frame(self, frame: MediaFrame) -> int | None:
        """Buffer an incoming media frame, track RX bytes, and detect PTS-vs-wallclock drift."""
        self._state = WorkerState.STREAMING
        self._queue.push(frame)
        self._bytes_rx += len(frame.payload)
        wall_ms = self._clock.now_epoch_sec() * _MS_PER_SEC
        drift = detect_pts_drift_ms(frame.pts_ms, wall_ms)
        if drift is not None:
            self._pts_drift_warnings += 1
            self._event_repo.append_event(
                ts_utc=_utc_iso(self._clock.now_epoch_sec()),
                camera_id=self._camera.id,
                event_type=CameraEventType.PTS_DRIFT.value,
                detail=f"Camera PTS drift {drift}ms exceeds {AppConstants.PTS_DRIFT_WARN_MS}ms",
            )
        return drift

    def record_transport_bytes(self, byte_count: int) -> None:
        """Record live MPEG-TS transport bytes and mark worker actively STREAMING."""
        if byte_count <= 0:
            return
        self._state = WorkerState.STREAMING
        self._bytes_rx += byte_count
        self._reconnect_attempts = 0
        self._last_error = None

    def handle_session_outcome(
        self,
        outcome: CameraSessionOutcome,
        detail: str = "",
        jitter_ratio: float = 0.0,
    ) -> float | None:
        """Transition worker state after a session outcome and return next retry delay or None."""
        ts = _utc_iso(self._clock.now_epoch_sec())
        if outcome == CameraSessionOutcome.STREAMING_COMPLETED:
            self._reconnect_attempts = 0
            self._last_error = None
            self._state = WorkerState.IDLE
            self._camera_repo.update_runtime_state(
                self._camera.id,
                last_seen_at=ts,
                paused_until_utc=self._persisted_paused_until_utc,
                last_error_code=None,
            )
            return 0.0

        if outcome == CameraSessionOutcome.AUTH_FAILED:
            self._state = WorkerState.AUTH_LOCKED
            self._last_error = detail or outcome.value
            self._camera_repo.update_runtime_state(
                self._camera.id,
                paused_until_utc=self._persisted_paused_until_utc,
                last_error_code=outcome.value,
            )
            self._event_repo.append_event(
                ts_utc=ts,
                camera_id=self._camera.id,
                event_type=CameraEventType.AUTH_FAILED.value,
                detail=detail or "Camera authentication rejected; retries halted",
            )
            return None

        if outcome in (CameraSessionOutcome.SLOT_BUSY, CameraSessionOutcome.PLACEHOLDER_BUSY):
            self._state = WorkerState.SLOT_BUSY
            self._last_error = detail or outcome.value
            self._camera_repo.update_runtime_state(
                self._camera.id,
                paused_until_utc=self._persisted_paused_until_utc,
                last_error_code=outcome.value,
            )
            self._event_repo.append_event(
                ts_utc=ts,
                camera_id=self._camera.id,
                event_type=CameraEventType.SLOT_BUSY.value,
                detail=detail or outcome.value,
            )
            return AppConstants.BUSY_RETRY_WAIT_SEC

        # CAMERA_OFFLINE / STREAM_STALLED / PROTOCOL_ERROR -> exponential backoff
        delay = compute_backoff_sec(self._reconnect_attempts, jitter_ratio=jitter_ratio)
        self._reconnect_attempts += 1
        self._state = WorkerState.OFFLINE_BACKOFF
        self._last_error = detail or outcome.value
        self._camera_repo.update_runtime_state(
            self._camera.id,
            paused_until_utc=self._persisted_paused_until_utc,
            last_error_code=outcome.value,
        )
        self._event_repo.append_event(
            ts_utc=ts,
            camera_id=self._camera.id,
            event_type=CameraEventType.OFFLINE_ECODE.value,
            detail=detail or outcome.value,
        )
        return delay

    def evaluate_rtsp_path_health(
        self,
        mediamtx_paths_payload: dict[str, object],
        *,
        allow_idle: bool = False,
    ) -> bool:
        """Inspect MediaMTX ``/v3/paths/list`` JSON for native RTSP pull path readiness."""
        expected_name = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{self._camera.id}"
        fallback_state = WorkerState.IDLE if allow_idle else WorkerState.OFFLINE_BACKOFF
        items = mediamtx_paths_payload.get("items")
        if not isinstance(items, list):
            self._state = fallback_state
            return False
        for item in items:
            if isinstance(item, dict) and item.get("name") == expected_name:
                is_ready = bool(item.get("ready"))
                self._state = WorkerState.STREAMING if is_ready else fallback_state
                return is_ready
        self._state = fallback_state
        return False

    def stop(self) -> None:
        """Transition worker to STOPPED and flush buffered frames."""
        self._state = WorkerState.STOPPED
        self._recording_started_mono = None
        self._mediamtx_recording = False
        self._queue.clear()

    def telemetry(self) -> WorkerTelemetry:
        """Return immutable telemetry snapshot for health & SSE reporting."""
        return WorkerTelemetry(
            camera_id=self._camera.id,
            state=self._state,
            active_stream=self._active_stream,
            dropped_frames=self._queue.dropped_frames,
            bytes_rx=self._bytes_rx,
            reconnect_attempts=self._reconnect_attempts,
            pts_drift_warnings=self._pts_drift_warnings,
            last_error=self._last_error,
            recording_started_mono=self._recording_started_mono,
            last_segment_write_mono=self._last_segment_write_mono,
            mediamtx_recording=self._mediamtx_recording,
        )
