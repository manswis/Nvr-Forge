# NVR Forge (`NVR-Forge`) — Phase-by-Phase Engineering Execution Playbook

> **Audience:** Engineering Leads & Implementation Teams executing one phase sequentially.  
> **GitHub Description:** Self-hosted Docker NVR for TrueCloud, EseeCloud & KP2P cameras. Live WebRTC view, customizable rolling MP4 recording & retention, and zero re-encoding.  
> **Companion Docs:** [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) · [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md) · [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md)  
> **Execution Rule:** No phase starts until the previous phase's **Exit Gate** passes 100% of its automated tests and runtime verification checks. All code must follow **Single Responsibility**, **Zero Magic Numbers** (`AppConstants` / `constants.js`), and **No Hardcoded Secrets**.

---

## Phase Overview & Sequential Gates

| Phase | Name | Primary Teams | Hard Exit Gate |
| :--- | :--- | :--- | :--- |
| **Phase 0a** | Offline Protocol & APK Extraction | Protocol | **DONE** — Wire offsets, `clientV2` `sign=`, `0x0a` AES, `0x1e`, offline `-1003`, & `list_v3` verified. |
| **Phase 0b** | Live Walking-Skeleton Spike & Foundation | Protocol, Media, QA | **LIVE-VERIFIED** (KP2P SD/HD + keepalive + Stage 1 TLS + SRT→`fMP4` + TrueCloud `list_v3` + Vault/DB @ 99.96% cov); 72h soak pending. |
| **Phase 1** | Core Recorder Daemon, MediaMTX & Storage Safety | Protocol, Media, Storage, QA | **IN PROGRESS** — `usb_guard`, `recording_indexer`, `retention_reaper`, `stream_worker`, `process_supervisor`, `webhook_notifier` + chaos tests next. |
| **Phase 2** | Hardened Backend (`nvr-web`), Auth & Export API | Backend, Security, QA | FastAPI RBAC (`Argon2id`), `NVR_MASTER_KEY` vault, MediaMTX auth proxy, VOD/concat/ZIP, `IPCam` RPC + audit green. |
| **Phase 3** | MKV-Forge-Matched UI (`nvr-web`) | Frontend/UI-UX, QA | Responsive SPA (`1440px` & `390px`, Dark/Light, 6 accents, 85–125% scale) wired end-to-end with live WebRTC/HLS & settings. |
| **Phase 4** | Container Hardening, CI & Production Soak | DevOps, Security, QA | Non-root `read_only` container, pinned checksums, log rotation, GitHub Actions CI, 72h multi-cam production sign-off. |

---

## Phase 0b: Live Walking-Skeleton Spike & ADR-1 Decision Gate

### 1. Phase Objective
Prove against **real live Camera 1** (`JAS5D86233744713`) and **Camera 2** (`JAS5D86116915405`) that a standalone Python client (outside the Android app) can locate relays, authenticate, survive `timeout=60`, mux H.265 + AAC cleanly, cut valid 3-minute `fMP4` clips in MediaMTX, and handle offline/slot-busy states—**before** building any database, FastAPI routes, or UI.

### 2. Team Assignments & Deliverables

#### A. Protocol Engineering Team (`spike/kp2p_spike.py`)
1. **Relay & Socket Topology Probe:**
   - Implement `ngw_sign()` (`9an-ngw$app&*{ts}`) and query `http://ngw-cli-4.dvr163.com/address/clientV2`.
   - Test **Socket Option 1 (Shared Media Socket):** Connect `ws://<ipv4>:19999/index.html?key=<amconv>&version=2&timeout=60&TEST=true` (`clientid: <amconv>`), run `0x2d` probe → `0x24`/`0x14`/`0x2b(0x0a)`/`0x11`/`0x13(0x1e)`, and test whether `CMD_SETUP` (`0x50`) JSON queries succeed on the same `amconv` socket without opening a 2nd slot (matching what `trueview_login_live_stream.pcapng` showed for `TimeSync`).
   - Test **Socket Option 2 (Split Control `apconv` + Media `amconv` + Single-Slot Fallback):** Probe whether opening a separate `apconv` control socket returns `result=-40` while `amconv` is actively streaming; if it rejects the second connection, lock single-socket `amconv` multiplexing for `0x50` RPC as the canonical fallback.
2. **Keepalive & Slot Contention Test:**
   - Send `cmd=0x11` (`96 B` ID) every `10s` (`PING_INTERVAL_SEC = 10`), verify `cmd=0x12` replies, and hold the stream open past `60s` (`timeout=60`).
   - Open the TrueCloud mobile app while the spike is streaming: log exact response code (`-40` vs disconnect vs eviction) to define slot-sharing policy.
   - Test **1 intentionally wrong password**: log exact `AUTH_RSP` result code and verify the script halts retries immediately (zero retry-storm).
3. **TLS `sslport: 19001` Test (SNI Hostname):**
   - Attempt `wss://<dash-ip>.kp2p.dvr163.com:19001/index.html?key=<amconv>&version=2&timeout=60&TEST=true` (using the `.kp2p.dvr163.com` hostname so TLS SNI and certificate verification apply rather than connecting to a bare IP); record whether the relay accepts TLS or rejects/drops. (Resolves ADR-7.)
4. **Offline Camera Test (Cam 2 when offline):**
   - Confirm `cmd=0x2d` returns `cmd=0x10 ecode=-1003` + `cmd=0x16 ecode=-381` cleanly and backs off without hanging.
5. **Events & SD Playback Probe:**
   - Query `IPCam.TfcardManager` and listen for any async alarm/event packets (`0x50`/`0x96` or `0x2b`), and check if `remote_playback` commands exist on `P2PK`.

#### B. Media Engineering Team (`spike/mux_benchmark.py` + `spike/mediamtx_spike.yml`)
1. **Muxer Shootout (PyAV vs. Pure-Python MPEG-TS):**
   - Implement a prototype muxer reading `MARF + 64` (Annex-B `H265` + ADTS `AAC1`) using `MARF + 16` (`pts_ms * 90` → `90 kHz` 33-bit wrapped PTS).
   - Compare:
     - **Path M1:** Python MPEG-TS → `ffmpeg -f mpegts -i pipe:0 -c copy -f rtsp ...` → MediaMTX
     - **Path M2:** Python MPEG-TS → MediaMTX direct UDP MPEG-TS listener (`udp://127.0.0.1:9001`, if supported by pinned MediaMTX)
     - **Path M3:** PyAV (`av.open(..., format="mpegts"|"rtsp")`) in-process muxing
   - Measure CPU %, memory RSS, A/V sync drift across 10+ minutes, and `ffprobe` packet errors.
2. **Browser HEVC WebRTC Matrix Test:**
   - Configure MediaMTX `recordFormat: fmp4`, `recordSegmentDuration: 3m`, `recordDeleteAfter: 0s`, and `runOnRecordSegmentComplete`.
   - Test live playback across: **Safari (macOS/iOS)**, **Chrome (macOS/Windows/Linux)**, and **Firefox** for WebRTC HEVC vs. `cam_live` (Opus audio / H.264 compat). Document the exact browser matrix.

#### C. QA & Verification
- **10-Minute Check:** Verify at least 3 consecutive `fMP4` segments (`00:03:00` each), run `ffprobe -v error -show_streams -show_format` on each, verify zero DTS/PTS monotonicity errors, zero corrupt frames, and clean playback in VLC/Safari.
- **72-Hour Soak Check:** Run unattended for 72 hours logging RSS memory, FD count, dropped frames, reconnect counts, and segment timestamps.

### 3. Phase 0b Exit Gate & ADR-1 Decision
- [x] Live two-stage KP2P relay (SD `800×448` + HD `2304×1296` + `0x11`/`0x12` 75s keepalive + Stage 1 `wss://:19001` + shared `amconv` `0x50` `CapabilitySet` + `-1003` offline + `-20` auth fail) verified.
- [x] Zero-transcode MPEG-TS → FFmpeg `-c copy -f mpegts` → MediaMTX loopback SRT (`127.0.0.1:8890`) → `ffprobe`-clean `fMP4` segments verified.
- [x] TrueCloud `login_v2` → `list_v3` auto-discovery verified live against both cameras (`6233744713` password SHA-256 `137a657e` matched pcap).
- [x] All verified protocol/media details recorded in **Appendix B** and [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md).
- [ ] `72h` unattended soak + browser HEVC WebRTC matrix completed.

---

## Phase 1: Core Recorder Daemon (`nvr-recorder`), MediaMTX & Storage Safety

### 1. Phase Objective
Build the production, headless, fault-tolerant recording engine (**no web UI required yet**) where `process_supervisor.py` supervises `mediamtx` and `nvr-recorder` inside the container, writes control-plane state to `/app/data/nvr.db`, writes `fMP4` clips to `/storage` (`ext4` USB), survives USB disconnects/remounts, enforces retention, and fires webhooks on failure.

### 2. Team Assignments & Deliverables

#### A. Storage & Database Team (`app/db/` & `app/services/`)
1. **`app/config.py` (`AppConstants`):**
   - Centralize every constant: `DEFAULT_SEGMENT_SEC = 180`, `DEFAULT_RETENTION_DAYS = 7`, `MAX_LOCKED_QUOTA_PCT = 25`, `MIN_FREE_DISK_GB = 10`, `MAX_FRAME_BYTES = 4 * 1024 * 1024`, `MAX_QUEUE_FRAMES = 90`, `STALL_TIMEOUT_SEC = 8`, `BACKOFF_STEPS_SEC = (8, 15, 30, 60)`, `KEEPALIVE_INTERVAL_SEC = 10`, `PTS_DRIFT_WARN_MS = 5000`, `DATA_DIR = "/app/data"`, `STORAGE_DIR = "/storage"`.
2. **SQLite WAL Schema on Internal Disk (`/app/data/nvr.db` — `app/db/database.py` & `repositories.py`):**
   - `schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)`
   - `cameras (id TEXT PK, name TEXT, device_id TEXT, channel INTEGER DEFAULT 0, username TEXT, password_enc TEXT, relay_mode TEXT, default_stream INTEGER DEFAULT 1, record_audio INTEGER DEFAULT 1, auto_revert_min INTEGER DEFAULT 15, monthly_cap_gb REAL, retention_days_override INTEGER, segment_sec_override INTEGER, timezone TEXT, enabled INTEGER DEFAULT 1, capabilities_json TEXT, last_seen_at TEXT, paused_until_utc TEXT, last_error_code TEXT, last_snapshot_path TEXT, UNIQUE(device_id, channel))`
   - `recordings (id TEXT PK, camera_id TEXT, start_utc TEXT, end_utc TEXT, duration_sec REAL, size_bytes INTEGER, stream_type INTEGER, codec TEXT, width INTEGER, height INTEGER, has_audio INTEGER DEFAULT 1, file_path TEXT UNIQUE, is_locked INTEGER DEFAULT 0, status TEXT)`
   - `events (id INTEGER PK AUTOINCREMENT, ts_utc TEXT, camera_id TEXT, event_type TEXT, detail TEXT)` — logs `online`, `offline_ecode`, `slot_busy`, `paused_for_app`, `auth_failed`, `usb_offline`, `pts_drift`, `stall_2x_segment`.
   - `audit_log (id INTEGER PK AUTOINCREMENT, ts_utc TEXT, actor TEXT, action TEXT, target TEXT, detail TEXT)`
   - `bandwidth_daily (day_utc TEXT, camera_id TEXT, bytes_rx INTEGER, clips_written INTEGER, PRIMARY KEY(day_utc, camera_id))`
   - `settings (key TEXT PK, value_json TEXT, updated_at TEXT)` — secret-bearing keys (`webhook.config`, `healthchecks.url`) store `vault.py` `AES-256-GCM` ciphertext, never plaintext JSON.
   - `users (id TEXT PK, username TEXT UNIQUE, password_hash TEXT, role TEXT, created_at TEXT)`
   - `api_keys (id TEXT PK, user_id TEXT, name TEXT, key_prefix TEXT, key_hash TEXT, role TEXT, created_at TEXT, last_used_at TEXT, revoked_at TEXT)`
   - **Pre-Migration Backup Guard:** Before applying pending `schema_migrations`, checkpoint WAL and copy `/app/data/nvr.db` to `/app/data/nvr.db.pre_migration.bak` automatically.
3. **`app/services/usb_guard.py`:**
   - Startup check: verify `/storage` exists, `stat -f` / `/proc/mounts` confirms POSIX filesystem (`ext4`/`xfs`/`btrfs`/`apfs`, **rejects `exfat`/`ntFS`/`vfat`** for DB and warns/guards storage), `.nvr_usb_mounted` sentinel present, `st_dev != /`.
   - Runtime watchdog (every `15s`): checks sentinel + `/proc/mounts` `ro` flag (`errors=remount-ro`) + temp file write/unlink probe. On failure: pauses all feeders, logs `usb_offline` event, fires webhook, marks healthcheck unhealthy / exits `nvr-recorder` for clean Docker restart recovery.
4. **`app/services/recording_indexer.py` & `app/services/retention_reaper.py`:**
   - **Primary Indexing:** Internal endpoint/IPC triggered by MediaMTX `runOnRecordSegmentComplete`, probing duration/codec/resolution/`has_audio` via `ffprobe` and inserting into `recordings` (all timestamps in **UTC**). Delete `0 B` or `< 1.0s` empty artifacts immediately; index interrupted mid-drop segments `>= 1.0s` as `status = "partial"` so trailing footage before an outage is preserved.
   - **Startup & Periodic Reconcile:** Scans `/storage/recordings` every `5 min` to adopt orphan `.mp4`s, flag/clean `0 B` / `< 1.0s` partials, and restore `is_locked = 1` from `.locked` sidecar files if DB was rebuilt.
   - **Retention Reaper (`60s` loop — sole deletion owner):**
     - Guards age-based expiry behind an NTP sanity check (`now_utc.year >= 2026`) so an unsynced RTC boot never deletes clips prematurely.
     - Deletes unlocked clips older than `retention_days` (per-camera override or global).
     - Enforces `max_storage_gb` / `min_free_disk_gb` (deletes oldest unlocked clips first).
     - Enforces `MAX_LOCKED_QUOTA_PCT` (`25%` default) — warns/blocks new locks or auto-unpins oldest locked clip per configured policy if locked footage threatens disk health.
     - Skips any clip currently guarded by a non-expired monotonic TTL lease file in `/run/nvr-forge/leases/{recording_id}.{uuid}.lease`; removes empty UTC date directories.

#### B. Protocol & Ingest Engineering Team (`app/services/kp2p/` & `app/services/mediamtx_manager.py`)
1. **`app/services/kp2p/protocol.py` (Hardened Parser):**
   - Implements `0xABBCCDDE`, `P2PK`, `0x2d`/`0x10`/`0x16`, `0x0a` AES-128-ECB, `0x1e`, `MARF + 64`, `MARF + 16` `pts_ms`.
   - Security bounds: reject any `frame_len > MAX_FRAME_BYTES` (`4 MiB`), cap reassembly buffer, validate `MARF`/`NARF` offsets, apply `15s` per-frame socket read timeout.
2. **`app/services/kp2p/mpegts_muxer.py` (or PyAV wrapper per Phase 0b winner):**
   - Full `PAT`/`PMT`/`PCR`/PES packetizer with 33-bit PTS wrap handling (`(pts_ms - base_ms) * 90 & 0x1FFFFFFFF`) and continuity counters (`0..15`).
3. **`app/services/kp2p/stream_worker.py` & `manager.py`:**
   - Bounded frame queue (`MAX_QUEUE_FRAMES = 90`): drops P-frames to next IDR on USB/pipe backpressure and increments `dropped_frames`.
   - Applies staggered multi-camera startup jitter (`0.5s – 2.5s` per camera) to avoid simultaneous DNS/relay/FFmpeg spikes on boot.
   - Uses `time.monotonic()` for all timers (`10s` keepalive, `8s` stall watchdog, backoff, `15m` HD auto-revert, `Pause 15m` countdowns) alongside persisted `cameras.paused_until_utc` so container restarts honor active app-yield pauses.
   - Handles `ecode=-1003` offline (zero FFmpeg spawned, exponential jitter `8→15→30→60s`), `result=-40` / `0 fps` placeholder, `AUTH_RSP != 0` immediate lockout (no retry storm), `SD ↔ HD` clean RTSP recycle on segment split, `15m` HD auto-revert, `Pause 15m (App)`, monthly 4G GB cap circuit breaker, and PTS-vs-wallclock drift check (`> 5s` logs `pts_drift`).
   - Exposes local Unix Domain Socket RPC (`/run/nvr-forge/recorder.sock`, `0600` in `/run` tmpfs) for control commands from `nvr-web`.
4. **`app/services/mediamtx_manager.py` (Done — 100% Coverage):**
   - Generates `/app/data/mediamtx.yml` from template (`pathDefaults`: `recordFormat: fmp4`, `recordDeleteAfter: 0s`, `runOnRecordSegmentComplete`; `rtspAddress: 127.0.0.1:8554`, `hlsAddress: 127.0.0.1:8888`, `webrtcAddress: 127.0.0.1:8889`, `srt: yes` + `srtAddress: 127.0.0.1:8890` for zero-transcode MPEG-TS ingest, `apiAddress: 127.0.0.1:9997`, `rtmp: no`, `authInternalUsers` with per-boot secret).
   - Auto-populates `webrtcAdditionalHosts` with detected primary LAN IPv4 + Tailscale CGNAT (`100.64.0.0/10`) interface IPs at startup plus user overrides from `settings`.
   - Configures `cam_<id>` (raw) and `cam_<id>_live` (`runOnDemand` Opus / H.264 compat).
   - Uses Control API `:9997` (`POST/PATCH/DELETE /v3/config/paths/...`) for hot camera updates without interrupting other cameras.

#### C. Supervision & Observability Team (`app/services/process_supervisor.py` & `webhook_notifier.py`)
1. **`process_supervisor.py`:** PID-1 supervisor managing `mediamtx`, `nvr-recorder`, and (in Phase 2+) `nvr-web`. Traps `SIGTERM` → stops KP2P publishers → waits up to `12s` for MediaMTX segment flush → kills any orphan `ffmpeg` processes → exits cleanly (`stop_grace_period: 15s`).
2. **`webhook_notifier.py`:** Async JSON dispatcher (supports `ntfy.sh`, Discord, Telegram, Home Assistant) with deduplication/cooldown (`15m`), alerting on: `camera_offline > 5m`, `no_segment_closed_2x` (silent writer stall), `usb_offline`, `remount_ro`, `4g_cap_reached`, and optional **dead-man ping** (`HEALTHCHECKS_URL` every `60s`).

#### D. QA & Simulation Team (`tests/`)
- **`tests/mocks/mock_kp2p_relay.py`:** In-process WebSocket server simulating `0x2d`/`0x10` (online & `-1003` offline), `0x0a` auth (valid & invalid), `0x1e` live H.265/AAC `MARF` chunks, `-40` busy slot, `0 fps` placeholder, and `0x50` `IPCam 2.1.0` JSON.
- **Unit & Fuzz Tests:**
  - `test_kp2p_protocol.py` + `test_parser_fuzz.py` (Hypothesis/random malformed headers, `frame_len = 0xFFFFFFFF`, truncated chunks).
  - `test_mpegts_muxer.py` (including 33-bit `8589934592` PTS rollover test at `26.5h` + `ffprobe` verification).
  - `test_usb_guard.py` (`exfat` rejection, `ro` mount simulation, sentinel removal).
  - `test_retention_reaper.py` (`is_locked` + `.locked` sidecar recovery, locked cap, quota eviction, empty dir prune).
  - `test_chaos_recorder.py` (kill MediaMTX mid-stream, drop network, simulate USB stall backpressure).

### 3. Phase 1 Exit Gate
- [ ] `pytest` unit + fuzz + mock-relay + chaos tests pass with >= 95% coverage on core recorder modules.
- [ ] Headless `nvr-recorder` + `mediamtx` records both Cam 1 (online) and Cam 2 (handles offline gracefully) into `/storage`, cuts valid 3-min `fMP4` segments, survives `SIGTERM` with zero corrupt active segments, and rotates expired clips.

---

## Phase 2: Hardened Backend (`nvr-web`), Auth, Export & `IPCam` RPC

### 0. Phase 1.5 Gate — OpenAPI & SSE Contract Freeze (Day 1)
Before writing Phase 3 UI code, freeze Pydantic v2 response DTOs (`CameraResponse`, `RecordingResponse`, `SystemHealthResponse`, `AuditEntryResponse`) and `/api/events/stream` SSE event schemas (`camera_state`, `recording_closed`, `storage_alert`, `job_progress`) so Backend and Frontend build against an exact, versioned contract.

### 1. Phase Objective
Expose the **authenticated FastAPI server (`nvr-web`)** on port `7799` as a separate supervised process from `nvr-recorder`, complete with Argon2id RBAC, `AES-256-GCM` credential storage, authenticated MediaMTX streaming proxy, VOD playback/concat/ZIP export, one-time TrueCloud camera importer, and capability-probed `IPCam 2.1.0` camera settings with audit logging.

### 2. Team Assignments & Deliverables

#### A. Security & Auth Team (`app/services/auth_service.py`, `vault.py`, `truecloud_auth.py`)
1. **`app/services/vault.py`:** `AES-256-GCM` encryption/decryption for camera passwords and webhook URLs using `NVR_MASTER_KEY` env / Docker secret (or auto-created `/app/data/.master.key` `0600`). API responses **always mask** secrets (`••••••••`).
2. **`app/services/auth_service.py`:**
   - Argon2id (`argon2-cffi`) password hashing; HTTP-only `SameSite=Lax` signed session cookies + Bearer API key support.
   - Roles: **`admin`** (full settings, add/delete cams, camera RPC writes, export, delete clips) and **`viewer`** (live view, playback, download only).
   - Default `auth_mode = "local"` enforced on non-loopback binds (`NVR_ALLOW_NO_AUTH=false` default; if user explicitly enables no-auth, warns loudly unless bound to `127.0.0.1` / Tailscale interface).
3. **`app/services/truecloud_auth.py` (Done & Live-Verified — One-Time Importer Only):**
   - Implements verified `openapi-dualstack.dvr163.com` flow: `GET /message/nonce?method=get` → `POST /user/user` (`login_v2`, `verify = md5(NONCE + USER + REQ + "Japass^2>.j")`) → `GET /device/device?method=list_v3&share=1` → `DeviceListManager` / `DeviceTool.calcDevicePassword` (6-char monopoly seed MD5 vs verbatim 10-char `getRandomPassword` values).
   - Used strictly inside `POST /api/cameras/import-truecloud`; **never persists the user's TrueCloud account password** or token after import.

#### B. API, Streaming & Export Team (`app/routers/` & `app/services/`)
1. **Routers:**
   - `health.py`: `GET /api/health` (returns USB mount state, MediaMTX status, recorder heartbeat, camera summary).
   - `auth.py`: Onboarding first-admin setup, login/logout, viewer user management, and `api_keys` Bearer token CRUD.
   - `cameras.py`: Camera CRUD, `start`/`stop`/`pause-app` (`15m`), `stream-switch` (`sd`/`hd`, `auto_revert_min`), `retry`, `snapshot` (writes cached `.jpg` under `/app/data/snapshots/` + serves instant download), `capabilities` probe, `IPCam 2.1.0` settings `GET`/`PATCH` (requires `admin`, confirms destructive ops `Format TF` / `Reboot` / `ResetDefault` / `NetworkMode`, logs every write to `audit_log`), and gated `raw-rpc` (`POST /api/cameras/{id}/raw-rpc` disabled unless `enable_raw_rpc=true`).
   - `streams.py`: Authenticated reverse proxy to `127.0.0.1:8889` (WebRTC WHEP) and `127.0.0.1:8888` (HLS) injecting MediaMTX internal auth headers. On `POST /stream/{cam_id}_live/whep`, rewrites MediaMTX's `Location: /cam_<id>_live/whep/<session-uuid>` header to `/stream/{cam_id}_live/whep/<session-uuid>` and proxies `PATCH` (trickle ICE) and `DELETE` (teardown) on `/stream/{cam_id}_live/whep/{session_id}`.
   - `recordings.py`:
     - `GET /api/recordings` (filter by `camera_id`, `date` in display TZ mapped to UTC, `start_utc`..`end_utc`, locked only) + timeline blocks & `events` gap markers.
     - `GET /api/recordings/{id}/stream` (HTTP `206` Range MP4 streaming; `?compat=h264` triggers single-flight transcode-and-cache to `/tmp/compat_cache/{id}.mp4` with LRU eviction so **seeking and Range work 100%**).
     - `POST /api/recordings/{id}/lock` & `DELETE /api/recordings/{id}` (updates SQLite + `.locked` sidecar; checks active download/concat refcount).
     - `GET /api/recordings/download-zip?ids=...` (async `zip_streamer.py`, zero temp bloat).
     - `GET /api/recordings/export-range?camera_id=...&start_utc=...&end_utc=...` (concatenates contiguous clips via `ffmpeg -f concat -c copy -movflags +frag_keyframe+empty_moov` into one seamless `.mp4`).
   - `settings.py` & `events.py`: Global/per-cam segment & retention config, timezone, webhooks + test button, `audit_log`, `events`, and SSE `/api/events/stream`.

#### C. QA & Security Testing (`tests/unit/` & `tests/integration/`)
- `test_auth_rbac.py`: Verify unauthenticated requests are blocked on `7799`, `viewer` is `403` on camera writes/delete/format, and MediaMTX `8554`/`8889`/`9997` reject unauthenticated LAN access.
- `test_recordings_api.py`: Verify HTTP `206` Range byte offsets, path-traversal rejection (`../`), compat cache concurrency lock, concatenated MP4 export (`ffprobe`), and streaming ZIP integrity.
- `test_netsdk_client.py`: Verify `CapabilitySet` gating, `res=-70` tolerance, `audit_log` entries, and destructive-op confirmation guards.

### 3. Phase 2 Exit Gate
- [ ] All backend unit + FastAPI integration tests pass (`pytest`).
- [ ] Restarting/killing `nvr-web` leaves `nvr-recorder` + `mediamtx` recording continuously with **0 dropped clips**.
- [ ] Security audit verifies zero unauthenticated camera controls and zero secrets returned in any JSON response.

---

## Phase 3: MKV-Forge-Matched Frontend UI (`nvr-web`)

### 1. Phase Objective
Build the responsive, single-page **MKV-Forge-inspired UI** (`Alpine.js` + statically compiled `Tailwind CSS v3.4.17`) wired cleanly to Phase 2 APIs, with **Home View = Live Streams + Settings access**, Recordings Timeline/Player/Export, Telemetry, and Sectioned Settings.

### 2. Team Assignments & Deliverables

#### A. Design System & Chrome (`frontend/input.css`, `tailwind.config.js`, `app/static/`)
- Port exact MKV-Forge CSS variables (`--rgb-canvas/surface/elevated/inset`, 3-level `--rgb-text-*`, `--color-border-*`, `--shadow-*`, `--radius-*`), Dark/Light/System modes, 6 WCAG-AA accents, `85%–125%` font scale, Zero-FOUC inline `<script>` in `<head>`, `tabular-nums`, and component primitives (`.ui-panel`, `.ui-list-group`, `.ui-btn-*`, `.ui-segmented`, `.ui-tag`, `.ui-status-*`, `.ui-input`, `.ui-select`, `.ui-sheet`, `.ui-nav-item`).
- Compile offline via `scripts/build_css.sh` (zero runtime CDN).
- **Navigation Shell:**
  - Desktop (`>= 768px`): `220px` fixed sidebar (**Live**, **Recordings**, **Telemetry**, docked active recording/disk widget, footer with version, user role badge, Sign-Out).
  - Mobile (`< 768px`): Sticky header (Brand + Settings gear + 3-dot quick actions) + fixed bottom tab bar (`44×44px` touch targets, `pb-safe`).

#### B. Views & Controllers (`app/static/js/`)
1. **Onboarding & Login Screen (`auth.js`):** First-run Argon2id Admin setup card + clean sign-in modal (matching MKV-Forge's uniform-height onboarding shell).
2. **Home View — Live Streams (`player.js`, `app.js`):**
   - Responsive grid (`Auto` | `1×1` | `2×2`), `+ Add Camera` button (opens `.ui-sheet` with **Manual Entry** tab and **1-Click Import from TrueCloud** tab), and **Settings** button.
   - `player.js`: Connects WebRTC WHEP to `/stream/{cam_id}_live/whep`, runs `RTCRtpReceiver.getCapabilities('video')` to warn on non-HEVC browsers and surface a 1-click **Enable H.264 Compat** toggle; falls back to fMP4/HLS gracefully.
   - Per-camera tile controls (`flex-wrap`, 125%-font-scale safe): `[ SD ] | [ HD ]` toggle (with `15m` auto-revert badge), `Record / Pause`, `Pause 15m (App)`, `Mute`, `Snapshot`, `Fullscreen`, `Retry Now` (when `offline`), and `⚙` Camera Settings Sheet.
3. **Recordings View (`recordings_ctrl.js`):**
   - Camera filter + Date picker (rendered in display timezone) + **24-hour visual timeline** showing recorded 3-min blocks + color-coded `events` gap markers.
   - Clip table/mobile list + inline MP4 player `.ui-sheet` (speed `1x/2x/4x`, `Prev/Next`, `Lock`, `Download`, auto H.264 compat fallback) + **Time-Range Continuous MP4 Export** modal + multi-select sticky bar (**Download ZIP**, **Lock/Unlock**, **Delete**).
4. **Telemetry & Sectioned Settings (`charts.js`, `settings_ctrl.js`):**
   - SVG donut/sparkline charts for USB usage by camera & 4G daily/monthly GB budget + live `events`/`audit_log` + log viewer.
   - Exact MKV-Forge 2-column Desktop Settings Sheet + Mobile iOS Accordions:
     - `GENERAL & DISPLAY` (Theme, 6 Accents, Font Scale, Timezone, Account/Viewer Users)
     - `CAMERAS & HARDWARE` (Fleet manager + `CapabilitySet`-driven `IPCam 2.1.0` controls: TF Card status/Format, Night Vision IR-Cut/LED, Audio Volumes & `record_audio`, Motion Detection, OSD Title, `NetworkMode`, confirmed `Reboot`/`Reset`, gated `▸ Advanced Raw JSON`)
     - `RECORDING & RETENTION` (Custom segment duration `30s–3600s`, retention days `1–365`, GB quota, locked-clip cap, min free disk floor)
     - `STORAGE & SYSTEM` (USB `ext4`/sentinel status, Webhooks + Dead-Man Ping + Test button, WebRTC hosts, Export/Import Config)

### 3. Phase 3 Exit Gate
- [ ] Visual & layout audit across Desktop (`1440px`) and Mobile (`390px`) in Dark & Light modes, all 6 accents, and `85%–125%` font scales (zero text overflow, zero `text-[10px]`, zero dropped Alpine bindings).
- [ ] End-to-end browser test: live view, `SD ↔ HD` switch, `Pause 15m (App)`, camera settings `TimeSync`/`ModeSetting` write, 3-min clip playback, time-range MP4 export, and ZIP download.

---

## Phase 4: Container Hardening, CI & Production Soak

### 1. Phase Objective
Package `NVR-Forge` as a hardened, reproducible, low-footprint production container for your Linux `x86_64` homelab and lock in automated CI quality gates.

### 2. Team Assignments & Deliverables

#### A. DevOps & Packaging Team (`Dockerfile`, `docker-compose.yml`, `entrypoint.sh`, `.github/workflows/`)
1. **Hardened `Dockerfile`:**
   - Stage 1 (`debian:trixie-slim`): Download & SHA256-verify Tailwind CLI `v3.4.17`; compile `frontend/input.css` → `app/static/css/app.css --minify`.
   - Stage 2 (`python:3.13-slim-trixie`): Install `ffmpeg`, `gosu`, `tzdata`, download & **SHA256-verify** pinned `mediamtx` release tarball (`linux_amd64`, plus `linux_arm64` multi-arch support).
   - Non-root execution via `PUID`/`PGID` + `gosu`; `HEALTHCHECK` verifying both `nvr-web` (`/api/health`) and `nvr-recorder` heartbeat freshness.
2. **Hardened `docker-compose.yml`:**
   - `network_mode: host` (with documented bridged alternative + `webrtcAdditionalHosts`).
   - `stop_grace_period: 15s`.
   - `read_only: true` root filesystem + `tmpfs: [/tmp:size=512M, /run:size=32M]` + bind mounts `/var/lib/nvr-forge/data:/app/data` (internal SSD) and `/mnt/nvr_usb/nvr_data/recordings:/storage` (`ext4` USB 3.0).
   - `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, memory/CPU limits (`mem_limit: 1536m`, `cpus: 2.0`), and `logging: driver: json-file, options: {max-size: "10m", max-file: "3"}`.
3. **Host Prep Script (`scripts/setup_usb_host.sh`):** Prints/applies safe `ext4` UUID `/etc/fstab` (`nofail`), `.nvr_usb_mounted` sentinel, and `udev` rule disabling USB autosuspend.
4. **GitHub Actions CI (`.github/workflows/ci.yml`):** Runs `ruff` / linting, Tailwind CSS build parity check, full `pytest` suite (unit + fuzz + mock relay + API integration), and Docker image build + container smoke test.

#### B. QA Production Sign-Off
- Run a **72-hour multi-camera soak** on the target Linux `x86_64` host with real USB drive pull/replug test, `SIGTERM` restart test, `nvr-web` kill test, and 4G data-budget verification.
- Execute a **Container Upgrade & DB Migration Drill**: upgrade a populated `v1` `/app/data/nvr.db` + `/storage` container to a `v2` schema build, confirming `.pre_migration.bak` creation, seamless migration, and zero lost locks or recordings.

### 3. Phase 4 Exit Gate (Production Release Ready)
- [ ] CI pipeline green on all unit, fuzz, integration, and Docker build checks.
- [ ] 72-hour production soak passes with zero recording gaps outside logged camera-offline intervals, verified `is_locked` survival across DB rebuild, and working webhook alerts.

---

## Appendix A: Architecture Decision Record (ADRs 1–7) & 4G Data Budget

| ADR | Locked Decision | Rationale |
| :--- | :--- | :--- |
| **ADR-1** | **Build vs. Integrate Gate:** Prove standalone KP2P → RTSP/MPEG-TS bridge for 72h (Phase 0b) before locking Path A (`NVR-Forge` full stack) vs. Path B (Bridge → Frigate) vs. Path C (Thin UI) | De-risks the only custom protocol piece first before investing in full UI layers. |
| **ADR-2** | **Process Isolation:** Split `mediamtx`, `nvr-recorder`, and `nvr-web` inside 1 container under PID-1 `process_supervisor.py` | Restarting/OOMing the FastAPI web UI never interrupts active 3-minute recordings. |
| **ADR-3** | **Control-Plane vs. Media Storage:** SQLite WAL (`/app/data/nvr.db`) on internal disk; `fMP4` recordings + `.locked` sidecars on `ext4` USB 3.0 (`/storage`) | SQLite writes at KB/s; keeping DB off USB ensures webhooks, UI, and alerts survive USB failure. |
| **ADR-4** | **Security & Auth:** Default Argon2id local auth ON (`admin`/`viewer`) or loopback/Tailscale-only bind; MediaMTX `127.0.0.1` + `authInternalUsers`; TrueCloud used **strictly** for one-time camera import | Prevents LAN exposure of `Format TF`, `Reboot`, `Reset`, `NetworkMode=Wifi`, and unauthenticated `:8889`/`:9997` ports. |
| **ADR-5** | **Media Pipeline:** Pure-Python MPEG-TS → FFmpeg `-c copy -f mpegts` → MediaMTX **loopback SRT (`127.0.0.1:8890`)**; two MediaMTX paths (`cam_<id>` raw `fmp4` + `cam_<id>_live` `runOnDemand`), `recordDeleteAfter: 0s`, Python `retention_reaper.py` sole deletion owner, cached `/tmp/compat_cache/` H.264 VOD | Avoids FFmpeg RTSP ADTS AAC header bug with zero transcoding; crash-safe `fMP4`; preserves `is_locked` clips; 0% idle CPU; seekable HTTP `Range` VOD in non-HEVC browsers. |
| **ADR-6** | **Time & Gaps:** UTC storage & filenames, per-camera UI display timezone, `events` gap log, `>5s` PTS-vs-wallclock drift alerts | Prevents timezone/DST bugs and explains every recording gap. |
| **ADR-7** | **Camera-Leg Threat Model:** Live-verified Stage 1 Dispatcher accepts `wss://:19001`, while redirected Stage 2 media relays (`:19999`) use plain `ws://` only + static `AES-128-ECB` + plaintext Annex-B video; Tailscale protects **NVR ↔ Viewer** only | Honest, live-verified security boundary. |

### 4G LTE Data & Storage Reference (24/7 Continuous, 2 Cameras)
- **Sub-Stream (`stream=1`, `800×448`, `~200 kbps` — Default):** `~5.4 MB / 3-min clip`, `480` clips/day/cam (**`960` files/day** total), `~36 GB / 7 days`, **`~78 GB/month` per cam (`~156 GB/month` for 2 cams)**.
- **Main Stream (`stream=0`, `2304×1296`, `~900 kbps`):** `~24.3 MB / 3-min clip`, `480` clips/day/cam (`960` files/day total), `~163 GB / 7 days`, **`~350 GB/month` per cam (`~700 GB/month` for 2 cams)**.

---

## Appendix B: Phase 0a Verified Wire & APK Protocol Reference

### 1. Relay Locator (`http://ngw-cli-4.dvr163.com/address/clientV2`)
- **Query:** `GET /address/clientV2?id=<10_digit_id>&ch_count=4&extconv=3&timestamp=<unix>&sign=<md5>&r=<rand_uint32>` (`User-Agent: KP2P`).
- **Verified `sign=` Formula (`libIOTLink.so` → `link_ngw_sign4app`, 6/6 capture match):**
  1. `q = f"CH_COUNT={ch_count}&EXTCONV={extconv}&ID={id_10}&R={r}&TIMESTAMP={ts}"`
  2. `sign1 = md5(q).hexdigest()`
  3. `offset = ts % 10`, `length = ((ts // 10) % 10) + 1`
  4. `sign = md5(sign1[offset : offset + length] + f"9an-ngw$app&*{ts}").hexdigest()`
- **Response:** Returns `ipv4`, `tcpport` (`19000`), `sslport` (`19001`), `sid`, `apconv`, `amconv` (always read `amconv` from JSON), `forcetcp` (`1`). *Note: still returns `200 OK` when the camera is offline.*

### 2. Two-Stage WebSocket Framing (Live-Verified)
- **Outer Header (`0xABBCCDDE`, 32 B):** `[0..4]=abbccdde`, `[4..8]=cmd` (LE), **`[8..12]=version` (`1` Big-Endian: `00 00 00 01`)**, `[12..16]=seq` (LE), `[16..20]=sid` (LE), `[20..24]=0`, `[24..28]=ecode` (`int32` LE), `[28..32]=payload_len` (LE).
- **Stage 1 Dispatcher (`apconv` on `:19000` `ws://` or `<dash-ip>.kp2p.dvr163.com:19001` `wss://`):**
  - Send `80 B` `cmd=0x2d` (`ecode=-1`, `payload_len=40` + `8 B` trailer `01 00 00 00 01 00 00 00`).
  - Online: `96 B` `cmd=0x10` (`ecode=0`) returns reversed-order `media_ipv4` at `payload[40:44]` and `media_port` (`19999` LE) at `payload[60:64]`. Close Stage 1 immediately.
  - Offline: `cmd=0x10 ecode=-1003` — close cleanly, do not open Stage 2 or spawn FFmpeg.
- **Stage 2 Media Relay (`amconv` on redirected `<media_ipv4>:19999` `ws://` only — NO `0x2d`, NO second `apconv` socket):**
  - `0x24`/`0x25` bind `sid` → `0x14`/`0x15` version (`"25.2"`) → `0x2b` (`P2PK 0x0a`/`0x0b`; wrong password returns `result=-20`) → `0x11`/`0x12` 96-byte ID registration (repeated every `10s` as keepalive past `timeout=60`) → `0x13` (`P2PK 0x1e`/`0x1f`) live stream.
- **Inner `P2PK` Header (24 B LE):** `[0..4]=0x4b503250 ("P2PK")`, `[4..8]=1`, `[8..12]=req_id`, `[12..16]=cmd`, `[16..20]=result (int32)`, `[20..24]=payload_len`.
  - **`0x0a` Auth (64 B):** `AES-128-ECB(user_32B_zero_padded) + AES-128-ECB(password_32B_zero_padded)` with fixed key **`~!JUAN*&Vision-=`** (NoPadding).
  - **`0x1e` Live Req (12 B):** 3 `uint32`s `(channel=0, stream=0 [Main HD 2304×1296] | 1 [Sub SD 800×448], action=2 [OPEN] | 1 [CLOSE])`. `result=-40` or `0 fps` `704×480` H.264 = busy slot.
  - **`0x50`/`0x51` `IPCam 2.1.0` JSON RPC (shared `amconv` socket):** `uint32 json_len` + UTF-8 JSON. **`"CapabilitySet"` is a top-level key** alongside `"IPCam": {"DeviceInfo": {}}` (strip `"Authorization"` from `0x51` responses before storing/logging). Unsupported nodes return `result=-70`; `Method="set"` returns `{"option":"success"}`.

### 3. `MARF` Media Frame Anatomy & Loopback SRT Ingest (`cmd=0x13`)
- Skip 36-byte `"NARF"` wrapper if present to reach `"MARF"` (`64 B` header; multi-chunk WebSocket messages assemble up to `frame_len`):
  - `MARF + 12` (`uint32`): `frame_len` (cap at `MAX_FRAME_BYTES = 4 MiB`)
  - **`MARF + 16` (`uint64`):** Unix epoch milliseconds `pts_ms` (`(pts_ms - base_ms) * 90` → `90 kHz` PTS)
  - `MARF + 24` (`uint32`): `frame_type` (`0=AAC1`, `1=IDR`, `2=P-frame`)
  - `MARF + 32` (`8 B`): codec (`H265`, `H264`, `AAC1`), `+40` fps/rate, `+44` w/bits, `+48` h/channels
  - **`MARF + 64`:** Elementary bitstream start (**Annex-B `00 00 00 01...` for H.265 or 7-byte ADTS `ff f9...` for `AAC1`**, *never* `+68`).
- **MediaMTX Ingest:** Pipe pure-Python MPEG-TS into `ffmpeg -fflags +genpts -f mpegts -i pipe:0 -c copy -f mpegts "srt://127.0.0.1:8890?streamid=publish:cam_<id>:<user>:<pass>&pkt_size=1316"`. Do **not** use `-f rtsp` (FFmpeg's `rtpenc_aac.c` rejects MPEG-TS ADTS AAC without global headers).

### 4. TrueCloud One-Time Camera Importer (`https://openapi-dualstack.dvr163.com:443` — Live-Verified)
- `app_bundle = real_bundle = "om9Adm4SojoVcz4Pdj0Ncz0T"`, `verifyMixStr = "Japass^2>.j"`.
- `GET /message/nonce?method=get` → `{ nonce, request_id }` *(NOT `/nonce`)* → `verify = md5(nonce.upper() + user.upper() + request_id.upper() + "Japass^2>.j").hexdigest()` *(lowercase hex, salt **last**, verified in `libencrypt.so` ARM64 disassembly)*.
- `POST /user/user?app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T` (`method=login_v2`, `user` = email or `+<country_code><phone>` e.g. `+919986027635`, `password=md5(pw).hexdigest()`, `real_bundle`, `phone_imei`, `phone_type`, `request_id`, `verify`) → `access_token`.
- `GET /device/device?access_token=<token>&no_status=&method=list_v3&share=1&app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T` *(integer `share=1` required)* → `DeviceInfo` list (`eseeid`, `serial_id`, `nickname`, `device_user`, `device_password`, `monopoly`).
- **Password derivation (`DeviceListManager` + `DeviceTool.calcDevicePassword`):**
  - If `monopoly == "1"` **and** `len(device_password) == 6` **and** `serial_id` does not start with `JAN`/`JAD`/`JAT`: compute `md5(normalized_eseeid + device_password + "JAE&.^F12").hexdigest()` (left-pad 9-digit numeric IDs with `"0"`, keep 10-digit / `zs`-prefixed IDs, slice non-standard IDs to `[:10]`).
  - Otherwise (including 10-char `DeviceTool.getRandomPassword` passwords with `monopoly == "1"`): use `device_password` verbatim. *(Note: `tokens.dvr163.com` is Aliyun log STS only.)*
