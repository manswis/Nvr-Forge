"""TrueCloud OpenAPI provider plugin wrapping TrueCloudImporter.

Architectural Layer: Application Service (Provider Plugin).
"""

from __future__ import annotations

from app.config import AppConstants
from app.domain.enums import (
    CameraDriver,
    NetworkScope,
    ProviderCategory,
    ProviderFieldKind,
)
from app.domain.errors import ValidationError
from app.domain.models import (
    DiscoveredCamera,
    ProviderDescriptor,
    ProviderFieldSpec,
)
from app.services.truecloud_auth import TrueCloudImporter

_TRUECLOUD_DESCRIPTOR = ProviderDescriptor(
    provider_id=AppConstants.PROVIDER_ID_TRUECLOUD,
    display_name="TrueCloud (4G / KP2P)",
    category=ProviderCategory.CLOUD,
    driver=CameraDriver.KP2P_CLOUD,
    network_scope=NetworkScope.WAN_4G,
    description="Import bound TrueCloud / Juancloud 4G LTE cameras using your mobile app login.",
    supports_resync=True,
    supports_saved_credentials=True,
    fields=(
        ProviderFieldSpec(
            key="account",
            label="Phone or Email",
            kind=ProviderFieldKind.TEXT,
            required=True,
            placeholder="+919986027635",
            help_text="Include leading country code (e.g. +91...) for phone logins.",
        ),
        ProviderFieldSpec(
            key="password",
            label="TrueCloud App Password",
            kind=ProviderFieldKind.PASSWORD,
            required=True,
            secret=True,
            placeholder="Mobile app login password",
            help_text="Used transiently for camera sync unless encrypted vault save is opted in.",
        ),
    ),
)


class TrueCloudProviderPlugin:
    """CameraProviderPlugin delegating cloud discovery to TrueCloudImporter."""

    def __init__(self, importer: TrueCloudImporter | None = None) -> None:
        self._importer = importer or TrueCloudImporter()

    @property
    def descriptor(self) -> ProviderDescriptor:
        """Return static descriptor for the TrueCloud provider."""
        return _TRUECLOUD_DESCRIPTOR

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:
        """Validate required TrueCloud account and password inputs."""
        account = inputs.get("account", "").strip()
        password = inputs.get("password", "")
        if not account or not password:
            raise ValidationError("TrueCloud account and password must be non-empty")
        return {"account": account, "password": password}

    async def discover_cameras(self, inputs: dict[str, str]) -> list[DiscoveredCamera]:
        """Log in transiently and return bound TrueCloud cameras."""
        clean = self.validate_inputs(inputs)
        return await self._importer.discover_cameras(
            account=clean["account"],
            password=clean["password"],
        )
