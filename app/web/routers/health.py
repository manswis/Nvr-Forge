"""System health router exposing USB storage, recorder heartbeat, and camera counts.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter

from app.config import AppConstants
from app.schemas.system import SystemHealthResponse
from app.web.dependencies import ContainerDep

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
