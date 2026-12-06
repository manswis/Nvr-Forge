"""Exhaustive unit tests for MediaMTX runOnRecordSegmentComplete UDS hook."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.segment_hook import (
    build_segment_complete_command,
    extract_camera_id_from_mtx_path,
    notify_segment_complete,
    resolve_hook_socket_path,
    run_segment_hook,
)
from app.services.recorder_ipc import RecorderIpcServer


@pytest.mark.unit
def test_extract_camera_id_command_and_socket_resolution(tmp_path: Path) -> None:
    """Validates path extraction, shell-safe command rendering, and socket resolution order."""
    assert extract_camera_id_from_mtx_path("cam_1") == "1"
    assert extract_camera_id_from_mtx_path("  cam_front-01  ") == "front-01"
    assert extract_camera_id_from_mtx_path("cam_1_live") is None
    assert extract_camera_id_from_mtx_path("cam_") is None
    assert extract_camera_id_from_mtx_path("other_path") is None
    assert extract_camera_id_from_mtx_path("") is None

    sock = tmp_path / "dir with space" / "recorder.sock"
    cmd = build_segment_complete_command(sock, python_executable="/usr/bin/python3")
    assert "/usr/bin/python3 -m app.segment_hook --socket" in cmd
    assert "dir with space" in cmd and "'" in cmd

    assert resolve_hook_socket_path(["--socket", str(sock)], {}) == sock
    assert resolve_hook_socket_path(["--socket"], {"NVR_IPC_SOCKET": "/tmp/env.sock"}) == Path(
        "/tmp/env.sock"
    )
    assert resolve_hook_socket_path([], {}) == Path(AppConstants.RECORDER_UDS_DEFAULT_PATH)
    assert resolve_hook_socket_path([]) is not None


@pytest.mark.unit
async def test_notify_segment_complete_and_cli_paths(tmp_path: Path) -> None:
    """Covers live UDS index_segment forwarding, shutdown tolerance, ignored paths, and errors."""
    sock = tmp_path / "recorder.sock"
    missing_sock = tmp_path / "missing.sock"

    # Ignored / missing env / missing socket during shutdown drain -> returns True (exit 0)
    assert await notify_segment_complete({"MTX_PATH": "cam_1_live"}, sock) is True
    assert (
        await notify_segment_complete({"MTX_PATH": "cam_1", "MTX_SEGMENT_PATH": ""}, sock)
        is True
    )
    assert (
        await notify_segment_complete(
            {"MTX_PATH": "cam_1", "MTX_SEGMENT_PATH": "/storage/a.mp4"},
            missing_sock,
        )
        is True
    )

    # Stale non-listening socket file (OSError / ConnectionRefusedError) -> tolerated gracefully
    stale_sock = tmp_path / "stale.sock"
    stale_sock.write_text("stale", encoding="utf-8")
    assert (
        await notify_segment_complete(
            {"MTX_PATH": "cam_1", "MTX_SEGMENT_PATH": "/storage/a.mp4"},
            stale_sock,
        )
        is True
    )

    # Live RecorderIpcServer receiving index_segment -> success and explicit rejection paths
    received: list[dict[str, object]] = []
    fail_mode = {"reject": False}

    async def _index_handler(params: dict[str, object]) -> dict[str, object]:
        received.append(params)
        if fail_mode["reject"]:
            raise ValidationError("bad path")
        return {"action": "indexed", "clip_id": 42}

    server = RecorderIpcServer(sock, {"index_segment": _index_handler})
    await server.start()
    try:
        rc_ok = await run_segment_hook(
            argv=["--socket", str(sock)],
            env={"MTX_PATH": "cam_1", "MTX_SEGMENT_PATH": "/storage/recordings/cam_1/clip.mp4"},
        )
        assert rc_ok == 0
        assert received == [{"camera_id": "1", "file_path": "/storage/recordings/cam_1/clip.mp4"}]

        fail_mode["reject"] = True
        rc_err = await run_segment_hook(
            argv=["--socket", str(sock)],
            env={"MTX_PATH": "cam_1", "MTX_SEGMENT_PATH": "/bad/clip.mp4"},
        )
        assert rc_err == 1

        # Default argv=None / env=None path returns 0 safely when MTX_PATH is unset
        assert await run_segment_hook() == 0
    finally:
        await server.stop()
