# NVR Forge (`NVR-Forge`) — Multi-Provider & Local LAN Camera Architecture

> **Design Goal:** Turn `NVR-Forge` into a modular "Swiss-knife" NVR supporting **multiple cloud camera providers** (TrueCloud, EseeCloud, and future plugin providers—including multiple accounts per provider) **and** **local network cameras** (`rtsp`, `onvif`, `kp2p_lan`) inside one unified live dashboard, timeline, `fMP4` recording engine, and retention reaper—while keeping `4G LTE` data safeguards isolated to cellular cameras.  
> **Companion Documents:** [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) · [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md)

---

## 1. Why Local LAN Support Fits `NVR-Forge` Naturally

Adding local LAN cameras is a **low-effort, high-leverage extension** because three building blocks are already locked into `NVR-Forge`'s architecture:

1. **MediaMTX Natively Pulls RTSP Streams:** For standard local IP cameras (Reolink, Hikvision, Dahua, Amcrest, Tapo, UniFi RTSP, `go2rtc`), MediaMTX ingests `source: rtsp://...` directly in Go with **zero Python packet-muxing code** and feeds the exact same `fMP4` 3-minute segmenter, WebRTC WHEP live view, and `retention_reaper.py`.
2. **`network_mode: host` Already Enables LAN Broadcast Discovery:** Because the container already runs on the host network stack (for WebRTC ICE `:8555`), UDP multicast/broadcast discovery (`ONVIF WS-Discovery` on `239.255.255.250:3702` and `SOUP v1.1` on `255.255.255.255:9014/9015`) works out of the box with zero extra Docker networking rules.
3. **We Already Captured Local TrueCloud Discovery (`SOUP v1.1`):** Your PCAP showed TrueCloud broadcasting `<SOUP version="1.1"><Discover .../>` on UDP `9014`/`9015`. Supporting local LAN KP2P (`ws://<lan_ip>:10000`) means any TrueCloud/EseeCloud camera on your home Wi-Fi/Ethernet can stream **100% locally** without touching `dvr163.com` cloud relays.

---

## 2. Three Supported Local Camera Drivers

`NVR-Forge` classifies every camera by an explicit `CameraDriver` enum (`app/domain/enums.py`):

| Driver (`CameraDriver`) | Target Hardware | Discovery & Transport | Hardware Control Plane | Bandwidth Profile |
| :--- | :--- | :--- | :--- | :--- |
| **`kp2p_cloud`** *(Existing)* | Remote 4G LTE TrueCloud / EseeCloud cameras (`JAS...`) | `ngw-cli-4.dvr163.com` + `ws://<relay>:19999` (`MARF+64`) | `IPCam 2.1.0` JSON RPC (`0x50`/`0x51`) | **4G Metered** (SD default, 15m HD auto-revert, monthly GB cap) |
| **`kp2p_lan`** *(New)* | TrueCloud / EseeCloud cameras or NVRs on local LAN | Auto-discovered via `SOUP v1.1` (`UDP 9014/9015`); streams via `ws://<lan_ip>:10000` | `IPCam 2.1.0` JSON RPC (`0x50`/`0x51`) | **Unmetered LAN** (HD default, zero cloud dependency) |
| **`onvif`** *(New)* | Standard ONVIF Profile S/T LAN cameras (Reolink, Hikvision, Dahua, Amcrest, Tapo) | Auto-discovered via `WS-Discovery` (`UDP 3702`); resolves Main & Sub `rtsp://` URIs automatically | `OnvifController` (PTZ, DeviceInfo, Reboot, Snapshot URI) | **Unmetered LAN** (HD default) |
| **`rtsp`** *(New)* | Any IP camera, USB bridge, or restreamer with RTSP URL(s) | Manual `main_rtsp_url` + optional `sub_rtsp_url` (pulled directly by MediaMTX) | `NvrOnlyController` (stream toggle, audio toggle, snapshot via MediaMTX) | **Unmetered LAN** (HD default) |

---

## 3. Unified Ingest & MediaMTX Pipeline

Regardless of whether a camera is a 4G cellular feed or a local 4K PoE camera on your LAN, all streams converge at **MediaMTX** so storage, playback, and exports behave identically:

```text
Remote 4G Cam ──▶ [ KP2P Cloud Worker ] ──▶ MPEG-TS ──┐
                                                      ├──▶ SRT :8890 (127.0.0.1) ───┐
LAN EseeCam   ──▶ [ KP2P LAN Worker   ] ──▶ MPEG-TS ──┘                             │
                                                                                    ▼
LAN ONVIF Cam ──▶ (Auto-resolved RTSP URLs) ──────────▶ MediaMTX Direct Pull ──▶ [ MediaMTX Core ]
                                                                                    ├──▶ /storage (3m fMP4)
LAN RTSP Cam  ──▶ (Configured RTSP URLs) ─────────────▶ MediaMTX Direct Pull ──┘   ├──▶ WebRTC / HLS Live
                                                                                    └──▶ retention_reaper.py
```

### How `mediamtx_manager.py` Configures Each Driver
1. **`kp2p_cloud` & `kp2p_lan` Paths:** Configured as publisher paths (`source: publisher`) where `nvr-recorder` pushes the muxed MPEG-TS stream via FFmpeg (`-c copy -f mpegts`) over loopback **SRT (`127.0.0.1:8890`)** with per-boot internal credentials (bypassing FFmpeg's RTSP ADTS AAC header limitation with zero transcoding).
2. **`rtsp` & `onvif` Paths:** Configured directly in MediaMTX via Control API (`POST/PATCH /v3/config/paths/add/cam_<id>`) with:
   - `source: <decrypted_active_rtsp_url>` (`main_rtsp_url` when in HD, `sub_rtsp_url` when toggled to SD)
   - `sourceOnDemand: no` (keeps 24/7 continuous recording active even when no browser is open)
   - `rtspTransport: tcp` (prevents UDP packet loss/tearing on Wi-Fi LAN cameras)
   - Inherits the exact same `pathDefaults`: `record: yes`, `recordFormat: fmp4`, `recordSegmentDuration: 3m`, `recordDeleteAfter: 0s`, `runOnRecordSegmentComplete`, and `cam_<id>_live` WebRTC/HLS proxy path.
3. **Clean `SD ↔ HD` Switching for LAN RTSP/ONVIF:** When `sub_rtsp_url` is configured, toggling `SD ↔ HD` calls `PATCH /v3/config/paths/patch/cam_<id>` with the alternate `source` URL—MediaMTX cleanly closes the current `fMP4` segment and opens a new segment at the new resolution with zero corrupted frames.

---

## 4. Clean Architecture & Database Extensions (`SOLID`)

### 4.1 Open/Closed & Interface Segregation (`app/domain/interfaces.py` & `app/services/providers/`)
Instead of scattering `if cam.driver == "rtsp": ...` or `if provider == "truecloud": ...` conditionals across routers, UI, and services, segregate behavior behind three clean `Protocol` contracts:

1. **`CameraProviderPlugin` + `CameraProviderRegistry` (`app/services/providers/`):**
   - Each provider (`truecloud`, `local_rtsp`, and future `eseecloud`, `local_onvif`, `local_kp2p_lan`, `reolink`, `tapo`) is a standalone module implementing `CameraProviderPlugin`.
   - Each plugin exposes an immutable `ProviderDescriptor` (ID, display name, category `cloud` vs. `local`, declarative `fields: tuple[ProviderFieldSpec, ...]`, `supports_resync`) so Settings and the `+ Add Camera` provider dropdown render **dynamically** with zero frontend/router changes when new providers are added.
   - Users can configure **multiple provider accounts** in Settings (including multiple accounts of the same provider).
2. **`StreamIngestAdapter` (Media Ingest):**
   - `Kp2pCloudIngestAdapter` & `Kp2pLanIngestAdapter`: Managed by `nvr-recorder` asyncio workers pushing MPEG-TS over loopback SRT (`127.0.0.1:8890`) to MediaMTX.
   - `MediaMtxPullIngestAdapter`: Delegates stream pulling to MediaMTX (`source: rtsp://...`, `rtspTransport: tcp`, `sourceOnDemand: no`) and monitors path health via MediaMTX Control API (`GET /v3/paths/list`).
3. **`CameraHardwareController` (Settings & Actions):**
   - `IpCam210Controller` (`kp2p_cloud`, `kp2p_lan`): Full `IPCam 2.1.0` `CapabilitySet` hardware drawer (IR-Cut, LED, Audio volumes, TF Card, LTE status, Reboot).
   - `OnvifController` (`onvif`): Standard ONVIF SOAP subset (`GetDeviceInformation`, `ContinuousMove`/`Stop` PTZ, `GetSnapshotUri`, `SystemReboot`).
   - `NullHardwareController` (`rtsp`): Reports `capabilities = {}` so the UI cleanly renders NVR-level settings only (stream URLs, audio recording toggle, segment/retention overrides) with no broken hardware controls.

### 4.2 SQLite Schema `v2` Migration (`provider_accounts` + `cameras` Extensions)
Apply versioned schema migration `v2` in `app/db/database.py` (with automatic `.pre_migration.bak` backup on existing DBs):

```sql
CREATE TABLE IF NOT EXISTS provider_accounts (
    id TEXT PRIMARY KEY,
    provider_type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    account_label TEXT NOT NULL DEFAULT '',
    credentials_enc TEXT,             -- Optional AES-256-GCM vault ciphertext (opt-in for 1-click re-sync)
    last_sync_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

ALTER TABLE cameras ADD COLUMN driver TEXT NOT NULL DEFAULT 'kp2p_cloud';
ALTER TABLE cameras ADD COLUMN provider_account_id TEXT;
ALTER TABLE cameras ADD COLUMN source_config_enc TEXT; -- AES-256-GCM JSON: {main_rtsp_url, sub_rtsp_url, host, port}
ALTER TABLE cameras ADD COLUMN network_scope TEXT NOT NULL DEFAULT 'wan_4g'; -- 'wan_4g' | 'lan'
```

- **Opt-In Cloud Vault Policy:** By default, `provider_accounts.credentials_enc` is `NULL` (metadata only—prompts for password on re-sync). If the user explicitly enables *"Remember credentials in encrypted vault for 1-click re-sync"*, credentials are encrypted with `AES-256-GCM` via `vault.py`, masked in all API responses, and never used for NVR Web UI login (which stays local Argon2id).
- **RTSP Security Invariant:** Because RTSP URLs embed credentials (`rtsp://admin:secret@192.168.1.50:554/...`), `source_config_enc` is **always encrypted at rest** using `vault.py` (`AES-256-GCM`) and masked (`rtsp://admin:••••••••@192.168.1.50:554/...`) in all `GET /api/cameras` responses, logs, and `audit_log` entries.
- **Unique Constraint Compatibility:** For `rtsp`/`onvif` cameras without a `JAS...` EseeID, `device_id` stores a canonical identifier (`rtsp:<sha256_16>` or `onvif:<mac_or_uuid>`), preserving `UNIQUE(device_id, channel)` cleanly.

---

## 5. LAN Discovery & UI/UX Adaptations (`MKV-Forge` Style)

### 5.1 `+ Add Camera` Sheet — 3 Source Modes
Update the `+ Add Camera` `.ui-sheet` (View 4 in `ui_design_and_layouts.md`) to offer three clean tabs via `.ui-segmented`:

1. **`Import TrueCloud` (4G / Cloud KP2P):** One-time `openapi-dualstack.dvr163.com` `list_v3` import for remote `JAS...` cameras.
2. **`Scan Local LAN` (1-Click Discovery):**
   - Calls `POST /api/cameras/discover-lan` (runs a bounded `3.0s` concurrent `WS-Discovery` ONVIF probe on `UDP 3702` + `SOUP v1.1` probe on `UDP 9014/9015`).
   - Displays discovered LAN devices with IP, Protocol badge (`ONVIF` or `EseeCloud LAN`), Model/Name, and a **`+ Add`** button that prompts only for camera `username` + `password` and auto-populates Main/Sub RTSP URIs.
3. **`Manual Setup`:** Dropdown for `Driver` (`TrueCloud KP2P Cloud` | `Local KP2P LAN` | `ONVIF` | `Generic RTSP`) dynamically displaying only the fields required for that driver, plus a **`Test Stream`** button (`ffprobe` 5s timeout) before saving.

### 5.2 Smart UI Defaults: `[4G Cloud]` vs. `[LAN]` Tiles
- **Header Badge on Live Cards:** Displays `[4G]` (with live KB/s and monthly GB budget bar) on `wan_4g` cameras vs. `[LAN]` (with resolution/fps badge) on local cameras.
- **Profile Defaults:**
  - `wan_4g` cameras default to **`Sub SD`** (`stream=1`) + **`15m HD Auto-Revert`** + **`Pause 15m (App)`** slot-yield button.
  - `lan` cameras default to **`Main HD`** + **Permanent HD** (no 15-minute auto-revert or 4G monthly cap warnings, since local LAN traffic is unmetered).
- **PTZ Controls:** When an `onvif` camera reports PTZ support (or a `kp2p` camera reports `CapabilitySet.ptz === true`), a compact directional D-pad overlay appears on the Live tile.

---

## 6. Phased Rollout

1. **Initial Built-In Registry (Phase 1 Foundation — Implementing Now):**
   - Schema `v2` (`provider_accounts` + `cameras` multi-driver columns), `SqliteProviderAccountRepository`, `CameraProviderRegistry`, **`TrueCloudProviderPlugin`** (`kp2p_cloud`), **`RtspProviderPlugin`** (`rtsp`), and MediaMTX native RTSP pull-path rendering (`source: rtsp://...`, `rtspTransport: tcp`).
2. **Phase 2 (API & Additional Local Plugins):**
   - Expose `GET /api/providers/catalog`, `POST/DELETE /api/providers`, `POST /api/providers/{id}/sync`, and add `local_onvif` (`WS-Discovery` + `OnvifController`), `local_kp2p_lan` (`SOUP v1.1`), and `eseecloud` plugins with zero changes to core recording or UI plumbing.
3. **Phase 3 (UI):**
   - Render the dynamic **Provider Dropdown** & **Settings → Connected Providers** manager, `[LAN]` vs `[4G]` live tile badges, and conditional PTZ / hardware drawer sections.