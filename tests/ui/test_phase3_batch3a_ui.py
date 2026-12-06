"""Exhaustive backend static-delivery and Cupertino UI contract tests for Phase 3 Batch 3A."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request, Response

from app.bootstrap import build_web_app, load_runtime_settings
from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.models import AuthPrincipal
from app.web.routers.auth import _refresh_sliding_cookie

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STATIC_DIR = _REPO_ROOT / "app" / "static"
_FRONTEND_CSS = _REPO_ROOT / "frontend" / "input.css"

# Broad Unicode emoji range check enforcing crisp 1.5px inline SVG icons only.
_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001f9ff\U0001fa70-\U0001faff\u2600-\u26ff\u2700-\u27bf]"
)


@pytest.mark.unit
def test_cupertino_design_system_and_pwa_contract() -> None:
    """Enforces zero-emoji, zero-CDN, zero-10px, 100dvh, 6-accent, and PWA design laws."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    input_css = _FRONTEND_CSS.read_text(encoding="utf-8")
    manifest = json.loads((_STATIC_DIR / "manifest.json").read_text(encoding="utf-8"))

    # 1. PWA Manifest & Viewport Mechanics
    assert manifest["display"] == "standalone"
    assert manifest["background_color"] == "#09090B"
    assert "viewport-fit=cover" in index_html
    assert 'name="apple-mobile-web-app-capable" content="yes"' in index_html
    assert 'rel="manifest" href="/manifest.json"' in index_html

    # 2. Zero runtime CDN links & no Alpine v3 double-init in index.html
    assert not re.search(r'(?:src|href)=["\']https?://', index_html)
    assert 'x-init="init()"' not in index_html

    # 3. Zero Unicode emojis & zero text-[10px] & zero 100vh across UI sources
    ui_files = [_STATIC_DIR / "index.html", _FRONTEND_CSS] + sorted(
        p for p in (_STATIC_DIR / "js").glob("*.js")
    )
    for path in ui_files:
        text = path.read_text(encoding="utf-8")
        assert _EMOJI_RE.search(text) is None, f"Disallowed Unicode emoji in {path.name}"
        assert "text-[10px]" not in text, f"Sub-11px font class in {path.name}"
        assert "100vh" not in text, f"Use 100dvh instead of 100vh in {path.name}"

    # 4. Zero-FOUC inline script in <head> before stylesheets
    head_section = index_html.split("</head>", maxsplit=1)[0]
    assert "nvr_theme_mode" in head_section
    assert "nvr_accent" in head_section
    assert "nvr_font_scale" in head_section

    # 5. Cupertino surfaces, 6 WCAG-AA accents, overscroll lock & reduced-motion
    for token in (
        "--rgb-canvas: 9 9 11",
        "--rgb-canvas: 244 244 245",
        'data-accent="blue"',
        'data-accent="indigo"',
        'data-accent="emerald"',
        'data-accent="violet"',
        'data-accent="rose"',
        'data-accent="amber"',
        "overscroll-behavior-y: none",
        "prefers-reduced-motion: reduce",
        ".pb-safe",
        ".ui-panel",
        ".ui-list-group",
        ".ui-sheet",
        ".onboarding-wizard-shell",
        ".live-widget-maximized",
        ".live-resize-grip",
    ):
        assert token in input_css, f"Missing required CSS contract token: {token}"

    # 6. Required Live Widget, Accessibility, and Onboarding markers in index.html
    for marker in (
        'autocomplete="username"',
        "new-password",
        "current-password",
        "tabular-nums",
        "min-w-0",
        "truncate",
        "Switch to H.264 Compat",
        "Paused for Mobile App",
        "Show All Cameras",
        "Import from TrueCloud",
        "Reset Layout",
        "live-resize-grip",
        "grid-cols-1 md:grid-cols-12 gap-4",
    ):
        assert marker in index_html, f"Missing required UI marker: {marker}"

    # 7. Layout store & constants JS invariants
    constants_js = (_STATIC_DIR / "js" / "constants.js").read_text(encoding="utf-8")
    layout_js = (_STATIC_DIR / "js" / "layout_store.js").read_text(encoding="utf-8")
    player_js = (_STATIC_DIR / "js" / "player.js").read_text(encoding="utf-8")
    assert "nvr_live_layout_v1" in constants_js
    assert "md:col-span-4" in constants_js and "md:col-span-6" in constants_js
    assert "md:col-span-12" in constants_js
    assert "reconcileLayout" in layout_js and "snapSpanFromDelta" in layout_js
    assert "RTCRtpReceiver.getCapabilities" in player_js


@pytest.mark.integration
async def test_spa_routes_static_assets_timezone_onboarding_and_30d_sliding_cookie(
    tmp_path: Path,
) -> None:
    """Verifies SPA routes, static files, browser timezone onboarding, and 30d sliding cookie."""
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir()
    (storage_dir / AppConstants.USB_SENTINEL_FILENAME).write_text("ok\n", encoding="utf-8")

    settings = load_runtime_settings(
        {
            "NVR_DATA_DIR": str(tmp_path / "data"),
            "NVR_STORAGE_DIR": str(storage_dir),
            "NVR_LEASES_DIR": str(tmp_path / "leases"),
            "NVR_REQUIRE_SEPARATE_USB_MOUNT": "false",
        }
    )
    app = build_web_app(settings)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for spa_path in ("/", "/recordings", "/telemetry"):
            r = await client.get(spa_path)
            assert r.status_code == 200
            assert "text/html" in r.headers["content-type"]
            assert "NVR Forge" in r.text

        manifest_r = await client.get("/manifest.json")
        assert manifest_r.status_code == 200
        assert manifest_r.json()["display"] == "standalone"

        fav_r = await client.get("/favicon.svg")
        assert fav_r.status_code == 200 and "<svg" in fav_r.text

        css_r = await client.get("/static/css/app.css")
        assert css_r.status_code == 200 and "--rgb-canvas" in css_r.text

        js_r = await client.get("/static/js/layout_store.js")
        assert js_r.status_code == 200 and "reconcileLayout" in js_r.text

        alpine_r = await client.get("/static/js/vendor/alpine.min.js")
        assert alpine_r.status_code == 200 and "Alpine" in alpine_r.text

        # First-run onboarding saves browser timezone & sets 30-day HttpOnly cookie
        setup_r = await client.post(
            "/api/auth/setup",
            json={
                "username": "admin",
                "password": "AdminPassword123",
                "timezone": "America/Toronto",
            },
        )
        assert setup_r.status_code == 201
        cookie_hdr = setup_r.headers.get("set-cookie", "")
        assert f"Max-Age={AppConstants.AUTH_SESSION_TTL_SEC}" in cookie_hdr
        assert "HttpOnly" in cookie_hdr

        # Persisted timezone visible in /api/settings
        cfg_r = await client.get("/api/settings")
        assert cfg_r.status_code == 200
        assert cfg_r.json()["timezone"] == "America/Toronto"

        # Sliding cookie renewal on /api/auth/me & /api/auth/status
        me_r = await client.get("/api/auth/me")
        assert me_r.status_code == 200
        assert f"Max-Age={AppConstants.AUTH_SESSION_TTL_SEC}" in me_r.headers.get("set-cookie", "")

        # API key auth does NOT emit a session cookie on /api/auth/me
        key_r = await client.post("/api/auth/api-keys", json={"name": "Script", "role": "admin"})
        raw_key = key_r.json()["plaintext_key"]
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api_c:
            me_key_r = await api_c.get(
                "/api/auth/me", headers={"Authorization": f"Bearer {raw_key}"}
            )
            assert me_key_r.status_code == 200
            assert "set-cookie" not in me_key_r.headers

    # Directly cover _refresh_sliding_cookie when principal's backing user was deleted
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/auth/me",
        "headers": [],
        "query_string": b"",
    }
    dummy_resp = Response()
    _refresh_sliding_cookie(
        dummy_resp,
        Request(scope),
        app.state.container,
        AuthPrincipal("missing_uid", "gone", UserRole.ADMIN, "cookie"),
    )
    assert "set-cookie" not in dummy_resp.headers
