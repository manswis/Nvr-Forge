"""Immutable domain value objects for relay discovery, wire headers, and media frames.

Architectural Layer: Domain Core (Zero side effects or I/O).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.domain.enums import (
    CameraDriver,
    ConnectionIndicator,
    LockQuotaPolicy,
    MediaCodec,
    MediaFrameType,
    NetworkScope,
    ProviderCategory,
    ProviderFieldKind,
    RecordingIndicator,
    RecordingMode,
    StorageHealthReason,
    UserRole,
    WebhookKind,
    WorkerState,
)


def _format_relay_hostname(ipv4: str) -> str:
    """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
    dashed_ip = ipv4.replace(".", "-")
    return f"{dashed_ip}.kp2p.dvr163.com"


@dataclass(frozen=True, slots=True)
class RelayEndpoint:
    """Resolved KP2P Stage 1 dispatcher coordinates and session tokens from clientV2."""

    ipv4: str
    tcp_port: int
    ssl_port: int
    sid: int
    apconv: int
    amconv: int
    adconv: int
    force_tcp: bool
    raw_extconv: tuple[int, ...] = ()

    @property
    def relay_hostname(self) -> str:
        """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
        return _format_relay_hostname(self.ipv4)


@dataclass(frozen=True, slots=True)
class MediaRelayTarget:
    """Stage 2 KP2P media relay host and port returned by Dispatcher cmd=0x10."""

    ipv4: str
    port: int

    @property
    def relay_hostname(self) -> str:
        """Compute dashed KP2P relay hostname for Host header and TLS SNI."""
        return _format_relay_hostname(self.ipv4)


@dataclass(frozen=True, slots=True)
class IotPacket:
    """Decoded outer 0xABBCCDDE KP2P transport packet."""

    cmd: int
    version: int
    seq: int
    sid: int
    reserved: int
    ecode: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class P2pkPacket:
    """Decoded inner P2PK (0x4B503250) control packet."""

    version: int
    req_id: int
    cmd: int
    result: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class MediaFrame:
    """Decoded video or audio frame extracted cleanly from MARF + 64."""

    codec: MediaCodec
    frame_type: MediaFrameType
    channel: int
    pts_ms: int
    frame_len: int
    fps_or_rate: int
    width_or_bits: int
    height_or_channels: int
    payload: bytes

    @property
    def is_video(self) -> bool:
        """Return True if this frame carries compressed video."""
        return self.frame_type in (MediaFrameType.VIDEO_IDR, MediaFrameType.VIDEO_P)

    @property
    def is_keyframe(self) -> bool:
        """Return True if this frame is a video IDR keyframe."""
        return self.frame_type == MediaFrameType.VIDEO_IDR


@dataclass(frozen=True, slots=True)
class SpikeMetrics:
    """Summary telemetry produced by a Phase 0b spike session."""

    outcome: str
    video_frames: int
    audio_frames: int
    bytes_received: int
    bytes_muxed_ts: int
    keepalives_sent: int
    keepalive_acks: int
    elapsed_sec: float
    used_setup_mode: str | None = None
    capabilities: dict[str, object] | None = None
    first_video_codec: str | None = None
    first_resolution: str | None = None
    first_fps: int | None = None
    error_detail: str | None = None


@dataclass(frozen=True, slots=True)
class TrueCloudSession:
    """Ephemeral session returned by TrueCloud login_v2 for one-time camera sync."""

    access_token: str
    refresh_token: str
    esee_user: str
    nickname: str
    expires_in: int

    def __repr__(self) -> str:
        """Return safe representation redacting cloud bearer tokens."""
        return (
            f"TrueCloudSession(esee_user={self.esee_user!r}, "
            f"nickname={self.nickname!r}, expires_in={self.expires_in}, access_token='***')"
        )


@dataclass(frozen=True, slots=True)
class DiscoveredCamera:
    """Camera discovered from a cloud or local provider ready for NVR-Forge import."""

    esee_id: str
    numeric_id: str
    nickname: str
    device_user: str
    device_password: str
    channel_count: int
    device_type: str
    status: int
    monopoly: bool
    driver: str = CameraDriver.KP2P_CLOUD.value
    network_scope: str = NetworkScope.WAN_4G.value
    source_config: dict[str, str] | None = None

    def __repr__(self) -> str:
        """Return safe representation with masked device password and source credentials."""
        return (
            f"DiscoveredCamera(esee_id={self.esee_id!r}, numeric_id={self.numeric_id!r}, "
            f"nickname={self.nickname!r}, device_user={self.device_user!r}, "
            f"device_password='***', driver={self.driver!r}, "
            f"network_scope={self.network_scope!r}, channel_count={self.channel_count}, "
            f"status={self.status})"
        )


@dataclass(frozen=True, slots=True)
class ProviderFieldSpec:
    """Declarative input field schema exported by a camera provider plugin."""

    key: str
    label: str
    kind: ProviderFieldKind
    required: bool = True
    secret: bool = False
    placeholder: str = ""
    help_text: str = ""


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """Static metadata describing a pluggable camera provider for dropdown & Settings UI."""

    provider_id: str
    display_name: str
    category: ProviderCategory
    driver: CameraDriver
    network_scope: NetworkScope
    description: str
    supports_resync: bool
    supports_saved_credentials: bool
    fields: tuple[ProviderFieldSpec, ...]


@dataclass(frozen=True, slots=True)
class ProviderAccountRecord:
    """Persisted multi-provider account entry with opt-in AES-256-GCM credentials."""

    id: str
    provider_type: str
    display_name: str
    account_label: str
    credentials_enc: str | None = None
    last_sync_at: str | None = None
    enabled: bool = True
    created_at: str = ""

    def __repr__(self) -> str:
        """Return safe representation omitting encrypted credentials blob."""
        has_creds = self.credentials_enc is not None
        return (
            f"ProviderAccountRecord(id={self.id!r}, provider_type={self.provider_type!r}, "
            f"display_name={self.display_name!r}, account_label={self.account_label!r}, "
            f"has_credentials={has_creds}, enabled={self.enabled})"
        )


@dataclass(frozen=True, slots=True)
class RtspSourceConfig:
    """Validated local RTSP/ONVIF stream URL pair for MediaMTX direct-pull ingestion."""

    main_rtsp_url: str
    sub_rtsp_url: str | None = None
    transport: str = "tcp"

    def __repr__(self) -> str:
        """Return safe representation without leaking embedded RTSP passwords."""
        return (
            f"RtspSourceConfig(has_main=True, has_sub={self.sub_rtsp_url is not None}, "
            f"transport={self.transport!r})"
        )


@dataclass(frozen=True, slots=True)
class CameraRecord:
    """Persisted camera row stored on internal control-plane SQLite DB."""

    id: str
    name: str
    device_id: str
    channel: int
    username: str
    password_enc: str
    relay_mode: str = "cloud_tcp"
    default_stream: int = 1
    record_audio: bool = True
    auto_revert_min: int = 15
    monthly_cap_gb: float | None = None
    retention_days_override: int | None = None
    segment_sec_override: int | None = None
    timezone: str = "UTC"
    enabled: bool = True
    capabilities_json: str | None = None
    last_seen_at: str | None = None
    paused_until_utc: str | None = None
    last_error_code: str | None = None
    last_snapshot_path: str | None = None
    driver: str = CameraDriver.KP2P_CLOUD.value
    provider_account_id: str | None = None
    source_config_enc: str | None = None
    network_scope: str = NetworkScope.WAN_4G.value
    recording_mode: str = RecordingMode.CONTINUOUS.value
    recording_schedule_json: str = "[]"
    expected_offline_until_utc: str | None = None
    timezone_confirmed: bool = False

    def __repr__(self) -> str:
        """Return safe representation redacting encrypted secret blobs."""
        return (
            f"CameraRecord(id={self.id!r}, name={self.name!r}, "
            f"device_id={self.device_id!r}, channel={self.channel}, "
            f"driver={self.driver!r}, network_scope={self.network_scope!r}, "
            f"enabled={self.enabled}, recording_mode={self.recording_mode!r})"
        )


@dataclass(frozen=True, slots=True)
class RecordingClip:
    """Indexed fMP4 recording clip tracked in SQLite and stored on USB /storage."""

    id: str
    camera_id: str
    start_utc: str
    end_utc: str
    duration_sec: float
    size_bytes: int
    stream_type: int
    codec: str
    width: int
    height: int
    has_audio: bool
    file_path: str
    is_locked: bool
    status: str
    sprite_rel_path: str | None = None
    sprite_meta_json: str | None = None


@dataclass(frozen=True, slots=True)
class EventEntry:
    """Immutable camera lifecycle/storage event row."""

    id: int
    ts_utc: str
    camera_id: str | None
    event_type: str
    detail: str


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Immutable security audit trail record for admin/device mutations."""

    id: int
    ts_utc: str
    actor: str
    action: str
    target: str
    detail: str


@dataclass(frozen=True, slots=True)
class UserRecord:
    """Persisted NVR-Forge web user record."""

    id: str
    username: str
    password_hash: str
    role: str
    created_at: str

    def __repr__(self) -> str:
        """Return safe representation omitting password hash."""
        return f"UserRecord(id={self.id!r}, username={self.username!r}, role={self.role!r})"


@dataclass(frozen=True, slots=True)
class ApiKeyRecord:
    """Persisted NVR-Forge Bearer API key metadata (stores SHA-256 hash, never plaintext)."""

    id: str
    user_id: str
    name: str
    key_prefix: str
    key_hash: str
    role: str
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None

    def __repr__(self) -> str:
        """Return safe representation omitting key_hash."""
        return (
            f"ApiKeyRecord(id={self.id!r}, name={self.name!r}, "
            f"key_prefix={self.key_prefix!r}, role={self.role!r}, "
            f"revoked={self.revoked_at is not None})"
        )


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    """Authenticated caller identity resolved from session cookie, Bearer key, or no-auth mode."""

    user_id: str
    username: str
    role: UserRole
    auth_method: str


@dataclass(frozen=True, slots=True)
class MountEntry:
    """Single parsed mount table entry from ``/proc/mounts``."""

    device: str
    mount_point: str
    fs_type: str
    options: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiskUsageStats:
    """Filesystem capacity snapshot in bytes for storage monitoring and retention."""

    total_bytes: int
    used_bytes: int
    free_bytes: int


@dataclass(frozen=True, slots=True)
class StorageHealthStatus:
    """Result of a USB storage health probe."""

    healthy: bool
    reason: StorageHealthReason
    detail: str
    fs_type: str | None = None
    free_bytes: int | None = None
    total_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class ProbedMediaInfo:
    """Normalized media metadata extracted from a finished ``fMP4`` clip via ``ffprobe``."""

    duration_sec: float
    codec: str
    width: int
    height: int
    has_audio: bool


@dataclass(frozen=True, slots=True)
class IndexResult:
    """Outcome of indexing one segment file."""

    clip: RecordingClip | None
    action: str
    detail: str


@dataclass(frozen=True, slots=True)
class ReconcileSummary:
    """Counts produced by scanning storage for orphan clips, empty partials, and sidecars."""

    indexed: int
    deleted_empty: int
    locks_restored: int
    skipped: int


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Effective retention and locked-clip quota rules applied by RetentionReaper."""

    default_retention_days: int
    max_storage_gb: float = 0.0
    min_free_disk_gb: float = 10.0
    max_locked_quota_pct: int = 25
    lock_quota_policy: LockQuotaPolicy = LockQuotaPolicy.BLOCK_NEW_LOCKS


@dataclass(frozen=True, slots=True)
class RetentionRunSummary:
    """Telemetry returned by a single RetentionReaper execution cycle."""

    skipped_clock_unsynced: bool
    expired_deleted: int
    quota_deleted: int
    locked_unpinned: int
    leased_skipped: int
    freed_bytes: int
    dirs_pruned: int
    locked_quota_exceeded: bool


@dataclass(frozen=True, slots=True)
class AlertMessage:
    """Normalized system alert payload formatted by outbound webhook adapters."""

    event_type: str
    title: str
    body: str
    severity: str = "warning"
    camera_id: str | None = None
    ts_utc: str = ""


@dataclass(frozen=True, slots=True)
class WebhookTarget:
    """Configured outbound alert destination (redacts secret URL/token in repr)."""

    kind: WebhookKind
    url: str
    token: str | None = None
    chat_id: str | None = None
    enabled: bool = True

    def __repr__(self) -> str:
        """Return safe representation omitting webhook URL secrets and bearer tokens."""
        return (
            f"WebhookTarget(kind={self.kind.value!r}, enabled={self.enabled}, "
            f"has_token={self.token is not None})"
        )


@dataclass(frozen=True, slots=True)
class WebhookDispatchResult:
    """Outcome of one WebhookNotifier dispatch attempt."""

    sent: bool
    suppressed_by_cooldown: bool
    status_code: int | None
    detail: str


@dataclass(frozen=True, slots=True)
class WorkerTelemetry:
    """Immutable point-in-time snapshot of a per-camera stream worker."""

    camera_id: str
    state: WorkerState
    active_stream: int
    dropped_frames: int
    bytes_rx: int
    reconnect_attempts: int
    pts_drift_warnings: int
    last_error: str | None = None
    recording_started_mono: float | None = None
    last_segment_write_mono: float | None = None
    mediamtx_recording: bool = False


@dataclass(frozen=True, slots=True)
class EffectiveCameraState:
    """Pure unified connection & observed-write recording state for a single camera."""

    connection: ConnectionIndicator
    recording: RecordingIndicator
    should_record: bool
    degraded_reason: str | None = None
    next_transition_utc: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProcessSpec:
    """Declarative child-process specification supervised by ProcessSupervisor."""

    name: str
    command: tuple[str, ...]
    drain_order: int
    critical: bool = True


@dataclass(frozen=True, slots=True)
class DrainReport:
    """Summary emitted after PID-1 ProcessSupervisor completes graceful SIGTERM shutdown."""

    stopped_names: tuple[str, ...]
    force_killed_names: tuple[str, ...]
    orphan_reaped_count: int


@dataclass(frozen=True, slots=True)
class ClockSyncStatus:
    """Result of verifying NVR host NTP synchronization before syncing camera clocks."""

    verified: bool
    source: str
    offset_sec: float | None
    detail: str
