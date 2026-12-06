"""Frozen Pydantic v2 DTOs for global settings, webhooks, events, and IPCam RPC.

Architectural Layer: Interface / API Contract Schemas.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import LockQuotaPolicy, WebhookKind
from app.domain.models import EventEntry
from app.services.settings_service import GlobalSettingsSnapshot


class GlobalSettingsResponse(BaseModel):
    """Frozen response representing persisted NVR global settings (webhook URL masked)."""

    model_config = ConfigDict(frozen=True)

    segment_sec: int
    retention_days: int
    max_storage_gb: float
    min_free_disk_gb: float
    lock_quota_policy: str
    timezone: str
    enable_raw_rpc: bool
    webhook_kind: str | None = None
    webhook_url_masked: str

    @classmethod
    def from_snapshot(cls, snap: GlobalSettingsSnapshot) -> GlobalSettingsResponse:
        """Convert GlobalSettingsSnapshot into API response DTO."""
        return cls(
            segment_sec=snap.segment_sec,
            retention_days=snap.retention_days,
            max_storage_gb=snap.max_storage_gb,
            min_free_disk_gb=snap.min_free_disk_gb,
            lock_quota_policy=snap.lock_quota_policy,
            timezone=snap.timezone,
            enable_raw_rpc=snap.enable_raw_rpc,
            webhook_kind=snap.webhook_kind,
            webhook_url_masked=snap.webhook_url_masked,
        )


class GlobalSettingsUpdateRequest(BaseModel):
    """Admin partial update payload for global settings and encrypted webhooks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    segment_sec: int | None = None
    retention_days: int | None = None
    max_storage_gb: float | None = None
    min_free_disk_gb: float | None = None
    lock_quota_policy: LockQuotaPolicy | None = None
    timezone: str | None = None
    enable_raw_rpc: bool | None = None
    webhook_kind: WebhookKind | None = None
    webhook_url: str | None = None
    clear_webhook: bool = False


class WebhookTestResponse(BaseModel):
    """Result returned by ``POST /api/settings/webhook/test``."""

    model_config = ConfigDict(frozen=True)

    delivered: bool


class EventEntryResponse(BaseModel):
    """Frozen DTO for operational camera/storage lifecycle events."""

    model_config = ConfigDict(frozen=True)

    id: int
    ts_utc: str
    camera_id: str | None = None
    event_type: str
    detail: str

    @classmethod
    def from_entry(cls, entry: EventEntry) -> EventEntryResponse:
        """Convert domain EventEntry into API DTO."""
        return cls(
            id=entry.id,
            ts_utc=entry.ts_utc,
            camera_id=entry.camera_id,
            event_type=entry.event_type,
            detail=entry.detail,
        )


class IpcamSettingsPatchRequest(BaseModel):
    """Admin IPCam 2.1.0 settings mutation request with destructive confirmation guard."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ipcam: dict[str, object] = Field(default_factory=dict)
    confirm_destructive: bool = False


class RawRpcRequest(BaseModel):
    """Gated admin raw IPCam JSON RPC request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    body: dict[str, object] = Field(default_factory=dict)
    confirm_destructive: bool = False
