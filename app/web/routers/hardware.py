"""Dedicated HTTP router for Rev 4 backend-enforced camera hardware settings & actions.

Architectural Layer: Interface / HTTP Router.
Maps HardwareStaleVersionError -> HTTP 409 (code="stale") and
HardwareBusyError -> HTTP 503 (code="busy" + Retry-After header) cleanly.
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Query, Request, Response

from app.domain.errors import MediaServerError
from app.schemas.hardware import (
    HardwareActionRequest,
    HardwareActionResponse,
    HardwarePatchRequest,
    HardwarePatchResponse,
    HardwareStateResponse,
    SyncTimeResponse,
)
from app.services.hardware_service import HardwareSettingsService
from app.web.container import WebAppContainer
from app.web.dependencies import ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/cameras", tags=["hardware"])


def _require_hw_service(container: WebAppContainer) -> HardwareSettingsService:
    if container.hardware_service is None:
        raise MediaServerError("HardwareSettingsService is not configured")
    return container.hardware_service


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client is not None else "unknown"


@router.get("/{camera_id}/hardware", response_model=HardwareStateResponse)
async def get_camera_hardware(
    camera_id: str,
    container: ContainerDep,
    actor: PrincipalDep,
    refresh: bool = Query(default=False),
) -> HardwareStateResponse:
    """Return cached or live-refreshed Rev 4 camera hardware state DTO."""
    return await _require_hw_service(container).get_hardware_state(
        actor, camera_id, refresh=refresh
    )


@router.patch("/{camera_id}/hardware", response_model=HardwarePatchResponse)
async def patch_camera_hardware(
    camera_id: str,
    payload: HardwarePatchRequest,
    request: Request,
    response: Response,
    container: ContainerDep,
    actor: PrincipalDep,
) -> HardwarePatchResponse:
    """Atomically apply validated hardware changes with write-then-verify & HTTP 200/202."""
    result = await _require_hw_service(container).apply_patch(
        actor=actor,
        camera_id=camera_id,
        expected_version=payload.expected_version,
        fields=payload.fields,
        confirm_reboot=payload.confirm_reboot,
        source_ip=_client_ip(request),
    )
    if result.pending_reboot:
        response.status_code = int(HTTPStatus.ACCEPTED)
    return result


@router.post("/{camera_id}/sync-time", response_model=SyncTimeResponse)
async def sync_camera_time(
    camera_id: str,
    request: Request,
    container: ContainerDep,
    actor: PrincipalDep,
) -> SyncTimeResponse:
    """Verify NVR host NTP sync and synchronize camera OSD clock from cameras.timezone."""
    return await _require_hw_service(container).sync_time(
        actor, camera_id, source_ip=_client_ip(request)
    )


@router.post(
    "/{camera_id}/hardware/actions/{action_key}",
    response_model=HardwareActionResponse,
)
async def execute_camera_hardware_action(
    camera_id: str,
    action_key: str,
    payload: HardwareActionRequest,
    request: Request,
    container: ContainerDep,
    actor: PrincipalDep,
) -> HardwareActionResponse:
    """Execute one registry-governed hardware action (reboot, format_tf, raw_inspect)."""
    raw_enabled = container.settings_service.get_settings().enable_raw_rpc
    return await _require_hw_service(container).execute_action(
        actor=actor,
        camera_id=camera_id,
        action_key=action_key,
        confirm=payload.confirm,
        sections=payload.sections,
        raw_rpc_enabled=raw_enabled,
        source_ip=_client_ip(request),
    )
