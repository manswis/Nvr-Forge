"""Application service for local-day indexing, multi-camera coverage, and range actions.

Architectural Layer: Application Service / Recordings Timeline & Range Operations.
Security Invariant: All bulk lock/delete mutations require Admin RBAC, validate strict
path containment under ``recordings_root``, preserve locked/leased clips, and emit audit logs.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.errors import AuthorizationError, ResourceNotFoundError, ValidationError
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    RecordingRepository,
)
from app.domain.models import AuthPrincipal, RecordingClip
from app.domain.recording_index import (
    CoverageSpan,
    DayTotals,
    NormalizedClip,
    TimelineGap,
    TrickplayMeta,
    day_bounds,
    extract_local_footage_days,
    find_gaps,
    format_utc_iso,
    merge_coverage_spans,
    month_query_bounds,
    normalize_clips,
    parse_local_date,
    parse_local_month,
    parse_utc_iso,
)
from app.services.recording_indexer import (
    remove_lock_sidecar,
    remove_sprite_sidecar,
    sidecar_path_for_clip,
    write_lock_sidecar,
)
from app.services.retention_reaper import ClipLeaseManager

_ROUND_DECIMALS = 3


def _parse_trickplay_meta(clip: RecordingClip) -> TrickplayMeta | None:
    """Parse ``sprite_meta_json`` into ``TrickplayMeta``, returning None if missing or corrupt."""
    if not clip.sprite_rel_path or not clip.sprite_meta_json:
        return None
    try:
        raw = json.loads(clip.sprite_meta_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        interval_ms = int(raw["interval_ms"])
        cols = int(raw["cols"])
        count = int(raw["count"])
        w = int(raw["w"])
        h = int(raw["h"])
    except (KeyError, TypeError, ValueError):
        return None
    if min(interval_ms, cols, count, w, h) <= 0:
        return None
    return TrickplayMeta(
        url=f"/api/recordings/{clip.id}/sprite.jpg",
        interval_ms=interval_ms,
        cols=cols,
        count=count,
        w=w,
        h=h,
    )


@dataclass(frozen=True, slots=True)
class DayIndexResult:
    """Service output for ``GET /api/recordings/index``."""

    camera_id: str
    date: str
    tz: str
    day_start_utc: str
    day_end_utc: str
    now_utc: str
    totals: DayTotals
    clips: tuple[NormalizedClip, ...]
    gaps: tuple[TimelineGap, ...]


@dataclass(frozen=True, slots=True)
class CameraCoverageResult:
    """Per-camera summary inside ``MultiCameraCoverageResult``."""

    spans: tuple[CoverageSpan, ...]
    recorded_sec: float
    fault_count: int
    clip_count: int
    is_recording_now: bool


@dataclass(frozen=True, slots=True)
class MultiCameraCoverageResult:
    """Service output for batch ``GET /api/recordings/coverage``."""

    date: str
    tz: str
    day_start_utc: str
    day_end_utc: str
    now_utc: str
    cameras: dict[str, CameraCoverageResult]


@dataclass(frozen=True, slots=True)
class RangeLockResult:
    """Outcome of ``POST /api/recordings/range/lock``."""

    matched_count: int
    updated_count: int
    skipped_count: int
    clip_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RangeDeleteResult:
    """Outcome of ``POST /api/recordings/range/delete`` (``dry_run`` or destructive)."""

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


def _in_day_recorded_sec(
    clips: Sequence[NormalizedClip],
    day_start_dt: datetime,
    day_end_dt: datetime,
) -> float:
    """Compute seconds of normalized footage falling strictly within ``[day_start, day_end)``."""
    total = 0.0
    for item in clips:
        c_start = max(parse_utc_iso(item.trimmed_start_utc), day_start_dt)
        c_end = min(parse_utc_iso(item.trimmed_end_utc), day_end_dt)
        if c_end > c_start:
            total += (c_end - c_start).total_seconds()
    return round(total, _ROUND_DECIMALS)


class RecordingIndexService:
    """Coordinates local-day indexing, batch coverage, calendar days, and range mutations."""

    def __init__(
        self,
        recording_repo: RecordingRepository,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        recordings_root: Path,
        lease_manager: ClipLeaseManager,
        clock: Clock,
    ) -> None:
        self._recording_repo = recording_repo
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._recordings_root = recordings_root.resolve()
        self._leases = lease_manager
        self._clock = clock

    def _now_utc(self) -> datetime:
        """Return current UTC datetime from injected monotonic/wall clock."""
        return datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)

    def _resolve_contained_path(self, clip: RecordingClip) -> Path:
        """Validate strict filesystem containment under ``recordings_root`` (zero traversal)."""
        resolved = Path(clip.file_path).resolve()
        if not resolved.is_relative_to(self._recordings_root):
            raise ValidationError("Recording path escapes configured recordings directory")
        return resolved

    def _require_camera(self, camera_id: str) -> None:
        """Raise ResourceNotFoundError if ``camera_id`` does not exist."""
        if self._camera_repo.get_by_id(camera_id) is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")

    def _load_range_clips(
        self,
        camera_id: str,
        start_utc: str,
        end_utc: str,
    ) -> list[RecordingClip]:
        """Validate range bounds and load strictly overlapping clips within bulk cap."""
        start_dt = parse_utc_iso(start_utc)
        end_dt = parse_utc_iso(end_utc)
        if start_dt >= end_dt:
            raise ValidationError("Range start_utc must be strictly before end_utc")
        clips = self._recording_repo.list_in_range_for_cameras(
            [camera_id],
            format_utc_iso(start_dt),
            format_utc_iso(end_dt),
        )[camera_id]
        if len(clips) > AppConstants.RECORDING_RANGE_MAX_BULK_CLIPS:
            raise ValidationError(
                f"Range operation limited to {AppConstants.RECORDING_RANGE_MAX_BULK_CLIPS} clips"
            )
        return clips

    def get_day_index(
        self,
        camera_id: str,
        date_str: str,
        tz_name: str,
        locked_only: bool = False,
        page: int | None = None,
        page_size: int | None = None,
    ) -> DayIndexResult:
        """Return canonical local-day clips (with ``media_offset_sec`` & ``tp``), totals, and gaps."""
        self._require_camera(camera_id)
        local_date = parse_local_date(date_str)
        day_start_dt, day_end_dt = day_bounds(local_date, tz_name)
        day_start_iso = format_utc_iso(day_start_dt)
        day_end_iso = format_utc_iso(day_end_dt)
        now_dt = self._now_utc()

        clip_count, total_bytes, total_duration = self._recording_repo.summarize_in_range(
            camera_id=camera_id,
            start_utc=day_start_iso,
            end_utc=day_end_iso,
            locked_only=locked_only,
        )
        totals = DayTotals(
            clip_count=clip_count,
            total_bytes=total_bytes,
            total_duration_sec=round(total_duration, _ROUND_DECIMALS),
        )

        raw_clips = self._recording_repo.list_in_range_for_cameras(
            [camera_id],
            day_start_iso,
            day_end_iso,
        )[camera_id]
        all_normalized = normalize_clips(raw_clips)

        visible = (
            tuple(item for item in all_normalized if item.clip.is_locked)
            if locked_only
            else all_normalized
        )
        if page is not None or page_size is not None:
            page_num = page if page is not None else 1
            size_num = (
                page_size
                if page_size is not None
                else AppConstants.RECORDING_INDEX_DEFAULT_PAGE_SIZE
            )
            if (
                page_num < 1
                or size_num < 1
                or size_num > AppConstants.RECORDING_INDEX_MAX_PAGE_SIZE
            ):
                raise ValidationError(
                    f"Pagination requires page >= 1 and 1 <= page_size <= "
                    f"{AppConstants.RECORDING_INDEX_MAX_PAGE_SIZE}"
                )
            start_idx = (page_num - 1) * size_num
            visible = visible[start_idx : start_idx + size_num]
        visible = tuple(
            replace(item, tp=_parse_trickplay_meta(item.clip)) for item in visible
        )

        effective_end_dt = min(day_end_dt, now_dt)
        if effective_end_dt > day_start_dt:
            lookback_dt = day_start_dt - timedelta(hours=AppConstants.TIMELINE_EVENT_LOOKBACK_HOURS)
            events = self._event_repo.list_events_in_range(
                camera_id=camera_id,
                start_utc=format_utc_iso(lookback_dt),
                end_utc=format_utc_iso(effective_end_dt),
            )
            gaps = find_gaps(all_normalized, day_start_dt, day_end_dt, now_dt, events)
        else:
            gaps = ()

        return DayIndexResult(
            camera_id=camera_id,
            date=local_date.isoformat(),
            tz=tz_name.strip(),
            day_start_utc=day_start_iso,
            day_end_utc=day_end_iso,
            now_utc=format_utc_iso(now_dt),
            totals=totals,
            clips=visible,
            gaps=gaps,
        )

    def get_multi_camera_coverage(
        self,
        camera_ids: Sequence[str],
        date_str: str,
        tz_name: str,
        active_recording_camera_ids: set[str] | None = None,
    ) -> MultiCameraCoverageResult:
        """Compute lightweight merged coverage spans for up to 64 cameras using 1 clip query."""
        unique_ids = list(dict.fromkeys(cid.strip() for cid in camera_ids if cid.strip()))
        if not unique_ids:
            raise ValidationError("At least one camera_id is required for coverage query")
        if len(unique_ids) > AppConstants.TIMELINE_MAX_CAMERA_IDS:
            raise ValidationError(
                f"Coverage query limited to {AppConstants.TIMELINE_MAX_CAMERA_IDS} cameras"
            )

        local_date = parse_local_date(date_str)
        day_start_dt, day_end_dt = day_bounds(local_date, tz_name)
        day_start_iso = format_utc_iso(day_start_dt)
        day_end_iso = format_utc_iso(day_end_dt)
        now_dt = self._now_utc()
        effective_end_dt = min(day_end_dt, now_dt)
        lookback_iso = format_utc_iso(
            day_start_dt - timedelta(hours=AppConstants.TIMELINE_EVENT_LOOKBACK_HOURS)
        )
        effective_end_iso = format_utc_iso(effective_end_dt)
        active_set = active_recording_camera_ids or set()

        clips_by_cam = self._recording_repo.list_in_range_for_cameras(
            unique_ids,
            day_start_iso,
            day_end_iso,
        )
        events_by_cam = (
            self._event_repo.list_events_in_range_for_cameras(
                unique_ids,
                lookback_iso,
                effective_end_iso,
            )
            if effective_end_dt > day_start_dt
            else {}
        )

        cameras_out: dict[str, CameraCoverageResult] = {}
        for cid in unique_ids:
            normalized = normalize_clips(clips_by_cam[cid])
            gaps = (
                find_gaps(normalized, day_start_dt, day_end_dt, now_dt, events_by_cam[cid])
                if effective_end_dt > day_start_dt
                else ()
            )
            spans = merge_coverage_spans(normalized, gaps, day_start_dt, day_end_dt)
            cameras_out[cid] = CameraCoverageResult(
                spans=spans,
                recorded_sec=_in_day_recorded_sec(normalized, day_start_dt, day_end_dt),
                fault_count=sum(1 for g in gaps if g.category == "fault"),
                clip_count=len(normalized),
                is_recording_now=cid in active_set,
            )

        return MultiCameraCoverageResult(
            date=local_date.isoformat(),
            tz=tz_name.strip(),
            day_start_utc=day_start_iso,
            day_end_utc=day_end_iso,
            now_utc=format_utc_iso(now_dt),
            cameras=cameras_out,
        )

    def get_footage_days(
        self,
        month_str: str,
        tz_name: str,
        camera_ids: Sequence[str] | None = None,
    ) -> tuple[str, ...]:
        """Return sorted local ``YYYY-MM-DD`` dates containing footage in ``month_str``."""
        year, month = parse_local_month(month_str)
        start_dt, end_dt = month_query_bounds(year, month, tz_name)
        cleaned_ids: list[str] | None = None
        if camera_ids is not None:
            cleaned_ids = list(dict.fromkeys(cid.strip() for cid in camera_ids if cid.strip()))
            if len(cleaned_ids) > AppConstants.TIMELINE_MAX_CAMERA_IDS:
                raise ValidationError(
                    f"Footage days query limited to {AppConstants.TIMELINE_MAX_CAMERA_IDS} cameras"
                )
        intervals = self._recording_repo.list_intervals_in_range(
            camera_ids=cleaned_ids,
            start_utc=format_utc_iso(start_dt),
            end_utc=format_utc_iso(end_dt),
        )
        return extract_local_footage_days(intervals, year, month, tz_name)

    def bulk_set_lock(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        locked: bool,
    ) -> RangeLockResult:
        """Lock or unlock all clips overlapping ``[start_utc, end_utc)`` (admin-only, audited)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may lock or unlock recordings")
        self._require_camera(camera_id)
        clips = self._load_range_clips(camera_id, start_utc, end_utc)

        updated_ids: list[str] = []
        skipped = 0
        for clip in clips:
            path = self._resolve_contained_path(clip)
            if not path.is_file():
                skipped += 1
                continue
            if locked:
                write_lock_sidecar(path)
            else:
                remove_lock_sidecar(path)
            self._recording_repo.set_locked(clip.id, locked)
            updated_ids.append(clip.id)

        if updated_ids:
            self._event_repo.append_audit(
                ts_utc=format_utc_iso(self._now_utc()),
                actor=actor.username,
                action="recording.range_lock" if locked else "recording.range_unlock",
                target=f"camera:{camera_id}",
                detail=f"Set locked={locked} on {len(updated_ids)} clips ({start_utc}..{end_utc})",
            )

        return RangeLockResult(
            matched_count=len(clips),
            updated_count=len(updated_ids),
            skipped_count=skipped,
            clip_ids=tuple(updated_ids),
        )

    def delete_range(
        self,
        actor: AuthPrincipal,
        camera_id: str,
        start_utc: str,
        end_utc: str,
        dry_run: bool = False,
    ) -> RangeDeleteResult:
        """Preview or delete unlocked, unleased clips overlapping ``[start_utc, end_utc)``."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may delete recordings")
        self._require_camera(camera_id)
        clips = self._load_range_clips(camera_id, start_utc, end_utc)
        active_leased = self._leases.active_leased_ids()

        deletable: list[tuple[RecordingClip, Path]] = []
        skipped_locked = 0
        skipped_leased = 0
        for clip in clips:
            resolved = self._resolve_contained_path(clip)
            if clip.is_locked or sidecar_path_for_clip(resolved).is_file():
                skipped_locked += 1
                continue
            if clip.id in active_leased:
                skipped_leased += 1
                continue
            deletable.append((clip, resolved))

        snapped_start = min((c.start_utc for c, _ in deletable), default=None)
        snapped_end = max((c.end_utc for c, _ in deletable), default=None)
        total_duration = round(sum(c.duration_sec for c, _ in deletable), _ROUND_DECIMALS)
        total_bytes = sum(c.size_bytes for c, _ in deletable)

        if dry_run or not deletable:
            return RangeDeleteResult(
                dry_run=dry_run,
                matched_count=len(clips),
                deletable_count=len(deletable),
                deleted_count=0,
                skipped_locked_count=skipped_locked,
                skipped_leased_count=skipped_leased,
                total_duration_sec=total_duration,
                total_bytes=total_bytes,
                snapped_start_utc=snapped_start,
                snapped_end_utc=snapped_end,
            )

        for _clip, path in deletable:
            path.unlink(missing_ok=True)
            remove_sprite_sidecar(path)
        deleted_ids = [c.id for c, _ in deletable]
        self._recording_repo.delete_by_ids(deleted_ids)
        self._event_repo.append_audit(
            ts_utc=format_utc_iso(self._now_utc()),
            actor=actor.username,
            action="recording.range_delete",
            target=f"camera:{camera_id}",
            detail=(
                f"Deleted {len(deleted_ids)} unlocked clips "
                f"(skipped_locked={skipped_locked}, skipped_leased={skipped_leased}) "
                f"in {snapped_start}..{snapped_end}"
            ),
        )
        return RangeDeleteResult(
            dry_run=False,
            matched_count=len(clips),
            deletable_count=len(deletable),
            deleted_count=len(deleted_ids),
            skipped_locked_count=skipped_locked,
            skipped_leased_count=skipped_leased,
            total_duration_sec=total_duration,
            total_bytes=total_bytes,
            snapped_start_utc=snapped_start,
            snapped_end_utc=snapped_end,
        )
