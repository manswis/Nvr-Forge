"""UI contract & guardrail tests for Phase R1.3-R1.6 Recordings View redesign."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_STATIC_DIR = _ROOT / "app" / "static"
_FRONTEND_CSS = _ROOT / "frontend" / "input.css"

_EMOJI_RE = re.compile(
    r"[\U0001f300-\U0001f9ff\U0001fa70-\U0001faff\u2600-\u26ff\u2700-\u27bf]"
)


def _extract_view2_and_delete_modal_html(index_html: str) -> str:
    """Slice View 2 (#view-recordings-root) and the Admin Range Delete modal markup."""
    start = index_html.index('id="view-recordings-root"')
    end = index_html.index("<!-- VIEW 3: TELEMETRY", start)
    view2 = index_html[start:end]
    if "recDeleteModal.open" in index_html:
        m_start = index_html.index("recDeleteModal.open")
        view2 += "\n" + index_html[max(0, m_start - 120) : m_start + 2600]
    return view2


@pytest.mark.unit
def test_recordings_redesign_assets_hygiene_and_compiled_css() -> None:
    """Verifies zero emojis/CDN/sub-11px/vh and that every View 2 static CSS class is compiled."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    input_css = _FRONTEND_CSS.read_text(encoding="utf-8")
    compiled_css = (_STATIC_DIR / "css" / "app.css").read_text(encoding="utf-8")

    js_files = [
        _STATIC_DIR / "js" / "constants.js",
        _STATIC_DIR / "js" / "api_client.js",
        _STATIC_DIR / "js" / "recordings_ctrl.js",
        _STATIC_DIR / "js" / "recordings_player.js",
        _STATIC_DIR / "js" / "recordings_timeline.js",
        _STATIC_DIR / "js" / "recordings_sync.js",
        _STATIC_DIR / "js" / "app.js",
    ]
    for path in js_files:
        assert path.exists(), f"Missing frontend module: {path.name}"
        text = path.read_text(encoding="utf-8")
        assert _EMOJI_RE.search(text) is None, f"Disallowed Unicode emoji in {path.name}"
        assert "text-[10px]" not in text, f"Sub-11px class in {path.name}"
        assert "100vh" not in text, f"Use 100dvh instead of 100vh in {path.name}"

    view2_html = _extract_view2_and_delete_modal_html(index_html)
    assert "http://" not in view2_html and "https://" not in view2_html, "No CDN links in View 2"
    for svg_block in re.findall(r"<svg\b[\s\S]*?</svg>", view2_html, flags=re.IGNORECASE):
        assert "<template" not in svg_block.lower(), "HTML5 forbids <template> inside <svg>"

    required_rec_classes = (
        ".ui-rec-player-stage",
        ".ui-rec-player-pill",
        ".ui-rec-transport",
        ".ui-rec-timeline-shell",
        ".ui-rec-lanes-scroll",
        ".ui-rec-lane-row",
        ".ui-rec-lane-gutter",
        ".ui-rec-lane-track",
        ".ui-rec-popover",
        ".ui-rec-popover-left",
        ".ui-rec-popover-right",
        ".ui-rec-cal-grid",
        ".ui-rec-cal-day",
        ".ui-rec-cal-dot",
        ".ui-rec-live-btn",
        ".ui-rec-range-bar",
        ".ui-rec-hover-card",
        ".ui-rec-hover-thumb",
        ".ui-rec-sync-strip",
        ".ui-rec-sync-tile",
        ".ui-rec-stage-layout",
        ".ui-rec-overlay-tl",
        ".ui-rec-overlay-tr",
        ".ui-rec-center-overlay",
        ".ui-rec-vol-slider",
        ".ui-rec-swatch-box",
    )
    for cls in required_rec_classes:
        assert cls in input_css, f"Missing CSS source rule {cls} in frontend/input.css"
        assert cls in compiled_css, f"Missing compiled CSS rule {cls} in app/static/css/app.css"


@pytest.mark.unit
def test_recordings_redesign_guardrails_g1_to_g4_and_lifecycle() -> None:
    """Enforces Guardrails G1-G4, dual-<video> lifecycle cleanup, and keyboard/a11y parity."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    constants_js = (_STATIC_DIR / "js" / "constants.js").read_text(encoding="utf-8")
    api_js = (_STATIC_DIR / "js" / "api_client.js").read_text(encoding="utf-8")
    ctrl_js = (_STATIC_DIR / "js" / "recordings_ctrl.js").read_text(encoding="utf-8")
    player_js = (_STATIC_DIR / "js" / "recordings_player.js").read_text(encoding="utf-8")
    timeline_js = (_STATIC_DIR / "js" / "recordings_timeline.js").read_text(encoding="utf-8")
    app_js = (_STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")

    # Guardrail G1: Unlock both <video> slots, sync audio/rate on swaps, dynamic preload lead
    assert "unlockBothSlots()" in player_js
    assert "_syncMediaProps(" in player_js
    assert "PRELOAD_MIN_SEC: 8" in constants_js
    assert "PRELOAD_RATE_MULTIPLIER: 3" in constants_js
    assert "computePreloadLeadSec" in ctrl_js
    assert "Math.max(" in ctrl_js
    assert 'id="nvr-rec-video-a"' in index_html
    assert 'id="nvr-rec-video-b"' in index_html

    # Guardrail G2: Zero HTTP 206 scrub storms — pointermove previews only; pointerup commits seek
    assert "onPreviewSeek" in timeline_js
    assert "onCommitSeek" in timeline_js
    assert "Strictly commit <video> seek ONLY on pointerup" in timeline_js
    assert "commitSeek" not in timeline_js

    # Guardrail G3: media_offset_sec respected + tp: null tolerated + canonical endpoints wired
    assert "media_offset_sec" in ctrl_js
    assert "getRecordingsIndex" in api_js
    assert "getRecordingsCoverage" in api_js
    assert "getRecordingsDays" in api_js
    assert "lockRecordingsRange" in api_js
    assert "deleteRecordingsRange" in api_js
    assert "HOVER_CLAMP_PAD_PX" in constants_js
    assert "MINUTES_PER_DAY" in constants_js

    # Guardrail G4: Admin RBAC + dry_run Range Delete modal + ZIP preserved + LIVE wired
    assert "recDeleteModal" in index_html
    assert "openRangeDeleteConfirm" in app_js
    assert "confirmRangeDelete" in app_js
    assert 'this.authStatus.role !== "admin"' in app_js
    assert "dry_run" in api_js
    assert "downloadSelectedZip" in app_js
    assert "Download ZIP" in index_html
    assert "openActiveCameraLive()" in index_html
    assert "openActiveCameraLive()" in app_js

    # Lifecycle & accessibility invariants
    assert app_js.count("teardownRecordingsWorkspace()") >= 2
    assert "initRecordingsWorkspace()" in app_js
    assert "AbortController" in app_js
    assert 'role="slider"' in index_html
    assert 'aria-live="polite"' in index_html

    # Phase R2 trickplay sprite preview card & bounded LRU cache
    assert "computeSpriteFrame" in timeline_js
    assert "preloadSprite" in timeline_js
    assert "MAX_SPRITE_CACHE = 24" in timeline_js
    assert "recHoverInfo.thumb" in index_html
    assert "ui-rec-hover-thumb" in index_html
    assert "dataset.recLane" in app_js

    # Phase R4: Pause on List/route leave, Quick-Preview modal + Timeline escalation, Sync Grid + Make Primary
    sync_js = (_STATIC_DIR / "js" / "recordings_sync.js").read_text(encoding="utf-8")
    assert "MAX_SYNC_VIDEO_TILES: 4" in constants_js
    assert "SYNC_DRIFT_THRESHOLD_MS: 750" in constants_js
    assert "SyncPlaybackCoordinator" in sync_js
    assert "entry.el.muted = true" in sync_js
    assert "openRecQuickPreview" in index_html
    assert "openQuickPreviewInTimeline" in index_html
    assert "Make Primary" in index_html
    assert "promoteSyncCamera" in app_js
    assert "this._recPlayer.pause()" in app_js
    assert "ui-rec-stage-layout" in index_html
    assert "setRecSyncLimit" in app_js
    assert "toggleRecSyncFocused" in app_js
    assert "Grid View" in index_html
