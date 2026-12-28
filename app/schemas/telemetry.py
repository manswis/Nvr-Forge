"""Frozen Pydantic v2 DTOs for Phase T2 Telemetry Window, Incidents & Diagnostics Export.

Architectural Layer: Interface / API Contract Schemas.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.config import AppConstants


class IncidentAckRequest(BaseModel):
    """Admin request acknowledging or unacknowledging an incident."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    acknowledged: bool = True
    camera_id: str
    started_at_utc: str


class IncidentNoteRequest(BaseModel):
    """Admin request appending a bounded note to an incident."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1, max_length=AppConstants.TELEMETRY_INCIDENT_NOTE_MAX_LEN)
    camera_id: str
    started_at_utc: str


class IncidentNoteResponse(BaseModel):
    """Serialized shared incident investigation note."""

    model_config = ConfigDict(frozen=True)

    id: int
    incident_key: str
    created_at_utc: str
    author: str
    note_text: str


class IncidentViewResponse(BaseModel):
    """Serialized outage incident with 4-stage ladder and shared triage metadata."""

    model_config = ConfigDict(frozen=True)

    incident_key: str
    camera_id: str
    started_at_utc: str
    ended_at_utc: str | None
    ongoing: bool
    severity: str
    title: str
    missed_buckets: int
    lost_minutes: int
    failed_stage: int
    diagnosed: bool
    cause: str
    ladder_labels: list[str]
    ack_at_utc: str | None
    ack_by: str | None
    notes: list[IncidentNoteResponse]


class AlertRuleResponse(BaseModel):
    """Evaluated alert threshold status."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    label: str
    value_label: str
    firing: bool


class CameraSeriesResponse(BaseModel):
    """Aligned 5-minute camera telemetry arrays + summary stats."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    name: str
    network_scope: str
    states: list[str]
    bitrates_kbps: list[float]
    fps: list[float]
    loss_pcts: list[float]
    signal_dbms: list[float | None]
    p10_kbps: float
    p90_kbps: float
    availability_pct: float


class HostSeriesResponse(BaseModel):
    """Aligned 5-minute host metric arrays."""

    model_config = ConfigDict(frozen=True)

    disk_write_p95_ms: list[float | None]
    cpu_pct: list[float | None]
    ai_p95_ms: list[float | None]
    dropped_frames: list[int]


class DailyVolumeResponse(BaseModel):
    """Daily recorded byte total for one camera."""

    model_config = ConfigDict(frozen=True)

    day_utc: str
    camera_id: str
    total_bytes: int


class TelemetryWindowResponse(BaseModel):
    """Complete View 3 Telemetry & System Health API payload."""

    model_config = ConfigDict(frozen=True)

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
    bucket_keys: list[str]
    rules: list[AlertRuleResponse]
    cameras: list[CameraSeriesResponse]
    host: HostSeriesResponse
    incidents: list[IncidentViewResponse]
    volume_14d: list[DailyVolumeResponse]
