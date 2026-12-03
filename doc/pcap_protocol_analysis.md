# TrueCloud (`com.generalcomp.truecloud`) Wire & APK Protocol Reference

> **Verified Sources:**
> - [trueview.pcapng](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/trueview.pcapng) (`32.12s`, Cam 1 online live stream)
> - [trueview_login_live_stream.pcapng](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/trueview_login_live_stream.pcapng) (Cam 1 HD/SD switching & `TimeSync` write + Cam 2 offline retry cycle)
> - [base.apk](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/base.apk) (`com.generalcomp.truecloud` v3.7.3 — `libIOTLink.so`, `libencrypt.so`, `classes3/5/6.dex`, `JAODMConfigInfo.json`)
> - **OEM Platform:** **Juancloud / EseeCloud** (`*.dvr163.com` — *Guangdong Jiu'an Intelligent Technology Co., Ltd.*)  
> - **Observed Camera Hardware:** Model `T18185-A` (`C3-Q-APS-4G`), Anyka `AK3918AV100` SoC, Firmware `4.6.24.5`, Quectel `EC800E` 4G LTE Modem

---

## 1. Network Actors & Endpoints

| Role | Hostname / Identifier | Observed IPs & Ports | Transport | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Cloud Auth & Device API** | `openapi-dualstack.dvr163.com` | `47.88.12.166:443` | HTTPS (TLS 1.3) | User login (`login_v2`), nonce, and bound camera list (`list_v3`) |
| **P2P Mapping Server** | `pm-dualstack.dvr163.com` | `47.251.245.231:443` | HTTPS (TLS 1.3) | P2P hole-punching & push node mapping |
| **4G IoT / SIM API** | `iot-dualstack.dvr163.com` | `:443` | HTTPS (TLS 1.3) | Cellular SIM / traffic balance queries |
| **Cloud Telemetry** | `ambari.dvr163.com` | `8.210.113.47:443` | HTTPS (TLS 1.3) | App analytics / event reporting |
| **Aliyun Log STS** | `tokens.dvr163.com` | `47.77.215.195:443` | HTTPS (TLS 1.3) | STS tokens for Aliyun diagnostic log upload (`AliLogClientHelper` — **not** user login) |
| **Firmware OTA API** | `update.dvr163.com` | `:8088` / `:443` | HTTPS | Firmware version checks |
| **Relay Locator API** | `ngw-cli-4.dvr163.com` | `47.251.143.58:80` | HTTP `80` (Plaintext) | Resolves regional relay IP, ports, `sid`, and `apconv`/`amconv` keys |
| **Cam 1 Relay Nodes** | `80-225-228-13.kp2p.dvr163.com`<br>`161-118-184-0.kp2p.dvr163.com`<br>`161-118-183-133.kp2p.dvr163.com` | `:19000 / :19999` | TCP WebSocket (`ws://`) | Oracle Cloud relays carrying Cam 1 control & live H.265/AAC media |
| **Cam 2 Relay Node** | `172-236-152-221.kp2p.dvr163.com` | `:19000 / :19999` | TCP WebSocket (`ws://`) | Relay node assigned to Cam 2 (`6116915405`) |
| **STUN Server** | Juancloud STUN | `14.17.121.21:3478` | UDP `3478` | NAT traversal probe (skipped for media because `forcetcp: 1`) |

---

## 2. Stage-by-Stage Protocol Specification

### Stage 1: Local LAN Discovery (`SOUP v1.1` over UDP `9014` / `9015`)

Before cloud relay resolution, the client broadcasts on `255.255.255.255`:
1. **JSON Search Broadcast (UDP `9015`):**
   ```text
   dc f1 23 37 ... {"version": "1.0","method": "search","uid": "","ticket": 282021}
   ```
2. **Targeted EseeID XML Broadcast (UDP `9014`):**
   ```xml
   <SOUP version="1.1"><Discover eseeid="JAS5D86233744713"  remote_playback="" remote_setup=""/>
   </SOUP>
   ```
   *(LAN-accessible Juan/EseeCloud devices also support direct local WebSocket streaming on port `10000` using `d9ffcc02...` opening magic + `cefaeffe` 8-byte ARQ prefix, as documented in `dooxlait/hiseeu-kp2p`.)*

---

### Stage 2: TrueCloud Account Login & Device List (`openapi-dualstack.dvr163.com:443`)

Extracted from `base.apk` (`VRCamOpenApi`, `EseeUserApi`, `EseeDeviceApi`, `NonceInterceptor`, `EncryptionUtil`, `DeviceTool`, `JAODMConfigInfo.json`):

1. **Constants for `com.generalcomp.truecloud`:**
   - `host`: `https://openapi-dualstack.dvr163.com:443`
   - `app_bundle` / `real_bundle`: `"om9Adm4SojoVcz4Pdj0Ncz0T"`
   - `verifyMixStr`: `"Japass^2>.j"` (`SERVER_SIGN_KEYS[4] ^ 0x03` in `libencrypt.so`)
2. **Step 1 — Fetch Nonce (`GET /nonce?method=get`):**
   - Returns JSON `{ "nonce": "<str>", "request_id": "<str>" }`.
3. **Step 2 — Compute `verify` (`NonceInterceptor` + `confuse_perform`):**
   - Concatenate `nonce.upper() + "Japass^2>.j" + confusion_esee_id.upper() + request_id.upper()` (for login, `confusion_esee_id` is the `user` string or `""`) and take lowercase 32-char hex `md5`.
   - Attach `request_id` and `verify` to form/query params.
4. **Step 3 — User Login (`POST /user/user`):**
   - **Query:** `app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T`
   - **Form:**
     - `method`: `"login_v2"`
     - `user`: `<email_or_phone>`
     - `password`: lowercase hex `md5(plaintext_password)`
     - `real_bundle`: `"om9Adm4SojoVcz4Pdj0Ncz0T"`
     - `phone_imei`: `<device_uuid>`
     - `phone_type`: `"NVRForge"`
     - `request_id`, `verify`
   - **Response (`LoginUserInfo`):** `access_token`, `refresh_token`, `esee_user`, `nickname`, `email`, `mobile`, `expires_in`.
5. **Step 4 — Fetch Bound Cameras (`GET /device/device`):**
   - **Query:** `access_token=<token>&no_status=&method=list_v3&share=&app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T`
   - **Response (`DeviceListInfo`):** `{ "count": N, "list": [ ... ] }`, where each `DeviceInfo` contains:
     `eseeid`, `nickname`, `device_user`, `device_password`, `monopoly`, `channel_count`, `devicetype`, `status`.
   - **Device Password Decryption (`TaskRequestDeviceList` + `DeviceTool.calcDevicePassword`):**
     - If `monopoly == "1"`, `device_password` is Base64 `AES-128-CBC` (PKCS5/7 padding) with `key = b"JA*%abDef!EeHJa("` and `iv = b"0392039203920300"` (or `md5(eseeid + "JAE&.^F12")` fallback).
     - Otherwise `device_password` is returned ready for KP2P device auth.

---

### Stage 3: Dynamic Relay Lookup (`ngw-cli-4.dvr163.com/address/clientV2`)

#### Request & Verified `sign=` MD5 Formula (`libIOTLink.so` → `link_ngw_sign4app`)
```http
GET /address/clientV2?id=<10_digit_id>&ch_count=4&extconv=3&timestamp=<unix_sec>&sign=<md5>&r=<rand_uint32> HTTP/1.1
Host: ngw-cli-4.dvr163.com
User-Agent: KP2P
Connection: close
```
Verified **6/6** against both `.pcapng` captures:
```python
def ngw_sign(dev_id: str, ch_count: int, extconv: int, r: int, timestamp: int) -> str:
    q = f"CH_COUNT={ch_count}&EXTCONV={extconv}&ID={dev_id}&R={r}&TIMESTAMP={timestamp}"
    sign1 = hashlib.md5(q.encode("ascii")).hexdigest()
    offset = timestamp % 10
    length = ((timestamp // 10) % 10) + 1
    payload = f"{sign1[offset : offset + length]}9an-ngw$app&*{timestamp}"
    return hashlib.md5(payload.encode("ascii")).hexdigest()
```

#### Response JSON & Key Fields
```json
{
  "ipv4": "161.118.184.0",
  "ipv6": "2603:c021:4002:c701:0:625c:c9c7:9fc0",
  "udpport": "19000",
  "tcpport": "19000",
  "sslport": 19001,
  "apconv": 523936411,
  "adconv": 523940255,
  "amconv": 523944099,
  "stun": { "ipv4": "14.17.121.21", "ipv6": "::1", "port": "3478" },
  "sid": 657328313,
  "random": "282022596",
  "extconv": [523947943, 523951787, 523955631],
  "double_channel": 0,
  "forcetcp": 1
}
```
* **Important:** `clientV2` still returns HTTP `200 OK` with a relay IP and fresh `sid`/`apconv`/`amconv` **even when the target camera is offline**.
* **Channel Keys (`apconv`, `adconv`, `amconv`):** Always read `amconv` (media stream key) and `apconv` (control key) directly from the `clientV2` JSON response rather than deriving `amconv` arithmetically.
* **`sslport: 19001` (Untested TLS):** `clientV2` returns `sslport: 19001` alongside `tcpport: 19000`. Phase 0b spike will test whether the relay speaks the same WebSocket/KP2P framing over TLS (`wss://<ipv4>:19001`) to encrypt the camera-to-NVR leg.
* **`forcetcp: 1`:** Carrier-grade NAT (4G LTE); skip UDP hole-punching and connect over TCP WebSocket.

---

### Stage 4: WebSocket Tunnel, Handshake & Offline Detection (`TCP :19999`)

#### 1. HTTP WebSocket Upgrade
```http
GET /index.html?key=<amconv_or_apconv>&version=2&timeout=60&TEST=true HTTP/1.1
Host: <dash-ip>.kp2p.dvr163.com
Origin: http://<ipv4>
Upgrade: websocket
Connection: Upgrade
Sec-WebSocket-Version: 13
clientid: <amconv_or_apconv>
```
Server replies `HTTP/1.1 101 Switching Protocols` (`WebSocket-Server: uWebSockets`).

#### 2. Outer `0xABBCCDDE` Header (`32 Bytes`, Little-Endian)
| Offset | Size | Field | Notes |
| :--- | :--- | :--- | :--- |
| `0x00` | `4 B` | `magic` | `ab bc cd de` |
| `0x04` | `4 B` | `cmd` | `0x2d`/`0x10`/`0x16` probe, `0x24`/`0x25` bind, `0x14`/`0x15` hello, `0x11`/`0x12` ID, `0x2b` P2PK RPC, `0x13` media |
| `0x08` | `4 B` | `version` | `1` |
| `0x0C` | `4 B` | `seq` | Rolling transaction ID |
| `0x10` | `4 B` | `sid` | Camera session UID (`uint32` LE, e.g. `0x272e08b9`) |
| `0x14` | `4 B` | `reserved` | `0` |
| `0x18` | `4 B` | `ecode` | `int32` (`0` = OK, `-1003` / `-381` = offline) |
| `0x1C` | `4 B` | `payload_len` | Byte length following `0x20` |

#### 3. Inner `P2PK` Header (`24 Bytes`, Little-Endian)
| Offset | Size | Field | Notes |
| :--- | :--- | :--- | :--- |
| `0x00` | `4 B` | `magic` | `0x4b503250` (`"P2PK"`) |
| `0x04` | `4 B` | `version` | `1` |
| `0x08` | `4 B` | `req_id` | Request counter |
| `0x0C` | `4 B` | `cmd` | `0x0a`/`0x0b` Auth, `0x1e`/`0x1f` Live, `0x20`/`0x21` PTZ, `0x50`/`0x51` & `0x96`/`0x97` Setup |
| `0x10` | `4 B` | `result` | `int32` (`0` = OK, `-40` = busy slot, `-70` = unsupported node) |
| `0x14` | `4 B` | `payload_len` | Byte length after 24-byte header |

#### 4. Online vs. Offline Detection & Session Handshake Sequence
1. **Relay Probe (`cmd=0x2d` → `0x10` / `0x16`) [Captured in `trueview_login_live_stream.pcapng`]:**
   - Client sends `0x2d` (`40 B` payload: `uint32 0`, `uint32 conv_key`, 10-digit ID zero-padded to 32 bytes).
   - **Online (`6233744713`):** Relay replies `cmd=0x10` with **`ecode=0`**.
   - **Offline (`6116915405`):** Relay replies **`cmd=0x10` with `ecode=-1003`** followed by **`cmd=0x16` with `ecode=-381`**, and closes. *(Client must NOT start FFmpeg or create empty `.mp4` files; back off with exponential jitter.)*
2. **Bind & Version Hello:**
   - `C→S` `0x24` (`sid`) → `S→C` `0x25` (`ecode=0`).
   - `C→S` `0x14` (`0x10`) → `S→C` `0x15` (`"25.2"` or `"118..."` ASCII).
3. **`P2PK 0x0a` → `0x0b` Authentication (`64 Bytes`) — Capture-Verified:**
   - Payload = `AES-128-ECB(username_32B_zero_padded) + AES-128-ECB(password_32B_zero_padded)` using fixed key **`~!JUAN*&Vision-=`** (NoPadding).
   - Verified byte-for-byte against `Frame 1834` in `trueview.pcapng`: `admin` encrypts to `c85f111a922abe0691cc43859ab119f3998a2144ca6a3e9306197b414157bbbd`.
4. **Device ID Registration & Keepalive (`0x11` → `0x12`):**
   - `0x11` sends 10-digit ID ASCII null-padded to `96` bytes (`0x60`). Relay replies `0x12` (`ecode=0`, `16 B`).
   - **Observed Cloud-Relay Heartbeat (`trueview_login_live_stream.pcapng`):** The Android client repeated `cmd=0x11` (`96 B`) → `cmd=0x12` (`16 B`) every `~10s` (`timeout=60` in WebSocket URL), whereas `cmd=0x17`/`0x18` (`PING/PONG`) from `hiseeu-kp2p` was *not* observed on the cloud relay. Phase 0b spike will confirm keepalive behavior past `60s`.
5. **Live Stream Request (`P2PK 0x1e` → `0x1f`) — Verified Across 5 Transitions:**
   - Payload = 3 `uint32`s (`12 B`): **`(channel, stream, action)`**:
     - `channel = 0` (Channel 0)
     - `stream = 0` (**Main HD** `2304×1296`) | `1` (**Sub SD** `800×448`)
     - `action = 2` (**OPEN**) | `1` (**CLOSE**)
   - Observed in `trueview_login_live_stream.pcapng`: `(0, 1, 2)` open SD → `(0, 0, 2)` open HD → `(0, 0, 1)` close HD → `(0, 1, 2)` open SD.
   - **Busy / Stall Safeguards (`hiseeu-kp2p`):** If `0x1f` returns `result=-40` (slot busy, e.g. TrueCloud mobile app open) OR stream delivers a `0 fps` `704×480` H.264 placeholder, drop placeholder, close cleanly, wait `8s+`, and reconnect. Watchdog restarts if zero frames arrive for `8s`.

---

### Stage 5: Camera Telemetry & Control RPC (`IPCam 2.1.0` JSON via `P2PK 0x50`/`0x51`)

Wire layout for `P2PK 0x50` (`CMD_SETUP_REQ`) and `0x51` (`CMD_SETUP_RSP`):
- Payload starts with `uint32 json_len` (`4 B` LE) followed by UTF-8 JSON (total buffer `2052 B` in app captures; JSON starts at `P2PK + 28`).
- Queries unsupported nodes return `P2PK result = -70`, so request `CapabilitySet` first and query optional nodes independently.

#### Observed `CapabilitySet` (`T18185-A` / `C3-Q-APS-4G`, FW `4.6.24.5`)
```json
{
  "version": 1, "maxChannel": 1, "model": "C3-Q-APS-4G",
  "powerBattery": false, "audioInput": true, "audioOutput": true,
  "twowayTalk": true, "lightControl": 1, "lightManCtrl": true,
  "spAlarmSound": true, "spAlarmWhiteLight": true, "alarmManCtrl": true,
  "antiFlicker": true, "sdCard": true, "lte": true,
  "wifi": true, "rj45": true,
  "ptz": false, "ptz_h": false, "ptz_v": false,
  "spCruiseMode": false, "spMotionTrack": false
}
```

#### Observed `IPCam` Read & Write Nodes
- `DeviceInfo`: `FWMagic` (`QUszOTE4QVYxMDBfQzNfV0lGSTY=` → `AK3918AV100_C3_WIFI6`), `FWVersion` (`4.6.24.5`), `Model`, `ID`, `MAC`, `IP`.
- `ModeSetting`: `AudioEnabled`, `AudioVolume` (`AudioInputVolume`, `AudioOutputVolume`, `AlarmVolume`), `IRCutFilterMode` (`"smart"`), `ConvenientSetting` (`"outside"`), `LedEnabled`.
- `SystemOperation`: `TimeSync` (`LocalTime`, `UTCTime`, `TimeZone`), `DaylightSavingTime`, `Reboot`, `ResetDefault`.
- `TfcardManager`: `Operation`, `Status` (`"no_tfcard"`), `TotalSpacesize`, `LeaveSpacesize`, `TimeRecordEnabled`, `TFcard_recordSchedule`.
- `Osd.Title`: `Str`, `Enabled`, `X`, `Y`.
- `AlarmSetting.MotionDetection`: `Enabled`, `SensitivityLevel` (`"normal"`), `width`, `height`.
- `V2.System`: `Bound`, `NetworkMode` (`"Auto"` / `"Wifi"` / `"Gsm"`), `DataLimit`, `PowerFrequency`, `SoftProbe`.
- `V2.Stat`: `Light`, `LightSec`, `Sound`, `SoundSec`, `AlarmLight`, `AlarmLightSec`.
- `Lte` / `LteModuleDetail` & `ChannelStatus`: Quectel `EC800E`, `Signal: 99`, `ChannelStatus[0].Signal: 100`.
- **Verified `Method: "set"` Write Example (`trueview_login_live_stream.pcapng`):**
  ```json
  {"IPCam":{"SystemOperation":{"TimeSync":{"LocalTime":"1796315644","UTCTime":"1796315644"}}},"Version":"2.1.0","Method":"set","Authorization":{"Verify":"","username":"admin","password":"<DEVICE_PASSWORD>"}}
  ```
  Camera replies `P2PK 0x51` (`result=0`): `{"option" :"success"}`.

---

### Stage 6: Real-Time Media Framing (`NARF` + `MARF` + H.265 / AAC1)

Inside `0xABBCCDDE` `cmd=0x13` binary WebSocket messages (multi-chunk frames exceed `65,536 B` and continue across consecutive `0x13` messages until `frame_len` bytes are assembled):

1. **Optional `NARF` Wrapper (`36 Bytes`):** If payload starts with `4e 41 52 46` (`"NARF"`), skip `36` bytes (`40` bytes in raw local `kp2p.js` mode—detect `"MARF"` magic safely) to reach `"MARF"`.
2. **`MARF` Frame Header (`64 Bytes` — Verified Offsets!):**

| Offset from `"MARF"` | Size | Field | Observed Example | Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `+0x00` (`0`) | `4 B` | `magic` | `4d 41 52 46` | `"MARF"` |
| `+0x04` (`4`) | `4 B` | `version` | `1` | Version `1` |
| `+0x08` (`8`) | `4 B` | `head_type` | `0` | `0` = media frame |
| `+0x0C` (`12`) | `4 B` | `frame_len` | `79956` / `263` | Exact payload byte length starting at **`MARF + 64`** |
| `+0x10` (`16`) | **`8 B`** | **`pts_ms`** | **`0x000001a2_399b866e`** | **`uint64` LE Unix epoch milliseconds** (`1796262823534 ms`) |
| `+0x18` (`24`) | `4 B` | `frame_type` | `0` / `1` / `2` | `0` = Audio (`AAC1`), `1` = Video IDR Keyframe, `2` = P-frame |
| `+0x1C` (`28`) | `4 B` | `channel` | `0` | Channel index |
| `+0x20` (`32`) | `8 B` | `codec` | `"H265"` / `"AAC1"` | Null-padded ASCII codec |
| `+0x28` (`40`) | `4 B` | `fps_or_rate` | `15` / `8000` | Video FPS (`15`) or Audio sample rate (`8000 Hz`) |
| `+0x2C` (`44`) | `4 B` | `width_or_bits` | `800` / `16` | Video width (`800`/`2304`) or Audio bit depth (`16`) |
| `+0x30` (`48`) | `4 B` | `height_or_ch` | `448` / `1` | Video height (`448`/`1296`) or Audio channels (`1` mono) |
| **`+0x40` (`64`)** | **`frame_len`** | **`payload`** | `00 00 00 01 40 01...`<br>`ff f9 6c 40...` | **CRITICAL:** Elementary stream starts at **`MARF + 64`** (NOT `+68`!) |

3. **Elementary Bitstreams at `MARF + 64`:**
   - **H.265 (`H265`):** Raw Annex-B NAL units (`00 00 00 01 40...` VPS, `42...` SPS, `44...` PPS, `26...` IDR, `02...` TRAIL_R).
   - **Audio (`AAC1`):** Raw 7-byte ADTS frames (`ff f9 6c 40...` → MPEG-2 AAC-LC, `8000 Hz`, Mono).
   - **MPEG-TS Muxing:** Map `(pts_ms - base_pts_ms) * 90` directly to `90 kHz` MPEG-TS `PTS`/`PCR` for zero-drift A/V sync into FFmpeg (`-f mpegts -i pipe:0 -c copy -f rtsp ...`).

---

## 3. Protocol Quick-Reference Table

| Layer | Signature / Endpoint | Port / Transport | Verified Role |
| :--- | :--- | :--- | :--- |
| **Cloud Auth & Devices** | `https://openapi-dualstack.dvr163.com:443` | TCP `443` (HTTPS) | `/nonce?method=get`, `/user/user` (`login_v2`), `/device/device` (`list_v3`) |
| **LAN Discovery** | `dc f1 23 37` / `<SOUP version="1.1">` | UDP `9014` / `9015` | Local camera search (`eseeid`) |
| **Relay Locator** | `GET /address/clientV2?...` (`9an-ngw$app&*{ts}`) | TCP `80` (`ngw-cli-4.dvr163.com`) | Resolves relay `ipv4`, `sid`, `apconv`, `amconv` |
| **WebSocket Tunnel** | `GET /index.html?key=<conv>&version=2...` | TCP `19999` (`*.kp2p.dvr163.com`) | Binary `0x02` WebSocket relay tunnel |
| **Outer KP2P** | `0xABBCCDDE` (`32 B`) | WebSocket `0x02` | `0x2d`/`0x10` probe (`-1003` offline), `0x24`/`0x14`/`0x11` handshake, `0x2b` RPC, `0x13` media |
| **Inner P2PK** | `0x4B503250` (`"P2PK"`, `24 B`) | Inside `0x2b` / `0x13` | `0x0a` AES-128-ECB auth, `0x1e` `(ch, stream, action)`, `0x50` `IPCam 2.1.0` JSON |
| **Media Frame** | `"NARF"` + `"MARF"` (`64 B` header) | Inside `0x13` | `MARF + 16` = `pts_ms` (`uint64`); `MARF + 64` = Annex-B `H265` / ADTS `AAC1` |
