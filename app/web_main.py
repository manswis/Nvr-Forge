"""Runnable entrypoint for the ``nvr-web`` FastAPI control-plane server.

Usage:
    python3 -m app.web_main
"""

from __future__ import annotations

import logging

import uvicorn

from app.bootstrap import build_web_app, load_runtime_settings

logger = logging.getLogger(__name__)


def run_web_server() -> int:  # pragma: no cover
    """Build wired FastAPI control plane and serve on configured host/port."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [web:%(name)s] %(levelname)s %(message)s",
    )
    settings = load_runtime_settings()
    app = build_web_app(settings)
    warning = app.state.container.auth_service.no_auth_warning
    if warning:
        logger.warning(warning)
    uvicorn.run(
        app,
        host=settings.web_host,
        port=settings.web_port,
        log_level="info",
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_web_server())
