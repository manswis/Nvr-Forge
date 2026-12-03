# NVR Forge (`NVR-Forge`) — Initial Homelab Architecture Brief

> **Status Note (Archived Initial Brief):** This initial note is kept for historical context only. The authoritative engineering plan and ADRs live in [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md), and the wire/APK specification lives in [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md).

## 1. Executive Summary & Recommended Homelab Path

The cleanest path for an always-on Linux `x86_64` homelab server is a **single unified Docker container** (modeled on **MKV-Forge**) backed by a dedicated **external USB 3.0 drive**:

1. **Zero Internal Drive Wear:** All continuous video writes, SQLite WAL database logs, and 3-minute MP4 segments are routed directly to an external `ext4` USB 3.0 drive (`/mnt/nvr_usb/nvr_data`), keeping your homelab server's internal OS SSD untouched.
2. **Unified Web UI & KP2P Bridge (`:7799`):** A single FastAPI + Alpine.js + Tailwind CSS container (with embedded MediaMTX + FFmpeg) lets you view live WebRTC/HLS streams on the Home screen, add/edit any number of `JAS...` cameras (manually or via TrueCloud `openapi-dualstack.dvr163.com` import), toggle SD (`stream=1`) vs. HD (`stream=0`), configure TrueCloud `IPCam 2.1.0` camera settings, and browse/play/ZIP-download 3-minute MP4 clips—without FileBrowser or separate containers.
3. **Zero-Gap Recording & Customizable 7-Day Rotation:** MediaMTX ingests the MPEG-TS-muxed H.265/AAC stream from the Python KP2P bridge, cuts keyframe-aligned **3-minute MP4 files** (customizable), and sets `recordDeleteAfter: 0s` so the Python Retention Reaper owns deletion (customizable days, storage quotas, and `is_locked` clip protection).

### End-to-End Homelab Architecture

```text
┌─────────────────────────┐      4G LTE WAN      ┌────────────────────────────────────┐
│  Remote Trueview Cams   │ ───────────────────▶ │  Juancloud / Trueview Relay Node   │
│  (T18185-A / EC800E)    │   Persistent Tunnel  │  (*.kp2p.dvr163.com : TCP 19999)   │
└─────────────────────────┘                      └─────────────────┬──────────────────┘
                                                                   │ WebSocket (Binary 0x82)
                                                                   ▼
┌─────────────────────────────────────────────────────────────────────────────────────┐
│ Always-On Linux Homelab Server (Single Unified Container + Tailscale VPN)           │
│                                                                                     │
│  ┌───────────────────────────────────────────────────────────────────────────────┐  │
│  │  nvr-forge (:7799 Web/API/Player/ZIP + :8555 WebRTC ICE)                      │  │
│  │  • Python asyncio KP2P Bridge (ngw-cli-4 + MPEG-TS muxer + IPCam 2.1.0 RPC)   │  │
│  │  • Embedded MediaMTX (RTSP :8554, Control API :9997, cuts 3-min MP4s -c copy) │  │
│  │  • MKV-Forge-style SPA: Live Home View, Recordings/ZIP, Telemetry, Settings   │  │
│  │  • Retention Reaper (7d default, customizable days/quotas, preserves locked)  │  │
│  └──────────────────────────────────────────────────────────────┬────────────────┘  │
│                                                                 │ Writes to USB     │
│                                                                 ▼                   │
│                                                ┌─────────────────────────────────┐  │
│                                                │ External USB 3.0 Drive (ext4)   │  │
│                                                │ (/mnt/nvr_usb/nvr_data)         │  │
│                                                └─────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. External USB Drive Setup (Protecting Your Internal Drive)

Continuous 24/7 video recording writes **960 files per day** (`480` 3-minute clips/day per camera × 2 cameras, totaling `6,720` files per 7 days). Routing this traffic to an external USB 3.0 drive isolates write wear and makes storage expansion effortless.

### Hardware Selection Advice

* **Best Choice — 3.5" or 2.5" HDD in a USB 3.0 Enclosure (or Portable External HDD, 500 GB–2 TB):** Spinning hard drives have no flash write-cycle limit, making them immune to 24/7 surveillance wear, and cost very little per gigabyte.
* **Second Choice — High-Endurance External NVMe/SATA SSD (e.g., Samsung T7, Crucial X9, 500 GB+):** Silent and fast; a 500 GB SSD holds ~160 GB of 7-day HD footage with ample wear-leveling headroom.
* **Avoid USB Thumb Drives / Flash Sticks:** Standard USB flash sticks lack wear-leveling controllers and typically fail within weeks under continuous video writes.

### Mount & Fail-Safe Configuration

1. **Format & Mount Persistently:**
   * **Linux Homelab:** Format as **`ext4`** (required for SQLite WAL `-wal`/`-shm` locking—**never use `exFAT` or `NTFS`** for `/app/data`), mount via `/etc/fstab` using the drive's `UUID` at `/mnt/nvr_usb` with `nofail`, and disable USB autosuspend via `udev`.
   * **macOS Dev/Testing:** Format as `APFS` (never `exFAT` for SQLite WAL) named `NVR_USB`, mounting at `/Volumes/NVR_USB`.
2. **Prevent Accidental Root Disk Writes:**
   * Store `data/` (`nvr.db`, `config.json`, `mediamtx.yml`) and `recordings/` all on the USB drive (`/mnt/nvr_usb/nvr_data/`), along with a `.nvr_usb_mounted` sentinel.
   * `entrypoint.sh` and `usb_guard.py` verify the POSIX filesystem type and USB sentinel before starting any recorder, refusing to write to the internal OS disk if the USB drive is disconnected.

---

## 3. Unified Web Interface (`http://<server-ip>:7799`)

Instead of three separate UIs (`:8080`, `:8889`, `:8081`), a single **MKV-Forge-inspired** web interface serves everything over your LAN and **Tailscale**:

### 1. Live Home View (`/`)
* **Multi-Camera Live Grid:** Low-latency WebRTC previews (with MSE/HLS fallback and optional on-demand H.264 browser compatibility mode) + audio (`AAC`).
* **Per-Camera Controls:** 1-click **SD (`stream=1`) ↔ HD (`stream=0`)** toggle (with 15-min auto-revert to protect 4G SIM data), **Record / Pause / Pause 15m (App)**, **Retry Now** for offline cameras, **Snapshot**, and **Hardware Settings (`⚙`)** (`IPCam 2.1.0`).
* **Dynamic Fleet Scaling:** Add/edit/remove cameras anytime manually or via **1-Click Import from TrueCloud**.

### 2. Recordings, Timeline & ZIP Download
* **24-Hour Timeline & Chronological List:** Browse by camera and date (`cam1/2026-12-03/`), play 3-minute MP4 clips in-browser, **Lock/Star** clips to exempt them from 7-day rotation, and download single MP4s or multi-selected **`.zip`** archives.

### 3. Telemetry & Settings
* **4G SIM & USB Health:** Live ingest `kbps`, daily/monthly GB estimates, USB capacity breakdown, webhook alerts, customizable segment duration (`3m` default) & retention (`7d` default + GB quotas), Dark/Light/System themes, and 6 accent colors.

---

## 4. Existing Open-Source Projects: Reuse vs. Custom Bridge

There is **no single turnkey open-source project** that connects to remote 4G `JAS...` EseeIDs over `ngw-cli-4.dvr163.com` and WebSocket port `19999` out of the box—existing projects target local LAN camera IPs. Combining existing tools avoids reinventing the NVR core:

| Component | Project / Tool | Role in Your Homelab |
| :--- | :--- | :--- |
| **Protocol Reference** | **`dooxlait/hiseeu-kp2p`** (MIT) | Documents Juancloud's `0xABBCCDDE` / `P2PK` binary handshake, AES-128-ECB `0x0a` auth, `0x1e` live stream tuple, and `MARF` H.265/AAC unwrapping. Our Python `asyncio` bridge adapts this for `ngw-cli-4.dvr163.com` + WebSockets (`ws://...:19999`) and adds `MPEG-TS` muxing + `IPCam 2.1.0` controls. |
| **NVR & Streaming Core** | **`bluenviron/mediamtx`** (MIT) | Embedded inside the container. Handles H.265/AAC RTSP ingest (`:8554`), hot path updates via Control API (`:9997`), keyframe-aligned **3-minute MP4 segmentation**, and WebRTC/HLS live playback (`recordDeleteAfter: 0s`, letting Python `retention_reaper.py` manage 7-day + locked-clip deletion). |
| **UI & App Architecture** | **`manswis/Mkv-Forge`** (MIT) | Architectural blueprint for the single-container FastAPI + Alpine.js + Tailwind CSS v3.4.17 UI, semantic Dark/Light tokens, responsive sidebar/bottom-bar chrome, and sectioned Settings modal. |
| **Remote Access** | **`Tailscale`** | Free personal mesh VPN so you can open `:7799` (and WebRTC `:8555`) from your phone anywhere without opening router firewall ports. |

---

## 5. Technical Findings from Network Capture

Analysis of `trueview.pcapng` confirmed that the TrueCloud Android app (`com.generalcomp.truecloud`) is a white-label OEM client built on the **Juancloud / EseeCloud** (`*.dvr163.com`) platform.

### Discovered Hardware & Stream Profile

| Attribute | Camera 1 Details | Camera 2 Details | Notes |
| :--- | :--- | :--- | :--- |
| **Cloud ID (`eseeid`)** | `JAS5D86233744713` | `JAS5D86116915405` | Unique device identifier used for cloud/P2P lookup |
| **Relay Lookup ID (`id`)** | `6233744713` | `6116915405` | 10-digit numeric suffix passed to relay locator |
| **Numeric Session UID (`sid`)** | `657328313` (ephemeral per `clientV2` call) | `657332157` / `530722337` (ephemeral) | 32-bit integer dynamically assigned on each `clientV2` lookup |
| **Hardware Model** | `T18185-A` (`C3-Q-APS-4G`) | Same platform | OEM firmware `4.6.24.5` (`QUszOTE4QVYxMDBfQzNfV0lGSTY=` → `AK3918AV100_C3_WIFI6`) |
| **Network Uplink** | 4G LTE (`Quectel EC800E`) | 4G LTE | Operates behind carrier CGNAT (`forcetcp: 1`) |
| **On-Camera SD Card** | `no_tfcard` | Offline in 2nd capture (`ecode=-1003`) | Local USB NVR provides primary recording |
| **Main Stream (`stream=0`)** | `$2304 \times 1296$` (3MP), HEVC | Same capability | High-definition stream (`~800–1,000 kbps`) |
| **Sub Stream (`stream=1`)** | `$800 \times 448$`, HEVC (`15 fps`) | Same capability | Low-bandwidth stream (`~200 kbps`) — default 24/7 recording profile |
| **Audio Codec** | `AAC1` (ADTS, `$8000\text{ Hz}$`) | `AAC1` | Interleaved alongside video frames; unencrypted |
| **Stream Encryption** | **None (Plaintext Annex-B)** | **None** | Video NAL units and AAC frames are transmitted unencrypted |

---

## 6. Authentication & Protocol Walkthrough

### Two-Tier Login Architecture (Why Cloud Account Login Is Optional)

1. **Tier A — Cloud Account Login (`HTTPS` / `TLS 1.3` to `openapi-dualstack.dvr163.com:443`):**
   * Verified from `base.apk`: `GET /nonce?method=get` → `POST /user/user` (`method=login_v2`, `app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T`, `verifyMixStr=Japass^2>.j`) → `GET /device/device?method=list_v3` returns all bound `JAS...` IDs, nicknames, and device passwords (`AES-128-CBC` decrypted if `monopoly=1`). *(Note: `tokens.dvr163.com` is used only for Aliyun log STS, not user login.)*
   * **Optional by Design:** You can run in **No Auth** mode initially by entering camera IDs and passwords manually, or link your TrueCloud account in Settings for 1-click camera import and optional UI authentication.
2. **Tier B — Relay Locator & Device Stream Login (`HTTP` + `WebSocket` Plaintext):**
   * Both relay discovery and camera authentication happen in plaintext and were verified across `trueview.pcapng`, `trueview_login_live_stream.pcapng`, and `libIOTLink.so`.

### Step-by-Step Connection Flow

1. **Dynamic Relay Lookup (`HTTP GET` to `ngw-cli-4.dvr163.com`):**
   * Queries `/address/clientV2?id=<10_digit_id>&ch_count=4&extconv=3&timestamp=<unix>&sign=<md5>&r=<rand>` (`User-Agent: KP2P`), using verified `link_ngw_sign4app` (`9an-ngw$app&*{ts}`).
   * Returns JSON containing the camera's active regional Oracle Cloud relay `ipv4` (e.g., `161.118.184.0` or `80.225.228.13`), `tcpport` (`19000`/`19999`), ephemeral `sid`, control key `apconv`, and media key `amconv` (`apconv + 7688`).
   * **Note:** `clientV2` still returns `200 OK` when a camera is offline.
2. **WebSocket Upgrade & Offline Probe (`TCP : 19999`):**
   * Connects to `ws://<ipv4>:19999/index.html?key=<amconv>&version=2&timeout=60&TEST=true` with header `clientid: <amconv>`.
   * Relay probe (`cmd 0x2d`) returns `cmd 0x10 ecode=0` when online, or **`cmd 0x10 ecode=-1003` + `cmd 0x16 ecode=-381`** when the camera is offline.
3. **5-Step Binary Handshake (`WebSocket opcode 0x02`, `0xABBCCDDE` framing):**
   * **Cmd `0x24` $\rightarrow$ `0x25`:** Binds the WebSocket to the camera's 32-bit little-endian `sid`.
   * **Cmd `0x14` $\rightarrow$ `0x15`:** Exchanges protocol capability version (`25.2`).
   * **Cmd `0x2b` (`P2PK 0x0a` $\rightarrow$ `0x0b`):** Authenticates using `AES-128-ECB` (`~!JUAN*&Vision-=`) over zero-padded 32-byte username and password blocks.
   * **Cmd `0x11` $\rightarrow$ `0x12`:** Registers the 10-digit numeric camera ID (`6233744713`) null-padded to 96 bytes.
   * **Cmd `0x13` + `0x2b` (`P2PK 0x1e` $\rightarrow$ `0x1f`):** Opens live media `(channel=0, stream=0 [HD] | 1 [SD], action=2 [OPEN] | 1 [CLOSE])`, and queries/updates camera hardware settings via `CMD_SETUP` (`0x50`/`0x51`) `IPCam 2.1.0` JSON RPC.
4. **Real-Time `MARF` Frame Unwrapping (`MARF + 64`):**
   * Strips the 32-byte `0xABBCCDDE` header (`cmd 0x13`) and optional 36-byte `NARF` wrapper, reads `frame_len` at `MARF + 12` and Unix epoch ms `pts_ms` at `MARF + 16`, extracts raw H.265 Annex-B / ADTS `AAC1` starting at **`MARF + 64`** (not `+68`), muxes into 188-byte MPEG-TS, and pipes into FFmpeg → MediaMTX (`-c copy`).

---

## 7. Storage Capacity & 4G SIM Data Budgeting

Because both cameras stream over 4G LTE modems (`Quectel EC800E`), stream profile selection governs both USB drive capacity and cellular data usage:

| Stream Profile | Bitrate (Approx.) | Size per 3-Min Clip | 7-Day USB Storage (2 Cams) | Monthly 4G SIM Data (2 Cams) |
| :--- | :--- | :--- | :--- | :--- |
| **Sub-Stream (`stream=1`, `$800 \times 448$`)** | `~200 kbps` | `~5.4 MB` | **`~36 GB`** (`6,720` files) | `~156 GB / month` (`~78 GB/cam`) *(Default)* |
| **Main Stream (`stream=0`, `$2304 \times 1296$`)** | `~900 kbps` | `~24.3 MB` | **`~163 GB`** (`6,720` files) | `~700 GB / month` (`~350 GB/cam`) |

* **Recommended USB Drive Size:** A **500 GB** (or **1 TB**) external USB 3.0 drive (`ext4`) comfortably holds 7 days of footage for both cameras with ample free space for filesystem health.
* **4G Data Tip:** Keep **Sub-Stream (`stream=1`)** for 24/7 recording (`~2.6 GB/day` per camera) and toggle **Main Stream (`stream=0`)** on demand with the 15-minute auto-revert timer.

---

## 8. Next Step — Execution Plan & Protocol Reference

See [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) for the full phased build plan (Phases 1–5, UI specs, and test suite) and [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md) for the complete byte-level protocol reference. *(Once live streaming is verified, delete raw `.pcapng` / `.apk` artifacts from disk so session tokens aren't retained.)*