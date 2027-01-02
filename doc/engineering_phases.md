# NVR Forge (`NVR-Forge`) — Phase-by-Phase Engineering Execution Playbook

> **Audience:** Engineering Leads & Implementation Teams executing one phase sequentially.  
> **GitHub Description:** Self-hosted Docker NVR for TrueCloud, EseeCloud & KP2P cameras. Live WebRTC view, customizable rolling MP4 recording & retention, and zero re-encoding.  
> **Companion Docs:** [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) · [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md) · [recording_modes_and_schedule.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/recording_modes_and_schedule.md) · [recordings_view_redesign.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/recordings_view_redesign.md) · [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md)  
> **Execution Rule:** No phase starts until the previous phase's **Exit Gate** passes 100% of its automated tests and runtime verification checks. All code must follow **Single Responsibility**, **Zero Magic Numbers** (`AppConstants` / `constants.js`), and **No Hardcoded Secrets**.

---

## Phase Overview & Sequential Gates

| Phase | Name | Primary Teams | Hard Exit Gate |
| :--- | :--- | :--- | :--- |
| **Phase 0a** | Offline Protocol & APK Extraction | Protocol | **DONE** — Wire offsets, `clientV2` `sign=`, `0x0a` AES, `0x1e`, offline `-1003`, & `list_v3` verified. |
| **Phase 0b** | Live Walking-Skeleton Spike & Foundation | Protocol, Media, QA | **LIVE-VERIFIED** (KP2P SD/HD + keepalive + Stage 1 TLS + SRT→`fMP4` + TrueCloud `list_v3` + Vault/DB @ 99.96% cov); 72h soak pending. |
| **Phase 1** | Core Recorder Daemon, MediaMTX & Storage Safety | Protocol, Media, Storage, QA | **DONE & LIVE-VERIFIED** — All Phase 1 modules (`usb_guard`, `recording_indexer`, `retention_reaper`, `webhook_notifier`, `frame_queue`, `stream_worker`, `srt_publisher`, `recorder_ipc`, `recorder_manager`, `process_supervisor`, `bootstrap`, `segment_hook`, PID-1 entrypoints) verified @ 99.98% coverage (`ruff` + `mypy --strict` green) + live multi-cam & `SIGTERM` zero-corrupt-segment gate passed on `lab`. |
| **Phase 2** | Hardened Backend (`nvr-web`), Auth & Export API | Backend, Security, QA | **DONE & LIVE-VERIFIED** — Full `nvr-web` FastAPI backend (`auth_service`, `provider_service`, `camera_service`, `stream_proxy`, `vod_service`, `zip_streamer`, `netsdk_client`, `settings_service`, `event_bus`, frozen schemas, all routers) verified @ **99.99% coverage** (`159 passed`, `ruff` + `mypy --strict` across 122 files) + live VOD (`206` Range, streaming ZIP, FFmpeg `-c copy` concat) & `SIGKILL(nvr-web)` crash-isolation gate passed on `lab`. |
| **Phase 3** | MKV-Forge-Matched UI (`nvr-web`) | Frontend/UI-UX, QA | **IN PROGRESS (View 1 Live, View 2 Recordings R1+R2+R4, View 5 Settings & View 3 Telemetry T1+T2 Implemented)** — View 2 Recordings (R1/R2/R4) implemented; View 3 Telemetry Redesign Phase T1 (`echarts.min.js` vendored, `v7` schema, `app/domain/telemetry.py`, `SqliteTelemetryRepository`) and Phase T2 (`TelemetrySampler`, `LinuxHostMetricsReader`, `TelemetryService`, `/api/telemetry/window`, `/incidents/{key}/ack|notes`, `/export`, `test_telemetry_sampler.py`, `test_telemetry_api.py`) implemented; Phase T3–T4 1:1 frontend UI next. |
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

#### A. Storage, Database & Multi-Provider Foundation (`app/db/`, `app/services/`) — **BATCH 1 DONE (100% Coverage)**
1. **`app/config.py` (`AppConstants`) — Done (`100%`):**
   - Centralize every constant: `DEFAULT_SEGMENT_SEC = 300` (`5m`, customizable `30s–3600s` globally & per camera), `DEFAULT_RETENTION_DAYS = 7`, `MAX_LOCKED_QUOTA_PCT = 25`, `MIN_FREE_DISK_GB = 10`, `MAX_FRAME_BYTES = 4 * 1024 * 1024`, `MAX_QUEUE_FRAMES = 90`, `STALL_TIMEOUT_SEC = 8`, `BACKOFF_STEPS_SEC = (8, 15, 30, 60)`, `KEEPALIVE_INTERVAL_SEC = 10`, `PTS_DRIFT_WARN_MS = 5000`, `DATA_DIR = "/app/data"`, `STORAGE_DIR = "/storage"`, plus USB/sidecar/lease/provider constants.
2. **SQLite WAL Schema `v2` on Internal Disk (`/app/data/nvr.db` — `app/db/{database,camera_repo,provider_repo,recording_repo,event_repo,settings_repo}.py`) — Done (`100%`):**
   - `schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)` — `v1` + `v2` applied with automatic `.pre_migration.bak` WAL checkpoint backup.
   - `provider_accounts (id TEXT PK, provider_type TEXT, display_name TEXT, account_label TEXT, credentials_enc TEXT, last_sync_at TEXT, enabled INTEGER DEFAULT 1, created_at TEXT)` — supports multiple cloud/local providers and accounts with opt-in `AES-256-GCM` credential storage.
   - `cameras (id TEXT PK, name TEXT, device_id TEXT, channel INTEGER DEFAULT 0, username TEXT, password_enc TEXT, relay_mode TEXT, default_stream INTEGER DEFAULT 1, record_audio INTEGER DEFAULT 1, auto_revert_min INTEGER DEFAULT 15, monthly_cap_gb REAL, retention_days_override INTEGER, segment_sec_override INTEGER, timezone TEXT, enabled INTEGER DEFAULT 1, capabilities_json TEXT, last_seen_at TEXT, paused_until_utc TEXT, last_error_code TEXT, last_snapshot_path TEXT, driver TEXT DEFAULT 'kp2p_cloud', provider_account_id TEXT REFERENCES provider_accounts(id) ON DELETE SET NULL, source_config_enc TEXT, network_scope TEXT DEFAULT 'wan_4g', UNIQUE(device_id, channel))`
   - `recordings`, `events`, `audit_log`, `bandwidth_daily`, `settings`, `users`, `api_keys`.
3. **Modular Provider Plugin Registry (`app/services/providers/{registry,truecloud_provider,rtsp_provider}.py`) — Done (`100%`):**
   - Open/Closed `CameraProviderPlugin` + `CameraProviderRegistry` shipping built-in `truecloud` (`kp2p_cloud`) and `local_rtsp` (`rtsp`) plugins with declarative UI `ProviderDescriptor` field schemas and strict RTSP URL validation/masking.
4. **`app/services/usb_guard.py` — Done (`100%`, Live-Verified):**
   - Startup & runtime watchdog: verifies `/storage` exists, `.nvr_usb_mounted` sentinel present, `st_dev != /`, `/proc/mounts` rejects non-POSIX filesystems (`exfat`/`vfat`/`msdos`/`ntfs`/`ntfs3`/`fuseblk`) and detects `ro` (`errors=remount-ro`), runs atomic `fsync`+unlink write probe, and emits deduplicated `usb_offline` events.
5. **`app/services/recording_indexer.py` — Done (`100%`, Live-Verified with Real `ffprobe`):**
   - Probes completed `.mp4` segments via `ffprobe` (with strict timeout and path-containment guard), deletes `0 B` / `< 1.0s` / corrupt artifacts, classifies complete vs. `partial` mid-outage segments, and reconciles orphan clips + `.locked` sidecars across DB rebuilds.
6. **`app/services/retention_reaper.py` — Done (`100%`, Live-Verified):**
   - Sole clip deletion owner: NTP clock sanity guard (`year >= 2026`), `ClipLeaseManager` monotonic TTL download leases (`/run/nvr-forge/leases/{id}.{token}.lease`), per-camera & global age expiry, `MAX_LOCKED_QUOTA_PCT` policies (`block_new_locks` / `unpin_oldest`), `max_storage_gb` & `min_free_disk_gb` pruning, `.locked` sidecar protection, and bottom-up empty UTC directory pruning.

#### B. Protocol, MediaMTX & Streaming Engine (`app/services/kp2p/` & `app/services/mediamtx_manager.py`)
1. **`app/services/kp2p/protocol.py` (Hardened Parser) — Done (`100%`):**
   - Implements `0xABBCCDDE`, `P2PK`, `0x2d`/`0x10`/`0x16`, `0x0a` AES-128-ECB, `0x1e`, `0x50`/`0x51`, `MARF + 64`, `MARF + 16` `pts_ms`, `MAX_FRAME_BYTES = 4 MiB`, and Hypothesis parser fuzzing.
2. **`app/services/kp2p/mpegts_muxer.py` — Done (`100%`):**
   - Pure-Python `PAT`/`PMT`/`PCR`/PES packetizer with 33-bit PTS wrap (`(pts_ms - base_ms) * 90 & 0x1FFFFFFFF`) and continuity counters (`0..15`).
3. **`app/services/mediamtx_manager.py` — Done (`100%`, Live-Verified):**
   - Generates locked-down `/app/data/mediamtx.yml` (`127.0.0.1` + per-boot `authInternalUsers`, `fmp4`, customizable `300s` default / `10s–3600s` per-camera `recordSegmentDuration`, `recordDeleteAfter: 0s`, loopback SRT `:8890` publisher ingest for KP2P, native `source: rtsp://...` / `rtspTransport: tcp` direct pull for local RTSP/ONVIF, `cam_<id>_live` `runOnDemand`, and auto-detected LAN/Tailscale `webrtcAdditionalHosts`) + Control API `:9997` client.
4. **`app/services/kp2p/{frame_queue,stream_worker,srt_publisher}.py`, `app/services/recorder_ipc.py`, `app/services/recorder_manager.py` & `app/segment_hook.py` — Done (`100%` Verified):**
   - `frame_queue.py` (`100%` verified): Bounded IDR-drop frame queue (`MAX_QUEUE_FRAMES = 90`).
   - `stream_worker.py` (`100%` verified): Staggered startup jitter (`0.5s – 2.5s`), monotonic timers (`10s` keepalive, `8s` stall, `8→15→30→60s` backoff, `15m` HD auto-revert & monthly 4G GB cap on `wan_4g` cameras only, persisted `Pause 15m (App)`), `AUTH_LOCKED` no-retry guard, `> 5s` PTS drift alert, live transport byte telemetry, and RTSP pull-path health evaluation.
   - `srt_publisher.py` (`100%` verified): Production zero-transcode FFmpeg loopback SRT publisher sink (`TsPacketSink`, `DEVNULL` stderr deadlock guard) + PID-1 scoped `/proc` orphan `ffmpeg` reaper.
   - `recorder_ipc.py` (`100%` verified): `0o600` Unix Domain Socket JSON-RPC control server (`64 KiB` cap).
   - `segment_hook.py` (`100%` verified): Shell-safe MediaMTX `runOnRecordSegmentComplete` hook reading `MTX_PATH`/`MTX_SEGMENT_PATH` from env and forwarding `index_segment` over the `0600` UDS.
   - `recorder_manager.py` + `app/bootstrap.py` + `app/{recorder_main,supervisor_main}.py` (`100%` verified + live-verified): Multi-driver DB sync, `PATCH`-first MediaMTX API sync, `record: no` on `_live` compat paths, storage watchdog, maintenance/retention loop, UDS handlers, and runnable headless PID-1 entrypoints.

#### C. Supervision & Observability (`app/services/process_supervisor.py` & `webhook_notifier.py`) — **DONE (`100%` Verified)**
1. **`app/services/webhook_notifier.py` — Done (`100%`):** Open/Closed async webhook formatters (`ntfy.sh`, Discord, Telegram, Home Assistant, generic JSON) with per-event `15m` monotonic cooldown and Healthchecks dead-man ping.
2. **`app/services/process_supervisor.py` — Done (`100%`, Live-Verified):** PID-1 supervisor launching children in ascending `drain_order`, applying monotonic crash-restart backoff, trapping `SIGTERM` to drain publishers strictly before MediaMTX, escalating to `SIGKILL` on hang, and reaping orphan `ffmpeg` processes.

#### D. QA & Simulation Team (`tests/`) — **DONE (`99.98%` Branch Coverage)**
- **Verified (`ruff` + `mypy --strict` green):** `tests/mocks/mock_kp2p_relay.py`, `test_protocol.py`, `test_parser_fuzz.py`, `test_mpegts_muxer.py`, `test_ws_client.py`, `test_mediamtx_manager.py`, `test_truecloud_auth.py`, `test_providers.py`, `test_vault.py`, `test_db_repositories.py`, `test_usb_guard.py`, `test_recording_indexer.py`, `test_retention_reaper.py`, `test_webhook_notifier.py`, `test_stream_worker.py`, `test_recorder_ipc.py`, `test_process_supervisor.py`, `test_srt_publisher.py`, `test_recorder_manager.py`, `test_bootstrap.py`, `test_segment_hook.py`, `test_foundation_pipeline.py`, `test_storage_lifecycle.py`, `test_chaos_recorder.py`.

### 3. Phase 1 Exit Gate
- [x] Batch 1 (Storage, Vault, SQLite `v2`, Multi-Provider Registry, USB Guard, Recording Indexer, Retention Reaper) passes at `100%` coverage + live verification.
- [x] Batch 2 core modules (`webhook_notifier.py`, `frame_queue.py`, `stream_worker.py`, `recorder_ipc.py`, `process_supervisor.py`, `test_chaos_recorder.py`) pass at `99.98%` total coverage.
- [x] Final Phase 1 wiring (`srt_publisher.py`, `recorder_manager.py`, `bootstrap.py`, `segment_hook.py`, `recorder_main.py`, `supervisor_main.py`) verified via `nvr-test` on `lab` (`142+` tests, `99.98%` branch coverage, `ruff` + `mypy --strict` green).
- [x] Live headless `supervisor_main` (`mediamtx` + `nvr-recorder`) records real Cam 1 (**50ft Road**) & handles Cam 2 (**30ft Road** offline backoff) into `/storage`, cuts `ffprobe`-clean `fMP4` segments (`hevc` `800×448` + `aac`), and survives `SIGTERM` (`rc=0`) with zero corrupt active segments.

---

## Phase 2: Hardened Backend (`nvr-web`), Auth, Export & `IPCam` RPC

### 0. Phase 1.5 Gate — OpenAPI & SSE Contract Freeze — **DONE (`100%` Coverage)**
Frozen Pydantic v2 request/response DTOs (`AuthStatusResponse`, `UserResponse`, `ApiKeyResponse`, `ProviderDescriptorResponse`, `ProviderAccountResponse`, `CameraResponse`, `RecordingResponse`, `SystemHealthResponse`, `AuditEntryResponse`, `GlobalSettingsResponse`, `EventEntryResponse`) and `/api/events/stream` SSE event envelope (`SseEventEnvelope`) verified in `app/schemas/{auth,providers,cameras,settings,system}.py` so Phase 3 UI builds against an exact, versioned contract.

### 1. Phase Objective
Expose the **authenticated FastAPI server (`nvr-web`)** on port `7799` as a separate supervised process from `nvr-recorder`, complete with Argon2id RBAC, `AES-256-GCM` credential storage, authenticated MediaMTX streaming proxy, VOD playback/concat/ZIP export, one-time TrueCloud camera importer, and capability-probed `IPCam 2.1.0` camera settings with audit logging.

### 2. Team Assignments & Deliverables

#### A. Security & Auth Team (`app/services/auth_service.py`, `vault.py`, `truecloud_auth.py`)
1. **`app/services/vault.py` (Done — `100%` Coverage):** `AES-256-GCM` encryption/decryption for camera passwords and webhook URLs using `NVR_MASTER_KEY` env / Docker secret (or auto-created `/app/data/.master.key` `0600`). API responses **always mask** secrets (`••••••••`).
2. **`app/db/auth_repo.py` & `app/services/auth_service.py` (Done — `100%` Coverage, Live-Verified):**
   - Argon2id (`argon2-cffi`) password hashing; HKDF-HMAC-SHA256 signed HTTP-only `SameSite=Lax` session cookies (auto-`Secure` behind HTTPS/`X-Forwarded-Proto`) + SHA-256-hashed `nvr_` Bearer API keys with revocation & ownership enforcement.
   - Roles: **`admin`** (full settings, add/delete cams, provider import/resync, user/key admin) and **`viewer`** (live view, playback, read-only cameras/catalog, own viewer API keys).
   - Default `auth_mode = "local"` enforced on non-loopback binds (`NVR_ALLOW_NO_AUTH=false` default; emits loud security warning if enabled on non-loopback interfaces).
3. **`app/services/truecloud_auth.py` & `app/services/provider_service.py` (Done — `100%` Coverage, Live-Verified):**
   - Verified `openapi-dualstack.dvr163.com` `login_v2` → `list_v3` discovery wrapped in modular `ProviderService` supporting both `truecloud` and `local_rtsp`.
   - Never persists cloud account credentials by default (`save_credentials=False`); supports explicit opt-in `AES-256-GCM` vaulting for 1-click re-sync.

#### B. API, Streaming & Export Team (`app/web/` & `app/services/`) — **DONE (`100%` Module Coverage)**
1. **Batch 1 Routers & Services — Done & Live-Verified:**
   - `app/services/camera_service.py`, `app/web/container.py`, `app/web/dependencies.py`, `app/web/app_factory.py`, `app/web_main.py`, `app/bootstrap.py` (`build_web_app`, 3-process PID-1 supervision: `mediamtx` + `nvr-recorder` + `nvr-web`).
   - `app/web/routers/health.py`: `GET /api/health` (USB mount health, live `0600` UDS recorder heartbeat, camera counts, security headers).
   - `app/web/routers/auth.py`: `/api/auth/{status,setup,login,logout,me}`, `/api/auth/users` CRUD, `/api/auth/api-keys` CRUD & revocation.
   - `app/web/routers/providers.py`: `/api/providers/{catalog,accounts,discover,import}`, `/api/providers/accounts/{id}/resync` & `DELETE`.
   - `app/web/routers/cameras.py`: `/api/cameras` CRUD (KP2P + Local RTSP with strictly masked secrets), `/api/cameras/import-truecloud`, and UDS-backed `/api/cameras/{id}/{pause-app,resume,stream-switch}`.
2. **Batch 2 Routers & Services — Done & Live-Verified:**
   - `app/services/stream_proxy.py` & `app/web/routers/streams.py`: Authenticated reverse proxy to `127.0.0.1:8889` (WebRTC WHEP `POST`/`PATCH`/`DELETE` rewriting `Location: /cam_<id>.../whep/<sid>` → `/stream/<slug>/whep/<sid>`) and `127.0.0.1:8888` (HLS `.m3u8`/`.m4s`/`.ts`) injecting loopback internal auth headers; disabled unused MediaMTX `moq: no`.
   - `app/services/zip_streamer.py`, `app/services/vod_service.py` & `app/web/routers/recordings.py`: RFC 9110 HTTP `206` Range streaming (`416` on invalid range), `.lease` download guard, single-flight per-clip `?compat=h264` transcode cache with LRU eviction, `.locked` sidecar + SQLite pin/unpin, `409` locked/leased delete guard, zero-temp-bloat streaming ZIP (`download-zip`), and FFmpeg `-c copy` range merge (`export-range`).
   - `app/services/kp2p/netsdk_client.py`, `app/services/settings_service.py`, `app/services/event_bus.py`, `app/schemas/settings.py`, `app/web/routers/{settings,events,cameras}.py`: `IPCam 2.1.0` capabilities/settings (`-70` tolerance, destructive-op confirmation, gated `raw-rpc`, `audit_log`), snapshot endpoint, global settings & masked encrypted webhook + test button, and bounded-queue SSE `/api/events/stream`.

#### C. QA & Security Testing (`tests/unit/` & `tests/integration/`) — **DONE (`99.99%` Total Coverage)**
- **Batch 1 & Batch 2 Verified (`159 passed`, `ruff` + `mypy --strict` across 122 source files):** `tests/unit/test_auth_service.py`, `tests/unit/test_provider_and_camera_services.py`, `tests/unit/test_stream_proxy.py`, `tests/unit/test_vod_and_zip.py`, `tests/unit/test_netsdk_settings_and_sse.py`, `tests/integration/test_web_api_batch1.py`, `tests/integration/test_web_api_batch2.py`, `tests/unit/test_bootstrap.py`.

### 3. Phase 2 Exit Gate
- [x] All backend unit + FastAPI integration tests pass (`159 passed`, `99.99%` branch coverage, `ruff` + `mypy --strict` green across 122 source files).
- [x] Restarting/killing `nvr-web` (`SIGKILL` PID 31 → respawned PID 156) leaves `nvr-recorder` (PID 30) + `mediamtx` (PID 29) running uninterrupted with live UDS `recorder_connected: true` and **0 dropped clips**.
- [x] Security audit & live real-media VOD checks verify zero unauthenticated camera/stream controls (`401`/`403` RBAC), zero secrets or raw host paths returned in any JSON response, and real Cam 1 `fMP4` HTTP `206` Range, streaming ZIP, and lossless FFmpeg `-c copy` concat export.

---

## Phase 3: MKV-Forge-Matched Frontend UI (`nvr-web`) — IN PROGRESS (Batch 3A Live-Verified + Batch 3B Implemented)

### 1. Phase Objective
Build the responsive, single-page **MKV-Forge-inspired UI** (`Alpine.js` + statically compiled `Tailwind CSS v3.4.17`) wired cleanly to Phase 2 APIs, with **Home View = Live Streams + Settings access**, Recordings Timeline/Player/Export, Telemetry, and Sectioned Settings.

### 2. Team Assignments & Deliverables

#### A. Design System & Chrome (`frontend/input.css`, `tailwind.config.js`, `app/static/`) — **BATCH 3A + 3B IMPLEMENTED**
- Ported exact MKV-Forge semantic CSS variables (`--rgb-canvas/surface/elevated/inset`, 3-level `--rgb-text-*`, `--color-border-*`, `--shadow-sheet`, `--radius-*`), Dark `#09090B` / Light `#F4F4F5` / `System` modes, 6 WCAG-AA accents, `85%–125%` font scale, Zero-FOUC inline `<script>` in `<head>`, `tabular-nums`, `100dvh`, `overscroll-behavior-y: none`, `pb-safe`, `prefers-reduced-motion`, and canonical primitives (`.ui-panel`, `.ui-list-group`, `.ui-row`, `.ui-btn-*`, `.ui-segmented`, `.ui-tag`, `.ui-status-*`, `.ui-input`, `.ui-select`, `.ui-sheet`, `.ui-nav-item`, `.ui-kpi-grid`, `.ui-kpi-tile`, `.ui-timeline-track`, `.ui-split-settings`).
- Added offline asset build script `scripts/build_css.sh` (pinned Tailwind CSS `v3.4.17` + vendored Alpine.js `v3.14.8`, zero runtime CDN) + fail-fast Docker asset check + standalone PWA `app/static/manifest.json` & vector `icon.svg`.
- **Batch 3A Live-Verified (`app/static/js/{constants,theme,api_client,layout_store,player,auth,app}.js`, `app/web/routers/ui.py`):**
  - Desktop `220px` left rail + docked live recording/USB card + pinned user role & Sign Out footer; Mobile sticky translucent header (`44×44px` gear + `⋮` menu), top-docked SSE reconnect strip, and `pb-safe` bottom tab bar.
  - First-run Onboarding (auto-detected browser timezone + Theme selector) & Sign-In with `autocomplete` hints and 30-day sliding `HttpOnly` cookie, plus hot `reload_cameras` UDS IPC bridge so newly imported cameras stream immediately without restarts.
  - Resizable (`compact`/`standard`/`wide` via `[↔]` or corner drag grip), `0 ms` in-place CSS Maximizable (`[⛶]` / double-click / `Esc`), Closeable (`[✕]` with `RTCPeerConnection` teardown & `[Undo]` toast), and `[Widgets (X/Y)]` Manager persisted in `localStorage["nvr_live_layout_v1"]`, plus default-muted single-focus audio, HEVC probe + `Switch to H.264 Compat`, `Paused for Mobile App (MM:SS)` full-width bar, and Add Camera `.ui-sheet`.
- **Batch 3B Implemented (`app/static/js/{recordings_ctrl,charts,settings_ctrl}.js`, `POST /api/system/reconcile`):**
  - **View 2 (Recordings & Timeline):** Synchronized multi-camera `24h | 6h | 1h` zoomable timeline with touch/hover scrub tooltip & gap legend, responsive desktop table & mobile clip cards, sticky multi-select bar (`Download ZIP`, `Export Range`, `Lock`, `Delete`), Inline VOD Player `.ui-sheet` (default-ON `Auto-Play Next Clip`, HTTP `206` Range + `?compat=h264`, `0.5x–4x` speed, `Space`/`←`/`→`/`Esc`), and Time-Range Continuous MP4 Export `.ui-sheet`.
  - **View 3 (Telemetry & System Health):** 4-tile hairline `.ui-kpi-grid` KPI strip, Host Engine strip, pure inline SVG storage breakdown donut + 14-day daily volume bar chart, and searchable `[System Events | Admin Audit Log | Recorder Workers]` tabs.
  - **View 4 (Unified Per-Camera Sheet):** Triggered from tile `⚙` & Settings with quick actions, `[NVR & Stream | Camera Hardware]` switcher, `CapabilitySet`-gated `IPCam 2.1.0` controls, `Lte → Wi-Fi` warning banner, typed destructive confirmation guards (`Format TF Card`, `Factory Reset`, `Delete Camera`), and admin-gated collapsed `▸ Advanced Raw JSON Inspector`.
  - **View 5 (Full-Screen Split Settings Popup):** Desktop `w-72` left category rail + Mobile flat iOS inset groups + instant `Filter settings...` search covering Appearance & Player, Account & Security (Users + Bearer API Keys), Cameras & Providers (Fleet + TrueCloud Re-sync), Recording & Retention (`Run Reconcile Now`), USB Storage & Alerts (`Send Test Webhook`, Raw RPC gate), and Diagnostics & About (sanitized JSON Config Export).
  - **Recording Modes & Scheduling — Phase R0 (Pre-Flight MediaMTX `v1.22.1` Hot-Patch Gate — DONE & LIVE-VERIFIED):**
    - Added `MediaMtxControlClient.get_path()` (`GET /v3/paths/get/<name>`) and `MediaMtxControlClient.patch_path_recording()` (`PATCH /v3/config/paths/patch/cam_<id>`) in `app/services/mediamtx_manager.py`, backed by `AppConstants` in `app/config.py`.
    - Verified against pinned `MediaMTX v1.22.1` via `tests/integration/test_mediamtx_r0_hotpatch.py` (`172 passed`, `99.99%` branch coverage, `ruff` + `mypy --strict` across 126 files): `record: true ↔ false` is **zero-drop** on both KP2P/SRT and RTSP paths, while flipping RTSP `sourceOnDemand: true` drops active readers (locking the Phase R3 rule to defer `sourceOnDemand: true` until `readers == 0`).
  - **Recording Modes & Scheduling — Phase R1 (Domain Core & SQLite `v2 → v3` — DONE & VERIFIED):**
    - Centralized schedule/on-demand constants in `app/config.py` (`DB_LATEST_SCHEMA_VERSION = 3`, `SCHEDULE_*`, `RECORDING_STALE_MARGIN_SEC`, `LIVE_ON_DEMAND_*`).
    - Added `RecordingMode`, `ConnectionIndicator`, `RecordingIndicator`, expected-gap/missed-window `CameraEventType` values (`app/domain/enums.py`), extended `CameraRecord`/`WorkerTelemetry` + `EffectiveCameraState` (`app/domain/models.py`), and implemented pure zero-I/O `app/domain/schedule.py` (`ScheduleInterval`, `WeeklySchedule`, DST-safe `next_transition()`, JSON serde, and truthful observed-write `compute_effective_state()`).
    - Added downgrade-safe SQLite `v2 → v3` migration (`app/db/database.py`), repository persistence + mode validation (`app/db/camera_repo.py`), update preservation (`app/services/camera_service.py`), and verified on `lab` (`185 passed`, `99.99%` branch coverage, `app/domain/schedule.py` `100%`, `ruff` + `mypy --strict` green across 128 source files, plus `9/9` integration tests and live `nvr-forge` container boot on SQLite `v3`).
  - **Recording Modes & Scheduling — Phase R2 (Backend API, Schedule Validator, Atomic Copy & `/api/health` Effective State — DONE & LIVE-VERIFIED):**
    - Extended Pydantic DTOs in `app/schemas/cameras.py` (`ScheduleIntervalDto`, `ScheduleValidateRequest`/`Response`, `CameraCopyRecordingConfigRequest`/`Response`, `recording_mode` + `recording_schedule` on CRUD & `CameraResponse`) and `app/schemas/system.py` (`CameraEffectiveStateResponse`, `camera_states`, `degraded_cameras`).
    - Added single-transaction `update_recording_config_batch()` in `app/domain/interfaces.py` & `app/db/camera_repo.py` for truly atomic multi-camera config copies.
    - Extended `CameraService` (`app/services/camera_service.py`) with empty-schedule & IANA timezone guards, preserved recording config across disable/re-enable, expected-gap timeline events (`camera_disabled`, `mode_live_only`), canonical `validate_schedule()`, and atomic audited `copy_recording_config()` with timezone mismatch warnings.
    - Wired `POST /api/cameras/validate-schedule`, `POST /api/cameras/{id}/copy-recording-config` (`app/web/routers/cameras.py`), and per-camera observed-write `camera_states` + `degraded_cameras` in `GET /api/health` (`app/web/routers/health.py`); verified on `lab` (`187 passed`, `99.99%` branch coverage, `100%` across all Phase R2 modules, `ruff` + `mypy --strict` green across 129 source files, `10/10` integration tests, plus live `curl` verification).
  - **Recording Modes & Scheduling — Phase R3 (MediaMTX Recording Policy, On-Demand Lease, Pre-Roll & Fail-Safe Scheduler — DONE & LIVE-VERIFIED):**
    - Extended `render_mediamtx_config()` & `MediaMtxControlClient.upsert_camera_paths()` (`app/services/mediamtx_manager.py`) and `prepare_mediamtx_config()` (`app/bootstrap.py`) with per-camera `record_enabled` and RTSP `source_on_demand` + `sourceOnDemandCloseAfter: 15s`.
    - Extended `CameraStreamWorker` (`app/services/kp2p/stream_worker.py`) with monotonic `live_lease_until_mono` (`grant_live_lease`/`clamp_live_lease`), hot `update_camera()`, and truthful observed-write telemetry (`recording_started_mono`, `last_segment_write_mono`, `mediamtx_recording`).
    - Upgraded `RecorderManager` (`app/services/recorder_manager.py`) & `RecordingIndexer` (`app/services/recording_indexer.py`) with unified ingest predicate (`should_record | in_preroll | live_lease`), 30 s pre-roll wake, 5 s shared `/v3/paths/list` reader keepalive (ignoring internal `rtspSession` republishers on raw paths), Phase R0 RTSP zero-drop `sourceOnDemand` deferral, per-camera isolated fail-safe scheduler with rate-limited degraded audits & missed-window (`schedule_missed_busy`/`schedule_missed_offline`) + `schedule_window_end` events, non-blocking `asyncio.to_thread` + unchanged-clip skip reconciliation, and UDS `request_live`/`release_live` + `now_mono` health.
    - Wired `StreamProxyService` (`app/services/stream_proxy.py`, `app/bootstrap.py`) to wake idle KP2P cameras on WHEP `POST` (polling single-path `get_path` every 250 ms up to 8 s, returning typed `409`/`504` wake-status headers) and release leases on WHEP `DELETE`; verified on `lab` (`189 passed`, `99.99%` branch coverage, `100%` on all Phase R3 modules, `ruff` + `mypy --strict` green across 129 files, plus live 4G `50ft Road` sleep/wake hardware test).
  - **Recording Modes & Scheduling — Phase R4a (Frontend Settings, Floating Save Pill, Live Indicators & Timeline Gap Rendering — DONE & VERIFIED):**
    - Created pure `app/static/js/schedule_ctrl.js` (`NVR_SCHEDULE`) for locale 12h/24h formatting, `+1d` overnight labeling, 5-minute aligned time options, and 24-hour coverage bar geometry projection (zero duplicated overlap validation — delegates exclusively to `POST /api/cameras/validate-schedule`), and centralized schedule/gap constants in `app/static/js/constants.js`.
    - Extended `app/static/js/api_client.js` (`validateSchedule`, `copyRecordingConfig`), `app/static/js/player.js` (typed `X-NVR-Wake-Status` handling for `disabled`/`paused`/`busy`/`wake_timeout`), `app/static/js/recordings_ctrl.js` (`computeTimelineGaps` + expected vs unexpected gap attribution), `app/static/js/app.js`, and `app/static/index.html` (instant `Enable Camera`, 3-way `Recording Mode`, `Record Audio Track` inside `Recording` grayed in `Live Only`, `Copy Recording Config...` modal with timezone mismatch warning, zero fixed modal footer with scroll-bottom `Danger Zone`, floating `[ Discard ] [ Save ]` action pill across both Camera Settings tabs, custom Cupertino `Unsaved Changes` close-guard dialog, independent connection dot + observed-write recording badge, `Waking camera...` / `Camera Busy` / `Couldn't Wake Camera` overlays, and Telemetry degraded-schedule alert banner); verified on `lab` (`189 passed`, `99.99%` branch coverage, `ruff check .` & `mypy --strict` green across 129 files, `10/10` integration tests).
  - **Recording Modes & Scheduling — Phase R4b (Zero-Scroll Option C 5-Minute Time Picker & Read-Only 7-Row Weekly Overview Matrix — DONE & VERIFIED):**
    - Added `.ui-week-matrix`, `.ui-week-row`, `.ui-week-track`, `.ui-time-pill`, `.ui-time-picker`, `.ui-time-grid`, `.ui-time-grid-24`, `.ui-time-cell`, and `.ui-preset-chip` primitives to `frontend/input.css` & `app/static/css/app.css`.
    - Extended `app/static/js/constants.js` (`HOURS_12`, `HOURS_24`, `MINUTES_5`, `DAY_PRESETS`, `TIME_PRESETS`, `FALLBACK_INTERVAL_CANDIDATES`) and pure `app/static/js/schedule_ctrl.js` (`decomposeMinutes`, `composeMinutes`, `hour12To24`, `buildWeeklyMatrix`, `matchDayPreset`, `buildSmartNextInterval`).
    - Replaced single-day preview tabs and 288-item `<select>` dropdowns in `app/static/index.html` & `app/static/js/app.js` with the read-only 7-row `Weekly Overview` matrix, cleanly separated `Schedule Rules` with 1-tap day presets (`Every Day`, `Weekdays`, `Weekends`), smart non-overlapping `+ Add Interval`, and the ARIA `listbox`-compliant zero-scroll Option C 5-minute grid `.ui-time-picker` popover/bottom-sheet with 12h/24h toggle, `End of Day (24:00)` shortcut, keyboard navigation, and quick range presets; verified on `lab` (`189 passed`, `99.99%` branch coverage, `ruff check .` & `mypy --strict` green across 129 files, `10/10` integration tests).
  - **Recording Modes & Scheduling — Phase R5 (Full Automated Gate & Live Hardware Sign-Off — DONE & LIVE-VERIFIED):**
    - Added full-stack Phase R5 end-to-end integration test in `tests/integration/test_recording_modes_api.py` exercising Web API ↔ UDS IPC ↔ `StreamProxyService` ↔ `UsbStorageGuard` ↔ `/api/health` ↔ `/api/events` across `disabled` (`409` `X-NVR-Wake-Status: disabled`), `live_only` on-demand wake + lease release + zero `REC`, `busy`/`timeout` (`409`/`504`), `scheduled` daytime+overnight `+1d` validation, observed-write `REC` vs USB-sentinel `REC Fault` (with `connection == "live"` preserved), and atomic `copy-recording-config` with timezone mismatch warning.
    - Hardened real-4G cold-wake & WebRTC stability from live `lab` telemetry: bounded SRT ingest FFmpeg `-analyzeduration`/`-probesize` (`srt_publisher.py`, cutting cold wake from ~10 s → ~6 s), raised `LIVE_WAKE_TIMEOUT_SEC` to `15.0 s` + auto-attach on `wake_timeout` (`app.js`), and added `-fflags +igndts` + `-pkt_size 1200` on `_audio`/`_live` relays (`mediamtx_manager.py`, preventing false H.265 B-frame WebRTC disconnects and `1472 > 1452` RTP remux). Verified on `lab` (`190 passed`, `99.99%` branch coverage, `ruff` + `mypy --strict` green across 129 files, `11/11` integration tests, plus live `50ft Road` hardware sign-off).
  - **Camera Hardware Settings Parity — Phases H0a–H3 (COMPLETE & LIVE-VERIFIED, Rev 4):** Specification, Locked Verified Firmware Schema Matrix, and checkable per-phase gates complete in [`doc/camera_hardware_parity.md`](camera_hardware_parity.md). **Phases H0a & H0b DONE & LIVE-VERIFIED** (`17/17` fields + `57.75 s` reboot return + live `Duration` verification). **Phase H1 DONE & LIVE-VERIFIED** (canonical `HwField`/`HwAction` registries, serialized UDS `run_rpc`/`setup_rpc`, SNTP+`adjtimex` `ClockSyncChecker`, SQLite `v3→v4` persistent `expected_offline_until_utc`, atomic whole-save lock, `content_hash` version bumps, failure-only `Retry-After` cooldown, `202 PENDING_REBOOT`, redacted `audit_log`). **Phase H2 DONE & LIVE-VERIFIED** (pure DTO-driven `app/static/js/hardware_ctrl.js`, zero-flicker in-place refresh, contextual Siren Volume + Siren/White Light Duration disclosure, null-safe dirty tracking, toast-only clean saves, disabled `Format TF Card...` when no SD card inserted, 5 Cupertino groups with TF Card + Reboot in bottom `Hardware Maintenance`, `409 stale` merge, `503 busy` `Retry-After` countdown, `Sync Device Time Now`, allowlisted read-only `Raw JSON Inspector`). **Phase H3 DONE & VERIFIED** on `lab` (`243 passed`, `99.99%` branch coverage, `100%` across every Track H module, `ruff check .` & `mypy --strict` green across 148 source files, `13/13` integration tests): H0a/H0b empirical report vs `HwField` registry cross-check, all-risk-tier viewer RBAC & `FWVersion` invalidation (`tests/unit/test_phase_h3_fixture_matrix.py`), mid-recording `Sync Time` MediaMTX `recordPath` & monotonic SQLite segment-order safety integration test (`tests/integration/test_hardware_api.py`), and fixture-driven Tab 2 DTO projection & zero-signal-omission UI contract test (`tests/ui/test_phase3_batch3b_ui.py`).
  - **Live View Full-Bleed Cupertino Tile Redesign (Implemented Awaiting `lab` Gate):** Upgraded View 1 Live camera tiles onto the existing 12-column zero-overlap snap grid (`app/static/index.html`, `app/static/js/app.js`, `app/static/js/layout_store.js`, `app/static/js/constants.js`, `frontend/input.css`, `app/static/css/app.css`): edge-to-edge 16:9 video with 16 px radius and auto-hiding 3 s top/bottom gradient scrims (pinned on paused/fault/offline/busy/open-popover via pure `NVR_LAYOUT.shouldPinTileChrome`), decluttered top bar (dot + name + single Rev 4 `REC`/`REC Fault`/`Live Only` pill | `ⓘ` Details popover with `Session received` & network/stream/recording summary, Maximize/Restore icon swap without `<video>` reparenting, `✕` `"Hide tile (recording continues)"`), frosted floating glass bottom pill (`backdrop-filter: blur(20px) saturate(1.4)`) with explicit `aria-pressed` states (Speaker, Snapshot, capability-gated Light, Zoom, `SD | HD`, `⋯` overflow menu housing Tile Width `1/3 · 1/2 · Full`, Camera/Hardware Settings, and confirmed `"Free camera for mobile app (15 min)"`), `@container (max-width: 360px)` responsive folding into `⋯`, 44 px coarse-pointer touch targets, keyboard arrow-key resize on `.live-resize-grip`, and expanded UI contract coverage in `tests/ui/test_phase3_batch3b_ui.py`.
  - **Telemetry & System Health 1:1 Redesign — Phases T1–T3 (Implemented Awaiting `lab` Gate):** Upgraded View 3 (`doc/telemetry_view_redesign.md`) onto a 5-minute 7-day SQLite ring buffer (`v7` schema `telemetry_samples`, `incidents`, `incident_notes`), `TelemetrySampler` + `LinuxHostMetricsReader` (`app/services/telemetry_sampler.py`), `TelemetryService` (`app/services/telemetry_service.py`), `/api/telemetry/window|incidents/*/ack|incidents/*/notes|export` (`app/web/routers/telemetry.py`), vendored `echarts.min.js` (`app/static/js/vendor/echarts.min.js`), theme- & 6-accent-mapped `.tel-*` CSS (`frontend/input.css`, `app/static/css/app.css`), modular ECharts & scrubber controllers (`app/static/js/telemetry_charts.js`, `app/static/js/telemetry_ctrl.js`), `window.nvrHeartbeat()` stale-feed detection (`> 15 s`), View 2 `openRecordingsAt(cameraId, epochMs)` deep-links, Admin Audit Log tab, and UI contract tests (`tests/ui/test_telemetry_redesign_ui.py`).
- Automated contract & integration tests added in `tests/ui/test_phase3_batch3a_ui.py` and `tests/ui/test_phase3_batch3b_ui.py`.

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
