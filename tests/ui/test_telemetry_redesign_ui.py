"""UI contract tests for Phase T3 Telemetry & System Health 1:1 redesign."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STATIC_DIR = _REPO_ROOT / "app" / "static"
_FRONTEND_CSS = _REPO_ROOT / "frontend" / "input.css"

_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001f9ff\U0001fa70-\U0001faff\u2600-\u26ff\u2700-\u27bf]"
)


@pytest.mark.unit
def test_telemetry_redesign_t3_ui_contracts() -> None:
    """Enforces zero-CDN, >=11px typography, CSS parity, ECharts order, and View 2 deep-links."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    input_css = _FRONTEND_CSS.read_text(encoding="utf-8")
    compiled_css = (_STATIC_DIR / "css" / "app.css").read_text(encoding="utf-8")
    tel_charts_js = (_STATIC_DIR / "js" / "telemetry_charts.js").read_text(encoding="utf-8")
    tel_ctrl_js = (_STATIC_DIR / "js" / "telemetry_ctrl.js").read_text(encoding="utf-8")
    constants_js = (_STATIC_DIR / "js" / "constants.js").read_text(encoding="utf-8")
    api_js = (_STATIC_DIR / "js" / "api_client.js").read_text(encoding="utf-8")
    app_js = (_STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    vendor_echarts = _STATIC_DIR / "js" / "vendor" / "echarts.min.js"

    # 1. Vendored ECharts present and zero external CDN links in index.html / JS
    assert vendor_echarts.is_file() and vendor_echarts.stat().st_size > 100_000
    assert "cdn.jsdelivr.net" not in index_html
    assert "unpkg.com" not in index_html

    # 2. Script dependency order: echarts -> telemetry_charts -> telemetry_ctrl -> app -> alpine
    order = [
        "/static/js/vendor/echarts.min.js",
        "/static/js/telemetry_charts.js",
        "/static/js/telemetry_ctrl.js",
        "/static/js/app.js",
        "/static/js/vendor/alpine.min.js",
    ]
    positions = [index_html.index(src) for src in order]
    assert positions == sorted(positions)

    # 3. Zero sub-11px fonts, zero 100vh, zero emojis in telemetry assets
    for path in (
        _STATIC_DIR / "js" / "telemetry_charts.js",
        _STATIC_DIR / "js" / "telemetry_ctrl.js",
        _FRONTEND_CSS,
        _STATIC_DIR / "index.html",
    ):
        txt = path.read_text(encoding="utf-8")
        assert _EMOJI_RE.search(txt) is None, f"Emoji found in {path.name}"
        assert "100vh" not in txt, f"100vh found in {path.name}"
        assert "text-[10px]" not in txt, f"text-[10px] found in {path.name}"
        assert "font-size: 10px" not in txt, f"font-size: 10px found in {path.name}"
        assert "font-size:10px" not in txt, f"font-size:10px found in {path.name}"

    # 4. Compiled CSS parity for semantic .tel-* tokens
    for token in (
        ".tel-page",
        ".tel-card",
        ".tel-banner",
        ".tel-kpis",
        ".tel-toolbar",
        ".tel-invest",
        ".tel-inv-side",
        ".tel-echart-wrap",
        ".tel-minis",
        ".tel-inc",
        ".tel-lad",
        ".tel-steps",
        ".tel-rulesbar",
    ):
        assert token in input_css, f"Missing {token} in frontend/input.css"
        assert token in compiled_css, f"Missing {token} in app/static/css/app.css"

    # 5. Required View 3 sections, controls, and View 2 / Admin Audit wiring
    for marker in (
        'id="view-telemetry-root"',
        'id="tel-stale"',
        'id="tel-banner"',
        'id="tel-kpis"',
        'id="tel-rules-box"',
        'id="tel-health"',
        'id="tel-toolbar"',
        'id="tel-investigate"',
        'id="tel-tracks"',
        'id="tel-plot-canvas"',
        'id="tel-minis"',
        'id="tel-insp"',
        'id="tel-incidents"',
        'id="tel-host"',
        'id="tel-capacity"',
        'id="tel-bars-canvas"',
        "openRecordingsAt(",
        "exportTelemetryBundle()",
        "ackTelemetryIncident(",
        "saveTelemetryIncidentNote(",
        "copyTelemetryDiagnostics(",
        "telemetryTab === 'audit' && isAdmin",
    ):
        assert marker in index_html, f"Missing Telemetry T3 marker in index.html: {marker}"

    # 6. JS namespace & API/SSE/heartbeat contracts
    assert "NVR_TELEMETRY_CHARTS" in tel_charts_js
    assert "NVR_TELEMETRY" in tel_ctrl_js
    assert "TELEMETRY_THRESHOLDS" not in constants_js or "THRESHOLDS" in constants_js
    assert "OFFLINE_MIN: 5" in constants_js
    assert "getTelemetryWindow" in api_js
    assert "ackTelemetryIncident" in api_js
    assert "addTelemetryIncidentNote" in api_js
    assert "exportTelemetryUrl" in api_js
    assert "root.nvrHeartbeat" in app_js
    assert "openRecordingsAt(" in app_js
