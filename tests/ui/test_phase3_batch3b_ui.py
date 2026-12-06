"""Exhaustive Batch 3B UI contract, static delivery, and /api/system/reconcile tests."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.bootstrap import build_web_app, build_web_container, load_runtime_settings
from app.config import AppConstants
from app.web.app_factory import create_web_app
from app.web.container import WebAppContainer

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STATIC_DIR = _REPO_ROOT / "app" / "static"
_FRONTEND_CSS = _REPO_ROOT / "frontend" / "input.css"

_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001f9ff\U0001fa70-\U0001faff\u2600-\u26ff\u2700-\u27bf]"
)


class _StubIpc:
    """Configurable RecorderIpcClient test double for reconcile endpoint branch coverage."""

    def __init__(
        self,
        reply: dict[str, object] | None = None,
        exc: Exception | None = None,
    ) -> None:
        self._reply = reply if reply is not None else {"ok": True, "data": {"indexed": 2}}
        self._exc = exc
        self.actions: list[str] = []

    async def call(
        self,
        action: str,
        params: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self.actions.append(action)
        if self._exc is not None:
            raise self._exc
        return self._reply


@pytest.mark.unit
def test_phase3_batch3b_cupertino_and_views_contract() -> None:
    """Enforces Batch 3B design invariants, modular controllers, and View 2-5 markers."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    input_css = _FRONTEND_CSS.read_text(encoding="utf-8")

    # 1. Zero Unicode emojis, zero text-[10px], zero 100vh across ALL UI files
    ui_files = [_STATIC_DIR / "index.html", _FRONTEND_CSS] + sorted(
        p for p in (_STATIC_DIR / "js").glob("*.js")
    )
    for path in ui_files:
        text = path.read_text(encoding="utf-8")
        assert _EMOJI_RE.search(text) is None, f"Disallowed Unicode emoji in {path.name}"
        assert "text-[10px]" not in text, f"Sub-11px class in {path.name}"
        assert "100vh" not in text, f"Use 100dvh instead of 100vh in {path.name}"

    # 2. Required Batch 3B CSS primitives
    for css_token in (".ui-kpi-grid", ".ui-kpi-tile", ".ui-timeline-track", ".ui-split-settings"):
        assert css_token in input_css, f"Missing Batch 3B CSS class: {css_token}"

    # 3. Deferred modular scripts loaded in deterministic dependency order before alpine.min.js
    expected_scripts = [
        "/static/js/constants.js",
        "/static/js/theme.js",
        "/static/js/api_client.js",
        "/static/js/layout_store.js",
        "/static/js/player.js",
        "/static/js/auth.js",
        "/static/js/recordings_ctrl.js",
        "/static/js/charts.js",
        "/static/js/settings_ctrl.js",
        "/static/js/app.js",
        "/static/js/vendor/alpine.min.js",
    ]
    positions = [index_html.index(src) for src in expected_scripts]
    assert positions == sorted(positions), "Deferred UI scripts must load in strict order"

    # 4. View 2 (Recordings/Timeline/VOD), View 3 (Telemetry/SVG), View 4 (Per-Cam), View 5 (Split)
    for marker in (
        "Export Time Range",
        "Auto-Play Next Clip",
        "Download ZIP",
        "H.264 Compat",
        "USB Usage Breakdown (14 Days)",
        "Daily Recording Volume (14-Day Bars)",
        "ui-kpi-grid",
        "openCameraSheet(cam, 'nvr')",
        "Show Widget on Live Home",
        "Night Vision (IRCutFilterMode)",
        "Warning: Switching an LTE 4G camera to Wi-Fi",
        "Advanced Raw JSON Inspector (IPCam 2.1.0)",
        "Format TF Card...",
        "Filter settings...",
        "Run Reconcile Now",
        "Send Test Webhook",
        "Export Configuration JSON",
        "k.key_prefix",
    ):
        assert marker in index_html, f"Missing required Batch 3B UI marker: {marker}"

    # 5. Controller purity & exported namespaces
    rec_js = (_STATIC_DIR / "js" / "recordings_ctrl.js").read_text(encoding="utf-8")
    charts_js = (_STATIC_DIR / "js" / "charts.js").read_text(encoding="utf-8")
    cfg_js = (_STATIC_DIR / "js" / "settings_ctrl.js").read_text(encoding="utf-8")
    assert "NVR_RECORDINGS" in rec_js and "projectClipToTimeline" in rec_js
    assert "NVR_CHARTS" in charts_js and "buildStorageDonut" in charts_js
    assert "NVR_SETTINGS" in cfg_js and "buildIpcamPatchPayload" in cfg_js


@pytest.mark.integration
async def test_batch3b_static_assets_and_reconcile_endpoint_all_branches(
    tmp_path: Path,
) -> None:
    """Covers static Batch 3B assets, RBAC, and every branch of POST /api/system/reconcile."""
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

    def _with_ipc(ipc: Any) -> httpx.ASGITransport:
        base = build_web_container(settings)
        swapped = WebAppContainer(
            auth_service=base.auth_service,
            provider_service=base.provider_service,
            camera_service=base.camera_service,
            usb_guard=base.usb_guard,
            stream_proxy=base.stream_proxy,
            vod_service=base.vod_service,
            netsdk_client=base.netsdk_client,
            settings_service=base.settings_service,
            event_bus=base.event_bus,
            ipc_client=ipc,
        )
        return httpx.ASGITransport(app=create_web_app(swapped))

    # 1. Static delivery + Admin setup + Viewer RBAC + positive reconcile
    ipc_ok = _StubIpc(reply={"ok": True, "data": {"indexed": 3, "orphans_removed": 0}})
    async with httpx.AsyncClient(transport=_with_ipc(ipc_ok), base_url="http://testserver") as c:
        for asset in (
            "/static/js/recordings_ctrl.js",
            "/static/js/charts.js",
            "/static/js/settings_ctrl.js",
            "/static/js/api_client.js",
            "/static/js/app.js",
        ):
            r = await c.get(asset)
            assert r.status_code == 200 and len(r.text) > 100

        # Unauthenticated reconcile -> 401
        assert (await c.post("/api/system/reconcile")).status_code == 401

        # Setup admin
        assert (
            await c.post(
                "/api/auth/setup",
                json={"username": "admin", "password": "AdminPassword123", "timezone": "UTC"},
            )
        ).status_code == 201

        # Positive admin reconcile -> 200 with IPC data
        rec_ok = await c.post("/api/system/reconcile")
        assert rec_ok.status_code == 200
        assert rec_ok.json() == {"indexed": 3, "orphans_removed": 0}
        assert "reconcile_now" in ipc_ok.actions

        # Verify API key response field matches index.html (key_prefix)
        key_r = await c.post("/api/auth/api-keys", json={"name": "HA", "role": "viewer"})
        assert key_r.status_code == 201
        assert "key_prefix" in key_r.json()["api_key"]
        viewer_key = key_r.json()["plaintext_key"]

        # Viewer RBAC on /api/system/reconcile -> 403
        async with httpx.AsyncClient(
            transport=_with_ipc(ipc_ok), base_url="http://testserver"
        ) as vc:
            forb = await vc.post(
                "/api/system/reconcile",
                headers={"Authorization": f"Bearer {viewer_key}"},
            )
            assert forb.status_code == 403

        admin_key = (
            await c.post("/api/auth/api-keys", json={"name": "Ops", "role": "admin"})
        ).json()["plaintext_key"]

    auth_hdr = {"Authorization": f"Bearer {admin_key}"}

    # 2. Non-dict data envelope -> returns {}
    async with httpx.AsyncClient(
        transport=_with_ipc(_StubIpc(reply={"ok": True, "data": "done"})),
        base_url="http://testserver",
    ) as c:
        r = await c.post("/api/system/reconcile", headers=auth_hdr)
        assert r.status_code == 200 and r.json() == {}

    # 3. ipc_client is None -> 502 MediaServerError
    async with httpx.AsyncClient(transport=_with_ipc(None), base_url="http://testserver") as c:
        assert (await c.post("/api/system/reconcile", headers=auth_hdr)).status_code == 502

    # 4. IPC raises OSError -> 502 MediaServerError
    async with httpx.AsyncClient(
        transport=_with_ipc(_StubIpc(exc=OSError("socket gone"))),
        base_url="http://testserver",
    ) as c:
        assert (await c.post("/api/system/reconcile", headers=auth_hdr)).status_code == 502

    # 5. IPC returns ok=False -> 502 MediaServerError
    async with httpx.AsyncClient(
        transport=_with_ipc(_StubIpc(reply={"ok": False, "error": "storage offline"})),
        base_url="http://testserver",
    ) as c:
        assert (await c.post("/api/system/reconcile", headers=auth_hdr)).status_code == 502

    # 6. Smoke-check default build_web_app serves SPA routes cleanly
    app = build_web_app(settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as c:
        assert (await c.get("/recordings")).status_code == 200
        assert (await c.get("/telemetry")).status_code == 200
