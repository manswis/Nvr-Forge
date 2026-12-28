"""Phase T2 Telemetry window, incident triage, and diagnostic export router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Query, Response

from app.domain.errors import ValidationError
from app.schemas.telemetry import (
    AlertRuleResponse,
    CameraSeriesResponse,
    DailyVolumeResponse,
    HostSeriesResponse,
    IncidentAckRequest,
    IncidentNoteRequest,
    IncidentNoteResponse,
    IncidentViewResponse,
    TelemetryWindowResponse,
)
from app.services.telemetry_service import TelemetryService, TelemetryWindowResult
from app.web.container import WebAppContainer
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])


def _require_telemetry_service(container: WebAppContainer) -> TelemetryService:
    """Return configured TelemetryService or fail cleanly if unconfigured."""
    if container.telemetry_service is None:
        raise ValidationError("Telemetry service is not configured")
    return container.telemetry_service


def _to_window_response(res: TelemetryWindowResult) -> TelemetryWindowResponse:
    """Map domain/service result to frozen Pydantic ``TelemetryWindowResponse``."""
    return TelemetryWindowResponse(
        generated_utc=res.generated_utc,
        hours=res.hours,
        tz=res.tz,
        recorder_connected=res.recorder_connected,
        storage_healthy=res.storage_healthy,
        storage_reason=res.storage_reason,
        storage_fs_type=res.storage_fs_type,
        storage_free_bytes=res.storage_free_bytes,
        rate_gb_per_day=res.rate_gb_per_day,
        days_left=res.days_left,
        bucket_keys=list(res.bucket_keys),
        rules=[
            AlertRuleResponse(
                rule_id=r.rule_id,
                label=r.label,
                value_label=r.value_label,
                firing=r.firing,
            )
            for r in res.rules
        ],
        cameras=[
            CameraSeriesResponse(
                camera_id=cid,
                name=res.camera_names.get(cid, cid),
                network_scope=res.camera_scopes.get(cid, "wan_4g"),
                states=list(s.states),
                bitrates_kbps=list(s.bitrates_kbps),
                fps=list(s.fps),
                loss_pcts=list(s.loss_pcts),
                signal_dbms=list(s.signal_dbms),
                p10_kbps=s.p10_kbps,
                p90_kbps=s.p90_kbps,
                availability_pct=s.availability_pct,
            )
            for cid, s in res.camera_series.items()
        ],
        host=HostSeriesResponse(
            disk_write_p95_ms=list(res.host_series.disk_write_p95_ms),
            cpu_pct=list(res.host_series.cpu_pct),
            ai_p95_ms=list(res.host_series.ai_p95_ms),
            dropped_frames=list(res.host_series.dropped_frames),
        ),
        incidents=[
            IncidentViewResponse(
                incident_key=inc.incident_key,
                camera_id=inc.camera_id,
                started_at_utc=inc.started_at_utc,
                ended_at_utc=inc.ended_at_utc,
                ongoing=inc.ongoing,
                severity=inc.severity,
                title=inc.title,
                missed_buckets=inc.missed_buckets,
                lost_minutes=inc.lost_minutes,
                failed_stage=inc.failed_stage,
                diagnosed=inc.diagnosed,
                cause=inc.cause,
                ladder_labels=list(inc.ladder_labels),
                ack_at_utc=inc.ack_at_utc,
                ack_by=inc.ack_by,
                notes=[
                    IncidentNoteResponse(
                        id=n.id,
                        incident_key=n.incident_key,
                        created_at_utc=n.created_at_utc,
                        author=n.author,
                        note_text=n.note_text,
                    )
                    for n in inc.notes
                ],
            )
            for inc in res.incidents
        ],
        volume_14d=[
            DailyVolumeResponse(day_utc=v.day_utc, camera_id=v.camera_id, total_bytes=v.total_bytes)
            for v in res.volume_14d
        ],
    )


@router.get("/window", response_model=TelemetryWindowResponse)
async def get_telemetry_window(
    container: ContainerDep,
    _actor: PrincipalDep,
    hours: int = Query(default=24),
    end_utc: str | None = Query(default=None),
    tz: str = Query(default="UTC"),
) -> TelemetryWindowResponse:
    """Return aligned 5-min telemetry series, alert rules, incidents, and 14d volumes."""
    svc = _require_telemetry_service(container)
    res = await svc.get_window(hours=hours, end_utc=end_utc, tz_name=tz)
    return _to_window_response(res)


@router.post("/incidents/{incident_key}/ack")
async def ack_telemetry_incident(
    incident_key: str,
    payload: IncidentAckRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> dict[str, object]:
    """Acknowledge or clear acknowledgement on a telemetry outage incident (admin-only)."""
    svc = _require_telemetry_service(container)
    ack_at = svc.ack_incident(
        actor=actor,
        incident_key=incident_key,
        camera_id=payload.camera_id,
        started_at_utc=payload.started_at_utc,
        acknowledged=payload.acknowledged,
    )
    return {"incident_key": incident_key, "ack_at_utc": ack_at}


@router.post("/incidents/{incident_key}/notes", response_model=IncidentNoteResponse)
async def add_telemetry_incident_note(
    incident_key: str,
    payload: IncidentNoteRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> IncidentNoteResponse:
    """Append a bounded investigation note to a telemetry incident (admin-only)."""
    svc = _require_telemetry_service(container)
    note = svc.add_incident_note(
        actor=actor,
        incident_key=incident_key,
        camera_id=payload.camera_id,
        started_at_utc=payload.started_at_utc,
        text=payload.text,
    )
    return IncidentNoteResponse(
        id=note.id,
        incident_key=note.incident_key,
        created_at_utc=note.created_at_utc,
        author=note.author,
        note_text=note.note_text,
    )


@router.get("/export")
async def export_telemetry_bundle(
    container: ContainerDep,
    _actor: PrincipalDep,
    hours: int = Query(default=24),
    end_utc: str | None = Query(default=None),
    tz: str = Query(default="UTC"),
) -> Response:
    """Export secret-free telemetry diagnostic JSON bundle."""
    svc = _require_telemetry_service(container)
    res = await svc.get_window(hours=hours, end_utc=end_utc, tz_name=tz)
    dto = _to_window_response(res)
    payload = json.dumps(dto.model_dump(), indent=2)
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="nvr-telemetry.json"'},
    )
