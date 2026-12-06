"""Exhaustive unit tests for the modular CameraProviderRegistry and built-in plugins."""

from __future__ import annotations

import json

import pytest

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
    RtspSourceConfig,
)
from app.services.providers.registry import (
    CameraProviderRegistry,
    build_default_provider_registry,
)
from app.services.providers.rtsp_provider import (
    RtspProviderPlugin,
    mask_rtsp_url,
    parse_rtsp_source_config,
    serialize_rtsp_source_config,
    validate_rtsp_url,
)
from app.services.providers.truecloud_provider import TrueCloudProviderPlugin
from app.services.truecloud_auth import TrueCloudImporter


class _StubProviderHttp:
    """Minimal FormHttpClient stub simulating TrueCloud login_v2 + list_v3."""

    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        if "/message/nonce" in url:
            return 200, json.dumps({"nonce": "n1", "request_id": "r1"})
        if "/device/device" in url:
            return 200, json.dumps(
                {
                    "list": [
                        {
                            "eseeid": "6233744713",
                            "serial_id": "JAS5D86233744713",
                            "nickname": "50ft Road",
                            "device_user": "admin",
                            "device_password": "62)fa31b85",
                            "monopoly": "1",
                            "channel_count": 1,
                            "status": 1,
                        }
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")  # pragma: no cover

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        return 200, json.dumps({"access_token": "tok_ok", "esee_user": "u1", "expires_in": 3600})

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError


class _CustomMockPlugin:
    """Proves Open/Closed extensibility by plugging a 3rd provider with zero core changes."""

    def __init__(self, provider_id: str) -> None:
        self._desc = ProviderDescriptor(
            provider_id=provider_id,
            display_name="Custom Vendor",
            category=ProviderCategory.CLOUD,
            driver=CameraDriver.ONVIF,
            network_scope=NetworkScope.LAN,
            description="Extensible mock plugin",
            supports_resync=True,
            supports_saved_credentials=True,
            fields=(ProviderFieldSpec("host", "Host", ProviderFieldKind.TEXT),),
        )

    @property
    def descriptor(self) -> ProviderDescriptor:
        return self._desc

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:  # pragma: no cover
        return dict(inputs)

    async def discover_cameras(
        self, inputs: dict[str, str]
    ) -> list[DiscoveredCamera]:  # pragma: no cover
        return []


@pytest.mark.unit
def test_validate_and_mask_rtsp_url_positive_and_negative_cases() -> None:
    """Covers RTSP/RTSPS, IPv6, query params, credential masking, and strict rejections."""
    assert validate_rtsp_url("  rtsp://192.168.1.50:554/stream1  ") == (
        "rtsp://192.168.1.50:554/stream1"
    )
    assert validate_rtsp_url("rtsps://cam.local/live?token=1") == "rtsps://cam.local/live?token=1"

    # Masking variants: user+pass, user-only, no-creds, IPv6 + query
    assert mask_rtsp_url("rtsp://admin:SuperSecret!@192.168.1.50:554/h264?ch=1") == (
        f"rtsp://admin:{AppConstants.VAULT_MASKED_DISPLAY}@192.168.1.50:554/h264?ch=1"
    )
    assert mask_rtsp_url("rtsp://viewer@192.168.1.50/stream1") == (
        "rtsp://viewer@192.168.1.50/stream1"
    )
    assert mask_rtsp_url("rtsp://192.168.1.50/stream1") == "rtsp://192.168.1.50/stream1"
    assert mask_rtsp_url("rtsps://admin:pw@[fe80::1]:8554/live") == (
        f"rtsps://admin:{AppConstants.VAULT_MASKED_DISPLAY}@[fe80::1]:8554/live"
    )

    # Negative validation cases
    for bad in (
        "",
        "   ",
        "rtsp://192.168.1.50/a b",
        "rtsp://192.168.1.50/live\n-exec",
        "http://192.168.1.50/stream",
        "rtsp:///missing_host",
        "rtsp://192.168.1.50:notaport/live",
        "rtsp://192.168.1.50:99999/live",
        "rtsp://192.168.1.50:0/live",
    ):
        with pytest.raises(ValidationError):
            validate_rtsp_url(bad)


@pytest.mark.unit
def test_rtsp_source_config_serialization_roundtrip_and_errors() -> None:
    """Serializes and parses RtspSourceConfig safely while rejecting corrupted payloads."""
    cfg_full = RtspSourceConfig(
        main_rtsp_url="rtsp://admin:pw@192.168.1.50:554/stream1",
        sub_rtsp_url="rtsp://admin:pw@192.168.1.50:554/stream2",
        transport="TCP",
    )
    raw_full = serialize_rtsp_source_config(cfg_full)
    parsed_full = parse_rtsp_source_config(raw_full)
    assert parsed_full.main_rtsp_url == cfg_full.main_rtsp_url
    assert parsed_full.sub_rtsp_url == cfg_full.sub_rtsp_url
    assert parsed_full.transport == "tcp"

    cfg_min = RtspSourceConfig(main_rtsp_url="rtsp://192.168.1.50/main", transport="  ")
    parsed_min = parse_rtsp_source_config(serialize_rtsp_source_config(cfg_min))
    assert parsed_min.sub_rtsp_url is None
    assert parsed_min.transport == AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT

    # Non-string transport falls back to default tcp
    parsed_fallback = parse_rtsp_source_config(
        json.dumps({"main_rtsp_url": "rtsp://192.168.1.50/main", "transport": 123})
    )
    assert parsed_fallback.transport == AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT

    for bad_json in (
        "{broken",
        "[]",
        json.dumps({"main_rtsp_url": 42}),
        json.dumps({"main_rtsp_url": "http://bad"}),
        json.dumps({"main_rtsp_url": "rtsp://192.168.1.50/main", "sub_rtsp_url": 99}),
    ):
        with pytest.raises(ValidationError):
            parse_rtsp_source_config(bad_json)


@pytest.mark.unit
async def test_rtsp_provider_plugin_validation_and_discovery() -> None:
    """Validates local RTSP inputs, derives stable credential-independent IDs, and builds DTO."""
    plugin = RtspProviderPlugin()
    assert plugin.descriptor.provider_id == AppConstants.PROVIDER_ID_LOCAL_RTSP
    assert plugin.descriptor.category == ProviderCategory.LOCAL
    assert plugin.descriptor.driver == CameraDriver.RTSP

    # Discovery with both main and sub URLs
    cams_both = await plugin.discover_cameras(
        {
            "name": "Driveway PoE",
            "main_rtsp_url": "rtsp://admin:pw1@192.168.1.50:554/stream1",
            "sub_rtsp_url": "rtsp://admin:pw1@192.168.1.50:554/stream2",
        }
    )
    assert len(cams_both) == 1
    cam = cams_both[0]
    assert cam.nickname == "Driveway PoE"
    assert cam.device_user == "admin"
    assert cam.device_password == "pw1"
    assert cam.driver == CameraDriver.RTSP.value
    assert cam.network_scope == NetworkScope.LAN.value
    assert cam.esee_id.startswith(AppConstants.RTSP_DEVICE_ID_PREFIX)
    assert cam.source_config is not None
    assert "sub_rtsp_url" in cam.source_config

    # Rotating camera password preserves identical canonical device_id
    cams_rotated = await plugin.discover_cameras(
        {
            "name": "Driveway PoE",
            "main_rtsp_url": "rtsp://admin:new_pw2@192.168.1.50:554/stream1",
        }
    )
    assert cams_rotated[0].esee_id == cam.esee_id
    assert cams_rotated[0].source_config is not None
    assert "sub_rtsp_url" not in cams_rotated[0].source_config

    with pytest.raises(ValidationError, match="Camera name"):
        plugin.validate_inputs({"name": "  ", "main_rtsp_url": "rtsp://192.168.1.50/s1"})


@pytest.mark.unit
async def test_truecloud_provider_plugin_and_default_registry() -> None:
    """Proves default registry wiring, TrueCloud plugin delegation, and Open/Closed errors."""
    registry = build_default_provider_registry(http_client=_StubProviderHttp())
    descriptors = registry.list_descriptors()
    ids = [d.provider_id for d in descriptors]
    assert ids == [AppConstants.PROVIDER_ID_TRUECLOUD, AppConstants.PROVIDER_ID_LOCAL_RTSP]

    tc_plugin = registry.get(AppConstants.PROVIDER_ID_TRUECLOUD)
    assert isinstance(tc_plugin, TrueCloudProviderPlugin)
    assert tc_plugin.descriptor.supports_resync is True
    assert tc_plugin.descriptor.supports_saved_credentials is True

    # Default importer constructor path
    assert TrueCloudProviderPlugin().descriptor.provider_id == AppConstants.PROVIDER_ID_TRUECLOUD

    with pytest.raises(ValidationError):
        tc_plugin.validate_inputs({"account": "", "password": "pw"})
    with pytest.raises(ValidationError):
        tc_plugin.validate_inputs({"account": "+919986027635", "password": ""})

    discovered = await tc_plugin.discover_cameras(
        {"account": "+919986027635", "password": "app-password"}
    )
    assert len(discovered) == 1
    assert discovered[0].numeric_id == "6233744713"
    assert discovered[0].device_password == "62)fa31b85"

    # Open/Closed custom registration & negative duplicate/blank/unknown checks
    custom_reg = CameraProviderRegistry()
    custom_reg.register(_CustomMockPlugin("reolink"))
    assert custom_reg.get("reolink").descriptor.display_name == "Custom Vendor"

    with pytest.raises(ValidationError, match="Duplicate"):
        custom_reg.register(_CustomMockPlugin("reolink"))
    with pytest.raises(ValidationError, match="non-empty"):
        custom_reg.register(_CustomMockPlugin("   "))
    with pytest.raises(ValidationError, match="Unsupported"):
        custom_reg.get("unknown_vendor")

    # Verify standalone TrueCloudProviderPlugin works with explicitly injected importer
    explicit = TrueCloudProviderPlugin(TrueCloudImporter(http_client=_StubProviderHttp()))
    assert len(await explicit.discover_cameras({"account": "u", "password": "p"})) == 1
