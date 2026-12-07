"""Backend-enforced camera hardware settings service (Rev 4).

Architectural Layer: Application Service.
Enforces:
- Single backend HwField & HwAction registries with (model, verified_fw) fail-closed gating.
- Whole-save per-camera asyncio.Lock + in-lock expected_version check (409 stale).
- Content-hash-only settings_version bumps (no spurious 409 on no-op refresh).
- Failure-only per-camera Retry-After cooldown (503 busy).
- Live-before-reboot ordering, settle_schedule read-back, and 202 PENDING_REBOOT.
- All KP2P RPC traffic routed strictly through RecorderManager UDS (run_rpc).
- Container-safe ClockSyncChecker (SNTP + adjtimex fallback), half-RTT drift, and audit logs.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.config import AppConstants
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    FieldStatus,
    HwApplyMode,
    UserRole,
)
from app.domain.errors import (
    AuthorizationError,
    HardwareBusyError,
    HardwareStaleVersionError,
    NvrError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.hw_probe_spec import (
    build_nested_patch,
    extract_nested_value,
    is_write_reply_accepted,
)
from app.domain.hw_registry import (
    HW_ACTION_REGISTRY,
    HW_MODEL_PROFILES,
    HwAction,
    HwField,
    HwModelProfile,
    compute_canonical_bundle_hash,
    compute_clock_drift_sec,
    compute_ipcam_timezone_code,
    redact_audit_value,
    resolve_model_profile,
    serialize_allowed_options,
    validate_field_value,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    ClockSyncChecker,
    EventRepository,
    RecorderIpcClient,
    SecretVault,
)
from app.domain.ipcam_sanitizer import sanitize_ipcam_payload
from app.domain.models import AuthPrincipal, CameraRecord
from app.schemas.hardware import (
    FieldResultDto,
    HardwareActionResponse,
    HardwarePatchResponse,
    HardwareStateResponse,
    HwActionDescriptorDto,
    HwFieldStateDto,
    SyncTimeResponse,
)
from app.services.retention_reaper import SystemClock

_KP2P_DRIVERS = frozenset({CameraDriver.KP2P_CLOUD.value, CameraDriver.KP2P_LAN.value})
_HW_BUNDLE_KEY = "_hw_v1"
_UNSUPPORTED_FW_NOTICE = (
    "This firmware version is not yet supported for hardware edits — read-only mode"
)
_ALL_KNOWN_FIELD_KEYS: frozenset[str] = frozenset(
    field.key for profile in HW_MODEL_PROFILES for field in profile.fields
)
_FAILURE_COOLDOWN_STATUSES: frozenset[FieldStatus] = frozenset(
    {FieldStatus.BUSY, FieldStatus.TIMEOUT, FieldStatus.OFFLINE}
)
_ALLOWLIST_RAW_SECTIONS_LOWER: dict[str, str] = {
    s.lower(): s for s in AppConstants.HW_RAW_INSPECT_ALLOWLIST_SECTIONS
}


@dataclass(frozen=True, slots=True)
class _RpcOutcome:
    """Normalized outcome of one RecorderManager ``run_rpc`` UDS call."""

    error_status: FieldStatus | None
    reply: dict[str, object]
    rtt_sec: float
    detail: str | None = None


def _utc_iso(epoch_sec: float) -> str:
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_capabilities_root(raw_json: str | None) -> dict[str, object]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _read_hw_bundle(cam: CameraRecord) -> dict[str, object]:
    root = _parse_capabilities_root(cam.capabilities_json)
    raw_hw = root.get(_HW_BUNDLE_KEY)
    if isinstance(raw_hw, dict):
        return dict(raw_hw)
    return {}


def _build_ipcam_req(
    method: str,
    username: str,
    password: str,
    nodes: dict[str, object],
) -> dict[str, object]:
    body: dict[str, object] = {
        "Version": AppConstants.P2PK_SETUP_VERSION,
        "Method": method,
        "Authorization": {"Verify": "", "username": username, "password": password},
    }
    body.update(nodes)
    return body


def _expand_dotted_query(dotted_node: str) -> dict[str, object]:
    parts = [p.strip() for p in dotted_node.split(".") if p.strip()]
    nested: dict[str, object] = {}
    cursor = nested
    for part in parts[:-1]:
        child: dict[str, object] = {}
        cursor[part] = child
        cursor = child
    cursor[parts[-1]] = {}
    return nested


def _field_values_equal(expected: object, actual: object) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual
    return actual == expected


def _build_action_dtos() -> list[HwActionDescriptorDto]:
    return [
        HwActionDescriptorDto(
            key=act.key,
            label=act.label,
            min_role=act.min_role.value,
            requires_confirm_token=act.confirm_token,
            expected_offline_sec=act.expected_offline_sec,
            estimated_pause_sec=(
                AppConstants.HW_REBOOT_ESTIMATED_PAUSE_SEC if act.key == "reboot" else 0
            ),
            risk=act.risk.value,
            idempotent=act.idempotent,
        )
        for act in HW_ACTION_REGISTRY.values()
    ]


class HardwareSettingsService:
    """Backend-enforced camera hardware settings, actions, and clock sync service."""

    def __init__(
        self,
        *,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        vault: SecretVault,
        ipc_client: RecorderIpcClient | None,
        clock_sync_checker: ClockSyncChecker,
        clock: Clock | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        profiles: Sequence[HwModelProfile] = HW_MODEL_PROFILES,
        lock_wait_sec: float = AppConstants.HW_RPC_LOCK_WAIT_SEC,
        retry_cooldown_sec: float = AppConstants.HW_RPC_RETRY_COOLDOWN_SEC,
    ) -> None:
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._vault = vault
        self._ipc_client = ipc_client
        self._clock_sync_checker = clock_sync_checker
        self._clock = clock or SystemClock()
        self._sleep = sleep_fn
        self._profiles = tuple(profiles)
        self._lock_wait_sec = lock_wait_sec
        self._retry_cooldown_sec = retry_cooldown_sec
        self._patch_locks: dict[str, asyncio.Lock] = {}
        self._cooldown_until_mono: dict[str, float] = {}

    def _require_kp2p_camera(self, camera_id: str) -> tuple[CameraRecord, str]:
        cam = self._camera_repo.get_by_id(camera_id)
        if cam is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        if cam.driver not in _KP2P_DRIVERS:
            raise ValidationError(
                f"Hardware settings are unsupported for driver {cam.driver!r}"
            )
        return cam, self._vault.decrypt(cam.password_enc)

    def _check_cooldown(self, camera_id: str) -> None:
        until = self._cooldown_until_mono.get(camera_id)
        if until is None:
            return
        remaining = until - self._clock.monotonic()
        if remaining > 0.0:
            raise HardwareBusyError(remaining, "Camera RPC retry cooldown active")
        self._cooldown_until_mono.pop(camera_id, None)

    def _record_failure_cooldown(self, camera_id: str, status: FieldStatus | None) -> None:
        if status in _FAILURE_COOLDOWN_STATUSES:
            self._cooldown_until_mono[camera_id] = (
                self._clock.monotonic() + self._retry_cooldown_sec
            )

    async def _call_recorder_rpc(
        self,
        camera_id: str,
        request_body: dict[str, object],
    ) -> _RpcOutcome:
        if self._ipc_client is None:
            return _RpcOutcome(FieldStatus.OFFLINE, {}, 0.0, "Recorder IPC unavailable")
        try:
            resp = await self._ipc_client.call(
                "run_rpc",
                {"camera_id": camera_id, "request_body": request_body},
            )
        except TimeoutError:
            return _RpcOutcome(FieldStatus.TIMEOUT, {}, 0.0, "Recorder IPC RPC timed out")
        except (OSError, NvrError) as exc:
            return _RpcOutcome(FieldStatus.OFFLINE, {}, 0.0, str(exc))

        if not resp.get("ok"):
            return _RpcOutcome(FieldStatus.OFFLINE, {}, 0.0, str(resp.get("error", "IPC error")))
        data = resp.get("data")
        if not isinstance(data, dict):
            return _RpcOutcome(FieldStatus.OFFLINE, {}, 0.0, "Malformed recorder IPC response")

        status_str = str(data.get("status", "offline"))
        reason = str(data.get("reason", "")) or None
        if status_str == "paused":
            return _RpcOutcome(FieldStatus.PAUSED, {}, 0.0, reason or "Paused for mobile app")
        if status_str == "busy":
            return _RpcOutcome(FieldStatus.BUSY, {}, 0.0, reason or "Camera slot busy")
        if status_str == "timeout":
            return _RpcOutcome(FieldStatus.TIMEOUT, {}, 0.0, reason or "Camera RPC timed out")
        if status_str != "ok":
            return _RpcOutcome(FieldStatus.OFFLINE, {}, 0.0, reason or "Camera offline")

        reply = data.get("reply")
        reply_dict = reply if isinstance(reply, dict) else {}
        raw_rtt = data.get("rtt_sec", 0.0)
        rtt = float(raw_rtt) if isinstance(raw_rtt, (int, float)) else 0.0
        if reply_dict.get("_p2pk_result") == AppConstants.P2PK_RESULT_UNSUPPORTED_NODE:
            return _RpcOutcome(FieldStatus.UNSUPPORTED, reply_dict, rtt, "Unsupported node (-70)")
        return _RpcOutcome(None, reply_dict, rtt, None)

    def _save_bundle_if_changed(
        self,
        cam: CameraRecord,
        bundle: dict[str, object],
        *,
        persist_even_unchanged: bool = True,
    ) -> int:
        raw_values = bundle.get("values")
        values_dict = raw_values if isinstance(raw_values, dict) else {}
        new_hash = compute_canonical_bundle_hash(values_dict)
        old_hash = str(bundle.get("content_hash", ""))
        raw_ver = bundle.get("settings_version", 0)
        version = int(raw_ver) if isinstance(raw_ver, int) else 0
        if new_hash != old_hash:
            version += 1
            bundle["settings_version"] = version
            bundle["content_hash"] = new_hash
        elif not persist_even_unchanged:
            return version

        root = _parse_capabilities_root(cam.capabilities_json)
        root[_HW_BUNDLE_KEY] = bundle
        self._camera_repo.update_runtime_state(
            cam.id,
            paused_until_utc=cam.paused_until_utc,
            last_error_code=cam.last_error_code,
            capabilities_json=json.dumps(root, separators=(",", ":"), sort_keys=True),
        )
        return version

    def _build_state_dto(
        self,
        cam: CameraRecord,
        actor: AuthPrincipal,
        bundle: dict[str, object],
        *,
        cached: bool,
        live_signal: int | None = None,
        signal_as_of_utc: str | None = None,
        reboot_verifications: list[FieldResultDto] | None = None,
    ) -> HardwareStateResponse:
        if not bundle:
            return HardwareStateResponse(
                camera_id=cam.id,
                never_probed=True,
                cached=True,
                settings_version=0,
                supported_for_edit=False,
                actions=_build_action_dtos(),
            )

        cap_model = str(bundle.get("capability_model") or "") or None
        dev_model = str(bundle.get("device_model") or "") or None
        fw_ver = str(bundle.get("firmware_version") or "") or None
        profile = resolve_model_profile(cap_model, dev_model, fw_ver, profiles=self._profiles)
        caps = bundle.get("capabilities")
        caps_dict = caps if isinstance(caps, dict) else {}
        vals = bundle.get("values")
        vals_dict = vals if isinstance(vals, dict) else {}
        dev_info = bundle.get("device_info")
        dev_info_dict = dev_info if isinstance(dev_info, dict) else {}
        is_admin = actor.role == UserRole.ADMIN

        field_dtos: list[HwFieldStateDto] = []
        if profile is not None:
            for field in profile.fields:
                cap_ok = (
                    True
                    if field.capability_flag is None
                    else bool(caps_dict.get(field.capability_flag, False))
                )
                field_dtos.append(
                    HwFieldStateDto(
                        key=field.key,
                        section=field.section,
                        label=field.label,
                        value=vals_dict.get(field.key),
                        allowed=serialize_allowed_options(field.allowed),
                        writable=field.writable and cap_ok and is_admin,
                        apply=field.apply.value,
                        risk=field.risk.value,
                        min_role=field.min_role.value,
                        supported=cap_ok,
                    )
                )

        raw_drift = bundle.get("clock_drift_sec")
        drift = float(raw_drift) if isinstance(raw_drift, (int, float)) else None
        raw_net_opts = bundle.get("network_mode_options")
        net_opts = (
            [str(x) for x in raw_net_opts] if isinstance(raw_net_opts, list) else []
        )
        raw_pending = bundle.get("pending_reboot_fields")
        pending_dict = raw_pending if isinstance(raw_pending, dict) else {}
        raw_ver = bundle.get("settings_version", 0)
        version = int(raw_ver) if isinstance(raw_ver, int) else 0

        return HardwareStateResponse(
            camera_id=cam.id,
            never_probed=False,
            cached=cached,
            settings_version=version,
            fetched_at=str(bundle.get("fetched_at") or "") or None,
            capability_model=cap_model,
            device_model=dev_model,
            firmware_version=fw_ver,
            supported_for_edit=profile is not None,
            read_only_notice=None if profile is not None else _UNSUPPORTED_FW_NOTICE,
            mac_address=str(dev_info_dict.get("mac") or "") or None if is_admin else None,
            carrier_or_local_ip=(
                str(dev_info_dict.get("ip") or "") or None if is_admin else None
            ),
            signal_strength=live_signal if not cached else None,
            signal_as_of_utc=signal_as_of_utc if not cached else None,
            tf_card_status=str(bundle.get("tf_card_status") or "") or None,
            network_mode_options=net_opts,
            capabilities=caps_dict,
            clock_drift_sec=drift,
            clock_drift_warn=(
                drift is not None and abs(drift) > AppConstants.CAMERA_CLOCK_DRIFT_WARN_SEC
            ),
            pending_reboot_fields=pending_dict,
            reboot_verifications=reboot_verifications or [],
            fields=field_dtos,
            actions=_build_action_dtos(),
        )

    async def get_hardware_state(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        *,
        refresh: bool = False,
    ) -> HardwareStateResponse:
        """Return cached hardware state (zero 4G traffic) or live-refresh via RecorderManager."""
        cam, password = self._require_kp2p_camera(camera_id)
        if not refresh:
            return self._build_state_dto(cam, actor, _read_hw_bundle(cam), cached=True)

        self._check_cooldown(cam.id)
        lock = self._patch_locks.setdefault(cam.id, asyncio.Lock())
        try:
            await asyncio.wait_for(lock.acquire(), timeout=self._lock_wait_sec)
        except TimeoutError as exc:
            raise HardwareBusyError(self._retry_cooldown_sec, "Hardware lock timeout") from exc
        try:
            return await self._refresh_locked(cam, password, actor)
        finally:
            lock.release()

    async def _refresh_locked(
        self,
        cam: CameraRecord,
        password: str,
        actor: AuthPrincipal,
    ) -> HardwareStateResponse:
        cap_req = _build_ipcam_req(
            "get", cam.username, password, {"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}}
        )
        cap_out = await self._call_recorder_rpc(cam.id, cap_req)
        if cap_out.error_status is not None:
            self._record_failure_cooldown(cam.id, cap_out.error_status)
            if cap_out.error_status == FieldStatus.BUSY:
                raise HardwareBusyError(self._retry_cooldown_sec, cap_out.detail or "Camera busy")
            raise ValidationError(
                f"Live hardware refresh failed ({cap_out.error_status.value}): {cap_out.detail}"
            )

        existing = _read_hw_bundle(cam)
        cap_set = cap_out.reply.get("CapabilitySet")
        caps_dict = cap_set if isinstance(cap_set, dict) else {}
        found_di, dev_info_obj = extract_nested_value(cap_out.reply, ("IPCam", "DeviceInfo"))
        dev_info = dev_info_obj if found_di and isinstance(dev_info_obj, dict) else {}
        cap_model = str(caps_dict.get("model", "")).strip() or None
        dev_model = str(dev_info.get("Model", "")).strip() or None
        fw_ver = str(dev_info.get("FWVersion", "")).strip() or None

        # Invalidate cached capabilities & pending verifications if firmware changed.
        if existing and str(existing.get("firmware_version") or "") != (fw_ver or ""):
            existing = {
                "settings_version": existing.get("settings_version", 0),
                "content_hash": "",
            }

        profile = resolve_model_profile(cap_model, dev_model, fw_ver, profiles=self._profiles)
        query_nodes: list[str] = ["SystemOperation.TimeSync", "TfcardManager", "ChannelStatus"]
        if profile is not None:
            for field in profile.fields:
                if field.query_node not in query_nodes:
                    query_nodes.append(field.query_node)

        node_replies: dict[str, dict[str, object]] = {}
        time_rtt = 0.0
        for node in query_nodes:
            req = _build_ipcam_req(
                "get", cam.username, password, {"IPCam": _expand_dotted_query(node)}
            )
            out = await self._call_recorder_rpc(cam.id, req)
            if out.error_status is None:
                node_replies[node] = out.reply
                if node == "SystemOperation.TimeSync":
                    time_rtt = out.rtt_sec

        values: dict[str, object] = {}
        if profile is not None:
            for field in profile.fields:
                found, val = extract_nested_value(
                    node_replies.get(field.query_node, {}), field.read_path
                )
                if found:
                    values[field.key] = val

        # Verify any pending reboot fields against live read-back.
        reboot_verifications: list[FieldResultDto] = []
        raw_pending = existing.get("pending_reboot_fields")
        if isinstance(raw_pending, dict) and raw_pending:
            for p_key, p_want in raw_pending.items():
                got = values.get(str(p_key))
                st = (
                    FieldStatus.APPLIED
                    if _field_values_equal(p_want, got)
                    else FieldStatus.VERIFIED_MISMATCH
                )
                reboot_verifications.append(FieldResultDto(key=str(p_key), status=st, value=got))

        now_epoch = self._clock.now_epoch_sec()
        now_iso = _utc_iso(now_epoch)
        drift_sec: float | None = None
        found_ts, utc_raw = extract_nested_value(
            node_replies.get("SystemOperation.TimeSync", {}),
            ("IPCam", "SystemOperation", "TimeSync", "UTCTime"),
        )
        if found_ts:
            try:
                drift_sec = compute_clock_drift_sec(int(str(utc_raw)), float(now_epoch), time_rtt)
            except ValueError:
                drift_sec = None

        found_sig, sig_val = extract_nested_value(
            node_replies.get("ChannelStatus", {}), ("IPCam", "ChannelStatus")
        )
        live_signal: int | None = None
        if found_sig and isinstance(sig_val, list) and sig_val:
            first_ch = sig_val[0]
            if isinstance(first_ch, dict) and isinstance(first_ch.get("Signal"), int):
                live_signal = int(first_ch["Signal"])

        found_tf, tf_status = extract_nested_value(
            node_replies.get("TfcardManager", {}), ("IPCam", "TfcardManager", "Status")
        )
        found_opts, net_opts = extract_nested_value(
            node_replies.get("V2.System", {}),
            ("IPCam", "V2", "System", "NetworkModeProperty", "opt"),
        )

        bundle: dict[str, object] = {
            "settings_version": existing.get("settings_version", 0),
            "content_hash": existing.get("content_hash", ""),
            "fetched_at": now_iso,
            "capability_model": cap_model,
            "device_model": dev_model,
            "firmware_version": fw_ver,
            "capabilities": caps_dict,
            "device_info": {
                "mac": str(dev_info.get("MAC", "")).strip(),
                "ip": str(dev_info.get("IP", "")).strip(),
            },
            "tf_card_status": str(tf_status) if found_tf else None,
            "network_mode_options": net_opts if found_opts and isinstance(net_opts, list) else [],
            "values": values,
            "pending_reboot_fields": {},
            "clock_drift_sec": drift_sec,
        }
        self._save_bundle_if_changed(cam, bundle, persist_even_unchanged=True)
        return self._build_state_dto(
            cam,
            actor,
            bundle,
            cached=False,
            live_signal=live_signal,
            signal_as_of_utc=now_iso if live_signal is not None else None,
            reboot_verifications=reboot_verifications,
        )

    def _build_field_patch(
        self,
        field: HwField,
        value: object,
        profile: HwModelProfile,
        requested: dict[str, object],
        cached_values: dict[str, object],
    ) -> dict[str, object]:
        patch = build_nested_patch(field.write_path, value)
        if field.sibling_group is None:
            return patch
        section_key = field.write_path[0]
        section_obj = patch.get(section_key)
        assert isinstance(section_obj, dict)
        for peer in profile.fields:
            if peer.key == field.key or peer.sibling_group != field.sibling_group:
                continue
            peer_val = requested.get(peer.key, cached_values.get(peer.key))
            if peer_val is not None:
                section_obj[peer.write_path[-1]] = peer_val
        return patch

    async def _write_and_verify_live_field(
        self,
        cam: CameraRecord,
        password: str,
        field: HwField,
        value: object,
        patch: dict[str, object],
    ) -> FieldResultDto:
        set_req = _build_ipcam_req("set", cam.username, password, {"IPCam": patch})
        out = await self._call_recorder_rpc(cam.id, set_req)
        if out.error_status is not None:
            self._record_failure_cooldown(cam.id, out.error_status)
            return FieldResultDto(key=field.key, status=out.error_status, detail=out.detail)
        if not is_write_reply_accepted(out.reply):
            return FieldResultDto(
                key=field.key,
                status=FieldStatus.VERIFIED_MISMATCH,
                detail="Camera rejected write",
            )

        last_val: object | None = None
        for delay in field.settle_schedule:
            if delay > 0.0:
                await self._sleep(delay)
            get_req = _build_ipcam_req(
                "get", cam.username, password, {"IPCam": _expand_dotted_query(field.query_node)}
            )
            read_out = await self._call_recorder_rpc(cam.id, get_req)
            if read_out.error_status is not None:
                self._record_failure_cooldown(cam.id, read_out.error_status)
                return FieldResultDto(
                    key=field.key, status=read_out.error_status, detail=read_out.detail
                )
            found, got = extract_nested_value(read_out.reply, field.read_path)
            if found:
                last_val = got
                if _field_values_equal(value, got):
                    return FieldResultDto(key=field.key, status=FieldStatus.APPLIED, value=got)
        return FieldResultDto(
            key=field.key,
            status=FieldStatus.VERIFIED_MISMATCH,
            value=last_val,
            detail="Read-back value differed after settle_schedule",
        )

    async def apply_patch(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        *,
        expected_version: int,
        fields: dict[str, object],
        confirm_reboot: bool = False,
        source_ip: str = "unknown",
    ) -> HardwarePatchResponse:
        """Atomically check version, validate fields, write live-before-reboot, and verify."""
        if not fields:
            raise ValidationError("fields must contain at least one hardware setting")
        cam, password = self._require_kp2p_camera(camera_id)
        self._check_cooldown(cam.id)

        lock = self._patch_locks.setdefault(cam.id, asyncio.Lock())
        try:
            await asyncio.wait_for(lock.acquire(), timeout=self._lock_wait_sec)
        except TimeoutError as exc:
            raise HardwareBusyError(self._retry_cooldown_sec, "Hardware save lock busy") from exc
        try:
            return await self._apply_patch_locked(
                actor=actor,
                cam=cam,
                password=password,
                expected_version=expected_version,
                fields=fields,
                confirm_reboot=confirm_reboot,
                source_ip=source_ip,
            )
        finally:
            lock.release()

    async def _apply_patch_locked(
        self,
        *,
        actor: AuthPrincipal,
        cam: CameraRecord,
        password: str,
        expected_version: int,
        fields: dict[str, object],
        confirm_reboot: bool,
        source_ip: str,
    ) -> HardwarePatchResponse:
        # Reload fresh DB row inside the per-camera lock for true optimistic concurrency.
        fresh_cam = self._camera_repo.get_by_id(cam.id)
        if fresh_cam is None:
            raise ResourceNotFoundError(f"Camera {cam.id!r} not found")
        bundle = _read_hw_bundle(fresh_cam)
        raw_ver = bundle.get("settings_version", 0)
        current_version = int(raw_ver) if isinstance(raw_ver, int) else 0
        if expected_version != current_version:
            stale_dto = self._build_state_dto(fresh_cam, actor, bundle, cached=True)
            raise HardwareStaleVersionError(stale_dto.model_dump(mode="json"))

        cap_model = str(bundle.get("capability_model") or "") or None
        dev_model = str(bundle.get("device_model") or "") or None
        fw_ver = str(bundle.get("firmware_version") or "") or None
        profile = resolve_model_profile(cap_model, dev_model, fw_ver, profiles=self._profiles)
        profile_map = {f.key: f for f in profile.fields} if profile is not None else {}

        known_keys = set(profile_map.keys()) if profile is not None else set(_ALL_KNOWN_FIELD_KEYS)
        unknown = sorted(k for k in fields if k not in known_keys)
        if unknown:
            raise ValidationError(f"Unknown hardware field key(s): {', '.join(unknown)}")

        if profile is None:
            if actor.role != UserRole.ADMIN:
                raise AuthorizationError("Only administrators may modify camera hardware settings")
            results = [
                FieldResultDto(
                    key=k, status=FieldStatus.REJECTED, detail=_UNSUPPORTED_FW_NOTICE
                )
                for k in fields
            ]
            return HardwarePatchResponse(
                camera_id=fresh_cam.id,
                settings_version=current_version,
                pending_reboot=False,
                results=results,
            )

        for key in fields:
            field_def = profile_map[key]
            if field_def.min_role == UserRole.ADMIN and actor.role != UserRole.ADMIN:
                raise AuthorizationError(f"Administrator role required for {key!r}")

        raw_vals = bundle.get("values")
        values_dict: dict[str, object] = dict(raw_vals) if isinstance(raw_vals, dict) else {}
        caps_raw = bundle.get("capabilities")
        caps_dict = caps_raw if isinstance(caps_raw, dict) else {}
        before_snapshot = {k: values_dict.get(k) for k in fields}

        live_queue: list[tuple[HwField, object]] = []
        reboot_queue: list[tuple[HwField, object]] = []
        results_by_key: dict[str, FieldResultDto] = {}

        for key, want in fields.items():
            fdef = profile_map[key]
            if not fdef.writable:
                results_by_key[key] = FieldResultDto(
                    key=key,
                    status=FieldStatus.REJECTED,
                    value=values_dict.get(key),
                    detail="Field is read-only for camera safety",
                )
                continue
            if fdef.capability_flag is not None and not bool(
                caps_dict.get(fdef.capability_flag, False)
            ):
                results_by_key[key] = FieldResultDto(
                    key=key,
                    status=FieldStatus.UNSUPPORTED,
                    detail=f"Camera capability {fdef.capability_flag!r} unavailable",
                )
                continue
            if not validate_field_value(fdef, want):
                results_by_key[key] = FieldResultDto(
                    key=key,
                    status=FieldStatus.REJECTED,
                    value=values_dict.get(key),
                    detail="Value outside verified allowed set/range",
                )
                continue
            if fdef.apply == HwApplyMode.REBOOT:
                reboot_queue.append((fdef, want))
            else:
                live_queue.append((fdef, want))

        all_live_ok = True
        for fdef, want in live_queue:
            patch = self._build_field_patch(fdef, want, profile, fields, values_dict)
            res = await self._write_and_verify_live_field(fresh_cam, password, fdef, want, patch)
            results_by_key[fdef.key] = res
            if res.status == FieldStatus.APPLIED:
                values_dict[fdef.key] = res.value
            else:
                all_live_ok = False
                if res.status == FieldStatus.VERIFIED_MISMATCH and res.value is not None:
                    values_dict[fdef.key] = res.value

        raw_pending = bundle.get("pending_reboot_fields")
        pending_reboot_map: dict[str, object] = (
            dict(raw_pending) if isinstance(raw_pending, dict) else {}
        )
        has_pending_reboot = False
        for fdef, want in reboot_queue:
            if not all_live_ok:
                results_by_key[fdef.key] = FieldResultDto(
                    key=fdef.key,
                    status=FieldStatus.REJECTED,
                    detail="Skipped reboot-required field because a live field failed",
                )
                continue
            if not confirm_reboot:
                results_by_key[fdef.key] = FieldResultDto(
                    key=fdef.key,
                    status=FieldStatus.REJECTED,
                    detail="Reboot-required field needs confirm_reboot=true",
                )
                continue
            patch = self._build_field_patch(fdef, want, profile, fields, values_dict)
            set_req = _build_ipcam_req("set", fresh_cam.username, password, {"IPCam": patch})
            out = await self._call_recorder_rpc(fresh_cam.id, set_req)
            if out.error_status is not None:
                self._record_failure_cooldown(fresh_cam.id, out.error_status)
                results_by_key[fdef.key] = FieldResultDto(
                    key=fdef.key, status=out.error_status, detail=out.detail
                )
            else:
                pending_reboot_map[fdef.key] = want
                has_pending_reboot = True
                results_by_key[fdef.key] = FieldResultDto(
                    key=fdef.key,
                    status=FieldStatus.PENDING_REBOOT,
                    value=want,
                    detail="Accepted; will verify automatically after camera reconnects",
                )

        bundle["values"] = values_dict
        bundle["pending_reboot_fields"] = pending_reboot_map
        new_version = self._save_bundle_if_changed(fresh_cam, bundle, persist_even_unchanged=True)

        ordered_results = [results_by_key[k] for k in fields]
        audit_summary = [
            {
                "field": r.key,
                "before": redact_audit_value(r.key, before_snapshot.get(r.key)),
                "after": redact_audit_value(r.key, r.value),
                "status": r.status.value,
            }
            for r in ordered_results
        ]
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.hardware_patch",
            target=f"camera:{fresh_cam.id}",
            detail=json.dumps({"source_ip": source_ip, "changes": audit_summary}, sort_keys=True),
        )
        return HardwarePatchResponse(
            camera_id=fresh_cam.id,
            settings_version=new_version,
            pending_reboot=has_pending_reboot,
            results=ordered_results,
        )

    def _require_action(self, actor: AuthPrincipal, action_key: str) -> HwAction:
        action = HW_ACTION_REGISTRY.get(action_key.strip())
        if action is None:
            raise ValidationError(f"Unsupported or removed hardware action: {action_key!r}")
        if action.min_role == UserRole.ADMIN and actor.role != UserRole.ADMIN:
            raise AuthorizationError(f"Administrator role required for action {action.key!r}")
        return action

    async def sync_time(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        *,
        source_ip: str = "unknown",
    ) -> SyncTimeResponse:
        """Verify NVR host NTP sync, derive camera timezone code, and sync camera OSD clock."""
        self._require_action(actor, "sync_time")
        cam, password = self._require_kp2p_camera(camera_id)
        ntp_status = await self._clock_sync_checker.check()
        now_epoch = self._clock.now_epoch_sec()
        now_utc = datetime.fromtimestamp(now_epoch, tz=UTC)
        tz_code = compute_ipcam_timezone_code(cam.timezone, now_utc)
        epoch_str = str(int(now_epoch))
        req = _build_ipcam_req(
            "set",
            cam.username,
            password,
            {
                "IPCam": {
                    "SystemOperation": {
                        "TimeSync": {
                            "UTCTime": epoch_str,
                            "LocalTime": epoch_str,
                            "TimeZone": tz_code,
                        }
                    }
                }
            },
        )
        out = await self._call_recorder_rpc(cam.id, req)
        if out.error_status is not None:
            self._record_failure_cooldown(cam.id, out.error_status)
            return SyncTimeResponse(
                camera_id=cam.id,
                status=out.error_status,
                ntp_verified=ntp_status.verified,
                ntp_source=ntp_status.source,
                ntp_offset_sec=ntp_status.offset_sec,
                ntp_detail=ntp_status.detail,
                detail=out.detail,
            )

        ts_iso = _utc_iso(now_epoch)
        self._event_repo.append_event(
            ts_utc=ts_iso,
            camera_id=cam.id,
            event_type=CameraEventType.CAMERA_TIME_SYNCED.value,
            detail=f"Synced camera OSD clock (tz={tz_code}, ntp_verified={ntp_status.verified})",
        )
        self._event_repo.append_audit(
            ts_utc=ts_iso,
            actor=actor.username,
            action="camera.sync_time",
            target=f"camera:{cam.id}",
            detail=json.dumps(
                {
                    "source_ip": source_ip,
                    "tz_code": tz_code,
                    "ntp_verified": ntp_status.verified,
                    "ntp_source": ntp_status.source,
                },
                sort_keys=True,
            ),
        )
        return SyncTimeResponse(
            camera_id=cam.id,
            status=FieldStatus.APPLIED,
            ntp_verified=ntp_status.verified,
            ntp_source=ntp_status.source,
            ntp_offset_sec=ntp_status.offset_sec,
            ntp_detail=ntp_status.detail,
            applied_tz_code=tz_code,
            applied_utc=ts_iso,
            detail="Camera OSD clock synchronized",
        )

    async def execute_action(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        action_key: str,
        *,
        confirm: str | None = None,
        sections: Sequence[str] = (),
        raw_rpc_enabled: bool = False,
        source_ip: str = "unknown",
    ) -> HardwareActionResponse:
        """Execute a registry-governed HwAction (reboot, format_tf, raw_inspect)."""
        action = self._require_action(actor, action_key)
        if action.key == "sync_time":
            sync_res = await self.sync_time(actor, camera_id, source_ip=source_ip)
            return HardwareActionResponse(
                camera_id=camera_id,
                action="sync_time",
                status=sync_res.status,
                detail=sync_res.detail,
                data=sync_res.model_dump(mode="json"),
            )

        if action.confirm_token is not None and confirm != action.confirm_token:
            raise ValidationError(
                f"Action {action.key!r} requires confirm={action.confirm_token!r}"
            )
        cam, password = self._require_kp2p_camera(camera_id)
        now_epoch = self._clock.now_epoch_sec()
        ts_iso = _utc_iso(now_epoch)

        if action.key == "raw_inspect":
            if not raw_rpc_enabled:
                raise AuthorizationError("Raw JSON Inspector is disabled in global settings")
            if not sections:
                raise ValidationError("raw_inspect requires at least one allowlisted section")
            canonical_sections: list[str] = []
            for sec in sections:
                matched = _ALLOWLIST_RAW_SECTIONS_LOWER.get(sec.strip().lower())
                if matched is None:
                    raise ValidationError(f"Section {sec!r} is not in read-only allowlist")
                if matched not in canonical_sections:
                    canonical_sections.append(matched)

            nodes: dict[str, object] = {}
            ipcam_nodes: dict[str, object] = {}
            for sec in canonical_sections:
                if sec == "CapabilitySet":
                    nodes["CapabilitySet"] = {}
                else:
                    ipcam_nodes[sec] = {}
            if ipcam_nodes:
                nodes["IPCam"] = ipcam_nodes
            req = _build_ipcam_req("get", cam.username, password, nodes)
            out = await self._call_recorder_rpc(cam.id, req)
            sanitized = sanitize_ipcam_payload(out.reply)
            redacted_data = sanitized if isinstance(sanitized, dict) else {}
            self._event_repo.append_audit(
                ts_utc=ts_iso,
                actor=actor.username,
                action="camera.raw_inspect",
                target=f"camera:{cam.id}",
                detail=json.dumps(
                    {"source_ip": source_ip, "sections": canonical_sections}, sort_keys=True
                ),
            )
            if out.error_status is not None:
                self._record_failure_cooldown(cam.id, out.error_status)
                return HardwareActionResponse(
                    camera_id=cam.id,
                    action="raw_inspect",
                    status=out.error_status,
                    detail=out.detail,
                )
            return HardwareActionResponse(
                camera_id=cam.id,
                action="raw_inspect",
                status=FieldStatus.APPLIED,
                data=redacted_data,
            )

        if action.key == "reboot":
            req = _build_ipcam_req(
                "set", cam.username, password, {"IPCam": {"SystemOperation": {"Reboot": True}}}
            )
            out = await self._call_recorder_rpc(cam.id, req)
            if out.error_status is not None:
                self._record_failure_cooldown(cam.id, out.error_status)
                return HardwareActionResponse(
                    camera_id=cam.id,
                    action="reboot",
                    status=out.error_status,
                    detail=out.detail,
                )
            grace_dt = datetime.fromtimestamp(now_epoch, tz=UTC) + timedelta(
                seconds=action.expected_offline_sec
            )
            grace_iso = grace_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            self._camera_repo.set_expected_offline_until(cam.id, grace_iso)
            self._event_repo.append_event(
                ts_utc=ts_iso,
                camera_id=cam.id,
                event_type=CameraEventType.CAMERA_REBOOT.value,
                detail=f"Camera reboot triggered; expected offline grace until {grace_iso}",
            )
            self._event_repo.append_audit(
                ts_utc=ts_iso,
                actor=actor.username,
                action="camera.reboot",
                target=f"camera:{cam.id}",
                detail=json.dumps(
                    {"source_ip": source_ip, "expected_offline_until_utc": grace_iso},
                    sort_keys=True,
                ),
            )
            return HardwareActionResponse(
                camera_id=cam.id,
                action="reboot",
                status=FieldStatus.APPLIED,
                expected_offline_until_utc=grace_iso,
                detail="Reboot command accepted",
            )

        # action.key == "format_tf"
        req = _build_ipcam_req(
            "set", cam.username, password, {"IPCam": {"TfcardManager": {"Operation": "format"}}}
        )
        out = await self._call_recorder_rpc(cam.id, req)
        self._event_repo.append_audit(
            ts_utc=ts_iso,
            actor=actor.username,
            action="camera.format_tf",
            target=f"camera:{cam.id}",
            detail=json.dumps(
                {
                    "source_ip": source_ip,
                    "status": (out.error_status or FieldStatus.APPLIED).value,
                },
                sort_keys=True,
            ),
        )
        if out.error_status is not None:
            self._record_failure_cooldown(cam.id, out.error_status)
            return HardwareActionResponse(
                camera_id=cam.id,
                action="format_tf",
                status=out.error_status,
                detail=out.detail,
            )
        return HardwareActionResponse(
            camera_id=cam.id,
            action="format_tf",
            status=FieldStatus.APPLIED,
            detail="TF card format command accepted",
        )
