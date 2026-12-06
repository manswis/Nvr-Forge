"""VOD timeline query, HTTP 206 Range streaming, lock, concat, and ZIP export router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator
from http import HTTPStatus
from pathlib import Path

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from app.schemas.system import RecordingResponse
from app.services.vod_service import iter_file_range, parse_http_byte_range
from app.services.zip_streamer import stream_zip_files
from app.web.dependencies import AdminDep, ContainerDep, PrincipalDep

router = APIRouter(prefix="/api/recordings", tags=["recordings"])


class LockToggleRequest(BaseModel):
    """Admin request toggling clip pin/lock protection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    locked: bool = True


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
