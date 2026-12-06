# Camera Hardware Settings Parity (`Tab 2: Camera Hardware`) — Design & Phased Plan

> **Status:** Planned (Pending Phase H0 Live Firmware Schema Probe Gate)  
> **Scope:** Strictly capability-gated physical hardware controls for KP2P (`IPCam 2.1.0` / `P2PK 0x50`) cameras inside View 4 (`Camera Settings → Camera Hardware`), without duplicating NVR recording controls or faking telemetry.

---

## 1. Architectural Principles & Scope Boundaries

1. **Strict Hardware Capability Gating (Zero Dead Toggles):**
   - Every optional hardware control renders **only** when the camera's DB-cached `CapabilitySet` (or returned `IPCam` section) confirms support.
   - Remove permissive `?? true` fallbacks in [settings_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/settings_ctrl.js) once Phase H0 locks the exact firmware capability keys.
   - Never display hardcoded/fake telemetry (e.g., never hardcode `"Signal: Strong"` — render signal strength only when reported by firmware).
2. **Zero NVR vs. TF-Card Recording Confusion:**
   - TrueCloud's SD-card recording controls (`uninterrupted/motion`, `HD/SD clarity`, `record sound`, `timed recording`) remain **excluded** from Tab 2 because NVR-Forge owns all USB NVR recording in Tab 1 (`NVR & Stream`).
   - Only read-only TF/MicroSD status + admin-confirmed `Format TF Card...` stay on Tab 2.
3. **4G Data & Audit Hygiene:**
   - Opening Tab 2 reads strictly from SQLite cache (`cameras.capabilities_json`) with zero 4G wakeups unless the user explicitly clicks `Refresh from Camera`.
   - Writes transmit **minimal diff-only PATCHes** via the unified floating `[ Discard ] [ Save ]` action pill (and `Unsaved Changes` close guard), logging every mutation to `audit_log`.
   - Destructive actions (`Format TF`, `Reboot`, `Factory Reset`, `NetworkMode: Lte -> Wifi`) retain explicit typed/checkbox confirmation guards.
4. **Explicitly Deferred (Out of Scope for H0–H3):**
   - Interactive **Motion Detection Area Grid** (proprietary firmware bitmask tied to TrueCloud push alerts) is deferred until NVR-side motion event consumption is designed.

---

## 2. Feature Triage & Capability Mapping

| Category | Setting | Target Disposition | Notes |
| :--- | :--- | :--- | :--- |
| **About This Device & Storage** | Model, Device ID, Firmware Version, IP Address, MAC Address, Real Signal Strength, TF Card Status + Format | **Include (Read-Only + Format)** | Show IP, MAC, and Signal only when present in verified `DeviceInfo` / `Network` / `NetworkMode` nodes. |
| **Motion & Deterrence** | Motion Detection Enable, Sensitivity (`Low \| Medium \| High` + *"Medium recommended"* note), Humanoid Detection, Siren Alarm, White Light Alarm | **Include (Capability-Gated)** | Physical camera deterrence controls; `motionSensitivity` is already parsed in `settings_ctrl.js`. |
| **Motion Area Grid** | Interactive live-view detection zone editor | **Deferred** | Deferred until NVR-side motion triggers exist. |
| **App Recording Settings** | SD card mode, HD/SD clarity, record sound, timed recording | **Excluded** | Owned by NVR-Forge Tab 1 (`NVR & Stream`). |
| **Screen & Sound** | Night Vision Mode (`Smart`, `Full Color`, `IR Auto`, `IR Always ON`, `Off`), Speaker/Call & Mic Volume, `50Hz / 60Hz` Anti-Flicker (+ helper note), OSD Title, Spotlight LED | **Polish Existing (Capability-Gated)** | Align Night Vision enum options 1:1 with Phase H0-verified firmware strings. |
| **Advanced Hardware** | Status Indicator LED, Device Voice Prompt (`Off / English`), **Sync Device Time Now**, Hardware Timezone (searchable), Daylight Saving Time (`Enable/Disable`), `NetworkMode` | **Include (Capability-Gated)** | Clock/TZ/DST sync keeps the camera's burned-in H.265 OSD timestamp accurate without opening TrueCloud. |

---

## 3. Target Tab 2 (`Camera Hardware`) UI Layout

All editable sections share the existing floating `[ Discard ] [ Save ]` extended pill and custom Cupertino `Unsaved Changes` alert dialog (zero permanent bottom footer):

1. **About This Device & Storage *(Read-Only Card)*** — Model, Device ID, Firmware, IP, MAC, Real Signal *(if reported)*, TF/MicroSD status + `Format TF Card...`.
2. **Motion & Deterrence *(Capability-Gated)*** — Motion Alert toggle, Sensitivity (`Low | Medium | High`), Humanoid Detection, Siren Alarm, White Light Alarm.
3. **Screen & Sound *(Capability-Gated)*** — Night Vision Mode (firmware-verified options), Speaker/Call Volume, Mic Volume, `50Hz / 60Hz` Anti-Flicker, OSD Title, Spotlight LED.
4. **Advanced Device Settings *(Capability-Gated)*** — Status Indicator LED, Device Voice Prompt (`Off / English`), **Sync Device Time Now** (1-click instant action), Hardware Timezone (searchable), DST toggle, `NetworkMode`.
5. **Hardware Maintenance *(Admin-Only)*** — `Reboot...`, `Factory Reset...`, and gated `Advanced Raw JSON Inspector (IPCam 2.1.0)`.

---

## 4. Phased Execution Plan (Checkbox Tracker)

Every implementation phase must pass `pytest --cov=app --cov-branch --cov-fail-under=95 && ruff check . && mypy app tests spike` before checking off.

### Phase H0 — Live Firmware Schema Probe Gate (Read-Only, Zero Code)
- [ ] Probe live hardware (`50ft Road` `880c12f8634a` `C3-Q-APS-4G` and `30ft Road1` `82be848ec475` `T18185-A` when online) via `/api/cameras/{id}/capabilities?refresh=true`, `/api/cameras/{id}/settings?refresh=true`, and read-only raw RPC queries (`DeviceInfo`, `Network`, `NetworkMode`, `VideoManager`, `Light`, `Audio`, `PromptSounds`, `MotionDetection`, `ModeSetting`, `SystemOperation`, `TimeSync`/`DateTime`, `V2`).
- [ ] Record the verified `CapabilitySet` flags, exact JSON paths, enum strings, and `-70` unsupported nodes in a locked **Verified Firmware Schema Table** inside this document (zero guessed keys).

### Phase H1 — Backend RPC, Time Sync & Strict Capability Parser
- [ ] Update [app/services/kp2p/netsdk_client.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/kp2p/netsdk_client.py) & [app/web/routers/cameras.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/web/routers/cameras.py):
  - Expand default read sections strictly to Phase H0-verified nodes and ensure `_merge_ipcam_settings()` merges nested hardware patches cleanly into SQLite cache.
  - Add admin-only audited `POST /api/cameras/{id}/sync-time` pushing exact UTC epoch + camera timezone/DST rule to keep burned-in OSD timestamps accurate.
- [ ] Update [app/static/js/constants.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/constants.js) & [app/static/js/settings_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/settings_ctrl.js):
  - Upgrade `extractCapabilityFlags()` with strict per-feature capability booleans (no permissive `?? true` defaults).
  - Extend `mapIpcamSettingsToForm()` and `buildIpcamPatchPayload()` for all Phase H0-verified fields with minimal diff-only writes.

### Phase H2 — Tab 2 (`Camera Hardware`) Cupertino UI Polish
- [ ] Update [app/static/index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html) & [app/static/js/app.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/app.js):
  - Render the 5 clean capability-gated inset groups (`About This Device & Storage`, `Motion & Deterrence`, `Screen & Sound`, `Advanced Device Settings`, `Hardware Maintenance`).
  - Wire 1-click `Sync Device Time Now`, searchable hardware timezone selector, and full floating `[ Discard ] [ Save ]` pill integration.

### Phase H3 — Exhaustive Unit, UI Contract & Live Hardware Sign-Off
- [ ] Achieve `100%` statement + branch coverage on all new backend logic (`NetSdkClient` time-sync, nested cache merge, `-70` graceful handling, RBAC, audit logging).
- [ ] Expand [tests/ui/test_phase3_batch3b_ui.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/ui/test_phase3_batch3b_ui.py) to enforce strict `x-if` capability gating, zero emojis, zero hardcoded signal strings, and all Tab 2 hardware markers.
- [ ] Live round-trip verify on `50ft Road` (`880c12f8634a`): execute `Sync Device Time Now`, toggle safe hardware settings (e.g., sensitivity / voice prompt / status LED), click `Refresh from Camera`, and confirm firmware persistence with zero `-70` errors.
