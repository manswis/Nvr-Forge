"""Async HTTP transport adapter implementing FormHttpClient via worker threads.

Architectural Layer: Infrastructure Adapter (no business or protocol parsing logic).
"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.config import AppConstants
from app.domain.errors import NvrError


class HttpTransportError(NvrError):
    """Raised when an HTTP request fails due to network, TLS, or timeout errors."""


def _read_bounded_body(reader: Callable[[int], bytes], max_bytes: int) -> str:
    """Read HTTP response body safely within ``max_bytes`` ceiling."""
    raw = reader(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HttpTransportError(f"HTTP response exceeded {max_bytes} bytes limit")
    return raw.decode("utf-8", errors="replace")


def _sync_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body_bytes: bytes | None,
    timeout_sec: float,
    max_bytes: int,
) -> tuple[int, str]:
    """Execute one blocking HTTP request inside a thread-pool worker."""
    req = Request(url=url, data=body_bytes, headers=headers, method=method)
    ssl_ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    try:
        with urlopen(req, timeout=timeout_sec, context=ssl_ctx) as resp:
            return int(resp.status), _read_bounded_body(resp.read, max_bytes)
    except HTTPError as exc:
        return int(exc.code), _read_bounded_body(exc.read, max_bytes)
    except (URLError, TimeoutError, OSError, ssl.SSLError) as exc:
        raise HttpTransportError(f"HTTP {method} failed for {url}: {exc}") from exc


class UrllibFormHttpClient:
    """Thread-offloaded async client satisfying Domain FormHttpClient."""

    def __init__(self, max_response_bytes: int = AppConstants.TRUECLOUD_MAX_JSON_BYTES) -> None:
        self._max_bytes = max_response_bytes

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute async HTTP GET returning ``(status_code, response_text)``."""
        return await asyncio.to_thread(
            _sync_http_request,
            "GET",
            url,
            dict(headers),
            None,
            timeout_sec,
            self._max_bytes,
        )

    async def post_form(
        self,
        url: str,
        form_data: dict[str, str],
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute async URL-encoded HTTP POST returning ``(status_code, response_text)``."""
        merged_headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            **headers,
        }
        payload = urlencode(form_data).encode("utf-8")
        return await asyncio.to_thread(
            _sync_http_request,
            "POST",
            url,
            merged_headers,
            payload,
            timeout_sec,
            self._max_bytes,
        )

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute async JSON HTTP request (POST/PATCH/DELETE/GET) cleanly off the loop."""
        merged_headers = dict(headers)
        body_bytes: bytes | None = None
        if body is not None:
            merged_headers.setdefault("Content-Type", "application/json")
            body_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8")
        return await asyncio.to_thread(
            _sync_http_request,
            method.upper(),
            url,
            merged_headers,
            body_bytes,
            timeout_sec,
            self._max_bytes,
        )
