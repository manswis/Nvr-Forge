"""System health router exposing USB storage, recorder heartbeat, and camera states.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter

from app.config import AppConstants
from app.domain.enums import WorkerState
from app.domain.errors import MediaServerError
from app.domain.models import WorkerTelemetry
from app.domain.schedule import compute_effective_state
from app.schemas.system import CameraEffectiveStateResponse, SystemHealthResponse
from app.web.dependencies import AdminDep, ContainerDep

router = APIRouter(prefix="/api", tags=["health"])


def _parse_optional_float(value: object) -> float | None:
    """Parse an optional numeric float value while rejecting booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _parse_int(value: object, default: int = 0) -> int:
    """Parse an integer counter while rejecting booleans and invalid payloads."""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _worker_telemetry_from_health(
    camera_id: str,
    raw_workers: dict[str, object],
) -> WorkerTelemetry | None:
    """Project one worker status dictionary from recorder IPC into ``WorkerTelemetry``."""
    entry = raw_workers.get(camera_id)
    if not isinstance(entry, dict):
        return None
    try:
        state = WorkerState(str(entry.get("state", "")))
    except ValueError:
        return None
    raw_err = entry.get("last_error")
    return WorkerTelemetry(
        camera_id=camera_id,
        state=state,
        active_stream=_parse_int(entry.get("active_stream"), default=1),
        dropped_frames=_parse_int(entry.get("dropped_frames")),
        bytes_rx=_parse_int(entry.get("bytes_rx")),
        reconnect_attempts=_parse_int(entry.get("reconnect_attempts")),
        pts_drift_warnings=_parse_int(entry.get("pts_drift_warnings")),
        last_error=str(raw_err) if raw_err is not None else None,
        recording_started_mono=_parse_optional_float(entry.get("recording_started_mono")),
        last_segment_write_mono=_parse_optional_float(entry.get("last_segment_write_mono")),
        mediamtx_recording=bool(entry.get("mediamtx_recording", False)),
    )


@router.get("/health", response_model=SystemHealthResponse)
async def get_health(container: ContainerDep) -> SystemHealthResponse:
    """Return non-sensitive system health including USB status and effective camera states."""
    storage = container.usb_guard.check_health()
    cameras = container.camera_service.list_cameras()
    enabled_count = sum(1 for c in cameras if c.enabled)

    recorder_connected = False
    workers: dict[str, object] = {}
    now_mono = time.monotonic()
    if container.ipc_client is not None:
        try:
            reply = await container.ipc_client.call("health")
            data = reply.get("data")
            if reply.get("ok") and isinstance(data, dict):
                recorder_connected = True
                raw_workers = data.get("workers")
                if isinstance(raw_workers, dict):
                    workers = dict(raw_workers)
                ipc_mono = _parse_optional_float(data.get("now_mono"))
                if ipc_mono is not None:
                    now_mono = ipc_mono
        except (OSError, TimeoutError):
            recorder_connected = False

    now_utc = datetime.now(tz=UTC)
    default_seg = container.settings_service.get_settings().segment_sec
    camera_states: dict[str, CameraEffectiveStateResponse] = {}
    degraded_cameras: dict[str, str] = {}
    for cam in cameras:
        eff = compute_effective_state(
            camera=cam,
            worker=_worker_telemetry_from_health(cam.id, workers),
            storage_healthy=storage.healthy,
            now_utc=now_utc,
            now_mono=now_mono,
            default_segment_sec=default_seg,
        )
        camera_states[cam.id] = CameraEffectiveStateResponse.from_domain(eff)
        if eff.degraded_reason is not None:
            degraded_cameras[cam.id] = eff.degraded_reason

    recordings_total_bytes, locked_clips_bytes = container.vod_service.storage_usage_summary()
    overall: Literal["ok", "degraded"] = (
        "ok" if (storage.healthy and not degraded_cameras) else "degraded"
    )
    return SystemHealthResponse(
        status=overall,
        version=AppConstants.APP_VERSION,
        storage_healthy=storage.healthy,
        storage_reason=storage.reason.value,
        storage_fs_type=storage.fs_type,
        storage_free_bytes=storage.free_bytes,
        storage_total_bytes=storage.total_bytes,
        recordings_total_bytes=recordings_total_bytes,
        locked_clips_bytes=locked_clips_bytes,
        recorder_connected=recorder_connected,
        camera_count=len(cameras),
        enabled_camera_count=enabled_count,
        workers=workers,
        camera_states=camera_states,
        degraded_cameras=degraded_cameras,
    )


@router.post("/system/reconcile")
async def trigger_reconcile(
    container: ContainerDep,
    _actor: AdminDep,
) -> dict[str, object]:
    """Trigger immediate storage reconciliation on ``nvr-recorder`` (admin-only)."""
    if container.ipc_client is None:
        raise MediaServerError("Recorder IPC bridge is not configured")
    try:
        reply = await container.ipc_client.call("reconcile_now")
    except (OSError, TimeoutError) as exc:
        raise MediaServerError(f"Recorder IPC unreachable for reconcile_now: {exc}") from exc
    if not reply.get("ok"):
        raise MediaServerError(str(reply.get("error", "Reconcile rejected by recorder")))
    data = reply.get("data")
    return dict(data) if isinstance(data, dict) else {}
