"""Runnable headless entrypoint for the ``nvr-recorder`` daemon.

Usage:
    python3 -m app.recorder_main
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.bootstrap import build_recorder_manager, load_runtime_settings


async def run_recorder_daemon() -> int:  # pragma: no cover
    """Start RecorderManager, wait until SIGTERM/SIGINT, and shut down gracefully."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [recorder:%(name)s] %(levelname)s %(message)s",
    )
    settings = load_runtime_settings()
    manager = build_recorder_manager(settings)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    await manager.start()
    try:
        await stop_event.wait()
    finally:
        await manager.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(asyncio.run(run_recorder_daemon()))
