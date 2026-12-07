"""Camera CRUD, TrueCloud import alias, and live stream control router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Query, Response
from fastapi.responses import FileResponse

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord
from app.schemas.cameras import (
    CameraActionResponse,
    CameraCopyRecordingConfigRequest,
    CameraCopyRecordingConfigResponse,
    CameraCreateRequest,
    CameraPauseRequest,
    CameraResponse,
    CameraStreamSwitchRequest,
    CameraUpdateRequest,
    ScheduleIntervalDto,
    ScheduleValidateRequest,
    ScheduleValidateResponse,
)
from app.schemas.providers import (
    ProviderAccountResponse,
    ProviderImportResponse,
    TrueCloudImportRequest,
)
from app.schemas.settings import IpcamSettingsPatchRequest, RawRpcRequest
from app.services.camera_service import CameraCreateParams, CameraUpdateParams
from app.web.container import WebAppContainer
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/cameras", tags=["cameras"])


def _serialize_camera(container: WebAppContainer, cam: CameraRecord) -> CameraResponse:
    """Build secret-masked CameraResponse DTO."""
    main_masked, sub_masked = container.camera_service.masked_rtsp_urls(cam)
    return CameraResponse.from_record(
        cam,
        main_rtsp_masked=main_masked,
        sub_rtsp_masked=sub_masked,
    )


@router.get("", response_model=list[CameraResponse])
async def list_cameras(
    container: ContainerDep,
    _actor: PrincipalDep,
) -> list[CameraResponse]:
    """List all configured cameras with masked credentials (admin or viewer)."""
    return [_serialize_camera(container, c) for c in container.camera_service.list_cameras()]


@router.post("", response_model=CameraResponse, status_code=HTTPStatus.CREATED)
async def create_camera(
    payload: CameraCreateRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraResponse:
    """Add a KP2P or local RTSP camera (admin-only)."""
    cam = await container.camera_service.create_camera(
        actor=actor,
        params=CameraCreateParams(
            name=payload.name,
            device_id=payload.device_id,
            channel=payload.channel,
            username=payload.username,
            password=payload.password,
            driver=payload.driver,
            network_scope=payload.network_scope,
            main_rtsp_url=payload.main_rtsp_url,
            sub_rtsp_url=payload.sub_rtsp_url,
            default_stream=payload.default_stream,
            record_audio=payload.record_audio,
            auto_revert_min=payload.auto_revert_min,
            monthly_cap_gb=payload.monthly_cap_gb,
            retention_days_override=payload.retention_days_override,
            segment_sec_override=payload.segment_sec_override,
            timezone=payload.timezone,
            timezone_confirmed=payload.timezone_confirmed,
            enabled=payload.enabled,
            recording_mode=payload.recording_mode,
            recording_schedule=tuple(item.to_domain() for item in payload.recording_schedule),
        ),
    )
    return _serialize_camera(container, cam)


@router.post("/validate-schedule", response_model=ScheduleValidateResponse)
async def validate_camera_schedule(
    payload: ScheduleValidateRequest,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> ScheduleValidateResponse:
    """Validate weekly schedule intervals via canonical domain evaluator (zero JS drift)."""
    try:
        compiled = container.camera_service.validate_schedule(
            [item.to_domain() for item in payload.intervals]
        )
    except ValidationError as exc:
        return ScheduleValidateResponse(valid=False, error=str(exc))
    total_hours = round(
        (len(compiled.slots) * AppConstants.SCHEDULE_SLOT_MIN)
        / float(AppConstants.MINUTES_PER_HOUR),
        2,
    )
    return ScheduleValidateResponse(
        valid=True,
        intervals=[ScheduleIntervalDto.from_domain(item) for item in compiled.intervals],
        total_hours_per_week=total_hours,
    )


@router.post(
    "/import-truecloud",
    response_model=ProviderImportResponse,
    status_code=HTTPStatus.CREATED,
)
async def import_truecloud_cameras(
    payload: TrueCloudImportRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> ProviderImportResponse:
    """Convenience endpoint importing cameras from TrueCloud (opt-in saved credentials)."""
    account, cameras = await container.provider_service.import_from_provider(
        actor=actor,
        provider_id=AppConstants.PROVIDER_ID_TRUECLOUD,
        inputs={"account": payload.account, "password": payload.password},
        display_name=payload.display_name,
        account_label=payload.account,
        save_credentials=payload.save_credentials,
        selected_device_ids=payload.selected_device_ids,
    )
    return ProviderImportResponse(
        account=ProviderAccountResponse.from_record(account),
        cameras=[_serialize_camera(container, c) for c in cameras],
    )


@router.get("/{camera_id}", response_model=CameraResponse)
async def get_camera(
    camera_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> CameraResponse:
    """Fetch single camera details with masked credentials (admin or viewer)."""
    return _serialize_camera(container, container.camera_service.get_camera(camera_id))


@router.patch("/{camera_id}", response_model=CameraResponse)
async def update_camera(
    camera_id: str,
    payload: CameraUpdateRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraResponse:
    """Update camera settings, overrides, or credentials (admin-only)."""
    cam = await container.camera_service.update_camera(
        actor=actor,
        camera_id=camera_id,
        params=CameraUpdateParams(
            name=payload.name,
            username=payload.username,
            password=payload.password,
            main_rtsp_url=payload.main_rtsp_url,
            sub_rtsp_url=payload.sub_rtsp_url,
            default_stream=payload.default_stream,
            record_audio=payload.record_audio,
            auto_revert_min=payload.auto_revert_min,
            monthly_cap_gb=payload.monthly_cap_gb,
            clear_monthly_cap=payload.clear_monthly_cap,
            retention_days_override=payload.retention_days_override,
            clear_retention_override=payload.clear_retention_override,
            segment_sec_override=payload.segment_sec_override,
            clear_segment_override=payload.clear_segment_override,
            timezone=payload.timezone,
            timezone_confirmed=payload.timezone_confirmed,
            enabled=payload.enabled,
            recording_mode=payload.recording_mode,
            recording_schedule=(
                tuple(item.to_domain() for item in payload.recording_schedule)
                if payload.recording_schedule is not None
                else None
            ),
        ),
    )
    return _serialize_camera(container, cam)


@router.post(
    "/{camera_id}/copy-recording-config",
    response_model=CameraCopyRecordingConfigResponse,
)
async def copy_camera_recording_config(
    camera_id: str,
    payload: CameraCopyRecordingConfigRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraCopyRecordingConfigResponse:
    """Atomically copy recording mode & schedule from one camera to targets (admin-only)."""
    outcome = await container.camera_service.copy_recording_config(
        actor=actor,
        source_camera_id=camera_id,
        target_camera_ids=payload.target_camera_ids,
    )
    return CameraCopyRecordingConfigResponse(
        source_camera_id=outcome.source_camera_id,
        recording_mode=outcome.recording_mode,
        interval_count=outcome.interval_count,
        updated_camera_ids=list(outcome.updated_camera_ids),
        timezone_warnings=list(outcome.timezone_warnings),
    )


@router.delete("/{camera_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_camera(
    camera_id: str,
    container: ContainerDep,
    actor: AdminDep,
) -> Response:
    """Delete a camera and detach MediaMTX paths (admin-only)."""
    await container.camera_service.delete_camera(actor, camera_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.post("/{camera_id}/pause-app", response_model=CameraActionResponse)
async def pause_camera_for_app(
    camera_id: str,
    payload: CameraPauseRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraActionResponse:
    """Pause ingest for ``minutes`` so the mobile app can claim the 4G slot (admin-only)."""
    result = await container.camera_service.pause_for_app(actor, camera_id, payload.minutes)
    return CameraActionResponse(camera_id=camera_id, action="pause_15m", result=result)


@router.post("/{camera_id}/resume", response_model=CameraActionResponse)
async def resume_camera(
    camera_id: str,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraActionResponse:
    """Resume a paused camera immediately (admin-only)."""
    result = await container.camera_service.resume_camera(actor, camera_id)
    return CameraActionResponse(camera_id=camera_id, action="resume", result=result)


@router.post("/{camera_id}/stream-switch", response_model=CameraActionResponse)
async def switch_camera_stream(
    camera_id: str,
    payload: CameraStreamSwitchRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> CameraActionResponse:
    """Toggle live stream quality between Main HD (0) and Sub SD (1) (admin-only)."""
    result = await container.camera_service.switch_stream(actor, camera_id, payload.stream)
    return CameraActionResponse(camera_id=camera_id, action="switch_stream", result=result)


@router.get("/{camera_id}/snapshot")
async def get_camera_snapshot(
    camera_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> FileResponse:
    """Capture and serve a cached JPEG snapshot frame from loopback MediaMTX RTSP."""
    jpg_path = await container.settings_service.capture_snapshot(camera_id)
    return FileResponse(path=jpg_path, media_type="image/jpeg", filename=jpg_path.name)


@router.get("/{camera_id}/capabilities")
async def probe_camera_capabilities(
    camera_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    refresh: bool = Query(default=False),
) -> dict[str, object]:
    """Return DB-cached IPCam 2.1.0 ``CapabilitySet`` or live-probe when ``refresh=true``."""
    return await container.netsdk_client.probe_capabilities(camera_id, force_refresh=refresh)


@router.get("/{camera_id}/settings")
async def get_camera_ipcam_settings(
    camera_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    sections: str = Query(default="DeviceInfo,VideoManager"),
    refresh: bool = Query(default=False),
) -> dict[str, object]:
    """Return DB-cached IPCam 2.1.0 sections or query live when ``refresh=true``."""
    query: dict[str, object] = {s.strip(): {} for s in sections.split(",") if s.strip()}
    return await container.netsdk_client.get_settings(camera_id, query, force_refresh=refresh)


@router.patch("/{camera_id}/settings")
async def patch_camera_ipcam_settings(
    camera_id: str,
    payload: IpcamSettingsPatchRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> dict[str, object]:
    """Mutate IPCam 2.1.0 camera settings (admin-only, destructive guard + audit log)."""
    return await container.netsdk_client.patch_settings(
        actor=actor,
        camera_id=camera_id,
        ipcam_patch=payload.ipcam,
        confirm_destructive=payload.confirm_destructive,
    )


@router.post("/{camera_id}/raw-rpc")
async def execute_camera_raw_rpc(
    camera_id: str,
    payload: RawRpcRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> dict[str, object]:
    """Execute gated raw IPCam JSON RPC (admin-only, disabled unless ``enable_raw_rpc=true``)."""
    raw_enabled = container.settings_service.get_settings().enable_raw_rpc
    return await container.netsdk_client.execute_raw_rpc(
        actor=actor,
        camera_id=camera_id,
        body=payload.body,
        raw_rpc_enabled=raw_enabled,
        confirm_destructive=payload.confirm_destructive,
    )
