"""Exhaustive Batch 3B UI contract, static delivery, and /api/system/reconcile tests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.bootstrap import build_web_app, build_web_container, load_runtime_settings
from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import FieldStatus, UserRole
from app.domain.hw_registry import HW_ACTION_REGISTRY, HW_MODEL_PROFILES
from app.domain.models import AuthPrincipal, CameraRecord, ClockSyncStatus
from app.schemas.cameras import CameraResponse
from app.services.hardware_service import HardwareSettingsService
from app.services.kp2p.netsdk_client import (
    Kp2pNetSdkTransport,
    NetSdkClient,
    _merge_ipcam_settings,
    _parse_cached_bundle,
)
from app.services.kp2p.protocol import build_setup_json_payload, decode_setup_json_payload
from app.services.vault import AesGcmVault, load_or_create_master_key
from app.web.app_factory import create_web_app
from app.web.container import UdsRecorderIpcClient, WebAppContainer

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
    #    and zero <template> nested inside <svg> (HTML5 forbids <template> inside SVG)
    for svg_block in re.findall(r"<svg\b[\s\S]*?</svg>", index_html, flags=re.IGNORECASE):
        assert "<template" not in svg_block.lower(), "HTML5 forbids <template> inside <svg>"
    ui_files = [_STATIC_DIR / "index.html", _FRONTEND_CSS] + sorted(
        p for p in (_STATIC_DIR / "js").glob("*.js")
    )
    for path in ui_files:
        text = path.read_text(encoding="utf-8")
        assert _EMOJI_RE.search(text) is None, f"Disallowed Unicode emoji in {path.name}"
        assert "text-[10px]" not in text, f"Sub-11px class in {path.name}"
        assert "100vh" not in text, f"Use 100dvh instead of 100vh in {path.name}"

    # 2. Required Batch 3B & Phase R4b CSS primitives (modals, switches, weekly matrix, time picker)
    compiled_css = (_STATIC_DIR / "css" / "app.css").read_text(encoding="utf-8")
    for css_token in (
        ".ui-kpi-grid",
        ".ui-kpi-tile",
        ".ui-timeline-track",
        ".ui-split-settings",
        ".ui-modal-backdrop",
        ".ui-modal-panel",
        ".ui-modal-md",
        ".ui-switch",
        ".ui-settings-rail",
        ".ui-week-matrix",
        ".ui-week-row",
        ".ui-week-track",
        ".ui-time-pill",
        ".ui-time-picker",
        ".ui-time-grid",
        ".ui-time-grid-24",
        ".ui-time-cell",
        ".ui-preset-chip",
        ".ui-hw-field-row",
        ".ui-hw-field-child",
        ".ui-hw-field-main",
        ".ui-hw-slider-wrap",
        ".ui-hw-range",
        ".ui-hw-status-note",
        ".ui-hw-empty",
        ".ui-hw-chip-grid",
        ".ui-btn-danger:disabled",
        ".ui-live-tile",
        ".ui-live-scrim-top",
        ".ui-live-scrim-bottom",
        ".ui-live-glass-pill",
        ".ui-live-icon-btn",
        ".ui-live-popover",
        ".ui-live-badge-tl",
        ".ui-live-badge-tr",
        "align-self: start",
        "container-type: inline-size",
        "@container (max-width: 360px)",
        "appearance: none",
    ):
        assert css_token in input_css, f"Missing Batch 3B / Phase R4b / H2 CSS class: {css_token}"
    assert input_css.index(".live-widget-maximized") > input_css.index(".ui-live-tile"), (
        ".live-widget-maximized must follow .ui-live-tile in input.css so position:fixed wins"
    )
    for compiled_token in (
        ".ui-week-matrix",
        ".ui-week-row",
        ".ui-week-track",
        ".ui-time-pill",
        ".ui-time-picker",
        ".ui-time-grid",
        ".ui-time-grid-24",
        ".ui-time-cell",
        ".ui-preset-chip",
        ".ui-hw-field-row",
        ".ui-hw-field-child",
        ".ui-hw-field-main",
        ".ui-hw-slider-wrap",
        ".ui-hw-range",
        ".ui-hw-status-note",
        ".ui-hw-empty",
        ".ui-hw-chip-grid",
        ".ui-btn-danger:disabled",
        ".ui-live-tile",
        ".ui-live-scrim-top",
        ".ui-live-scrim-bottom",
        ".ui-live-glass-pill",
        ".ui-live-icon-btn",
        ".ui-live-popover",
        ".ui-live-badge-tl",
        ".ui-live-badge-tr",
        "align-self:start",
        "container-type:inline-size",
        "@container (max-width: 360px)",
    ):
        assert compiled_token in compiled_css, (
            f"Uncompiled Phase R4b / H2 CSS class: {compiled_token}"
        )
    assert compiled_css.index(".live-widget-maximized") > compiled_css.index(".ui-live-tile"), (
        ".live-widget-maximized must follow .ui-live-tile in app.css so position:fixed wins"
    )
    assert "grid-cols-1 md:grid-cols-12 gap-4 items-start" in index_html, (
        "Live grid must use items-start so mixed-width tiles never stretch vertically"
    )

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
        "/static/js/schedule_ctrl.js",
        "/static/js/hardware_ctrl.js",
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
        "Load hardware settings from camera",
        "Unsupported firmware — read-only",
        "About This Device",
        "Camera Alerts",
        "Screen &amp; Sound",
        "Advanced Device Settings",
        "Hardware Maintenance",
        "Carrier / Local IP",
        "MAC Address",
        "Signal Strength",
        "Sync Device Time Now",
        "Raw JSON Inspector (Read-Only)",
        "Format TF Card...",
        "Filter settings...",
        "Run Reconcile Now",
        "Send Test Webhook",
        "Export Configuration JSON",
        "k.key_prefix",
        "Refresh from Camera",
        "cameraHwCacheBadge",
        "ui-modal-backdrop",
        "ui-modal-panel ui-modal-md",
        "ui-switch",
        "zoomLevelOptions",
        "absolute inset-0 origin-center",
        "@pointerdown.stop",
        "cameraHasLight(cam)",
        "cameraConnectionTitle(cam)",
        "cameraVisualState(cam)",
        "animate-spin",
        "Play All Audio Simultaneously",
        "lastFrames[cam.id]",
        "Camera Disabled",
        "Enable Camera",
        "Waking camera...",
        "Camera Busy (Mobile App Active)",
        "Couldn't Wake Camera",
        "cameraRecordingBadge(cam)",
        "cameraConnectionDotClass(cam)",
        "timelineGapsForCamera(cam.id)",
        "degradedCameraEntries",
        "cameraDegradedReason(",
        "Recording Schedule",
        "Weekly Overview",
        "weeklyScheduleMatrix",
        "Schedule Rules",
        "ui-week-matrix",
        "+ Add Interval",
        "openTimePicker(idx, 'start_min')",
        "openTimePicker(idx, 'end_min')",
        "ui-time-picker",
        'role="listbox"',
        ":aria-selected",
        "C.SCHEDULE.HOURS_12",
        "C.SCHEDULE.HOURS_24",
        "C.SCHEDULE.MINUTES_5",
        "C.SCHEDULE.TIME_PRESETS",
        "C.SCHEDULE.DAY_PRESETS",
        "selectTimePickerEndOfDay()",
        "applyScheduleDayPreset(",
        "isCameraFloatingSaveVisible",
        "saveActiveCameraTab()",
        "discardActiveCameraTab()",
        "requestCloseCameraSheet()",
        "cameraDiscardAlertOpen",
        "Unsaved Changes",
        "Discard Changes",
        "Danger Zone",
        "Copy Recording Config...",
        "Timezone Mismatch Warning",
        "toggleCameraEnabled(",
        "ui-live-tile",
        "ui-live-scrim-top",
        "ui-live-scrim-bottom",
        "ui-live-glass-pill",
        "Hide tile (recording continues)",
        "Free camera for mobile app (15 min)",
        "tileDetailsRows(cam)",
        "isTileChromeVisible(cam)",
        "keyResizeWidget(cam.id, $event)",
        "aria-pressed",
    ):
        assert marker in index_html, f"Missing required Batch 3B / Phase R4 UI marker: {marker}"

    # 4b. Schedule editor must never use native <input type="time"> or long <select> dropdowns
    sched_marker = 'id="nvr-schedule-section"'
    assert sched_marker in index_html
    sched_tail = index_html.split(sched_marker, maxsplit=1)[1]
    sched_slice = sched_tail.split("Stream &amp; Identity", maxsplit=1)[0]
    assert 'type="time"' not in sched_slice, "Schedule editor must not use <input type='time'>"
    assert "<select" not in sched_slice, "Schedule editor must use Option C picker, not <select>"

    # 5. Controller purity, persistent MediaStream audio unlock, Phase R4a/R4b helpers & namespaces
    rec_js = (_STATIC_DIR / "js" / "recordings_ctrl.js").read_text(encoding="utf-8")
    charts_js = (_STATIC_DIR / "js" / "charts.js").read_text(encoding="utf-8")
    cfg_js = (_STATIC_DIR / "js" / "settings_ctrl.js").read_text(encoding="utf-8")
    sched_js = (_STATIC_DIR / "js" / "schedule_ctrl.js").read_text(encoding="utf-8")
    api_js = (_STATIC_DIR / "js" / "api_client.js").read_text(encoding="utf-8")
    player_js = (_STATIC_DIR / "js" / "player.js").read_text(encoding="utf-8")
    assert "NVR_RECORDINGS" in rec_js and "projectClipToTimeline" in rec_js
    assert "computeTimelineGaps" in rec_js and "Unexpected recording gap" in rec_js
    assert "NVR_CHARTS" in charts_js and "buildStorageDonut" in charts_js
    assert "NVR_SETTINGS" in cfg_js and "buildIpcamPatchPayload" in cfg_js
    assert "NVR_SCHEDULE" in sched_js and "projectDayCoverageSegments" in sched_js
    assert "build5MinTimeOptions" in sched_js and "formatNextTransitionLabel" in sched_js
    assert "decomposeMinutes" in sched_js and "composeMinutes" in sched_js
    assert "hour12To24" in sched_js and "buildWeeklyMatrix" in sched_js
    assert "matchDayPreset" in sched_js and "buildSmartNextInterval" in sched_js
    assert "validateSchedule" in api_js and "copyRecordingConfig" in api_js
    assert "new MediaStream()" in player_js and "onAudioBlocked" in player_js
    assert "answerSdpHasActiveAudio" in player_js
    assert "entry.hasAudioTrack = answerSdpHasActiveAudio(answerSdp)" in player_js
    assert "x-nvr-wake-status" in player_js and "mapWakeStatusHeader" in player_js
    layout_js = (_STATIC_DIR / "js" / "layout_store.js").read_text(encoding="utf-8")
    constants_js = (_STATIC_DIR / "js" / "constants.js").read_text(encoding="utf-8")
    app_js = (_STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "shouldPinTileChrome" in layout_js and "buildTileDetailsSummary" in layout_js
    assert "Session received" in layout_js
    assert "TILE_INFO_AUTO_HIDE: 5000" in constants_js
    assert "clearTileInfoTimer" in app_js and "C.TIMINGS_MS.TILE_INFO_AUTO_HIDE" in app_js


@pytest.mark.unit
def test_phase_h2_camera_hardware_ui_contract_and_backend_parity() -> None:
    """Verifies Rev 4 Phase H2 Tab 2 Cupertino UX, safety gates, and Python<->JS parity."""
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    constants_js = (_STATIC_DIR / "js" / "constants.js").read_text(encoding="utf-8")
    api_js = (_STATIC_DIR / "js" / "api_client.js").read_text(encoding="utf-8")
    hw_js = (_STATIC_DIR / "js" / "hardware_ctrl.js").read_text(encoding="utf-8")
    app_js = (_STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")

    # 1. Isolate Tab 2 HTML slice and enforce hard Rev 4 safety invariants
    hw_marker = 'id="camera-hardware-tab"'
    assert hw_marker in index_html
    hw_tail = index_html.split(hw_marker, maxsplit=1)[1]
    confirm_marker = "<!-- Typed Destructive / Disruptive Action Confirmation Box -->"
    hw_slice = hw_tail.split(confirm_marker, 1)[0]

    for forbidden in (
        "Factory Reset",
        "factory_reset",
        "ResetDefault",
        "Test Siren",
        "cameraLteWarnAck",
        "NetworkMode (4G / Wi-Fi)",
        "!cameraHwLoading && activeCameraSheetRecord.driver !== 'rtsp'",
    ):
        assert forbidden not in hw_slice, f"Forbidden unsafe control in Tab 2: {forbidden}"
    assert "factory_reset" not in app_js and "FACTORY_RESET" not in constants_js
    assert "cameraHwLoading ? 'opacity-60 pointer-events-none transition' : ''" in hw_slice
    assert "!hwFieldEditable(field) || cameraHwBusy || cameraHwLoading" in hw_slice
    assert "!isCameraTfCardFormattable" in hw_slice

    # 2. Required Tab 2 state branches: never_probed, read-only firmware, live-only signal,
    #    admin-only MAC & IP, 5 Cupertino groups, 202 PENDING_REBOOT, 503 busy Retry-After,
    #    Sync Time, Reboot pause notice, FORMAT confirm, allowlisted Raw JSON Inspector
    for marker in (
        "cameraHw.dto.never_probed",
        "Load hardware settings from camera",
        "!cameraHw.dto.supported_for_edit",
        "Unsupported firmware — read-only",
        "cameraHw.busyRetryAfterSec > 0",
        "cameraHwPendingRebootKeys.length > 0",
        "cameraHw.rebootVerifications.length > 0",
        "isAdmin && cameraHw.dto.carrier_or_local_ip",
        "isAdmin && cameraHw.dto.mac_address",
        "cameraHw.dto.signal_strength !== null && cameraHw.dto.signal_strength !== undefined",
        "cameraHwSignalAsOfLabel",
        "C.HARDWARE.ALERTS_SUBTITLE",
        "hwAlertFields",
        "hwScreenSoundFields",
        "hwAdvancedFields",
        "hwIsChildField",
        "hwIsFieldVisible",
        "hwFieldNotice(field.key)",
        "Clock &amp; OSD Time",
        "Sync Device Time Now",
        "NVR host NTP unverified",
        "cameraHw.rebootConfirmOpen",
        "Confirm Save &amp; Reboot",
        "cameraHwRebootPauseSec",
        "Reboot...",
        "Raw JSON Inspector (Read-Only)",
        "C.HARDWARE.RAW_INSPECT_SECTIONS",
        "Inspect Selected Sections",
    ):
        assert marker in hw_slice, f"Missing Phase H2 Tab 2 UI marker: {marker}"

    # 3. Pure hardware_ctrl.js module contract: partial failures, 409 stale merge, live-only as-of
    for symbol in (
        "NVR_HARDWARE",
        "createEmptyState",
        "hydrateFromDto",
        "isFieldEditable",
        "fieldsForSection",
        "isChildField",
        "isFieldVisible",
        "findAction",
        "getFieldOptions",
        "computeDirtyFields",
        "formatFieldStatus",
        "applyPatchOutcome",
        "mergeStaleSnapshot",
        "formatTimeHm",
        "formatSyncedAt",
        "formatClockDrift",
        "formatTfStatus",
        "isTfCardFormattable",
        "extractRetryAfterSec",
    ):
        assert symbol in hw_js, f"Missing NVR_HARDWARE helper: {symbol}"
    assert "if (rawValue === null || rawValue === undefined)" in hw_js
    assert "if (valuesEqual(rawDraft, baseVal)) continue;" in hw_js

    # 4. API client structured error + Rev 4 hardware endpoints
    for api_symbol in (
        "retryAfterSec",
        "retry-after",
        "getHardwareState",
        "patchHardwareState",
        "syncCameraTime",
        "executeHardwareAction",
        "/sync-time",
        "/hardware/actions/",
    ):
        assert api_symbol in api_js, f"Missing Rev 4 api_client symbol: {api_symbol}"

    # 5. Zero Python<->JS drift: every backend FieldStatus, raw-inspect section, and model section
    for status in FieldStatus:
        assert f"{status.value}:" in constants_js, f"Missing FieldStatus in constants.js: {status}"
    for section_name in AppConstants.HW_RAW_INSPECT_ALLOWLIST_SECTIONS:
        assert f'"{section_name}"' in constants_js, (
            f"Missing raw-inspect allowlist section in constants.js: {section_name}"
        )
    registered_sections = {
        field.section for profile in HW_MODEL_PROFILES for field in profile.fields
    }
    for sec in registered_sections:
        assert f'"{sec}"' in app_js, f"Backend HwField section not projected in app.js: {sec}"
    for action_key in HW_ACTION_REGISTRY:
        assert f"'{action_key}'" in index_html or f'"{action_key}"' in app_js, (
            f"Backend HwAction not wired in UI: {action_key}"
        )

    # 6. App coordinator wires 409 stale merge, 503 busy Retry-After countdown, and 202 reboot flow
    for app_marker in (
        "HW.mergeStaleSnapshot",
        "HW.applyPatchOutcome",
        "startHwBusyCooldown",
        "clearHwBusyCooldown",
        "syncActiveCameraTime",
        "runCameraRawInspect",
        "Type FORMAT to confirm",
        "expected offline window",
    ):
        assert app_marker in app_js, f"Missing Phase H2 coordinator wiring in app.js: {app_marker}"


@pytest.mark.unit
async def test_phase_h3_ui_dto_fixture_projection_and_zero_signal_omission(
    tmp_path: Path,
) -> None:
    """Verifies Tab 2 DTO projection for never-probed, unsupported FW, and omitted signal."""
    fixture_path = _REPO_ROOT / AppConstants.HW_FIXTURE_DIR_RELATIVE / "c3-q-aps-4g__4.6.24.5.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    cap_reply = json.loads(json.dumps(fixture["capability_probe"]))
    nodes = json.loads(json.dumps(fixture["nodes"]))
    omit_signal = {"flag": False}

    class _FixtureUiIpc:
        async def call(
            self, action: str, params: dict[str, object] | None = None
        ) -> dict[str, object]:
            assert action == "run_rpc" and params is not None
            body = params["request_body"]
            assert isinstance(body, dict)
            if "CapabilitySet" in body:
                return {"ok": True, "data": {"status": "ok", "reply": cap_reply, "rtt_sec": 0.1}}
            ipcam = body.get("IPCam")
            assert isinstance(ipcam, dict)
            if "ChannelStatus" in ipcam and omit_signal["flag"]:
                return {"ok": True, "data": {"status": "ok", "reply": {"IPCam": {}}, "rtt_sec": 0.1}}
            for key, node_key in (
                ("ModeSetting", "ModeSetting"),
                ("AlarmSetting", "AlarmSetting.MotionDetection"),
                ("PromptSounds", "PromptSounds"),
                ("VideoManager", "VideoManager"),
                ("V2", "V2.System"),
                ("SystemOperation", "SystemOperation.TimeSync"),
                ("TfcardManager", "TfcardManager"),
                ("ChannelStatus", "ChannelStatus"),
                ("DeviceInfo", "DeviceInfo"),
            ):
                if key in ipcam:
                    return {
                        "ok": True,
                        "data": {"status": "ok", "reply": nodes[node_key], "rtt_sec": 0.1},
                    }
            return {"ok": True, "data": {"status": "ok", "reply": {"IPCam": {}}, "rtt_sec": 0.1}}

    class _OkClock:
        async def check(self) -> ClockSyncStatus:
            return ClockSyncStatus(True, "sntp", 0.001, "SNTP verified")

    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(load_or_create_master_key(tmp_path))
    cam_repo.upsert(CameraRecord("c_ui", "50ft", "6233744713", 0, "admin", vault.encrypt("pw")))
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    svc = HardwareSettingsService(
        camera_repo=cam_repo,
        event_repo=ev_repo,
        vault=vault,
        ipc_client=_FixtureUiIpc(),
        clock_sync_checker=_OkClock(),
    )

    # 1. Never-probed empty state DTO
    st_empty = await svc.get_hardware_state(admin, "c_ui", refresh=False)
    assert st_empty.never_probed is True
    assert st_empty.fields == []
    assert st_empty.signal_strength is None

    # 2. Live refresh with ChannelStatus omitted by fixture -> signal omitted (no row rendered)
    omit_signal["flag"] = True
    st_no_sig = await svc.get_hardware_state(admin, "c_ui", refresh=True)
    assert st_no_sig.never_probed is False
    assert st_no_sig.supported_for_edit is True
    assert st_no_sig.signal_strength is None and st_no_sig.signal_as_of_utc is None
    assert len(st_no_sig.fields) == len(HW_MODEL_PROFILES[0].fields)

    # 3. Live refresh with ChannelStatus present -> real signal + as-of timestamp populated
    omit_signal["flag"] = False
    st_sig = await svc.get_hardware_state(admin, "c_ui", refresh=True)
    assert st_sig.signal_strength == 100 and st_sig.signal_as_of_utc is not None

    # 4. Unsupported firmware -> read-only banner metadata populated, zero writable fields
    cap_reply["IPCam"]["DeviceInfo"]["FWVersion"] = "9.9.9.9"
    st_ro = await svc.get_hardware_state(admin, "c_ui", refresh=True)
    assert st_ro.supported_for_edit is False
    assert st_ro.read_only_notice is not None and "read-only" in st_ro.read_only_notice
    assert all(not f.writable for f in st_ro.fields)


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
            "/static/js/schedule_ctrl.js",
            "/static/js/hardware_ctrl.js",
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


@pytest.mark.unit
async def test_netsdk_hardware_capabilities_and_settings_db_cache_all_branches(
    tmp_path: Path,
) -> None:
    """Covers SQLite caching, refresh=True re-probe, patch merge, and corrupt-cache recovery."""
    # Helper edge cases: None, corrupt JSON, valid non-dict JSON, merge without existing IPCam
    assert _parse_cached_bundle(None) == {}
    assert _parse_cached_bundle("{not-json") == {}
    assert _parse_cached_bundle("[1, 2, 3]") == {}
    merged_fresh = _merge_ipcam_settings({}, {"VideoManager": {"IRCutFilterMode": "ir"}})
    assert merged_fresh == {"IPCam": {"VideoManager": {"IRCutFilterMode": "ir"}}}
    merged_replace = _merge_ipcam_settings(
        {"IPCam": {"VideoManager": {"IRCutFilterMode": "auto"}, "RawVal": 1}},
        {"VideoManager": {"PowerLineFrequencyMode": 60}, "RawVal": 2},
    )
    assert merged_replace["IPCam"] == {
        "VideoManager": {"IRCutFilterMode": "auto", "PowerLineFrequencyMode": 60},
        "RawVal": 2,
    }

    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    ev_repo = SqliteEventRepository(db)
    vault = AesGcmVault(load_or_create_master_key(tmp_path))
    cam_repo.upsert(CameraRecord("c1", "Gate", "6233744713", 0, "admin", vault.encrypt("pw")))
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")

    class _CountingTransport:
        def __init__(self) -> None:
            self.calls = 0
            self.reply: dict[str, object] = {
                "CapabilitySet": {"sdCard": True, "audio": True},
                "IPCam": {
                    "DeviceInfo": {"Model": "J800"},
                    "VideoManager": {"IRCutFilterMode": "auto"},
                },
            }

        async def send_setup_rpc(
            self,
            camera: CameraRecord,
            password: str,
            request_body: dict[str, object],
        ) -> dict[str, object]:
            self.calls += 1
            return dict(self.reply)

    transport = _CountingTransport()
    client = NetSdkClient(cam_repo, ev_repo, vault, transport=transport)

    # 1. Patch before any cache exists -> skips cache merge cleanly
    p0 = await client.patch_settings(admin, "c1", {"VideoManager": {"IRCutFilterMode": "auto"}})
    assert p0["supported"] is True
    assert transport.calls == 1

    # 2. First probe_capabilities hits camera & persists to SQLite
    cap1 = await client.probe_capabilities("c1")
    assert cap1["cached"] is False and cap1["supported"] is True
    assert transport.calls == 2

    # 3. Second probe_capabilities returns cached DB result with ZERO camera calls
    cap2 = await client.probe_capabilities("c1")
    assert cap2["cached"] is True and cap2["data"] == transport.reply
    assert transport.calls == 2

    # 4. First get_settings hits camera & caches _cached_settings in SQLite
    st1 = await client.get_settings("c1", {"VideoManager": {}})
    assert st1["cached"] is False and st1["supported"] is True
    assert transport.calls == 3

    # 5. Second get_settings returns cached DB snapshot with ZERO camera calls
    st2 = await client.get_settings("c1", {"VideoManager": {}})
    assert st2["cached"] is True and st2["data"] == transport.reply
    assert transport.calls == 3

    # 6. force_refresh=True re-probes live while preserving _cached_settings & capabilities
    cap3 = await client.probe_capabilities("c1", force_refresh=True)
    assert cap3["cached"] is False and transport.calls == 4
    st3 = await client.get_settings("c1", {"VideoManager": {}}, force_refresh=True)
    assert st3["cached"] is False and transport.calls == 5

    # 7. patch_settings merges written keys directly into SQLite cache
    p1 = await client.patch_settings(admin, "c1", {"VideoManager": {"IRCutFilterMode": "ir"}})
    assert p1["supported"] is True and transport.calls == 6
    st4 = await client.get_settings("c1", {"VideoManager": {}})
    assert st4["cached"] is True and transport.calls == 6
    st4_data = st4["data"]
    assert isinstance(st4_data, dict)
    assert st4_data["IPCam"]["VideoManager"]["IRCutFilterMode"] == "ir"

    # 8. Unsupported -70 replies do not corrupt DB cache on get_settings or patch_settings
    transport.reply = {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
    st_unsup = await client.get_settings("c1", {"VideoManager": {}}, force_refresh=True)
    assert st_unsup["supported"] is False
    p_unsup = await client.patch_settings(
        admin, "c1", {"VideoManager": {"IRCutFilterMode": "smart"}}
    )
    assert p_unsup["supported"] is False


@pytest.mark.unit
def test_camera_response_public_capabilities_parsing_all_branches() -> None:
    """Covers CameraResponse._parse_public_capabilities across null, corrupt, and valid inputs."""
    assert CameraResponse._parse_public_capabilities(None) is None
    assert CameraResponse._parse_public_capabilities("{bad") is None
    assert CameraResponse._parse_public_capabilities("[1,2]") is None
    assert (
        CameraResponse._parse_public_capabilities('{"_probed_at_utc":"2026-01-01T00:00:00Z"}')
        is None
    )
    # Non-dict nested nodes tolerated safely
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":"bad"}'
    ) == {"CapabilitySet": {"lightControl": True}}
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":{"IPCam":"bad"}}'
    ) == {"CapabilitySet": {"lightControl": True}}
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":{"IPCam":{"Light":"bad"}}}'
    ) == {"CapabilitySet": {"lightControl": True}}
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":{"IPCam":{"Light":{}}}}'
    ) == {"CapabilitySet": {"lightControl": True}}
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":{"IPCam":{"V2":"bad"}}}'
    ) == {"CapabilitySet": {"lightControl": True}}
    assert CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":'
        '{"IPCam":{"V2":{"R/LightManCtrl":{}}}}}'
    ) == {"CapabilitySet": {"lightControl": True}}
    v2_parsed = CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_cached_settings":{"IPCam":{"V2":'
        '{"R/LightManCtrl":{"Operate":"ON","DurSec":600}}}}}'
    )
    assert v2_parsed == {"CapabilitySet": {"lightControl": True}, "led_enabled": True}
    # Full cached bundle strips internal keys and extracts led_enabled boolean
    parsed = CameraResponse._parse_public_capabilities(
        '{"CapabilitySet":{"lightControl":true},"_probed_at_utc":"2026-12-06T00:00:00Z",'
        '"_cached_settings":{"IPCam":{"Light":{"LedEnabled":true}}}}'
    )
    assert parsed == {"CapabilitySet": {"lightControl": True}, "led_enabled": True}


@pytest.mark.unit
async def test_kp2p_inband_rpc_transport_slash_escaping_and_ipc_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers R\\/LightManCtrl wire escaping, _try_inband_rpc, and setup_rpc IPC timeout."""
    # 1. Wire JSON escapes '/' -> '\\/' and decodes identically via standard JSON parser
    wire = build_setup_json_payload({"IPCam": {"V2": {"R/LightManCtrl": {"Operate": "ON"}}}})
    assert rb"R\/LightManCtrl" in wire
    assert decode_setup_json_payload(wire) == {
        "IPCam": {"V2": {"R/LightManCtrl": {"Operate": "ON"}}}
    }

    # 2. Kp2pNetSdkTransport._try_inband_rpc covers all branches
    assert await Kp2pNetSdkTransport(ipc_client=None)._try_inband_rpc("c1", {}) is None
    assert (
        await Kp2pNetSdkTransport(ipc_client=_StubIpc(exc=OSError("gone")))._try_inband_rpc(
            "c1", {}
        )
        is None
    )
    assert (
        await Kp2pNetSdkTransport(ipc_client=_StubIpc(reply={"ok": False}))._try_inband_rpc(
            "c1", {}
        )
        is None
    )
    assert (
        await Kp2pNetSdkTransport(
            ipc_client=_StubIpc(reply={"ok": True, "data": {"in_band": False}})
        )._try_inband_rpc("c1", {})
        is None
    )
    assert (
        await Kp2pNetSdkTransport(
            ipc_client=_StubIpc(reply={"ok": True, "data": {"in_band": True, "reply": "bad"}})
        )._try_inband_rpc("c1", {})
        is None
    )
    ok_transport = Kp2pNetSdkTransport(
        ipc_client=_StubIpc(
            reply={"ok": True, "data": {"in_band": True, "reply": {"option": "success"}}}
        )
    )
    assert await ok_transport._try_inband_rpc("c1", {"IPCam": {}}) == {"option": "success"}

    # 3. UdsRecorderIpcClient uses extended RPC timeout strictly for setup_rpc
    recorded_timeouts: list[float] = []

    async def _fake_send(
        socket_path: Path,
        action: str,
        params: dict[str, object] | None = None,
        timeout_sec: float = 5.0,
    ) -> dict[str, object]:
        recorded_timeouts.append(timeout_sec)
        return {"ok": True, "data": {}}

    monkeypatch.setattr("app.web.container.send_recorder_ipc_command", _fake_send)
    uds = UdsRecorderIpcClient(tmp_path / "rec.sock", timeout_sec=3.0)
    await uds.call("health")
    await uds.call("setup_rpc", {"camera_id": "c1", "request_body": {}})
    assert recorded_timeouts == [3.0, AppConstants.WEB_RECORDER_IPC_RPC_TIMEOUT_SEC]
