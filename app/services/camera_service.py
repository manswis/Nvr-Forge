"""Camera CRUD, credential vaulting, MediaMTX hot-sync, and recorder IPC control service.

Architectural Layer: Application Service (Camera Management).
Security Invariant: Plaintext device passwords and raw RTSP credentials are encrypted via
SecretVault before SQLite writes and masked before any API serialization.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import AppConstants
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    NetworkScope,
    RecordingMode,
    RelayMode,
    StreamProfile,
    UserRole,
)
from app.domain.errors import (
    AuthorizationError,
    ConflictError,
    MediaServerError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    RecorderIpcClient,
    SecretVault,
)
from app.domain.models import AuthPrincipal, CameraRecord, RtspSourceConfig
from app.domain.schedule import (
    ScheduleInterval,
    WeeklySchedule,
    compute_effective_state,
    parse_schedule_json,
    serialize_schedule_json,
)
from app.services.mediamtx_manager import (
    MediaMtxControlClient,
    validate_segment_duration_sec,
)
from app.services.providers.rtsp_provider import (
    _canonical_rtsp_device_id,
    mask_rtsp_url,
    parse_rtsp_source_config,
    serialize_rtsp_source_config,
)
from app.services.retention_reaper import SystemClock

_CAMERA_ID_HEX_LEN = 12
_CAMERA_NAME_MAX_LEN = 80


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 string."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_camera_name(name: str) -> str:
    """Validate camera display name length and non-blank content."""
    clean = name.strip()
    if not clean or len(clean) > _CAMERA_NAME_MAX_LEN:
        raise ValidationError(f"Camera name must be 1..{_CAMERA_NAME_MAX_LEN} characters")
    return clean


def _validate_optional_overrides(
    retention_days_override: int | None,
    segment_sec_override: int | None,
    monthly_cap_gb: float | None,
    auto_revert_min: int,
) -> None:
    """Validate optional per-camera retention, segment, monthly cap, and revert bounds."""
    if retention_days_override is not None and retention_days_override < 1:
        raise ValidationError("retention_days_override must be >= 1 day")
    if segment_sec_override is not None:
        validate_segment_duration_sec(segment_sec_override)
    if monthly_cap_gb is not None and monthly_cap_gb <= 0.0:
        raise ValidationError("monthly_cap_gb must be > 0 when set")
    if auto_revert_min < 0:
        raise ValidationError("auto_revert_min must be >= 0")


def _validate_iana_timezone(tz_name: str) -> str:
    """Validate an IANA timezone string cleanly for scheduled recording cameras."""
    clean = tz_name.strip() or "UTC"
    try:
        ZoneInfo(clean)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(f"Invalid IANA timezone: {clean!r}") from exc
    return clean


def _resolve_recording_config(
    mode: RecordingMode,
    intervals: Sequence[ScheduleInterval] | None,
    current_schedule_json: str,
    timezone: str,
) -> tuple[str, str]:
    """Validate and serialize recording mode + schedule while enforcing empty-schedule guard."""
    if intervals is not None:
        schedule = WeeklySchedule.from_intervals(intervals)
        schedule_json = serialize_schedule_json(schedule)
    else:
        schedule_json = current_schedule_json
        schedule = (
            parse_schedule_json(current_schedule_json)
            if mode == RecordingMode.SCHEDULED
            else WeeklySchedule.empty()
        )
    if mode == RecordingMode.SCHEDULED:
        _validate_iana_timezone(timezone)
        if not schedule.intervals:
            raise ValidationError("Scheduled recording requires at least one time interval")
    return mode.value, schedule_json


@dataclass(frozen=True, slots=True)
class CopyRecordingConfigResult:
    """Outcome returned after atomically copying recording mode & schedule to target cameras."""

    source_camera_id: str
    recording_mode: RecordingMode
    interval_count: int
    updated_camera_ids: tuple[str, ...]
    timezone_warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CameraCreateParams:
    """Validated input bundle for creating a camera."""

    name: str
    device_id: str = ""
    channel: int = 0
    username: str = "admin"
    password: str = ""
    driver: CameraDriver = CameraDriver.KP2P_CLOUD
    network_scope: NetworkScope | None = None
    main_rtsp_url: str | None = None
    sub_rtsp_url: str | None = None
    default_stream: int | None = None
    record_audio: bool = True
    auto_revert_min: int = AppConstants.AUTO_REVERT_DEFAULT_MIN
    monthly_cap_gb: float | None = None
    retention_days_override: int | None = None
    segment_sec_override: int | None = None
    timezone: str = "UTC"
    timezone_confirmed: bool | None = None
    enabled: bool = True
    recording_mode: RecordingMode = RecordingMode.CONTINUOUS
    recording_schedule: tuple[ScheduleInterval, ...] = ()


@dataclass(frozen=True, slots=True)
class CameraUpdateParams:
    """Partial update bundle for mutating an existing camera."""

    name: str | None = None
    username: str | None = None
    password: str | None = None
    main_rtsp_url: str | None = None
    sub_rtsp_url: str | None = None
    default_stream: int | None = None
    record_audio: bool | None = None
    auto_revert_min: int | None = None
    monthly_cap_gb: float | None = None
    clear_monthly_cap: bool = False
    retention_days_override: int | None = None
    clear_retention_override: bool = False
    segment_sec_override: int | None = None
    clear_segment_override: bool = False
    timezone: str | None = None
    timezone_confirmed: bool | None = None
    enabled: bool | None = None
    recording_mode: RecordingMode | None = None
    recording_schedule: tuple[ScheduleInterval, ...] | None = None


class CameraService:
    """Orchestrates camera CRUD, credential vaulting, MediaMTX sync, and UDS controls."""

    def __init__(
        self,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        vault: SecretVault,
        mediamtx: MediaMtxControlClient | None = None,
        ipc_client: RecorderIpcClient | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._vault = vault
        self._mediamtx = mediamtx
        self._ipc = ipc_client
        self._clock = clock or SystemClock()

    def list_cameras(self) -> list[CameraRecord]:
        """Return all configured cameras sorted deterministically."""
        return self._camera_repo.list_all()

    def get_camera(self, camera_id: str) -> CameraRecord:
        """Fetch one camera by ID or raise ResourceNotFoundError."""
        cam = self._camera_repo.get_by_id(camera_id)
        if cam is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        return cam

    def masked_rtsp_urls(self, camera: CameraRecord) -> tuple[str | None, str | None]:
        """Decrypt and mask main/sub RTSP URLs for safe API display (never returns passwords)."""
        if not camera.source_config_enc:
            return None, None
        cfg = parse_rtsp_source_config(self._vault.decrypt(camera.source_config_enc))
        masked_main = mask_rtsp_url(cfg.main_rtsp_url)
        masked_sub = mask_rtsp_url(cfg.sub_rtsp_url) if cfg.sub_rtsp_url else None
        return masked_main, masked_sub

    async def create_camera(self, actor: AuthPrincipal, params: CameraCreateParams) -> CameraRecord:
        """Create and persist a KP2P or local RTSP camera (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may add cameras")
        clean_name = _validate_camera_name(params.name)
        if params.channel < 0:
            raise ValidationError("channel must be >= 0")
        _validate_optional_overrides(
            params.retention_days_override,
            params.segment_sec_override,
            params.monthly_cap_gb,
            params.auto_revert_min,
        )

        source_enc: str | None = None
        pull_url: str | None = None
        if params.driver == CameraDriver.RTSP:
            if not params.main_rtsp_url:
                raise ValidationError("main_rtsp_url is required for local RTSP cameras")
            serialized = serialize_rtsp_source_config(
                RtspSourceConfig(
                    main_rtsp_url=params.main_rtsp_url,
                    sub_rtsp_url=params.sub_rtsp_url,
                )
            )
            source_enc = self._vault.encrypt(serialized)
            pull_url = params.main_rtsp_url.strip()
            device_id = params.device_id.strip() or _canonical_rtsp_device_id(pull_url)
            scope = params.network_scope or NetworkScope.LAN
        else:
            device_id = params.device_id.strip()
            if not device_id:
                raise ValidationError("device_id is required for non-RTSP cameras")
            scope = params.network_scope or NetworkScope.WAN_4G

        if any(
            c.device_id == device_id and c.channel == params.channel
            for c in self._camera_repo.list_all()
        ):
            raise ConflictError(
                f"Camera with device_id={device_id!r} channel={params.channel} exists"
            )

        default_stream = (
            int(StreamProfile(params.default_stream))
            if params.default_stream is not None
            else int(StreamProfile.MAIN_HD if scope == NetworkScope.LAN else StreamProfile.SUB_SD)
        )
        relay_mode = (
            RelayMode.LAN_SOUP.value if scope == NetworkScope.LAN else RelayMode.CLOUD_TCP.value
        )
        tz_clean = params.timezone.strip() or "UTC"
        tz_confirmed = (
            params.timezone_confirmed
            if params.timezone_confirmed is not None
            else (tz_clean != "UTC")
        )
        rec_mode, rec_sched_json = _resolve_recording_config(
            params.recording_mode,
            params.recording_schedule,
            "[]",
            tz_clean,
        )
        record = CameraRecord(
            id=uuid.uuid4().hex[:_CAMERA_ID_HEX_LEN],
            name=clean_name,
            device_id=device_id,
            channel=params.channel,
            username=params.username.strip(),
            password_enc=self._vault.encrypt(params.password),
            relay_mode=relay_mode,
            default_stream=default_stream,
            record_audio=params.record_audio,
            auto_revert_min=params.auto_revert_min,
            monthly_cap_gb=params.monthly_cap_gb,
            retention_days_override=params.retention_days_override,
            segment_sec_override=params.segment_sec_override,
            timezone=tz_clean,
            enabled=params.enabled,
            driver=params.driver.value,
            source_config_enc=source_enc,
            network_scope=scope.value,
            recording_mode=rec_mode,
            recording_schedule_json=rec_sched_json,
            timezone_confirmed=tz_confirmed,
        )
        self._camera_repo.upsert(record)
        await self._sync_mediamtx(record, pull_url)
        await self._notify_recorder_reload()
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.create",
            target=f"camera:{record.id}",
            detail=f"Added camera {clean_name!r} ({record.driver})",
        )
        return record

    async def update_camera(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        params: CameraUpdateParams,
    ) -> CameraRecord:
        """Apply validated partial updates to an existing camera (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may update cameras")
        current = self.get_camera(camera_id)

        name = _validate_camera_name(params.name) if params.name is not None else current.name
        auto_revert = (
            params.auto_revert_min if params.auto_revert_min is not None else current.auto_revert_min
        )
        monthly_cap = (
            None
            if params.clear_monthly_cap
            else (
                params.monthly_cap_gb
                if params.monthly_cap_gb is not None
                else current.monthly_cap_gb
            )
        )
        retention_days = (
            None
            if params.clear_retention_override
            else (
                params.retention_days_override
                if params.retention_days_override is not None
                else current.retention_days_override
            )
        )
        segment_sec = (
            None
            if params.clear_segment_override
            else (
                params.segment_sec_override
                if params.segment_sec_override is not None
                else current.segment_sec_override
            )
        )
        _validate_optional_overrides(retention_days, segment_sec, monthly_cap, auto_revert)

        default_stream = (
            int(StreamProfile(params.default_stream))
            if params.default_stream is not None
            else current.default_stream
        )
        password_enc = (
            self._vault.encrypt(params.password)
            if params.password is not None
            else current.password_enc
        )
        source_enc, pull_url = self._resolve_updated_rtsp_config(current, params)
        tz_clean = (
            params.timezone.strip() or "UTC" if params.timezone is not None else current.timezone
        )
        tz_confirmed = (
            params.timezone_confirmed
            if params.timezone_confirmed is not None
            else (True if params.timezone is not None else current.timezone_confirmed)
        )
        rec_mode, rec_sched_json = self._resolve_updated_recording_config(current, params, tz_clean)

        updated = CameraRecord(
            id=current.id,
            name=name,
            device_id=current.device_id,
            channel=current.channel,
            username=params.username.strip() if params.username is not None else current.username,
            password_enc=password_enc,
            relay_mode=current.relay_mode,
            default_stream=default_stream,
            record_audio=(
                params.record_audio if params.record_audio is not None else current.record_audio
            ),
            auto_revert_min=auto_revert,
            monthly_cap_gb=monthly_cap,
            retention_days_override=retention_days,
            segment_sec_override=segment_sec,
            timezone=tz_clean,
            enabled=params.enabled if params.enabled is not None else current.enabled,
            capabilities_json=current.capabilities_json,
            last_seen_at=current.last_seen_at,
            paused_until_utc=current.paused_until_utc,
            last_error_code=current.last_error_code,
            last_snapshot_path=current.last_snapshot_path,
            driver=current.driver,
            provider_account_id=current.provider_account_id,
            source_config_enc=source_enc,
            network_scope=current.network_scope,
            recording_mode=rec_mode,
            recording_schedule_json=rec_sched_json,
            expected_offline_until_utc=current.expected_offline_until_utc,
            timezone_confirmed=tz_confirmed,
        )
        self._camera_repo.upsert(updated)
        await self._sync_mediamtx(updated, pull_url)
        await self._notify_recorder_reload()
        ts_utc = _utc_iso(self._clock.now_epoch_sec())
        self._emit_recording_transition_events(actor, current, updated, ts_utc)
        self._event_repo.append_audit(
            ts_utc=ts_utc,
            actor=actor.username,
            action="camera.update",
            target=f"camera:{updated.id}",
            detail=(
                f"Updated camera {updated.name!r} "
                f"(enabled={updated.enabled}, mode={updated.recording_mode})"
            ),
        )
        return updated

    def validate_schedule(self, intervals: Sequence[ScheduleInterval]) -> WeeklySchedule:
        """Validate schedule intervals via canonical domain evaluator (zero JS drift)."""
        return WeeklySchedule.from_intervals(intervals)

    async def copy_recording_config(
        self,
        actor: AuthPrincipal,
        source_camera_id: str,
        target_camera_ids: Sequence[str],
    ) -> CopyRecordingConfigResult:
        """Atomically copy recording mode & schedule from one camera to target cameras."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may copy recording settings")
        source = self.get_camera(source_camera_id)

        unique_targets = list(dict.fromkeys(cid.strip() for cid in target_camera_ids if cid.strip()))
        if not unique_targets:
            raise ValidationError("Select at least one target camera")
        if source.id in unique_targets:
            raise ValidationError("Target camera list cannot include the source camera")

        targets = [self.get_camera(cid) for cid in unique_targets]
        source_mode = RecordingMode(source.recording_mode)
        source_schedule = parse_schedule_json(source.recording_schedule_json)
        if source_mode == RecordingMode.SCHEDULED and not source_schedule.intervals:
            raise ValidationError("Source camera has scheduled mode with no intervals to copy")
        canonical_json = serialize_schedule_json(source_schedule)

        warnings = tuple(
            f"{t.name} uses timezone {t.timezone} (differs from {source.name}: {source.timezone})"
            for t in targets
            if t.timezone != source.timezone
        )
        self._camera_repo.update_recording_config_batch(
            unique_targets, source_mode.value, canonical_json
        )
        ts_utc = _utc_iso(self._clock.now_epoch_sec())
        if source_mode == RecordingMode.LIVE_ONLY:
            for target in targets:
                if target.enabled and target.recording_mode != RecordingMode.LIVE_ONLY.value:
                    self._event_repo.append_event(
                        ts_utc=ts_utc,
                        camera_id=target.id,
                        event_type=CameraEventType.MODE_LIVE_ONLY.value,
                        detail=f"Recording mode copied to live_only by {actor.username}",
                    )
        await self._notify_recorder_reload()
        self._event_repo.append_audit(
            ts_utc=ts_utc,
            actor=actor.username,
            action="camera.copy_recording_config",
            target=f"camera:{source.id}",
            detail=(
                f"Copied {source_mode.value} ({len(source_schedule.intervals)} intervals) "
                f"to {','.join(unique_targets)}"
            ),
        )
        return CopyRecordingConfigResult(
            source_camera_id=source.id,
            recording_mode=source_mode,
            interval_count=len(source_schedule.intervals),
            updated_camera_ids=tuple(unique_targets),
            timezone_warnings=warnings,
        )

    def _resolve_updated_recording_config(
        self,
        current: CameraRecord,
        params: CameraUpdateParams,
        timezone: str,
    ) -> tuple[str, str]:
        """Resolve recording mode & schedule changes without breaking unrelated camera edits."""
        if params.recording_mode is None and params.recording_schedule is None:
            if (
                params.timezone is not None
                and current.recording_mode == RecordingMode.SCHEDULED.value
            ):
                _validate_iana_timezone(timezone)
            return current.recording_mode, current.recording_schedule_json
        target_mode = (
            params.recording_mode
            if params.recording_mode is not None
            else RecordingMode(current.recording_mode)
        )
        return _resolve_recording_config(
            target_mode,
            params.recording_schedule,
            current.recording_schedule_json,
            timezone,
        )

    def _emit_recording_transition_events(
        self,
        actor: AuthPrincipal,
        previous: CameraRecord,
        updated: CameraRecord,
        ts_utc: str,
    ) -> None:
        """Emit expected-gap timeline events when an admin disables recording deliberately."""
        if previous.enabled and not updated.enabled:
            self._event_repo.append_event(
                ts_utc=ts_utc,
                camera_id=updated.id,
                event_type=CameraEventType.CAMERA_DISABLED.value,
                detail=f"Camera disabled by {actor.username}",
            )
        elif (
            updated.enabled
            and previous.recording_mode != RecordingMode.LIVE_ONLY.value
            and updated.recording_mode == RecordingMode.LIVE_ONLY.value
        ):
            self._event_repo.append_event(
                ts_utc=ts_utc,
                camera_id=updated.id,
                event_type=CameraEventType.MODE_LIVE_ONLY.value,
                detail=f"Recording mode set to live_only by {actor.username}",
            )

    def _resolve_updated_rtsp_config(
        self,
        current: CameraRecord,
        params: CameraUpdateParams,
    ) -> tuple[str | None, str | None]:
        """Re-encrypt updated RTSP source URLs or return existing source config."""
        if params.main_rtsp_url is None and params.sub_rtsp_url is None:
            if current.driver == CameraDriver.RTSP.value and current.source_config_enc:
                existing_cfg = parse_rtsp_source_config(
                    self._vault.decrypt(current.source_config_enc)
                )
                return current.source_config_enc, existing_cfg.main_rtsp_url
            return current.source_config_enc, None
        if current.driver != CameraDriver.RTSP.value:
            raise ValidationError("RTSP URLs can only be configured on RTSP driver cameras")

        base_main = ""
        base_sub: str | None = None
        if current.source_config_enc:
            existing_cfg = parse_rtsp_source_config(self._vault.decrypt(current.source_config_enc))
            base_main = existing_cfg.main_rtsp_url
            base_sub = existing_cfg.sub_rtsp_url
        new_main = params.main_rtsp_url if params.main_rtsp_url is not None else base_main
        new_sub = params.sub_rtsp_url if params.sub_rtsp_url is not None else base_sub
        serialized = serialize_rtsp_source_config(
            RtspSourceConfig(main_rtsp_url=new_main, sub_rtsp_url=new_sub)
        )
        return self._vault.encrypt(serialized), new_main.strip()

    async def delete_camera(self, actor: AuthPrincipal, camera_id: str) -> None:
        """Delete a camera and remove its MediaMTX paths (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may delete cameras")
        cam = self.get_camera(camera_id)
        self._camera_repo.delete(camera_id)
        if self._mediamtx is not None:
            try:
                await self._mediamtx.delete_camera_paths(camera_id)
            except MediaServerError:
                pass
        await self._notify_recorder_reload()
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.delete",
            target=f"camera:{camera_id}",
            detail=f"Deleted camera {cam.name!r}",
        )

    async def pause_for_app(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        minutes: int = AppConstants.PAUSE_APP_DEFAULT_MIN,
    ) -> dict[str, object]:
        """Forward ``pause_15m`` yield request to ``nvr-recorder`` over UDS IPC."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may pause cameras")
        if minutes <= 0:
            raise ValidationError("minutes must be > 0")
        self.get_camera(camera_id)
        result = await self._call_ipc("pause_15m", {"camera_id": camera_id, "minutes": minutes})
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.pause_app",
            target=f"camera:{camera_id}",
            detail=f"Paused camera for {minutes}m",
        )
        return result

    async def resume_camera(self, actor: AuthPrincipal, camera_id: str) -> dict[str, object]:
        """Forward ``resume`` request to ``nvr-recorder`` over UDS IPC."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may resume cameras")
        self.get_camera(camera_id)
        result = await self._call_ipc("resume", {"camera_id": camera_id})
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.resume",
            target=f"camera:{camera_id}",
            detail="Resumed camera recording",
        )
        return result

    async def switch_stream(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        profile: StreamProfile,
    ) -> dict[str, object]:
        """Forward HD/SD stream switch to ``nvr-recorder`` over UDS IPC."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may switch camera streams")
        self.get_camera(camera_id)
        result = await self._call_ipc(
            "switch_stream", {"camera_id": camera_id, "stream": int(profile)}
        )
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="camera.switch_stream",
            target=f"camera:{camera_id}",
            detail=f"Switched stream profile to {profile.name}",
        )
        return result

    async def _call_ipc(self, action: str, params: dict[str, object]) -> dict[str, object]:
        """Invoke recorder UDS IPC and convert envelope failures into typed domain errors."""
        if self._ipc is None:
            raise MediaServerError("Recorder IPC bridge is not configured")
        try:
            envelope = await self._ipc.call(action, params)
        except (OSError, TimeoutError) as exc:
            raise MediaServerError(f"Recorder IPC unreachable for {action}: {exc}") from exc
        if not envelope.get("ok"):
            raise ValidationError(str(envelope.get("error", f"Recorder rejected {action}")))
        data = envelope.get("data")
        return dict(data) if isinstance(data, dict) else {}

    async def _sync_mediamtx(self, camera: CameraRecord, pull_url: str | None) -> None:
        """Hot-sync MediaMTX paths for enabled/disabled camera states cleanly."""
        if self._mediamtx is None:
            return
        try:
            if camera.enabled:
                now_utc = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)
                eff = compute_effective_state(
                    camera, None, True, now_utc, self._clock.monotonic()
                )
                await self._mediamtx.upsert_camera_paths(
                    camera.id,
                    pull_rtsp_url=pull_url,
                    segment_sec_override=camera.segment_sec_override,
                    record_enabled=eff.should_record,
                    source_on_demand=(
                        camera.driver == CameraDriver.RTSP.value and not eff.should_record
                    ),
                )
            else:
                await self._mediamtx.delete_camera_paths(camera.id)
        except MediaServerError:
            pass

    async def _notify_recorder_reload(self) -> None:
        """Ask ``nvr-recorder`` to hot-sync worker loops after camera CRUD mutations."""
        if self._ipc is None:
            return
        try:
            await self._ipc.call("reload_cameras")
        except (OSError, TimeoutError):
            pass
