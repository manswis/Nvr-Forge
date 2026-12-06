"""Open/Closed async webhook alert notifier with cooldown gating and dead-man heartbeat.

Architectural Layer: Application Service / Observability.
Safety Invariant: Alert transport failures never raise unhandled exceptions into the
recording loop, and failed dispatches never silence retries via premature cooldowns.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from app.config import AppConstants
from app.domain.enums import WebhookKind
from app.domain.errors import ValidationError
from app.domain.interfaces import Clock, FormHttpClient, WebhookFormatter
from app.domain.models import AlertMessage, WebhookDispatchResult, WebhookTarget
from app.services.http_client import HttpTransportError, UrllibFormHttpClient
from app.services.retention_reaper import SystemClock

_CONTROL_OR_SPACE_MAX_ORD = 32
_HTTP_SUCCESS_MIN = 200
_HTTP_SUCCESS_MAX = 299


def validate_webhook_url(raw_url: str) -> str:
    """Validate outbound HTTP/HTTPS webhook or dead-man URL safely."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValidationError("Webhook URL must not be empty")
    if any(ord(ch) <= _CONTROL_OR_SPACE_MAX_ORD for ch in cleaned):
        raise ValidationError("Webhook URL must not contain whitespace or control characters")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in AppConstants.WEBHOOK_ALLOWED_SCHEMES:
        raise ValidationError(f"Unsupported webhook URL scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValidationError("Webhook URL must include a valid hostname")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationError("Webhook URL contains an invalid port number") from exc
    if port is not None and not (1 <= port <= AppConstants.MAX_TCP_PORT):
        raise ValidationError(f"Webhook URL port out of range: {port}")
    return cleaned


def _base_headers(token: str | None) -> dict[str, str]:
    """Build standard outbound headers with optional Bearer authentication."""
    headers = {"Connection": "close"}
    if token and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    return headers


class NtfyFormatter:
    """Formats AlertMessage for ntfy.sh or self-hosted ntfy servers."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        headers = _base_headers(target.token)
        headers["X-Title"] = alert.title
        payload: dict[str, object] = {
            "title": alert.title,
            "message": alert.body,
            "event_type": alert.event_type,
            "severity": alert.severity,
            "camera_id": alert.camera_id,
        }
        return target.url, payload, headers


class DiscordFormatter:
    """Formats AlertMessage for Discord webhook endpoints."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        content = f"**{alert.title}**\n{alert.body}"
        return target.url, {"content": content}, {"Connection": "close"}


class TelegramFormatter:
    """Formats AlertMessage for Telegram Bot API ``sendMessage`` endpoints."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        if not target.chat_id or not target.chat_id.strip():
            raise ValidationError("Telegram webhook target requires a non-empty chat_id")
        payload: dict[str, object] = {
            "chat_id": target.chat_id.strip(),
            "text": f"{alert.title}\n{alert.body}",
        }
        return target.url, payload, {"Connection": "close"}


class HomeAssistantFormatter:
    """Formats AlertMessage for Home Assistant webhook or event triggers."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        payload: dict[str, object] = {
            "event_type": alert.event_type,
            "title": alert.title,
            "message": alert.body,
            "severity": alert.severity,
            "camera_id": alert.camera_id,
            "ts_utc": alert.ts_utc,
        }
        return target.url, payload, _base_headers(target.token)


class GenericJsonFormatter:
    """Formats AlertMessage as canonical NVR-Forge JSON payload."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        payload: dict[str, object] = {
            "source": "nvr-forge",
            "event_type": alert.event_type,
            "title": alert.title,
            "body": alert.body,
            "severity": alert.severity,
            "camera_id": alert.camera_id,
            "ts_utc": alert.ts_utc,
        }
        return target.url, payload, _base_headers(target.token)


DEFAULT_WEBHOOK_FORMATTERS: dict[WebhookKind, WebhookFormatter] = {
    WebhookKind.NTFY: NtfyFormatter(),
    WebhookKind.DISCORD: DiscordFormatter(),
    WebhookKind.TELEGRAM: TelegramFormatter(),
    WebhookKind.HOME_ASSISTANT: HomeAssistantFormatter(),
    WebhookKind.GENERIC_JSON: GenericJsonFormatter(),
}


class WebhookNotifier:
    """Dispatches cooldown-deduplicated alerts and external dead-man heartbeat pings."""

    def __init__(
        self,
        http_client: FormHttpClient | None = None,
        clock: Clock | None = None,
        cooldown_sec: float = AppConstants.WEBHOOK_COOLDOWN_SEC,
        formatters: dict[WebhookKind, WebhookFormatter] | None = None,
    ) -> None:
        if cooldown_sec < 0.0:
            raise ValidationError(f"cooldown_sec cannot be negative, got {cooldown_sec}")
        self._http = http_client or UrllibFormHttpClient()
        self._clock = clock or SystemClock()
        self._cooldown_sec = cooldown_sec
        self._formatters = dict(formatters) if formatters is not None else dict(
            DEFAULT_WEBHOOK_FORMATTERS
        )
        self._last_sent_mono: dict[tuple[str, str], float] = {}

    async def notify(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
        force: bool = False,
    ) -> WebhookDispatchResult:
        """Deliver one alert unless suppressed by target state or monotonic cooldown."""
        if not target.enabled:
            return WebhookDispatchResult(False, False, None, "Webhook target disabled")

        clean_url = validate_webhook_url(target.url)
        formatter = self._formatters.get(target.kind)
        if formatter is None:
            raise ValidationError(f"Unsupported webhook formatter kind: {target.kind!r}")

        cooldown_key = (alert.camera_id or "__system__", alert.event_type)
        now_mono = self._clock.monotonic()
        last_sent = self._last_sent_mono.get(cooldown_key)
        if not force and last_sent is not None and (now_mono - last_sent) < self._cooldown_sec:
            return WebhookDispatchResult(False, True, None, "Alert suppressed by cooldown")

        clean_target = WebhookTarget(
            kind=target.kind,
            url=clean_url,
            token=target.token,
            chat_id=target.chat_id,
            enabled=target.enabled,
        )
        url, body, headers = formatter.format_request(clean_target, alert)
        try:
            status, text = await self._http.request_json(
                "POST",
                url,
                body,
                headers,
                AppConstants.WEBHOOK_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError as exc:
            return WebhookDispatchResult(False, False, None, f"Webhook transport error: {exc}")

        if _HTTP_SUCCESS_MIN <= status <= _HTTP_SUCCESS_MAX:
            self._last_sent_mono[cooldown_key] = now_mono
            return WebhookDispatchResult(True, False, status, "Delivered")
        return WebhookDispatchResult(
            False,
            False,
            status,
            f"Webhook rejected with HTTP {status}: {text[:120]}",
        )

    async def ping_deadman(self, raw_url: str) -> bool:
        """Send an outbound dead-man heartbeat GET ping (e.g. Healthchecks.io)."""
        clean_url = validate_webhook_url(raw_url)
        try:
            status, _ = await self._http.get_json(
                clean_url,
                {"Connection": "close"},
                AppConstants.WEBHOOK_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError:
            return False
        return _HTTP_SUCCESS_MIN <= status <= _HTTP_SUCCESS_MAX
