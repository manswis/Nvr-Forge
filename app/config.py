"""Centralized configuration constants for NVR-Forge.

Architectural Layer: Configuration (Cross-Cutting Constants).
Zero magic numbers or un-named protocol literals belong outside this module.
"""

from __future__ import annotations

from dataclasses import dataclass


class AppConstants:
    """Immutable numeric, wire-protocol, timing, and storage constants."""

    # --- Relay Locator (ngw-cli-4.dvr163.com) ---
    NGW_BASE_URL: str = "http://ngw-cli-4.dvr163.com"
    NGW_CLIENT_V2_PATH: str = "/address/clientV2"
    NGW_USER_AGENT: str = "KP2P"
    NGW_SIGN_SALT: str = "9an-ngw$app&*"
    NGW_DEFAULT_CH_COUNT: int = 4
    NGW_DEFAULT_EXTCONV: int = 3
    NGW_SIGN_OFFSET_MOD: int = 10
    NGW_SIGN_LENGTH_MOD: int = 10
    NGW_SIGN_MIN_LENGTH: int = 1
    NGW_HTTP_TIMEOUT_SEC: float = 10.0

    # --- Device ID Normalization ---
    DEVICE_NUMERIC_ID_LEN: int = 10
    DEVICE_ID_PADDED_32_BYTES: int = 32
    DEVICE_ID_PADDED_96_BYTES: int = 96

    # --- Outer KP2P Header (0xABBCCDDE, 32 Bytes) ---
    IOT_MAGIC_BYTES: bytes = b"\xab\xbc\xcd\xde"
    IOT_HEADER_BYTES: int = 32
    IOT_VERSION_DEFAULT: int = 1

    IOT_CMD_PROBE_ONLINE: int = 0x10
    IOT_CMD_KEEPALIVE_REQ: int = 0x11
    IOT_CMD_KEEPALIVE_RSP: int = 0x12
    IOT_CMD_MEDIA_DATA: int = 0x13
    IOT_CMD_HELLO_REQ: int = 0x14
    IOT_CMD_HELLO_RSP: int = 0x15
    IOT_CMD_PROBE_OFFLINE_TAIL: int = 0x16
    IOT_CMD_BIND_SID_REQ: int = 0x24
    IOT_CMD_BIND_SID_RSP: int = 0x25
    IOT_CMD_DATA_PRIOR: int = 0x2B
    IOT_CMD_PROBE_REQ: int = 0x2D

    IOT_ECODE_OK: int = 0
    IOT_ECODE_CLIENT_INIT: int = -1
    IOT_ECODE_CAMERA_OFFLINE: int = -1003
    IOT_ECODE_OFFLINE_TAIL: int = -381

    IOT_PROBE_PAYLOAD_BYTES: int = 40
    IOT_PROBE_TRAILER_BYTES: bytes = b"\x01\x00\x00\x00\x01\x00\x00\x00"
    IOT_PROBE_RSP_MIN_BYTES: int = 64
    IOT_PROBE_RSP_FLAG_OFFSET: int = 36
    IOT_PROBE_RSP_IPV4_OFFSET: int = 40
    IOT_PROBE_RSP_IPV4_END: int = 44
    IOT_PROBE_RSP_PORT_OFFSET: int = 60
    IOT_PROBE_RSP_PORT_END: int = 64
    MAX_TCP_PORT: int = 65535
    IOT_HELLO_VERSION_BYTE: int = 0x10
    IOT_HELLO_PAYLOAD_BYTES: int = 8

    # --- Inner P2PK Header (24 Bytes LE) ---
    P2PK_MAGIC_INT: int = 0x4B503250
    P2PK_MAGIC_BYTES: bytes = b"P2PK"
    P2PK_HEADER_BYTES: int = 24
    P2PK_VERSION_DEFAULT: int = 1

    P2PK_CMD_AUTH_REQ: int = 0x0A
    P2PK_CMD_AUTH_RSP: int = 0x0B
    P2PK_CMD_LIVE_REQ: int = 0x1E
    P2PK_CMD_LIVE_RSP: int = 0x1F
    P2PK_CMD_PTZ_REQ: int = 0x20
    P2PK_CMD_PTZ_RSP: int = 0x21
    P2PK_CMD_SETUP_REQ: int = 0x50
    P2PK_CMD_SETUP_RSP: int = 0x51
    P2PK_CMD_SETUP2_REQ: int = 0x96
    P2PK_CMD_SETUP2_RSP: int = 0x97

    P2PK_RESULT_OK: int = 0
    P2PK_RESULT_SLOT_BUSY: int = -40
    P2PK_RESULT_UNSUPPORTED_NODE: int = -70

    # --- Device Auth (AES-128-ECB) ---
    KP2P_AES_KEY: bytes = b"~!JUAN*&Vision-="
    KP2P_AUTH_FIELD_BYTES: int = 32
    KP2P_AUTH_MAX_TEXT_BYTES: int = 31
    KP2P_AUTH_PAYLOAD_BYTES: int = 64

    # --- IPCam 2.1.0 Setup Payload ---
    P2PK_SETUP_BUFFER_BYTES: int = 2052
    P2PK_SETUP_LENGTH_PREFIX_BYTES: int = 4
    P2PK_SETUP_MAX_JSON_BYTES: int = 2047
    P2PK_SETUP_VERSION: str = "2.1.0"
    P2PK_MAX_SETUP_READ_ATTEMPTS: int = 10

    # --- Media Framing (NARF / MARF) ---
    NARF_MAGIC_BYTES: bytes = b"NARF"
    MARF_MAGIC_BYTES: bytes = b"MARF"
    NARF_OFFSET_CLOUD_BYTES: int = 36
    NARF_OFFSET_LAN_BYTES: int = 40
    MARF_HEADER_BYTES: int = 64
    MARF_LENGTH_OFFSET: int = 12
    MARF_PTS_MS_OFFSET: int = 16
    MARF_FRAME_TYPE_OFFSET: int = 24
    MARF_CHANNEL_OFFSET: int = 28
    MARF_CODEC_OFFSET: int = 32
    MARF_CODEC_BYTES: int = 8
    MARF_FPS_RATE_OFFSET: int = 40
    MARF_WIDTH_BITS_OFFSET: int = 44
    MARF_HEIGHT_CH_OFFSET: int = 48
    MARF_PAYLOAD_OFFSET: int = 64
    MARF_HEAD_TYPE_MEDIA: int = 0

    # --- Security & Wire Bounds ---
    MAX_FRAME_BYTES: int = 4 * 1024 * 1024
    MAX_REASSEMBLY_CHUNKS: int = 256
    MAX_CONTROL_MESSAGE_BYTES: int = 64 * 1024
    SOCKET_FRAME_TIMEOUT_SEC: float = 15.0
    HANDSHAKE_TIMEOUT_SEC: float = 15.0
    SPLIT_CONTROL_PROBE_TIMEOUT_SEC: float = 5.0
    INBAND_RPC_POLL_SLICE_SEC: float = 0.08
    INBAND_RPC_TIMEOUT_SEC: float = 10.0

    # --- WebSocket Ports & Paths ---
    WS_PLAIN_PORT: int = 19000
    WS_TLS_PORT: int = 19001
    WS_RELAY_DOMAIN_SUFFIX: str = "kp2p.dvr163.com"
    WS_URL_TIMEOUT_SEC: int = 60
    WS_URL_VERSION: int = 2
    WS_PATH: str = "/index.html"

    # --- Timing, Keepalive & Recorder Invariants ---
    KEEPALIVE_INTERVAL_SEC: float = 10.0
    STALL_TIMEOUT_SEC: float = 8.0
    BUSY_RETRY_WAIT_SEC: float = 8.0
    BACKOFF_STEPS_SEC: tuple[int, ...] = (8, 15, 30, 60)
    STARTUP_JITTER_MIN_SEC: float = 0.5
    STARTUP_JITTER_MAX_SEC: float = 2.5
    MAX_QUEUE_FRAMES: int = 90
    PTS_DRIFT_WARN_MS: int = 5000
    MIN_SEGMENT_SEC: int = 10
    MAX_SEGMENT_SEC: int = 3600
    DEFAULT_SEGMENT_SEC: int = 300
    SEGMENT_DURATION_PRESETS_SEC: tuple[int, ...] = (60, 180, 300, 600, 900, 1800, 3600)
    DEFAULT_RETENTION_DAYS: int = 7
    MAX_LOCKED_QUOTA_PCT: int = 25
    MIN_FREE_DISK_GB: int = 10
    MIN_RETENTION_VALID_YEAR: int = 2026

    # --- MPEG-TS (ISO/IEC 13818-1) Constants ---
    TS_PACKET_BYTES: int = 188
    TS_SYNC_BYTE: int = 0x47
    TS_STUFFING_BYTE: int = 0xFF
    TS_HEADER_BYTES: int = 4
    TS_MAX_PAYLOAD_BYTES: int = 184
    TS_CONTINUITY_MOD: int = 16

    TS_PID_PAT: int = 0x0000
    TS_PID_PMT: int = 0x1000
    TS_PID_VIDEO: int = 0x0100
    TS_PID_AUDIO: int = 0x0101

    TS_STREAM_TYPE_H264: int = 0x1B
    TS_STREAM_TYPE_H265: int = 0x24
    TS_STREAM_TYPE_AAC_ADTS: int = 0x0F

    TS_PES_STREAM_ID_VIDEO: int = 0xE0
    TS_PES_STREAM_ID_AUDIO: int = 0xC0
    TS_PES_UNBOUNDED_LENGTH: int = 0
    TS_PES_MAX_LENGTH: int = 0xFFFF

    TS_CLOCK_HZ: int = 90000
    TS_KHZ_PER_MS: int = 90
    TS_PTS_BITS_MASK: int = 0x1FFFFFFFF
    TS_PSI_CADENCE_FRAMES: int = 15

    # --- Supported Codecs ---
    CODEC_H265: str = "H265"
    CODEC_H264: str = "H264"
    CODEC_AAC1: str = "AAC1"

    # --- TrueCloud OpenAPI (openapi-dualstack.dvr163.com) ---
    TRUECLOUD_BASE_URL: str = "https://openapi-dualstack.dvr163.com"
    TRUECLOUD_NONCE_PATH: str = "/message/nonce"
    TRUECLOUD_USER_PATH: str = "/user/user"
    TRUECLOUD_DEVICE_PATH: str = "/device/device"
    TRUECLOUD_APP_BUNDLE: str = "om9Adm4SojoVcz4Pdj0Ncz0T"
    TRUECLOUD_VERIFY_SALT: str = "Japass^2>.j"
    TRUECLOUD_PHONE_TYPE: str = "NVRForge"
    TRUECLOUD_LIST_INCLUDE_SHARED: str = "1"
    TRUECLOUD_HTTP_TIMEOUT_SEC: float = 15.0
    TRUECLOUD_MAX_JSON_BYTES: int = 1024 * 1024
    TRUECLOUD_DEV_PW_AES_KEY: bytes = b"JA*%abDef!EeHJa("
    TRUECLOUD_DEV_PW_AES_IV: bytes = b"0392039203920300"
    TRUECLOUD_CONNECT_CONFUSED_SALT: str = "JAE&.^F12"
    TRUECLOUD_MONOPOLY_SEED_LEN: int = 6
    TRUECLOUD_MONOPOLY_EXEMPT_PREFIXES: tuple[str, ...] = ("JAN", "JAD", "JAT")
    TRUECLOUD_ESEEID_MIN_LEN: int = 9
    TRUECLOUD_ESEEID_PAD_LEN: int = 10
    TRUECLOUD_AES_BLOCK_BYTES: int = 16
    TRUECLOUD_AES_BLOCK_BITS: int = 128

    # --- Secret Vault (AES-256-GCM) ---
    VAULT_KEY_BYTES: int = 32
    VAULT_NONCE_BYTES: int = 12
    VAULT_TAG_BYTES: int = 16
    VAULT_VERSION_PREFIX: str = "v1:"
    VAULT_MASTER_KEY_FILENAME: str = ".master.key"
    VAULT_MASKED_DISPLAY: str = "••••••••"
    SECRET_FILE_MODE: int = 0o600

    # --- Control-Plane SQLite WAL Storage ---
    DEFAULT_DATA_DIR: str = "/app/data"
    DEFAULT_STORAGE_DIR: str = "/storage"
    DB_FILENAME: str = "nvr.db"
    DB_BACKUP_SUFFIX: str = ".pre_migration.bak"
    DB_BUSY_TIMEOUT_MS: int = 5000
    DB_LATEST_SCHEMA_VERSION: int = 7

    # --- Multi-Provider & Local LAN Constants ---
    PROVIDER_ID_TRUECLOUD: str = "truecloud"
    PROVIDER_ID_LOCAL_RTSP: str = "local_rtsp"
    RTSP_ALLOWED_SCHEMES: tuple[str, ...] = ("rtsp", "rtsps")
    RTSP_DEFAULT_PORT: int = 554
    RTSP_DEVICE_ID_PREFIX: str = "rtsp:"
    RTSP_DEVICE_ID_HASH_HEX_LEN: int = 16
    MEDIAMTX_RTSP_PULL_TRANSPORT: str = "tcp"

    # --- MediaMTX Loopback Media Core ---
    MEDIAMTX_LOOPBACK_HOST: str = "127.0.0.1"
    MEDIAMTX_RTSP_PORT: int = 8554
    MEDIAMTX_HLS_PORT: int = 8888
    MEDIAMTX_SRT_PORT: int = 8890
    MEDIAMTX_WEBRTC_PORT: int = 8889
    MEDIAMTX_API_PORT: int = 9997
    MEDIAMTX_ICE_PORT: int = 8555
    MEDIAMTX_PATH_PREFIX: str = "cam_"
    MEDIAMTX_AUDIO_SUFFIX: str = "_audio"
    MEDIAMTX_LIVE_SUFFIX: str = "_live"
    MEDIAMTX_RECORD_FORMAT: str = "fmp4"
    MEDIAMTX_RECORD_DELETE_AFTER: str = "0s"
    MEDIAMTX_RUN_ON_DEMAND_CLOSE_AFTER: str = "10s"
    MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER: str = "15s"
    MEDIAMTX_HOTPATCH_SETTLE_SEC: float = 1.5
    MEDIAMTX_HOTPATCH_TIMEOUT_SEC: float = 10.0
    MEDIAMTX_OPUS_BITRATE: str = "32k"
    MEDIAMTX_OPUS_SAMPLE_RATE: int = 48000
    MEDIAMTX_OPUS_CHANNELS: int = 2
    MEDIAMTX_VIDEO_PIX_FMT: str = "yuv420p"
    MEDIAMTX_FFMPEG_PROBE_US: int = 500000
    MEDIAMTX_FFMPEG_PROBESIZE_BYTES: int = 500000
    MEDIAMTX_RTSP_RTP_PKT_SIZE: int = 1200
    MEDIAMTX_AUDIO_RESAMPLE_FILTER: str = "aresample=async=1:first_pts=0"
    MEDIAMTX_HTTP_TIMEOUT_SEC: float = 5.0
    MEDIAMTX_INTERNAL_USER: str = "nvr_internal"
    MEDIAMTX_TAILSCALE_CIDR: str = "100.64.0.0/10"
    FFMPEG_RTSP_TIMEOUT_SEC: float = 10.0

    # --- Storage Safety, Indexing & Retention Lifecycle ---
    USB_SENTINEL_FILENAME: str = ".nvr_usb_mounted"
    USB_WRITE_PROBE_PREFIX: str = ".nvr_write_probe_"
    USB_FORBIDDEN_FILESYSTEMS: tuple[str, ...] = (
        "exfat",
        "vfat",
        "msdos",
        "ntfs",
        "ntfs3",
        "fuseblk",
    )
    USB_WATCHDOG_INTERVAL_SEC: float = 15.0
    USB_PROC_MOUNTS_PATH: str = "/proc/mounts"
    USB_ROOT_MOUNT_PATH: str = "/"
    CLIP_EXTENSION: str = ".mp4"
    CLIP_LOCKED_SIDECAR_SUFFIX: str = ".locked"
    CLIP_LEASE_SUFFIX: str = ".lease"
    CLIP_LEASE_DEFAULT_TTL_SEC: float = 600.0
    CLIP_MIN_VALID_DURATION_SEC: float = 1.0
    CLIP_COMPLETE_DURATION_RATIO: float = 0.5
    CLIP_ID_HASH_HEX_LEN: int = 24
    CLIP_FFPROBE_TIMEOUT_SEC: float = 10.0
    RECORDINGS_SUBDIR: str = "recordings"
    LEASES_DIR_DEFAULT: str = "/run/nvr-forge/leases"
    RETENTION_REAPER_BATCH_SIZE: int = 100
    RETENTION_DEFAULT_MAX_STORAGE_GB: float = 0.0
    BYTES_PER_GB: int = 1024 * 1024 * 1024
    SECONDS_PER_DAY: int = 86400
    SECONDS_PER_HOUR: int = 3600
    SECONDS_PER_MINUTE: int = 60
    MINUTES_PER_HOUR: int = 60

    # --- Webhooks, Worker Policy, IPC & PID-1 Supervision ---
    WEBHOOK_COOLDOWN_SEC: float = 900.0
    WEBHOOK_HTTP_TIMEOUT_SEC: float = 10.0
    WEBHOOK_ALLOWED_SCHEMES: tuple[str, ...] = ("http", "https")
    DEADMAN_PING_INTERVAL_SEC: float = 60.0
    AUTO_REVERT_DEFAULT_MIN: int = 15
    PAUSE_APP_DEFAULT_MIN: int = 15

    # --- Recording Modes, Weekly Schedule & On-Demand Live Constants ---
    SCHEDULE_SLOT_MIN: int = 5
    SCHEDULE_MINUTES_PER_DAY: int = 1440
    SCHEDULE_DAYS_PER_WEEK: int = 7
    SCHEDULE_SLOTS_PER_DAY: int = 288
    SCHEDULE_SLOTS_PER_WEEK: int = 2016
    SCHEDULE_MAX_INTERVALS: int = 16
    SCHEDULE_MAX_INTERVAL_ID_LEN: int = 64
    SCHEDULE_MAX_JSON_BYTES: int = 8192
    SCHEDULE_DEFAULT_KIND: str = "continuous"
    SCHEDULE_ALLOWED_KINDS: tuple[str, ...] = ("continuous",)
    SCHEDULE_PREROLL_SEC: float = 30.0
    SCHEDULE_TICK_INTERVAL_SEC: float = 15.0
    RECORDING_STALE_MARGIN_SEC: float = 45.0
    LIVE_ON_DEMAND_INITIAL_LEASE_SEC: float = 30.0
    LIVE_ON_DEMAND_GRACE_SEC: float = 15.0
    LIVE_ON_DEMAND_KEEPALIVE_POLL_SEC: float = 5.0
    LIVE_WAKE_TIMEOUT_SEC: float = 15.0
    LIVE_WAKE_POLL_SEC: float = 0.25
    SCHEDULE_IDLE_POLL_SEC: float = 1.0
    DEGRADED_AUDIT_COOLDOWN_SEC: float = 900.0
    RECORDER_UDS_DEFAULT_PATH: str = "/run/nvr-forge/recorder.sock"
    RECORDER_UDS_MAX_REQUEST_BYTES: int = 64 * 1024
    SUPERVISOR_DRAIN_GRACE_SEC: float = 12.0
    SUPERVISOR_KILL_GRACE_SEC: float = 3.0
    SUPERVISOR_RESTART_BACKOFF_SEC: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)

    # --- Web Control Plane, Auth & RBAC (nvr-web) ---
    APP_VERSION: str = "0.1.0"
    WEB_DEFAULT_HOST: str = "0.0.0.0"
    WEB_DEFAULT_PORT: int = 7799
    WEB_LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "::1", "localhost")
    WEB_RECORDER_IPC_TIMEOUT_SEC: float = 3.0
    WEB_RECORDER_IPC_RPC_TIMEOUT_SEC: float = 12.0
    AUTH_COOKIE_NAME: str = "nvr_session"
    AUTH_SESSION_TTL_SEC: int = 30 * 86400
    AUTH_SESSION_SLIDING_WINDOW_SEC: int = 15 * 86400
    AUTH_MIN_PASSWORD_LEN: int = 8
    AUTH_MAX_PASSWORD_LEN: int = 128
    AUTH_USERNAME_MIN_LEN: int = 3
    AUTH_USERNAME_MAX_LEN: int = 64
    AUTH_API_KEY_PREFIX: str = "nvr_"
    AUTH_API_KEY_RANDOM_BYTES: int = 24
    AUTH_API_KEY_DISPLAY_PREFIX_LEN: int = 12
    AUTH_SESSION_HKDF_INFO: bytes = b"nvr-forge-session-v1"
    AUTH_BEARER_SCHEME: str = "Bearer "
    AUTH_DEFAULT_MODE: str = "local"
    AUTH_NO_AUTH_MODE: str = "none"

    # --- Authenticated MediaMTX Proxy, VOD, Compat Cache, RPC & SSE ---
    STREAM_PROXY_TIMEOUT_SEC: float = 10.0
    STREAM_PROXY_MAX_BODY_BYTES: int = 128 * 1024
    STREAM_ALLOWED_HLS_EXTS: tuple[str, ...] = (".m3u8", ".ts", ".m4s", ".mp4")
    STREAM_SESSION_ID_MAX_LEN: int = 128
    VOD_STREAM_CHUNK_BYTES: int = 64 * 1024
    VOD_COMPAT_CACHE_DIR_DEFAULT: str = "/tmp/compat_cache"
    VOD_COMPAT_CACHE_MAX_BYTES: int = 10 * 1024 * 1024 * 1024
    VOD_FFMPEG_TIMEOUT_SEC: float = 300.0
    VOD_ZIP_MAX_CLIPS: int = 200
    VOD_CONCAT_MAX_CLIPS: int = 100
    SNAPSHOT_SUBDIR: str = "snapshots"
    SNAPSHOT_FFMPEG_TIMEOUT_SEC: float = 10.0

    # --- Recordings Index & Multi-Camera Timeline (Phase R1) ---
    TIMELINE_MIN_GAP_SEC: float = 5.0
    TIMELINE_COVERAGE_MERGE_TOLERANCE_SEC: float = 2.0
    TIMELINE_EVENT_LOOKBACK_HOURS: int = 24
    TIMELINE_MAX_CAMERA_IDS: int = 64
    RECORDING_INDEX_DEFAULT_PAGE_SIZE: int = 50
    RECORDING_INDEX_MAX_PAGE_SIZE: int = 500
    RECORDING_RANGE_MAX_BULK_CLIPS: int = 500

    # --- Telemetry Time-Series, Alert Rules & Incidents (Phase T1) ---
    TELEMETRY_BUCKET_SEC: int = 300
    TELEMETRY_RETENTION_DAYS: int = 7
    TELEMETRY_MAX_BUCKETS: int = 2016
    TELEMETRY_HOST_ENTITY_ID: str = "__host__"
    TELEMETRY_VOLUME_DAYS: int = 14
    TELEMETRY_STALE_SEC: int = 15
    TELEMETRY_INCIDENT_NOTE_MAX_LEN: int = 300
    TELEMETRY_INCIDENT_NOTES_MAX: int = 50
    TELEMETRY_ALLOWED_HOURS: tuple[int, ...] = (6, 12, 24, 72, 168)
    TELEMETRY_EVENTS_QUERY_LIMIT: int = 500
    TELEMETRY_THR_SIGNAL_DBM: float = -100.0
    TELEMETRY_THR_AI_P95_MS: float = 35.0
    TELEMETRY_THR_DROPS_PER_BUCKET: int = 3
    TELEMETRY_THR_DISK_P95_MS: float = 100.0
    TELEMETRY_THR_OFFLINE_MIN: int = 5
    TELEMETRY_THR_COVERAGE_PCT: float = 95.0

    # --- Trickplay Scrub Sprites (Phase R2) ---
    SPRITE_SUFFIX: str = ".sprite.jpg"
    SPRITE_TMP_SUFFIX: str = ".sprite.jpg.tmp"
    SPRITE_QUEUE_MAX: int = 128
    SPRITE_CONCURRENCY: int = 1
    SPRITE_INTERVAL_SEC: int = 15
    SPRITE_WIDTH_PX: int = 160
    SPRITE_COLS: int = 6
    SPRITE_ASPECT_RATIO: float = 16.0 / 9.0
    SPRITE_JPEG_QUALITY: int = 6
    SPRITE_FFMPEG_TIMEOUT_SEC: float = 20.0
    SPRITE_MIN_CLIP_DURATION_SEC: float = 2.0
    SPRITE_BACKFILL_LIMIT: int = 50
    SPRITE_NICE_LEVEL: int = 15
    SPRITE_CACHE_CONTROL: str = "private, max-age=86400"
    NETSDK_DESTRUCTIVE_KEYS: tuple[str, ...] = ("Format", "Reboot", "ResetDefault", "NetworkMode")
    SSE_HEARTBEAT_SEC: float = 15.0
    SSE_QUEUE_MAX_EVENTS: int = 100
    SETTINGS_KEY_GLOBAL: str = "global_config"
    SETTINGS_KEY_WEBHOOK_URL: str = "webhook_url_enc"
    SETTINGS_KEY_WEBHOOK_KIND: str = "webhook_kind"
    SETTINGS_KEY_RAW_RPC_ENABLED: str = "enable_raw_rpc"

    # --- Phase H0a Hardware Probe & Fixture Allowlist Sanitizer ---
    HW_PROBE_CANDIDATE_NODES: tuple[str, ...] = (
        "DeviceInfo",
        "ModeSetting",
        "PromptSounds",
        "VideoManager",
        "SystemOperation",
        "SystemOperation.TimeSync",
        "TfcardManager",
        "Osd.Title",
        "AlarmSetting.MotionDetection",
        "V2.System",
        "V2.Stat",
        "Lte",
        "LteModuleDetail",
        "ChannelStatus",
        "Network",
        "PTZ",
    )
    HW_PROBE_DELAY_BETWEEN_NODES_SEC: float = 0.25
    HW_PROBE_SETTLE_CHECK_DELAYS_SEC: tuple[float, ...] = (0.0, 0.5, 1.5)
    HW_PROBE_CLOCK_MATCH_TOLERANCE_SEC: int = 5
    HW_PROBE_REBOOT_POLL_INTERVAL_SEC: float = 5.0
    HW_PROBE_REBOOT_MAX_WAIT_SEC: float = 180.0
    HW_PROBE_SNAPSHOT_SCHEMA_VERSION: int = 1
    HW_PROBE_WRITE_REPORT_SCHEMA_VERSION: int = 1
    HW_REBOOT_EXPECTED_OFFLINE_SEC: float = 90.0
    HW_REBOOT_ESTIMATED_PAUSE_SEC: int = 60
    HW_RPC_LOCK_WAIT_SEC: float = 5.0
    HW_RPC_RETRY_COOLDOWN_SEC: float = 5.0
    HW_RPC_ACTION_TIMEOUT_SEC: float = 12.0
    HW_ACTION_FORMAT_CONFIRM_TOKEN: str = "FORMAT"
    CAMERA_CLOCK_DRIFT_WARN_SEC: float = 5.0
    HOST_NTP_MAX_OFFSET_SEC: float = 2.0
    HW_RAW_INSPECT_ALLOWLIST_SECTIONS: tuple[str, ...] = (
        "DeviceInfo",
        "CapabilitySet",
        "ModeSetting",
        "PromptSounds",
        "VideoManager",
        "SystemOperation",
        "TfcardManager",
        "Osd",
        "AlarmSetting",
        "V2",
        "ChannelStatus",
    )
    HW_IPC_RPC_ACTIONS: tuple[str, ...] = ("setup_rpc", "run_rpc")
    HW_PROBE_SNTP_HOST: str = "pool.ntp.org"
    HW_PROBE_SNTP_PORT: int = 123
    HW_PROBE_SNTP_TIMEOUT_SEC: float = 3.0
    HW_PROBE_SNTP_PACKET_BYTES: int = 48
    HW_PROBE_SNTP_NTP_EPOCH_DELTA: int = 2208988800
    HW_FIXTURE_DIR_RELATIVE: str = "tests/fixtures/ipcam"
    HW_FIXTURE_SCHEMA_VERSION: int = 1
    HW_FIXTURE_PREVIEW_MAX_CHARS: int = 24
    HW_FIXTURE_MAX_RECURSION_DEPTH: int = 16
    HW_FIXTURE_FILENAME_MAX_LEN: int = 128
    HW_FIXTURE_SMALL_INT_ID_LIMIT: int = 1000
    HW_FIXTURE_IMEI_DIGITS: int = 15
    HW_FIXTURE_ICCID_MIN_DIGITS: int = 18
    HW_FIXTURE_ICCID_MAX_DIGITS: int = 22
    HW_FIXTURE_ICCID_PREFIX: str = "89"
    HW_FIXTURE_UNKNOWN_MODEL: str = "unknown-model"
    HW_FIXTURE_UNKNOWN_FW: str = "unknown-fw"
    HW_FIXTURE_PLACEHOLDER_MAC: str = "<REDACTED_MAC>"
    HW_FIXTURE_PLACEHOLDER_IP: str = "<REDACTED_IP>"
    HW_FIXTURE_PLACEHOLDER_DEVICE_ID: str = "<REDACTED_DEVICE_ID>"
    HW_FIXTURE_PLACEHOLDER_SERIAL: str = "<REDACTED_SERIAL>"
    HW_FIXTURE_PLACEHOLDER_SSID: str = "<REDACTED_SSID>"
    HW_FIXTURE_PLACEHOLDER_ICCID: str = "<REDACTED_ICCID>"
    HW_FIXTURE_PLACEHOLDER_IMEI: str = "<REDACTED_IMEI>"
    HW_FIXTURE_PLACEHOLDER_SECRET: str = "<REDACTED_SECRET>"
    HW_FIXTURE_PLACEHOLDER_UNKNOWN: str = "<REDACTED_NON_ALLOWLISTED>"
    HW_FIXTURE_VERSION_KEYS: tuple[str, ...] = (
        "FWVersion",
        "Version",
        "ProtocolVersion",
        "HardwareVersion",
        "SoftwareVersion",
        "SDKVersion",
        "FirmwareVersion",
        "MCUVersion",
        "ModemVersion",
        "firmware_version",
        "protocol_version",
    )
    HW_FIXTURE_ALLOWLIST_SAFE_KEYS: tuple[str, ...] = (
        "Model",
        "model",
        "capability_model",
        "device_model",
        "OEMNumber",
        "FWMagic",
        "Method",
        "Status",
        "Result",
        "Error",
        "Message",
        "Type",
        "TypeOption",
        "ConvenientSetting",
        "Mode",
        "NetworkMode",
        "WorkMode",
        "IRCutFilterMode",
        "NightVisionMode",
        "LightMode",
        "WhiteLightMode",
        "FloodlightMode",
        "Light",
        "Sound",
        "AlarmLight",
        "SensitivityLevel",
        "Sensitivity",
        "sensitivityStep",
        "WarningToneType",
        "WTType",
        "PromptSoundType",
        "PromptSoundsType",
        "Language",
        "PowerLineFrequencyMode",
        "PowerFrequency",
        "Flicker",
        "AudioFormat",
        "VideoFormat",
        "Codec",
        "Encoding",
        "encType",
        "Resolution",
        "Profile",
        "BitrateControlType",
        "Timezone",
        "TimeZone",
        "DST",
        "DaylightSavingTime",
        "LocalTime",
        "UTCTime",
        "Format",
        "Operation",
        "StorageStatus",
        "SDCardStatus",
        "TFCardStatus",
        "TotalSpacesize",
        "LeaveSpacesize",
        "SignalLevel",
        "Supported",
        "SupportedModes",
        "Options",
        "opt",
        "Range",
        "Unit",
        "State",
        "schema_version",
        "probe_mode",
        "probed_nodes",
        "node",
        "error_type",
        "error_detail",
        "field_key",
        "apply_mode",
        "restore_strategy",
        "accepted_values",
        "candidate",
        "readback_value",
        "original_value",
        "network_mode_options",
        "option",
    )
    HW_FIXTURE_SENSITIVE_KEY_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
        (
            "<REDACTED_MAC>",
            ("mac", "macaddress", "ethmac", "wifimac", "bssid"),
        ),
        (
            "<REDACTED_IP>",
            (
                "ip",
                "ipaddress",
                "staticip",
                "localip",
                "publicip",
                "gateway",
                "staticgateway",
                "netmask",
                "subnetmask",
                "dns",
                "dns1",
                "dns2",
                "staticpreferreddns",
                "staticalternatedns",
                "ntpserver",
                "serverip",
                "host",
            ),
        ),
        (
            "<REDACTED_DEVICE_ID>",
            ("deviceid", "id", "uid", "eseeid", "cloudid", "p2pid", "devid"),
        ),
        (
            "<REDACTED_SERIAL>",
            ("serial", "serialnumber", "sn", "devsn", "hwsn"),
        ),
        (
            "<REDACTED_SSID>",
            ("ssid", "wifissid", "apssid", "apn", "apnname"),
        ),
        (
            "<REDACTED_ICCID>",
            ("iccid", "simiccid", "simid", "imsi"),
        ),
        (
            "<REDACTED_IMEI>",
            ("imei", "meid", "modemimei"),
        ),
        (
            "<REDACTED_SECRET>",
            (
                "password",
                "passwd",
                "pass",
                "pwd",
                "verify",
                "token",
                "secret",
                "key",
                "psk",
                "authkey",
                "apikey",
                "username",
                "user",
                "apnuser",
                "apnpass",
                "phone",
                "email",
                "authorization",
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class SpikeTargetConfig:
    """Configuration for executing a Phase 0b camera relay spike session.

    Args:
        device_id: Camera EseeID or 10-digit numeric ID.
        username: Camera device username (e.g. ``admin``).
        password: Camera device password (never logged).
        channel: Camera channel index (0-based).
        stream_profile: 0 for Main HD or 1 for Sub SD.
        use_tls: Whether to connect to ``wss://<dash-ip>.kp2p.dvr163.com:19001``.
        duration_sec: Target run duration in seconds (0 runs until cancelled).
        probe_setup: Whether to run IPCam 2.1.0 ``CapabilitySet`` probe after auth.
    """

    device_id: str
    username: str
    password: str
    channel: int = 0
    stream_profile: int = 1
    use_tls: bool = False
    duration_sec: float = 600.0
    probe_setup: bool = True

    def __repr__(self) -> str:
        """Return safe representation with masked credentials."""
        return (
            f"SpikeTargetConfig(device_id={self.device_id!r}, "
            f"username={self.username!r}, password='***', "
            f"channel={self.channel}, stream_profile={self.stream_profile}, "
            f"use_tls={self.use_tls}, duration_sec={self.duration_sec})"
        )
