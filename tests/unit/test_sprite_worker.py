"""Unit & integration tests for Phase R2 trickplay sprite pipeline and cleanup parity."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import UserRole
from app.domain.errors import ResourceNotFoundError, ValidationError
from app.domain.models import (
    AuthPrincipal,
    CameraRecord,
    DiskUsageStats,
    MountEntry,
    ProbedMediaInfo,
    RecordingClip,
    RetentionPolicy,
)
from app.services.recording_index_service import RecordingIndexService, _parse_trickplay_meta
from app.services.recording_indexer import (
    RecordingIndexer,
    sprite_path_for_clip,
)
from app.services.retention_reaper import ClipLeaseManager, RetentionReaper
from app.services.sprite_worker import (
    SpriteWorkerQueue,
    SubprocessSpriteRunner,
    build_sprite_ffmpeg_cmd,
    compute_sprite_dimensions,
)
from app.services.vod_service import VodService


class _FixedClock:
    def __init__(self, epoch_sec: int) -> None:
        self._epoch = epoch_sec

    def now_epoch_sec(self) -> int:
        return self._epoch

    def monotonic(self) -> float:
        return float(self._epoch)


class _StubMountInspector:
    def read_mounts(self) -> list[MountEntry]:  # pragma: no cover
        return []

    def stat_device_id(self, path: Path) -> int:  # pragma: no cover
        return 1

    def disk_usage(self, path: Path) -> DiskUsageStats:
        total = 100 * 1024**3
        free = 50 * 1024**3
        return DiskUsageStats(total, total - free, free)


class _StubProber:
    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        return ProbedMediaInfo(
            duration_sec=180.0,
            codec="H265",
            width=800,
            height=448,
            has_audio=True,
        )


class _StubTranscoder:
    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        dst_path.write_bytes(src_path.read_bytes())

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        dst_path.write_bytes(b"mp4")

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:
        dst_path.write_bytes(b"jpg")


class _FakeSpriteRunner:
    def __init__(self, behavior: str = "ok") -> None:
        self.behavior = behavior
        self.commands: list[list[str]] = []

    async def run(self, cmd: list[str], timeout_sec: float) -> int:
        self.commands.append(cmd)
        tmp_path = Path(cmd[-1])
        if self.behavior == "ok":
            tmp_path.write_bytes(b"\xff\xd8\xff\xe0jpeg")
            return 0
        if self.behavior == "empty":
            tmp_path.write_bytes(b"")
            return 0
        if self.behavior == "timeout":
            tmp_path.write_bytes(b"partial")
            raise TimeoutError("timed out")
        if self.behavior == "oserror":
            raise OSError("ffmpeg missing")
        tmp_path.write_bytes(b"partial")
        return 1


def _make_clip(
    clip_id: str,
    file_path: Path,
    duration_sec: float = 180.0,
    start_utc: str = "2026-12-07T10:00:00Z",
    end_utc: str = "2026-12-07T10:03:00Z",
    sprite_rel_path: str | None = None,
    sprite_meta_json: str | None = None,
) -> RecordingClip:
    return RecordingClip(
        id=clip_id,
        camera_id="cam_1",
        start_utc=start_utc,
        end_utc=end_utc,
        duration_sec=duration_sec,
        size_bytes=1024,
        stream_type=1,
        codec="H265",
        width=800,
        height=448,
        has_audio=True,
        file_path=str(file_path),
        is_locked=False,
        status="complete",
        sprite_rel_path=sprite_rel_path,
        sprite_meta_json=sprite_meta_json,
    )


@pytest.mark.unit
def test_sprite_dimensions_and_ffmpeg_command_builder(tmp_path: Path) -> None:
    """Verifies grid sizing (even height, partial rows) and low-priority keyframe command."""
    count, rows, w, h = compute_sprite_dimensions(180.0)
    assert (count, rows, w, h) == (12, 2, 160, 90)
    count_partial, rows_partial, _, _ = compute_sprite_dimensions(181.0)
    assert (count_partial, rows_partial) == (13, 3)

    src = tmp_path / "clip.mp4"
    tmp = tmp_path / "clip.mp4.sprite.jpg.tmp"
    cmd = build_sprite_ffmpeg_cmd(src, tmp, rows=rows_partial, width_px=w)
    assert cmd[:3] == ["nice", "-n", str(AppConstants.SPRITE_NICE_LEVEL)]
    assert "-skip_frame" in cmd and "nokey" in cmd
    assert any(f"tile={AppConstants.SPRITE_COLS}x{rows_partial}" in part for part in cmd)
    assert cmd[-1] == str(tmp)


@pytest.mark.unit
async def test_sprite_worker_queue_lifecycle_failures_and_backfill(tmp_path: Path) -> None:
    """Covers enqueue guards, full queue, backfill, success, timeout, OSError, and cleanup."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    rec_repo = SqliteRecordingRepository(db)

    rec_root = tmp_path / "recordings"
    cam_dir = rec_root / "cam_cam_1"
    cam_dir.mkdir(parents=True)
    mp4 = cam_dir / "2026-12-07_10-00-00.mp4"
    mp4.write_bytes(b"mp4data")

    clip = _make_clip("c1", mp4, duration_sec=180.0)
    short_clip = _make_clip("c_short", mp4, duration_sec=1.0)
    outside_clip = _make_clip("c_out", tmp_path / "outside.mp4", duration_sec=60.0)
    rec_repo.upsert_clip(clip)

    # Repo guardrails
    with pytest.raises(ValidationError):
        rec_repo.list_missing_sprites(0)
    assert len(rec_repo.list_missing_sprites(10)) == 1

    # Queue guards & maxsize=1
    runner = _FakeSpriteRunner("ok")
    worker = SpriteWorkerQueue(rec_root, rec_repo, runner=runner, max_queue_size=1)
    assert worker.enqueue(short_clip) is False
    assert worker.enqueue(clip) is True
    assert worker.enqueue(clip) is False  # duplicate
    other = _make_clip("c2", mp4, duration_sec=180.0)
    assert worker.enqueue(other) is False  # full queue
    assert worker.pending_count == 1

    # Start idempotency & drain
    worker.start()
    worker.start()
    await asyncio.sleep(0.05)
    await worker.stop()
    await worker.stop()

    updated = rec_repo.get_by_id("c1")
    assert updated is not None
    assert updated.sprite_rel_path == "cam_cam_1/2026-12-07_10-00-00.mp4.sprite.jpg"
    assert sprite_path_for_clip(mp4).is_file()
    meta = json.loads(updated.sprite_meta_json or "{}")
    assert meta["count"] == 12
    assert worker.enqueue(updated) is False  # already has sprite

    # Upsert without sprite metadata preserves existing sprite metadata via COALESCE
    rec_repo.upsert_clip(_make_clip("c1", mp4, duration_sec=180.0))
    preserved = rec_repo.get_by_id("c1")
    assert preserved is not None and preserved.sprite_rel_path is not None

    # Backfill ignores clips that already have sprites
    assert worker.enqueue_missing_sprites(10) == 0

    # Failure & edge modes
    assert await worker.generate_for_clip(short_clip) is False
    assert await worker.generate_for_clip(outside_clip) is False

    for bad_mode in ("timeout", "oserror", "empty", "nonzero"):
        bad_mp4 = cam_dir / f"bad_{bad_mode}.mp4"
        bad_mp4.write_bytes(b"data")
        bad_clip = _make_clip(f"c_{bad_mode}", bad_mp4, duration_sec=60.0)
        bad_worker = SpriteWorkerQueue(rec_root, rec_repo, runner=_FakeSpriteRunner(bad_mode))
        assert await bad_worker.generate_for_clip(bad_clip) is False
        assert not Path(f"{bad_mp4}{AppConstants.SPRITE_TMP_SUFFIX}").exists()


@pytest.mark.unit
def test_parse_trickplay_meta_handles_all_malformed_inputs(tmp_path: Path) -> None:
    """Proves _parse_trickplay_meta safely returns None for missing or corrupt JSON."""
    mp4 = tmp_path / "a.mp4"
    assert _parse_trickplay_meta(_make_clip("c", mp4)) is None
    for bad_json in ("{bad", "[]", '{"cols":6}', '{"interval_ms":0,"cols":6,"count":1,"w":160,"h":90}'):
        clip = _make_clip("c", mp4, sprite_rel_path="a.sprite.jpg", sprite_meta_json=bad_json)
        assert _parse_trickplay_meta(clip) is None

    valid_json = '{"interval_ms":15000,"cols":6,"count":12,"w":160,"h":90}'
    meta = _parse_trickplay_meta(
        _make_clip("c_ok", mp4, sprite_rel_path="a.sprite.jpg", sprite_meta_json=valid_json)
    )
    assert meta is not None
    assert meta.url == "/api/recordings/c_ok/sprite.jpg"


@pytest.mark.unit
def test_sprite_cleanup_parity_and_orphan_reconcile(tmp_path: Path) -> None:
    """Verifies .sprite.jpg removal across Reaper, VodService, RangeDelete, and Reconcile."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)
    cam = CameraRecord(
        id="cam_1",
        name="Cam 1",
        device_id="1234567890",
        channel=0,
        username="admin",
        password_enc="enc",
    )
    cam_repo.upsert(cam)

    rec_root = tmp_path / "recordings"
    cam_dir = rec_root / "cam_cam_1"
    cam_dir.mkdir(parents=True)
    clock = _FixedClock(int(datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC).timestamp()))
    leases = ClipLeaseManager(tmp_path / "leases", clock=clock)
    admin = AuthPrincipal(
        user_id="u1",
        username="admin",
        role=UserRole.ADMIN,
        auth_method="session",
    )

    # 1. Orphan sprite cleaned by RecordingIndexer.reconcile_storage; paired sprite preserved
    orphan_sprite = cam_dir / "ghost.mp4.sprite.jpg"
    orphan_sprite.write_bytes(b"jpg")
    paired_mp4 = cam_dir / "paired.mp4"
    paired_mp4.write_bytes(b"mp4")
    paired_sprite = sprite_path_for_clip(paired_mp4)
    paired_sprite.write_bytes(b"jpg")
    indexer = RecordingIndexer(rec_root, rec_repo, prober=_StubProber())
    indexer.reconcile_storage([cam])
    assert not orphan_sprite.exists()
    assert paired_sprite.is_file()

    # 2. VodService.resolve_sprite_path & delete_clip cleanup
    mp4_vod = cam_dir / "vod.mp4"
    mp4_vod.write_bytes(b"mp4")
    sp_vod = sprite_path_for_clip(mp4_vod)
    sp_vod.write_bytes(b"jpg")
    rec_repo.upsert_clip(
        _make_clip(
            "c_vod",
            mp4_vod,
            sprite_rel_path="cam_cam_1/vod.mp4.sprite.jpg",
            sprite_meta_json='{"interval_ms":15000,"cols":6,"count":1,"w":160,"h":90}',
        )
    )
    vod = VodService(
        recording_repo=rec_repo,
        camera_repo=cam_repo,
        event_repo=ev_repo,
        recordings_root=rec_root,
        lease_manager=leases,
        compat_cache_dir=tmp_path / "compat",
        transcoder=_StubTranscoder(),
        clock=clock,
    )
    assert vod.resolve_sprite_path("c_vod") == sp_vod.resolve()
    with pytest.raises(ResourceNotFoundError):
        vod.resolve_sprite_path("missing")

    # Path traversal rejected
    trav_mp4 = cam_dir / "trav.mp4"
    trav_mp4.write_bytes(b"mp4")
    rec_repo.upsert_clip(
        _make_clip(
            "c_trav",
            trav_mp4,
            start_utc="2026-12-07T08:00:00Z",
            end_utc="2026-12-07T08:03:00Z",
            sprite_rel_path="../../secret.jpg",
        )
    )
    with pytest.raises(ValidationError):
        vod.resolve_sprite_path("c_trav")

    vod.delete_clip(admin, "c_vod")
    assert not sp_vod.exists()

    # Missing sprite file on disk -> 404 ResourceNotFoundError
    rec_repo.upsert_clip(
        _make_clip(
            "c_missing_file",
            mp4_vod,
            start_utc="2026-12-07T08:10:00Z",
            end_utc="2026-12-07T08:13:00Z",
            sprite_rel_path="cam_cam_1/nope.sprite.jpg",
        )
    )
    with pytest.raises(ResourceNotFoundError):
        vod.resolve_sprite_path("c_missing_file")

    # 3. RangeDelete removes .sprite.jpg
    mp4_rng = cam_dir / "rng.mp4"
    mp4_rng.write_bytes(b"mp4")
    sp_rng = sprite_path_for_clip(mp4_rng)
    sp_rng.write_bytes(b"jpg")
    rec_repo.upsert_clip(
        _make_clip("c_rng", mp4_rng, sprite_rel_path="cam_cam_1/rng.mp4.sprite.jpg")
    )
    idx_svc = RecordingIndexService(rec_repo, cam_repo, ev_repo, rec_root, leases, clock)
    res = idx_svc.delete_range(
        admin,
        "cam_1",
        "2026-12-07T09:59:00Z",
        "2026-12-07T10:10:00Z",
        dry_run=False,
    )
    assert res.deleted_count == 1
    assert not sp_rng.exists()

    # 4. RetentionReaper removes .sprite.jpg
    mp4_exp = cam_dir / "exp.mp4"
    mp4_exp.write_bytes(b"mp4")
    sp_exp = sprite_path_for_clip(mp4_exp)
    sp_exp.write_bytes(b"jpg")
    rec_repo.upsert_clip(
        _make_clip(
            "c_exp",
            mp4_exp,
            start_utc="2026-11-01T00:00:00Z",
            end_utc="2026-11-01T00:03:00Z",
            sprite_rel_path="cam_cam_1/exp.mp4.sprite.jpg",
        )
    )
    reaper = RetentionReaper(rec_root, rec_repo, _StubMountInspector(), leases, clock=clock)
    reaper.run_once(
        [cam],
        RetentionPolicy(default_retention_days=7, max_storage_gb=0.0, min_free_disk_gb=0.0),
    )
    assert not sp_exp.exists()


@pytest.mark.unit
async def test_subprocess_sprite_runner_success_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers SubprocessSpriteRunner normal exit and TimeoutError kill/wait cleanup."""
    import sys

    runner = SubprocessSpriteRunner()
    rc = await runner.run([sys.executable, "-c", "pass"], timeout_sec=5.0)
    assert rc == 0

    with pytest.raises(TimeoutError):
        await runner.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout_sec=0.05)


@pytest.mark.unit
def test_sprite_route_module_exports_expected_handler() -> None:
    """Confirms GET /{clip_id}/sprite.jpg route is registered on the recordings router."""
    from app.web.routers import recordings as rec_router

    paths = [getattr(r, "path", "") for r in rec_router.router.routes]
    assert "/api/recordings/{clip_id}/sprite.jpg" in paths
    # Sanity-check httpx is importable for integration runs
    assert httpx is not None
