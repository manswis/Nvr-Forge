"""IPCam 2.1.0 CMD_SETUP (P2PK 0x50) client with CapabilitySet gating & audit guards.

Architectural Layer: Application Service / Camera Control RPC.
Security Invariant: Destructive operations (Format, Reboot, ResetDefault, NetworkMode)
require explicit ``confirm_destructive=True``, raw RPC is hard-gated off by default,
and every mutating RPC appends an immutable ``audit_log`` record.
"""

from __future__ import annotations

import json
import logging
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
    RecorderIpcClient,
    SecretVault,
)
from app.domain.models import AuthPrincipal, CameraRecord
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.retention_reaper import SystemClock

_DESTRUCTIVE_LOWER = frozenset(k.lower() for k in AppConstants.NETSDK_DESTRUCTIVE_KEYS)
_KP2P_DRIVERS = frozenset({CameraDriver.KP2P_CLOUD.value, CameraDriver.KP2P_LAN.value})
_CACHE_SETTINGS_KEY = "_cached_settings"
_CACHE_PROBED_AT_KEY = "_probed_at_utc"
_CACHE_INTERNAL_KEYS = frozenset({_CACHE_SETTINGS_KEY, _CACHE_PROBED_AT_KEY})
logger = logging.getLogger(__name__)


def _parse_cached_bundle(raw_json: str | None) -> dict[str, object]:
    """Decode persisted ``cameras.capabilities_json`` safely into a mutable dict."""
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _strip_internal_cache_keys(bundle: dict[str, object]) -> dict[str, object]:
    """Return public capability payload omitting internal cache metadata keys."""
    return {k: v for k, v in bundle.items() if k not in _CACHE_INTERNAL_KEYS}


def _merge_ipcam_settings(
    existing: dict[str, object],
    ipcam_patch: dict[str, object],
) -> dict[str, object]:
    """Merge written IPCam sections into cached settings snapshot so DB stays fresh."""
    merged = dict(existing)
    current_ipcam = merged.get("IPCam")
    ipcam_node: dict[str, object] = dict(current_ipcam) if isinstance(current_ipcam, dict) else {}
    for section, value in ipcam_patch.items():
        prev_section = ipcam_node.get(section)
        if isinstance(prev_section, dict) and isinstance(value, dict):
            updated_section = dict(prev_section)
            updated_section.update(value)
            ipcam_node[section] = updated_section
        else:
            ipcam_node[section] = value
    merged["IPCam"] = ipcam_node
    return merged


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
    """Production NetSdkTransport preferring active-stream in-band RPC before transient relay."""

    def __init__(
        self,
        locator: NgwRelayLocator | None = None,
        relay_client: Kp2pRelayClient | None = None,
        ipc_client: RecorderIpcClient | None = None,
    ) -> None:
        self._locator = locator or NgwRelayLocator()
        self._client = relay_client or Kp2pRelayClient(
            transport_factory=WebSocketsTransportFactory()
        )
        self._ipc_client = ipc_client

    async def _try_inband_rpc(
        self,
        camera_id: str,
        request_body: dict[str, object],
    ) -> dict[str, object] | None:
        """Route P2PK 0x50 RPC through ``nvr-recorder`` serialized ``run_rpc`` / ``setup_rpc``."""
        if self._ipc_client is None:
            return None
        try:
            resp = await self._ipc_client.call(
                "run_rpc",
                {"camera_id": camera_id, "request_body": request_body},
            )
            run_data = resp.get("data")
            if resp.get("ok") and isinstance(run_data, dict):
                run_reply = run_data.get("reply")
                if run_data.get("status") == "ok" and isinstance(run_reply, dict):
                    return run_reply
                if run_data.get("status") in ("busy", "paused", "offline", "timeout"):
                    raise MediaServerError(
                        f"Recorder RPC {run_data.get('status')}: {run_data.get('reason', '')}"
                    )
        except MediaServerError:
            raise
        except (OSError, TimeoutError, NvrError):
            pass

        try:
            resp = await self._ipc_client.call(
                "setup_rpc",
                {"camera_id": camera_id, "request_body": request_body},
            )
        except (OSError, TimeoutError, NvrError) as exc:
            logger.warning("In-band setup_rpc IPC failed for camera=%s: %s", camera_id, exc)
            return None
        if not resp.get("ok"):
            logger.warning(
                "In-band setup_rpc rejected for camera=%s: %s", camera_id, resp.get("error")
            )
            return None
        data = resp.get("data")
        if not isinstance(data, dict) or not data.get("in_band"):
            logger.info("In-band setup_rpc unavailable for camera=%s (no active stream)", camera_id)
            return None
        reply = data.get("reply")
        logger.info(
            "In-band setup_rpc succeeded for camera=%s reply_keys=%s",
            camera_id,
            sorted(reply.keys()) if isinstance(reply, dict) else type(reply).__name__,
        )
        return reply if isinstance(reply, dict) else None

    async def send_setup_rpc(
        self,
        camera: CameraRecord,
        password: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:  # pragma: no cover
        """Prefer live in-band RPC over active stream; fall back to transient Stage 2 amconv."""
        inband = await self._try_inband_rpc(camera.id, request_body)
        if inband is not None:
            return inband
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
            return await self._client.execute_setup_rpc(transport, endpoint.sid, request_body)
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

    async def probe_capabilities(
        self,
        camera_id: str,
        force_refresh: bool = False,
    ) -> dict[str, object]:
        """Return DB-cached ``CapabilitySet`` or probe live when uncached / refreshed."""
        cam, password = self._require_kp2p_camera(camera_id)
        bundle = _parse_cached_bundle(cam.capabilities_json)
        cached_caps = _strip_internal_cache_keys(bundle)
        if not force_refresh and cached_caps:
            return {
                "supported": True,
                "result_code": AppConstants.P2PK_RESULT_OK,
                "cached": True,
                "probed_at_utc": bundle.get(_CACHE_PROBED_AT_KEY),
                "data": cached_caps,
            }

        req = _build_ipcam_envelope(
            "get",
            cam.username,
            password,
            {"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}},
        )
        raw = await self._transport.send_setup_rpc(cam, password, req)
        normalized = self._normalize_rpc_reply(raw)
        normalized["cached"] = False
        if normalized["supported"]:
            probed_at = _utc_iso(self._clock.now_epoch_sec())
            normalized["probed_at_utc"] = probed_at
            updated_bundle = dict(raw)
            if isinstance(bundle.get(_CACHE_SETTINGS_KEY), dict):
                updated_bundle[_CACHE_SETTINGS_KEY] = bundle[_CACHE_SETTINGS_KEY]
            updated_bundle[_CACHE_PROBED_AT_KEY] = probed_at
            self._camera_repo.update_runtime_state(
                cam.id,
                paused_until_utc=cam.paused_until_utc,
                last_error_code=cam.last_error_code,
                capabilities_json=json.dumps(
                    updated_bundle, separators=(",", ":"), sort_keys=True
                ),
            )
        return normalized

    async def get_settings(
        self,
        camera_id: str,
        ipcam_query: dict[str, object],
        force_refresh: bool = False,
    ) -> dict[str, object]:
        """Return DB-cached ``IPCam`` hardware settings or query live when uncached / refreshed."""
        if not ipcam_query:
            raise ValidationError("ipcam_query must specify at least one IPCam section")
        cam, password = self._require_kp2p_camera(camera_id)
        bundle = _parse_cached_bundle(cam.capabilities_json)
        cached_settings = bundle.get(_CACHE_SETTINGS_KEY)
        if not force_refresh and isinstance(cached_settings, dict) and cached_settings:
            return {
                "supported": True,
                "result_code": AppConstants.P2PK_RESULT_OK,
                "cached": True,
                "probed_at_utc": bundle.get(_CACHE_PROBED_AT_KEY),
                "data": cached_settings,
            }

        req = _build_ipcam_envelope("get", cam.username, password, {"IPCam": ipcam_query})
        raw = await self._transport.send_setup_rpc(cam, password, req)
        normalized = self._normalize_rpc_reply(raw)
        normalized["cached"] = False
        if normalized["supported"]:
            probed_at = _utc_iso(self._clock.now_epoch_sec())
            normalized["probed_at_utc"] = probed_at
            bundle[_CACHE_SETTINGS_KEY] = raw
            bundle[_CACHE_PROBED_AT_KEY] = probed_at
            self._camera_repo.update_runtime_state(
                cam.id,
                paused_until_utc=cam.paused_until_utc,
                last_error_code=cam.last_error_code,
                capabilities_json=json.dumps(bundle, separators=(",", ":"), sort_keys=True),
            )
        return normalized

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
        logger.info(
            "NetSdk patch_settings camera=%s sections=%s", cam.id, sorted(ipcam_patch.keys())
        )
        req = _build_ipcam_envelope("set", cam.username, password, {"IPCam": ipcam_patch})
        raw = await self._transport.send_setup_rpc(cam, password, req)
        logger.info(
            "NetSdk patch_settings reply camera=%s keys=%s", cam.id, sorted(raw.keys())
        )
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.ipcam_patch",
            target=f"camera:{cam.id}",
            detail=f"Updated IPCam sections {sorted(ipcam_patch.keys())}",
        )
        normalized = self._normalize_rpc_reply(raw)
        if normalized["supported"]:
            bundle = _parse_cached_bundle(cam.capabilities_json)
            existing_settings = bundle.get(_CACHE_SETTINGS_KEY)
            if isinstance(existing_settings, dict):
                bundle[_CACHE_SETTINGS_KEY] = _merge_ipcam_settings(
                    existing_settings, ipcam_patch
                )
                self._camera_repo.update_runtime_state(
                    cam.id,
                    paused_until_utc=cam.paused_until_utc,
                    last_error_code=cam.last_error_code,
                    capabilities_json=json.dumps(bundle, separators=(",", ":"), sort_keys=True),
                )
        return normalized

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
