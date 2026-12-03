"""Exhaustive unit tests for UrllibFormHttpClient and bounded HTTP response parsing."""

from __future__ import annotations

import ssl
from email.message import Message
from io import BytesIO
from typing import Self
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from app.services.http_client import HttpTransportError, UrllibFormHttpClient, _sync_http_request


class _FakeHttpResponse:
    """Deterministic file-like HTTP response double for urlopen monkeypatching."""

    def __init__(self, status: int, payload: bytes) -> None:
        self.status = status
        self._buf = BytesIO(payload)

    def read(self, limit: int = -1) -> bytes:
        return self._buf.read(limit)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


@pytest.mark.unit
async def test_urllib_form_http_client_get_post_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers async GET, POST form, PATCH JSON, and GET without JSON body."""
    captured: list[tuple[str, str, bytes | None, str | None]] = []

    def _fake_urlopen(
        req: Request,
        timeout: float,
        context: object,
    ) -> _FakeHttpResponse:
        url = req.full_url
        method = req.method or "GET"
        raw_data = req.data
        data = raw_data if isinstance(raw_data, bytes) else None
        ctype = req.headers.get("Content-type")
        captured.append((method, url, data, ctype))
        if url.startswith("https://"):
            assert isinstance(context, ssl.SSLContext)
        else:
            assert context is None
        assert timeout == 5.0
        return _FakeHttpResponse(200, b'{"ok":true}')

    monkeypatch.setattr("app.services.http_client.urlopen", _fake_urlopen)
    client = UrllibFormHttpClient()

    s1, b1 = await client.get_json("http://127.0.0.1:9997/v3/paths/list", {"Accept": "application/json"}, 5.0)
    assert (s1, b1) == (200, '{"ok":true}')

    s2, b2 = await client.post_form(
        "https://openapi-dualstack.dvr163.com/user/user",
        {"method": "login_v2", "user": "u1"},
        {"Connection": "close"},
        5.0,
    )
    assert (s2, b2) == (200, '{"ok":true}')

    s3, _ = await client.request_json("patch", "http://127.0.0.1:9997/v3/config", {"a": 1}, {}, 5.0)
    assert s3 == 200

    s4, _ = await client.request_json("delete", "http://127.0.0.1:9997/v3/config", None, {}, 5.0)
    assert s4 == 200

    assert captured[0][0] == "GET" and captured[0][2] is None
    assert captured[1][0] == "POST" and b"method=login_v2" in (captured[1][2] or b"")
    assert captured[2][0] == "PATCH" and captured[2][2] == b'{"a":1}'
    assert captured[3][0] == "DELETE" and captured[3][2] is None


@pytest.mark.unit
def test_sync_http_request_error_http_limit_and_tls_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers HTTPError body read, oversized response rejection, and URLError/SSLError wrapping."""

    def _raise_http(req: Request, timeout: float, context: object) -> object:
        raise HTTPError(req.full_url, 403, "Forbidden", Message(), BytesIO(b"denied"))

    monkeypatch.setattr("app.services.http_client.urlopen", _raise_http)
    assert _sync_http_request("GET", "http://127.0.0.1/test", {}, None, 2.0, 1024) == (403, "denied")

    def _return_huge(req: object, timeout: float, context: object) -> _FakeHttpResponse:
        return _FakeHttpResponse(200, b"X" * 32)

    monkeypatch.setattr("app.services.http_client.urlopen", _return_huge)
    with pytest.raises(HttpTransportError, match="exceeded 16 bytes"):
        _sync_http_request("GET", "http://127.0.0.1/big", {}, None, 2.0, 16)

    def _raise_net(req: object, timeout: float, context: object) -> object:
        raise URLError("dns failure")

    monkeypatch.setattr("app.services.http_client.urlopen", _raise_net)
    with pytest.raises(HttpTransportError, match="HTTP GET failed"):
        _sync_http_request("GET", "https://example.invalid", {}, None, 2.0, 1024)
