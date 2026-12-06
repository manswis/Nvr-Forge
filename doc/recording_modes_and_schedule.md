# NVR Forge — Camera Enable, Recording Modes & Scheduled Recording Design (Rev 4 — Locked)

> **Status:** COMPLETED & LIVE-VERIFIED (Phases R0–R5 Signed Off on `lab`)  
> **Companion Docs:** [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md) · [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md)

---

## 1. Hierarchical Control Model (`Enable Camera` + `Recording Mode`)

Each camera uses a **two-level hierarchy** (`enabled` gates `recording_mode` and `recording_schedule`) so illegal states cannot exist in SQLite, API payloads, or UI:

1. **`Enable Camera` (`cameras.enabled`: `bool`, default `true`) — Master Switch**
   - **UI Subtitle:** *"Master switch — turning off stops live view and all background recording while preserving your recording mode and schedule."*
   - Applies immediately on toggle (admin-only, audited).
   - **`true`:** Camera is active. Opening Live View in the browser **always** streams live video; background disk recording is governed strictly by `recording_mode`.
   - **`false`:** Immediately stops ingest, deletes active MediaMTX paths, releases the 4G slot (0 bytes data, 0 USB writes), emits a `camera_disabled` timeline event, and disables the Recording Mode & Schedule controls in Settings **without clearing** their saved values. On Live View, the tile displays **`Camera Disabled`** with a 1-tap **`Enable Camera`** button (admin-only) and no live feed.

2. **`Recording Mode` (`cameras.recording_mode`: `'continuous' | 'scheduled' | 'live_only'`, default `'continuous'`)**
   - **`continuous` (24/7):** Streams and records continuously to USB (`record: yes`) even when all browsers are closed.
   - **`live_only` (Live Only):** Never writes `.mp4` segments (`record: no`). Sleeps (`idle`, 0 bytes 4G, slot free for mobile app) when no browser is viewing Live View; wakes automatically on-demand when any user opens Live View.
   - **`scheduled` (Scheduled):** Records to USB (`record: yes`) inside configured 5-minute-aligned time intervals (with native overnight `+1d` wrap-around). Outside active intervals, behaves identically to `live_only` (sleeps when idle, wakes on-demand for Live View).
   - **Unified Draft-then-Save Semantics:** Changing `Recording Mode` (between `Live Only`, `24/7`, and `Scheduled`) and editing schedule intervals share **one unified dirty-state form** with explicit **`Save Recording Settings`** / **`Discard`** buttons — eliminating asymmetric autosave surprises. Selecting `Scheduled` when no intervals exist pre-fills an **unsaved draft** interval (`09:00 AM – 05:00 PM`, Every Day); both frontend and backend reject saving `scheduled` with zero intervals.

---

## 2. Pure `effective_state()` & Observed-Write Recording Indicators

All runtime decisions, `/api/health` telemetry, and Live View tile badges derive from **one 100% pure domain function** (zero side effects, zero logging/audit inside it):

```python
compute_effective_state(
    camera: CameraRecord,
    worker: WorkerTelemetry | None,
    storage_healthy: bool,
    now_utc: datetime,
    now_mono: float,
) -> EffectiveCameraState
```

`EffectiveCameraState` strictly separates **recording intent** (`should_record`) from **observed disk writes** (`recording: RecordingIndicator`), ensuring a red **`REC`** pill **never** appears when nothing is being written to USB:

```python
class ConnectionIndicator(StrEnum):
    DISABLED = "disabled"
    PAUSED = "paused"
    WAKING = "waking"
    LIVE = "live"
    BUSY = "busy"                  # -40 mobile app holds 4G slot
    WAKE_TIMEOUT = "wake_timeout"  # >8s on-demand wake timeout
    OFFLINE = "offline"

class RecordingIndicator(StrEnum):
    RECORDING = "recording"        # intent AND active/fresh writes observed
    STARTING = "starting"          # intent AND within first-segment startup grace
    FAULT = "fault"                # intent BUT offline / USB unmounted / stalled / busy
    LIVE_ONLY = "live_only"        # recording_mode == live_only
    SCHEDULED_IDLE = "scheduled_idle"  # recording_mode == scheduled, outside window
    STOPPED = "stopped"            # enabled == False or paused

@dataclass(frozen=True, slots=True)
class EffectiveCameraState:
    connection: ConnectionIndicator
    recording: RecordingIndicator
    should_record: bool            # intent only (config + pause + schedule)
    degraded_reason: str | None    # "bad_timezone" | "corrupt_schedule" | None
    next_transition_utc: datetime | None  # drives "Scheduled (Next: 09:00 AM)" & pre-roll
```

### Observed-Write Rule (`REC` Truthfulness)
- `worker` tracks `recording_started_mono` and `last_segment_write_mono` (updated from MediaMTX path recording status and `runOnRecordSegmentComplete` hook).
- Staleness ceiling scales with the camera's segment duration: `segment_stale_sec = effective_segment_sec + AppConstants.RECORDING_STALE_MARGIN_SEC` (e.g., `+45 s`).
- When `should_record == True`:
  - If `!storage_healthy` or `worker.state in (OFFLINE, BACKOFF, SLOT_BUSY)` → **`FAULT`** (amber/red **`REC Fault`** pill, never red `REC`).
  - Else if stream is publishing & within first segment grace (`now_mono - recording_started_mono < segment_stale_sec`) → **`STARTING`** (or **`RECORDING`** once MediaMTX reports active recorder).
  - Else if `now_mono - last_segment_write_mono <= segment_stale_sec` → **`RECORDING`** (red **`REC`** pill).
  - Else → **`FAULT`** (`REC Stalled`).

### Complete State Truth Table

| `enabled` | `recording_mode` | Runtime Condition | Background (No Browser) | Browser Open (Live View) | Connection Badge | Recording Badge |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| **`false`** | *(preserved)* | Any | **Stopped** (0 4G, slot free) | **Blocked** (`Camera Disabled` + `Enable Camera`) | `Disabled` | `Stopped` |
| **`true`** | *(any)* | `Paused 15m (App)` | **Yielded to Mobile App** | Amber pause bar + `Resume NVR` | `Paused` | `Stopped` |
| **`true`** | `continuous` | Online & writing | **Streaming 24/7** | Instant Live View | Green dot | **`REC`** (red) |
| **`true`** | `continuous` | Offline / USB down / stalled | Retrying (backoff) | `Stream Offline` + `Retry` | Red dot (`Offline`) | **`REC Fault`** (amber/red) |
| **`true`** | `live_only` | Idle / Viewer open | **Idle** (0 4G, slot free) | `Waking camera...` → Live View | Green dot | **`Live Only`** (muted) |
| **`true`** | `scheduled` | Inside window & writing | **Streaming (Scheduled)** | Instant Live View | Green dot | **`REC`** (red) |
| **`true`** | `scheduled` | Inside window, camera busy (`-40`) | Retrying + missed-window event | `Camera Busy (Mobile App)` + `Retry` | Amber dot (`Busy`) | **`REC Fault`** (`Missed: Busy`) |
| **`true`** | `scheduled` | Inside window, camera offline | Retrying + missed-window event | `Stream Offline` + `Retry` | Red dot (`Offline`) | **`REC Fault`** (`Offline`) |
| **`true`** | `scheduled` | Outside window | **Idle** (0 4G, slot free) | `Waking camera...` → Live View | Green dot | **`Scheduled (Next: 09:00 AM)`** |
| **`true`** | `live_only` / `scheduled` | Viewer wake busy (`-40`) | **Idle** | `Camera Busy (Mobile App Active)` + `Retry` | Amber dot (`Busy`) | Mode badge |
| **`true`** | `live_only` / `scheduled` | Viewer wake timeout (`>8 s`) | **Idle** | `Couldn't Wake Camera` + `Retry` | Red dot (`Timeout`) | Mode badge |

### Playback Timeline Gap Semantics (View 2 — Recordings)
To ensure crashes, USB-full failures, or hangs **never** masquerade as deliberate non-recording periods, gap attribution is **explicitly inverted**:
- **Expected-Gap Events Emitted:** `RecorderManager` & `CameraService` emit explicit `camera_events` at deliberate transitions (`schedule_window_end`, `mode_live_only`, `camera_disabled`, `paused_for_app`, `schedule_missed_busy`, `schedule_missed_offline`).
- **View 2 Rendering:**
  - Gaps bounded by an expected-gap event (`schedule_window_end`, `mode_live_only`, `camera_disabled`, `paused_for_app`) render as clean neutral track with a hover tooltip naming the exact reason.
  - **Unmarked gaps** (no expected-gap event while `should_record` was expected) render with a subtle amber caution underline + tooltip (`"Unexpected recording gap"`).

---

## 3. Demand-Driven Lifecycle, Pre-Roll & MediaMTX Architecture

### 3.1 Single Ingest Predicate (With Pre-Roll)

```text
in_preroll =
    camera.recording_mode == "scheduled"
    AND NOT effective_state.should_record
    AND effective_state.next_transition_utc is not None
    AND (effective_state.next_transition_utc - now_utc) <= SCHEDULE_PREROLL_SEC  # 30s

should_stream =
    camera.enabled
    AND NOT paused
    AND (effective_state.should_record OR in_preroll OR now_mono < worker.live_lease_until)
```

- **Pre-Roll Eliminates 15–25 s Window-Start Loss:** For an idle 4G KP2P camera in `scheduled` mode, the worker wakes **`30 s` before** `next_transition_utc` (with `record: no`), establishes the KP2P/SRT stream early, and flips `record: yes` cleanly at the window boundary. Cost is ~30 s of 4G traffic per window.
- **Scheduled-Start Contention (`-40` Busy / Offline):** If the pre-roll or boundary wake fails because the mobile app holds the 4G slot (`-40`) or the camera is offline, the worker retries via standard backoff, emits a rate-limited `schedule_missed_busy` / `schedule_missed_offline` event, and surfaces `REC Fault` until connected.

### 3.2 Two Explicitly Documented On-Demand Mechanisms (KP2P vs RTSP)

1. **KP2P Cameras (`kp2p_cloud` / `kp2p_lan`) — Unified Monotonic `live_lease_until`:**
   - **Wake (`POST /stream/<id>.../whep`):** If not streaming, `StreamProxyService` calls UDS IPC `request_live(camera_id)` → `RecorderManager` sets `live_lease_until = max(live_lease_until, now + 30.0)` and wakes the worker. `StreamProxyService` polls loopback MediaMTX **`GET /v3/paths/get/cam_<id>`** (single path, every `250 ms`, max `8.0 s`) until ready, then forwards the WHEP offer.
   - **Keepalive (every `5 s`):** One single shared **`GET /v3/paths/list`** per tick serves **all** on-demand cameras at once, summing readers across `cam_<id>`, `cam_<id>_audio`, and `cam_<id>_live`:
     - If `readers > 0`: refreshes `live_lease_until = max(live_lease_until, now + 15.0)`.
     - If `readers == 0` and `now >= live_lease_until` (and not `should_record`/`in_preroll`): sends `P2PK 0x1e CLOSE`, stops FFmpeg, and returns to `idle`.
   - **Release (`DELETE /stream/<id>.../whep/<sid>`):** Calls best-effort `release_live(camera_id)` clamping `live_lease_until = min(live_lease_until, now + 15.0)`.
   - **No hover pre-wake:** Passing the cursor over a tile never wakes a sleeping 4G camera.
2. **LAN RTSP Cameras (`rtsp`) — Native MediaMTX `sourceOnDemand` (Phase R0 Verified Rule):**
   - `should_record == True`: `sourceOnDemand: no`, `record: yes`.
   - `should_record == False` while `readers > 0`: **patch `record: no` ONLY** (proven 100% zero-drop for active viewers on `MediaMTX v1.22.1`).
   - `should_record == False` once `readers == 0`: patch `sourceOnDemand: yes`, `sourceOnDemandCloseAfter: 15s` so the idle RTSP pull disconnects cleanly without ever kicking an active viewer.

#### Phase R0 Empirically Verified `MediaMTX v1.22.1` Hot-Patch Results
Verified via `tests/integration/test_mediamtx_r0_hotpatch.py` (`172 passed`, `99.99%` branch coverage, `ruff` + `mypy --strict` green):

| Path Type & `PATCH` Payload | Recording Stops/Starts Cleanly? | Source Preserved? | Active Reader Preserved? | Locked Phase R3 Strategy |
| :--- | :---: | :---: | :---: | :--- |
| **KP2P/SRT (`record: true ↔ false`)** | **Yes** | **Yes (`true`)** | **Yes (`true`)** | Hot-patch `record` directly at any time (zero-drop). |
| **RTSP Pull (`record: false` only)** | **Yes** | **Yes (`true`)** | **Yes (`true`)** | Hot-patch `record` directly while viewers are attached (zero-drop). |
| **RTSP Pull (`record: false` + `sourceOnDemand: true`)** | **Yes** | Path torn down (`ready=false`) | **No (`false`, reader disconnected)** | **Defer `sourceOnDemand: true` until `readers == 0`** (zero viewer drop!). |

### 3.3 Fail-Safe Scheduler Isolation & `/api/health` Degraded Surfacing

- `compute_effective_state()` is **strictly pure** and **only parses `recording_schedule_json` and resolves `ZoneInfo(camera.timezone)` when `camera.recording_mode == 'scheduled'`**. A corrupt unused blob on a `continuous` or `live_only` camera never degrades it.
- If a `scheduled` camera has an invalid timezone or corrupt JSON:
  - `compute_effective_state()` returns `should_record = True` (fail-safe toward recording) and `degraded_reason = "bad_timezone" | "corrupt_schedule"`.
  - The scheduler loop isolates each camera in `try/except`, emits a rate-limited audit/system event, and exposes `degraded_reason` in `/api/health` (surfaced as a warning badge in Telemetry & Settings so fail-safe recording never silently burns 4G data unnoticed).

---

## 4. Hybrid Schedule Model (Interval Rows + 5-Min Weekly Slot Evaluator)

### 4.1 SQLite Migration (`v2 → v3`) & Verified Downgrade Path

`cameras.enabled` (master camera power) and `cameras.timezone` (IANA timezone, default `'UTC'`) already exist in SQLite `v2`. Migration `v2 → v3` adds:

```sql
ALTER TABLE cameras
  ADD COLUMN recording_mode TEXT NOT NULL DEFAULT 'continuous';

ALTER TABLE cameras
  ADD COLUMN recording_schedule_json TEXT NOT NULL DEFAULT '[]'
  CHECK (json_valid(recording_schedule_json) AND length(recording_schedule_json) <= 8192);
```

- **Extensibility:** `recording_mode` intentionally omits a rigid SQLite `CHECK` enum (SQLite cannot `ALTER` a `CHECK` in place without rebuilding the table when `'motion'` is added later); mode values are strictly validated by `RecordingMode(StrEnum)` in the domain/repo/Pydantic layers, while the `json_valid` + `8 KiB` size `CHECK` guards storage integrity against any write path.
- **Verified Downgrade Safety:** Confirmed in [app/db/database.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/database.py#L227) — `schema_migrations` tracks applied versions as a set and never rejects `version > max_known`, and `_create_pre_migration_backup()` writes `nvr.db.pre_migration.bak` before applying `v3`. An older v2 binary boots cleanly, ignores the new columns, and records continuously.

### 4.2 Interval Storage Schema & 5-Minute Weekly Slot Evaluator (`2016` Slots/Week)

Stored sorted by `(start_min, end_min)` in `recording_schedule_json`:

```json
[
  {
    "id": "sch_01",
    "start_min": 540,
    "end_min": 1020,
    "days": [0, 1, 2, 3, 4, 5, 6],
    "kind": "continuous"
  },
  {
    "id": "sch_02",
    "start_min": 1320,
    "end_min": 360,
    "days": [4],
    "kind": "continuous"
  }
]
```

- **5-Minute Granularity (`SLOT_MIN = 5`, `SLOTS_PER_DAY = 288`, `SLOTS_PER_WEEK = 2016`):** `start_min % 5 == 0`, `end_min % 5 == 0`, `start_min in 0..1435`, `end_min in 5..1440`, `start_min != end_min`, `<= 16` intervals per camera.
- **Midnight End (`1440`) & Native Overnight (`start_min > end_min`):** `12:00 AM` end maps to `1440`; `start_min > end_min` wraps cleanly past midnight into `(day + 1) % 7` (including Sunday → Monday) via `((d * 288 + start_min // 5 + k) % 2016)`.
- **Same-`kind` Overlap Rejection:** Expanding into `slot -> interval` per `kind` catches typos and cross-day collisions (`Friday 10:00 PM – 06:00 AM` overlapping `Saturday 05:00 AM – 09:00 AM`) with a clear error naming the conflicting day & interval, while allowing future `kind="motion"` overlays inside `kind="continuous"` windows without conflict. Adjacent intervals (`end == next_start`) pass cleanly.
- **`next_transition(local_dt)` & Explicit Wall-Clock DST Policy:**
  - `WeeklySchedule.next_transition(dt)` scans forward `1..2016` slots from `floor_to_slot(dt)` using **naive local arithmetic before re-localizing** (`ZoneInfo`), returning `None` if constant all week (`0` or `2016` slots).
  - **DST Policy:** Spring-forward skips the nonexistent local hour once that night; fall-back covers both occurrences of a repeated scheduled hour.
- **Single Canonical Validator (Zero Python/JS Drift):** Backend exposes `POST /api/cameras/validate-schedule` backed directly by `app/domain/schedule.py` (debounced ~150 ms in the UI, plus authoritative on save). Frontend `schedule_ctrl.js` handles display formatting (12h/24h, `+1d`) and 24h bar geometry only — **no duplicated overlap validator to drift**.

---

## 5. Cupertino UI/UX Specification

### 5.1 Camera Settings → `NVR & Stream`

- **Quick Controls *(Applies Immediately — zero floating save bar)*:**
  - **`Show Widget on Live Home`:** Instant toggle (browser `localStorage` only).
  - **`Enable Camera`:** Instant master toggle with descriptive subtitle (*"Master switch — turning off stops live view and all background recording while preserving your recording mode and schedule."*).
- **Recording:**
  - **`Recording Mode` (`[ Live Only | 24/7 | Scheduled ]`):** Disabled (preserving selection) when `Enable Camera = OFF`, with **`Copy Recording Config...`** in the section header.
  - **`Record Audio Track`:** Part of the `Recording` section; automatically grayed out and disabled in `Live Only` mode (or when camera is disabled) while preserving its saved preference.
  - **`Recording Schedule` Panel** (visible when `Scheduled` is selected):
    - Read-only 7-day **Weekly Overview** matrix (Phase R4b; replaces single-day preview tabs) + clearly separated editable **Schedule Rules** (`[ 09:00 AM ] to [ 05:00 PM ]` + `+1d` badge for overnight, `M T W T F S S` pills, day presets, delete button).
    - **`Copy Recording Config...` Modal:** Multi-select checklist of target cameras + diff summary (*mode + interval count*), with an explicit **amber timezone mismatch warning** whenever a target camera uses a different `timezone` than the source. Atomic via `POST /api/cameras/{id}/copy-recording-config` (admin-only, audited).
- **Zero Permanent Footer + Floating Extended Action Pill (`[ Discard ] [ Save ]`):**
  - Eliminated static bottom footer across both `NVR & Stream` and `Camera Hardware` tabs (`Delete Camera...` moved to `Danger Zone` at the end of scroll; top-right `×`, backdrop, and `Esc` handle dismissal).
  - Editing any draft field on the active tab reveals a single floating frosted extended pill (`[ Discard ] [ Save ]`) submitting one atomic `PATCH`. Attempting to dismiss while dirty opens a custom Cupertino **`Unsaved Changes`** alert dialog (`Cancel` / `Discard Changes`).

### 5.2 Custom Zero-Scroll 5-Minute Time Picker & Weekly Overview (Sub-Phase R4b)

- Zero native `<input type="time">` (also avoids iOS Safari ignoring `step=300` on native time inputs) and zero 288-item scrolling `<select>` dropdowns.
- **Read-Only 7-Row Weekly Overview Matrix:** Displays all 7 days (`Mon–Sun`) simultaneously so overnight `+1d` spillovers are visible at a glance and never confused with the editable `M T W T F S S` rule pills below.
- **Option C — Zero-Scroll Compact Grid Popover (`.ui-time-picker`):** Anchored frosted popover on desktop / bottom sheet on mobile (`< 768px`), focus-trapped, ARIA `dialog`/`listbox`-compliant + keyboard (`↑`/`↓`/`Tab`/`Enter`/`Esc`), `>= 44px` tap targets:
  - **Period Toggle (12h):** `[ AM | PM ]` + `12h / 24h` auto-detected via `Intl.DateTimeFormat`.
  - **Hour Grid:** Zero-scroll `4×3` (`12, 01..11` in 12h) or `6×4` (`00..23` in 24h), plus 1-tap `End of Day (24:00)` shortcut when picking an end time.
  - **Minute Grid:** Zero-scroll `4×3` covering all **12 clean 5-minute stops** (`00, 05, 10, ..., 55`).
  - **Quick Presets:** `Work (9A–5P)` · `Daytime (6A–6P)` · `Evening (6P–12A)` · `Night Shift (10P–6A +1d)` + smart non-overlapping default on `+ Add Interval` and 1-tap day presets (`Every Day` · `Weekdays` · `Weekends`).

---

## 6. Phased Execution Plan (Checkbox Tracker)

Every phase must pass `pytest --cov=app --cov-branch --cov-fail-under=95 && ruff check . && mypy app tests spike` before checking off and moving to the next phase.

### Phase R0 — Pre-Flight MediaMTX `v1.22.1` Hot-Patch Verification Gate (KP2P + RTSP) — **COMPLETED**
- [x] Test live on `lab` (`MediaMTX v1.22.1`): `PATCH /v3/config/paths/patch/cam_<id>` toggling `record: true <-> false` with an active SRT publisher and active reader — **confirmed zero-drop**: `kp2p_record_off_source_preserved=true`, `kp2p_record_off_reader_preserved=true`, `kp2p_record_on_source_preserved=true`, `kp2p_reader_exit_code=null`, fMP4 writes cleanly stop/resume.
- [x] Test live on `lab` (`MediaMTX v1.22.1`): `PATCH /v3/config/paths/patch/<rtsp_path>` toggling `record` alone vs `record` + `sourceOnDemand` with an active reader — **confirmed**: `record`-only is zero-drop (`rtsp_record_only_source_preserved=true`, `rtsp_record_only_reader_preserved=true`), while flipping `sourceOnDemand: true` drops active readers (`rtsp_source_on_demand_reader_preserved=false`). Locked fallback: patch `record: false` immediately and defer `sourceOnDemand: true` until `readers == 0`.
- [x] Recorded verified `MediaMTX v1.22.1` findings in §3.2 and passed full gate (`172 passed`, `99.99%` branch coverage, `ruff` + `mypy --strict` green across 126 files).

### Phase R1 — Domain Core (`RecordingMode`, `WeeklySchedule`, `next_transition`, `effective_state`) & SQLite `v2 → v3` — **COMPLETED**
- [x] Add zero-magic-number constants to [app/config.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/config.py) (`SCHEDULE_SLOT_MIN=5`, `SCHEDULE_SLOTS_PER_DAY=288`, `SCHEDULE_SLOTS_PER_WEEK=2016`, `SCHEDULE_MAX_INTERVALS=16`, `SCHEDULE_MAX_INTERVAL_ID_LEN=64`, `SCHEDULE_MAX_JSON_BYTES=8192`, `SCHEDULE_PREROLL_SEC=30.0`, `SCHEDULE_TICK_INTERVAL_SEC=15.0`, `RECORDING_STALE_MARGIN_SEC=45.0`, `LIVE_ON_DEMAND_INITIAL_LEASE_SEC=30.0`, `LIVE_ON_DEMAND_GRACE_SEC=15.0`, `LIVE_WAKE_TIMEOUT_SEC=8.0`, `LIVE_WAKE_POLL_SEC=0.25`).
- [x] Add `RecordingMode`, `ConnectionIndicator`, `RecordingIndicator` in [app/domain/enums.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/domain/enums.py) and `EffectiveCameraState`, `CameraRecord` fields (`recording_mode`, `recording_schedule_json`), and `WorkerTelemetry` write-observation fields (`recording_started_mono`, `last_segment_write_mono`, `mediamtx_recording`) in [app/domain/models.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/domain/models.py).
- [x] Create [app/domain/schedule.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/domain/schedule.py): `ScheduleInterval`, `WeeklySchedule` (`from_intervals`, same-`kind` overlap rejection, O(1) `contains(dt)`, `next_transition(dt)` with naive-local DST spring-forward/fall-back handling, JSON parse/serialize) and strictly pure `compute_effective_state(...)` (only parses schedule/TZ when `recording_mode == 'scheduled'`).
- [x] Add SQLite migration `v2 → v3` in [app/db/database.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/database.py) (`recording_mode`, `recording_schedule_json` with `json_valid` + `<= 8192` `CHECK`) and update [app/db/camera_repo.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/camera_repo.py).
- [x] Add unit + Hypothesis property tests in [tests/unit/test_schedule.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_schedule.py) and migration/constraint tests in [tests/unit/test_db_repositories.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_db_repositories.py) — **verified on `lab`**: `185 passed`, `99.99%` branch coverage (`app/domain/schedule.py` `100%` across 230 stmts / 92 branches), `ruff` + `mypy --strict` green across 128 source files.

### Phase R2 — Backend API (`CameraService`, Validation Endpoint & `copy-recording-config`) — **COMPLETED**
- [x] Update [app/schemas/cameras.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/schemas/cameras.py): `ScheduleIntervalDto`, `ScheduleValidateRequest/Response`, `CameraCopyRecordingConfigRequest/Response`, extend `CameraCreateRequest` / `CameraUpdateRequest` / `CameraResponse` (`recording_mode`, `recording_schedule`).
- [x] Update [app/services/camera_service.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/camera_service.py), [app/db/camera_repo.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/camera_repo.py), & [app/web/routers/cameras.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/web/routers/cameras.py):
  - Enforce empty-schedule guard (`scheduled` requires `>=1` interval), IANA timezone guard, and canonical schedule validation.
  - Add `POST /api/cameras/validate-schedule` (single source of truth for UI validation — zero Python/JS drift).
  - Add single-transaction atomic admin-only `POST /api/cameras/{id}/copy-recording-config` (returns timezone mismatch warnings if any, writes audit log).
  - Emit expected-gap events (`camera_disabled`, `mode_live_only`) on config mutations.
- [x] Expose per-camera `camera_states` (`effective_state`) & `degraded_cameras` in `/api/health` ([app/web/routers/health.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/web/routers/health.py) & [app/schemas/system.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/schemas/system.py)).
- [x] Add exhaustive unit & integration tests ([tests/unit/test_db_repositories.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_db_repositories.py), [tests/unit/test_provider_and_camera_services.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_provider_and_camera_services.py), [tests/integration/test_recording_modes_api.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/integration/test_recording_modes_api.py)) — **verified on `lab`**: `187 passed`, `99.99%` branch coverage (`100%` on all Phase R2 modules), `ruff` + `mypy --strict` green across 129 source files, `10/10` integration tests, plus live `curl` verification on `http://nvr-forge.lab`.

### Phase R3 — MediaMTX Recording Policy, On-Demand Lease, Pre-Roll & Fail-Safe Scheduler — **COMPLETED**
- [x] Update [app/services/mediamtx_manager.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/mediamtx_manager.py) & [app/bootstrap.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/bootstrap.py): per-camera `record_enabled: bool`, RTSP `sourceOnDemand: yes/no` + `sourceOnDemandCloseAfter: 15s`, and single-path `get_path(path_name)` (`/v3/paths/get/<name>`).
- [x] Update [app/services/recorder_manager.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/recorder_manager.py), [app/services/kp2p/stream_worker.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/kp2p/stream_worker.py), & [app/services/recording_indexer.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/recording_indexer.py):
  - Unified `live_lease_until_mono` + `request_live` / `release_live` UDS IPC handlers + `now_mono` in `health`.
  - Pre-roll wake (`30 s` before `next_transition`) + scheduled-start retry & missed-window events (`schedule_missed_busy`, `schedule_missed_offline`) + `schedule_window_end` expected-gap event.
  - Single shared `/v3/paths/list` every 5 s for on-demand reader keepalive across `cam_<id>`, `_audio`, `_live` (ignoring internal `rtspSession` loopback republishers on raw `cam_<id>`); clean `P2PK 0x1e CLOSE` teardown when idle; Phase R0 RTSP rule deferring `sourceOnDemand: true` until `readers == 0`.
  - Per-camera isolated fail-safe tick (rate-limited audit on `degraded_reason`), truthful observed-write tracking (`recording_started_mono`, `last_segment_write_mono`, `mediamtx_recording`), and non-blocking `asyncio.to_thread` + unchanged-clip `skip_if_unchanged` reconciliation.
- [x] Update [app/services/stream_proxy.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/stream_proxy.py): invoke `request_live` + poll `get_path` (250 ms, max 8 s) on WHEP `POST` for idle KP2P cameras (returning typed `409`/`504` `X-NVR-Wake-Status` responses) and best-effort `release_live` on WHEP `DELETE`.
- [x] Add exhaustive unit/integration tests ([test_mediamtx_manager.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_mediamtx_manager.py), [test_stream_worker.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_stream_worker.py), [test_stream_proxy.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_stream_proxy.py), [test_recorder_manager.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_recorder_manager.py), [test_recording_indexer.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/unit/test_recording_indexer.py)) — **verified on `lab`**: `189 passed`, `99.99%` branch coverage (`100%` on all Phase R3 modules), `ruff` + `mypy --strict` green across 129 files, plus live 4G hardware verification (`continuous → live_only idle → on-demand browser wake with 0 disk writes → continuous`).

### Phase R4a — Frontend Settings, Unified Draft Form, Live Indicators & Timeline Gap Rendering — **COMPLETED**
- [x] Created pure [app/static/js/schedule_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/schedule_ctrl.js): locale 12h/24h formatter, `+1d` overnight labeler, 5-minute aligned time options, and 24h coverage bar geometry projector (calls backend `POST /api/cameras/validate-schedule` for validation — zero duplicated overlap logic).
- [x] Updated [app/static/js/constants.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/constants.js), [app/static/js/api_client.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/api_client.js), [app/static/js/player.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/player.js), [app/static/js/recordings_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/recordings_ctrl.js), [app/static/js/app.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/app.js), and [app/static/index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html):
  - Camera Settings: instant `Show Widget on Live Home` & `Enable Camera` switches, `Recording` section with 3-way `Recording Mode` (`Live Only | 24/7 | Scheduled`), `Record Audio Track` (grayed/disabled in `Live Only`), `Copy Recording Config...` modal with diff & amber timezone mismatch warning, zero fixed footer (`Delete Camera...` in scroll-bottom `Danger Zone`), unified floating extended `[ Discard ] [ Save ]` pill across both `NVR & Stream` and `Camera Hardware` tabs, and custom Cupertino `Unsaved Changes` close-guard alert dialog.
  - Live View Tiles: independent Connection dot + explicit observed-write **`REC`** / **`REC Starting`** / **`REC Fault`** / **`Live Only`** / **`Scheduled (Next: ...)`** / **`Stopped`** badge; typed `X-NVR-Wake-Status` handling with **`Camera Disabled`** (+ `Enable Camera`), **`Waking camera...`**, **`Camera Busy (Mobile App Active)`**, and **`Couldn't Wake Camera`** (+ `Retry`) overlays.
  - View 2 Recordings Timeline: attributed expected-gap bands/tooltips (`Paused (App)`, `Camera Disabled`, `Scheduled Idle`, `Live Only Mode`) vs unmarked amber **`Unexpected recording gap`** caution indicator.
  - Telemetry & Settings: prominent amber `Fail-Safe Schedule Alert` banner and per-camera degraded callout surfacing any camera with `degraded_reason != null`.
- [x] Updated [tests/ui/test_phase3_batch3b_ui.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/ui/test_phase3_batch3b_ui.py) & [tests/integration/test_mediamtx_r0_hotpatch.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/integration/test_mediamtx_r0_hotpatch.py) (removed probe print, promoted invariants to asserts) — **verified on `lab`**: `189 passed`, `99.99%` branch coverage, `ruff check .` green, `mypy --strict` green across 129 files, `10/10` integration tests.

### Phase R4b — Zero-Scroll 5-Minute Time Picker & Read-Only Weekly Overview Matrix — **COMPLETED**
- [x] Added `.ui-time-picker`, `.ui-time-pill`, `.ui-time-grid`, `.ui-time-grid-24`, `.ui-time-cell`, `.ui-preset-chip`, and `.ui-week-matrix` frosted popover (desktop) & bottom-sheet (mobile `< 768px`) primitives to [frontend/input.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/frontend/input.css) and compiled [app/static/css/app.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/css/app.css).
- [x] Replaced single-day preview tabs with the read-only 7-row `Weekly Overview` matrix and replaced 288-item `<select>` dropdowns with the zero-scroll Option C 5-minute grid `.ui-time-picker` (`00, 05, ..., 55` stops, auto 12h/24h locale, `End of Day (24:00)` shortcut, keyboard `↑`/`↓`/`Enter`/`Esc`, quick range presets, smart non-overlapping `+ Add Interval`, and 1-tap `Every Day`/`Weekdays`/`Weekends` day presets) in [app/static/index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html), [app/static/js/constants.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/constants.js), [app/static/js/schedule_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/schedule_ctrl.js), & [app/static/js/app.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/app.js).
- [x] Added UI contract tests in [tests/ui/test_phase3_batch3b_ui.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/ui/test_phase3_batch3b_ui.py) verifying zero `<input type="time">` and zero `<select` in `#nvr-schedule-section`, zero emojis, compiled Option C `.ui-time-picker` & `.ui-week-matrix` CSS/ARIA markers, independent `REC` / `REC Fault` indicators, and `validate-schedule` + `copy-recording-config` integration — **verified on `lab`**: `189 passed`, `99.99%` branch coverage, `ruff check .` green, `mypy --strict` green across 129 files, `10/10` integration tests.

### Phase R5 — Full Automated Gate & Live Hardware Sign-Off on `lab` — **COMPLETED**
- [x] `docker compose --profile test run --rm nvr-test` passes 100% (`190 passed`, `99.99%` branch coverage, `ruff check .` green, `mypy app tests spike` green across 129 files, `11/11` integration tests including full-stack Phase R5 E2E sign-off in [test_recording_modes_api.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/tests/integration/test_recording_modes_api.py)).
- [x] Live verified on `50ft Road` (`880c12f8634a`) on `lab` (plus live-tuned FFmpeg SRT `-analyzeduration`/`-probesize` cutting cold wake from ~10 s → ~6 s, `LIVE_WAKE_TIMEOUT_SEC=15.0`, and `_audio`/`_live` `-fflags +igndts` + `-pkt_size 1200` eliminating false H.265 B-frame WebRTC drops & RTP remux):
  - `Enable Camera = OFF` → Live View shows `Camera Disabled` + `Enable Camera`, `workers: {}`, zero 4G traffic; re-enabling wakes cleanly on first try preserving mode & schedule.
  - `Recording Mode = Live Only` → browser closed = zero `.mp4` files & 4G slot free for TrueCloud app; opening Live View wakes cleanly (`Waking camera...` → Live H.265 + Opus audio, `connection: "live"`, `recording: "live_only"`, `mediamtx_recording: false`, zero disk writes).
  - `Recording Mode = Scheduled` → verified Option C zero-scroll 5-min grid picker, read-only 7-row Weekly Overview matrix, overnight `+1d` wraparound, backend overlap rejection, boundary transitions, and atomic `Copy Recording Config...` with timezone warning.
