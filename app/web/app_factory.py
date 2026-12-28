"""FastAPI application factory with security headers, error handlers, and API routers.

Architectural Layer: Interface / Application Factory.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

from app.config import AppConstants
from app.web.container import WebAppContainer
from app.web.dependencies import register_exception_handlers
from app.web.routers import (
    auth,
    cameras,
    events,
    hardware,
    health,
    providers,
    recordings,
    settings,
    streams,
    telemetry,
    ui,
)

_STATIC_DIR = Path(__file__).resolve().parents[1] / "static"

_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "same-origin"),
)


def create_web_app(container: WebAppContainer) -> FastAPI:
    """Construct configured FastAPI control-plane application bound to ``container``."""
    app = FastAPI(
        title="NVR-Forge Control API",
        version=AppConstants.APP_VERSION,
    )
    app.state.container = container
    register_exception_handlers(app)

    @app.middleware("http")
    async def _add_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS:
            response.headers.setdefault(header, value)
        return response

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(providers.router)
    app.include_router(cameras.router)
    app.include_router(hardware.router)
    app.include_router(streams.router)
    app.include_router(recordings.router)
    app.include_router(settings.router)
    app.include_router(events.router)
    app.include_router(telemetry.router)
    app.include_router(ui.router)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    return app
