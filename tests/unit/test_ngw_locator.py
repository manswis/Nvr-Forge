"""Exhaustive unit tests for NgwRelayLocator and UrllibAsyncHttpClient."""

from __future__ import annotations

import json
from io import BytesIO
from typing import Self
from urllib.error import HTTPError, URLError

import pytest

from app.domain.errors import RelayLookupError, ValidationError
from app.services.kp2p.ngw_locator import (
    NgwRelayLocator,
    SystemClock,
    UrllibAsyncHttpClient,
    _sync_http_get,
)
from tests.conftest import FakeClock


class FakeHttpClient:
    """Controllable async HttpClient stub recording exact URL and headers."""

    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        self.last_url: str | None = None
        self.last_headers: dict[str, str] | None = None

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        self.last_url = url
        self.last_headers = headers
        assert timeout_sec > 0
        return self.status, self.body


@pytest.mark.unit
async def test_ngw_locator_success_resolves_endpoint() -> None:
    """Resolves RelayEndpoint with exact User-Agent, signed URL, and offline-capable 200 JSON."""
    payload = json.dumps(
        {
            "ipv4": "172.236.152.221",
            "tcpport": "19000",
            "sslport": 19001,
            "sid": 111222,
            "apconv": 333444,
            "amconv": 555666,
            "adconv": 777888,
            "forcetcp": 1,
            "extconv": [999000],
        }
    )
    http = FakeHttpClient(200, payload)
    clock = FakeClock(epoch_sec=1796262823)
    locator = NgwRelayLocator(http_client=http, clock=clock, rng_u32=lambda: 282022596)

    endpoint = await locator.locate("JAS5D86116915405")
    assert endpoint.ipv4 == "172.236.152.221"
    assert endpoint.amconv == 555666
    assert http.last_url is not None
    assert "id=6116915405" in http.last_url
    assert "r=282022596" in http.last_url
    assert http.last_headers == {"User-Agent": "KP2P", "Connection": "close"}


@pytest.mark.unit
async def test_ngw_locator_non_200_or_bad_json_raises_lookup_error() -> None:
    """HTTP error codes and corrupt JSON raise RelayLookupError."""
    locator_502 = NgwRelayLocator(http_client=FakeHttpClient(502, "Bad Gateway"), clock=FakeClock())
    with pytest.raises(RelayLookupError):
        await locator_502.locate("6233744713")

    locator_bad_json = NgwRelayLocator(http_client=FakeHttpClient(200, "not-json"), clock=FakeClock())
    with pytest.raises(RelayLookupError):
        await locator_bad_json.locate("6233744713")

    locator_bad_id = NgwRelayLocator(http_client=FakeHttpClient(200, "{}"), clock=FakeClock())
    with pytest.raises(ValidationError):
        await locator_bad_id.locate("bad-id")


@pytest.mark.unit
async def test_sync_and_async_urllib_transport_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers synchronous urllib wrapper 200 OK, HTTPError, URLError, and UrllibAsyncHttpClient."""

    class _FakeResp:
        status = 200

        def read(self) -> bytes:
            return b'{"ipv4":"1.2.3.4"}'

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr("app.services.kp2p.ngw_locator.urlopen", lambda _req, timeout: _FakeResp())
    client = UrllibAsyncHttpClient()
    status, body = await client.get_json("http://example.invalid/x", {}, 1.0)
    assert status == 200
    assert body == '{"ipv4":"1.2.3.4"}'

    def _raise_http(_req: object, timeout: float) -> None:
        raise HTTPError("http://x", 503, "Unavailable", {}, BytesIO(b"busy"))  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.kp2p.ngw_locator.urlopen", _raise_http)
    st_err, err_body = _sync_http_get("http://example.invalid/x", {}, 1.0)
    assert st_err == 503
    assert err_body == "busy"

    def _raise_url(_req: object, timeout: float) -> None:
        raise URLError("dns failure")

    monkeypatch.setattr("app.services.kp2p.ngw_locator.urlopen", _raise_url)
    with pytest.raises(RelayLookupError):
        _sync_http_get("http://example.invalid/x", {}, 1.0)


@pytest.mark.unit
def test_system_clock_returns_positive_time() -> None:
    clk = SystemClock()
    assert clk.now_epoch_sec() > 0
    assert clk.monotonic() >= 0.0
