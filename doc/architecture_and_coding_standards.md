# NVR Forge (`NVR-Forge`) — Software Architecture, Coding Standards & UI Design Specification

> **Audience:** All Software Engineers, Contributors, Reviewers & Maintainers  
> **Companion Documents:** [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) · [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md) · [pcap_protocol_analysis.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/pcap_protocol_analysis.md)  
> **Compliance Rule:** Every module, endpoint, background worker, and UI view merged into `NVR-Forge` must adhere strictly to this specification. Architecture, test coverage, and UI resilience are non-negotiable gates—never afterthoughts.

---

## 1. Architectural Vision & Core Invariants

`NVR-Forge` is a fault-tolerant, self-hosted Network Video Recorder engineered to stay alive on low-power Linux homelab hardware over intermittent 4G LTE links and removable USB storage. Every design decision prioritizes **recording continuity**, **deterministic failure isolation**, **security by default**, and **predictable contributor ergonomics**.

### 1.1 Non-Negotiable System Invariants
1. **Ingest Never Shares Fate with UI:** A crash, restart, slow file export, or memory spike in the web server (`nvr-web`) must produce **zero dropped frames** and **zero relay disconnects** in the recorder daemon (`nvr-recorder`).
2. **Control Plane vs. Media Plane Storage Isolation:** Control-plane state (`/app/data/nvr.db`, encrypted credentials, configuration, runtime logs) resides on reliable internal storage (`0600` permissions), while heavy rolling `fMP4` recordings and `.locked` sidecars reside on external `ext4` USB 3.0 (`/storage`). When the USB drive unplugs or remounts read-only (`errors=remount-ro`), alerting and health diagnostics remain operational.
3. **Zero Unauthenticated Network Exposure:** Even when deployed with `network_mode: host`, internal `mediamtx` listeners (`8554`, `8888`, `8889`, `8890`, `9997`) bind strictly to `127.0.0.1` with per-boot credentials. External browser access flows exclusively through authenticated `nvr-web` (`:7799`).
4. **Canonical UTC Inside, Localized Outside:** All filenames, segment timestamps, database records, and event logs are stored in **UTC ISO-8601**. Timezone conversion happens solely at the presentation edge.
5. **Graceful Degradation Over Silent Hanging:** Untrusted wire bytes, dead cameras (`ecode=-1003`), busy relay slots (`-40`), slow USB disks, and non-HEVC browsers are explicit first-class states—never unhandled exceptions.

### 1.2 Three-Process Container Topology

```text
PID 1: process_supervisor.py (traps SIGTERM -> drains publishers -> flushes MediaMTX -> reaps ffmpeg)
  │
  ├── Process 1: mediamtx (Loopback Media Core)
  │     ├── SRT Ingest :8890 / RTSP :8554 (127.0.0.1 + internal auth)
  │     ├── WHEP :8889 / HLS :8888 (127.0.0.1 + internal auth)
  │     ├── Control API :9997 (127.0.0.1 + internal auth)
  │     └── WebRTC ICE :8555 (UDP/TCP host/Tailscale)
  │
  ├── Process 2: nvr-recorder (Headless Ingest & Storage Daemon)
  │     ├── KP2P asyncio workers + keepalive (0x11/0x12)
  │     ├── Bounded IDR-drop frame queue (MAX_QUEUE_FRAMES = 90)
  │     ├── Pure-Python MPEG-TS muxer → FFmpeg (-c copy SRT) → MediaMTX
  │     ├── usb_guard (15s watchdog) + retention_reaper (60s loop)
  │     └── recording_indexer (runOnRecordSegmentComplete) + webhook_notifier
  │
  └── Process 3: nvr-web (FastAPI / Uvicorn Control & Presentation Plane :7799)
        ├── Argon2id Auth (admin / viewer RBAC) + Audit Log
        ├── Authenticated WHEP / HLS Reverse Proxy + H.264 Compat VOD Cache
        ├── HTTP 206 Range Player, Concat Time-Range Export & Streaming ZIP
        └── IPCam 2.1.0 Capability-Probed Settings + MKV-Forge SPA
```

---

## 2. Layered Architecture & Cross-Layer Communication

Every Python package follows a **strict 5-layer Clean Architecture** dependency rule: **dependencies may only point inward toward the Domain Layer**. Outer layers adapt external I/O (HTTP, WebSocket, SQLite, OS filesystem, FFmpeg); inner layers hold pure rules, models, and contracts (`typing.Protocol`).

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ 1. Presentation Layer        (app/static/, templates/, JS controllers)  │
│    Talks ONLY via documented REST / WHEP / HLS / SSE endpoints          │
├─────────────────────────────────────────────────────────────────────────┤
│ 2. API / Transport Layer     (app/routers/*.py, Pydantic schemas)       │
│    Validates input, checks RBAC, maps DomainError -> HTTP status,       │
│    calls ONE Application Service method, returns Response DTOs          │
├─────────────────────────────────────────────────────────────────────────┤
│ 3. Application / Service     (app/services/*.py, nvr-recorder workers)  │
│    Orchestrates workflows, emits events & audit records, enforces       │
│    state transitions via injected Domain Interfaces                     │
├─────────────────────────────────────────────────────────────────────────┤
│ 4. Domain & Protocol Core    (app/domain/, kp2p/protocol.py, muxer.py)  │
│    Pure dataclasses, Enums, state machines, binary wire parsers,        │
│    33-bit PTS math, retention math. ZERO disk/network/FastAPI imports!  │
├─────────────────────────────────────────────────────────────────────────┤
│ 5. Infrastructure / Adapters (app/db/, vault.py, usb_guard.py, ffmpeg)  │
│    Implements Domain Protocols against SQLite WAL, POSIX mounts, AES,   │
│    HTTP Control API, and subprocess runners                             │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2.1 Layer Boundaries & Forbidden Crossings

| Layer | Allowed Dependencies | Strictly Forbidden |
| :--- | :--- | :--- |
| **Routers (`app/routers/`)** | Pydantic schemas, Auth dependencies, Application Services, `DomainError` mapping | Writing SQL queries, decrypting passwords directly, touching `/storage` files directly, spawning `ffmpeg` |
| **Application Services (`app/services/`)** | Domain models, Domain `Protocol` interfaces, `AppConstants` | Importing `fastapi.Request`, reading HTTP headers, raw `sqlite3.connect`, module-level hidden singletons |
| **Domain & Protocol Core (`app/domain/`, `protocol.py`, `mpegts_muxer.py`)** | Python stdlib (`dataclasses`, `enum`, `struct`, `typing`, `datetime`), `AppConstants` | `asyncio` sockets, `aiohttp`/`httpx`, `sqlite3`, `os.path`/disk I/O, `fastapi`, `cryptography` I/O |
| **Infrastructure (`app/db/`, `app/infra/`)** | Domain interfaces & models, concrete drivers (`sqlite3`, `cryptography`, `httpx`, `subprocess`) | Business policy decisions (e.g., retention policy decisions live in Domain/Service, not raw SQL deletes) |
| **Frontend (`app/static/js/`)** | REST endpoints, `constants.js`, Alpine stores | Embedding business secrets, bypassing capability checks, mutating DOM with inline magic pixel sizes |

### 2.2 Seamless Cross-Layer & Cross-Process Communication Contracts

1. **Composition Root Wiring (`app/bootstrap.py`):**
   - Concrete implementations are instantiated **once** at process startup (`build_recorder_container()`, `build_web_container()`) and injected via constructors.
   - No service function imports another concrete service's global singleton internally. This guarantees both seamless production wiring and trivial test substitution.
2. **Typed Data Transfer Across Boundaries:**
   - Wire frames become immutable `MediaFrame` dataclasses in `protocol.py` before reaching `stream_worker.py`.
   - Database rows become domain entities (`Camera`, `RecordingClip`, `EventEntry`) in `repositories.py` before reaching services.
   - Services return domain entities or dedicated result dataclasses; Routers serialize explicit Pydantic `Response` models that structurally omit `password_enc` and internal secrets.
3. **Recorder ↔ Web Inter-Process Coordination:**
   - **Shared State:** SQLite in `WAL` mode (`synchronous=NORMAL`, `busy_timeout=5000 ms`, micro-transactions). `nvr-recorder` owns live camera health, `recordings` inserts, `bandwidth_daily`, and `retention_reaper` deletions. `nvr-web` owns user auth, configuration edits, lock pinning, and `audit_log` writes.
   - **Control Signals:** Camera control mutations from `nvr-web` (`start`, `stop`, `pause_15m`, `switch_stream`, `retry_now`, `sync_settings`) flow over a local Unix Domain Socket **`/run/nvr-forge/recorder.sock`** (`0600` permissions inside `/run` tmpfs) speaking HTTP/JSON RPC exposed by `nvr-recorder` (avoiding extra host TCP listeners under `network_mode: host`, mapping daemon restarts to `503 Recorder Unavailable`).
   - **Active Clip Protection:** Before `nvr-web` streams a multi-clip ZIP or range concatenation, it writes a monotonic TTL lease file `/run/nvr-forge/leases/{recording_id}.{uuid}.lease` (`time.monotonic() + ttl_sec`). `retention_reaper.py` skips any clip with a non-expired lease so a crashed download self-expires cleanly without permanently blocking disk cleanup.
   - **Offline Snapshots Isolation:** Latest 1-per-camera JPEG previews live under `/app/data/snapshots/` on internal SSD so offline camera tiles retain thumbnails even when the USB drive disconnects.
4. **Intra-Process Streaming Pipeline (Backpressure Contract):**
   - KP2P WebSocket reader places parsed frames into a **bounded queue (`MAX_QUEUE_FRAMES = 90`)**.
   - If the queue fills due to downstream muxer/disk stall, the worker drains queued frames to the next **IDR keyframe** (`is_keyframe=True`), increments telemetry `dropped_frames`, and keeps draining the WebSocket so the vendor relay never drops the connection for read starvation.
5. **Event & Telemetry Fan-Out:**
   - Domain state transitions (`offline_ecode`, `slot_busy`, `paused_for_app`, `usb_offline`, `remount_ro`, `pts_drift`, `stall_2x_segment`) emit an immutable `SystemEvent` into an internal dispatcher that persists to `events`, updates `/api/events/stream` SSE subscribers, and triggers cooldown-deduplicated alerts in `webhook_notifier.py`.

### 2.3 File & Module Segregation (`1 File = 1 Responsibility`)

Never group unrelated subsystems into monolithic files (`utils.py`, `helpers.py`, `manager.py` doing everything). Follow this segregated module layout:

```text
app/
├── config.py                     # AppConstants & typed EnvironmentSettings (zero magic numbers)
├── domain/
│   ├── enums.py                  # CameraState, StreamProfile, EventType, UserRole, GapReason
│   ├── errors.py                 # NvrError hierarchy (mapped cleanly to HTTP & recovery actions)
│   ├── models.py                 # Frozen dataclasses (Camera, RecordingClip, MediaFrame, ClipLock)
│   └── interfaces.py             # Segregated typing.Protocol contracts for DIP
├── bootstrap.py                  # Composition roots wiring recorder and web dependency graphs
├── db/
│   ├── database.py               # SQLite WAL engine, connection lifecycle, schema_migrations (v1->v2)
│   ├── camera_repo.py            # CRUD, multi-driver & state queries for cameras
│   ├── provider_repo.py          # CRUD for multi-provider accounts (opt-in encrypted credentials)
│   ├── recording_repo.py         # Clip indexing, time-range queries, lock & retention queries
│   ├── event_repo.py             # Events, audit_log, and bandwidth_daily persistence
│   └── settings_repo.py          # Users & key-value configuration storage
├── services/
│   ├── auth_service.py           # Argon2id password hashing, session token signing, RBAC policy
│   ├── vault.py                  # AES-256-GCM encryption/decryption & secret masking
│   ├── truecloud_auth.py         # TrueCloud OpenAPI client (used by TrueCloudProviderPlugin)
│   ├── providers/                # Open/Closed multi-provider plugin registry (cloud & local)
│   │   ├── registry.py           # CameraProviderRegistry & catalog descriptors
│   │   ├── truecloud_provider.py # TrueCloud cloud discovery plugin (kp2p_cloud)
│   │   └── rtsp_provider.py      # Generic Local RTSP plugin + URL masking (rtsp)
│   ├── usb_guard.py              # Mount verification, ext4 guard, remount-ro watchdog
│   ├── recording_indexer.py      # Segment-complete probe & periodic orphan/sidecar reconciliation
│   ├── retention_reaper.py       # Age, GB quota, free-disk floor, and locked-clip cap enforcer
│   ├── mediamtx_manager.py       # Config generation & MediaMTX Control API v3 synchronization
│   ├── vod_service.py            # HTTP Range resolution, compat H.264 cache, concat & streaming ZIP
│   ├── webhook_notifier.py       # Alert cooldown gate, webhook payload formatting & dead-man ping
│   ├── process_supervisor.py     # PID-1 child orchestration & SIGTERM drain sequence
│   └── kp2p/
│       ├── protocol.py           # Pure binary/JSON codec: 0xABBCCDDE, P2PK, AES-ECB, MARF+64
│       ├── mpegts_muxer.py       # Pure PES/PAT/PMT/PCR muxer with 33-bit PTS wrap
│       ├── netsdk_client.py      # IPCam 2.1.0 CapabilitySet-gated RPC & audit hook
│       └── stream_worker.py      # Single-camera async connection, backoff, keepalive & IDR queue
├── routers/                      # Thin FastAPI adapters only
│   ├── health.py
│   ├── auth.py
│   ├── cameras.py
│   ├── streams.py
│   ├── recordings.py
│   └── settings.py
└── static/                       # Compiled Tailwind CSS + modular Alpine.js controllers
    ├── css/app.css               # Built offline from frontend/input.css
    └── js/
        ├── constants.js          # UI timing, limits, accents & layout constants
        ├── theme.js              # Theme mode, accent & font-scale controller
        ├── api_client.js         # Typed fetch wrapper, auth handling & error normalization
        ├── auth.js               # Onboarding & login view controller
        ├── player.js             # WebRTC WHEP client, HEVC capability probe & H.264 toggle
        ├── recordings_ctrl.js    # Timeline, range export, ZIP selection & VOD playback
        ├── settings_ctrl.js      # Sectioned global & CapabilitySet-driven camera settings
        ├── charts.js             # Tabular SVG donut/sparkline telemetry renderers
        └── app.js                # Navigation shell, SSE listener & global notifications
```

---

## 3. SOLID Principles Applied to `NVR-Forge`

Every pull request must satisfy all five SOLID principles concretely:

### 3.1 Single Responsibility Principle (`S`)
Each class, module, and function has **one reason to change**.
- **Rule:** Never mix wire byte decoding with network sockets, muxing, or database updates.
- **Concrete Example:**
  - `kp2p/protocol.py` **only** validates headers and parses/builds `bytes` frames. If the vendor protocol changes, only `protocol.py` changes.
  - `kp2p/stream_worker.py` **only** manages socket lifecycle, backoff timers, and bounded queueing for one camera.
  - `recording_indexer.py` **only** registers finished `.mp4` metadata and reconciles `.locked` sidecars; `retention_reaper.py` **only** calculates and executes expiration deletions.

### 3.2 Open/Closed Principle (`O`)
Modules are open for extension through clean abstractions and registries, closed for modification of core orchestration logic.
- **Rule:** Never add cascading `if/elif` chains across core services for new camera capabilities, alert sinks, or muxer implementations.
- **Concrete Example:**
  - Webhook destinations (`ntfy`, Discord, Telegram, Home Assistant) implement a `WebhookFormatter` protocol registered in a mapping `FORMATTERS: dict[WebhookKind, WebhookFormatter]`. Adding Slack requires adding one formatter class and map entry—zero edits to `webhook_notifier.py`'s dispatch/cooldown loop.
  - `IPCam 2.1.0` camera sections are driven by a declarative capability descriptor table paired with `CapabilitySet`, rather than hardcoding camera model switches in routers or UI markup.

### 3.3 Liskov Substitution Principle (`L`)
Any subtype, adapter, or test double implementing a `Protocol` or base class must honor the exact preconditions, postconditions, and raised domain exceptions of that contract.
- **Rule:** If `FrameSource.next_frame()` promises to yield `MediaFrame` or raise `CameraOfflineError` / `ProtocolParseError`, a mock or alternate transport (`wss://` vs `ws://`, replay fixture vs live relay) must raise the exact same domain exception types and obey `None` / end-of-stream behavior—never silently return empty `b""` or raise raw `KeyError`.

### 3.4 Interface Segregation Principle (`I`)
Prefer small, client-specific `Protocol` interfaces over bloated god-interfaces.
- **Rule:** Never pass an entire `Database` god-object or `AppContext` into a domain service. Inject only the narrow capability interface it requires.
- **Concrete Example (`app/domain/interfaces.py`):**
  - `ClipIndexWriter` (`upsert_segment(...)`) for `recording_indexer.py`.
  - `ClipRetentionStore` (`list_expired_unlocked(...)`, `list_locked_usage(...)`, `mark_deleted(...)`) for `retention_reaper.py`.
  - `Clock` (`now_utc()`, `monotonic()`) so time-sensitive modules never call `datetime.now()` or `time.monotonic()` directly without determinism.

### 3.5 Dependency Inversion Principle (`D`)
High-level policies depend on abstractions (`interfaces.py`), never on concrete low-level drivers.
- **Rule:** `RetentionReaper`, `StreamWorker`, `VodService`, and `AuthService` depend exclusively on injected protocols (`ClipRetentionStore`, `Clock`, `FilesystemGateway`, `SubprocessRunner`, `SecretVault`). Real SQLite, POSIX `os.statvfs`, `cryptography`, and `ffmpeg` bindings sit behind thin adapters wired in `bootstrap.py`.

---

## 4. Coding Standards, Function Design & Documentation

### 4.1 Small, Single-Purpose Functions
Large monolithic functions hide bugs and resist thorough unit testing. Enforce these mechanical constraints:

1. **Function Length Budget:** Aim for **10–25 lines** per function or method. Any function exceeding **35 lines** must be decomposed into cohesive, well-named private helpers (`_validate_frame_header`, `_compute_backoff_delay`, `_evict_oldest_compat_cache`).
2. **Shallow Nesting (`<= 3` Levels):** Flatten conditionals aggressively using **guard clauses and early returns**. Never nest `try` inside nested `if/for` blocks—extract the inner step into a helper function.
3. **Single Level of Abstraction:** A high-level orchestrator function calls domain steps (`_ensure_usb_writable()`, `_probe_clip_metadata()`, `_persist_clip()`); it never mixes business policy on line 5 with raw byte unpacking or `subprocess.run` parsing on line 6.
4. **Uniform Variant Handling:** Replace duplicated conditional branches (`if mode == "a": ... elif mode == "b": ...`) with dispatch dictionaries, lookup tables, or parameterized helpers. Zero duplicated logic across modules.
5. **No Control-Coupling Flags:** Avoid boolean arguments that switch between two distinct behaviors (`export(clips, as_zip=True)`). Provide explicit functions (`export_concat_mp4(clips)` and `stream_clips_zip(clips)`).

```python
# AVOID: Deep nesting, magic numbers, mixed concerns, unguarded buffer reads
def handle_pkt(buf, sock, db):
    if len(buf) > 4:
        t = buf[0]
        if t == 1:
            l = int.from_bytes(buf[1:5], "little")
            if l < 5000000:
                ...

# PREFER: Guard clauses, constants, single responsibility, full types & docstring
def decode_marf_packet(payload: bytes) -> MediaFrame:
    """Decode a validated MARF payload into an immutable MediaFrame.

    Args:
        payload: Raw binary KP2P media packet starting with the MARF header.

    Returns:
        Parsed MediaFrame containing codec metadata, epoch PTS, and annex-B/ADTS payload.

    Raises:
        ProtocolParseError: If header magic, payload size, or codec offsets are invalid.
    """
    if len(payload) < AppConstants.MARF_HEADER_BYTES:
        raise ProtocolParseError("Truncated MARF header")
    if payload[:4] != AppConstants.MARF_MAGIC:
        raise ProtocolParseError("Invalid MARF magic bytes")

    frame_len = _read_uint32_le(payload, AppConstants.MARF_LENGTH_OFFSET)
    if frame_len == 0 or frame_len > AppConstants.MAX_FRAME_BYTES:
        raise ProtocolParseError(f"Frame length out of bounds: {frame_len}")

    media_end = AppConstants.MARF_PAYLOAD_OFFSET + frame_len
    if len(payload) < media_end:
        raise ProtocolParseError("MARF payload shorter than declared frame_len")

    return _build_media_frame(payload, media_end)
```

### 4.2 Zero Magic Numbers & Centralized Constants
- **Backend:** Every constant (`DEFAULT_SEGMENT_SEC = 180`, `MAX_FRAME_BYTES = 4 * 1024 * 1024`, `MAX_QUEUE_FRAMES = 90`, `KEEPALIVE_INTERVAL_SEC = 10`, `BACKOFF_STEPS_SEC = (8, 15, 30, 60)`, `MIN_FREE_DISK_GB = 10`, `MAX_LOCKED_QUOTA_PCT = 25`, `PTS_DRIFT_WARN_MS = 5000`) belongs in `app/config.py` inside `AppConstants`.
- **Frontend:** Every UI timing constant, chart bucket count, touch target threshold (`MIN_TOUCH_TARGET_PX = 44`), font-scale range (`85`–`125`), and auto-revert duration belongs in `app/static/js/constants.js` or CSS custom properties in `frontend/input.css`.
- Always encode measurement units directly in identifier names (`timeout_sec`, `pts_ms`, `quota_bytes`, `interval_min`).

### 4.3 Type Safety, Asyncio Discipline, Time & Error Handling
- **Strict Static Typing (`mypy --strict` / `ruff`):** Every function parameter, return type, and module variable is explicitly typed. Never use bare `Any` where a `TypedDict`, `Protocol`, `Literal`, or `dataclass` fits.
- **Strict Non-Blocking `asyncio` Event Loop Rule:** Because `nvr-recorder` multiplexes multiple camera WebSocket loops on one event loop, **forbid synchronous SQLite calls, sync USB `os.statvfs`/file probes, or blocking `subprocess.run` (`ffprobe`) on the event loop thread**. Always use `await asyncio.to_thread(...)` or `await asyncio.create_subprocess_exec(...)` with explicit timeouts so slow USB storage never delays `10s` `cmd=0x11` relay keepalives.
- **Monotonic Timers & NTP Clock-Step Guard:** All runtime intervals (`10s` keepalive, `8s` stall watchdog, backoff delays, `15m` HD auto-revert, `Pause 15m` countdown, clip lease TTLs) must use `time.monotonic()`, paired with persisted `cameras.paused_until_utc` for restarts. `retention_reaper.py` must validate `now_utc.year >= 2026` before executing age-based deletions so un-synced RTC boots cannot wipe footage.
- **Pre-Migration Database Backup:** Before `database.py` executes pending `schema_migrations`, checkpoint any open WAL and copy `/app/data/nvr.db` to `/app/data/nvr.db.pre_migration.bak` (when `nvr.db` exists).
- **Prefer Immutability:** Use `@dataclass(frozen=True, slots=True)` for decoded frames, config snapshots, and value objects so cross-layer state cannot mutate unexpectedly.
- **Explicit Domain Exceptions (`app/domain/errors.py`):**
  - Define typed subclasses of `NvrError` (`ProtocolParseError`, `CameraOfflineError`, `RelayAuthError`, `SlotBusyError`, `StorageUnavailableError`, `ClipLockedError`, `ValidationError`).
  - Never catch `Exception` silently (`pass`). Catch narrow expected exceptions, wrap foreign exceptions with context (`raise StorageUnavailableError(...) from exc`), and let FastAPI global exception handlers translate `NvrError` subclasses cleanly to RFC-consistent JSON error payloads without leaking stack traces.

### 4.3a Structured Logging & Rotation
All background workers and HTTP services emit a uniform structured log format (`ts_utc`, `level`, `proc`, `cam_id`, `event`, `msg`) written to rotating files under `/app/data/logs/` (`3 × 5 MB` max per process) so the UI Telemetry Log Viewer tails a fast, bounded local source safely under `read_only: true` rootfs.

### 4.4 Security Hygiene Rules (Enforced on Every Commit)
1. **Bounded Untrusted Input:** Cap packet buffers (`MAX_FRAME_BYTES`), cap HTTP request JSON sizes, validate MIME/codec strings, and enforce read timeouts on all sockets and subprocesses.
2. **Zero String-Interpolated SQL:** Use parameterized SQLite queries (`?`) exclusively.
3. **Filesystem Traversal Defense:** Always verify `resolved = candidate.resolve()` satisfies `resolved.is_relative_to(allowed_root.resolve())` before reading, serving, deleting, or zipping any path.
4. **Safe Subprocess Execution:** Call `ffmpeg`/`ffprobe` with explicit argument lists (`["ffprobe", "-v", "error", ...]`) and `shell=False` always. Validate user timestamps/IDs before constructing filter/concat manifests.
5. **Secret Isolation & Redaction:** Never log passwords, AES keys, TrueCloud credentials, session tokens, or webhook URLs. API serializers mask secrets (`"••••••••"`). Never commit `.env`, `.pcapng`, `.apk`, or `.key` artifacts.
6. **Audited Camera & System Mutations:** Every admin write to `IPCam 2.1.0` settings, camera delete, destructive TF/reboot op, user change, or retention override writes an immutable `audit_log` row (`ts_utc`, `actor`, `action`, `target`, `detail`).

### 4.5 Mandatory Documentation Standards
Code is read far more often than it is written. Every contributor must satisfy three documentation tiers:

1. **Module Header Docstring (Every `.py` / `.js` file):** States the module's **single responsibility**, its **architectural layer**, and key **invariants/side effects**.
2. **Function/Class Docstrings (Every public AND internal helper function):**
   - Python: Google-style docstring (`Summary line.`, `Args:`, `Returns:`, `Raises:`).
   - JavaScript: JSDoc (`/** ... @param {...} ... @returns {...} */`).
   - Non-trivial constants/enums carry brief descriptions explaining unit and rationale.
3. **Inline Comments Explain *Why*, Never *What*:**
   - Bad: `# increment counter by 1`
   - Good: `# Vendor MARF header places Annex-B/ADTS media at +64B, not +68B as some older variants do.`
   - Good: `# Drop P-frames until the next IDR so MediaMTX resumes cleanly without macroblock corruption.`

---

## 5. Exhaustive Testing & Line-by-Line Verification Mandate

**Zero Untested Logic:** Every single line and branch of production logic added or modified **must have deterministic unit tests verifying its behavior before merge**. Untested branches are treated as incomplete defects.

### 5.1 Quantitative Coverage Gates

| Scope | Statement Coverage | Branch Coverage | Policy |
| :--- | :--- | :--- | :--- |
| **Domain Models, Parsers, PTS Muxer (`app/domain/`, `kp2p/protocol.py`, `mpegts_muxer.py`)** | **100%** | **100%** | Strict fail in CI; `# pragma: no cover` allowed **only** on `if __name__ == "__main__":` and `typing.assert_never(...)` defensive guards |
| **Security, Auth, Vault, USB Guard, Retention Reaper** | **100%** | **100%** | Every refusal, permission check, lock guard, and `remount-ro` path tested |
| **Application Services & FastAPI Routers** | **>= 95%** | **>= 90%** | All endpoints tested for `200/206`, `400/401/403/404/409/503` |
| **Overall Backend Test Suite (`pytest`)** | **>= 95%** | **>= 90%** | Enforced via `--cov=app --cov-branch --cov-fail-under=95` |

### 5.2 Mandatory Test Matrix Per Module

Every unit test file mirrors the production tree (`app/services/retention_reaper.py` → `tests/unit/test_retention_reaper.py`) and explicitly tests **all five test dimensions**:

1. **Positive Paths (Every Branch & State Transition):** Prove every nominal execution path works across all valid variants (`stream=0` vs `stream=1`, `admin` vs `viewer`, locked vs unlocked clips).
2. **Null / Empty / Missing Data:** Empty lists, `None` optional fields, missing JSON keys (`res=-70` / partial `CapabilitySet`), zero-byte corrupt segments.
3. **Boundary & Wraparound Limits:** Exact equality on limits (`frame_len == MAX_FRAME_BYTES`, `frame_len == MAX_FRAME_BYTES + 1`, `free_gb == MIN_FREE_DISK_GB`, 33-bit MPEG-TS PTS wrap at `2^33 - 1` around `~26.5h`, UTC midnight date boundaries across timezones).
4. **Negative, Malformed & Adversarial Inputs:** Corrupted magic headers, invalid AES padding, wrong camera credentials (verifying immediate backoff/lockout rather than retry storms), path traversal attempts (`../`), unauthorized `viewer` mutations (`403`), deleting a locked or active-download clip (`409`).
5. **Failure & Recovery Modes (Fail-Safe Verification):** Subprocess non-zero exit (`ffmpeg`/`ffprobe` timeout or error), read-only filesystem (`OSError(EROFS)`), SQLite transient lock contention, MediaMTX API `5xx`, partial write cleanup ensuring zero orphan corrupt state.

### 5.3 Five-Tier Verification Suite (`tests/`)

| Tier | Directory | Scope & Tooling |
| :--- | :--- | :--- |
| **1. Fast Unit Tests** | `tests/unit/` | Isolated module tests using `Protocol` fakes (`FakeClock`, `FakeVault`, `InMemoryRepo`, `MockSubprocessRunner`). Runs in `< 3s` with zero network/disk dependence. |
| **2. Fuzz & Property Tests** | `tests/fuzz/` | `Hypothesis` strategies generating thousands of truncated, oversized, and bit-flipped `KP2P`/`MARF` inputs proving zero unhandled crashes or memory bombs. |
| **3. Integration Tests** | `tests/integration/` | Real SQLite WAL temp DB + FastAPI `TestClient` + in-process `tests/mocks/mock_kp2p_relay.py` simulating online/offline (`-1003`), busy slot (`-40`), `IPCam 2.1.0` RPC, HTTP `206` Range byte slices, compat cache concurrency locks, and streaming ZIP archives. |
| **4. Chaos & Lifecycle Tests** | `tests/chaos/` | Simulated MediaMTX termination mid-stream, disk write stall triggering IDR backpressure drops, `remount-ro` detection stopping writers, `SIGTERM` clean segment finalization. |
| **5. Frontend & Responsive UI Tests** | `tests/ui/` | JS unit tests (`constants`, timezone formatting, clip selection logic) + browser responsive layout checks across `1440px` desktop and `390px` mobile at `85%–125%` font scales in Dark & Light modes. |

### 5.4 Unit Test Engineering Standards
- **Arrange – Act – Assert (`AAA`):** Visually separate setup, single action under test, and explicit assertions.
- **Test Names Describe Contract:** `test_<target>_<scenario>_<expected_behavior>` (e.g., `test_parse_marf_oversized_frame_raises_protocol_error`).
- **No Logic in Tests:** Never replicate production math inside test assertions—assert concrete expected values or independently verified protocol fixture bytes.
- **Zero Test Coupling & Zero `time.sleep`:** Inject `Clock` or `asyncio` virtual time; use pytest `tmp_path` and fresh DB fixtures per test so tests pass in any randomized execution order (`pytest-randomly`).
- **Bug Fix Protocol:** Every defect fix starts by committing/writing a minimal failing unit test that reproduces the exact condition before patching production code.

---

## 6. UI/UX Engineering & Responsive Design System (`MKV-Forge` Visual Fidelity)

All UI work adheres to the **`MKV-Forge` visual standard**: calm, tactile, high-contrast surfaces, exact token discipline, and uncompromising responsiveness from `360px` phones to ultrawide monitors.

### 6.1 Visual Token System (Zero Inline Hardcoded Styles)
1. **Surface Hierarchy (`frontend/input.css`):**
   - Strictly derive backgrounds, borders, shadows, and text contrast from CSS custom properties (`--rgb-canvas`, `--rgb-surface`, `--rgb-elevated`, `--rgb-inset`, `--rgb-text-primary`, `--rgb-text-secondary`, `--rgb-text-muted`, `--color-border-*`).
   - Dark Mode baseline canvas `#09090B`; Light Mode baseline canvas `#F4F4F5`; automatic `System` listener plus explicit user override.
2. **WCAG-AA Accent Palette (6 Choices):** `Blue`, `Indigo`, `Emerald`, `Violet`, `Rose`, `Amber`. All interactive focus rings, primary buttons, and active navigation pills read dynamically from the chosen `--rgb-accent` token so contrast meets WCAG-AA in both Dark and Light themes.
3. **Zero-FOUC Boot Script:** An inline synchronous `<script>` inside `<head>` restores stored theme mode, accent token, and root font scale (`85%`–`125%`) **before first browser paint** to eliminate white/dark flash on load.
4. **Canonical Component Primitives:** Every screen reuses shared `.ui-panel`, `.ui-list-group`, `.ui-btn-primary`, `.ui-btn-secondary`, `.ui-btn-danger`, `.ui-segmented`, `.ui-tag`, `.ui-status-*`, `.ui-input`, `.ui-select`, `.ui-sheet`, and `.ui-nav-item` primitives rather than inventing ad-hoc card styling.

### 6.2 Responsive-by-Default Layout Laws
1. **No Hardcoded Element `width` or `height`:** Never apply fixed pixel `width` or `height` to cards, inputs, modals, buttons, or grid containers (only the fixed desktop nav rail width above `md:`, `aspect-video` containers for `16:9` streams, and SVG icon sizes are permitted). Use `flex`, `flex-1`, `min-w-0`, `flex-wrap`, `grid-cols-[repeat(auto-fit,minmax(...))]`, and intrinsic sizing (`w-full`, `max-w-*`).
2. **Adaptive Navigation Shell:**
   - **Desktop (`>= 768px`):** Fixed left navigation rail (`Live`, `Recordings`, `Telemetry`), docked real-time recording & disk health card, footer showing active user role (`Admin` / `Viewer`) and `Sign Out`.
   - **Mobile (`< 768px`):** Compact sticky header (`Brand`, `Settings` gear, `⋮` quick actions) plus fixed bottom tab bar respecting `pb-safe` (`env(safe-area-inset-bottom)`).
3. **Ergonomic Touch Targets (`>= 44×44px`):** Every tappable button, segmented option, row action, and checkbox hit area on touch viewports must measure at least `44×44px`.
4. **Tabular Numbers & Typography Floors:**
   - Apply `tabular-nums` on every live clock, duration, file size, bitrate, percentage, GB usage metric, and timeline axis label so ticking digits never cause horizontal jitter.
   - Never drop operational labels below **`11px` (`>= 0.75rem` preferred; zero `text-[10px]`)**.

### 6.3 Edge-Case & Human-Interaction Resilience
UI components must be explicitly designed and tested against stress states:

| Edge Case | Required UI Engineering Behavior |
| :--- | :--- |
| **10× Long Text (Camera Names, SSIDs, Error Messages)** | Flex parents include `min-w-0`; labels use `truncate` (with full tooltip/sheet detail) or clean wrapping—never pushing controls off the right edge or overflowing cards. |
| **125% Accessibility Font Scale** | Control bars (`[SD \| HD]`, `Record`, `Pause 15m`, `Mute`, `Snapshot`, `⚙`) use `flex-wrap gap-2` so magnified text wraps gracefully to a second line without clipping or overlapping. |
| **Virtual Keyboard / Small Viewport Modals** | Every `.ui-sheet` and onboarding/settings modal caps height using `max-h-[90dvh]` with an independent scrollable body (`overflow-y-auto`) and sticky action footer so submit buttons never vanish behind mobile keyboards. |
| **Empty, Loading, Offline & Error States** | Every list, timeline, and video tile defines explicit states: skeleton/loading indicator (never blank void), clear empty-state guidance (`+ Add Camera`), offline last-snapshot overlay with countdown (`Retry in 14s` + `Retry Now`), and non-blocking inline error banners with retry action. |
| **Non-HEVC Browser Compatibility** | Run `RTCRtpReceiver.getCapabilities('video')` up front; when the browser lacks WebRTC H.265 decode, render a clear non-alarmist banner with a 1-click **Switch to H.264 Compat** toggle rather than a black broken `<video>` tag. |
| **Destructive Operations & RBAC** | `viewer` accounts see live/playback controls only (admin actions hidden cleanly or labeled read-only—never dead buttons throwing cryptic `403`s). `Format TF`, `ResetDefault`, `Reboot`, and `Wifi` mode switch on `lte=true` devices require explicit confirmation dialogs (typed confirmation for destructive storage wipes). |
| **Zero Unrendered Template Leaks** | Bindings use clean Alpine stores (`x-cloak` on gated panels before hydration); build checks confirm zero orphaned attributes or undefined Alpine keys. |

---

## 7. Contributor Workflow & Mandatory Review Checklist

Before submitting or approving any change:

1. **Architecture Check:** Does each new file serve **one** clear responsibility inside its proper layer (Presentation / Router / Service / Domain / Infrastructure)? Are all cross-layer calls going through `interfaces.py` contracts?
2. **Function & Constant Audit:** Are all functions concise (`<= 25–35` lines target, nesting `<= 3`, guard clauses at top) with zero duplicated logic and zero magic numbers/strings?
3. **Documentation Audit:** Does every new module, class, and function have accurate docstrings/JSDoc, and do non-obvious lines explain *why*?
4. **Unit Test & Coverage Verification:** Did you write unit tests covering **every new line and branch** (happy path, null/empty, bounds, negative/malformed input, and error handling), and does the full `pytest` suite + branch coverage threshold pass cleanly?
5. **Security Audit:** Are all secrets masked, SQL queries parameterized, file paths canonicalized inside allowed roots, buffer sizes capped, and admin mutations written to `audit_log`?
6. **UI Audit (When Touching Frontend):** Verified across Desktop (`1440px`) and Mobile (`390px`), Dark and Light modes, `125%` font scale, 10× long names, empty/offline states, and zero hardcoded pixel boxes?
