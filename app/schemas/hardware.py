"""Frozen Pydantic v2 DTOs for Rev 4 hardware settings, FieldResult, actions, and time sync.

Architectural Layer: Interface / API Contract Schemas.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import FieldStatus


class FieldResultDto(BaseModel):
    """Per-field write-then-verify outcome returned in PATCH hardware responses."""

    model_config = ConfigDict(frozen=True)

    key: str
    status: FieldStatus
    value: object | None = None
    detail: str | None = None


class HwFieldStateDto(BaseModel):
    """Backend-resolved hardware field descriptor and current value rendered by Tab 2."""

    model_config = ConfigDict(frozen=True)

    key: str
    section: str
    label: str
    value: object | None = None
    allowed: dict[str, object] | None = None
    writable: bool
    apply: str
    risk: str
    min_role: str
    supported: bool = True


class HwActionDescriptorDto(BaseModel):
    """Backend-resolved non-field hardware action metadata."""

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    min_role: str
    requires_confirm_token: str | None = None
    expected_offline_sec: float
    estimated_pause_sec: int = 0
    risk: str
    idempotent: bool


class HardwareStateResponse(BaseModel):
    """Canonical Tab 2 hardware state DTO (cache-honest, RBAC-projected, versioned)."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    never_probed: bool
    cached: bool
    settings_version: int
    fetched_at: str | None = None
    capability_model: str | None = None
    device_model: str | None = None
    firmware_version: str | None = None
    supported_for_edit: bool
    read_only_notice: str | None = None
    mac_address: str | None = None
    carrier_or_local_ip: str | None = None
    signal_strength: int | None = None
    signal_as_of_utc: str | None = None
    tf_card_status: str | None = None
    network_mode_options: list[str] = Field(default_factory=list)
    capabilities: dict[str, object] = Field(default_factory=dict)
    clock_drift_sec: float | None = None
    clock_drift_warn: bool = False
    pending_reboot_fields: dict[str, object] = Field(default_factory=dict)
    reboot_verifications: list[FieldResultDto] = Field(default_factory=list)
    fields: list[HwFieldStateDto] = Field(default_factory=list)
    actions: list[HwActionDescriptorDto] = Field(default_factory=list)


class HardwarePatchRequest(BaseModel):
    """Strict Rev 4 PATCH payload requiring optimistic concurrency version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_version: int = Field(ge=0)
    fields: dict[str, object] = Field(default_factory=dict)
    confirm_reboot: bool = False


class HardwarePatchResponse(BaseModel):
    """Structured per-field response returned with HTTP 200 or 202 (PENDING_REBOOT)."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    settings_version: int
    pending_reboot: bool = False
    results: list[FieldResultDto]


class HardwareActionRequest(BaseModel):
    """Typed request body for ``POST /api/cameras/{id}/hardware/actions/{action_key}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    confirm: str | None = None
    sections: list[str] = Field(default_factory=list)


class HardwareActionResponse(BaseModel):
    """Typed outcome of executing one ``HwAction``."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    action: str
    status: FieldStatus
    detail: str | None = None
    expected_offline_until_utc: str | None = None
    data: dict[str, object] = Field(default_factory=dict)


class SyncTimeResponse(BaseModel):
    """Typed response returned by ``POST /api/cameras/{id}/sync-time``."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    status: FieldStatus
    ntp_verified: bool
    ntp_source: str
    ntp_offset_sec: float | None = None
    ntp_detail: str
    applied_tz_code: int | None = None
    applied_utc: str | None = None
    detail: str | None = None
