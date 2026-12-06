"""Multi-provider discovery, opt-in vaulted account persistence, and camera import service.

Architectural Layer: Application Service (Provider Composition).
Security Invariant: Cloud account passwords are NEVER stored unless the user explicitly opts
in (``save_credentials=True``) on a supporting provider, and are then sealed with AES-256-GCM.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from app.config import AppConstants
from app.domain.enums import (
    CameraDriver,
    NetworkScope,
    RelayMode,
    StreamProfile,
    UserRole,
)
from app.domain.errors import (
    AuthorizationError,
    MediaServerError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    ProviderAccountRepository,
    RecorderIpcClient,
    SecretVault,
)
from app.domain.models import (
    AuthPrincipal,
    CameraRecord,
    DiscoveredCamera,
    ProviderAccountRecord,
    ProviderDescriptor,
    RtspSourceConfig,
)
from app.services.mediamtx_manager import MediaMtxControlClient
from app.services.providers.registry import CameraProviderRegistry
from app.services.providers.rtsp_provider import (
    parse_rtsp_source_config,
    serialize_rtsp_source_config,
)
from app.services.retention_reaper import SystemClock

_CAMERA_ID_HEX_LEN = 12


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 string."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_source_config_enc(
    discovered: DiscoveredCamera,
    vault: SecretVault,
) -> tuple[str | None, str | None]:
    """Encrypt optional RTSP source_config and return ``(encrypted_json, main_rtsp_url)``."""
    if not discovered.source_config:
        return None, None
    main_url = discovered.source_config.get("main_rtsp_url", "")
    sub_url = discovered.source_config.get("sub_rtsp_url")
    transport = discovered.source_config.get(
        "transport", AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT
    )
    serialized = serialize_rtsp_source_config(
        RtspSourceConfig(main_rtsp_url=main_url, sub_rtsp_url=sub_url, transport=transport)
    )
    return vault.encrypt(serialized), main_url


class ProviderService:
    """Coordinates multi-provider discovery, account sync, and camera onboarding."""

    def __init__(
        self,
        registry: CameraProviderRegistry,
        provider_repo: ProviderAccountRepository,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        vault: SecretVault,
        mediamtx: MediaMtxControlClient | None = None,
        ipc_client: RecorderIpcClient | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._registry = registry
        self._provider_repo = provider_repo
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._vault = vault
        self._mediamtx = mediamtx
        self._ipc = ipc_client
        self._clock = clock or SystemClock()

    def list_catalog(self) -> list[ProviderDescriptor]:
        """Return all installed camera provider descriptors for dynamic UI rendering."""
        return self._registry.list_descriptors()

    def list_accounts(self) -> list[ProviderAccountRecord]:
        """Return all configured provider accounts (credentials never decrypted here)."""
        return self._provider_repo.list_all()

    async def discover(
        self,
        provider_id: str,
        inputs: dict[str, str],
    ) -> list[DiscoveredCamera]:
        """Transiently discover cameras from ``provider_id`` without persisting credentials."""
        plugin = self._registry.get(provider_id)
        return await plugin.discover_cameras(inputs)

    async def _upsert_discovered_cameras(
        self,
        discovered: list[DiscoveredCamera],
        account_id: str | None,
    ) -> list[CameraRecord]:
        """Persist discovered cameras while preserving IDs and overrides on re-import."""
        existing_map = {(c.device_id, c.channel): c for c in self._camera_repo.list_all()}
        saved: list[CameraRecord] = []
        for item in discovered:
            existing = existing_map.get((item.numeric_id, 0))
            cam_id = existing.id if existing is not None else uuid.uuid4().hex[:_CAMERA_ID_HEX_LEN]
            source_enc, main_rtsp = _extract_source_config_enc(item, self._vault)
            is_lan = item.network_scope == NetworkScope.LAN.value
            default_stream = (
                existing.default_stream
                if existing is not None
                else int(StreamProfile.MAIN_HD if is_lan else StreamProfile.SUB_SD)
            )
            relay_mode = RelayMode.LAN_SOUP.value if is_lan else RelayMode.CLOUD_TCP.value
            record = CameraRecord(
                id=cam_id,
                name=item.nickname or item.numeric_id,
                device_id=item.numeric_id,
                channel=0,
                username=item.device_user,
                password_enc=self._vault.encrypt(item.device_password),
                relay_mode=relay_mode,
                default_stream=default_stream,
                record_audio=existing.record_audio if existing is not None else True,
                auto_revert_min=(
                    existing.auto_revert_min
                    if existing is not None
                    else AppConstants.AUTO_REVERT_DEFAULT_MIN
                ),
                monthly_cap_gb=existing.monthly_cap_gb if existing is not None else None,
                retention_days_override=(
                    existing.retention_days_override if existing is not None else None
                ),
                segment_sec_override=(
                    existing.segment_sec_override if existing is not None else None
                ),
                timezone=existing.timezone if existing is not None else "UTC",
                enabled=existing.enabled if existing is not None else True,
                driver=item.driver,
                provider_account_id=account_id,
                source_config_enc=source_enc,
                network_scope=item.network_scope,
            )
            self._camera_repo.upsert(record)
            saved.append(record)
            await self._sync_mediamtx_best_effort(record, main_rtsp)
        return saved

    async def _sync_mediamtx_best_effort(
        self,
        camera: CameraRecord,
        pull_rtsp_url: str | None,
    ) -> None:
        """Register camera paths with MediaMTX when available without failing DB onboarding."""
        if self._mediamtx is None or not camera.enabled:
            return
        resolved_pull = pull_rtsp_url
        if (
            resolved_pull is None
            and camera.driver == CameraDriver.RTSP.value
            and camera.source_config_enc
        ):
            cfg = parse_rtsp_source_config(self._vault.decrypt(camera.source_config_enc))
            resolved_pull = cfg.main_rtsp_url
        try:
            await self._mediamtx.upsert_camera_paths(
                camera.id,
                pull_rtsp_url=resolved_pull,
                segment_sec_override=camera.segment_sec_override,
            )
        except MediaServerError:
            pass

    async def _notify_recorder_reload(self) -> None:
        """Ask ``nvr-recorder`` to hot-sync worker loops for newly imported cameras."""
        if self._ipc is None:
            return
        try:
            await self._ipc.call("reload_cameras")
        except (OSError, TimeoutError):
            pass

    async def import_from_provider(
        self,
        actor: AuthPrincipal,
        provider_id: str,
        inputs: dict[str, str],
        display_name: str = "",
        account_label: str = "",
        save_credentials: bool = False,
        selected_device_ids: list[str] | None = None,
    ) -> tuple[ProviderAccountRecord, list[CameraRecord]]:
        """Discover and import cameras from any registered provider with opt-in vaulted creds."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may import cameras")
        plugin = self._registry.get(provider_id)
        clean_inputs = plugin.validate_inputs(inputs)
        if save_credentials and not plugin.descriptor.supports_saved_credentials:
            raise ValidationError(
                f"Provider {provider_id!r} does not support saving account credentials"
            )

        discovered = await plugin.discover_cameras(clean_inputs)
        if selected_device_ids is not None:
            wanted = {d.strip() for d in selected_device_ids if d.strip()}
            discovered = [
                cam
                for cam in discovered
                if cam.numeric_id in wanted or cam.esee_id in wanted
            ]

        now_iso = _utc_iso(self._clock.now_epoch_sec())
        cred_enc = (
            self._vault.encrypt(json.dumps(clean_inputs, separators=(",", ":"), sort_keys=True))
            if save_credentials
            else None
        )
        resolved_name = display_name.strip() or plugin.descriptor.display_name
        resolved_label = account_label.strip() or clean_inputs.get("account", "")
        account = ProviderAccountRecord(
            id=uuid.uuid4().hex,
            provider_type=plugin.descriptor.provider_id,
            display_name=resolved_name,
            account_label=resolved_label,
            credentials_enc=cred_enc,
            last_sync_at=now_iso,
            enabled=True,
            created_at=now_iso,
        )
        self._provider_repo.upsert(account)
        imported = await self._upsert_discovered_cameras(discovered, account.id)
        await self._notify_recorder_reload()
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="provider.import",
            target=f"provider_account:{account.id}",
            detail=(
                f"Imported {len(imported)} camera(s) via {plugin.descriptor.provider_id} "
                f"(saved_credentials={save_credentials})"
            ),
        )
        return account, imported

    async def resync_account(
        self,
        actor: AuthPrincipal,
        account_id: str,
        one_time_inputs: dict[str, str] | None = None,
    ) -> tuple[ProviderAccountRecord, list[CameraRecord]]:
        """Re-sync cameras for a configured provider account using saved or one-time inputs."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may re-sync provider accounts")
        account = self._provider_repo.get_by_id(account_id)
        if account is None:
            raise ResourceNotFoundError(f"Provider account {account_id!r} not found")
        plugin = self._registry.get(account.provider_type)
        if not plugin.descriptor.supports_resync:
            raise ValidationError(f"Provider {account.provider_type!r} does not support re-sync")

        if one_time_inputs:
            resolved_inputs = dict(one_time_inputs)
        elif account.credentials_enc is not None:
            decoded = json.loads(self._vault.decrypt(account.credentials_enc))
            if not isinstance(decoded, dict):
                raise ValidationError("Stored provider credentials payload is malformed")
            resolved_inputs = {str(k): str(v) for k, v in decoded.items()}
        else:
            raise ValidationError(
                "Account has no saved credentials; provide one-time credentials to re-sync"
            )

        discovered = await plugin.discover_cameras(resolved_inputs)
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        imported = await self._upsert_discovered_cameras(discovered, account.id)
        await self._notify_recorder_reload()
        self._provider_repo.mark_synced(account.id, now_iso)
        updated = self._provider_repo.get_by_id(account.id)
        assert updated is not None
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="provider.resync",
            target=f"provider_account:{account.id}",
            detail=f"Re-synced {len(imported)} camera(s) via {account.provider_type}",
        )
        return updated, imported

    def delete_account(self, actor: AuthPrincipal, account_id: str) -> None:
        """Delete a configured provider account (linked cameras remain detached)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may delete provider accounts")
        if not self._provider_repo.delete(account_id):
            raise ResourceNotFoundError(f"Provider account {account_id!r} not found")
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="provider.delete_account",
            target=f"provider_account:{account_id}",
            detail=f"Deleted provider account {account_id!r}",
        )
