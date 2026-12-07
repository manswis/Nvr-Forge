"""Frozen Pydantic v2 DTOs for View 2 Recordings Index, Multi-Camera Coverage & Range Actions.

Architectural Layer: Interface / API Contract Schemas.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.recording_index import (
    CoverageSpan,
    DayTotals,
    NormalizedClip,
    TimelineGap,
    TrickplayMeta,
)


class TrickplayMetaResponse(BaseModel):
    """Phase R2 scrub sprite sheet descriptor (null in Phase R1)."""

    model_config = ConfigDict(frozen=True)

    url: str
    interval_ms: int
    cols: int
    count: int
    w: int
    h: int

    @classmethod
    def from_domain(cls, meta: TrickplayMeta) -> TrickplayMetaResponse:
        """Convert domain ``TrickplayMeta`` into API DTO."""
        return cls(
            url=meta.url,
            interval_ms=meta.interval_ms,
            cols=meta.cols,
            count=meta.count,
            w=meta.w,
            h=meta.h,
        )


class DayTotalsResponse(BaseModel):
    """SQL aggregate totals for a local day independent of pagination."""

    model_config = ConfigDict(frozen=True)

    clip_count: int
    total_bytes: int
    total_duration_sec: float

    @classmethod
    def from_domain(cls, totals: DayTotals) -> DayTotalsResponse:
        """Convert domain ``DayTotals`` into API DTO."""
        return cls(
            clip_count=totals.clip_count,
            total_bytes=totals.total_bytes,
            total_duration_sec=totals.total_duration_sec,
        )


class NormalizedClipResponse(BaseModel):
    """Normalized non-overlapping clip DTO with ``media_offset_sec`` and forward-compat ``tp``."""

    model_config = ConfigDict(frozen=True)

    id: str
    camera_id: str
    start_utc: str
    end_utc: str
    duration_sec: float
    trimmed_start_utc: str
    trimmed_end_utc: str
    trimmed_duration_sec: float
    media_offset_sec: float
    size_bytes: int
    stream_type: int
    codec: str
    width: int
    height: int
    has_audio: bool
    is_locked: bool
    status: str
    tp: TrickplayMetaResponse | None = None

    @classmethod
    def from_domain(cls, item: NormalizedClip) -> NormalizedClipResponse:
        """Convert domain ``NormalizedClip`` into public API DTO (omits host path)."""
        c = item.clip
        return cls(
            id=c.id,
            camera_id=c.camera_id,
            start_utc=c.start_utc,
            end_utc=c.end_utc,
            duration_sec=c.duration_sec,
            trimmed_start_utc=item.trimmed_start_utc,
            trimmed_end_utc=item.trimmed_end_utc,
            trimmed_duration_sec=item.trimmed_duration_sec,
            media_offset_sec=item.media_offset_sec,
            size_bytes=c.size_bytes,
            stream_type=c.stream_type,
            codec=c.codec,
            width=c.width,
            height=c.height,
            has_audio=c.has_audio,
            is_locked=c.is_locked,
            status=c.status,
            tp=TrickplayMetaResponse.from_domain(item.tp) if item.tp is not None else None,
        )


class TimelineGapResponse(BaseModel):
    """Attributed expected or fault recording gap DTO."""

    model_config = ConfigDict(frozen=True)

    start_utc: str
    end_utc: str
    duration_sec: float
    category: Literal["expected", "fault"]
    reason: str
    label: str

    @classmethod
    def from_domain(cls, gap: TimelineGap) -> TimelineGapResponse:
        """Convert domain ``TimelineGap`` into API DTO."""
        return cls(
            start_utc=gap.start_utc,
            end_utc=gap.end_utc,
            duration_sec=gap.duration_sec,
            category=gap.category,
            reason=gap.reason,
            label=gap.label,
        )


class DayIndexResponse(BaseModel):
    """Canonical local-day recordings index for one camera."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    date: str
    tz: str
    day_start_utc: str
    day_end_utc: str
    now_utc: str
    totals: DayTotalsResponse
    clips: list[NormalizedClipResponse]
    gaps: list[TimelineGapResponse]


class CoverageSpanResponse(BaseModel):
    """Merged coverage span block for multi-camera overview lanes."""

    model_config = ConfigDict(frozen=True)

    start_utc: str
    end_utc: str
    kind: Literal["footage", "locked", "fault"]

    @classmethod
    def from_domain(cls, span: CoverageSpan) -> CoverageSpanResponse:
        """Convert domain ``CoverageSpan`` into API DTO."""
        return cls(start_utc=span.start_utc, end_utc=span.end_utc, kind=span.kind)


class CameraCoverageResponse(BaseModel):
    """Per-camera day coverage summary returned by batch ``/api/recordings/coverage``."""

    model_config = ConfigDict(frozen=True)

    spans: list[CoverageSpanResponse]
    recorded_sec: float
    fault_count: int
    clip_count: int
    is_recording_now: bool


class MultiCameraCoverageResponse(BaseModel):
    """Batch multi-camera coverage envelope resolved in one SQL query."""

    model_config = ConfigDict(frozen=True)

    date: str
    tz: str
    day_start_utc: str
    day_end_utc: str
    now_utc: str
    cameras: dict[str, CameraCoverageResponse]


class FootageDaysResponse(BaseModel):
    """Calendar footage-day list for ``GET /api/recordings/days``."""

    model_config = ConfigDict(frozen=True)

    month: str
    tz: str
    days_with_footage: list[str]


class RangeLockRequest(BaseModel):
    """Admin request to lock or unlock all clips intersecting a time range."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    camera_id: str
    start_utc: str
    end_utc: str
    locked: bool = True


class RangeLockResponse(BaseModel):
    """Summary of bulk range lock/unlock operation."""

    model_config = ConfigDict(frozen=True)

    matched_count: int
    updated_count: int
    skipped_count: int
    clip_ids: list[str]


class RangeDeleteRequest(BaseModel):
    """Admin request to preview (``dry_run=true``) or delete unlocked clips in a time range."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    camera_id: str
    start_utc: str
    end_utc: str
    dry_run: bool = False


class RangeDeleteResponse(BaseModel):
    """Summary of range delete preview or execution (explicitly skipping locked/leased clips)."""

    model_config = ConfigDict(frozen=True)

    dry_run: bool
    matched_count: int
    deletable_count: int
    deleted_count: int
    skipped_locked_count: int
    skipped_leased_count: int
    total_duration_sec: float
    total_bytes: int
    snapped_start_utc: str | None
    snapped_end_utc: str | None
