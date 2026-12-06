"""Multi-provider discovery, account management, import, and re-sync router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Response

from app.domain.models import CameraRecord
from app.schemas.cameras import CameraResponse
from app.schemas.providers import (
    DiscoveredCameraPreview,
    ProviderAccountResponse,
    ProviderDescriptorResponse,
    ProviderDiscoverRequest,
    ProviderImportRequest,
    ProviderImportResponse,
    ProviderResyncRequest,
)
from app.web.container import WebAppContainer
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/providers", tags=["providers"])


def _to_camera_responses(
    container: WebAppContainer,
    cameras: list[CameraRecord],
) -> list[CameraResponse]:
    """Serialize imported CameraRecords with strictly masked passwords and RTSP URLs."""
    result: list[CameraResponse] = []
    for cam in cameras:
        main_masked, sub_masked = container.camera_service.masked_rtsp_urls(cam)
        result.append(
            CameraResponse.from_record(
                cam,
                main_rtsp_masked=main_masked,
                sub_rtsp_masked=sub_masked,
            )
        )
    return result


@router.get("/catalog", response_model=list[ProviderDescriptorResponse])
async def list_provider_catalog(
    container: ContainerDep,
    _actor: PrincipalDep,
) -> list[ProviderDescriptorResponse]:
    """List all installed camera provider plugins and their dynamic UI field schemas."""
    return [
        ProviderDescriptorResponse.from_descriptor(desc)
        for desc in container.provider_service.list_catalog()
    ]


@router.get("/accounts", response_model=list[ProviderAccountResponse])
async def list_provider_accounts(
    container: ContainerDep,
    _actor: AdminDep,
) -> list[ProviderAccountResponse]:
    """List configured provider accounts without exposing stored credentials."""
    return [
        ProviderAccountResponse.from_record(acc)
        for acc in container.provider_service.list_accounts()
    ]


@router.post("/discover", response_model=list[DiscoveredCameraPreview])
async def discover_provider_cameras(
    payload: ProviderDiscoverRequest,
    container: ContainerDep,
    _actor: AdminDep,
) -> list[DiscoveredCameraPreview]:
    """Transiently discover cameras from a provider without persisting credentials."""
    discovered = await container.provider_service.discover(payload.provider_id, payload.inputs)
    return [DiscoveredCameraPreview.from_discovered(c) for c in discovered]


@router.post("/import", response_model=ProviderImportResponse, status_code=HTTPStatus.CREATED)
async def import_provider_cameras(
    payload: ProviderImportRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> ProviderImportResponse:
    """Discover and import cameras from any provider with opt-in vaulted credentials."""
    account, cameras = await container.provider_service.import_from_provider(
        actor=actor,
        provider_id=payload.provider_id,
        inputs=payload.inputs,
        display_name=payload.display_name,
        account_label=payload.account_label,
        save_credentials=payload.save_credentials,
        selected_device_ids=payload.selected_device_ids,
    )
    return ProviderImportResponse(
        account=ProviderAccountResponse.from_record(account),
        cameras=_to_camera_responses(container, cameras),
    )


@router.post("/accounts/{account_id}/resync", response_model=ProviderImportResponse)
async def resync_provider_account(
    account_id: str,
    payload: ProviderResyncRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> ProviderImportResponse:
    """Re-sync cameras for a configured provider account using saved or one-time inputs."""
    account, cameras = await container.provider_service.resync_account(
        actor=actor,
        account_id=account_id,
        one_time_inputs=payload.inputs,
    )
    return ProviderImportResponse(
        account=ProviderAccountResponse.from_record(account),
        cameras=_to_camera_responses(container, cameras),
    )


@router.delete("/accounts/{account_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_provider_account(
    account_id: str,
    container: ContainerDep,
    actor: AdminDep,
) -> Response:
    """Remove a configured provider account (linked cameras detach cleanly)."""
    container.provider_service.delete_account(actor, account_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)
