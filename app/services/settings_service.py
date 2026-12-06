"""Global NVR settings, encrypted webhook testing, audit queries, and snapshot capture.

Architectural Layer: Application Service.
Security Invariant: Webhook URLs are encrypted at rest via SecretVault and always masked in
API responses; only administrators may read audit logs or mutate global configuration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import CameraEventType, LockQuotaPolicy, UserRole, WebhookKind
from app.domain.errors import (
    AuthorizationError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    MediaTranscoder,
    SecretVault,
    SettingsRepository,
)
from app.domain.models import AlertMessage, AuditEntry, AuthPrincipal, EventEntry, WebhookTarget
from app.services.mediamtx_manager import build_rtsp_url, validate_segment_duration_sec
from app.services.retention_reaper import SystemClock
from app.services.vault import mask_secret
from app.services.webhook_notifier import WebhookNotifier, validate_webhook_url

_MAX_QUERY_LIMIT = 500


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 timestamp."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class GlobalSettingsSnapshot:
    """Immutable view of global NVR configuration with masked webhook secret."""

    segment_sec: int = AppConstants.DEFAULT_SEGMENT_SEC
    retention_days: int = AppConstants.DEFAULT_RETENTION_DAYS
    max_storage_gb: float = AppConstants.RETENTION_DEFAULT_MAX_STORAGE_GB
    min_free_disk_gb: float = float(AppConstants.MIN_FREE_DISK_GB)
    lock_quota_policy: str = LockQuotaPolicy.BLOCK_NEW_LOCKS.value
    timezone: str = "UTC"
    enable_raw_rpc: bool = False
    webhook_kind: str | None = None
    webhook_url_masked: str = ""


@dataclass(frozen=True, slots=True)
class GlobalSettingsUpdate:
    """Partial update bundle for mutating global NVR settings."""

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


class SettingsService:
    """Manages persistent global settings, webhooks, audit logs, events, and snapshots."""

    def __init__(
        self,
        settings_repo: SettingsRepository,
        event_repo: EventRepository,
        camera_repo: CameraRepository,
        vault: SecretVault,
        notifier: WebhookNotifier,
        transcoder: MediaTranscoder,
        snapshots_dir: Path,
        mediamtx_internal_password: str,
        clock: Clock | None = None,
    ) -> None:
        self._settings_repo = settings_repo
        self._event_repo = event_repo
        self._camera_repo = camera_repo
        self._vault = vault
        self._notifier = notifier
        self._transcoder = transcoder
        self._snapshots_dir = snapshots_dir
        self._mtx_password = mediamtx_internal_password
        self._clock = clock or SystemClock()

    def get_settings(self) -> GlobalSettingsSnapshot:
        """Load global configuration with defaults and masked webhook URL."""
        raw_global = self._settings_repo.get_setting(AppConstants.SETTINGS_KEY_GLOBAL)
        data: dict[str, object] = {}
        if raw_global:
            try:
                parsed = json.loads(raw_global)
                if isinstance(parsed, dict):
                    data = parsed
            except json.JSONDecodeError:
                data = {}

        webhook_enc = self._settings_repo.get_setting(AppConstants.SETTINGS_KEY_WEBHOOK_URL)
        webhook_kind = self._settings_repo.get_setting(AppConstants.SETTINGS_KEY_WEBHOOK_KIND)
        return GlobalSettingsSnapshot(
            segment_sec=int(str(data.get("segment_sec", AppConstants.DEFAULT_SEGMENT_SEC))),
            retention_days=int(
                str(data.get("retention_days", AppConstants.DEFAULT_RETENTION_DAYS))
            ),
            max_storage_gb=float(
                str(data.get("max_storage_gb", AppConstants.RETENTION_DEFAULT_MAX_STORAGE_GB))
            ),
            min_free_disk_gb=float(str(data.get("min_free_disk_gb", AppConstants.MIN_FREE_DISK_GB))),
            lock_quota_policy=str(
                data.get("lock_quota_policy", LockQuotaPolicy.BLOCK_NEW_LOCKS.value)
            ),
            timezone=str(data.get("timezone", "UTC")),
            enable_raw_rpc=bool(data.get("enable_raw_rpc", False)),
            webhook_kind=webhook_kind if webhook_enc else None,
            webhook_url_masked=mask_secret(webhook_enc),
        )

    def update_settings(
        self,
        actor: AuthPrincipal,
        patch: GlobalSettingsUpdate,
    ) -> GlobalSettingsSnapshot:
        """Validate and persist global settings and encrypted webhook target (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may update global settings")

        current = self.get_settings()
        seg_sec = (
            validate_segment_duration_sec(patch.segment_sec)
            if patch.segment_sec is not None
            else current.segment_sec
        )
        ret_days = (
            patch.retention_days if patch.retention_days is not None else current.retention_days
        )
        if ret_days < 1:
            raise ValidationError("retention_days must be >= 1")
        max_gb = (
            patch.max_storage_gb if patch.max_storage_gb is not None else current.max_storage_gb
        )
        if max_gb < 0.0:
            raise ValidationError("max_storage_gb must be >= 0")
        min_free = (
            patch.min_free_disk_gb
            if patch.min_free_disk_gb is not None
            else current.min_free_disk_gb
        )
        if min_free < 0.0:
            raise ValidationError("min_free_disk_gb must be >= 0")

        policy = (
            patch.lock_quota_policy.value
            if patch.lock_quota_policy is not None
            else current.lock_quota_policy
        )
        tz = (patch.timezone.strip() or "UTC") if patch.timezone is not None else current.timezone
        raw_rpc = (
            patch.enable_raw_rpc if patch.enable_raw_rpc is not None else current.enable_raw_rpc
        )

        now_iso = _utc_iso(self._clock.now_epoch_sec())
        payload = {
            "segment_sec": seg_sec,
            "retention_days": ret_days,
            "max_storage_gb": max_gb,
            "min_free_disk_gb": min_free,
            "lock_quota_policy": policy,
            "timezone": tz,
            "enable_raw_rpc": raw_rpc,
        }
        self._settings_repo.set_setting(
            AppConstants.SETTINGS_KEY_GLOBAL,
            json.dumps(payload, separators=(",", ":"), sort_keys=True),
            now_iso,
        )

        if patch.clear_webhook:
            self._settings_repo.set_setting(AppConstants.SETTINGS_KEY_WEBHOOK_URL, "", now_iso)
            self._settings_repo.set_setting(AppConstants.SETTINGS_KEY_WEBHOOK_KIND, "", now_iso)
        elif patch.webhook_url is not None:
            valid_url = validate_webhook_url(patch.webhook_url)
            kind = (patch.webhook_kind or WebhookKind.GENERIC_JSON).value
            self._settings_repo.set_setting(
                AppConstants.SETTINGS_KEY_WEBHOOK_URL,
                self._vault.encrypt(valid_url),
                now_iso,
            )
            self._settings_repo.set_setting(AppConstants.SETTINGS_KEY_WEBHOOK_KIND, kind, now_iso)
        elif patch.webhook_kind is not None:
            self._settings_repo.set_setting(
                AppConstants.SETTINGS_KEY_WEBHOOK_KIND,
                patch.webhook_kind.value,
                now_iso,
            )

        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="settings.update",
            target="global",
            detail=f"Updated global settings (segment_sec={seg_sec}, retention_days={ret_days})",
        )
        return self.get_settings()

    async def test_webhook(self, actor: AuthPrincipal) -> bool:
        """Dispatch a synthetic test notification to the configured webhook (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may trigger test webhooks")
        webhook_enc = self._settings_repo.get_setting(AppConstants.SETTINGS_KEY_WEBHOOK_URL)
        if not webhook_enc:
            raise ValidationError("No webhook URL is configured")
        kind_raw = (
            self._settings_repo.get_setting(AppConstants.SETTINGS_KEY_WEBHOOK_KIND)
            or WebhookKind.GENERIC_JSON.value
        )
        target = WebhookTarget(kind=WebhookKind(kind_raw), url=self._vault.decrypt(webhook_enc))
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        alert = AlertMessage(
            event_type=CameraEventType.ONLINE.value,
            title="NVR-Forge Test Alert",
            body="Webhook delivery verified from NVR-Forge settings.",
            severity="info",
            ts_utc=now_iso,
        )
        result = await self._notifier.notify(target, alert, force=True)
        delivered = result.sent
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="settings.test_webhook",
            target=f"webhook:{target.kind.value}",
            detail=f"Webhook test delivered={delivered}",
        )
        return delivered

    def list_audit_log(self, actor: AuthPrincipal, limit: int = 100) -> list[AuditEntry]:
        """Return newest immutable audit entries (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may view the audit log")
        clamped = max(1, min(limit, _MAX_QUERY_LIMIT))
        return self._event_repo.list_audit(limit=clamped)

    def list_events(self, camera_id: str | None = None, limit: int = 100) -> list[EventEntry]:
        """Return newest operational events optionally filtered by camera_id."""
        clamped = max(1, min(limit, _MAX_QUERY_LIMIT))
        return self._event_repo.list_events(camera_id=camera_id, limit=clamped)

    async def capture_snapshot(self, camera_id: str) -> Path:
        """Capture one JPEG frame from loopback MediaMTX RTSP and cache under snapshots_dir."""
        cam = self._camera_repo.get_by_id(camera_id)
        if cam is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{cam.id}"
        rtsp_url = build_rtsp_url(
            raw_path,
            username=AppConstants.MEDIAMTX_INTERNAL_USER,
            password=self._mtx_password,
        )
        dst = self._snapshots_dir / f"{raw_path}.jpg"
        await self._transcoder.capture_snapshot(rtsp_url, dst)
        self._camera_repo.update_runtime_state(
            cam.id,
            paused_until_utc=cam.paused_until_utc,
            last_error_code=cam.last_error_code,
            last_snapshot_path=str(dst),
        )
        return dst
