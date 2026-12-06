"""Global NVR settings, encrypted webhook test, and immutable audit log router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.schemas.settings import (
    GlobalSettingsResponse,
    GlobalSettingsUpdateRequest,
    WebhookTestResponse,
)
from app.schemas.system import AuditEntryResponse
from app.services.settings_service import GlobalSettingsUpdate
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings", response_model=GlobalSettingsResponse)
async def get_settings(
    container: ContainerDep,
    _actor: PrincipalDep,
) -> GlobalSettingsResponse:
    """Return global NVR settings with strictly masked webhook credentials."""
    return GlobalSettingsResponse.from_snapshot(container.settings_service.get_settings())


@router.patch("/settings", response_model=GlobalSettingsResponse)
async def update_settings(
    payload: GlobalSettingsUpdateRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> GlobalSettingsResponse:
    """Update global retention, segment duration, timezone, raw-RPC gate, or webhook."""
    snap = container.settings_service.update_settings(
        actor=actor,
        patch=GlobalSettingsUpdate(
            segment_sec=payload.segment_sec,
            retention_days=payload.retention_days,
            max_storage_gb=payload.max_storage_gb,
            min_free_disk_gb=payload.min_free_disk_gb,
            lock_quota_policy=payload.lock_quota_policy,
            timezone=payload.timezone,
            enable_raw_rpc=payload.enable_raw_rpc,
            webhook_kind=payload.webhook_kind,
            webhook_url=payload.webhook_url,
            clear_webhook=payload.clear_webhook,
        ),
    )
    return GlobalSettingsResponse.from_snapshot(snap)


@router.post("/settings/webhook/test", response_model=WebhookTestResponse)
async def test_webhook(
    container: ContainerDep,
    actor: AdminDep,
) -> WebhookTestResponse:
    """Send a synthetic test alert to the configured webhook target (admin-only)."""
    delivered = await container.settings_service.test_webhook(actor)
    return WebhookTestResponse(delivered=delivered)


@router.get("/audit-log", response_model=list[AuditEntryResponse])
async def list_audit_log(
    container: ContainerDep,
    actor: AdminDep,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[AuditEntryResponse]:
    """Return newest immutable security audit entries (admin-only)."""
    entries = container.settings_service.list_audit_log(actor, limit=limit)
    return [AuditEntryResponse.from_entry(e) for e in entries]
