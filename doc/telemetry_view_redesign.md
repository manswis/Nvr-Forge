# NVR-Forge — View 3 (Telemetry & System Health) 1:1 Redesign Specification & Execution Plan

> **Status:** Approved Design Blueprint — Ready for Phased Implementation  
> **Reference Prototype:** `nvr-forge-telemetry_v3.html` (1:1 visual, behavioral, and interaction parity target)  
> **Scope:** Replace the current static KPI/event-list View 3 in [index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html) and [charts.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/charts.js) with the full diagnostic Telemetry & System Health workspace, backed by real 5-minute time-series sampling, shared SQLite incident triage, vendored ECharts (zero CDN), and deep-links into View 2 Recordings.

---

## 1. Architectural Alignment & Mandatory Guardrails

Every phase in this document must strictly obey `doc/architecture_and_coding_standards.md` and the existing UI test contracts (`tests/ui/test_phase3_batch3a_ui.py`, `tests/ui/test_phase3_batch3b_ui.py`):

1. **Guardrail T1 — Zero Runtime CDN (Vendored ECharts):**
   - The `v3` prototype references `https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js`. NVR-Forge strictly forbids external CDN requests at runtime.
   - **Rule:** Download and commit pinned `app/static/js/vendor/echarts.min.js` (`v5.5.1`, SHA-256 verified) and load it via `<script defer src="/static/js/vendor/echarts.min.js?v=551"></script>` before `charts.js` and `app.js`.
2. **Guardrail T2 — Zero Sub-11px Fonts, Zero Emojis, Zero `100vh`, Zero Tailwind Purge Leaks:**
   - The prototype uses `10px` on `.m small`, `.rtag`, `.tr.tab > span::before`, and ECharts `axisLabel.fontSize`. In NVR-Forge, normalize all of those to **`11px` (`0.6875rem`)** so `test_phase3_batch3b_ui.py` passes with zero `text-[10px]` / sub-11px violations.
   - Use only `100dvh` (never `100vh`), inline SVGs (never `<template>` inside `<svg>`), and zero Unicode emojis.
3. **Guardrail T3 — Theme & 6-Accent Token Parity:**
   - Map all prototype CSS variables (`--rgb-bg`, `--rgb-surface`, `--rgb-surface-2`, `--rgb-surface-3`, `--rgb-text`, `--rgb-accent`, `--rgb-status-*`) onto NVR-Forge's existing `frontend/input.css` tokens so **Dark**, **Light**, and all **6 accents** (`blue`, `indigo`, `emerald`, `violet`, `rose`, `amber`) propagate automatically into HTML cards, timeline tracks, and ECharts series/tooltips.
4. **Guardrail T4 — Single Source of Truth for Alert Thresholds (`THR`):**
   - Define alert thresholds once in `AppConstants` (`app/config.py`) and mirror them into `NVR_CONSTANTS.TELEMETRY_THRESHOLDS` (`app/static/js/constants.js`) so the **7 Alert Rules** strip and **ECharts dashed `markLine` thresholds** can never drift.
5. **Guardrail T5 — Real Shared Incident State & Telemetry Ring Buffer (Zero Browser-Only Silos):**
   - Replace prototype `localStorage`-only incident ack/notes with SQLite-backed `incidents` + `incident_notes` tables (keeping `localStorage` only as optimistic offline fallback if needed) so all admins see the same acknowledgements and notes.
   - Bound `telemetry_samples` to a **7-day 5-minute ring buffer** (`2,016` buckets per camera + host) pruned automatically by `RetentionReaper` / `TelemetrySampler`.
6. **Guardrail T6 — View 2 Deep-Link Integration & Admin Audit Parity:**
   - Clicking **`Play footage around this time`** or **`Last footage before`** in the Inspector or Incidents accordion routes cleanly into **View 2 Recordings** (`openRecordingsAt(cameraId, targetEpochMs)`), selects that camera + local date, and seeks the Dual-`<video>` player directly to `targetEpochMs`.
   - Preserve the **Admin Audit Log** (`GET /api/audit`) as the 3rd segmented view (`Incidents | Event log | Audit log`, Admin-only) inside `#incidents` so zero existing functionality is lost.

---

## 2. 1:1 Visual & Functional Section Spec (Matching `nvr-forge-telemetry_v3.html`)

### 2.1 Page Header, Feed Health & Stale Banner
- **Header (`top`):**
  - Left: `Telemetry & System Health` + subtitle `<feed_status> · times in <active_tz>` (tabular-nums).
  - Right: Status pills — `Recorder alive` / `Recorder offline` (`ok`/`crit`), `USB <fs_type> · <rw|ro>` (`ok`/`warn`).
- **Stale Feed Alert (`#stale`, `role="alert"`):**
  - Appears automatically when no SSE event or telemetry poll succeeds for `STALE_TELEMETRY` (`15 s`), displays exact elapsed time since last heartbeat, and applies `.stale` (`opacity: 0.5; filter: grayscale(0.6)`) to `#main`.

### 2.2 Attention Banner & 5-Tile KPI Strip
- **Operational Banner (`#banner`, `aria-live="polite"`):**
  - Healthy: green left accent border — `All systems operational` / `Every camera reachable and recording as expected.`
  - Outage active: red left accent border + subtle red tint — `Attention · <camera> offline for <duration>` + probable cause + missed window count + **`Inspect outage start`** button (calls `go(outageStartIdx)` and scrolls smoothly to `#tracks`).
- **5-Tile Hairline KPI Grid (`.kpis`):**
  1. **`Cameras online`:** `<on> / <total>` · `All reachable` or `<offline_cam_names> offline`.
  2. **`Recording coverage · 24h`:** `<avg>%` + progress bar · per-camera `%` breakdown + `<N> gap/miss`.
  3. **`USB storage free`:** `<free> GB` + used% bar · `of <total> GB · ≈<days> d left (<rate> GB/d)`.
  4. **`Ingest now`:** `<avg> Mbps` · `peak <peak> Mbps · 24h`.
  5. **`4G data · month est.`:** `<est> GB` + cap% bar · `of <cap> GB plan · <N> 4G cam(s)` (only shows cap bar when WAN 4G cameras have a monthly cap configured).

### 2.3 Collapsible Alert Rules Strip (`#rulesBox`)
- Collapsed by default (`<details class="ui-panel rulesbar">`); summary displays pill:
  - `All 7 alert rules OK` (green) OR `<K> of 7 alert rules firing` (red) + firing rule names inline.
- Expanded `.rules` grid renders all 7 threshold tiles using canonical `THR` constants:
  1. `Camera offline > 5 min`
  2. `Storage free < <floor> GB`
  3. `USB write p95 > 100 ms`
  4. `AI inference p95 > 35 ms`
  5. `Dropped frames > 3 per 5 min`
  6. `24h coverage < 95%`
  7. `Signal < -100 dBm` (rendered when at least one cellular camera reports RSSI)

### 2.4 Camera Health · 24h Table (`#health`)
- Desktop grid (`.tr`) collapsing cleanly below `700px` into 2-column labeled mobile cards (`data-l="..."` pseudo-labels at `11px`).
- Columns: `Camera` | `State` (`Recording` / `Idle (off-schedule)` / `Offline` / `Offline · recording missed` / `Recording gap`) | `Availability` (recording share excluding scheduled idle) | `Bitrate` (`kbps` or `—`) | `FPS` | `Last frame` (`< 1 s` or `<dur> ago`) | `Link` (`4G · -84 dBm` / `Wi-Fi` / `Wired`) | `Loss` (`%`).

### 2.5 Sticky Frosted Control Toolbar (`#toolbar`)
- Sticks cleanly to top (`backdrop-filter: blur(14px) saturate(1.4)`), with mobile `⋯` overflow drawer (`<700px`):
  - **Time Range (`#rng`):** `6h | 12h | 24h | 3d | 7d` (mobile defaults to `6h`, desktop defaults to `24h`).
  - **Issue Stepper:** `‹ Prev issue | Next issue ›` stepping through sorted `issueStarts` indices (disabled at bounds).
  - **Date Jumper (`<input type="date">`) + `Now` button** (jumps to live tail and unpins cursor).
  - **Timezone Segmented Switch (`#tz`):** `Browser | Camera | UTC`.
  - **`Export bundle` button:** Downloads structured JSON diagnostic bundle (`generated`, `timezone_display`, `range`, `storage`, `incidents`, `events`, `samples`).
  - **Section Jump Links:** `Investigate` · `Incidents` · `Host` · `Capacity`.

### 2.6 Investigate Split (`#investigate`: Fluid Left Column + Sticky `340px` Inspector)
Stacks vertically below `1000px` (`order: 1` Timeline → `order: 2` Inspector → `order: 3` Bitrate → `order: 4` Link Quality).

1. **Recording Timeline Card:**
   - Legend: `Recording` (solid green), `Idle (off-schedule)` (neutral fill), `Offline` (amber radial dots), `Recording missed` (red vertical hatch), `Gap` (red diagonal hatch).
   - Adaptive ruler ticks (`1, 2, 3, 4, 6, 8, 12, 24h` steps computed from container pixel width).
   - Unified synchronized pointer/keyboard scrubber (`.scrub`, `tabindex="0"`):
     - Hover previews cursor timestamp (`.cur` vertical line + edge-clamped time pill `edge-l`/`edge-r`) across Timeline, Bitrate, Link Quality, and Host mini-charts simultaneously via `requestAnimationFrame`.
     - Click pins cursor (`Pinned` mode); `Esc` or `Back to live` unpins.
     - Horizontal drag (`.sel`) zooms smoothly into any `[a, z]` window (`min 12 buckets = 1h`).
     - `←` / `→` keys step `5 min`.
2. **Ingest Bitrate Chart (`ECharts`):**
   - Straight-line segments (`smooth: false`, never fabricating values between 5-min samples) with subtle vertical gradient area fill.
   - Clickable camera toggle legend pills (`aria-pressed`, always keeps at least 1 camera visible).
   - `markArea` overlays: `p10–p90` usual bitrate band per camera + red shaded offline bands.
   - Live readout footer (`<time> · CamA kbps · CamB kbps / offline`).
3. **Link Quality Mini-Charts (`2`-up ECharts sparklines):**
   - `Cellular signal` (`dBm`, dashed red threshold line at `-100 dBm`).
   - `Packet loss` (`%`).
   - Synchronized `.cur` hairline and live numeric readout at cursor index.
4. **Sticky Right-Hand Inspector (`#insp`, `aria-live="polite"`):**
   - Header: Formatted timestamp + tag (`Pinned` / `Live` / `Window end`) + `Back to live` button + mobile `‹ 5m | 5m ›` & `Details/Less` toggle.
   - Per-camera diagnostic cards: `Bitrate` (+ `usual p10–p90`), `FPS`, `Loss`, `Signal`, stream profile & schedule summary, expandable `more… / less` diagnostic cause, and View 2 deep-link (`Play footage around this time` or `No footage at this time · last footage before`).
   - `N event(s) within ±15 min` inline toggle revealing up to 8 nearest timestamped events.

### 2.7 Incidents, Event Log & Admin Audit Log (`#incidents`)
- **5-Tile Summary Strip (`#est`):** `Open incidents`, `Resolved in range`, `Lost recording`, `Offline time`, `Missed windows`.
- **Filter Bar:** `Incidents | Event log | Audit log (Admin)` segmented switcher, Incident status (`All | Ongoing | Unacked`), Severity (`All | Critical | Warning | Info`), Camera select, Search input.
- **Incidents Accordion:**
  - Summary row: Title + Camera chip + `Ongoing`/`Resolved` pill + `Acknowledged <time>` chip + start→end duration + loss/stall/reconnect chips.
  - Expanded body:
    - **Probable Cause** banner + provenance chip (`Diagnosed by recorder` vs `Inferred`).
    - **4-Stage Diagnostic Ladder:** `Ping → TCP :554 → RTSP DESCRIBE → First keyframe` (`✓` ok, `✗` FAIL, `–` skipped).
    - **Lifecycle Step Timeline:** Timestamped offset steps (`start`, `+5m`, etc.) with mono `event_type` code and `Initial stall` / `Retry #N` tags.
    - **Shared Notes & Ack:** Persistent note list + inline input (`maxlength="300"`) + `Save note`, `View on timeline`, `Last footage before` (View 2 deep-link), `Acknowledge/Unacknowledge`, `Copy diagnostics`.
- **Event Log:** Day-grouped chronological log with 3px severity bar, human label + mono `event_type`, collapsed repeat counts (`×N since HH:MM`), camera context (`loss %`, `dBm`), and `Show more` pagination (`40` per page).

### 2.8 Host & Pipeline Signals (`#host`) & Capacity / Retention (`#capacity`)
- **Pipeline & Host Signals:** 4-up ECharts sparklines (`AI inference p95`, `Dropped frames`, `USB write p95`, `Host CPU`) synced to the shared timeline cursor, with dashed red threshold lines on `AI`, `Drops`, and `USB write p95`.
- **Recorder & Host Key-Value Card:** `Recorder uptime`, `Worker restarts (24h)`, `Pipelines active`, `Segment`, `CPU`, `Memory`, `Temperature`, `AI inference p95`, `Dropped frames (24h)`, `USB write p95`, `USB device`, `Clock` (NTP drift), `SSE`, `Version`.
- **Daily Volume · 14 d (`#capacity`):** Stacked ECharts bar chart with rounded top corners, per-camera gradient fills, toggleable camera legend pills, axis hover readout (`Today: X.XX GB total`), and `Retention` pool/oldest-clip summary card.

---

## 3. Backend Design, Instrumentation & API Contract

### 3.1 Existing vs. New Data Inventory (Gap Analysis)

| Signal / Feature in `v3` UI | Current NVR-Forge Source | Gap & Required Backend Work |
|---|---|---|
| Camera state (`rec`, `idle`, `off`, `missed`, `gap`), `last_frame`, `restarts` | `WorkerTelemetry` (`state`, `bytes_rx`, `dropped_frames`, `reconnect_attempts`, `last_segment_write_mono`) + `compute_effective_state()` | Sample every **5 min (`300 s`)** into SQLite `telemetry_samples` so historical `6h–7d` timelines & `24h` availability survive `nvr-recorder` / `nvr-web` restarts. |
| Per-camera **Bitrate (kbps)**, **FPS**, **Packet Loss (%)** | `WorkerTelemetry.bytes_rx` & `dropped_frames` are cumulative counters; FPS is only on first frame | Track per-5m **delta** `bytes_rx * 8 / dt / 1000` → `bitrate_kbps`, `video_frames / dt` → `fps`, and `dropped_frames_delta` inside `CameraStreamWorker` / `TelemetrySampler`. |
| **Cellular Signal (dBm)** & Link type (`4G` vs `LAN/Wi-Fi`) | `CameraRecord.network_scope` (`wan_4g` vs `lan`); `Lte` hardware node cached in `capabilities_json` / `HardwareSettingsService` | Read cached RSSI (`signal_dbm`) when available (or `null` for wired/LAN). **Strict 4G Guardrail:** NEVER wake a sleeping/idle 4G camera to poll RSSI. |
| **Host Signals** (CPU %, Mem MB, Temp °C, USB Write p95 ms, Uptime, NTP drift) | `UsbStorageGuard` checks mount rw/free; `clock_sync.py` checks NTP offset | Add `HostMetricsReader` reading `/proc/stat`, `/proc/meminfo`, `/sys/class/thermal/thermal_zone0/temp` (graceful `None` in Docker/macOS), and record `USB_WRITE_PROBE` / segment write latency p95 in `UsbStorageGuard`. |
| **AI Inference p95 (ms)** | Not implemented yet (no AI detector pipeline in NVR-Forge) | Return `ai_p95_ms: null` cleanly when AI detector is absent; UI renders `"—"` / hides AI chart or shows `"Disabled (no AI worker)"` rather than faking `14 ms`. |
| **4G Monthly Est. & Cap** | `CameraRecord.monthly_cap_gb`, `charts.js` estimator | Move canonical 4G projection into `app/domain/telemetry.py` using real observed 7-day average bitrate per `wan_4g` camera. |
| **7 Alert Rules (`THR`)** | Thresholds scattered or UI-only | Single-source `THR` in `AppConstants` (`app/config.py`) evaluated server-side in `evaluate_alert_rules()` and returned in `/api/telemetry/window`. |
| **Incidents, 4-Stage Diagnostic Ladder & Shared Ack/Notes** | `events` table (`stream_stalled`, `offline_ecode`, `schedule_missed_offline`, `usb_offline`) | Group outage runs in `app/domain/telemetry.py`, record recorder-observed `failed_stage` (`0=Ping, 1=TCP, 2=Stream Probe, 3=First Keyframe`) in `incidents` table, and persist admin `ack` + `notes` in SQLite. |
| **Daily Volume · 14 d** | `VodService` / `RecordingRepository.list_in_range()` | Add single batch SQL aggregate grouped by `(local_date, camera_id)` so 14-day stacked bars need **1 SQL query** (zero full-clip hydration). |

---

### 3.2 SQLite Schema Migration (`v6 → v7` in `app/db/database.py`)

```sql
-- 5-minute time-series ring buffer (max 2,016 buckets/entity = 7 days)
CREATE TABLE IF NOT EXISTS telemetry_samples (
    ts_bucket_utc TEXT NOT NULL,
    camera_id TEXT NOT NULL,              -- camera.id or '__host__'
    state TEXT NOT NULL,                  -- 'rec' | 'idle' | 'off' | 'missed' | 'gap' | 'host'
    bitrate_kbps REAL NOT NULL DEFAULT 0,
    fps REAL NOT NULL DEFAULT 0,
    loss_pct REAL NOT NULL DEFAULT 0,
    signal_dbm REAL,
    disk_write_p95_ms REAL,
    cpu_pct REAL,
    mem_used_mb REAL,
    mem_total_mb REAL,
    temp_c REAL,
    ai_p95_ms REAL,
    dropped_frames INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ts_bucket_utc, camera_id)
);
CREATE INDEX IF NOT EXISTS idx_telemetry_samples_ts
    ON telemetry_samples (ts_bucket_utc);

-- Shared persistent outage incidents & recorder-diagnosed failure stage
CREATE TABLE IF NOT EXISTS incidents (
    incident_key TEXT PRIMARY KEY,        -- deterministic: '<cam_id>:<start_bucket_utc>'
    camera_id TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    ended_at_utc TEXT,                    -- NULL while ongoing
    failed_stage INTEGER,                 -- 0=Ping, 1=TCP, 2=Stream Probe, 3=First Keyframe
    diagnosed INTEGER NOT NULL DEFAULT 0, -- 1=recorder-reported, 0=inferred
    cause TEXT NOT NULL DEFAULT '',
    ack_at_utc TEXT,
    ack_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_started
    ON incidents (started_at_utc DESC);

CREATE TABLE IF NOT EXISTS incident_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_key TEXT NOT NULL REFERENCES incidents(incident_key) ON DELETE CASCADE,
    created_at_utc TEXT NOT NULL,
    author TEXT NOT NULL,
    note_text TEXT NOT NULL CHECK (length(note_text) <= 300)
);
CREATE INDEX IF NOT EXISTS idx_incident_notes_key
    ON incident_notes (incident_key, id);
```

- **Ring-Buffer Cap:** `TelemetrySampler` prunes `WHERE ts_bucket_utc < now - 7d` once per sample cycle (`AppConstants.TELEMETRY_RETENTION_DAYS = 7`, `TELEMETRY_BUCKET_SEC = 300`, `TELEMETRY_MAX_BUCKETS = 2016`), guaranteeing bounded SQLite size (~1–2 MB max).

---

### 3.3 Pure Domain Layer (`app/domain/telemetry.py`)

100% pure, deterministic, zero I/O:
1. **`align_samples_grid(samples, cameras, start_dt, end_dt, bucket_sec=300)`:** Aligns sparse DB rows onto uniform `5-min` buckets (`N = 72 | 144 | 288 | 864 | 2016`) so charts & timeline tracks always have matching indices.
2. **`compute_availability_pct(states)`:** Computes `(rec_count / expected_count) * 100.0` where `expected = {rec, missed, gap}` (explicitly excluding `idle` off-schedule buckets).
3. **`compute_bitrate_quantiles(bitrates, states)`:** Computes `(p10, p90)` over `state == 'rec'` buckets for the `usual p10–p90` shaded ECharts band.
4. **`evaluate_alert_rules(metrics, thresholds)`:** Evaluates all 7 rules from `AppConstants.TELEMETRY_THRESHOLDS` cleanly, returning `(id, label, current_value_label, is_firing)`.
5. **`build_incidents_and_ladder(samples_by_cam, events, persisted_incidents, notes_by_key)`:** Merges contiguous fault runs (`off`/`missed`/`gap`), links matching `events`, attaches recorder-reported `failed_stage` (or infers from `OFFLINE_ECODE` / `STALL_2X_SEGMENT`), and joins shared `ack` & `notes`.
6. **`project_storage_days_left(free_bytes, floor_bytes, volume_14d)`:** Computes 7-day rolling daily GB rate and projected days remaining safely (handles `rate <= 0` → `None` instead of `ZeroDivisionError`).

---

### 3.4 Recorder Instrumentation & IPC (`nvr-recorder` → `nvr-web`)

- **`CameraStreamWorker` (`app/services/kp2p/stream_worker.py`):**
  - Track `video_frames_total`, `audio_frames_total`, and expose `snapshot_interval_deltas()` (bytes/frames/drops since last 5-min bucket) so `TelemetrySampler` computes real interval bitrate (`kbps`) & `fps` cleanly.
  - Record exact `failed_stage` (`0..3`) whenever a connection attempt fails (Relay/Ping `0`, Socket/TCP `1`, Auth/Setup `2`, First Keyframe `3`) so `Incidents` displays **`Diagnosed by recorder`** instead of guessing.
- **`TelemetrySampler` (`app/services/telemetry_sampler.py`):**
  - Runs as a lightweight periodic loop inside `RecorderManager` every `AppConstants.TELEMETRY_BUCKET_SEC` (`300 s`), plus writes an immediate `boot` sample on startup.
  - Reads host stats via injected `HostMetricsReader` protocol (`/proc/stat`, `/proc/meminfo`, thermal sysfs, USB write probe latency) and writes 1 transaction batch to `SqliteTelemetryRepository`.
- **`RecorderManager.ipc_handlers()["health"]`:**
  - Continues returning real-time worker telemetry + adds lightweight `host` live readout (`uptime_sec`, `restarts_24h`, `cpu_pct`, `mem_used_mb`, `mem_total_mb`, `temp_c`, `disk_write_p95_ms`) so the **Live tail** & **Recorder & host** card update in real time on every poll/SSE tick without waiting 5 minutes.

---

### 3.5 REST API Endpoints (`app/web/routers/telemetry.py`)

| Method & Path | Auth | Purpose & Contract |
|---|---|---|
| `GET /api/telemetry/window` | `PrincipalDep` | Query params: `hours` (`6\|12\|24\|72\|168`, default `24`), `end_utc` (optional ISO-8601), `tz` (IANA timezone, default `UTC`). Returns `TelemetryWindowResponse` (5 KPIs, 7 `rules`, `cameras[]` aligned sample arrays + `p10`/`p90` + `availability_pct`, `host` series + live KV, `incidents[]` + `notes`, grouped `events[]`, `volume_14d[]`, `storage`, `sse_connected`, `generated_utc`). |
| `POST /api/telemetry/incidents/{incident_key}/ack` | `AdminDep` | Request: `{"acknowledged": true\|false}`. Updates `incidents.ack_at_utc` & `ack_by`, emits audit entry `telemetry.incident_ack`, returns updated `IncidentSummaryResponse`. |
| `POST /api/telemetry/incidents/{incident_key}/notes` | `AdminDep` | Request: `{"text": "..."}` (`1..300` chars). Inserts into `incident_notes`, emits audit entry `telemetry.incident_note`, returns `IncidentNoteResponse`. |
| `GET /api/telemetry/export` | `PrincipalDep` | Same query params as `/window`. Returns downloadable JSON diagnostic bundle (`Content-Disposition: attachment; filename="nvr-telemetry-YYYYMMDDTHHMM.json"`) with secrets masked (`***`). |

### 3.6 SQLite Batch Volume Query (`SqliteRecordingRepository`)

Add `summarize_daily_volume_by_camera(start_utc, end_utc, tz_name) -> list[DailyCameraVolume]` to `SqliteRecordingRepository` using a single indexed query over `(start_utc, end_utc)` — returning `(utc_or_local_day, camera_id, total_bytes)` for the **Daily volume · 14 d** ECharts stacked bar chart without loading individual `RecordingClip` rows.

### 3.7 Edge Cases & Implementation Guarantees
1. **Incident Foreign-Key Upsert Safety:** Before inserting into `incident_notes` or updating `incidents.ack_at_utc`, `TelemetryService` MUST run `upsert_incident(...)` (`ON CONFLICT(incident_key) DO NOTHING`) so acknowledging/noting an inferred outage never fails with a SQLite foreign-key error.
2. **Live Tail Overlay + SSE Heartbeat:** `/api/telemetry/window` overlays the live in-progress sample from `RecorderManager` IPC `health` onto the trailing bucket (`cur = N-1`) so `"Live"` values are `< 5 s` fresh instead of waiting up to 5 minutes. Every SSE `heartbeat` / `camera_state` / `storage_alert` and `HEALTH_POLL` response calls `window.nvrHeartbeat()`.
3. **Honest `loss_pct` & Host Metrics Fallbacks:** Because KP2P WebSocket and RTSP-over-TCP do not expose UDP RTP loss, `loss_pct` is defined as `min(100.0, (dropped_frames / max(1, total_frames)) * 100.0)` (`100.0` while offline). Missing host sysfs sensors (e.g., `/sys/class/thermal/...` in containers) return `null` (`"—"` in UI), never synthetic numbers.
4. **Zero Extra Flash Wear:** Measure `disk_write_p95_ms` from actual segment writes / existing `UsbStorageGuard` write probes rather than adding high-frequency synthetic disk writes.
5. **UI Contract Test Migration:** When Phase T3 replaces the old View 3 markup, update the legacy View 3 markers in `tests/ui/test_phase3_batch3b_ui.py` (`"USB Usage Breakdown (14 Days)"`, `"Daily Recording Volume (14-Day Bars)"`) alongside adding `tests/ui/test_telemetry_redesign_ui.py`.

---

## 4. Checkable Phased Execution Plan & Exit Gates

### Phase T1 — Vendor ECharts, Constants & SQLite v7 Telemetry Schema
- [x] Download and verify pinned `app/static/js/vendor/echarts.min.js` (`v5.5.1`) — zero runtime CDN.
- [x] Add `AppConstants.TELEMETRY_*` threshold & ring-buffer constants in [app/config.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/config.py) and bump `DB_LATEST_SCHEMA_VERSION = 7`.
- [x] Add `_V7_MIGRATION_SQL` (`telemetry_samples`, `incidents`, `incident_notes`) in [app/db/database.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/database.py) with pre-migration WAL backup guard.
- [x] Implement pure domain `app/domain/telemetry.py` + `TelemetryRepository` protocol + `SqliteTelemetryRepository` (`app/db/telemetry_repo.py`) + `summarize_daily_volume_by_camera()` (`app/db/recording_repo.py`) + unit tests (`tests/unit/test_telemetry_domain.py`, `tests/unit/test_telemetry_repo.py`).

### Phase T2 — Telemetry Sampler, Service & REST Endpoints
- [x] Implement `TelemetrySampler` & `LinuxHostMetricsReader` (`app/services/telemetry_sampler.py`) wired into `RecorderManager` & `app/bootstrap.py` (5-min ring buffer + 7-day pruning + real `/proc` CPU/mem/thermal readouts).
- [x] Implement `TelemetryService` (`app/services/telemetry_service.py`), frozen DTOs (`app/schemas/telemetry.py`), and register `/api/telemetry/window`, `/api/telemetry/incidents/{key}/ack`, `/api/telemetry/incidents/{key}/notes`, `/api/telemetry/export` in `app/web/routers/telemetry.py` + `app/web/app_factory.py`.
- [x] Add `window.nvrHeartbeat()` update hook on SSE messages and `/api/telemetry/window` polls (`STALE_S = 15` stale alert trigger — wired in Phase T3 UI).
- [x] Write unit & integration/RBAC tests (`tests/unit/test_telemetry_sampler.py`, `tests/integration/test_telemetry_api.py`).

### Phase T3 — 1:1 Frontend CSS, ECharts Modules & View 3 Markup
- [x] Author 1:1 semantic styles from `nvr-forge-telemetry_v3.html` in [frontend/input.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/frontend/input.css) mapped to NVR-Forge `--rgb-*` theme & 6-accent tokens (all `10px` prototype fonts normalized to `11px`, `overflow-x: clip`, coarse-pointer `>=40px/44px` touch targets) and compile [app/static/css/app.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/css/app.css).
- [x] Split View 3 JS cleanly (`1 file = 1 responsibility`):
  - `app/static/js/telemetry_charts.js`: ECharts bitrate (`p10–p90`, offline red `markArea`), 6 mini sparklines with dashed `THR` lines, and 14-day stacked volume bars with camera toggle pills.
  - `app/static/js/telemetry_ctrl.js`: Timeline scrubber (`rAF` cursor sync, drag-to-zoom `.sel`, `←`/`→` 5-min step), Inspector card builder, Incident accordion + 4-stage ladder + step timeline, and diagnostic JSON bundle export.
- [x] Replace View 3 section in [app/static/index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html) matching `nvr-forge-telemetry_v3.html` 1:1, wire into [app/static/js/app.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/app.js) + `openRecordingsAt(cameraId, epochMs)` View 2 deep-links, and keep Admin Audit Log tab accessible.

### Phase T4 — Exhaustive Verification & Exit Gate
- [x] Add UI contract tests (`tests/ui/test_telemetry_redesign_ui.py`) asserting zero CDN links, zero sub-11px (`text-[10px]` / `font-size: 10px`), zero emojis, zero `100vh`, vendored `echarts.min.js` load order, compiled CSS parity, and View 2 deep-link wiring.
- [ ] Run full automated suite on `lab`: `ruff check .`, `mypy --strict app tests`, `docker compose --profile test run --rm nvr-test`, and `pytest -s tests/integration` (`>= 95%` / target `99.9%+` branch coverage).
- [ ] Live visual & interactive sign-off on `lab` (`50ft Road` & `30ft Road1`) across Dark/Light themes, desktop (`1280px+`), tablet (`<=1000px`), and phone (`<=700px`): synchronized cursor, drag-to-zoom, 7 alert rules, incident ack/notes persistence, JSON export, and View 2 footage jump.
