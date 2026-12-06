"""Generic local RTSP camera provider plugin and URL validation/masking helpers.

Architectural Layer: Application Service (Provider Plugin).
Security Invariant: Embedded RTSP credentials are validated, encrypted at rest via vault,
and masked before any API response or diagnostic log output.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit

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

_RTSP_DESCRIPTOR = ProviderDescriptor(
    provider_id=AppConstants.PROVIDER_ID_LOCAL_RTSP,
    display_name="Local RTSP Camera",
    category=ProviderCategory.LOCAL,
    driver=CameraDriver.RTSP,
    network_scope=NetworkScope.LAN,
    description="Any local LAN IP camera or restreamer exposing an RTSP/RTSPS URL.",
    supports_resync=False,
    supports_saved_credentials=False,
    fields=(
        ProviderFieldSpec(
            key="name",
            label="Camera Name",
            kind=ProviderFieldKind.TEXT,
            required=True,
            placeholder="Driveway PoE",
        ),
        ProviderFieldSpec(
            key="main_rtsp_url",
            label="Main Stream RTSP URL",
            kind=ProviderFieldKind.URL,
            required=True,
            secret=True,
            placeholder="rtsp://admin:pass@192.168.1.50:554/stream1",
            help_text="High-resolution primary RTSP URL pulled directly by MediaMTX.",
        ),
        ProviderFieldSpec(
            key="sub_rtsp_url",
            label="Sub-Stream RTSP URL (Optional)",
            kind=ProviderFieldKind.URL,
            required=False,
            secret=True,
            placeholder="rtsp://admin:pass@192.168.1.50:554/stream2",
            help_text="Optional lower-resolution RTSP URL for SD/HD switching.",
        ),
    ),
)

_CONTROL_OR_SPACE_MAX_ORD = 32


def validate_rtsp_url(raw_url: str) -> str:
    """Validate an RTSP/RTSPS URL rejecting control chars, spaces, and invalid ports."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValidationError("RTSP URL must not be empty")
    if any(ord(ch) <= _CONTROL_OR_SPACE_MAX_ORD for ch in cleaned):
        raise ValidationError("RTSP URL must not contain whitespace or control characters")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in AppConstants.RTSP_ALLOWED_SCHEMES:
        raise ValidationError(f"Unsupported RTSP URL scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValidationError("RTSP URL must include a valid hostname or IP address")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationError("RTSP URL contains an invalid port number") from exc
    if port is not None and not (1 <= port <= AppConstants.MAX_TCP_PORT):
        raise ValidationError(f"RTSP URL port out of range: {port}")
    return cleaned


def mask_rtsp_url(raw_url: str) -> str:
    """Redact any embedded password from an RTSP URL while preserving host and path."""
    cleaned = validate_rtsp_url(raw_url)
    parsed = urlsplit(cleaned)
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port_suffix = f":{parsed.port}" if parsed.port is not None else ""
    if parsed.username is not None:
        user_prefix = (
            f"{parsed.username}:{AppConstants.VAULT_MASKED_DISPLAY}@"
            if parsed.password is not None
            else f"{parsed.username}@"
        )
    else:
        user_prefix = ""
    query_suffix = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme.lower()}://{user_prefix}{host}{port_suffix}{parsed.path}{query_suffix}"


def _canonical_rtsp_device_id(main_rtsp_url: str) -> str:
    """Derive a stable credential-independent ``rtsp:<hash>`` identifier for uniqueness."""
    parsed = urlsplit(main_rtsp_url)
    host = (parsed.hostname or "").lower()
    port = parsed.port or AppConstants.RTSP_DEFAULT_PORT
    identity_material = f"{parsed.scheme.lower()}://{host}:{port}{parsed.path}?{parsed.query}"
    digest = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    short_hash = digest[: AppConstants.RTSP_DEVICE_ID_HASH_HEX_LEN]
    return f"{AppConstants.RTSP_DEVICE_ID_PREFIX}{short_hash}"


def serialize_rtsp_source_config(config: RtspSourceConfig) -> str:
    """Validate and serialize an RtspSourceConfig into canonical JSON for vault encryption."""
    main_url = validate_rtsp_url(config.main_rtsp_url)
    payload: dict[str, str] = {
        "main_rtsp_url": main_url,
        "transport": config.transport.strip().lower() or AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT,
    }
    if config.sub_rtsp_url is not None:
        payload["sub_rtsp_url"] = validate_rtsp_url(config.sub_rtsp_url)
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def parse_rtsp_source_config(raw_json: str) -> RtspSourceConfig:
    """Parse and validate JSON previously encrypted inside ``cameras.source_config_enc``."""
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Malformed RTSP source config JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValidationError("RTSP source config must be a JSON object")

    main_raw = parsed.get("main_rtsp_url")
    if not isinstance(main_raw, str):
        raise ValidationError("RTSP source config missing string 'main_rtsp_url'")
    main_url = validate_rtsp_url(main_raw)

    sub_raw = parsed.get("sub_rtsp_url")
    if sub_raw is None:
        sub_url: str | None = None
    elif isinstance(sub_raw, str):
        sub_url = validate_rtsp_url(sub_raw)
    else:
        raise ValidationError("RTSP source config 'sub_rtsp_url' must be a string or null")

    transport_raw = parsed.get("transport", AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT)
    transport = (
        transport_raw.strip().lower()
        if isinstance(transport_raw, str) and transport_raw.strip()
        else AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT
    )
    return RtspSourceConfig(main_rtsp_url=main_url, sub_rtsp_url=sub_url, transport=transport)


class RtspProviderPlugin:
    """CameraProviderPlugin allowing users to add any local RTSP/RTSPS camera directly."""

    @property
    def descriptor(self) -> ProviderDescriptor:
        """Return static descriptor for the Generic Local RTSP provider."""
        return _RTSP_DESCRIPTOR

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:
        """Validate camera name, required main RTSP URL, and optional sub RTSP URL."""
        name = inputs.get("name", "").strip()
        if not name:
            raise ValidationError("Camera name must be non-empty")
        main_url = validate_rtsp_url(inputs.get("main_rtsp_url", ""))
        normalized: dict[str, str] = {"name": name, "main_rtsp_url": main_url}
        sub_raw = inputs.get("sub_rtsp_url", "").strip()
        if sub_raw:
            normalized["sub_rtsp_url"] = validate_rtsp_url(sub_raw)
        return normalized

    async def discover_cameras(self, inputs: dict[str, str]) -> list[DiscoveredCamera]:
        """Convert validated local RTSP URLs into a normalized DiscoveredCamera entry."""
        clean = self.validate_inputs(inputs)
        main_url = clean["main_rtsp_url"]
        parsed = urlsplit(main_url)
        device_id = _canonical_rtsp_device_id(main_url)
        source_cfg: dict[str, str] = {
            "main_rtsp_url": main_url,
            "transport": AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT,
        }
        if "sub_rtsp_url" in clean:
            source_cfg["sub_rtsp_url"] = clean["sub_rtsp_url"]

        return [
            DiscoveredCamera(
                esee_id=device_id,
                numeric_id=device_id,
                nickname=clean["name"],
                device_user=parsed.username or "",
                device_password=parsed.password or "",
                channel_count=1,
                device_type=CameraDriver.RTSP.value,
                status=1,
                monopoly=False,
                driver=CameraDriver.RTSP.value,
                network_scope=NetworkScope.LAN.value,
                source_config=source_cfg,
            )
        ]
