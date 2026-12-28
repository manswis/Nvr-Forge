"""Segregated Protocol contracts for dependency inversion across NVR-Forge.

Architectural Layer: Domain Core.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from app.domain.models import (
    AlertMessage,
    ApiKeyRecord,
    AuditEntry,
    CameraRecord,
    ClockSyncStatus,
    DiscoveredCamera,
    DiskUsageStats,
    EventEntry,
    MountEntry,
    ProbedMediaInfo,
    ProcessSpec,
    ProviderAccountRecord,
    ProviderDescriptor,
    RecordingClip,
    UserRecord,
    WebhookTarget,
)
from app.domain.telemetry import (
    DailyCameraVolume,
    IncidentNoteRecord,
    IncidentRecord,
    TelemetrySampleRow,
)


class Clock(Protocol):
    """Monotonic and UTC epoch clock abstraction for deterministic testing."""

    def now_epoch_sec(self) -> int:
        """Return current Unix wall-clock epoch seconds."""
        ...

    def monotonic(self) -> float:
        """Return monotonic seconds independent of system wall-clock jumps."""
        ...


class BlockCipher(Protocol):
    """Fixed-block symmetric cipher contract used for KP2P device auth fields."""

    def encrypt_zero_padded_32(self, value: str) -> bytes:
        """Encrypt a string padded with NUL bytes to 32 bytes."""
        ...


class HttpClient(Protocol):
    """Minimal asynchronous HTTP GET abstraction for relay discovery."""

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute an HTTP GET request and return ``(status_code, body_text)``."""
        ...


class BinaryStreamTransport(Protocol):
    """Bidirectional binary message stream abstraction (WebSocket or mock)."""

    async def send_bytes(self, data: bytes) -> None:
        """Transmit one complete binary frame."""
        ...

    async def recv_bytes(self, timeout_sec: float) -> bytes | None:
        """Receive one binary frame, returning None when closed cleanly."""
        ...

    async def close(self) -> None:
        """Close the underlying transport gracefully."""
        ...


class BinaryTransportFactory(Protocol):
    """Factory creating connected BinaryStreamTransport sessions."""

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        """Open a binary transport connection to the target relay endpoint."""
        ...


class TsPacketSink(Protocol):
    """Consumer accepting 188-byte-aligned MPEG-TS byte chunks."""

    def write(self, chunk: bytes) -> None:
        """Write muxed MPEG-TS bytes downstream."""
        ...

    def flush(self) -> None:
        """Flush buffered bytes if applicable."""
        ...


class FormHttpClient(Protocol):
    """Async HTTP GET/POST/PATCH/DELETE abstraction for TrueCloud and MediaMTX APIs."""

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute HTTP GET and return ``(status_code, body_text)``."""
        ...

    async def post_form(
        self,
        url: str,
        form_data: dict[str, str],
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute URL-encoded HTTP POST and return ``(status_code, body_text)``."""
        ...

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Execute JSON HTTP request (POST/PATCH/DELETE/GET) and return status & body."""
        ...


class SecretVault(Protocol):
    """Authenticated encryption contract for storing credentials and webhook secrets at rest."""

    def encrypt(self, plaintext: str) -> str:
        """Encrypt UTF-8 plaintext into an authenticated versioned token."""
        ...

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt and verify integrity of a versioned vault token."""
        ...


class CameraRepository(Protocol):
    """Persistence contract for camera records."""

    def upsert(self, camera: CameraRecord) -> None:
        """Insert or update a camera row keyed by id or (device_id, channel)."""
        ...

    def get_by_id(self, camera_id: str) -> CameraRecord | None:
        """Return camera by primary ID or None if missing."""
        ...

    def list_all(self) -> list[CameraRecord]:
        """Return all cameras sorted deterministically by name and channel."""
        ...

    def list_by_provider_account(self, provider_account_id: str) -> list[CameraRecord]:
        """Return all cameras associated with a specific provider account."""
        ...

    def update_runtime_state(
        self,
        camera_id: str,
        last_seen_at: str | None = None,
        paused_until_utc: str | None = None,
        last_error_code: str | None = None,
        capabilities_json: str | None = None,
        last_snapshot_path: str | None = None,
    ) -> None:
        """Update non-credential operational state columns for one camera."""
        ...

    def update_recording_config_batch(
        self,
        camera_ids: Sequence[str],
        recording_mode: str,
        recording_schedule_json: str,
    ) -> int:
        """Atomically update ``recording_mode`` and schedule JSON across target cameras."""
        ...

    def set_expected_offline_until(
        self,
        camera_id: str,
        expected_offline_until_utc: str | None,
    ) -> None:
        """Persist or clear bounded reboot expected-offline grace deadline in SQLite."""
        ...

    def delete(self, camera_id: str) -> bool:
        """Delete a camera row and return True if removed."""
        ...


class RecordingRepository(Protocol):
    """Persistence contract for indexed fMP4 clips."""

    def upsert_clip(self, clip: RecordingClip) -> None:
        """Insert or update an indexed clip record."""
        ...

    def get_by_id(self, clip_id: str) -> RecordingClip | None:
        """Fetch clip by primary ID or None."""
        ...

    def list_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
    ) -> list[RecordingClip]:
        """Return clips overlapping ``[start_utc, end_utc]`` ordered chronologically."""
        ...

    def summarize_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        locked_only: bool = False,
    ) -> tuple[int, int, float]:
        """Return SQL aggregate ``(clip_count, total_bytes, total_duration_sec)`` in range."""
        ...

    def list_in_range_for_cameras(
        self,
        camera_ids: Sequence[str],
        start_utc: str,
        end_utc: str,
    ) -> dict[str, list[RecordingClip]]:
        """Batch-fetch overlapping clips for multiple cameras in one SQL query."""
        ...

    def list_intervals_in_range(
        self,
        camera_ids: Sequence[str] | None,
        start_utc: str,
        end_utc: str,
    ) -> list[tuple[str, str]]:
        """Return lightweight ``(start_utc, end_utc)`` pairs overlapping a UTC range."""
        ...

    def set_locked(self, clip_id: str, locked: bool) -> bool:
        """Toggle locked state on a clip; returns True if clip existed."""
        ...

    def list_expired_unlocked(self, camera_id: str, cutoff_utc: str) -> list[RecordingClip]:
        """Return unlocked clips older than ``cutoff_utc`` ordered oldest-first."""
        ...

    def list_oldest_unlocked(self, limit: int) -> list[RecordingClip]:
        """Return oldest unlocked clips across cameras for emergency quota pruning."""
        ...

    def list_oldest_locked(self, limit: int) -> list[RecordingClip]:
        """Return oldest locked clips across cameras for locked-quota policy enforcement."""
        ...

    def total_bytes_summary(self) -> tuple[int, int]:
        """Return ``(total_bytes, locked_bytes)`` across all indexed recordings."""
        ...

    def delete_by_ids(self, clip_ids: list[str]) -> int:
        """Delete clip metadata rows by ID list and return row count removed."""
        ...

    def set_sprite_metadata(
        self,
        clip_id: str,
        sprite_rel_path: str | None,
        sprite_meta_json: str | None,
    ) -> bool:
        """Persist or clear trickplay sprite path and JSON descriptor for one clip."""
        ...

    def list_missing_sprites(self, limit: int) -> list[RecordingClip]:
        """Return newest indexed clips lacking a generated trickplay sprite sheet."""
        ...

    def summarize_daily_volume_by_camera(
        self,
        start_utc: str,
        end_utc: str,
    ) -> list[DailyCameraVolume]:
        """Return grouped daily byte totals per camera across ``[start_utc, end_utc)``."""
        ...


class TelemetryRepository(Protocol):
    """Persistence contract for 5-minute telemetry ring buffer and shared incident state."""

    def upsert_samples(self, samples: Sequence[TelemetrySampleRow]) -> None:
        """Insert or replace 5-minute bucketed telemetry samples."""
        ...

    def list_samples_in_range(self, start_utc: str, end_utc: str) -> list[TelemetrySampleRow]:
        """Return all camera & host samples in ``[start_utc, end_utc]`` ordered chronologically."""
        ...

    def prune_samples_before(self, cutoff_utc: str) -> int:
        """Delete samples older than ``cutoff_utc``; returns deleted row count."""
        ...

    def upsert_incident(self, incident: IncidentRecord) -> None:
        """Insert or update an outage incident preserving existing ack metadata."""
        ...

    def ensure_incident_exists(
        self,
        incident_key: str,
        camera_id: str,
        started_at_utc: str,
    ) -> None:
        """Ensure parent incident row exists before attaching notes or acks."""
        ...

    def set_incident_ack(
        self,
        incident_key: str,
        ack_at_utc: str | None,
        ack_by: str | None,
    ) -> bool:
        """Set or clear incident acknowledgement metadata; returns True if updated."""
        ...

    def list_incidents_in_range(self, start_utc: str, end_utc: str) -> list[IncidentRecord]:
        """Return persisted incidents overlapping ``[start_utc, end_utc]``."""
        ...

    def add_incident_note(
        self,
        incident_key: str,
        created_at_utc: str,
        author: str,
        note_text: str,
    ) -> IncidentNoteRecord:
        """Append a bounded investigation note to an incident."""
        ...

    def list_notes_for_incidents(
        self,
        incident_keys: Sequence[str],
    ) -> dict[str, list[IncidentNoteRecord]]:
        """Batch-fetch investigation notes grouped by ``incident_key``."""
        ...


class EventRepository(Protocol):
    """Persistence contract for events, audit_log, and daily bandwidth telemetry."""

    def append_event(self, ts_utc: str, camera_id: str | None, event_type: str, detail: str) -> None:
        """Record an operational camera/storage lifecycle event."""
        ...

    def list_events(self, camera_id: str | None = None, limit: int = 100) -> list[EventEntry]:
        """Return recent events optionally filtered by camera_id."""
        ...

    def list_events_in_range(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
    ) -> list[EventEntry]:
        """Return chronological camera and system-wide events within ``[start_utc, end_utc]``."""
        ...

    def list_events_in_range_for_cameras(
        self,
        camera_ids: Sequence[str],
        start_utc: str,
        end_utc: str,
    ) -> dict[str, list[EventEntry]]:
        """Batch-fetch camera and system-wide events across multiple cameras in one SQL query."""
        ...

    def append_audit(self, ts_utc: str, actor: str, action: str, target: str, detail: str) -> None:
        """Record an immutable security audit entry."""
        ...

    def list_audit(self, limit: int = 100) -> list[AuditEntry]:
        """Return newest audit log entries."""
        ...

    def add_bandwidth_usage(self, day_utc: str, camera_id: str, bytes_rx: int, clips_delta: int = 0) -> None:
        """Atomically increment per-camera daily RX bytes and clip count."""
        ...

    def sum_bandwidth_since(self, camera_id: str, start_day_utc: str) -> int:
        """Return cumulative bytes_rx from ``start_day_utc`` inclusive."""
        ...


class SettingsRepository(Protocol):
    """Persistence contract for key/value configuration and web users."""

    def get_setting(self, key: str) -> str | None:
        """Fetch raw JSON/ciphertext string for setting ``key``."""
        ...

    def set_setting(self, key: str, value_json: str, updated_at: str) -> None:
        """Insert or update setting ``key``."""
        ...

    def upsert_user(self, user: UserRecord) -> None:
        """Insert or update user account."""
        ...

    def get_user_by_username(self, username: str) -> UserRecord | None:
        """Look up user by exact unique username."""
        ...

    def count_users(self) -> int:
        """Return number of configured local web accounts."""
        ...


class ProviderAccountRepository(Protocol):
    """Persistence contract for configured cloud/local camera provider accounts."""

    def upsert(self, account: ProviderAccountRecord) -> None:
        """Insert or update a provider account row."""
        ...

    def get_by_id(self, account_id: str) -> ProviderAccountRecord | None:
        """Return provider account by ID or None if absent."""
        ...

    def list_all(self) -> list[ProviderAccountRecord]:
        """Return all configured provider accounts ordered by display name."""
        ...

    def mark_synced(self, account_id: str, synced_at_utc: str) -> bool:
        """Record latest successful sync timestamp; returns True if account existed."""
        ...

    def delete(self, account_id: str) -> bool:
        """Remove a provider account row and return True if removed."""
        ...


class CameraProviderPlugin(Protocol):
    """Open/Closed plugin contract for discovering cameras from any cloud or local provider."""

    @property
    def descriptor(self) -> ProviderDescriptor:
        """Return static metadata and UI field schema for this provider."""
        ...

    def validate_inputs(self, inputs: dict[str, str]) -> dict[str, str]:
        """Validate and normalize provider form fields, raising ValidationError on bad input."""
        ...

    async def discover_cameras(self, inputs: dict[str, str]) -> list[DiscoveredCamera]:
        """Authenticate or inspect source and return normalized DiscoveredCamera entries."""
        ...


class MountInspector(Protocol):
    """OS mount-table, device-ID, and disk-capacity inspection contract for DIP."""

    def read_mounts(self) -> list[MountEntry]:
        """Return parsed mount entries from the host OS."""
        ...

    def stat_device_id(self, path: Path) -> int:
        """Return POSIX ``st_dev`` device identifier for ``path``."""
        ...

    def disk_usage(self, path: Path) -> DiskUsageStats:
        """Return total/used/free bytes for the filesystem hosting ``path``."""
        ...


class MediaProber(Protocol):
    """Media container inspection contract extracting duration, codec, resolution, and audio."""

    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        """Inspect ``file_path`` and return ProbedMediaInfo or None if unreadable/corrupt."""
        ...


class WebhookFormatter(Protocol):
    """Open/Closed outbound alert formatter converting AlertMessage into HTTP request parts."""

    def format_request(
        self,
        target: WebhookTarget,
        alert: AlertMessage,
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        """Return ``(url, json_body, headers)`` for dispatching ``alert`` to ``target``."""
        ...


class ManagedProcess(Protocol):
    """Minimal async-friendly subprocess handle contract for PID-1 ProcessSupervisor."""

    @property
    def pid(self) -> int:
        """Return OS process identifier."""
        ...

    @property
    def returncode(self) -> int | None:
        """Return exit status code if exited, or None while running."""
        ...

    def send_sigterm(self) -> None:
        """Deliver SIGTERM to request graceful shutdown."""
        ...

    def send_sigkill(self) -> None:
        """Deliver SIGKILL when graceful drain times out."""
        ...

    async def wait(self, timeout_sec: float) -> int | None:
        """Await exit up to ``timeout_sec``, returning exit code or None on timeout."""
        ...


class ProcessLauncher(Protocol):
    """Factory spawning ManagedProcess instances from ProcessSpec definitions."""

    async def spawn(self, spec: ProcessSpec) -> ManagedProcess:
        """Launch child process described by ``spec``."""
        ...


class AuthRepository(Protocol):
    """Persistence contract for local web users and hashed Bearer API keys."""

    def upsert_user(self, user: UserRecord) -> None:
        """Insert or update a local web user account."""
        ...

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        """Return user by primary ID or None if absent."""
        ...

    def get_user_by_username(self, username: str) -> UserRecord | None:
        """Return user by exact unique username or None if absent."""
        ...

    def list_users(self) -> list[UserRecord]:
        """Return all users ordered deterministically by username."""
        ...

    def delete_user(self, user_id: str) -> bool:
        """Delete user by ID and return True if removed."""
        ...

    def count_users(self) -> int:
        """Return total number of configured local web accounts."""
        ...

    def insert_api_key(self, record: ApiKeyRecord) -> None:
        """Persist a newly minted hashed Bearer API key."""
        ...

    def get_api_key_by_hash(self, key_hash: str) -> ApiKeyRecord | None:
        """Look up API key metadata by SHA-256 digest."""
        ...

    def list_api_keys(self, user_id: str | None = None) -> list[ApiKeyRecord]:
        """List API keys globally or scoped to one ``user_id``."""
        ...

    def touch_api_key(self, key_id: str, used_at_utc: str) -> None:
        """Update ``last_used_at`` timestamp for an active API key."""
        ...

    def revoke_api_key(self, key_id: str, revoked_at_utc: str) -> bool:
        """Mark an API key revoked; returns True if an active key was revoked."""
        ...


class PasswordHasher(Protocol):
    """Password hashing and constant-time verification contract (Argon2id)."""

    def hash_password(self, plaintext: str) -> str:
        """Return salted password hash suitable for at-rest storage."""
        ...

    def verify_password(self, stored_hash: str, candidate: str) -> bool:
        """Return True iff ``candidate`` matches ``stored_hash``."""
        ...


class RecorderIpcClient(Protocol):
    """Async control-plane client sending JSON-RPC commands to ``nvr-recorder``."""

    async def call(
        self,
        action: str,
        params: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Invoke one recorder IPC action and return decoded JSON envelope."""
        ...


class ProxyHttpClient(Protocol):
    """Async HTTP proxy transport forwarding raw payloads to loopback MediaMTX."""

    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:
        """Forward HTTP request and return ``(status_code, response_headers, body_bytes)``."""
        ...


class MediaTranscoder(Protocol):
    """FFmpeg media transform contract for compat H.264 cache, concat, and snapshots."""

    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        """Transcode an H.265 fMP4 clip into browser-universal H.264/AAC MP4 atomically."""
        ...

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        """Losslessly concatenate ordered MP4 clips via FFmpeg ``-c copy``."""
        ...

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        """Capture one JPEG frame from loopback RTSP path atomically."""
        ...


class NetSdkTransport(Protocol):
    """Async IPCam 2.1.0 CMD_SETUP (P2PK 0x50) transport contract."""

    async def send_setup_rpc(
        self,
        camera: CameraRecord,
        password: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:
        """Execute one IPCam 2.1.0 JSON setup request and return parsed JSON reply."""
        ...


class ClockSyncChecker(Protocol):
    """Host NTP clock verification contract (SNTP primary + kernel adjtimex fallback)."""

    async def check(self) -> ClockSyncStatus:
        """Verify whether the NVR host clock is synchronized within safe bounds."""
        ...
