"""Exhaustive unit tests for WebhookNotifier, formatters, cooldown gating, and dead-man ping."""

from __future__ import annotations

import pytest

from app.domain.enums import WebhookKind
from app.domain.errors import ValidationError
from app.domain.models import AlertMessage, WebhookTarget
from app.services.http_client import HttpTransportError
from app.services.webhook_notifier import (
    WebhookNotifier,
    validate_webhook_url,
)


class _FakeClock:
    def __init__(self, mono: float = 100.0) -> None:
        self.mono = mono

    def now_epoch_sec(self) -> int:  # pragma: no cover
        return 1796479200

    def monotonic(self) -> float:
        return self.mono


class _StubWebhookHttp:
    def __init__(self, responses: list[tuple[int, str] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, object] | None, dict[str, str]]] = []

    async def get_json(
        self, url: str, headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:
        self.calls.append(("GET", url, None, headers))
        return self._next()

    async def post_form(
        self, url: str, form_data: dict[str, str], headers: dict[str, str], timeout_sec: float
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        self.calls.append((method, url, body, headers))
        return self._next()

    def _next(self) -> tuple[int, str]:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.unit
def test_validate_webhook_url_and_target_repr_redaction() -> None:
    """Validates HTTP/HTTPS URLs strictly and masks secrets in WebhookTarget repr."""
    assert validate_webhook_url("  https://ntfy.sh/nvr-alerts  ") == "https://ntfy.sh/nvr-alerts"
    assert validate_webhook_url("http://127.0.0.1:8123/api/webhook/abc") == (
        "http://127.0.0.1:8123/api/webhook/abc"
    )

    for bad in (
        "",
        "   ",
        "https://ntfy.sh/bad space",
        "https://ntfy.sh/bad\nheader",
        "ftp://example.com/hook",
        "https:///no-host",
        "https://example.com:badport/hook",
        "https://example.com:0/hook",
        "https://example.com:70000/hook",
    ):
        with pytest.raises(ValidationError):
            validate_webhook_url(bad)

    target = WebhookTarget(
        kind=WebhookKind.NTFY,
        url="https://ntfy.sh/secret-topic-xyz",
        token="super-secret-token",
    )
    rendered = repr(target)
    assert "secret-topic-xyz" not in rendered
    assert "super-secret-token" not in rendered
    assert "has_token=True" in rendered


@pytest.mark.unit
async def test_webhook_notifier_all_formatters_and_cooldown_behavior() -> None:
    """Tests all 5 built-in formatters, cooldown suppression, force bypass, and failure retries."""
    with pytest.raises(ValidationError):
        WebhookNotifier(cooldown_sec=-1.0)

    # Default constructor works cleanly
    assert WebhookNotifier() is not None

    clock = _FakeClock(mono=1000.0)
    http = _StubWebhookHttp(
        [
            (200, "ok"),
            (204, ""),
            (200, '{"ok":true}'),
            (200, "ok"),
            (200, "ok"),
            (200, "ok"),
            (500, "upstream error"),
            HttpTransportError("timeout"),
            (200, "recovered"),
        ]
    )
    notifier = WebhookNotifier(http_client=http, clock=clock, cooldown_sec=900.0)
    alert = AlertMessage(
        event_type="camera_offline",
        title="Cam 1 Offline",
        body="Camera 50ft Road offline > 5m",
        severity="critical",
        camera_id="1",
        ts_utc="2026-12-05T12:00:00Z",
    )

    # Disabled target short-circuits with zero HTTP calls
    disabled = await notifier.notify(
        WebhookTarget(WebhookKind.NTFY, "https://ntfy.sh/x", enabled=False), alert
    )
    assert not disabled.sent and not disabled.suppressed_by_cooldown
    assert len(http.calls) == 0

    # 1. Ntfy (with Bearer token) -> delivered & arms cooldown
    r_ntfy = await notifier.notify(
        WebhookTarget(WebhookKind.NTFY, "https://ntfy.sh/nvr", token="tok123"), alert
    )
    assert r_ntfy.sent is True and r_ntfy.status_code == 200
    assert http.calls[-1][3]["Authorization"] == "Bearer tok123"
    assert http.calls[-1][3]["X-Title"] == "Cam 1 Offline"

    # Second identical alert within 900s is suppressed by cooldown
    clock.mono = 1200.0
    r_cool = await notifier.notify(WebhookTarget(WebhookKind.NTFY, "https://ntfy.sh/nvr"), alert)
    assert r_cool.sent is False and r_cool.suppressed_by_cooldown is True

    # force=True (Test Webhook button) bypasses cooldown -> Discord formatter
    r_disc = await notifier.notify(
        WebhookTarget(WebhookKind.DISCORD, "https://discord.com/api/webhooks/1/a"),
        alert,
        force=True,
    )
    assert r_disc.sent is True and r_disc.status_code == 204
    assert "**Cam 1 Offline**" in str((http.calls[-1][2] or {}).get("content"))

    # Telegram requires chat_id; succeeds when provided
    with pytest.raises(ValidationError, match="chat_id"):
        await notifier.notify(
            WebhookTarget(WebhookKind.TELEGRAM, "https://api.telegram.org/bot1/sendMessage"),
            alert,
            force=True,
        )
    r_tg = await notifier.notify(
        WebhookTarget(
            WebhookKind.TELEGRAM,
            "https://api.telegram.org/bot1/sendMessage",
            chat_id="-100999",
        ),
        alert,
        force=True,
    )
    assert r_tg.sent is True
    assert (http.calls[-1][2] or {}).get("chat_id") == "-100999"

    # Home Assistant & Generic JSON after cooldown expires
    clock.mono = 2500.0
    r_ha = await notifier.notify(
        WebhookTarget(WebhookKind.HOME_ASSISTANT, "http://127.0.0.1:8123/api/webhook/nvr"),
        alert,
    )
    assert r_ha.sent is True
    assert "Authorization" not in http.calls[-1][3]

    r_gen = await notifier.notify(
        WebhookTarget(WebhookKind.GENERIC_JSON, "https://hooks.example.com/nvr"),
        AlertMessage("usb_offline", "USB Offline", "Sentinel missing"),
    )
    assert r_gen.sent is True
    assert (http.calls[-1][2] or {}).get("source") == "nvr-forge"

    # Force=True with custom empty formatter map raises ValidationError
    empty_fmt = WebhookNotifier(http_client=http, clock=clock, formatters={})
    with pytest.raises(ValidationError, match="Unsupported webhook formatter"):
        await empty_fmt.notify(WebhookTarget(WebhookKind.NTFY, "https://ntfy.sh/x"), alert)

    # Failed HTTP 500 & network error do NOT arm cooldown -> subsequent retry succeeds immediately
    new_alert = AlertMessage("pts_drift", "PTS Drift", "Drift > 5s", camera_id="2")
    target_err = WebhookTarget(WebhookKind.GENERIC_JSON, "https://h.test/a")
    r_500 = await notifier.notify(target_err, new_alert)
    assert r_500.sent is False and r_500.status_code == 500
    r_net = await notifier.notify(target_err, new_alert)
    assert r_net.sent is False and r_net.status_code is None
    r_ok = await notifier.notify(target_err, new_alert)
    assert r_ok.sent is True and r_ok.status_code == 200


@pytest.mark.unit
async def test_webhook_notifier_deadman_ping() -> None:
    """Covers Healthchecks dead-man ping 200, 500, network fault, and invalid URL."""
    http = _StubWebhookHttp([(200, "OK"), (503, "busy"), HttpTransportError("dns fail")])
    notifier = WebhookNotifier(http_client=http)
    assert await notifier.ping_deadman("https://hc-ping.com/abc-123") is True
    assert await notifier.ping_deadman("https://hc-ping.com/abc-123") is False
    assert await notifier.ping_deadman("https://hc-ping.com/abc-123") is False
    with pytest.raises(ValidationError):
        await notifier.ping_deadman("javascript:alert(1)")
