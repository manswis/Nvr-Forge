# NVR Forge (`NVR-Forge`) — Master Implementation Plan & ADRs

> **GitHub Description:** Self-hosted Docker NVR for TrueCloud, EseeCloud & KP2P cameras. Live WebRTC view, customizable rolling MP4 recording & retention, and zero re-encoding.  
> **Companion Protocol Spec:** [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md)  
> **Phase Playbook:** [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md)  
> **Architecture & Coding Standards:** [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md)  
> **UI/UX & Responsive Layouts:** [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md)  
> **Multi-Provider & Local LAN Spec:** [local_lan_camera_rtsp_onvif_lan_kp2p.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/local_lan_camera_rtsp_onvif_lan_kp2p.md)  
> **Architecture Goal:** A **single-container, self-hosted NVR** (`linux/amd64`, `ghcr.io/manswis/nvr-forge`) modeled on **MKV-Forge** (`manswis/Mkv-Forge`) UI/UX and engineering standards, isolating the **recorder daemon** from the **web/UI server**, storing **control-plane state on internal disk** and **customizable rolling `fMP4` recordings on an external `ext4` USB 3.0 drive**.

---

## 1. Architecture Decision Record (ADR) Checklist

| ADR | Decision | Rationale & Guardrail | Status |
| :--- | :--- | :--- | :--- |
| **ADR-1: Build vs. Integrate Gate** | Build **standalone KP2P → MPEG-TS/SRT → MediaMTX bridge first (Phase 0b)**; defer locking **Path A (Full NVR-Forge)** vs **Path B (Bridge → Frigate/Scrypted)** vs **Path C (Thin UI)** until **72-hour live soak passes** | Only the KP2P bridge is unique to TrueCloud cameras. Live streaming, `fMP4` segment cutting, and TrueCloud auto-discovery are now verified; 72h soak remains before full UI lock-in. | **Bridge Verified (Soak Pending)** |
| **ADR-2: Process Isolation** | Split into **3 supervised processes** inside 1 container (`mediamtx`, `nvr-recorder`, `nvr-web`) via PID-1 `process_supervisor.py` | Restarting, upgrading, or OOMing `nvr-web` (FastAPI/UI) never drops an active 3-minute recording. | **Locked** |
| **ADR-3: Control-Plane vs. Media Storage** | Store `nvr.db` (SQLite WAL, cameras, credentials, webhooks, events, audit log) on **internal disk (`/app/data`)**; store **recordings (`/storage`) on `ext4` USB 3.0** + `.locked` sidecar markers | SQLite writes at KB/s (negligible SSD wear). Keeping DB + webhooks off the USB drive guarantees outage alerts & UI stay alive when the USB drive dies or disconnects. | **Locked** |
| **ADR-4: Security & Auth Model** | **Auth ON by default** (local Argon2id login with `admin` / `viewer` roles, or loopback/Tailscale-only bind); **drop Cloud Auth for Web UI** (cloud providers live in `provider_accounts` with metadata stored by default and **opt-in** `AES-256-GCM` vault storage for 1-click re-sync); lock MediaMTX listeners (`8554`, `8888`, `8889`, `8890`, `9997`) to `127.0.0.1` + `authInternalUsers` | `No Auth` + `network_mode: host` exposes `Format TF`, `Reboot`, `ResetDefault`, and `NetworkMode=Wifi` (which bricks remote 4G cams) to anyone on LAN, and exposes MediaMTX ports unless loopback-bound + authenticated. | **Locked** |
| **ADR-5: Media Pipeline & Playback** | Pure-Python MPEG-TS → FFmpeg `-c copy -f mpegts` → MediaMTX **loopback SRT (`127.0.0.1:8890`)** (bypasses FFmpeg RTSP ADTS AAC header bug); two MediaMTX paths via `pathDefaults`: raw `cam_<id>` (`recordFormat: fmp4`, `recordDeleteAfter: 0s`) + on-demand `cam_<id>_live` (`runOnDemand` Opus/H.264); Python `retention_reaper.py` owns all deletion; cached H.264 compat MP4 in `/tmp` for non-HEVC VOD seeking | Zero re-encoding on ingest (`ffprobe`-clean `hevc` + `aac` `fMP4` live-verified); `recordDeleteAfter: 0s` prevents MediaMTX deleting `is_locked` clips; `runOnDemand` uses 0% CPU when idle; cached compat MP4 preserves HTTP `Range` seeking. | **Locked & Verified** |
| **ADR-6: Time & Gap Model** | Store all segments & DB timestamps in **UTC**; render per-camera display timezone in UI; log all disconnects/pauses/stalls in `events` table; alert on PTS-vs-wallclock drift `> 5s` | Remote 4G cameras drift and may sit in a different timezone from the host. Explicit `events` explain every timeline gap. | **Locked** |
| **ADR-7: Host Time & Camera Leg Threat Model** | Live-verified: Stage 1 Dispatcher accepts `wss://<dash-ip>.kp2p.dvr163.com:19001`, while redirected Stage 2 media relays (`:19999`) listen on plain `ws://` only (`AES-128-ECB` under static key `~!JUAN*&Vision-=` + Annex-B H.265/AAC); Tailscale protects **NVR ↔ Viewer** only | Honest, live-verified threat model; Stage 1 TLS works, Stage 2 media leg is vendor-cleartext by relay design. | **Locked & Verified** |

---

## 2. Confirmed Requirements & Corrected 4G SIM Economics

- **Current Fleet:** 2 remote 4G LTE cameras (`T18185-A` / `C3-Q-APS-4G`, `Quectel EC800E`), dynamically scalable via UI (`+ Add Camera`) keyed by `(device_id, channel)`.
- **Rolling Segment & Rotation Defaults:** **5-minute (`300s`) `fMP4` segments** with **7-day (`168h`) rolling auto-deletion** — both customizable globally and per camera (`30s–3600s` with quick UI presets `1m/3m/5m/10m/15m/30m/60m`), plus locked-clip cap (max 25% of quota) and low-disk emergency prune.
- **Corrected Storage & 4G Cellular Data Math (24/7 Continuous):**

| Stream Profile | Bitrate (Approx.) | Size per 5-Min Clip | Files / Day (1 Cam / 2 Cams) | 7-Day Storage (2 Cams) | Monthly 4G Data (1 Cam / 2 Cams) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Sub-Stream (`stream=1`, `800×448`)** *(Default)* | `~200 kbps` | `~9.0 MB` | `288` / **`576`** | `~36 GB` (`4,032` files) | `~78 GB/mo` / **`~156 GB/mo`** |
| **Main Stream (`stream=0`, `2304×1296`)** | `~900 kbps` | `~40.5 MB` | `288` / **`576`** | `~163 GB` (`4,032` files) | `~350 GB/mo` / **`~700 GB/mo`** |

- **Audio Recording Control:** Per-camera `record_audio` toggle (also saves ~16 kbps / ~5 GB/month per cam when disabled; verify local audio-recording consent rules before enabling).

---

## 3. Process, Network & Storage Topology

```text
┌───────────────────────────┐      4G LTE WAN       ┌────────────────────────────────────┐
│ Remote TrueCloud Cameras  │ ────────────────────▶ │ Juancloud / TrueCloud Relay Node   │
│ Cam 1 & Cam 2 + Future    │   Persistent Tunnel   │ *.kp2p.dvr163.com : TCP 19999/19001│
└───────────────────────────┘                       └─────────────────┬──────────────────┘
                                                                      │ WebSocket (0x82)
                                                                      ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ Single Container: nvr-forge (PID-1: process_supervisor.py | network_mode: host)        │
│                                                                                        │
│  ┌───────────────────────────────────────┐   ┌──────────────────────────────────────┐  │
│  │ Process 1: nvr-recorder (Daemon)      │   │ Process 2: MediaMTX (Loopback Core)  │  │
│  │ • KP2P asyncio workers + 0x11/0x12    │   │ • SRT :8890 / RTSP :8554 (127.0.0.1) │  │
│  │ • Bounded IDR-drop queue (90 frames)  │──▶│ • Control API :9997 (127.0.0.1)      │  │
│  │ • Pure-Python MPEG-TS → SRT (copy)    │   │ • WHEP/HLS :8889/:8888 (127.0.0.1)   │  │
│  │ • runOnRecordSegmentComplete listener │   │ • WebRTC ICE :8555 (LAN/Tailscale)   │  │
│  │ • Retention Reaper + USB Guard        │   │ • pathDefaults: fmp4, deleteAfter=0s │  │
│  │ • UDS RPC + Monotonic Clip Leases     │   │ • runOnDemand cam_live (Opus/H.264)  │  │
│  │ • Webhook Notifier + Dead-Man Ping    │   │ • webrtcAdditionalHosts (LAN+Tailsc.)│  │
│  └──────────────────┬────────────────────┘   └──────────────────┬───────────────────┘  │
│                     │ KB/s DB + Config                          │ Direct MP4 Writes      │
│                     ▼                                           ▼                      │
│  /app/data (Internal SSD, 0600, encrypted creds)    /storage (USB 3.0 ext4 + .locked)  │
│                                                                 ▲                      │
│  ┌──────────────────────────────────────────────────────────────┴───────────────────┐  │
│  │ Process 3: nvr-web (Uvicorn FastAPI :7799 — Independent Lifecycle)               │  │
│  │ • Argon2id Auth (admin/viewer) + Audit Log + MKV-Forge SPA                       │  │
│  │ • Authenticated Proxy for MediaMTX WHEP/HLS + Cached H.264 Compat VOD            │  │
│  │ • HTTP Range MP4 Player + Concatenated Time-Range MP4 + Streaming Multi-Clip ZIP │  │
│  └──────────────────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 3.1 Lifecycle, Stale Mounts & Backpressure
1. **Graceful `SIGTERM` Shutdown (`stop_grace_period: 15s`):** `process_supervisor.py` traps `SIGTERM`, signals `nvr-recorder` to stop KP2P publishers and close RTSP inputs cleanly, waits for MediaMTX to flush/finalize active `fMP4` segments, reaps any orphan `ffmpeg` child processes, and exits.
2. **IPC, Leases & Partial Segments:**
   - **Control IPC:** `nvr-recorder` listens on Unix Domain Socket `/run/nvr-forge/recorder.sock` (`0600` in `/run` tmpfs, HTTP/JSON RPC) so `nvr-web` never needs extra host TCP ports.
   - **Active Clip Leases:** Before streaming a multi-clip ZIP or concat export, `nvr-web` writes `/run/nvr-forge/leases/{recording_id}.{uuid}.lease` with a `time.monotonic()` TTL; `retention_reaper.py` skips active leased files so a crashed download self-expires cleanly without permanently blocking retention.
   - **Partial Segments:** `recording_indexer.py` deletes `0 B` or `< 1.0s` empty clips immediately and indexes interrupted `>= 1.0s` mid-outage segments with `status = "partial"`.
   - **Monotonic Timers & NTP Sanity:** All timeouts (`10s` keepalive, `8s` stall, backoff, `15m` HD auto-revert, `Pause 15m` synced with `cameras.paused_until_utc`) use `time.monotonic()`; `retention_reaper.py` requires `now_utc.year >= 2026` before running age-based deletions.
3. **Stale USB Mount & `errors=remount-ro` Recovery:**
   - Format external USB drive as **`ext4`** (never `exFAT`/`NTFS`) and disable USB enclosure autosuspend via host `udev` (`power/control=on`). Note: UAS bridge quirks on cheap USB-SATA adapters can cause resets; prefer a known-good UASP/SATA enclosure or disable UAS quirk if kernel logs show resets.
   - `usb_guard.py` checks every 15s: (a) `.nvr_usb_mounted` sentinel, (b) `st_dev` differs from `/`, (c) `/proc/mounts` does not show `ro` (`remount-ro`), and (d) tiny write-and-unlink probe.
   - On failure: pauses writers immediately (zero rootfs writes), logs a `usb_offline` event, fires webhook alert via `/app/data` (still alive on internal SSD!), and fails the container healthcheck / exits `nvr-recorder` fast so Docker `restart: unless-stopped` re-binds cleanly once the drive remounts.
3. **Bounded Backpressure Queue:** Each camera worker buffers up to `MAX_QUEUE_FRAMES = 90` (~6s). If FFmpeg/USB stalls, the queue drops P-frames and advances to the next IDR keyframe while incrementing `dropped_frames` in telemetry—never blocking WebSocket reads or triggering relay drops.

---

## 4. Security Hardening & Threat Model

1. **Camera-Leg Threat Model (Explicit & Live-Verified):**
   - `ngw-cli-4.dvr163.com` (`/address/clientV2`) is plain HTTP; Stage 1 Dispatcher accepts `wss://<dash-ip>.kp2p.dvr163.com:19001`, while redirected Stage 2 media relays (`:19999`) accept plain `ws://` only (`AES-128-ECB` under static key `~!JUAN*&Vision-=` + Annex-B H.265/AAC). Tailscale secures **NVR ↔ Viewer** only.
2. **Web UI Authentication (`Argon2id`, Enabled by Default):**
   - On first launch, either bind `:7799` to `127.0.0.1` / Tailscale IP **or** enforce onboarding admin password creation (`Argon2id` hash) with `admin` (full control) and `viewer` (live + playback only) roles.
   - **No TrueCloud Web UI Login:** TrueCloud (`openapi-dualstack.dvr163.com`) is used **strictly for optional one-time camera discovery/import** (`list_v3`); the NVR never stores your TrueCloud account password or routes UI logins through vendor servers.
3. **MediaMTX Listener Lockdown:**
   - Disable unused protocols (`rtmp: no`, external RTSP/SRT disabled); enable **loopback-only SRT** (`srt: yes`, `srtAddress: 127.0.0.1:8890`) for zero-transcode MPEG-TS ingest.
   - Bind `rtspAddress: 127.0.0.1:8554`, `hlsAddress: 127.0.0.1:8888`, `webrtcAddress: 127.0.0.1:8889`, `srtAddress: 127.0.0.1:8890`, `apiAddress: 127.0.0.1:9997`.
   - Enforce MediaMTX `authInternalUsers` (unique per-boot generated internal credentials shared with `nvr-recorder` & `nvr-web`) so even under `network_mode: host`, nothing on the LAN can bypass `:7799` auth. Auto-detect primary LAN IPv4 + Tailscale `100.64.0.0/10` IPs into `webrtcAdditionalHosts` (with Settings overrides), and have FastAPI's WHEP proxy rewrite MediaMTX `Location` headers + forward `PATCH`/`DELETE` session paths (`:8555` ICE remains open).
4. **At-Rest Credentials & Dangerous Operation Guardrails:**
   - Encrypt stored camera device passwords using `AES-256-GCM` with `NVR_MASTER_KEY` from environment / Docker secret (or auto-generated `/app/data/.master.key` with `0600` permissions).
   - Require explicit typed/modal confirmation for `Format TF Card`, `ResetDefault`, `Reboot`, and `V2.System.NetworkMode` changes (with explicit warning on `lte=true` cameras that switching to `Wifi` strands remote 4G access).
   - Gate the Raw `IPCam 2.1.0` JSON Inspector behind an explicit `Advanced` toggle and record every camera mutation in `audit_log`.
5. **Untrusted Network Parser Hardening:**
   - Enforce `MAX_FRAME_BYTES = 4 * 1024 * 1024` (`4 MiB`) on `MARF` `frame_len`, cap multi-chunk fragment buffers, validate magic/offset bounds, apply per-frame socket read timeouts, and add Atheris/Hypothesis parser fuzz tests.
6. **Secret Hygiene:** Keep `.pcapng`, `.apk`, and `.env` in `.gitignore`; rotate camera passwords if any raw capture was ever shared.

---

## 5. TrueCloud Camera Settings (`IPCam 2.1.0`) & Time Model

### 5.1 Wire-Verified `CapabilitySet`-Driven Controls
Queried per-node via `CMD_SETUP` (`0x50`/`0x51`) handling `res=-70` gracefully:
- **Device & Network:** `DeviceInfo` (`Model`, `FWVersion`, `MAC`, `IP`), `V2.System` (`NetworkMode`, `PowerFrequency`), `Lte`/`LteModuleDetail`, `ChannelStatus`, `Reboot` *(confirmed modal)*.
- **TF / MicroSD Card (`sdCard: true`):** `TfcardManager` (`Status`, space, `TimeRecordEnabled`, `Format` *(typed confirmation)*).
- **Image & Light:** `ModeSetting` (`IRCutFilterMode`: smart/auto/ir/color, `ConvenientSetting`, `LedEnabled`), `V2.Stat` (`Light`, `Sound`, `AlarmLight`).
- **Audio:** `ModeSetting.AudioEnabled`, `AudioVolume` (`AudioInputVolume`, `AudioOutputVolume`, `AlarmVolume`) + NVR-side `record_audio` toggle.
- **Detection & OSD:** `AlarmSetting.MotionDetection` (`Enabled`, `SensitivityLevel`), `Osd.Title` (`Str`, `Enabled`, `X`, `Y`).
- **PTZ:** Rendered *only* when `CapabilitySet.ptz === true`.

### 5.2 Time Model
- **Canonical Storage:** All segment filenames (`cam1/2026-12-03/14-03-00Z.mp4`), SQLite timestamps, and event logs are stored in **UTC**.
- **Display & Sync:** UI converts to configured global or per-camera display timezone. Host runs NTP; NVR tracks camera `TimeSync` and logs a drift warning event if `|camera_pts_ms - host_utc_ms| > 5000 ms` (with optional opt-in `TimeSync` `set`).

---

## 6. MKV-Forge-Matched UI, Playback & Observability

### 6.1 Visual System & Chrome (Ported from `manswis/Mkv-Forge`)
- Exact CSS token layer (`frontend/input.css`, `tailwind.config.js`, `theme.js`, Zero-FOUC inline `<head>` script): Dark (`#09090B`) / Light (`#F4F4F5`) / System modes, 6 WCAG-AA accents (`Blue`, `Indigo`, `Emerald`, `Violet`, `Rose`, `Amber`), `85%–125%` font scale, `tabular-nums`, `.ui-panel`, `.ui-list-group`, `.ui-segmented`, `.ui-tag`, `.ui-status-*`, `.ui-sheet`.
- **Desktop (`>= 768px`):** `220px` slim sidebar (**Live**, **Recordings**, **Telemetry**, docked live status card, footer with user role + sign-out). **Mobile (`< 768px`):** sticky header + bottom tab bar (`44×44px` touch targets, `pb-safe`).

### 6.2 Core Screens & Features
1. **Home View — Live Streams (`/`):**
   - Multi-cam responsive grid (`Auto` | `1×1` | `2×2`), WebRTC player (`cam_<id>_live`) with `RTCRtpReceiver.getCapabilities('video')` probe + 1-click **H.264 Compat** toggle.
   - Per-tile controls: `SD ↔ HD` (clean segment boundary + `15m` auto-revert default), `Pause 15m (App)` slot-yield (`cameras.paused_until_utc`), `Record / Pause`, `Mute` (default muted for autoplay, single-focus unmute), `Snapshot` (instant `.jpg` download + `/app/data/snapshots/` offline preview cache), `Retry Now`, and `⚙ Hardware Settings`.
2. **Recordings View (`/recordings`):**
   - `24h | 6h | 1h` zoomable UTC→local timeline with touch/hover scrub tooltip and explicit **gap markers** (color-coded by `events`: offline, app-yield, USB offline, paused).
   - HTTP `Range` MP4 player (`fmp4` native, or cached H.264 compat MP4 in `/tmp/compat_cache/` so **Range, seek, and duration work in Firefox/Linux Chrome**).
   - **Time-Range Continuous Export** (`[HH:MM .. HH:MM]` → single concatenated `.mp4` via `ffmpeg -f concat -c copy`) alongside multi-select **Streaming ZIP Download** and **Lock/Pin** (writes both SQLite `is_locked=1` and USB `.locked` sidecar).
3. **Telemetry & Settings (`/telemetry` & Sectioned Settings Sheet):**
   - 4G daily/monthly usage graphs, USB disk breakdown, `events` & `audit_log` viewer, webhook alerting (`camera_offline > 5m`, `no_segment_closed_2x`, `usb_offline`, `4g_cap_reached`, `pts_drift`) + optional external **dead-man heartbeat** (`Healthchecks.io` / Uptime Kuma ping).

---

## 7. Phased Execution Plan (De-Risked Order)

### Phase 0a: Offline Protocol & APK Extraction — **COMPLETE**
- Verified `clientV2` `sign=` MD5 (`9an-ngw$app&*{ts}`), `P2PK 0x0a` `AES-128-ECB`, `P2PK 0x1e` `(0, 0|1, 2|1)`, `cmd=0x2d`/`0x10 ecode=-1003` offline signal, `MARF + 64` / `MARF + 16` PTS, and `openapi-dualstack.dvr163.com` `login_v2`/`list_v3` in [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md).

### Phase 0b: Live Walking-Skeleton Spike & Foundation — **LIVE-VERIFIED (72h Soak Pending)**
Live-verified on Debian `lab` against real Camera 1 (`6233744713`) and Camera 2 (`6116915405`):
1. **Two-Stage Relay & Keepalive (`app/services/kp2p/ws_client.py`):** Verified Stage 1 Dispatcher (`apconv`, `:19000` `ws://` & `:19001` `wss://`) `0x2d` → `0x10` redirect → Stage 2 Media Relay (`amconv`, `:19999` `ws://` only, direct `0x24`), SD (`800×448`) & HD (`2304×1296`) H.265/AAC streams, shared `amconv` `0x50` `CapabilitySet`/`DeviceInfo` RPC, wrong-password fast fail (`result=-20`), offline fast fail (`ecode=-1003`), and continuous `75s` streaming past `timeout=60` via `0x11`/`0x12` keepalives.
2. **Zero-Transcode MediaMTX Bridge (`app/services/mediamtx_manager.py`, `spike/rtsp_bridge_spike.py`):** Solved FFmpeg's RTSP ADTS AAC header error by publishing pure-Python MPEG-TS via FFmpeg `-c copy -f mpegts` over loopback SRT (`127.0.0.1:8890`), producing `ffprobe`-clean `fMP4` segments (`hevc` + `aac`).
3. **TrueCloud Auto-Discovery (`app/services/truecloud_auth.py`, `spike/truecloud_discover.py`):** Live-verified `GET /message/nonce?method=get` → `POST /user/user` (`login_v2`) → `GET /device/device?method=list_v3&share=1` + exact `DeviceListManager` / `DeviceTool.calcDevicePassword` derivation, auto-discovering both cameras (`6233744713` SHA-256 `137a657e` matched pcap password verbatim).
4. **Control-Plane Foundation (`app/services/vault.py`, `app/db/*`, `app/services/http_client.py`):** `AES-256-GCM` credential vault + SQLite WAL database with pre-migration backup and segregated repositories verified at **99.96% branch coverage** (`109` tests, `ruff`, `mypy --strict`).
5. **Remaining Gate:** Complete 72-hour unattended soak + browser HEVC WebRTC matrix alongside Phase 1 runtime modules.

### Phase 1: Core Recorder Daemon (`nvr-recorder`), MediaMTX & Storage Safety — **IN PROGRESS**
- **Done:** `config.py`, `domain/*`, `kp2p/{protocol,crypto,ngw_locator,mpegts_muxer,ws_client,ws_transport}.py`, `mediamtx_manager.py`, `truecloud_auth.py`, `vault.py`, `http_client.py`, `db/{database,camera_repo,recording_repo,event_repo,settings_repo}.py`.
- **Remaining:** `usb_guard.py`, `recording_indexer.py`, `retention_reaper.py`, `kp2p/stream_worker.py`, `process_supervisor.py`, `webhook_notifier.py`, plus chaos & 72h soak tests.

### Phase 2: Hardened FastAPI Backend (`nvr-web`), Auth & Export Endpoints
- Implement Argon2id auth (`admin` / `viewer`), `NVR_MASTER_KEY` AES-256-GCM credential vault, MediaMTX authenticated proxy, HTTP `Range` VOD + cached `/tmp/compat_cache/` H.264 transcoder, `ffmpeg -f concat -c copy` time-range MP4 export, streaming ZIP, one-time TrueCloud `list_v3` importer, and `IPCam 2.1.0` settings API with dangerous-op confirmation & `audit_log`.
- **Tests:** Auth/RBAC enforcement, MediaMTX loopback bypass check, path-traversal protection, Range/concat/ZIP tests.

### Phase 3: MKV-Forge-Matched UI (`nvr-web`) & Container Hardening
- Port MKV-Forge CSS tokens (`frontend/input.css`, `tailwind.config.js`, `theme.js`), Live Home grid, Recordings timeline with gap badges, Telemetry, and Sectioned Settings Modal.
- Harden `Dockerfile` & `docker-compose.yml`: pinned MediaMTX/FFmpeg SHA256 checksums, non-root `gosu`, `read_only: true` rootfs + `tmpfs: /tmp`, `cap_drop: [ALL]`, memory/CPU limits, `json-file` log rotation (`max-size: 10m`, `max-file: 3`), and GitHub Actions CI.
- **Verification:** Responsive verification (`1440px` desktop & `390px` mobile, Dark & Light, all 6 accents, `85%–125%` font scale) + 72h multi-camera soak.
