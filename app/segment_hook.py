"""MediaMTX ``runOnRecordSegmentComplete`` hook forwarding closed clips to UDS IPC.

Architectural Layer: Application Entrypoint / MediaMTX Hook Adapter.
Security Invariant: Reads ``MTX_PATH`` and ``MTX_SEGMENT_PATH`` strictly from process
environment (zero shell interpolation of dynamic paths) and talks only to the 0600 UDS.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.services.recorder_ipc import send_recorder_ipc_command

_HOOK_IPC_TIMEOUT_SEC = 5.0
_SOCKET_FLAG = "--socket"


def extract_camera_id_from_mtx_path(mtx_path: str) -> str | None:
    """Extract camera_id from MediaMTX ``cam_<id>`` path, ignoring ``_live`` or invalid paths."""
    clean = mtx_path.strip()
    if not clean.startswith(AppConstants.MEDIAMTX_PATH_PREFIX):
        return None
    if clean.endswith(AppConstants.MEDIAMTX_LIVE_SUFFIX):
        return None
    camera_id = clean[len(AppConstants.MEDIAMTX_PATH_PREFIX) :]
    return camera_id or None


def build_segment_complete_command(
    socket_path: Path,
    python_executable: str | None = None,
) -> str:
    """Build shell-safe ``runOnRecordSegmentComplete`` command invoking ``app.segment_hook``."""
    py_exe = python_executable or sys.executable
    return (
        f"{shlex.quote(py_exe)} -m app.segment_hook "
        f"{_SOCKET_FLAG} {shlex.quote(str(socket_path))}"
    )


def resolve_hook_socket_path(
    argv: Sequence[str],
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve recorder UDS path from ``--socket`` CLI arg, env var, or default constant."""
    args = list(argv)
    if _SOCKET_FLAG in args:
        idx = args.index(_SOCKET_FLAG)
        if idx + 1 < len(args) and args[idx + 1].strip():
            return Path(args[idx + 1].strip())
    source = env if env is not None else os.environ
    from_env = source.get("NVR_IPC_SOCKET", "").strip()
    return Path(from_env) if from_env else Path(AppConstants.RECORDER_UDS_DEFAULT_PATH)


async def notify_segment_complete(
    env: Mapping[str, str],
    socket_path: Path,
    timeout_sec: float = _HOOK_IPC_TIMEOUT_SEC,
) -> bool:
    """Send ``index_segment`` over UDS IPC for a completed MediaMTX recording segment.

    Returns True when indexed (or intentionally ignored/tolerated during shutdown drain),
    and False only if the recorder explicitly returned an error response.
    """
    camera_id = extract_camera_id_from_mtx_path(env.get("MTX_PATH", ""))
    segment_path = env.get("MTX_SEGMENT_PATH", "").strip()
    if camera_id is None or not segment_path:
        return True
    if not socket_path.exists():
        return True
    try:
        reply = await send_recorder_ipc_command(
            socket_path=socket_path,
            action="index_segment",
            params={"camera_id": camera_id, "file_path": segment_path},
            timeout_sec=timeout_sec,
        )
    except (OSError, TimeoutError, ValidationError):
        return True
    return bool(reply.get("ok"))


async def run_segment_hook(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run segment hook CLI returning 0 on success/no-op and 1 on explicit RPC rejection."""
    args = list(sys.argv[1:]) if argv is None else list(argv)
    source = os.environ if env is None else env
    sock_path = resolve_hook_socket_path(args, source)
    ok = await notify_segment_complete(source, sock_path)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(asyncio.run(run_segment_hook()))
