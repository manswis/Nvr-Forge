"""WebSocket binary transport adapter backed by websockets>=16.

Architectural Layer: Infrastructure Adapter implementing BinaryStreamTransport.
"""

from __future__ import annotations

import asyncio
import ssl
from typing import Any

import websockets

from app.config import AppConstants
from app.domain.errors import ProtocolParseError
from app.domain.interfaces import BinaryStreamTransport


class WebSocketsStreamAdapter:
    """Thin async adapter wrapping a connected websockets ClientConnection."""

    def __init__(self, connection: Any) -> None:
        self._conn = connection

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary WebSocket message."""
        try:
            await self._conn.send(data)
        except websockets.exceptions.WebSocketException as exc:
            raise ProtocolParseError(f"WebSocket send failed: {exc}") from exc

    async def recv_bytes(self, timeout_sec: float) -> bytes | None:
        """Receive next binary frame with bounded read timeout."""
        try:
            msg = await asyncio.wait_for(self._conn.recv(), timeout=timeout_sec)
        except websockets.exceptions.ConnectionClosed:
            return None
        except websockets.exceptions.WebSocketException as exc:
            raise ProtocolParseError(f"WebSocket receive failed: {exc}") from exc
        if isinstance(msg, str):
            return msg.encode("utf-8")
        return bytes(msg)

    async def close(self) -> None:
        """Close the underlying WebSocket connection."""
        await self._conn.close()


class WebSocketsTransportFactory:
    """Factory creating plain ws:// or TLS wss:// WebSocket client connections."""

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        """Open a WebSocket client connection with optional verified TLS context."""
        ssl_ctx = ssl.create_default_context() if use_tls else None
        try:
            conn = await asyncio.wait_for(
                websockets.connect(
                    url,
                    additional_headers=headers,
                    ssl=ssl_ctx,
                    max_size=AppConstants.MAX_FRAME_BYTES * 2,
                    ping_interval=None,
                ),
                timeout=timeout_sec,
            )
        except websockets.exceptions.WebSocketException as exc:
            raise ProtocolParseError(f"WebSocket handshake failed: {exc}") from exc
        return WebSocketsStreamAdapter(conn)
