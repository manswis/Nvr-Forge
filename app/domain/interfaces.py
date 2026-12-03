"""Segregated Protocol contracts for dependency inversion across NVR-Forge.

Architectural Layer: Domain Core.
"""

from __future__ import annotations

from typing import Protocol


class Clock(Protocol):
    """Monotonic and UTC epoch clock abstraction for deterministic testing."""

    def now_epoch_sec(self) -> int:
        """Return current Unix wall-clock epoch seconds."""
        ...

    def monotonic(self) -> float:
        """Return monotonic seconds independent of system wall-clock jumps."""
        ...


class BlockCipher(Protocol):
    """Fixed-block symmetric cipher contract used for KP2P device auth fields."""

    def encrypt_zero_padded_32(self, value: str) -> bytes:
        """Encrypt a string padded with NUL bytes to 32 bytes."""
        ...


class HttpClient(Protocol):
    """Minimal asynchronous HTTP GET abstraction for relay discovery."""

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute an HTTP GET request and return ``(status_code, body_text)``."""
        ...


class BinaryStreamTransport(Protocol):
    """Bidirectional binary message stream abstraction (WebSocket or mock)."""

    async def send_bytes(self, data: bytes) -> None:
        """Transmit one complete binary frame."""
        ...

    async def recv_bytes(self, timeout_sec: float) -> bytes | None:
        """Receive one binary frame, returning None when closed cleanly."""
        ...

    async def close(self) -> None:
        """Close the underlying transport gracefully."""
        ...


class BinaryTransportFactory(Protocol):
    """Factory creating connected BinaryStreamTransport sessions."""

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        """Open a binary transport connection to the target relay endpoint."""
        ...


class TsPacketSink(Protocol):
    """Consumer accepting 188-byte-aligned MPEG-TS byte chunks."""

    def write(self, chunk: bytes) -> None:
        """Write muxed MPEG-TS bytes downstream."""
        ...

    def flush(self) -> None:
        """Flush buffered bytes if applicable."""
        ...
