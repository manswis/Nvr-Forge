# Camera Hardware Settings Parity (`Tab 2: Camera Hardware`) — Design & Phased Plan (Rev 4)

> **Status:** Complete & Live-Verified (`Phases H0a, H0b, H1, H2 & H3` all green on `lab` + `50ft Road` `C3-Q-APS-4G` / `T18185-A`, FW `4.6.24.5`)  
> **Scope:** Strictly backend-enforced, capability-gated physical hardware controls for KP2P (`IPCam 2.1.0` / `P2PK 0x50`) cameras inside View 4 (`Camera Settings → Camera Hardware`), coordinated cleanly with the single 4G slot lease & event-based gap model from [recording_modes_and_schedule.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/recording_modes_and_schedule.md).

---

## 1. Architectural Principles & Safety Invariants

1. **Single Backend `HwField` & `HwAction` Registries (Zero JS/Python Drift):**
   - Capability resolution, allowed enum sets, numeric ranges, `settle_schedule`, `apply` mode, risk tiers, and role requirements live in **one canonical backend registry** keyed by model + `verified_fw: frozenset[str]` (allowing patch-level firmware additions via fixture + short re-probe without rewriting code).
   - **Registry Self-Checks (Automated Unit Tests):**
     - Every writable `HwField` **must** define a non-`None` `allowed` set/range, a non-empty H0b-recorded `settle_schedule`, and an explicitly H0b-recorded `apply` mode (no implicit defaults; `allowed=None` is permitted strictly on read-only fields).
     - Non-field operations (`Reboot`, `Format TF`, `Sync Time`, `Raw Inspector`) live in a parallel **`HwAction` registry** (never ad-hoc route checks).
   - Unknown `(model, firmware_version)` combinations fail closed (controls hidden/read-only) with an explicit UI notice (**"This firmware version is not yet supported for hardware edits — read-only mode"**) and diagnostics telemetry, and cached capabilities invalidate automatically whenever `FWVersion` changes. `T18185-A` remains read-only until reachable and H0b-probed.
   - **Firmware Bump Re-Probe Procedure:** When a camera updates firmware to an unverified version, run H0a (capture + allowlist-sanitize fixture) → run H0b on-site if schema changed → append version string to the model's `verified_fw` set and run `pytest`.

2. **Coordinated Single-4G-Slot RPC Path & Two-Process Lock Boundary:**
   - **All 4G Socket Traffic Lives in `nvr-recorder`:** Both live in-band `setup_rpc` ([netsdk_client.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/kp2p/netsdk_client.py#L140-L182)) and idle `run_rpc` execute exclusively inside `RecorderManager` (`nvr-recorder`) over UDS — removing direct Stage 2 `amconv` opens from `nvr-web`. One per-camera `asyncio.Lock` inside `RecorderManager` ensures worker-side and API-side RPC frames never interleave.
   - **Whole-Save Atomic Lock in `nvr-web`:** `apply_patch()` acquires a per-camera `asyncio.Lock` (bounded by `AppConstants.HW_RPC_LOCK_WAIT_SEC`) and holds it across the **entire save**: read `bundle.version` **inside** the lock → check `expected_version` → run live writes + settle read-backs → `save_if_changed()`.
   - **Content-Hash Version Bump:** `settings_version` increments **only** when `sha256(canonical_snapshot)` changes — never on a no-op live refresh (preventing Admin A's refresh from causing a spurious `409` on Admin B's pending save).
   - **Idle / Backoff / Precedence / Cooldown Rules:**
     - **Recording / `in_preroll` always wins:** If a scheduled recording window or 30 s pre-roll activates while an idle RPC is queued, recording takes precedence and RPC waits within `HW_RPC_LOCK_WAIT_SEC` or returns `503` (`code="busy"`, `Retry-After`).
     - **Worker mid-reconnect or in backoff:** Returns `FieldStatus.OFFLINE` immediately instead of competing for the 4G slot.
     - **Mobile app pause (`paused_until_utc`):** Refuses RPC immediately with `FieldStatus.PAUSED` (never evicts TrueCloud app).
     - **Failure-Only Per-Camera Cooldown:** `AppConstants.HW_RPC_RETRY_COOLDOWN_SEC` (returned via `Retry-After`) applies **only after `BUSY`/`TIMEOUT`/`OFFLINE`**, never after a successful save.
   - **Persistent Reboot Expected-Offline Handshake:**
     - `Reboot` persists `expected_offline_until_utc` in SQLite (surviving container restarts mid-reboot) for `AppConstants.HW_REBOOT_EXPECTED_OFFLINE_SEC` (calibrated empirically in H0b) and emits a `camera_reboot` expected-gap event.
     - The Reboot confirm dialog states that recording pauses for roughly `~N s` (the H0b-measured reboot window). Once `expected_offline_until_utc` expires without reconnect, grace ends cleanly and real `REC Fault` / `schedule_missed_offline` reporting resumes.

3. **Request Contract, HTTP vs. Field Status & Write-Then-Verify (`FieldResult`):**
   - **PATCH Request Schema:**
     ```json
     {
       "expected_version": 12,
       "fields": { "motion.sensitivity": "medium", "audio.voice_prompt": "off" },
       "confirm_reboot": false
     }
     ```
   - **HTTP vs. Field Status Contract:**

     | Layer | Condition | HTTP Status | Body `code` / Payload |
     | :--- | :--- | :--- | :--- |
     | Request | Unauthorized role | `403` | `code="forbidden"` |
     | Request | Unknown key in `fields` / schema error (zero writes sent) | `422` | `code="invalid_request"` |
     | Request | `expected_version != bundle.version` (checked inside lock) | `409` | `code="stale"` + latest cached snapshot |
     | Request | Lock timeout / failure cooldown / recording precedence | `503` | `code="busy"` + `Retry-After` header |
     | Per-Field | Live fields completed (applied / mismatch / unsupported / offline / paused / rejected) | `200` | `FieldResult[]` + updated `settings_version` |
     | Per-Field | Contains `apply == "reboot"` field(s) accepted after live fields succeed | `202` | `FieldResult[]` with `PENDING_REBOOT` for reboot fields; verified on reconnect and surfaced via poll/health |

   - **Live-Before-Reboot Ordering & Settle Read-Back:** `apply == "live"` fields write and read-back first using each field's H0b-recorded `settle_schedule` (e.g. `(0.0, 0.5, 1.5)` s) before reporting `VERIFIED_MISMATCH`. `apply == "reboot"` fields require `confirm_reboot: true`, run only after live fields succeed, return `202` (`FieldStatus.PENDING_REBOOT`), and verify automatically on reconnect.
   - **UI Merge on `409 stale` & Partial Failures:** On `409 stale`, merge non-conflicting dirty fields into the refreshed snapshot and flag only conflicting fields inline. On `200`/`202` partial failure, update applied fields from read-back and keep only failed/coerced fields dirty with inline per-field status.

4. **Hard Safety Gates Against Stranding Remote Cameras:**
   - **`Factory Reset`:** **Removed from NVR-Forge** (strands both `kp2p_cloud` and `kp2p_lan` cameras with zero remote recovery).
   - **`NetworkMode` (`Lte → Wifi`):** **Read-only** unless H0b proves the firmware verifies target SSID association *or* automatically falls back to LTE; any hand-crafted PATCH attempting a blocked switch returns `REJECTED` with **zero transport calls**.
   - **`Format TF Card`:** Enforces `confirm == "FORMAT"` **server-side** via `HwAction` (`confirm_token="FORMAT"`) with explicit UI notice that local SD fallback footage cannot be recovered by NVR-Forge.
   - **`Raw JSON Inspector`:** **Read-only** on an explicit allowlist of non-secret section names (`HwAction`), disabled by default (`enable_raw_rpc = false`), credentials/tokens redacted in responses and logs, and **every read audited** in `audit_log` (actor, section names, source IP).

5. **Single Timezone Truth, SNTP Clock-Sync Verification & Segment Safety:**
   - **Single Timezone Source (No Idle Wakes):** No separate Hardware Timezone picker. Hardware time/offset is derived from `cameras.timezone` (exact wire format verified in H0b: IANA/POSIX TZ vs offset+DST flag vs rule table) and applied **on worker connects and explicit `Sync Device Time Now` only** — never waking an idle 4G camera for a daily DST boundary. An idle camera crossing DST shows a 1-hour offset until next connect, surfaced by the passive drift badge.
   - **Container-Safe Clock Sync Precondition (`ClockSyncChecker` Protocol):** Primary check is a lightweight **read-only SNTP UDP offset query** (works under `cap_drop: [ALL]`, actually measures host clock offset, avoids Mac Docker Desktop VM drift, and is injectable/mockable in tests), with `adjtimex` (`STA_UNSYNC`) as fallback when egress is unavailable. If unverified or offset exceeds threshold, auto-sync is refused and **`Sync Device Time Now`** surfaces `"NVR host NTP unverified"` alongside wall-clock sanity (`year >= AppConstants.MIN_RETENTION_VALID_YEAR`).
   - **Passive Half-RTT-Compensated Drift Detection:** On worker connect (zero extra 4G cost), measure `abs(device_utc - (nvr_utc - rtt / 2))`; surface a non-intrusive drift badge in Telemetry & Camera Settings whenever `> AppConstants.CAMERA_CLOCK_DRIFT_WARN_SEC` (`5.0 s`).
   - **Segment Naming & Index Safety:** MediaMTX `recordPath` and SQLite `recordings.start_utc`/`end_utc` anchor to the **NVR UTC clock**, not camera wall-clock (verified explicitly by an H3 mid-recording time-sync test). Syncing time updates only burned-in OSD and emits a `camera_time_synced` event.

6. **Cache Honesty, First-Open Empty State & RBAC:**
   - Never wake a sleeping 4G camera on Tab 2 open; never-probed cameras render `"Load hardware settings from camera"`.
   - Display `Last synced` (`fetched_at`); show real Signal Strength **only** after a live refresh with an `"as of HH:MM"` label.
   - Restrict **MAC Address** and **Carrier / Local IP** (explicitly labeled so users don't browse 4G CGNAT IPs) to `admin`. Log redacted before/after per-field values, source IP, and `FieldStatus` in `audit_log`.
   - TrueCloud SD-card recording controls remain **excluded**; Motion Area Grid and `VideoManager` encoder bitrate/FPS remain deferred.

---

## 2. Backend Domain Contracts (`HwField`, `HwAction`, `FieldStatus`, `FieldResult`)

```python
@dataclass(frozen=True, slots=True)
class HwField:
    key: str                                   # e.g. "motion.sensitivity"
    rpc_path: tuple[str, ...]                  # exact IPCam path verified in H0a/H0b
    allowed: frozenset[str] | range | None     # non-None required for all writable fields
    writable: bool
    apply: Literal["live", "reboot"]           # H0b-verified; no implicit defaults
    settle_schedule: tuple[float, ...]         # H0b-verified read-back delays, e.g. (0.0, 0.5, 1.5)
    risk: Literal["safe", "disruptive", "destructive"]
    min_role: UserRole

@dataclass(frozen=True, slots=True)
class HwAction:
    key: str                                   # "reboot" | "format_tf" | "sync_time" | "raw_inspect"
    min_role: UserRole
    confirm_token: str | None                  # e.g. "FORMAT" for format_tf
    timeout_sec: float
    expected_offline_sec: float                # H0b-calibrated for reboot; 0.0 otherwise
    risk: Literal["safe", "disruptive", "destructive"]
    idempotent: bool

class FieldStatus(StrEnum):
    APPLIED = "applied"
    PENDING_REBOOT = "pending_reboot"          # HTTP 202; verified automatically on reconnect
    VERIFIED_MISMATCH = "verified_mismatch"    # write ok, read-back differed after settle_schedule
    UNSUPPORTED = "unsupported"                # P2PK -70
    BUSY = "busy"                              # P2PK -40 / recording precedence / failure cooldown
    PAUSED = "paused"                          # yielded for mobile app (paused_until_utc)
    OFFLINE = "offline"                        # camera unreachable / in reconnect backoff
    TIMEOUT = "timeout"                        # bounded RPC timeout
    REJECTED = "rejected"                      # failed server-side validation/safety gate

class FieldResult(BaseModel):
    key: str
    status: FieldStatus
    value: object | None = None                # authoritative read-back value
    detail: str | None = None
```

---

## 3. Target Tab 2 (`Camera Hardware`) UI Layout

All editable groups share the unified floating `[ Discard ] [ Save ]` extended pill and custom Cupertino `Unsaved Changes` close-guard dialog (zero permanent bottom footer):

1. **About This Device *(Read-Only Card)***
   - Model, Device ID, Firmware Version (plain monospace when supported; amber text + top read-only banner when unsupported), **Carrier / Local IP** *(admin-only)*, **MAC Address** *(admin-only)*, **Real Signal Strength** *(live refresh only, `"as of HH:MM"`)*.
2. **Camera Alerts *(TrueCloud App & Deterrence — Backend Capability-Gated)***
   - Subtitle: *"Controls camera-side TrueCloud alerts and physical deterrence — does not trigger NVR recording."*
   - Motion Detection Alert, Detection Sensitivity (`Lowest | Low | Normal | High | Highest`, *"Normal recommended"*), Humanoid Detection, Siren Alarm (`risk: disruptive`, nested Siren Volume + Siren Alarm Duration `10s/30s/60s/120s`, no `"Test Siren"` button), White Light Alarm (`risk: disruptive`, nested White Light Duration `10s/30s/60s/120s`).
3. **Screen & Sound *(Backend Capability-Gated)***
   - Night Vision Mode (exact H0b-verified enum set), Speaker & Mic Volume sliders, `Auto / 50Hz / 60Hz` Anti-Flicker, Vertical Flip & Horizontal Mirror.
4. **Advanced Device Settings *(Backend Capability-Gated)***
   - Status Indicator LED, Scene Mode (`Outdoor / Indoor`), Device Voice Prompts + Language (H0b-verified options), **Clock & OSD Time** (derived from `cameras.timezone`, half-RTT drift badge at `> 5 s`, 1-click **`Sync Device Time Now`** with SNTP/NTP status notice), and read-only `NetworkMode` *(editable only if H0b proves verified association or LTE auto-rollback)*.
5. **Hardware Maintenance *(Bottom of Scrollable Sheet)***
   - TF/MicroSD status + `Format TF Card...` *(disabled when no SD card is inserted; server-enforced `confirm="FORMAT"` via `HwAction`)*, `Reboot...` (admin-only; dialog states H0b-measured `~60 s` recording pause; persists `expected_offline_until_utc` + emits `camera_reboot` event), and read-only allowlisted `Raw JSON Inspector` (admin-only, redacted, audited per read, disabled unless `enable_raw_rpc = true`).

---

## 4. Phased Execution Plan (Checkable Tasks & Post-Phase Gates)

### Phase H0a — Standalone Read-Only Probe & Allowlist-Sanitized Fixtures
- [x] Build standalone read-only CLI script under `spike/` ([spike/ipcam_probe.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/spike/ipcam_probe.py)) (never mutating production SQLite; read-only `?mode=ro` camera loader + SNTP UDP 123 check) probing `CapabilitySet` + 16 nested `IPCam` nodes.
- [x] Implement allowlist-based sanitizer inside [app/domain/ipcam_sanitizer.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/domain/ipcam_sanitizer.py) (keeping only known-safe structural keys and replacing MAC, IP, device ID, serial, SSID, APN, ICCID, IMSI, IMEI, and tokens with typed placeholders).
- [x] Run read-only probe against live `50ft Road` (`C3-Q-APS-4G` / `T18185-A`, FW `4.6.24.5`), hand-review diff, and commit sanitized fixture [tests/fixtures/ipcam/c3-q-aps-4g__4.6.24.5.json](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/fixtures/ipcam/c3-q-aps-4g__4.6.24.5.json) (SNTP UDP 123 also live-verified on `lab`: `rtt=91.7ms`, `offset=-0.7ms`).
- [x] Add automated pytest fixture-hygiene test ([tests/unit/test_ipcam_fixture_hygiene.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_ipcam_fixture_hygiene.py)) scanning `tests/fixtures/ipcam/` for MAC-, IP-, IMEI-, and ICCID-shaped strings while allowlisting known version keys (e.g. `FWVersion`).
- [x] **Phase H0a Gate:** `docker compose --profile test run --rm nvr-test` (`215 passed`, `99.99%` coverage, `100%` on `ipcam_sanitizer.py`, `ruff` + `mypy --strict` green across 134 files) and `pytest -s tests/integration` (`11 passed`) verified on `lab` with committed `c3-q-aps-4g__4.6.24.5.json` passing the hygiene gate.

#### H0a Live Hardware Findings (`C3-Q-APS-4G` / `T18185-A`, FW `4.6.24.5`)
- **Dual Model Keys:** `CapabilitySet.model = "C3-Q-APS-4G"`, `DeviceInfo.Model = "T18185-A"`, `FWVersion = "4.6.24.5"`, `OEMNumber = "573032"`.
- **Clock / Timezone Wire Format (Resolved Before H0b):** `SystemOperation.TimeSync` uses `TimeZone` as signed integer `HH*100 + MM` (observed `530` for `UTC+05:30`) + `UTCTime` epoch-second string (`"1796601371"`), paired with `SystemOperation.DaylightSavingTime` (`Enabled`, `Offset` minutes, `Week` start/end rule table).
- **Self-Describing Options:** `PromptSounds.TypeOption = ["chinese", "english", "japanese"]` (current `"english"`); `V2.System.NetworkModeProperty.opt` (3 options, current `"Auto"`).
- **Verified Exact Node Paths:**
  - `ModeSetting`: `AudioEnabled`, `AudioVolume.{AlarmVolume, AudioInputVolume, AudioOutputVolume}`, `IRCutFilterMode` (`"smart"`), `ConvenientSetting` (`"outside"`), `LedEnabled`.
  - `AlarmSetting`: `HumanoidDetection.{enable, drawRegion, sensitivityStep}`, `MessagePushEnabled`, `MotionDetection.{Enabled, SensitivityLevel ("normal"), MotionWarningTone, LightAlarm.{Enabled, DurationSec, Mode ("flash")}, Duration, MotionRecord}`.
  - `VideoManager` (replies lowercase `videoManager`): `encType` (`"H.265+"`), `flipEnabled`, `mirrorEnabled`, `streamId`.
  - `Osd.Title`: `Enabled`, `Str`, `X`, `Y`.
  - `V2.System`: `NetworkMode` (`"Auto"`), `PowerFrequency` (`0`), `DataLimit`, `Bound`.
  - `V2.Stat`: `Light`/`LightSec`, `Sound`/`SoundSec`, `AlarmLight`/`AlarmLightSec`.
  - `TfcardManager`: `Status` (`"no_tfcard"`), `Operation` (`"format"`), `TotalSpacesize`, `LeaveSpacesize`.
  - `ChannelStatus[0].Signal` (`100`) vs `Lte.Signal` (`99` = AT+CSQ unknown — use `ChannelStatus` for signal display).
  - Unsupported nodes (`Network`, `PTZ`) return empty `{"IPCam": {}}` on FW `4.6.24.5` (retain `-70` support for other firmwares).

### Phase H0b — Recoverable Controlled Write-Probe (Persisted Snapshot + Separate Restore)
- [x] Add write-probe preconditions to standalone script ([app/domain/hw_probe_spec.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/domain/hw_probe_spec.py), [spike/ipcam_write_probe.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/spike/ipcam_write_probe.py)):
  - Requires `--i-am-on-site` (physically reachable lab camera only).
  - Verifies target camera has **`enabled = false`** in NVR-Forge via SQLite `?mode=ro` before first write (live-verified refusing enabled camera).
  - Writes pre-probe `snapshot.json` with `0600` (`-rw-------`) + `fsync` (gitignored via `snapshot*.json`) **before the first write**, paired with standalone `--restore-from snapshot.json` (live-verified restoring `15/15` fields).
  - Implements per-field `restore_strategy: "replay" | "resync_clock"` (live-verified `system.time_sync` syncing current NVR UTC + preserving `TimeZone: 530`).
  - Excludes audible/flashing fields (`alarm.siren_enabled`, `alarm.white_light_enabled`) unless `--allow-audible` is explicitly passed; structurally forbids `NetworkMode`, `ResetDefault`, and `Format`.
- [x] Run supervised H0b write-probe on `50ft Road` (`C3-Q-APS-4G` / `T18185-A`, FW `4.6.24.5`) across all 15 silent fields + 2 `--allow-audible` fields + `--probe-reboot` (`reboot_return_sec = 57.75 s` → calibrate `HW_REBOOT_EXPECTED_OFFLINE_SEC = 90.0 s`) and commit complete sanitized report [c3-q-aps-4g__4.6.24.5__h0b_write_report.json](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/fixtures/ipcam/c3-q-aps-4g__4.6.24.5__h0b_write_report.json).
- [x] **Phase H0b Gate:** Verified on `lab`: `225 passed` (`99.99%` coverage, `100%` on `hw_probe_spec.py` & `ipcam_sanitizer.py`), `ruff` + `mypy --strict` green across 138 files, `11/11` integration tests green, `17/17` fields + `--restore-from` + `57.75 s` reboot timing live-verified, and complete sanitized fixture committed.

#### Verified Firmware Schema Matrix — `C3-Q-APS-4G` / `T18185-A` (`verified_fw = {"4.6.24.5"}`)
*(Measured reboot return: **`57.75 s`** → `AppConstants.HW_REBOOT_EXPECTED_OFFLINE_SEC = 90.0 s`; UI reboot dialog states `~60 s` recording pause. Other unprobed models/firmwares fail closed to read-only until H0a/H0b probed.)*

| `HwField.key` | Write Path (`IPCam.*`) | Read Path (`IPCam.*`) | H0b-Verified `allowed` | `apply` | Settle (`s`) | Observed Firmware Coercion |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `mode.led_enabled` | `ModeSetting.LedEnabled` | `ModeSetting.LedEnabled` | `{False, True}` | `live` | `(0.0, 0.5)` | None |
| `mode.ir_cut_filter` | `ModeSetting.IRCutFilterMode` | `ModeSetting.IRCutFilterMode` | `{"smart", "daylight", "night", "ir", "light"}` | `live` | `(0.0, 0.5)` | `"auto"`, `"fullcolor"` → coerced to `"ir"` |
| `mode.convenient_setting` | `ModeSetting.ConvenientSetting` | `ModeSetting.ConvenientSetting` | `{"outside", "inside"}` | `live` | `(0.0, 0.5)` | `"indoor"`, `"outdoor"` → coerced to `"inside"` |
| `mode.audio_output_volume` | `ModeSetting.AudioVolume.AudioOutputVolume` | same | `range(0, 101)` | `live` | `(0.0, 0.5)` | None |
| `mode.audio_input_volume` | `ModeSetting.AudioVolume.AudioInputVolume` | same | `range(0, 101)` | `live` | `(0.0, 0.5)` | None |
| `mode.alarm_volume` | `ModeSetting.AudioVolume.AlarmVolume` | same | `range(0, 101)` | `live` | `(0.0, 0.5)` | None |
| `prompt.enabled` | `PromptSounds.Enabled` | `PromptSounds.Enabled` | `{False, True}` | `live` | `(0.0, 0.5)` | None |
| `prompt.type` | `PromptSounds.Type` | `PromptSounds.Type` | `{"english", "chinese", "japanese"}` | `live` | `(0.0, 0.5)` | Unknown string silently ignored (`option: success`!) |
| `alarm.motion_enabled` | `AlarmSetting.MotionDetection.Enabled` | same | `{False, True}` | `live` | `(0.0, 0.5)` | None |
| `alarm.sensitivity` | `AlarmSetting.MotionDetection.SensitivityLevel` | same | `{"lowest", "low", "normal", "high", "highest"}` | `live` | `(0.0, 0.5)` | **`"medium"` → silently coerced to `"lowest"`!** |
| `alarm.humanoid_enabled` | `AlarmSetting.HumanoidDetection.enable` | same | `{False, True}` | `live` | `(0.0, 0.5)` | None |
| `alarm.siren_enabled` | `AlarmSetting.MotionDetection.MotionWarningTone` | same | `{False, True}` | `live` | `(0.0, 0.5)` | None (`risk: disruptive`) |
| `alarm.siren_duration_sec` | `AlarmSetting.MotionDetection.Duration` | same | `{10, 30, 60, 120}` | `live` | `(0.0, 0.5)` | None (shown nested under Siren Alarm) |
| `alarm.white_light_enabled` | `AlarmSetting.MotionDetection.LightAlarm.Enabled` | same | `{False, True}` | `live` | `(0.0, 0.5)` | None (`risk: disruptive`) |
| `alarm.white_light_duration_sec` | `AlarmSetting.MotionDetection.LightAlarm.DurationSec` | same | `{10, 30, 60, 120}` | `live` | `(0.0, 0.5)` | None (shown nested under White Light Alarm) |
| `video.flip_enabled` | `videoManager.flipEnabled` | `videoManager.flipEnabled` | `{False, True}` | `live` | `(0.0, 0.5)` | Write lowercase `videoManager` alongside `mirrorEnabled` (rapid PascalCase `VideoManager` toggle reverted to `true` after reboot) |
| `video.mirror_enabled` | `videoManager.mirrorEnabled` | `videoManager.mirrorEnabled` | `{False, True}` | `live` | `(0.0, 0.5)` | Write lowercase `videoManager` alongside `flipEnabled` |
| `system.power_frequency` | `V2.System.PowerFrequency` | `V2.System.PowerFrequency` | `{0, 50, 60}` | `live` | `(0.0, 0.5)` | None |
| `system.time_sync` | `SystemOperation.TimeSync` | `SystemOperation.TimeSync` | `UTCTime` + `LocalTime` + `TimeZone` (`HH*100+MM`) | `live` | `(0.0, 0.5)` | None (`resync_clock` verified) |
| `system.network_mode` | *(Read-Only)* | `V2.System.NetworkMode` | Read-only (`opt`: `["Auto", "Wifi", "Gsm"]`) | n/a | n/a | Blocked from writes (zero transport calls) |

### Phase H1 — Backend `HwField`/`HwAction` Registries, Serialized RPC, Time Sync & Safety Gates
- [x] Implement canonical backend `HwField` + `HwAction` registries, model `verified_fw` resolver, `FWVersion`-change cache invalidation, and registry self-check unit tests (non-`None` `allowed`, non-empty `settle_schedule`, explicit H0b `apply` mode on all writable fields).
- [x] Route **all** idle and live KP2P RPCs through `RecorderManager` UDS (`setup_rpc` / `run_rpc`) behind one per-camera `asyncio.Lock` (removing direct Stage 2 `amconv` opens from `nvr-web`), enforcing recording/`in_preroll` precedence, `paused_until_utc` → `PAUSED`, reconnect backoff → `OFFLINE`, `-40` → `BUSY`, and failure-only `HW_RPC_RETRY_COOLDOWN_SEC` (`Retry-After`).
- [x] Implement whole-save per-camera lock (`HW_RPC_LOCK_WAIT_SEC`) in `apply_patch()`, checking `expected_version` **inside** the lock, bumping `settings_version` **only on `content_hash` change**, rejecting unknown keys with `422`, enforcing HTTP vs `FieldResult` status codes (`403`/`422`/`409 stale`/`503 busy`/`200`/`202 PENDING_REBOOT`), live-before-reboot ordering, `settle_schedule` read-back verification, and reconnect verification for `PENDING_REBOOT` fields.
- [x] Persist `expected_offline_until_utc` in SQLite (schema migration) so `camera_reboot` expected-offline grace survives container restarts mid-reboot.
- [x] Implement `ClockSyncChecker` protocol (read-only SNTP UDP offset query primary + `adjtimex` fallback), `POST /api/cameras/{id}/sync-time` (`cameras.timezone` derivation across spring-forward/fall-back DST dates, connect-only piggyback without waking idle 4G cameras, `camera_time_synced` event), and half-RTT-compensated `> 5.0 s` connect-time drift detection.
- [x] Enforce all safety & RBAC gates via `HwAction`/`HwField`: remove `Factory Reset`, block unsafe `Lte → Wifi` (zero transport calls), require server-side `confirm == "FORMAT"`, restrict `Raw JSON Inspector` to read-only allowlisted sections with redaction + per-read `audit_log`, restrict MAC/IP to `admin`, and log redacted per-field before/after + source IP + `FieldStatus` in `audit_log`.
- [x] **Phase H1 Gate:** `pytest --cov=app --cov-branch --cov-fail-under=95 && ruff check . && mypy app tests spike` green on `lab`, including concurrent save vs worker-RPC non-interleaving test and persistent reboot-grace restart test.

### Phase H2 — Tab 2 (`Camera Hardware`) Cupertino UI Polish
- [x] Render Tab 2 strictly from backend `HwField`/`HwAction` DTO with never-probed empty state (`"Load hardware settings from camera"`), `"Unsupported firmware — read-only"` banner for unknown `(model, firmware_version)`, `Last synced` timestamp, live-only signal display (`"as of HH:MM"`), admin-only MAC/Carrier-or-Local-IP rows, and the 5 inset Cupertino groups.
- [x] Wire partial-failure `FieldResult` & `202 PENDING_REBOOT` UX: update applied fields from read-back, keep failed/coerced fields dirty with inline per-field status, distinguish `PAUSED`/`BUSY` (`Retry-After`)/`OFFLINE`/`TIMEOUT`, show estimated `~N s` recording pause in Reboot confirm dialog, and merge non-conflicting dirty fields on `409 stale`.
- [x] Mirror any new `.ui-*` CSS rules in both `frontend/input.css` and pre-compiled `app/static/css/app.css`.
- [x] **Phase H2 Gate:** `pytest --cov=app --cov-branch --cov-fail-under=95 && ruff check . && mypy app tests spike` green on `lab`, and Desktop (`1440px`) + Mobile (`390px`) Dark/Light layout & `125%` font-scale visual check passes with zero overflow.

### Phase H3 — Fixture-Driven Exhaustive Tests, UI Contracts & Live Hardware Sign-Off
- [x] Write fixture-driven unit & integration tests from committed H0a/H0b captures covering: `(model, verified_fw)` gating & `FWVersion` invalidation, registry self-checks, `-70`, `-40`, `PAUSED`, `OFFLINE`, `settle_schedule` read-back & `VERIFIED_MISMATCH`, `202 PENDING_REBOOT` reconnect verification, atomic lock + `content_hash` version bump + failure-only cooldown, unknown-key `422`, `409 stale`, `503 busy` + `Retry-After`, zero-transport-call rejection on blocked `Lte → Wifi`, server-side `confirm="FORMAT"`, viewer RBAC across all risk tiers + MAC/IP hiding, secret redaction, fixture PII scan (including 4-part firmware version allowlist), SNTP/fallback `ClockSyncChecker`, half-RTT drift math, DST spring-forward/fall-back derivation, and **mid-recording `Sync Time` verification** (confirming MediaMTX `recordPath` uses host clock with zero segment rename or index disorder).
- [x] Expand [tests/ui/test_phase3_batch3b_ui.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/ui/test_phase3_batch3b_ui.py) verifying empty state, unsupported-firmware read-only banner, no signal rendered when omitted by fixture, zero emojis, and all Tab 2 contract markers.
- [x] Live round-trip verify on `50ft Road` (`880c12f8634a`): execute `Sync Device Time Now` (including mid-recording check), toggle safe settings confirming settle read-back + redacted before/after `audit_log`, verify `BUSY` (`Retry-After`) with TrueCloud app open, verify `verified_mismatch` / `-70` handling, and confirm `expected_offline_until_utc` reboot grace.
- [x] **Phase H3 Final Gate:** Full `docker compose --profile test run --rm nvr-test` (`pytest --cov=app --cov-branch --cov-fail-under=95`, `ruff check .`, `mypy app tests spike`), `pytest -s tests/integration`, and live `50ft Road` hardware sign-off all green; mark Track H complete in [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md).
