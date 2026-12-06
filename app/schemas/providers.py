"""Frozen Pydantic v2 request/response DTOs for multi-provider discovery & onboarding.

Architectural Layer: Interface / API Contract Schemas.
Security Invariant: Provider responses never echo plaintext credentials or device passwords.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import CameraDriver, NetworkScope, ProviderCategory, ProviderFieldKind
from app.domain.models import (
    DiscoveredCamera,
    ProviderAccountRecord,
    ProviderDescriptor,
    ProviderFieldSpec,
)
from app.schemas.cameras import CameraResponse


class ProviderFieldSchema(BaseModel):
    """Declarative input field specification rendered dynamically by the UI."""

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    kind: ProviderFieldKind
    required: bool
    secret: bool
    placeholder: str
    help_text: str

    @classmethod
    def from_spec(cls, spec: ProviderFieldSpec) -> ProviderFieldSchema:
        """Convert domain ProviderFieldSpec to API DTO."""
        return cls(
            key=spec.key,
            label=spec.label,
            kind=spec.kind,
            required=spec.required,
            secret=spec.secret,
            placeholder=spec.placeholder,
            help_text=spec.help_text,
        )


class ProviderDescriptorResponse(BaseModel):
    """Static metadata describing one installed camera provider plugin."""

    model_config = ConfigDict(frozen=True)

    provider_id: str
    display_name: str
    category: ProviderCategory
    driver: CameraDriver
    network_scope: NetworkScope
    description: str
    supports_resync: bool
    supports_saved_credentials: bool
    fields: list[ProviderFieldSchema]

    @classmethod
    def from_descriptor(cls, desc: ProviderDescriptor) -> ProviderDescriptorResponse:
        """Convert domain ProviderDescriptor into API DTO."""
        return cls(
            provider_id=desc.provider_id,
            display_name=desc.display_name,
            category=desc.category,
            driver=desc.driver,
            network_scope=desc.network_scope,
            description=desc.description,
            supports_resync=desc.supports_resync,
            supports_saved_credentials=desc.supports_saved_credentials,
            fields=[ProviderFieldSchema.from_spec(f) for f in desc.fields],
        )


class ProviderDiscoverRequest(BaseModel):
    """Transient camera discovery payload (credentials never persisted)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str
    inputs: dict[str, str] = Field(default_factory=dict)


class DiscoveredCameraPreview(BaseModel):
    """Safe preview of a discovered camera omitting plaintext device password."""

    model_config = ConfigDict(frozen=True)

    esee_id: str
    numeric_id: str
    nickname: str
    device_user: str
    channel_count: int
    device_type: str
    status: int
    driver: str
    network_scope: str

    @classmethod
    def from_discovered(cls, cam: DiscoveredCamera) -> DiscoveredCameraPreview:
        """Convert DiscoveredCamera into secret-free preview DTO."""
        return cls(
            esee_id=cam.esee_id,
            numeric_id=cam.numeric_id,
            nickname=cam.nickname,
            device_user=cam.device_user,
            channel_count=cam.channel_count,
            device_type=cam.device_type,
            status=cam.status,
            driver=cam.driver,
            network_scope=cam.network_scope,
        )


class ProviderImportRequest(BaseModel):
    """Import cameras from any provider with opt-in encrypted credential storage."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str
    inputs: dict[str, str] = Field(default_factory=dict)
    display_name: str = ""
    account_label: str = ""
    save_credentials: bool = False
    selected_device_ids: list[str] | None = None


class TrueCloudImportRequest(BaseModel):
    """Convenience request matching ``POST /api/cameras/import-truecloud``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account: str
    password: str
    display_name: str = ""
    save_credentials: bool = False
    selected_device_ids: list[str] | None = None


class ProviderResyncRequest(BaseModel):
    """Optional one-time credentials for re-syncing an account without saved credentials."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    inputs: dict[str, str] | None = None


class ProviderAccountResponse(BaseModel):
    """Safe persisted provider account metadata (never leaks encrypted credentials)."""

    model_config = ConfigDict(frozen=True)

    id: str
    provider_type: str
    display_name: str
    account_label: str
    has_saved_credentials: bool
    last_sync_at: str | None = None
    enabled: bool
    created_at: str

    @classmethod
    def from_record(cls, rec: ProviderAccountRecord) -> ProviderAccountResponse:
        """Convert domain ProviderAccountRecord into safe API DTO."""
        return cls(
            id=rec.id,
            provider_type=rec.provider_type,
            display_name=rec.display_name,
            account_label=rec.account_label,
            has_saved_credentials=rec.credentials_enc is not None,
            last_sync_at=rec.last_sync_at,
            enabled=rec.enabled,
            created_at=rec.created_at,
        )


class ProviderImportResponse(BaseModel):
    """Result of importing or re-syncing cameras from a provider."""

    model_config = ConfigDict(frozen=True)

    account: ProviderAccountResponse
    cameras: list[CameraResponse]
