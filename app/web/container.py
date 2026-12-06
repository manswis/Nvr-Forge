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
from app.services.provider_service import ProviderService
from app.services.recorder_ipc import send_recorder_ipc_command
from app.services.usb_guard import UsbStorageGuard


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
        return await send_recorder_ipc_command(
            socket_path=self._socket_path,
            action=action,
            params=params,
            timeout_sec=self._timeout_sec,
        )


@dataclass(frozen=True, slots=True)
class WebAppContainer:
    """Immutable service container attached to ``FastAPI.state.container``."""

    auth_service: AuthService
    provider_service: ProviderService
    camera_service: CameraService
    usb_guard: UsbStorageGuard
    ipc_client: RecorderIpcClient | None = None
