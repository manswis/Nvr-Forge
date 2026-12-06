"""Local Unix Domain Socket JSON-RPC control bridge between nvr-web and nvr-recorder.

Architectural Layer: Application Service / Inter-Process Control Plane.
Security Invariant: Binds strictly to a 0600 Unix Domain Socket (no extra host TCP port)
and enforces a hard 64 KiB request size cap.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import NvrError, ValidationError

IpcHandler = Callable[[dict[str, object]], Awaitable[dict[str, object]]]

_IPC_READ_TIMEOUT_SEC = 5.0


class RecorderIpcServer:
    """Bounded newline-delimited JSON-RPC server over a 0600 Unix Domain Socket."""

    def __init__(self, socket_path: Path, handlers: dict[str, IpcHandler]) -> None:
        if not handlers:
            raise ValidationError("RecorderIpcServer requires at least one registered handler")
        self._socket_path = socket_path
        self._handlers = dict(handlers)
        self._server: asyncio.AbstractServer | None = None

    @property
    def socket_path(self) -> Path:
        """Return configured Unix Domain Socket path."""
        return self._socket_path

    async def start(self) -> None:
        """Create socket parent directory, bind 0600 Unix socket, and begin serving."""
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        self._socket_path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=str(self._socket_path),
        )
        self._socket_path.chmod(AppConstants.SECRET_FILE_MODE)

    async def stop(self) -> None:
        """Close Unix socket listener and clean up socket path safely."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self._socket_path.unlink(missing_ok=True)

    async def _dispatch_raw(self, raw_bytes: bytes) -> dict[str, object]:
        """Parse, validate, and execute one JSON-RPC request frame."""
        if len(raw_bytes) > AppConstants.RECORDER_UDS_MAX_REQUEST_BYTES:
            return {"ok": False, "error": "Request exceeds maximum IPC size"}
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"ok": False, "error": "Malformed JSON IPC payload"}
        if not isinstance(parsed, dict):
            return {"ok": False, "error": "IPC payload must be a JSON object"}

        action = parsed.get("action")
        if not isinstance(action, str) or not action.strip():
            return {"ok": False, "error": "Missing non-empty 'action' field"}
        params = parsed.get("params", {})
        if not isinstance(params, dict):
            return {"ok": False, "error": "'params' must be a JSON object"}

        handler = self._handlers.get(action.strip())
        if handler is None:
            return {"ok": False, "error": f"Unknown IPC action: {action!r}"}

        try:
            data = await handler(params)
        except NvrError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "data": data}

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Read one newline-terminated request, write JSON response, and close connection."""
        try:
            max_len = AppConstants.RECORDER_UDS_MAX_REQUEST_BYTES + 1
            raw = await asyncio.wait_for(reader.read(max_len), timeout=_IPC_READ_TIMEOUT_SEC)
            response = await self._dispatch_raw(raw.strip())
            writer.write((json.dumps(response, separators=(",", ":")) + "\n").encode("utf-8"))
            await writer.drain()
        except (TimeoutError, OSError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()


async def send_recorder_ipc_command(
    socket_path: Path,
    action: str,
    params: dict[str, object] | None = None,
    timeout_sec: float = _IPC_READ_TIMEOUT_SEC,
) -> dict[str, object]:
    """Send one JSON-RPC command to ``RecorderIpcServer`` and decode its JSON response."""
    if not action.strip():
        raise ValidationError("IPC action must be non-empty")
    reader, writer = await asyncio.wait_for(
        asyncio.open_unix_connection(str(socket_path)),
        timeout=timeout_sec,
    )
    try:
        payload = {"action": action.strip(), "params": params or {}}
        writer.write((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
        await writer.drain()
        writer.write_eof()
        raw = await asyncio.wait_for(
            reader.read(AppConstants.RECORDER_UDS_MAX_REQUEST_BYTES + 1),
            timeout=timeout_sec,
        )
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()

    decoded = json.loads(raw.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValidationError("Expected JSON object response from recorder IPC")
    return decoded
