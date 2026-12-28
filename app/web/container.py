"""Dependency injection container and UDS IPC client adapter for ``nvr-web``.

Architectural Layer: Interface / Composition Container.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import AppConstants
from app.domain.interfaces import RecorderIpcClient
from app.services.auth_service import AuthService
from app.services.camera_service import CameraService
from app.services.event_bus import EventBus
from app.services.hardware_service import HardwareSettingsService
from app.services.kp2p.netsdk_client import NetSdkClient
from app.services.provider_service import ProviderService
from app.services.recorder_ipc import send_recorder_ipc_command
from app.services.settings_service import SettingsService
from app.services.stream_proxy import StreamProxyService
from app.services.telemetry_service import TelemetryService
from app.services.usb_guard import UsbStorageGuard
from app.services.vod_service import VodService


class UdsRecorderIpcClient:
    """Production RecorderIpcClient forwarding JSON-RPC calls over the 0600 Unix socket."""

    def __init__(
        self,
        socket_path: Path,
        timeout_sec: float = AppConstants.WEB_RECORDER_IPC_TIMEOUT_SEC,
    ) -> None:
        self._socket_path = socket_path
        self._timeout_sec = timeout_sec

    async def call(
        self,
        action: str,
        params: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Send one JSON-RPC request to ``nvr-recorder`` and return decoded envelope."""
        timeout = (
            AppConstants.WEB_RECORDER_IPC_RPC_TIMEOUT_SEC
            if action.strip() in AppConstants.HW_IPC_RPC_ACTIONS
            else self._timeout_sec
        )
        return await send_recorder_ipc_command(
            socket_path=self._socket_path,
            action=action,
            params=params,
            timeout_sec=timeout,
        )


@dataclass(frozen=True, slots=True)
class WebAppContainer:
    """Immutable service container attached to ``FastAPI.state.container``."""

    auth_service: AuthService
    provider_service: ProviderService
    camera_service: CameraService
    usb_guard: UsbStorageGuard
    stream_proxy: StreamProxyService
    vod_service: VodService
    netsdk_client: NetSdkClient
    settings_service: SettingsService
    event_bus: EventBus
    ipc_client: RecorderIpcClient | None = None
    hardware_service: HardwareSettingsService | None = None
    telemetry_service: TelemetryService | None = None
