"""VOD timeline query, HTTP 206 Range streaming, lock, concat, and ZIP export router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator
from http import HTTPStatus
from pathlib import Path

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from app.config import AppConstants

from app.schemas.recordings import (
    CameraCoverageResponse,
    CoverageSpanResponse,
    DayIndexResponse,
    DayTotalsResponse,
    FootageDaysResponse,
    MultiCameraCoverageResponse,
    NormalizedClipResponse,
    RangeDeleteRequest,
    RangeDeleteResponse,
    RangeLockRequest,
    RangeLockResponse,
    TimelineGapResponse,
)
from app.schemas.system import RecordingResponse
from app.services.vod_service import iter_file_range, parse_http_byte_range
from app.services.zip_streamer import stream_zip_files
from app.web.container import WebAppContainer
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/recordings", tags=["recordings"])


class LockToggleRequest(BaseModel):
    """Admin request toggling clip pin/lock protection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    locked: bool = True


async def _active_recording_camera_ids(container: WebAppContainer) -> set[str]:
    """Best-effort lookup of camera IDs actively writing segments via recorder IPC."""
    if container.ipc_client is None:
        return set()
    try:
        reply = await container.ipc_client.call("health")
    except (OSError, TimeoutError):
        return set()
    data = reply.get("data")
    if not reply.get("ok") or not isinstance(data, dict):
        return set()
    raw_workers = data.get("workers")
    if not isinstance(raw_workers, dict):
        return set()
    return {
        str(cid)
        for cid, entry in raw_workers.items()
        if isinstance(entry, dict) and bool(entry.get("mediamtx_recording", False))
    }


@router.get("/index", response_model=DayIndexResponse)
async def get_recordings_index(
    camera_id: str,
    date: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    tz: str = Query(default="UTC"),
    locked_only: bool = False,
    page: int | None = Query(default=None),
    page_size: int | None = Query(default=None),
) -> DayIndexResponse:
    """Return canonical local-day clips (with ``media_offset_sec`` & ``tp``), totals, and gaps."""
    res = container.vod_service.index_service.get_day_index(
        camera_id=camera_id,
        date_str=date,
        tz_name=tz,
        locked_only=locked_only,
        page=page,
        page_size=page_size,
    )
    return DayIndexResponse(
        camera_id=res.camera_id,
        date=res.date,
        tz=res.tz,
        day_start_utc=res.day_start_utc,
        day_end_utc=res.day_end_utc,
        now_utc=res.now_utc,
        totals=DayTotalsResponse.from_domain(res.totals),
        clips=[NormalizedClipResponse.from_domain(c) for c in res.clips],
        gaps=[TimelineGapResponse.from_domain(g) for g in res.gaps],
    )


@router.get("/coverage", response_model=MultiCameraCoverageResponse)
async def get_recordings_coverage(
    camera_ids: str,
    date: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    tz: str = Query(default="UTC"),
) -> MultiCameraCoverageResponse:
    """Return merged coverage spans, recorded durations, and fault counts across cameras."""
    parsed_ids = [part.strip() for part in camera_ids.split(",") if part.strip()]
    active_ids = await _active_recording_camera_ids(container)
    res = container.vod_service.index_service.get_multi_camera_coverage(
        camera_ids=parsed_ids,
        date_str=date,
        tz_name=tz,
        active_recording_camera_ids=active_ids,
    )
    return MultiCameraCoverageResponse(
        date=res.date,
        tz=res.tz,
        day_start_utc=res.day_start_utc,
        day_end_utc=res.day_end_utc,
        now_utc=res.now_utc,
        cameras={
            cid: CameraCoverageResponse(
                spans=[CoverageSpanResponse.from_domain(s) for s in cov.spans],
                recorded_sec=cov.recorded_sec,
                fault_count=cov.fault_count,
                clip_count=cov.clip_count,
                is_recording_now=cov.is_recording_now,
            )
            for cid, cov in res.cameras.items()
        },
    )


@router.get("/days", response_model=FootageDaysResponse)
async def get_recordings_days(
    month: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    tz: str = Query(default="UTC"),
    camera_ids: str | None = Query(default=None),
) -> FootageDaysResponse:
    """Return local ``YYYY-MM-DD`` dates in ``month`` containing at least one recording."""
    parsed_ids: list[str] | None = None
    if camera_ids is not None and camera_ids.strip():
        parsed_ids = [part.strip() for part in camera_ids.split(",") if part.strip()]
    days = container.vod_service.index_service.get_footage_days(
        month_str=month,
        tz_name=tz,
        camera_ids=parsed_ids,
    )
    return FootageDaysResponse(month=month.strip(), tz=tz.strip(), days_with_footage=list(days))


@router.post("/range/lock", response_model=RangeLockResponse)
async def lock_recordings_range(
    payload: RangeLockRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> RangeLockResponse:
    """Lock or unlock all clips overlapping a time range (admin-only)."""
    res = container.vod_service.index_service.bulk_set_lock(
        actor=actor,
        camera_id=payload.camera_id,
        start_utc=payload.start_utc,
        end_utc=payload.end_utc,
        locked=payload.locked,
    )
    return RangeLockResponse(
        matched_count=res.matched_count,
        updated_count=res.updated_count,
        skipped_count=res.skipped_count,
        clip_ids=list(res.clip_ids),
    )


@router.post("/range/delete", response_model=RangeDeleteResponse)
async def delete_recordings_range(
    payload: RangeDeleteRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> RangeDeleteResponse:
    """Preview (``dry_run=true``) or delete unlocked clips in a range (admin-only)."""
    res = container.vod_service.index_service.delete_range(
        actor=actor,
        camera_id=payload.camera_id,
        start_utc=payload.start_utc,
        end_utc=payload.end_utc,
        dry_run=payload.dry_run,
    )
    return RangeDeleteResponse(
        dry_run=res.dry_run,
        matched_count=res.matched_count,
        deletable_count=res.deletable_count,
        deleted_count=res.deleted_count,
        skipped_locked_count=res.skipped_locked_count,
        skipped_leased_count=res.skipped_leased_count,
        total_duration_sec=res.total_duration_sec,
        total_bytes=res.total_bytes,
        snapped_start_utc=res.snapped_start_utc,
        snapped_end_utc=res.snapped_end_utc,
    )


@router.get("", response_model=list[RecordingResponse])
async def list_recordings(
    camera_id: str,
    start_utc: str,
    end_utc: str,
    container: ContainerDep,
    _actor: PrincipalDep,
    locked_only: bool = False,
) -> list[RecordingResponse]:
    """Query indexed clips overlapping ``[start_utc, end_utc]`` for one camera."""
    clips = container.vod_service.list_recordings(
        camera_id=camera_id,
        start_utc=start_utc,
        end_utc=end_utc,
        locked_only=locked_only,
    )
    return [RecordingResponse.from_clip(c) for c in clips]


@router.get("/download-zip")
async def download_zip(
    ids: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> StreamingResponse:
    """Stream multiple recordings in an uncompressed ZIP with zero temp archive bloat."""
    clip_ids = [part.strip() for part in ids.split(",") if part.strip()]
    entries, leases = container.vod_service.prepare_zip_entries(clip_ids)

    async def _body() -> AsyncIterator[bytes]:
        try:
            async for chunk in stream_zip_files(entries):
                yield chunk
        finally:
            for lease in leases:
                container.vod_service.release_lease(lease)

    return StreamingResponse(
        _body(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="nvr_clips.zip"'},
    )


@router.get("/export-range")
async def export_range(
    camera_id: str,
    start_utc: str,
    end_utc: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> StreamingResponse:
    """Concatenate clips across a time range via FFmpeg ``-c copy`` and stream one MP4."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="nvr_concat_"))
    out_path = tmp_dir / f"cam_{camera_id}_export.mp4"
    try:
        merged_path, leases = await container.vod_service.export_concat_range(
            camera_id=camera_id,
            start_utc=start_utc,
            end_utc=end_utc,
            output_path=out_path,
        )
    except Exception:
        tmp_dir.rmdir()
        raise

    file_size = merged_path.stat().st_size

    async def _body() -> AsyncIterator[bytes]:
        try:
            async for chunk in iter_file_range(merged_path, 0, file_size - 1):
                yield chunk
        finally:
            for lease in leases:
                container.vod_service.release_lease(lease)
            merged_path.unlink(missing_ok=True)
            tmp_dir.rmdir()

    return StreamingResponse(
        _body(),
        media_type="video/mp4",
        headers={
            "Content-Length": str(file_size),
            "Content-Disposition": f'attachment; filename="{merged_path.name}"',
        },
    )


@router.get("/{clip_id}/sprite.jpg")
async def get_recording_sprite(
    clip_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> FileResponse:
    """Serve trickplay JPEG sprite sheet with strict containment and private caching."""
    sprite_path = container.vod_service.resolve_sprite_path(clip_id)
    return FileResponse(
        path=sprite_path,
        media_type="image/jpeg",
        headers={"Cache-Control": AppConstants.SPRITE_CACHE_CONTROL},
    )


@router.get("/{clip_id}/stream")
async def stream_recording(
    clip_id: str,
    request: Request,
    container: ContainerDep,
    _actor: PrincipalDep,
    compat: str | None = Query(default=None),
) -> StreamingResponse:
    """Stream recording MP4 supporting HTTP 206 byte-range seeking and ``?compat=h264``."""
    use_compat = (compat or "").strip().lower() == "h264"
    _clip, media_path, lease_path = await container.vod_service.prepare_stream(
        clip_id=clip_id,
        compat_h264=use_compat,
    )
    file_size = media_path.stat().st_size
    try:
        byte_range = parse_http_byte_range(request.headers.get("range"), file_size)
    except Exception:
        container.vod_service.release_lease(lease_path)
        raise

    if byte_range is not None:
        start, end = byte_range
        status_code = int(HTTPStatus.PARTIAL_CONTENT)
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(end - start + 1),
        }
    else:
        start, end = 0, file_size - 1
        status_code = int(HTTPStatus.OK)
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
        }

    async def _body() -> AsyncIterator[bytes]:
        try:
            async for chunk in iter_file_range(media_path, start, end):
                yield chunk
        finally:
            container.vod_service.release_lease(lease_path)

    return StreamingResponse(
        _body(),
        status_code=status_code,
        media_type="video/mp4",
        headers=headers,
    )


@router.post("/{clip_id}/lock", response_model=RecordingResponse)
async def toggle_recording_lock(
    clip_id: str,
    payload: LockToggleRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> RecordingResponse:
    """Pin or unpin a recording clip (admin-only, syncs ``.locked`` sidecar + SQLite)."""
    updated = container.vod_service.set_lock(actor, clip_id, payload.locked)
    return RecordingResponse.from_clip(updated)


@router.delete("/{clip_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_recording(
    clip_id: str,
    container: ContainerDep,
    actor: AdminDep,
) -> Response:
    """Delete an unlocked, unleased recording clip (admin-only)."""
    container.vod_service.delete_clip(actor, clip_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)
