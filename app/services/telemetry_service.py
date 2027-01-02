"""Application service orchestrating View 3 telemetry windows, live overlay, and triage.

Architectural Layer: Application Service / Telemetry Control Plane (Phase T2).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import AppConstants
from app.domain.enums import UserRole, WorkerState
from app.domain.errors import AuthorizationError, ValidationError
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    RecorderIpcClient,
    RecordingRepository,
    TelemetryRepository,
)
from app.domain.models import AuthPrincipal, WorkerTelemetry
from app.domain.recording_index import parse_utc_iso
from app.domain.schedule import compute_effective_state
from app.domain.telemetry import (
    AlertRuleStatus,
    AlignedCameraSeries,
    AlignedHostSeries,
    DailyCameraVolume,
    IncidentNoteRecord,
    IncidentView,
    TelemetrySampleRow,
    align_samples_grid,
    bucket_utc_floor,
    build_incidents_and_ladder,
    evaluate_alert_rules,
    format_bucket_utc,
    project_storage_days_left,
)
from app.services.retention_reaper import SystemClock
from app.services.settings_service import SettingsService
from app.services.usb_guard import UsbStorageGuard

_MINUTES_PER_BUCKET = AppConstants.TELEMETRY_BUCKET_SEC // AppConstants.SECONDS_PER_MINUTE


@dataclass(frozen=True, slots=True)
class TelemetryWindowResult:
    """Aggregated View 3 telemetry payload returned by ``TelemetryService.get_window``."""

    generated_utc: str
    hours: int
    tz: str
    recorder_connected: bool
    storage_healthy: bool
    storage_reason: str
    storage_fs_type: str | None
    storage_free_bytes: int | None
    rate_gb_per_day: float
    days_left: float | None
    bucket_keys: tuple[str, ...]
    rules: tuple[AlertRuleStatus, ...]
    camera_names: dict[str, str]
    camera_scopes: dict[str, str]
    camera_series: dict[str, AlignedCameraSeries]
    host_series: AlignedHostSeries
    incidents: tuple[IncidentView, ...]
    volume_14d: tuple[DailyCameraVolume, ...]


def _parse_worker_map(raw_workers: object) -> dict[str, WorkerTelemetry]:
    """Parse IPC ``health`` workers dict safely into ``WorkerTelemetry`` instances."""
    if not isinstance(raw_workers, dict):
        return {}
    out: dict[str, WorkerTelemetry] = {}
    for cid, entry in raw_workers.items():
        if not isinstance(entry, dict):
            continue
        try:
            state = WorkerState(str(entry.get("state", "")))
        except ValueError:
            continue
        out[str(cid)] = WorkerTelemetry(
            camera_id=str(cid),
            state=state,
            active_stream=int(entry.get("active_stream", 1))
            if isinstance(entry.get("active_stream"), int)
            else 1,
            dropped_frames=int(entry.get("dropped_frames", 0))
            if isinstance(entry.get("dropped_frames"), int)
            else 0,
            bytes_rx=int(entry.get("bytes_rx", 0))
            if isinstance(entry.get("bytes_rx"), int)
            else 0,
            reconnect_attempts=int(entry.get("reconnect_attempts", 0))
            if isinstance(entry.get("reconnect_attempts"), int)
            else 0,
            pts_drift_warnings=int(entry.get("pts_drift_warnings", 0))
            if isinstance(entry.get("pts_drift_warnings"), int)
            else 0,
            mediamtx_recording=bool(entry.get("mediamtx_recording", False)),
        )
    return out


class TelemetryService:
    """Coordinates telemetry window alignment, live tail overlay, and shared incident triage."""

    def __init__(
        self,
        *,
        telemetry_repo: TelemetryRepository,
        recording_repo: RecordingRepository,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        settings_service: SettingsService,
        usb_guard: UsbStorageGuard,
        clock: Clock | None = None,
        ipc_client: RecorderIpcClient | None = None,
    ) -> None:
        self._telemetry_repo = telemetry_repo
        self._recording_repo = recording_repo
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._settings = settings_service
        self._usb_guard = usb_guard
        self._clock: Clock = clock or SystemClock()
        self._ipc_client = ipc_client

    def _now_utc(self) -> datetime:
        """Return current UTC datetime from injected clock."""
        return datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)

    async def _fetch_live_workers(self) -> tuple[bool, dict[str, WorkerTelemetry]]:
        """Best-effort live recorder IPC query for fresh trailing-bucket overlay."""
        if self._ipc_client is None:
            return False, {}
        try:
            reply = await self._ipc_client.call("health")
        except (OSError, TimeoutError):
            return False, {}
        data = reply.get("data")
        if not reply.get("ok") or not isinstance(data, dict):
            return False, {}
        return True, _parse_worker_map(data.get("workers"))

    async def get_window(
        self,
        hours: int = 24,
        end_utc: str | None = None,
        tz_name: str = "UTC",
    ) -> TelemetryWindowResult:
        """Build aligned 5-minute telemetry series, alert rules, incidents, and 14d volumes."""
        if hours not in AppConstants.TELEMETRY_ALLOWED_HOURS:
            raise ValidationError(
                f"hours must be one of {AppConstants.TELEMETRY_ALLOWED_HOURS}, got {hours}"
            )
        clean_tz = tz_name.strip() or "UTC"
        try:
            ZoneInfo(clean_tz)
        except ZoneInfoNotFoundError as exc:
            raise ValidationError(f"Invalid IANA timezone: {clean_tz!r}") from exc

        now_dt = self._now_utc()
        end_dt = parse_utc_iso(end_utc) if end_utc is not None else now_dt
        end_floor = bucket_utc_floor(end_dt)
        bucket_count = (hours * AppConstants.SECONDS_PER_HOUR) // AppConstants.TELEMETRY_BUCKET_SEC
        start_floor = end_floor - timedelta(
            seconds=(bucket_count - 1) * AppConstants.TELEMETRY_BUCKET_SEC
        )
        start_iso = format_bucket_utc(start_floor)
        end_iso = format_bucket_utc(end_floor)

        cameras = self._camera_repo.list_all()
        cam_ids = [c.id for c in cameras]
        samples = self._telemetry_repo.list_samples_in_range(start_iso, end_iso)
        recorder_connected, live_workers = await self._fetch_live_workers()
        storage = self._usb_guard.check_health()

        # Overlay live in-progress bucket when inspecting current tail so Live is <5s fresh.
        if end_utc is None and recorder_connected:
            live_ts = format_bucket_utc(bucket_utc_floor(now_dt))
            existing_keys = {(s.camera_id, s.ts_bucket_utc) for s in samples}
            now_mono = self._clock.monotonic()
            for cam in cameras:
                if (cam.id, live_ts) in existing_keys:
                    continue
                w = live_workers.get(cam.id)
                eff = compute_effective_state(cam, w, storage.healthy, now_dt, now_mono)
                live_state = (
                    "rec"
                    if (w is not None and w.state == WorkerState.STREAMING and w.mediamtx_recording)
                    else ("idle" if (not cam.enabled or not eff.should_record) else "off")
                )
                samples.append(TelemetrySampleRow(ts_bucket_utc=live_ts, camera_id=cam.id, state=live_state))

        bucket_keys, cam_series, host_series = align_samples_grid(
            samples=samples,
            camera_ids=cam_ids,
            end_bucket_dt=end_floor,
            bucket_count=bucket_count,
        )

        persisted_incs = self._telemetry_repo.list_incidents_in_range(start_iso, end_iso)
        persisted_map = {inc.incident_key: inc for inc in persisted_incs}
        raw_notes = self._telemetry_repo.list_notes_for_incidents(list(persisted_map.keys()))
        notes_map = {k: tuple(v) for k, v in raw_notes.items()}
        events = self._event_repo.list_events(limit=AppConstants.TELEMETRY_EVENTS_QUERY_LIMIT)
        incidents = build_incidents_and_ladder(
            bucket_keys, cam_series, events, persisted_map, notes_map
        )

        vol_start = format_bucket_utc(
            bucket_utc_floor(now_dt) - timedelta(days=AppConstants.TELEMETRY_VOLUME_DAYS)
        )
        vol_end = format_bucket_utc(now_dt + timedelta(days=1))
        volumes = tuple(self._recording_repo.summarize_daily_volume_by_camera(vol_start, vol_end))

        g_settings = self._settings.get_settings()
        floor_bytes = int(g_settings.min_free_disk_gb * AppConstants.BYTES_PER_GB)
        free_bytes = storage.free_bytes or 0
        rate_gb, days_left = project_storage_days_left(free_bytes, floor_bytes, volumes)

        max_off_min = 0
        for s in cam_series.values():
            streak = 0
            for st in reversed(s.states):
                if st in {"off", "missed"}:
                    streak += 1
                else:
                    break
            max_off_min = max(max_off_min, streak * _MINUTES_PER_BUCKET)

        cov_vals = [s.availability_pct for s in cam_series.values()]
        avg_cov = round(sum(cov_vals) / len(cov_vals), 1) if cov_vals else 100.0
        signals = [
            sig
            for s in cam_series.values()
            if (sig := s.signal_dbms[-1] if s.signal_dbms else None) is not None
        ]
        min_sig = min(signals) if signals else None
        disk_last = host_series.disk_write_p95_ms[-1] if host_series.disk_write_p95_ms else None
        ai_last = host_series.ai_p95_ms[-1] if host_series.ai_p95_ms else None
        drops_last = host_series.dropped_frames[-1] if host_series.dropped_frames else 0

        rules = evaluate_alert_rules(
            max_offline_min=max_off_min,
            free_gb=round(free_bytes / float(AppConstants.BYTES_PER_GB), 1),
            floor_gb=float(g_settings.min_free_disk_gb),
            disk_write_p95_ms=disk_last,
            ai_p95_ms=ai_last,
            dropped_frames_last=drops_last,
            coverage_24h_pct=avg_cov,
            min_signal_dbm=min_sig,
        )

        return TelemetryWindowResult(
            generated_utc=format_bucket_utc(now_dt),
            hours=hours,
            tz=clean_tz,
            recorder_connected=recorder_connected,
            storage_healthy=storage.healthy,
            storage_reason=storage.reason,
            storage_fs_type=storage.fs_type,
            storage_free_bytes=storage.free_bytes,
            rate_gb_per_day=rate_gb,
            days_left=days_left,
            bucket_keys=bucket_keys,
            rules=rules,
            camera_names={c.id: c.name for c in cameras},
            camera_scopes={c.id: c.network_scope for c in cameras},
            camera_series=cam_series,
            host_series=host_series,
            incidents=incidents,
            volume_14d=volumes,
        )

    def ack_incident(
        self,
        *,
        actor: AuthPrincipal,
        incident_key: str,
        camera_id: str,
        started_at_utc: str,
        acknowledged: bool,
    ) -> str | None:
        """Acknowledge or unacknowledge an incident (admin-only, FK-safe, audited)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may acknowledge telemetry incidents")
        now_iso = format_bucket_utc(self._now_utc())
        self._telemetry_repo.ensure_incident_exists(incident_key, camera_id, started_at_utc)
        ack_at = now_iso if acknowledged else None
        ack_by = actor.username if acknowledged else None
        self._telemetry_repo.set_incident_ack(incident_key, ack_at, ack_by)
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="telemetry.incident_ack",
            target=incident_key,
            detail=f"acknowledged={acknowledged}",
        )
        return ack_at

    def add_incident_note(
        self,
        *,
        actor: AuthPrincipal,
        incident_key: str,
        camera_id: str,
        started_at_utc: str,
        text: str,
    ) -> IncidentNoteRecord:
        """Append a bounded investigation note to an incident (admin-only, FK-safe, audited)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may add incident notes")
        now_iso = format_bucket_utc(self._now_utc())
        self._telemetry_repo.ensure_incident_exists(incident_key, camera_id, started_at_utc)
        note = self._telemetry_repo.add_incident_note(incident_key, now_iso, actor.username, text)
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="telemetry.incident_note",
            target=incident_key,
            detail=f"Added note ({len(note.note_text)} chars)",
        )
        return note
