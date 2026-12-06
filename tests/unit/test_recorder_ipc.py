"""Exhaustive unit tests for local 0600 Unix Domain Socket RecorderIpcServer."""

from __future__ import annotations

import asyncio
import stat
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.services import recorder_ipc as ipc_mod
from app.services.recorder_ipc import RecorderIpcServer, send_recorder_ipc_command


@pytest.mark.unit
async def test_recorder_ipc_server_lifecycle_permissions_and_error_handling(tmp_path: Path) -> None:
    """Covers 0600 socket permissions, valid dispatch, NvrError mapping, malformed & huge frames."""
    sock_path = tmp_path / "run" / "recorder.sock"
    with pytest.raises(ValidationError):
        RecorderIpcServer(sock_path, {})

    async def _health(_params: dict[str, object]) -> dict[str, object]:
        return {"status": "ok", "workers": 2}

    async def _fail(_params: dict[str, object]) -> dict[str, object]:
        raise ValidationError("bad camera id")

    server = RecorderIpcServer(sock_path, {"health": _health, "fail": _fail})
    assert server.socket_path == sock_path
    await server.stop()  # Safe no-op before start

    await server.start()
    try:
        assert stat.S_IMODE(sock_path.stat().st_mode) == 0o600

        # Valid command
        res = await send_recorder_ipc_command(sock_path, "health")
        assert res == {"ok": True, "data": {"status": "ok", "workers": 2}}

        # Handler domain error mapped cleanly
        err_res = await send_recorder_ipc_command(sock_path, "fail", {"camera_id": "bad"})
        assert err_res == {"ok": False, "error": "bad camera id"}

        # Unknown action
        unk = await send_recorder_ipc_command(sock_path, "reboot_host")
        assert unk["ok"] is False and "Unknown IPC action" in str(unk["error"])

        # Direct raw socket tests for adversarial/malformed/oversized payloads
        async def _send_raw(payload: bytes) -> str:
            r, w = await asyncio.open_unix_connection(str(sock_path))
            try:
                w.write(payload)
                await w.drain()
                w.write_eof()
                data = await r.read(4096)
                return data.decode("utf-8")
            finally:
                w.close()
                await w.wait_closed()

        assert "Malformed JSON" in await _send_raw(b"{broken\n")
        assert "JSON object" in await _send_raw(b"[]\n")
        assert "Missing non-empty 'action'" in await _send_raw(b'{"action":""}\n')
        assert "'params' must be a JSON object" in await _send_raw(
            b'{"action":"health","params":[]}\n'
        )
        huge = b"A" * (AppConstants.RECORDER_UDS_MAX_REQUEST_BYTES + 10)
        assert "exceeds maximum IPC size" in await _send_raw(huge)

        # Client validation guard
        with pytest.raises(ValidationError):
            await send_recorder_ipc_command(sock_path, "   ")
    finally:
        await server.stop()
    assert not sock_path.exists()


@pytest.mark.unit
async def test_recorder_ipc_client_non_object_and_server_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers client rejecting non-object response and server surviving silent stalling peer."""
    monkeypatch.setattr(ipc_mod, "_IPC_READ_TIMEOUT_SEC", 0.05)

    sock_path = tmp_path / "timeout.sock"

    async def _ok(_params: dict[str, object]) -> dict[str, object]:
        return {"ok": True}

    server = RecorderIpcServer(sock_path, {"ping": _ok})
    await server.start()
    try:
        # Silent client that never sends EOF triggers server TimeoutError cleanly
        r, w = await asyncio.open_unix_connection(str(sock_path))
        await asyncio.sleep(0.1)
        assert await r.read(64) == b""
        w.close()
        await w.wait_closed()
    finally:
        await server.stop()

    # Rogue server returning a JSON list instead of object raises ValidationError in client
    bad_sock = tmp_path / "bad_reply.sock"

    async def _bad_peer(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await r.read(1024)
        w.write(b"[]\n")
        await w.drain()
        w.close()
        await w.wait_closed()

    raw_srv = await asyncio.start_unix_server(_bad_peer, path=str(bad_sock))
    try:
        with pytest.raises(ValidationError, match="JSON object response"):
            await send_recorder_ipc_command(bad_sock, "ping")
    finally:
        raw_srv.close()
        await raw_srv.wait_closed()
        bad_sock.unlink(missing_ok=True)


@pytest.mark.unit
async def test_recorder_ipc_handles_broken_pipe_and_connection_reset_gracefully(
    tmp_path: Path,
) -> None:
    """Covers BrokenPipeError/ConnectionResetError suppression when a peer disconnects abruptly."""
    sock_path = tmp_path / "reset.sock"

    async def _slow(_params: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(0.05)
        return {"ok": True}

    server = RecorderIpcServer(sock_path, {"slow": _slow})
    await server.start()
    try:
        # Send request then immediately close client socket before server drains response
        _r, w = await asyncio.open_unix_connection(str(sock_path))
        w.write(b'{"action":"slow","params":{}}\n')
        await w.drain()
        w.write_eof()
        w.close()
        await w.wait_closed()
        await asyncio.sleep(0.1)
    finally:
        await server.stop()
