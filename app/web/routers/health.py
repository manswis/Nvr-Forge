"""System health router exposing USB storage, recorder heartbeat, and camera counts.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter

from app.config import AppConstants
from app.domain.errors import MediaServerError
from app.schemas.system import SystemHealthResponse
from app.web.dependencies import AdminDep, ContainerDep

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=SystemHealthResponse)
async def get_health(container: ContainerDep) -> SystemHealthResponse:
    """Return non-sensitive system health including USB mount status and recorder workers."""
    storage = container.usb_guard.check_health()
    cameras = container.camera_service.list_cameras()
    enabled_count = sum(1 for c in cameras if c.enabled)

    recorder_connected = False
    workers: dict[str, object] = {}
    if container.ipc_client is not None:
        try:
            reply = await container.ipc_client.call("health")
            data = reply.get("data")
            if reply.get("ok") and isinstance(data, dict):
                recorder_connected = True
                raw_workers = data.get("workers")
                if isinstance(raw_workers, dict):
                    workers = dict(raw_workers)
        except (OSError, TimeoutError):
            recorder_connected = False

    overall: Literal["ok", "degraded"] = "ok" if storage.healthy else "degraded"
    return SystemHealthResponse(
        status=overall,
        version=AppConstants.APP_VERSION,
        storage_healthy=storage.healthy,
        storage_reason=storage.reason.value,
        storage_fs_type=storage.fs_type,
        storage_free_bytes=storage.free_bytes,
        recorder_connected=recorder_connected,
        camera_count=len(cameras),
        enabled_camera_count=enabled_count,
        workers=workers,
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
