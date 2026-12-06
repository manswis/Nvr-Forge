"""SPA entry routes and PWA manifest/icon delivery for ``nvr-web``.

Architectural Layer: Interface / Static UI Delivery Router.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

_STATIC_DIR = Path(__file__).resolve().parents[2] / "static"

router = APIRouter(tags=["ui"], include_in_schema=False)


def _index_response() -> FileResponse:
    """Return SPA shell ``index.html`` with ``Cache-Control: no-cache``."""
    return FileResponse(
        path=_STATIC_DIR / "index.html",
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/")
async def spa_root() -> FileResponse:
    """Serve Live Streams / Onboarding SPA shell."""
    return _index_response()


@router.get("/recordings")
async def spa_recordings() -> FileResponse:
    """Serve SPA shell for deep-linked ``/recordings`` route."""
    return _index_response()


@router.get("/telemetry")
async def spa_telemetry() -> FileResponse:
    """Serve SPA shell for deep-linked ``/telemetry`` route."""
    return _index_response()


@router.get("/manifest.json")
async def pwa_manifest() -> FileResponse:
    """Serve standalone PWA Web App Manifest."""
    return FileResponse(
        path=_STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
    )


@router.get("/favicon.svg")
async def pwa_favicon() -> FileResponse:
    """Serve crisp vector NVR-Forge app icon."""
    return FileResponse(
        path=_STATIC_DIR / "icons" / "icon.svg",
        media_type="image/svg+xml",
    )
