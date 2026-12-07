"""Frozen Pydantic v2 request/response DTOs for camera CRUD and live stream controls.

Architectural Layer: Interface / API Contract Schemas.
Security Invariant: Password fields are always masked (``••••••••``) and RTSP URLs redacted.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

from app.config import AppConstants
from app.domain.enums import CameraDriver, NetworkScope, RecordingMode, StreamProfile
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord
from app.domain.schedule import ScheduleInterval, parse_schedule_json
from app.services.vault import mask_secret


class ScheduleIntervalDto(BaseModel):
    """Frozen API DTO representing one 5-minute-aligned recurring schedule window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    start_min: int
    end_min: int
    days: list[int]
    kind: str = AppConstants.SCHEDULE_DEFAULT_KIND

    def to_domain(self) -> ScheduleInterval:
        """Convert API DTO into domain ``ScheduleInterval`` for canonical validation."""
        return ScheduleInterval(
            id=self.id,
            start_min=self.start_min,
            end_min=self.end_min,
            days=tuple(self.days),
            kind=self.kind,
        )

    @classmethod
    def from_domain(cls, interval: ScheduleInterval) -> ScheduleIntervalDto:
        """Convert validated domain ``ScheduleInterval`` into frozen API DTO."""
        return cls(
            id=interval.id,
            start_min=interval.start_min,
            end_min=interval.end_min,
            days=list(interval.days),
            kind=interval.kind,
        )


class ScheduleValidateRequest(BaseModel):
    """Request payload for canonical backend schedule validation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    intervals: list[ScheduleIntervalDto] = Field(default_factory=list)


class ScheduleValidateResponse(BaseModel):
    """Validation outcome from ``POST /api/cameras/validate-schedule``."""

    model_config = ConfigDict(frozen=True)

    valid: bool
    error: str | None = None
    intervals: list[ScheduleIntervalDto] = Field(default_factory=list)
    total_hours_per_week: float = 0.0


class CameraCopyRecordingConfigRequest(BaseModel):
    """Admin request payload to atomically copy mode & schedule onto target cameras."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_camera_ids: list[str]


class CameraCopyRecordingConfigResponse(BaseModel):
    """Summary returned after copying recording mode & schedule to target cameras."""

    model_config = ConfigDict(frozen=True)

    source_camera_id: str
    recording_mode: RecordingMode
    interval_count: int
    updated_camera_ids: list[str]
    timezone_warnings: list[str] = Field(default_factory=list)


class CameraCreateRequest(BaseModel):
    """Admin request payload to register a KP2P or local RTSP camera."""

    model_config = ConfigDict(frozen=True, extra="forbid")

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
    recording_schedule: list[ScheduleIntervalDto] = Field(default_factory=list)


class CameraUpdateRequest(BaseModel):
    """Admin partial update payload for an existing camera."""

    model_config = ConfigDict(frozen=True, extra="forbid")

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
    recording_schedule: list[ScheduleIntervalDto] | None = None


class CameraPauseRequest(BaseModel):
    """Request to temporarily yield a 4G camera slot to the mobile app."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    minutes: int = AppConstants.PAUSE_APP_DEFAULT_MIN


class CameraStreamSwitchRequest(BaseModel):
    """Request to toggle live stream quality between Main HD (0) and Sub SD (1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stream: StreamProfile


class CameraResponse(BaseModel):
    """Frozen OpenAPI CameraResponse DTO with strictly masked credentials."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    device_id: str
    channel: int
    username: str
    password_masked: str
    relay_mode: str
    default_stream: int
    record_audio: bool
    auto_revert_min: int
    monthly_cap_gb: float | None = None
    retention_days_override: int | None = None
    segment_sec_override: int | None = None
    timezone: str
    timezone_confirmed: bool = False
    enabled: bool
    last_seen_at: str | None = None
    paused_until_utc: str | None = None
    last_error_code: str | None = None
    driver: str
    provider_account_id: str | None = None
    network_scope: str
    main_rtsp_url_masked: str | None = None
    sub_rtsp_url_masked: str | None = None
    capabilities: dict[str, object] | None = None
    recording_mode: str = RecordingMode.CONTINUOUS.value
    recording_schedule: list[ScheduleIntervalDto] = Field(default_factory=list)

    @staticmethod
    def _parse_public_schedule(raw_json: str) -> list[ScheduleIntervalDto]:
        """Parse persisted schedule JSON into DTOs, degrading safely to [] on corrupt DB text."""
        try:
            schedule = parse_schedule_json(raw_json)
        except ValidationError:
            return []
        return [ScheduleIntervalDto.from_domain(item) for item in schedule.intervals]

    @staticmethod
    def _parse_public_capabilities(raw_json: str | None) -> dict[str, object] | None:
        """Extract public CapabilitySet and cached LED state from ``capabilities_json``."""
        if not raw_json:
            return None
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        public: dict[str, object] = {
            k: v for k, v in parsed.items() if k not in {"_cached_settings", "_probed_at_utc"}
        }
        cached_settings = parsed.get("_cached_settings")
        if isinstance(cached_settings, dict):
            ipcam = cached_settings.get("IPCam")
            if isinstance(ipcam, dict):
                v2 = ipcam.get("V2")
                if isinstance(v2, dict):
                    light_ctrl = v2.get("R/LightManCtrl")
                    if isinstance(light_ctrl, dict) and "Operate" in light_ctrl:
                        public["led_enabled"] = str(light_ctrl["Operate"]).upper() == "ON"
                light = ipcam.get("Light")
                if "led_enabled" not in public and isinstance(light, dict) and "LedEnabled" in light:
                    public["led_enabled"] = bool(light["LedEnabled"])
        return public or None

    @classmethod
    def from_record(
        cls,
        cam: CameraRecord,
        main_rtsp_masked: str | None = None,
        sub_rtsp_masked: str | None = None,
    ) -> CameraResponse:
        """Convert domain CameraRecord into secret-masked API DTO."""
        return cls(
            id=cam.id,
            name=cam.name,
            device_id=cam.device_id,
            channel=cam.channel,
            username=cam.username,
            password_masked=mask_secret(cam.password_enc),
            relay_mode=cam.relay_mode,
            default_stream=cam.default_stream,
            record_audio=cam.record_audio,
            auto_revert_min=cam.auto_revert_min,
            monthly_cap_gb=cam.monthly_cap_gb,
            retention_days_override=cam.retention_days_override,
            segment_sec_override=cam.segment_sec_override,
            timezone=cam.timezone,
            timezone_confirmed=cam.timezone_confirmed,
            enabled=cam.enabled,
            last_seen_at=cam.last_seen_at,
            paused_until_utc=cam.paused_until_utc,
            last_error_code=cam.last_error_code,
            driver=cam.driver,
            provider_account_id=cam.provider_account_id,
            network_scope=cam.network_scope,
            main_rtsp_url_masked=main_rtsp_masked,
            sub_rtsp_url_masked=sub_rtsp_masked,
            capabilities=cls._parse_public_capabilities(cam.capabilities_json),
            recording_mode=cam.recording_mode,
            recording_schedule=cls._parse_public_schedule(cam.recording_schedule_json),
        )


class CameraActionResponse(BaseModel):
    """Response returned by runtime recorder control actions (pause/resume/switch)."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    action: str
    result: dict[str, object]
