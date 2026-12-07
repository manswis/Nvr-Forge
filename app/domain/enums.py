"""Domain enumerations for KP2P streams, frame types, and connection states.

Architectural Layer: Domain Core (Zero external I/O imports).
"""

from __future__ import annotations

from enum import Enum, IntEnum, StrEnum


class StreamProfile(IntEnum):
    """KP2P camera stream quality profiles."""

    MAIN_HD = 0
    SUB_SD = 1


class StreamAction(IntEnum):
    """KP2P live stream control actions (P2PK 0x1e payload)."""

    CLOSE = 1
    OPEN = 2


class MediaFrameType(IntEnum):
    """MARF frame_type values observed at offset +24."""

    AUDIO = 0
    VIDEO_IDR = 1
    VIDEO_P = 2


class MediaCodec(str, Enum):
    """Normalized elementary stream codec identifiers."""

    H265 = "H265"
    H264 = "H264"
    AAC1 = "AAC1"


class SetupRpcMode(str, Enum):
    """Socket strategy used for IPCam 2.1.0 CMD_SETUP (0x50) queries."""

    SPLIT_CONTROL_APCONV = "apconv"
    SHARED_MEDIA_AMCONV = "amconv"


class CameraSessionOutcome(str, Enum):
    """Structured outcomes of a KP2P relay session attempt."""

    STREAMING_COMPLETED = "streaming_completed"
    CAMERA_OFFLINE = "camera_offline"
    AUTH_FAILED = "auth_failed"
    SLOT_BUSY = "slot_busy"
    PLACEHOLDER_BUSY = "placeholder_busy"
    STREAM_STALLED = "stream_stalled"
    PROTOCOL_ERROR = "protocol_error"


class RelayMode(str, Enum):
    """Transport mode selected for camera stream acquisition."""

    CLOUD_TCP = "cloud_tcp"
    LAN_SOUP = "lan_soup"


class RecordingStatus(str, Enum):
    """Integrity state of an indexed fMP4 clip."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    CORRUPT = "corrupt"


class CameraEventType(str, Enum):
    """Normalized camera lifecycle and health event identifiers."""

    ONLINE = "online"
    OFFLINE_ECODE = "offline_ecode"
    SLOT_BUSY = "slot_busy"
    PAUSED_FOR_APP = "paused_for_app"
    AUTH_FAILED = "auth_failed"
    USB_OFFLINE = "usb_offline"
    PTS_DRIFT = "pts_drift"
    STALL_2X_SEGMENT = "stall_2x_segment"
    CAMERA_DISABLED = "camera_disabled"
    MODE_LIVE_ONLY = "mode_live_only"
    SCHEDULE_WINDOW_END = "schedule_window_end"
    SCHEDULE_MISSED_BUSY = "schedule_missed_busy"
    SCHEDULE_MISSED_OFFLINE = "schedule_missed_offline"
    CAMERA_REBOOT = "camera_reboot"
    CAMERA_TIME_SYNCED = "camera_time_synced"


class UserRole(str, Enum):
    """Web RBAC role levels."""

    ADMIN = "admin"
    VIEWER = "viewer"


class CameraDriver(str, Enum):
    """Media acquisition and control driver class for a camera."""

    KP2P_CLOUD = "kp2p_cloud"
    KP2P_LAN = "kp2p_lan"
    ONVIF = "onvif"
    RTSP = "rtsp"


class NetworkScope(str, Enum):
    """Network billing/reachability scope controlling 4G safeguards."""

    WAN_4G = "wan_4g"
    LAN = "lan"


class ProviderCategory(str, Enum):
    """High-level grouping for camera discovery/configuration providers."""

    CLOUD = "cloud"
    LOCAL = "local"


class ProviderFieldKind(str, Enum):
    """Declarative UI input types rendered dynamically for provider plugins."""

    TEXT = "text"
    PASSWORD = "password"
    URL = "url"
    BOOLEAN = "boolean"


class StorageHealthReason(str, Enum):
    """Deterministic diagnostic reason codes emitted by UsbStorageGuard."""

    OK = "ok"
    MISSING_DIR = "missing_dir"
    SENTINEL_MISSING = "sentinel_missing"
    SAME_DEVICE_AS_ROOT = "same_device_as_root"
    UNSUPPORTED_FS = "unsupported_fs"
    READ_ONLY_MOUNT = "read_only_mount"
    WRITE_PROBE_FAILED = "write_probe_failed"


class LockQuotaPolicy(str, Enum):
    """Policy enforced when locked recordings exceed MAX_LOCKED_QUOTA_PCT."""

    BLOCK_NEW_LOCKS = "block_new_locks"
    UNPIN_OLDEST = "unpin_oldest"


class WebhookKind(str, Enum):
    """Supported outbound notification channel formatters."""

    NTFY = "ntfy"
    DISCORD = "discord"
    TELEGRAM = "telegram"
    HOME_ASSISTANT = "home_assistant"
    GENERIC_JSON = "generic_json"


class WorkerState(str, Enum):
    """Lifecycle states of a managed per-camera ingest worker."""

    IDLE = "idle"
    CONNECTING = "connecting"
    STREAMING = "streaming"
    OFFLINE_BACKOFF = "offline_backoff"
    SLOT_BUSY = "slot_busy"
    AUTH_LOCKED = "auth_locked"
    PAUSED_FOR_APP = "paused_for_app"
    CAP_REACHED = "cap_reached"
    STOPPED = "stopped"


class ProcessState(str, Enum):
    """Lifecycle states of a child process managed by ProcessSupervisor."""

    STARTING = "starting"
    RUNNING = "running"
    DRAINING = "draining"
    STOPPED = "stopped"
    FAILED = "failed"


class RecordingMode(str, Enum):
    """Per-camera recording policy governing background ingest and USB persistence."""

    CONTINUOUS = "continuous"
    SCHEDULED = "scheduled"
    LIVE_ONLY = "live_only"


class ConnectionIndicator(str, Enum):
    """Normalized live-stream connection state rendered on dashboard tiles and API."""

    DISABLED = "disabled"
    PAUSED = "paused"
    WAKING = "waking"
    LIVE = "live"
    BUSY = "busy"
    WAKE_TIMEOUT = "wake_timeout"
    OFFLINE = "offline"


class RecordingIndicator(str, Enum):
    """Observed disk-recording indicator strictly separating intent from actual writes."""

    RECORDING = "recording"
    STARTING = "starting"
    FAULT = "fault"
    LIVE_ONLY = "live_only"
    SCHEDULED_IDLE = "scheduled_idle"
    STOPPED = "stopped"


class FieldStatus(StrEnum):
    """Per-field hardware write/verify outcome returned by HardwareSettingsService."""

    APPLIED = "applied"
    PENDING_REBOOT = "pending_reboot"
    VERIFIED_MISMATCH = "verified_mismatch"
    UNSUPPORTED = "unsupported"
    BUSY = "busy"
    PAUSED = "paused"
    OFFLINE = "offline"
    TIMEOUT = "timeout"
    REJECTED = "rejected"


class HwRiskTier(StrEnum):
    """Operational risk tier for camera hardware fields and actions."""

    SAFE = "safe"
    DISRUPTIVE = "disruptive"
    DESTRUCTIVE = "destructive"


class HwApplyMode(StrEnum):
    """Whether a hardware setting applies live or requires a device reboot."""

    LIVE = "live"
    REBOOT = "reboot"
