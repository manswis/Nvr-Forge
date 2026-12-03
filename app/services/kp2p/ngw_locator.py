"""Async NGW relay discovery service (ngw-cli-4.dvr163.com/address/clientV2).

Architectural Layer: Application Service & HTTP Infrastructure Adapter.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.config import AppConstants
from app.domain.errors import RelayLookupError
from app.domain.interfaces import Clock, HttpClient
from app.domain.models import RelayEndpoint
from app.services.kp2p.protocol import build_client_v2_url, parse_client_v2_response


class SystemClock:
    """Default production Clock backed by wall epoch time and time.monotonic."""

    def now_epoch_sec(self) -> int:
        """Return current integer Unix epoch seconds."""
        return int(time.time())

    def monotonic(self) -> float:
        """Return current monotonic seconds."""
        return time.monotonic()


def _sync_http_get(url: str, headers: dict[str, str], timeout_sec: float) -> tuple[int, str]:
    """Perform blocking urllib HTTP GET cleanly inside a worker thread."""
    req = Request(url=url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=timeout_sec) as resp:
            status = int(resp.status)
            body = resp.read().decode("utf-8", errors="replace")
            return status, body
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body
    except (URLError, TimeoutError, OSError) as exc:
        raise RelayLookupError(f"NGW HTTP transport error: {exc}") from exc


class UrllibAsyncHttpClient:
    """Async HttpClient offloading urllib requests off the asyncio event loop."""

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Run HTTP GET via ``asyncio.to_thread`` without stalling keepalives."""
        return await asyncio.to_thread(_sync_http_get, url, headers, timeout_sec)


def _default_random_u32() -> int:
    """Return cryptographically uniform 32-bit unsigned integer."""
    return secrets.randbelow(0xFFFFFFFF)


class NgwRelayLocator:
    """Resolves dynamic relay coordinates for a KP2P camera via clientV2."""

    def __init__(
        self,
        http_client: HttpClient | None = None,
        clock: Clock | None = None,
        rng_u32: Callable[[], int] | None = None,
        base_url: str = AppConstants.NGW_BASE_URL,
    ) -> None:
        self._http = http_client or UrllibAsyncHttpClient()
        self._clock = clock or SystemClock()
        self._rng = rng_u32 or _default_random_u32
        self._base_url = base_url

    async def locate(self, device_id: str) -> RelayEndpoint:
        """Query ``clientV2`` for ``device_id`` and return validated RelayEndpoint."""
        timestamp = self._clock.now_epoch_sec()
        rand_val = self._rng()
        url = build_client_v2_url(
            dev_id=device_id,
            r=rand_val,
            timestamp=timestamp,
            base_url=self._base_url,
        )
        headers = {
            "User-Agent": AppConstants.NGW_USER_AGENT,
            "Connection": "close",
        }
        status, body = await self._http.get_json(
            url=url,
            headers=headers,
            timeout_sec=AppConstants.NGW_HTTP_TIMEOUT_SEC,
        )
        if status != 200:
            raise RelayLookupError(f"clientV2 returned HTTP {status}: {body[:200]}")
        return parse_client_v2_response(body)
