"""Open/Closed registry managing all installed cloud and local camera provider plugins.

Architectural Layer: Application Service (Composition & Dispatch).
"""

from __future__ import annotations

from app.domain.errors import ValidationError
from app.domain.interfaces import CameraProviderPlugin, FormHttpClient
from app.domain.models import ProviderDescriptor
from app.services.providers.rtsp_provider import RtspProviderPlugin
from app.services.providers.truecloud_provider import TrueCloudProviderPlugin
from app.services.truecloud_auth import TrueCloudImporter


class CameraProviderRegistry:
    """Extensible registry mapping provider_id strings to CameraProviderPlugin instances."""

    def __init__(self) -> None:
        self._plugins: dict[str, CameraProviderPlugin] = {}

    def register(self, plugin: CameraProviderPlugin) -> None:
        """Register one provider plugin, rejecting blank or duplicate IDs."""
        provider_id = plugin.descriptor.provider_id.strip()
        if not provider_id:
            raise ValidationError("Provider plugin must declare a non-empty provider_id")
        if provider_id in self._plugins:
            raise ValidationError(f"Duplicate camera provider registration: {provider_id!r}")
        self._plugins[provider_id] = plugin

    def get(self, provider_id: str) -> CameraProviderPlugin:
        """Resolve a registered provider plugin by ID or raise ValidationError."""
        key = provider_id.strip()
        plugin = self._plugins.get(key)
        if plugin is None:
            raise ValidationError(f"Unsupported camera provider: {provider_id!r}")
        return plugin

    def list_descriptors(self) -> list[ProviderDescriptor]:
        """Return deterministic list of provider descriptors for dropdown & Settings catalog."""
        return [plugin.descriptor for plugin in self._plugins.values()]


def build_default_provider_registry(
    http_client: FormHttpClient | None = None,
) -> CameraProviderRegistry:
    """Construct the default NVR-Forge provider registry with built-in cloud & local plugins."""
    registry = CameraProviderRegistry()
    registry.register(TrueCloudProviderPlugin(TrueCloudImporter(http_client=http_client)))
    registry.register(RtspProviderPlugin())
    return registry
