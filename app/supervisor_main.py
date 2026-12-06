"""Runnable PID-1 supervisor entrypoint orchestrating MediaMTX and nvr-recorder.

Usage:
    python3 -m app.supervisor_main
"""

from __future__ import annotations

import asyncio
import os
import signal

from app.bootstrap import _MEDIAMTX_SECRET_ENV, build_process_supervisor, load_runtime_settings

_SUPERVISOR_POLL_SEC = 1.0


async def run_supervisor_daemon() -> int:  # pragma: no cover
    """Render MediaMTX config, launch supervised children, monitor crashes, and drain cleanly."""
    settings = load_runtime_settings()
    os.environ[_MEDIAMTX_SECRET_ENV] = settings.mediamtx_internal_password
    supervisor = build_process_supervisor(settings, include_web=settings.enable_web)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    await supervisor.start_all()
    try:
        while not stop_event.is_set():
            await supervisor.check_and_restart_crashed()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=_SUPERVISOR_POLL_SEC)
            except TimeoutError:
                continue
    finally:
        await supervisor.drain_and_stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(asyncio.run(run_supervisor_daemon()))
