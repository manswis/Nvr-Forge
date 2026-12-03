# Architectural Review & Risk Analysis: NVR Forge (`NVR-Forge`)

> **Document Status:** Historical Phase 0 Review Notes. All actionable fixes and open Phase 0b spike questions are now tracked in [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) and [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md).
>
> **Summary of Resolutions & Corrections:**
> - **Confirmed & Integrated:** Pure-Python/PyAV MPEG-TS muxer (`MARF + 16` PTS, `MARF + 64` payload), `recordDeleteAfter: 0s` in MediaMTX (Python `retention_reaper.py` sole deletion owner), clean RTSP cycle on `SD ↔ HD` switch, MediaMTX Control API / `pathDefaults`, H.264 compat mode, 4G safeguards, webhook alerts, and `ext4` (no `exFAT`) for SQLite WAL.
> - **Corrected by Phase 0a Analysis:** `P2PK 0x0a` is verified `AES-128-ECB(..., "~!JUAN*&Vision-=")`; `clientV2` `sign=` salt (`9an-ngw$app&*{ts}`) and `openapi-dualstack.dvr163.com` `login_v2`/`list_v3` were extracted from `base.apk`; unconditional `rslave` was removed; and WebRTC/MediaMTX listeners are locked down to `127.0.0.1` + auth.
> - **Still Pending Live Proof (Phase 0b Spike):** Live relay acceptance of non-app client, `apconv`/`amconv` socket topology, `0x11`/`0x12` keepalive vs `timeout=60`, slot eviction (`-40`), bad-password backoff, TLS port `19001`, and H.265 WebRTC browser support.

Overall, the **single-container unified architecture** (`FastAPI + Alpine.js + Embedded MediaMTX + Python asyncio KP2P Bridge`) modeled on **MKV-Forge** is cohesive, lightweight, and well-suited for an always-on Linux homelab. The zero-transcode stream-copy pipeline, capability-probed `IPCam 2.1.0` settings drawer, and external USB mount isolation directly solve the hardest operational problems.

However, cross-referencing your plan against the raw wire captures (`trueview.pcapng`) and MediaMTX/FFmpeg runtime behavior reveals **6 technical traps where the implementation will break** and **5 user pain points** that should be resolved in the design before coding begins.

---

## Part 1: Critical Technical Failure Points (Where Implementation Will Break)

### 1. Undocumented `sign=` MD5 & `P2PK 0x0a` Auth Token Formulas
* **Where the plan breaks:** Section 4.2 assumes `relay_locator.py` (`ngw-cli-4.dvr163.com/address/clientV2?...&sign=<md5>`) and `protocol.py` (`P2PK` command `0x0a` challenge-response) can be built purely from the packet capture.
* **Why it fails:**
  1. The `sign=` query parameter on `ngw-cli-4.dvr163.com` is an MD5 hash of the parameters concatenated with a **hardcoded secret salt** inside the Android app's native library (`libkp2p.so` / `libnetsdk.so`). Without that salt, the relay locator rejects requests with an invalid signature error.
  2. In `Frame 1834` of your capture, `P2PK` command `0x0a` sends two 32-byte hex tokens (`c85f111a...` and `998a2144...` repeated twice). If those tokens are dynamically derived from the server's `0x15` handshake nonce or `apconv` key rather than static credentials, replaying captured hex bytes will fail on subsequent sessions.
* **Architectural Fix:** Add a **Phase 0 prerequisite** to decompile `com.generalcomp.truecloud` (using `jadx` for Java/Kotlin and `ghidra`/`strings` on `libkp2p.so`) to extract the exact `clientV2` MD5 salt and `P2PK 0x0a` token generation algorithm before implementing `relay_locator.py`.

### 2. Single-Pipe `stdin` Multiplexing Trap in `ffmpeg_feeder.py`
* **Where the plan breaks:** Section 7 specifies `ffmpeg_feeder.py` piping unwrapped `H.265` Annex-B + `AAC` ADTS frames into FFmpeg (`-c:v copy -c:a copy -f rtsp`).
* **Why it fails:** FFmpeg cannot read two unframed raw elementary streams (raw H.265 + raw ADTS AAC) from a single `pipe:0` (`stdin`). Passing `-f hevc -i pipe:0` only accepts video; injecting AAC bytes into that pipe corrupts the H.265 bitstream parser, while opening two OS named FIFOs (`pipe_v` and `pipe_a`) in Python `asyncio` frequently deadlocks when one buffer fills before FFmpeg reads the other.
* **Architectural Fix:** Wrap the unwrapped `MARF` H.265 video frames and `AAC1` audio frames into a lightweight **MPEG-TS (`188`-byte packet) muxer** in Python (`~60` lines of pure Python using `MARF` PTS timestamps) and feed `-f mpegts -i pipe:0 -c copy -f rtsp ...` into FFmpeg. MPEG-TS natively multiplexes H.265 + AAC over a single stream with exact audio/video sync.

### 3. MediaMTX `recordDeleteAfter` Will Silently Delete Locked Clips
* **Where the plan breaks:** Section 3 relies on *both* MediaMTX's `recordDeleteAfter: 7d` and a custom Python `Retention Reaper` that skips clips marked `is_locked = 1` in SQLite.
* **Why it fails:** MediaMTX's internal deletion timer runs independently of your SQLite database. At the 168-hour mark, MediaMTX will delete locked `.mp4` files from `/storage` behind the reaper's back, leaving orphaned "Locked" rows in the UI that 404 when played.
* **Architectural Fix:** Set `recordDeleteAfter: 0s` (disabled) in `mediamtx.yml` so MediaMTX **only writes** segments, and make your Python `retention_reaper.py` the sole owner of file deletion, quota enforcement, and `is_locked` exemptions.

### 4. Resolution Switch (`SD ↔ HD`) Corrupting Active MP4 Segments
* **Where the plan breaks:** Section 6.3 allows 1-click toggling between `SD (800×448)` and `HD (2304×1296)` live while recording is active.
* **Why it fails:** Standard `.mp4` containers store a single video track parameter set (`hev1`/`hvc1` VPS/SPS/PPS) in the `moov` header. If the camera switches from `800×448` to `2304×1296` halfway through a 3-minute segment, the second half of the MP4 file will decode as garbled green blocks or crash browser video players.
* **Architectural Fix:** Either:
  * **Option A (Cleanest):** When the user clicks `SD ↔ HD`, send a quick RTSP teardown/reconnect to MediaMTX so MediaMTX immediately closes the current `.mp4` segment at the switch point and starts a clean new `.mp4` with the new resolution's `SPS/PPS` headers.
  * **Option B:** Expose two paths (`cam1_sub` and `cam1_main`) in MediaMTX if the camera firmware supports simultaneous dual-channel streaming (note: on 4G cameras, opening both channels doubles cellular data usage, so **Option A** is safer for 4G SIMs).

### 5. WebRTC ICE Candidate & Reverse-Proxy Failure on Port `7799`
* **Where the plan breaks:** Section 2.2 binds MediaMTX to `127.0.0.1` and reverse-proxies WebRTC WHEP signaling through FastAPI on port `7799`.
* **Why it fails:**
  1. Even if HTTP WHEP signaling is proxied through FastAPI `:7799`, WebRTC media still negotiates ICE UDP/TCP candidates (`:8555`). If MediaMTX is bound to `127.0.0.1`, it advertises `127.0.0.1` in the SDP answer—causing every LAN and Tailscale client to fail ICE connection with a black video box.
  2. Proxying long-lived HLS/SSE/WHEP connections through Uvicorn without explicit worker/timeout tuning can starve REST API requests.
* **Architectural Fix:** Configure MediaMTX with `webrtcAddress: :8889`, `webrtcLocalUDPAddress: :8555`, and dynamically populate `webrtcAdditionalHosts` with the host's LAN IP and Tailscale IP (`100.x.y.z`) in `mediamtx_manager.py`, while routing WebRTC UDP/TCP `:8555` directly in `docker-compose.yml`.

### 6. Docker Bind-Mount Stale Handles & `exFAT` SQLite Corruption
* **Where the plan breaks:** Section 2 suggests `exFAT` for cross-OS USB drives and standard Docker bind mounts (`/mnt/nvr_usb/nvr_data:/storage`).
* **Why it fails:**
  1. **SQLite WAL on `exFAT`:** SQLite's Write-Ahead Logging (`-wal` and `-shm`) requires POSIX byte-range file locking and shared memory mapping (`mmap`), which `exFAT` does not support—causing immediate `database is locked` or disk I/O corruption errors.
  2. **USB Disconnect / Remount:** If a USB 3.0 cable bumps or Linux USB autosuspend resets the drive, the host remounts `/mnt/nvr_usb`, while the running Docker container retains a stale mount reference (`EIO`) until restarted.
* **Architectural Fix:** Require **`ext4`** (Linux) or **`APFS`** (macOS) for the USB drive (never `exFAT`), disable USB autosuspend via udev rules on the host, and configure `bind-propagation: rslave` on the `/storage` volume mount in `docker-compose.yml`.

---

## Part 2: User Pain Points (And How to Solve Them Upfront)

### 1. The Hidden Device Password Problem During Camera Setup
* **The Pain Point:** In the packet capture, Camera 1's auto-generated device password was `<REDACTED_DEVICE_PASSWORD>` (now scrubbed; rotate on device if exposed). TrueCloud auto-generates random device passwords during QR-code pairing and **never shows them in the mobile app**. If a user wants to add a camera in your Web UI (`JAS...` ID + password), they won't know their camera's password unless they run `tcpdump`, import from TrueCloud (`list_v3`), or factory-reset the camera.
* **Solution:** Elevate **TrueCloud Account Import** (`tokens.dvr163.com` + `openapi-dualstack.dvr163.com`) from a Phase B afterthought to a **1-click "Import Cameras from TrueCloud" wizard** in the `+ Add Camera` modal. Using their regular TrueCloud phone/email + password once during setup automatically pulls all bound `JAS...` IDs, camera names, and device passwords into local storage—while keeping Web UI login itself disabled (`No Auth`) by default.

### 2. Black Screen on Live View in Desktop Browsers (HEVC WebRTC Support)
* **The Pain Point:** Both cameras stream **H.265 (HEVC)**. While Safari, iOS, and modern Windows/macOS Chrome with hardware GPU decode play HEVC WebRTC natively, **Chrome on Linux, Firefox, and older laptops** cannot decode HEVC inside WebRTC—leaving the user staring at a black box with working audio.
* **Solution:**
  * Detect HEVC WebRTC capability in `player.js` (`RTCRtpReceiver.getCapabilities('video')`).
  * Display a clear `HEVC Not Supported by Browser` badge with a 1-click **`Enable Live H.264 Compatibility`** toggle that spawns an on-demand FFmpeg H.264 transcode *only while that browser tab is actively watching* (0% CPU when no browser is open, while still recording native H.265 untouched).

### 3. 4G SIM "Slot Wars" & Accidental Data Overages
* **The Pain Point:**
  1. Budget 4G cameras (`T18185-A` / `EC800E`) limit concurrent relay streams (`LIVE_RSP result=-40`). If your NVR is streaming 24/7 and you open the TrueCloud mobile app to check something, they may kick each other off in a reconnect loop, burning cellular handshake data.
  2. Leaving a camera on `HD (2304×1296)` over a 4G SIM consumes `~10–15 GB/day` (`~400 GB/month` per camera), easily exhausting prepaid cellular plans.
* **Solution:**
  * Make the **HD → SD Auto-Revert Timer** (`15 min` default) enabled by default whenever switching to HD, with an explicit `"Keep HD Permanently"` confirmation warning showing estimated monthly GB usage.
  * Add a **`Pause 15m (Mobile App)`** quick-action button on each camera card so you can cleanly yield the camera's relay slot whenever you need to use the vendor app.
  * Add a **Monthly 4G Data Cap (GB)** circuit-breaker per camera that automatically pauses recording and alerts you if cellular usage approaches your SIM limit.

### 4. Camera 1 Recording Drops Whenever Camera 2 Settings Change
* **The Pain Point:** Section 7 specifies `mediamtx_manager.py` regenerating `mediamtx.yml` and restarting/reloading MediaMTX whenever cameras or settings change. Restarting MediaMTX severs active RTSP feeds for *all* cameras, cutting short their 3-minute MP4 segments.
* **Solution:** Enable MediaMTX's local Control API (`api: yes`, `apiAddress: 127.0.0.1:9997`) and use `PATCH /v3/config/paths/patch/{name}` and `POST /v3/config/paths/add/{name}` to add, edit, or remove individual cameras **hot with zero interruption** to other active camera recordings.

### 5. "Silent Death" of Recordings (Not Knowing a Camera Stopped Recording)
* **The Pain Point:** If a 4G SIM runs out of data, a relay node changes behavior, or the USB drive fills up/disconnects, the user typically doesn't discover the gap until days later when they actually need footage.
* **Solution:** Add a lightweight **Webhook Alerting** card under *Settings → Storage & System* supporting generic JSON webhooks (`ntfy.sh`, Telegram, Discord, Home Assistant) that fires when a camera stays offline for `> 5 minutes`, USB free space drops below the floor, or the USB sentinel check fails.

---

## Part 3: Recommended Amendments Before Coding Starts

| Plan Section | Amendment to Apply |
| :--- | :--- |
| **Section 2.2 & 7 (`ffmpeg_feeder.py`)** | Mux unwrapped `MARF` H.265 + `AAC1` frames into an in-memory **MPEG-TS** byte stream before piping to FFmpeg (`-f mpegts -i pipe:0 -c copy -f rtsp ...`). |
| **Section 2 & 3 (`mediamtx_manager.py`)** | Set `recordDeleteAfter: 0s` in MediaMTX (let `retention_reaper.py` handle all deletion + `is_locked` exemptions); use MediaMTX Control API (`127.0.0.1:9997`) for zero-downtime per-camera path updates; set `webrtcAdditionalHosts` for LAN/Tailscale ICE. |
| **Section 2 (USB Mount)** | Mandate `ext4` (Linux) or `APFS` (macOS)—explicitly forbid `exFAT` for SQLite WAL; add `bind-propagation: rslave` to `/storage` in `docker-compose.yml`. |
| **Section 4.2 (Phase 0)** | Extract `clientV2` MD5 salt and `P2PK 0x0a` challenge-response logic from the TrueCloud APK (`libkp2p.so`) before implementing `relay_locator.py`. |
| **Section 5 & 6.3 (Onboarding & Live)** | Include 1-click **Import from TrueCloud Account** in the `+ Add Camera` sheet (to auto-fill hidden device passwords), add a **`Pause 15m`** button for mobile app coexistence, and add an on-demand **Live H.264 Compat** toggle for non-HEVC browsers. |