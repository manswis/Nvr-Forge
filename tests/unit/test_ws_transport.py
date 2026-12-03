"""Exhaustive unit tests for WebSocketsStreamAdapter and WebSocketsTransportFactory."""

from __future__ import annotations

from typing import Any

import pytest
import websockets.exceptions
from websockets.frames import Close

from app.domain.errors import ProtocolParseError
from app.services.kp2p.ws_transport import WebSocketsStreamAdapter, WebSocketsTransportFactory


class _StubWsConnection:
    """Minimal ClientConnection stub exercising bytes, str, close, and WebSocketException."""

    def __init__(self, next_msg: Any = b"ok", exc: Exception | None = None) -> None:
        self._next_msg = next_msg
        self._exc = exc
        self.sent_payload: bytes | None = None
        self.closed = False

    async def send(self, data: bytes) -> None:
        if self._exc is not None:
            raise self._exc
        self.sent_payload = data

    async def recv(self) -> Any:
        if self._exc is not None:
            raise self._exc
        return self._next_msg

    async def close(self) -> None:
        self.closed = True


@pytest.mark.unit
async def test_ws_stream_adapter_bytes_str_and_close() -> None:
    """Covers binary/text frame decoding and clean close propagation."""
    conn_bytes = _StubWsConnection(next_msg=b"\x01\x02")
    adapter_bytes = WebSocketsStreamAdapter(conn_bytes)
    await adapter_bytes.send_bytes(b"hello")
    assert conn_bytes.sent_payload == b"hello"
    assert await adapter_bytes.recv_bytes(1.0) == b"\x01\x02"
    await adapter_bytes.close()
    assert conn_bytes.closed is True

    adapter_text = WebSocketsStreamAdapter(_StubWsConnection(next_msg="text-frame"))
    assert await adapter_text.recv_bytes(1.0) == b"text-frame"


@pytest.mark.unit
async def test_ws_stream_adapter_error_and_eof_mapping() -> None:
    """Maps ConnectionClosed to None and WebSocketException to ProtocolParseError."""
    closed_exc = websockets.exceptions.ConnectionClosed(Close(1000, "bye"), None)
    assert await WebSocketsStreamAdapter(_StubWsConnection(exc=closed_exc)).recv_bytes(1.0) is None

    proto_exc = websockets.exceptions.InvalidState("broken")
    failing_adapter = WebSocketsStreamAdapter(_StubWsConnection(exc=proto_exc))
    with pytest.raises(ProtocolParseError):
        await failing_adapter.send_bytes(b"x")
    with pytest.raises(ProtocolParseError):
        await failing_adapter.recv_bytes(1.0)


@pytest.mark.unit
async def test_ws_transport_factory_wraps_handshake_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """WebSocket handshake failures map cleanly to domain ProtocolParseError."""

    async def _fail_connect(*_args: object, **_kwargs: object) -> object:
        raise websockets.exceptions.InvalidHandshake("502 Bad Gateway")

    monkeypatch.setattr("app.services.kp2p.ws_transport.websockets.connect", _fail_connect)
    factory = WebSocketsTransportFactory()
    with pytest.raises(ProtocolParseError):
        await factory.connect("wss://example.invalid:19001/index.html", {}, use_tls=True, timeout_sec=1.0)
