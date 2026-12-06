"""IPCam 2.1.0 CMD_SETUP (P2PK 0x50) client with CapabilitySet gating & audit guards.

Architectural Layer: Application Service / Camera Control RPC.
Security Invariant: Destructive operations (Format, Reboot, ResetDefault, NetworkMode)
require explicit ``confirm_destructive=True``, raw RPC is hard-gated off by default,
and every mutating RPC appends an immutable ``audit_log`` record.
"""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import CameraDriver, UserRole
from app.domain.errors import (
    AuthorizationError,
    MediaServerError,
    NvrError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    NetSdkTransport,
    SecretVault,
)
from app.domain.models import AuthPrincipal, CameraRecord
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.protocol import build_setup_json_payload, encode_p2pk_packet
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.retention_reaper import SystemClock

_DESTRUCTIVE_LOWER = frozenset(k.lower() for k in AppConstants.NETSDK_DESTRUCTIVE_KEYS)
_KP2P_DRIVERS = frozenset({CameraDriver.KP2P_CLOUD.value, CameraDriver.KP2P_LAN.value})


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 string."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_destructive_nodes(payload: object) -> list[str]:
    """Recursively detect destructive IPCam 2.1.0 keys anywhere inside a JSON payload."""
    found: set[str] = set()

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_str = str(key)
                if key_str.lower() in _DESTRUCTIVE_LOWER:
                    found.add(key_str)
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    return sorted(found)


def _build_ipcam_envelope(
    method: str,
    username: str,
    password: str,
    body_nodes: dict[str, object],
) -> dict[str, object]:
    """Build standard IPCam 2.1.0 JSON envelope injecting Authorization block."""
    envelope: dict[str, object] = dict(body_nodes)
    envelope["Version"] = AppConstants.P2PK_SETUP_VERSION
    envelope["Method"] = method
    envelope["Authorization"] = {
        "Verify": "",
        "username": username,
        "password": password,
    }
    return envelope


class Kp2pNetSdkTransport:
    """Production NetSdkTransport executing one P2PK 0x50 setup RPC over Stage 2 amconv."""

    def __init__(
        self,
        locator: NgwRelayLocator | None = None,
        relay_client: Kp2pRelayClient | None = None,
    ) -> None:
        self._locator = locator or NgwRelayLocator()
        self._client = relay_client or Kp2pRelayClient(
            transport_factory=WebSocketsTransportFactory()
        )

    async def send_setup_rpc(
        self,
        camera: CameraRecord,
        password: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:  # pragma: no cover
        """Connect transient KP2P relay socket, issue P2PK 0x50 setup RPC, and disconnect."""
        try:
            endpoint = await self._locator.locate(camera.device_id)
            target = SpikeTargetConfig(
                device_id=camera.device_id,
                username=camera.username,
                password=password,
                channel=camera.channel,
                duration_sec=0.0,
                probe_setup=False,
            )
            media_target = await self._client._probe_dispatcher(
                endpoint, target, camera.device_id
            )
            transport = await self._client._connect_media_target(
                endpoint=endpoint,
                media_target=media_target,
                use_tls=False,
                timeout_sec=AppConstants.HANDSHAKE_TIMEOUT_SEC,
            )
        except NvrError as exc:
            raise MediaServerError(f"KP2P RPC transport connect failed: {exc}") from exc

        try:
            await self._client._perform_handshake(transport, endpoint, target)
            setup_bytes = build_setup_json_payload(request_body)
            p2pk = encode_p2pk_packet(
                AppConstants.P2PK_CMD_SETUP_REQ, self._client._next_req_id(), setup_bytes
            )
            await self._client._send_iot(
                transport, AppConstants.IOT_CMD_DATA_PRIOR, endpoint.sid, p2pk
            )
            return await self._client.query_capability_set(transport, endpoint.sid, target)
        except NvrError as exc:
            raise MediaServerError(f"KP2P RPC execution failed: {exc}") from exc
        finally:
            with suppress(Exception):
                await transport.close()


class NetSdkClient:
    """High-level IPCam 2.1.0 capability, settings, and gated raw-RPC service."""

    def __init__(
        self,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        vault: SecretVault,
        transport: NetSdkTransport | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._vault = vault
        self._transport = transport or Kp2pNetSdkTransport()
        self._clock = clock or SystemClock()

    def _require_kp2p_camera(self, camera_id: str) -> tuple[CameraRecord, str]:
        """Load camera, verify KP2P driver support, and decrypt device password."""
        cam = self._camera_repo.get_by_id(camera_id)
        if cam is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        if cam.driver not in _KP2P_DRIVERS:
            raise ValidationError(
                f"IPCam 2.1.0 RPC is unsupported for driver {cam.driver!r}"
            )
        return cam, self._vault.decrypt(cam.password_enc)

    def _normalize_rpc_reply(self, reply: dict[str, object]) -> dict[str, object]:
        """Handle P2PK result=-70 (unsupported firmware node) gracefully without failing."""
        if reply.get("_p2pk_result") == AppConstants.P2PK_RESULT_UNSUPPORTED_NODE:
            return {
                "supported": False,
                "result_code": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE,
                "data": {},
            }
        return {"supported": True, "result_code": AppConstants.P2PK_RESULT_OK, "data": reply}

    async def probe_capabilities(self, camera_id: str) -> dict[str, object]:
        """Query camera ``CapabilitySet`` & ``DeviceInfo`` and cache JSON on camera row."""
        cam, password = self._require_kp2p_camera(camera_id)
        req = _build_ipcam_envelope(
            "get",
            cam.username,
            password,
            {"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}},
        )
        raw = await self._transport.send_setup_rpc(cam, password, req)
        normalized = self._normalize_rpc_reply(raw)
        if normalized["supported"]:
            self._camera_repo.update_runtime_state(
                cam.id,
                paused_until_utc=cam.paused_until_utc,
                last_error_code=cam.last_error_code,
                capabilities_json=json.dumps(raw, separators=(",", ":"), sort_keys=True),
            )
        return normalized

    async def get_settings(
        self,
        camera_id: str,
        ipcam_query: dict[str, object],
    ) -> dict[str, object]:
        """Query one or more ``IPCam`` settings sections tolerating ``result=-70``."""
        if not ipcam_query:
            raise ValidationError("ipcam_query must specify at least one IPCam section")
        cam, password = self._require_kp2p_camera(camera_id)
        req = _build_ipcam_envelope("get", cam.username, password, {"IPCam": ipcam_query})
        raw = await self._transport.send_setup_rpc(cam, password, req)
        return self._normalize_rpc_reply(raw)

    async def patch_settings(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        ipcam_patch: dict[str, object],
        confirm_destructive: bool = False,
    ) -> dict[str, object]:
        """Mutate ``IPCam`` settings (admin-only) with destructive guard & audit log."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may modify camera IPCam settings")
        if not ipcam_patch:
            raise ValidationError("ipcam_patch must not be empty")
        destructive = detect_destructive_nodes(ipcam_patch)
        if destructive and not confirm_destructive:
            joined = ", ".join(destructive)
            raise ValidationError(
                f"Destructive IPCam operation ({joined}) requires confirm_destructive=true"
            )
        cam, password = self._require_kp2p_camera(camera_id)
        req = _build_ipcam_envelope("set", cam.username, password, {"IPCam": ipcam_patch})
        raw = await self._transport.send_setup_rpc(cam, password, req)
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.ipcam_patch",
            target=f"camera:{cam.id}",
            detail=f"Updated IPCam sections {sorted(ipcam_patch.keys())}",
        )
        return self._normalize_rpc_reply(raw)

    async def execute_raw_rpc(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        body: dict[str, object],
        raw_rpc_enabled: bool,
        confirm_destructive: bool = False,
    ) -> dict[str, object]:
        """Execute gated raw IPCam JSON RPC when ``enable_raw_rpc=true`` (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may execute raw camera RPC")
        if not raw_rpc_enabled:
            raise AuthorizationError("Raw camera RPC is disabled in global settings")
        if not body:
            raise ValidationError("Raw RPC body must be a non-empty JSON object")
        destructive = detect_destructive_nodes(body)
        if destructive and not confirm_destructive:
            raise ValidationError(
                f"Destructive raw RPC ({', '.join(destructive)}) requires confirm_destructive=true"
            )
        cam, password = self._require_kp2p_camera(camera_id)
        method = str(body.get("Method", "get")).strip() or "get"
        skip = {"Authorization", "Version", "Method"}
        clean_nodes = {k: v for k, v in body.items() if k not in skip}
        req = _build_ipcam_envelope(method, cam.username, password, clean_nodes)
        raw = await self._transport.send_setup_rpc(cam, password, req)
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.raw_rpc",
            target=f"camera:{cam.id}",
            detail=f"Executed raw RPC method={method!r} keys={sorted(clean_nodes.keys())}",
        )
        return self._normalize_rpc_reply(raw)
