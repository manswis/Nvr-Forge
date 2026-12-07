"""Frozen OpenAPI & SSE contract DTOs for health, recordings, audit logs, and live events.

Architectural Layer: Interface / API Contract Schemas (Phase 1.5 Contract Freeze).
"""

from __future__ import annotations

from datetime import UTC
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.models import AuditEntry, EffectiveCameraState, RecordingClip


class RecordingResponse(BaseModel):
    """Frozen RecordingResponse DTO shared across VOD API and Phase 3 Timeline UI."""

    model_config = ConfigDict(frozen=True)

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
    is_locked: bool
    status: str

    @classmethod
    def from_clip(cls, clip: RecordingClip) -> RecordingResponse:
        """Convert domain RecordingClip into public RecordingResponse (omits host path)."""
        return cls(
            id=clip.id,
            camera_id=clip.camera_id,
            start_utc=clip.start_utc,
            end_utc=clip.end_utc,
            duration_sec=clip.duration_sec,
            size_bytes=clip.size_bytes,
            stream_type=clip.stream_type,
            codec=clip.codec,
            width=clip.width,
            height=clip.height,
            has_audio=clip.has_audio,
            is_locked=clip.is_locked,
            status=clip.status,
        )


class AuditEntryResponse(BaseModel):
    """Frozen AuditEntryResponse DTO for immutable security audit trails."""

    model_config = ConfigDict(frozen=True)

    id: int
    ts_utc: str
    actor: str
    action: str
    target: str
    detail: str

    @classmethod
    def from_entry(cls, entry: AuditEntry) -> AuditEntryResponse:
        """Convert domain AuditEntry into API DTO."""
        return cls(
            id=entry.id,
            ts_utc=entry.ts_utc,
            actor=entry.actor,
            action=entry.action,
            target=entry.target,
            detail=entry.detail,
        )


class CameraEffectiveStateResponse(BaseModel):
    """Frozen per-camera connection, observed-write recording, and degraded state DTO."""

    model_config = ConfigDict(frozen=True)

    connection: str
    recording: str
    should_record: bool
    degraded_reason: str | None = None
    next_transition_utc: str | None = None

    @classmethod
    def from_domain(cls, state: EffectiveCameraState) -> CameraEffectiveStateResponse:
        """Convert pure domain ``EffectiveCameraState`` into ISO-8601 API DTO."""
        next_iso = (
            state.next_transition_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            if state.next_transition_utc is not None
            else None
        )
        return cls(
            connection=state.connection.value,
            recording=state.recording.value,
            should_record=state.should_record,
            degraded_reason=state.degraded_reason,
            next_transition_utc=next_iso,
        )


class SystemHealthResponse(BaseModel):
    """Frozen SystemHealthResponse DTO exposing storage, recorder, and camera status."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok", "degraded"]
    version: str
    storage_healthy: bool
    storage_reason: str
    storage_fs_type: str | None = None
    storage_free_bytes: int | None = None
    storage_total_bytes: int | None = None
    recordings_total_bytes: int = 0
    locked_clips_bytes: int = 0
    recorder_connected: bool
    camera_count: int
    enabled_camera_count: int
    workers: dict[str, object]
    camera_states: dict[str, CameraEffectiveStateResponse] = Field(default_factory=dict)
    degraded_cameras: dict[str, str] = Field(default_factory=dict)


class SseEventEnvelope(BaseModel):
    """Frozen SSE event contract for ``/api/events/stream``."""

    model_config = ConfigDict(frozen=True)

    event: Literal["camera_state", "recording_closed", "storage_alert", "job_progress"]
    ts_utc: str
    data: dict[str, object]
