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
| **Cam 1 Stage 1 Dispatchers** | `161-118-184-0.kp2p.dvr163.com`<br>`80-225-228-13.kp2p.dvr163.com` | `:19000` (`ws://`)<br>`:19001` (`wss://`) | Stage 1 relay dispatcher (`0x2d` → `0x10` redirect) |
| **Cam 1 Stage 2 Media Nodes** | `161.118.183.133`, `130.210.56.26`,<br>`92.4.84.178`, `92.4.79.112`,<br>`137.23.34.188`, `141.148.222.156` | `:19999` (`ws://` only) | Dynamic Stage 2 relays carrying live H.265/AAC & `0x50` RPC |
| **Cam 2 Relay Node** | `172-236-152-221.kp2p.dvr163.com` | `:19000` (`ws://`) / `:19001` (`wss://`) | Dispatcher assigned to Cam 2 (`6116915405`, `-1003` offline) |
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

Extracted from `base.apk` (`VRCamOpenApi`, `EseeUserApi`, `EseeDeviceApi`, `EseeDeviceController`, `NonceInterceptor`, `EncryptionUtil`, `DeviceTool`, `DeviceListManager`, `OverseaLoginFragment`, `libencrypt.so`, `JAODMConfigInfo.json`) and **live-verified** against `openapi-dualstack.dvr163.com`:

1. **Constants for `com.generalcomp.truecloud`:**
   - `host`: `https://openapi-dualstack.dvr163.com:443`
   - `app_bundle` / `real_bundle`: `"om9Adm4SojoVcz4Pdj0Ncz0T"`
   - `verifyMixStr`: `"Japass^2>.j"` (`SERVER_SIGN_KEYS[4] ^ 0x03` in `libencrypt.so`)
2. **Step 1 — Fetch Nonce (`GET /message/nonce?method=get`):**
   - **Important:** The path is `/message/nonce?method=get` (NOT `/nonce`, which returns HTTP `404`).
   - Returns JSON `{ "nonce": "<str>", "request_id": "<str>" }`.
3. **Step 2 — Compute `verify` (`NonceInterceptor` + `libencrypt.so` ARM64-verified):**
   - Disassembly of `confuse_init`, `confuse_append`, `append_confuse_key`, `confuse_final`, and `HEX_TABLE@0x1538` (`"0123456789abcdef"`) in `libencrypt.so` proved that `EncryptionUtil.encodeWithKey(-1, NONCE, USER, REQUEST_ID, KEY)` suppresses the built-in key insertion (index `-1`) and concatenates the 4 arguments **in exact order with salt LAST**:
     ```python
     verify = hashlib.md5(
         f"{nonce.upper()}{confusion_id.upper()}{request_id.upper()}Japass^2>.j".encode("utf-8")
     ).hexdigest()  # lowercase 32-char hex
     ```
   - Putting the salt second causes `HTTP 500 {"error":3006,"error_description":"Invalid verify"}`.
   - Attach `request_id` and `verify` to form/query params.
4. **Step 3 — User Login (`POST /user/user`):**
   - **Query:** `app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T`
   - **Form:**
     - `method`: `"login_v2"`
     - `user`: Email address **or** international phone number formatted as `<country_code><number>` with leading `+` and no spaces (e.g. `"+919986027635"`, verified in `OverseaLoginFragment` / `OverseaLoginNextActivity`)
     - `password`: lowercase 32-char hex `md5(plaintext_password)` (`MD5Utils.encode`)
     - `real_bundle`: `"om9Adm4SojoVcz4Pdj0Ncz0T"`
     - `phone_imei`: `<device_uuid>`
     - `phone_type`: `"NVRForge"`
     - `request_id`, `verify`
   - **Response (`LoginUserInfo`):** `access_token`, `refresh_token`, `esee_user`, `nickname`, `email`, `mobile`, `expires_in`.
5. **Step 4 — Fetch Bound Cameras (`GET /device/device`):**
   - **Query:** `access_token=<token>&no_status=&method=list_v3&share=1&app_bundle=om9Adm4SojoVcz4Pdj0Ncz0T`
   - **Important:** `share` MUST be an integer (`1` to include shared devices or `0` for owned only); passing empty `share=` returns `HTTP 500 {"error":3001,"error_description":"Invalid parameters"}`.
   - **Response (`DeviceListInfo`):** `{ "count": N, "list": [ ... ] }`, where each `DeviceInfo` contains:
     `eseeid`, `serial_id`, `nickname`, `device_user`, `device_password`, `monopoly`, `channel_count`, `devicetype`, `status`.
   - **Device Password Derivation (`DeviceListManager.createDeviceWrapper` + `DeviceTool.calcDevicePassword` — Live-Verified):**
     - If `monopoly != "1"`, `device_password` is used verbatim.
     - If `monopoly == "1"` **and** `len(device_password) == 6` **and** `serial_id` does not start with `JAN` / `JAD` / `JAT`, derive the 32-char lowercase hex MD5 password via `DeviceTool.calcDevicePassword(eseeid, seed)`:
       - Normalize `eseeid`: if matching `^[1-9]\d{8,9}$` or `^zs[1-9]\d{8,9}$`, left-pad 9-digit numeric IDs with `"0"`; otherwise take `eseeid[:10]`.
       - Compute `md5(prefix + seed + "JAE&.^F12").hexdigest()`. *(If `calcDevicePassword` is invoked directly with an encrypted non-6-char seed, `EncryptionUtil.decrypt` unwraps Base64 AES-128-CBC with `key = b"JA*%abDef!EeHJa("` and `iv = b"0392039203920300"` first.)*
     - Otherwise (e.g., 10-character camera passwords generated at pairing time by `DeviceTool.getRandomPassword` — 9 hex chars + 1 ASCII symbol from `ASCII_SPECIAL_SYMBOL`), `device_password` is **already stored ready for KP2P `P2PK 0x0a` device auth and used verbatim** (do NOT Base64/AES-decode it).
   - **Live Verification Result:** Discovered both real cameras automatically (`6233744713` "50ft Road" & `6116915405` "30ft Road"), with Cam 1's recovered 10-char password SHA-256 prefix (`137a657e`) matching the pcap-extracted KP2P credential verbatim.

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
* **Channel Keys (`apconv`, `adconv`, `amconv`):** `apconv` is used strictly on the **Stage 1 Dispatcher** (`cmd=0x2d`), whereas **`amconv`** establishes the **Stage 2 Media & Control session** on the redirected media relay (`:19999`). Do **not** open a parallel `apconv` session on Stage 2 (`:19999`)—doing so disrupts the active `amconv` video stream.
* **`sslport: 19001` (Live-Verified TLS on Stage 1 Dispatcher):** `wss://<dash-ip>.kp2p.dvr163.com:19001` works on Stage 1 Dispatcher (`clientV2` hosts). Redirected Stage 2 media relays (`cmd=0x10`, port `19999`) listen only on plain `ws://` at the returned `media_port`.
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
| `0x08` | `4 B` | `version` | **`1` in Big-Endian (`00 00 00 01`)** *(all other header fields are Little-Endian)* |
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

#### 4. Two-Stage Relay Handoff, Online vs. Offline Detection & Handshake (Live-Verified)
1. **Stage 1 Dispatcher Probe (`cmd=0x2d` → `0x10` / `0x16` on `apconv`, `:19000` / `:19001`):**
   - Client connects WebSocket with **`key=<apconv>`** to Stage 1 (`clientV2` IP `:19000` `ws://` or `<dash-ip>.kp2p.dvr163.com:19001` `wss://`). *(Note: Stage 1 Dispatcher IPs do **not** listen on `:19999`.)*
   - Client sends an **`80 B` `cmd=0x2d`** wire message: `32 B` IOT header (`ecode=-1`, **`payload_len=40`**) + `40 B` payload (`uint32 0`, `uint32 apconv`, 10-digit ID null-padded to `32 B`) + **`8 B` trailer (`01 00 00 00 01 00 00 00`)**.
   - **Online (`6233744713`):** Dispatcher replies **`96 B` `cmd=0x10`** (`ecode=0`, `64 B` payload):
     - `payload[0:4]`: `sid` (`uint32` LE)
     - `payload[4:36]`: 10-digit device ID (null-padded `32 B`)
     - `payload[36:40]`: `has_addr` (`uint32` LE = `1`)
     - `payload[40:44]`: **`media_ipv4` in reversed byte order** (e.g. `85 b7 76 a1` → `161.118.183.133`)
     - `payload[44:60]`: IPv6 / routing metadata (`16 B`)
     - `payload[60:64]`: **`media_port` (`uint32` LE, observed `0x4e1f` = `19999`)**
     - Client closes Stage 1 immediately after receiving `0x10`.
   - **Offline (`6116915405`):** Dispatcher replies **`cmd=0x10` with `ecode=-1003`** (aborted in `~1.0s`; no Stage 2 connection is opened).
2. **Stage 2 Bind & Version Hello (on redirected `<media_ipv4>:<media_port>` with `amconv`, NO `0x2d`):**
   - Stage 2 nodes only listen on the returned `media_port` (`:19999` `ws://`, not `:19001`), and the client must **not** send `0x2d` on Stage 2.
   - `C→S` `0x24` (`sid`, `ecode=-1`, empty payload) → `S→C` `0x25` (`ecode=0`).
   - `C→S` `0x14` (`sid` + `uint32 0x10`) → `S→C` `0x15` (`"25.2"` or `"118..."` ASCII).
3. **`P2PK 0x0a` → `0x0b` Authentication (`64 Bytes`) — Capture & Live-Verified:**
   - Payload = `AES-128-ECB(username_32B_zero_padded) + AES-128-ECB(password_32B_zero_padded)` using fixed key **`~!JUAN*&Vision-=`** (NoPadding).
   - Uses the per-camera **`device_password`** (decrypted from `/device/device` `list_v3` when `monopoly == "1"`), which is distinct from the user's TrueCloud portal password. Wrong credentials fail fast with `P2PK 0x0b` `result=-20`.
4. **Device ID Registration & Keepalive (`0x11` → `0x12`) — Verified Past `75s`:**
   - `0x11` sends 10-digit ID ASCII null-padded to `96` bytes (`0x60`). Relay replies `0x12` (`ecode=0`, `16 B`).
   - Repeating `0x11` every `10s` keeps the live stream alive cleanly past the WebSocket URL `timeout=60` boundary (verified continuously for `75s` / `899` H.265 frames + `562` AAC frames).
5. **Live Stream Request (`P2PK 0x1e` → `0x1f`) — Capture & Live-Verified (`SD` & `HD`):**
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
- Run `0x50` setup RPCs strictly on the **shared `amconv` Stage 2 socket**, never on a secondary `apconv` socket to `:19999`.
- **Important Schema Detail:** **`"CapabilitySet"` is a top-level JSON key** (`{"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}, "Version": "2.1.0", "Method": "get", ...}`), not nested inside `"IPCam"`. Strip `"Authorization"` before persisting or logging decoded `0x51` responses.
- Unsupported nodes return `P2PK result = -70`, so request `CapabilitySet` first and query optional nodes independently.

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
   - **MPEG-TS Muxing & MediaMTX Loopback SRT Ingest (Live-Verified Zero Re-Encoding):**
     - Map `(pts_ms - base_pts_ms) * 90` directly to `90 kHz` MPEG-TS `PTS`/`PCR` (33-bit wrapped) for zero-drift A/V sync.
     - **Why Loopback SRT Instead of RTSP (`-f rtsp`):** FFmpeg's RTSP/RTP AAC muxer (`rtpenc_aac.c`) rejects MPEG-TS ADTS AAC input with `AAC with no global headers is currently not supported` even with `-bsf:a aac_adtstoasc`, because `rtsp_write_header` checks `extradata_size > 0` before the bitstream filter runs.
     - **Verified Solution:** Publish verbatim MPEG-TS over loopback-only **SRT** (`srt: yes`, `srtAddress: 127.0.0.1:8890` + `authInternalUsers`):
       ```text
       ffmpeg -fflags +genpts -f mpegts -i pipe:0 -c copy -f mpegts \
         "srt://127.0.0.1:8890?streamid=publish:cam_<id>:<user>:<pass>&pkt_size=1316"
       ```
       MediaMTX ingests the H.265 + ADTS AAC MPEG-TS stream with **zero transcoding** and cuts `ffprobe`-clean `fMP4` (`.mp4`) recording segments (`hevc` + `aac`).

---

## 3. Protocol Quick-Reference Table

| Layer | Signature / Endpoint | Port / Transport | Verified Role |
| :--- | :--- | :--- | :--- |
| **Cloud Auth & Devices** | `https://openapi-dualstack.dvr163.com:443` | TCP `443` (HTTPS) | `/message/nonce?method=get`, `/user/user` (`login_v2`), `/device/device` (`list_v3`) |
| **LAN Discovery** | `dc f1 23 37` / `<SOUP version="1.1">` | UDP `9014` / `9015` | Local camera search (`eseeid`) |
| **Relay Locator** | `GET /address/clientV2?...` (`9an-ngw$app&*{ts}`) | TCP `80` (`ngw-cli-4.dvr163.com`) | Resolves relay `ipv4`, `sid`, `apconv`, `amconv` |
| **Stage 1 Dispatcher WS** | `GET /index.html?key=<apconv>&version=2...` | `:19000` `ws://` / `:19001` `wss://` | `0x2d` (`80 B`, `ecode=-1`) → `0x10` (`-1003` offline or Stage 2 redirect) |
| **Stage 2 Media WS** | `GET /index.html?key=<amconv>&version=2...` | `:19999` `ws://` (redirected host) | Starts at `0x24` (no `0x2d`), carries shared `0x50` RPC & H.265/AAC stream |
| **Outer KP2P** | `0xABBCCDDE` (`32 B`, `version` BE `1`) | WebSocket `0x02` | `0x2d`/`0x10` probe, `0x24`/`0x14`/`0x11` handshake, `0x2b` RPC, `0x13` media |
| **Inner P2PK** | `0x4B503250` (`"P2PK"`, `24 B`) | Inside `0x2b` / `0x13` | `0x0a` AES-128-ECB auth, `0x1e` `(ch, stream, action)`, `0x50` `IPCam 2.1.0` JSON |
| **Media Frame** | `"NARF"` + `"MARF"` (`64 B` header) | Inside `0x13` | `MARF + 16` = `pts_ms` (`uint64`); `MARF + 64` = Annex-B `H265` / ADTS `AAC1` |
| **Local Media Ingest** | MPEG-TS (`-c copy -f mpegts`) | `srt://127.0.0.1:8890` | Loopback-only authenticated SRT into MediaMTX → `fMP4` segments (avoids FFmpeg RTSP ADTS AAC header bug) |
