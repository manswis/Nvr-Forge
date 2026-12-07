"""Exhaustive unit tests for zip_streamer.py and vod_service.py."""

from __future__ import annotations

import asyncio
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import RecordingStatus, UserRole
from app.domain.errors import (
    AuthorizationError,
    ClipLockedError,
    MediaServerError,
    RangeNotSatisfiableError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.models import AuthPrincipal, CameraRecord, RecordingClip
from app.services.retention_reaper import ClipLeaseManager
from app.services.vod_service import (
    FfmpegMediaTranscoder,
    VodService,
    iter_file_range,
    parse_http_byte_range,
)
from app.services.zip_streamer import sanitize_zip_member_name, stream_zip_files


@pytest.mark.unit
async def test_zip_streamer_sanitization_and_valid_zip_archive(tmp_path: Path) -> None:
    """Verifies ZIP Slip sanitization and byte-exact streaming ZIP readability."""
    assert sanitize_zip_member_name("/cam_1/../clip.mp4") == "cam_1/clip.mp4"
    assert sanitize_zip_member_name("a\\b\\c.mp4") == "a/b/c.mp4"
    for bad in ("", "/", "..", "../.."):
        with pytest.raises(ValidationError):
            sanitize_zip_member_name(bad)

    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f1.write_bytes(b"HEADER_A" + b"\x11" * 2048)
    f2.write_bytes(b"HEADER_B" + b"\x22" * 4096)

    with pytest.raises(ValidationError):
        async for _ in stream_zip_files([]):
            pass
    with pytest.raises(ValidationError):
        async for _ in stream_zip_files([("a.mp4", f1)], chunk_bytes=0):
            pass

    buf = bytearray()
    async for chunk in stream_zip_files(
        [("cam_1/a.mp4", f1), ("cam_1/b.mp4", f2)],
        chunk_bytes=512,
    ):
        buf.extend(chunk)

    with zipfile.ZipFile(io.BytesIO(buf), "r") as zf:
        assert zf.testzip() is None
        assert zf.namelist() == ["cam_1/a.mp4", "cam_1/b.mp4"]
        assert zf.read("cam_1/a.mp4") == f1.read_bytes()
        assert zf.read("cam_1/b.mp4") == f2.read_bytes()


@pytest.mark.unit
async def test_http_byte_range_parser_and_file_iterator(tmp_path: Path) -> None:
    """Stress-tests RFC 9110 byte ranges, boundary clamping, 416 errors, and chunked reads."""
    assert parse_http_byte_range(None, 100) is None
    assert parse_http_byte_range("   ", 100) is None
    assert parse_http_byte_range("bytes=0-9", 100) == (0, 9)
    assert parse_http_byte_range("bytes=50-", 100) == (50, 99)
    assert parse_http_byte_range("bytes=0-500", 100) == (0, 99)
    assert parse_http_byte_range("bytes=-10", 100) == (90, 99)
    assert parse_http_byte_range("bytes=-500", 100) == (0, 99)

    for bad_hdr, sz in (
        ("bytes=0-1", 0),
        ("items=0-1", 100),
        ("bytes=0-1,2-3", 100),
        ("bytes=-", 100),
        ("bytes=-0", 100),
        ("bytes=100-105", 100),
        ("bytes=20-10", 100),
    ):
        with pytest.raises(RangeNotSatisfiableError):
            parse_http_byte_range(bad_hdr, sz)

    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"0123456789")
    collected = b"".join([c async for c in iter_file_range(sample, 2, 7, chunk_bytes=2)])
    assert collected == b"234567"
    # Reading beyond actual EOF terminates cleanly
    truncated = b"".join([c async for c in iter_file_range(sample, 8, 20, chunk_bytes=4)])
    assert truncated == b"89"


@pytest.mark.unit
async def test_ffmpeg_media_transcoder_success_error_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers FfmpegMediaTranscoder compat, concat, snapshot, non-zero exit, and timeout."""
    orig_exec = asyncio.create_subprocess_exec
    src = tmp_path / "in.mp4"
    src.write_bytes(b"MP4")

    recorded_cmds: list[tuple[str, ...]] = []

    def _patch_exec(py_code: str) -> None:
        async def _fake_exec(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
            recorded_cmds.append(tuple(str(a) for a in args))
            return await orig_exec(sys.executable, "-c", py_code, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    # 1. Success paths for compat, concat, and snapshot
    dst_compat = tmp_path / "cache" / "c1.mp4"
    tmp_compat = str(dst_compat.with_suffix(".tmp.mp4"))
    _patch_exec(f"import pathlib; pathlib.Path({tmp_compat!r}).write_bytes(b'H264')")
    tr = FfmpegMediaTranscoder(vod_timeout_sec=5.0, snapshot_timeout_sec=5.0)
    await tr.transcode_compat_h264(src, dst_compat)
    assert dst_compat.read_bytes() == b"H264"

    dst_concat = tmp_path / "merged.mp4"
    _patch_exec(f"import pathlib; pathlib.Path({str(dst_concat)!r}).write_bytes(b'MERGED')")
    await tr.concat_clips([src], dst_concat)
    assert dst_concat.read_bytes() == b"MERGED"
    with pytest.raises(ValidationError):
        await tr.concat_clips([], dst_concat)

    dst_snap = tmp_path / "snaps" / "cam_1.jpg"
    tmp_snap = str(dst_snap.with_suffix(".tmp.jpg"))
    _patch_exec(f"import pathlib; pathlib.Path({tmp_snap!r}).write_bytes(b'JPG')")
    await tr.capture_snapshot("rtsp://127.0.0.1:8554/cam_1", dst_snap)
    assert dst_snap.read_bytes() == b"JPG"
    snap_cmd = recorded_cmds[-1]
    assert "-skip_frame" in snap_cmd and "nokey" in snap_cmd
    assert snap_cmd.index("-skip_frame") < snap_cmd.index("-i")

    # 2. Non-zero exit cleans temp file and raises MediaServerError
    _patch_exec("import sys; sys.stderr.write('decode error'); sys.exit(1)")
    with pytest.raises(MediaServerError, match="decode error"):
        await tr.transcode_compat_h264(src, tmp_path / "fail.mp4")
    with pytest.raises(MediaServerError):
        await tr.capture_snapshot("rtsp://127.0.0.1:8554/cam_1", tmp_path / "fail.jpg")

    # 3. Timeout kills process and raises MediaServerError
    _patch_exec("import time; time.sleep(10)")
    tr_fast = FfmpegMediaTranscoder(vod_timeout_sec=0.05, snapshot_timeout_sec=0.05)
    with pytest.raises(MediaServerError, match="timed out"):
        await tr_fast.concat_clips([src], tmp_path / "timeout.mp4")


class _CountingTranscoder:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.compat_calls = 0
        self.concat_calls = 0

    async def transcode_compat_h264(self, src_path: Path, dst_path: Path) -> None:
        self.compat_calls += 1
        await asyncio.sleep(0.02)
        if self.fail:
            raise MediaServerError("transcode failed")
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"X" * 100)

    async def concat_clips(self, source_paths: list[Path], dst_path: Path) -> None:
        self.concat_calls += 1
        if self.fail:
            raise MediaServerError("concat failed")
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(b"".join(p.read_bytes() for p in source_paths))

    async def capture_snapshot(self, rtsp_url: str, dst_path: Path) -> None:  # pragma: no cover
        raise NotImplementedError


@pytest.mark.unit
async def test_vod_service_single_flight_lru_leases_locks_zip_and_concat(tmp_path: Path) -> None:
    """Covers compat single-flight, LRU eviction, path guard, locks, leases, ZIP & concat."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    rec_repo = SqliteRecordingRepository(db)
    ev_repo = SqliteEventRepository(db)
    cam_repo.upsert(CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:pw"))

    rec_root = tmp_path / "storage" / "recordings"
    cam_dir = rec_root / "cam_1"
    cam_dir.mkdir(parents=True)
    f1 = cam_dir / "c1.mp4"
    f2 = cam_dir / "c2.mp4"
    f1.write_bytes(b"CLIP1_DATA")
    f2.write_bytes(b"CLIP2_DATA")

    clip1 = RecordingClip(
        "c1", "1", "2026-12-05T10:00:00Z", "2026-12-05T10:05:00Z",
        300.0, 10, 1, "H265", 800, 448, True, str(f1), False, RecordingStatus.COMPLETE.value,
    )
    clip2 = RecordingClip(
        "c2", "1", "2026-12-05T10:05:00Z", "2026-12-05T10:10:00Z",
        300.0, 10, 1, "H265", 800, 448, True, str(f2), False, RecordingStatus.COMPLETE.value,
    )
    clip_escape = RecordingClip(
        "esc", "1", "2026-12-05T10:10:00Z", "2026-12-05T10:15:00Z",
        300.0, 10, 1, "H265", 800, 448, True, str(tmp_path / "outside.mp4"), False, "complete",
    )
    clip_missing_file = RecordingClip(
        "gone", "1", "2026-12-05T10:15:00Z", "2026-12-05T10:20:00Z",
        300.0, 10, 1, "H265", 800, 448, True, str(cam_dir / "missing.mp4"), False, "complete",
    )
    for c in (clip1, clip2, clip_escape, clip_missing_file):
        rec_repo.upsert_clip(c)

    leases = ClipLeaseManager(tmp_path / "leases")
    cache_dir = tmp_path / "compat_cache"
    transcoder = _CountingTranscoder()
    vod = VodService(
        rec_repo,
        cam_repo,
        ev_repo,
        rec_root,
        leases,
        compat_cache_dir=cache_dir,
        transcoder=transcoder,
        max_compat_cache_bytes=150,
    )
    admin = AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")
    viewer = AuthPrincipal("u2", "viewer", UserRole.VIEWER, "cookie")

    # 1. List recordings validation & locked filter
    with pytest.raises(ResourceNotFoundError):
        vod.list_recordings("missing", "2026-12-05T00:00:00Z", "2026-12-05T23:59:59Z")
    with pytest.raises(ValidationError):
        vod.list_recordings("1", "2026-12-05T23:00:00Z", "2026-12-05T01:00:00Z")
    assert len(vod.list_recordings("1", "2026-12-05T00:00:00Z", "2026-12-05T23:59:59Z")) == 4
    assert (
        vod.list_recordings("1", "2026-12-05T00:00:00Z", "2026-12-05T23:59:59Z", locked_only=True)
        == []
    )

    # 2. Path traversal & missing file & missing clip guards
    assert vod._evict_compat_cache_lru() == 0  # Non-existent cache dir returns 0
    with pytest.raises(ResourceNotFoundError):
        await vod.prepare_stream("no_such_clip")
    with pytest.raises(ValidationError, match="escapes"):
        await vod.prepare_stream("esc")
    with pytest.raises(ResourceNotFoundError, match="missing on disk"):
        await vod.prepare_stream("gone")

    # 3. Single-flight compat transcode (3 concurrent callers -> only 1 transcode!) + LRU eviction
    cache_dir.mkdir(parents=True)
    assert vod._evict_compat_cache_lru() == 0
    (cache_dir / "inflight.tmp.mp4").write_bytes(b"TMP")
    res = await asyncio.gather(
        vod.prepare_stream("c1", compat_h264=True),
        vod.prepare_stream("c1", compat_h264=True),
        vod.prepare_stream("c1", compat_h264=True),
    )
    assert transcoder.compat_calls == 1
    for _c, _p, lp in res:
        vod.release_lease(lp)

    # Make c1 older, then transcode c2 (200B total > 150B budget -> evicts c1!)
    os.utime(cache_dir / "c1.mp4", (1_700_000_000, 1_700_000_000))
    _c2, _p2, lp2 = await vod.prepare_stream("c2", compat_h264=True)
    assert not (cache_dir / "c1.mp4").exists() and (cache_dir / "c2.mp4").exists()
    vod.release_lease(lp2)

    # Transcode failure releases lease cleanly
    transcoder.fail = True
    with pytest.raises(MediaServerError):
        await vod.prepare_stream("c1", compat_h264=True)
    assert "c1" not in leases.active_leased_ids()
    transcoder.fail = False

    # 4. Lock/unlock + active lease delete protection + RBAC
    with pytest.raises(AuthorizationError):
        vod.set_lock(viewer, "c1", True)
    with pytest.raises(ResourceNotFoundError):
        vod.set_lock(admin, "missing", True)
    locked = vod.set_lock(admin, "c1", True)
    assert locked.is_locked is True and Path(f"{f1}.locked").is_file()
    with pytest.raises(ClipLockedError, match="locked"):
        vod.delete_clip(admin, "c1")
    unlocked = vod.set_lock(admin, "c1", False)
    assert unlocked.is_locked is False and not Path(f"{f1}.locked").exists()

    _, _, active_lease = await vod.prepare_stream("c1", compat_h264=False)
    with pytest.raises(ClipLockedError, match="active download"):
        vod.delete_clip(admin, "c1")
    vod.release_lease(active_lease)

    with pytest.raises(AuthorizationError):
        vod.delete_clip(viewer, "c1")
    with pytest.raises(ResourceNotFoundError):
        vod.delete_clip(admin, "missing")

    # 5. ZIP & Concat preparation + bounds + rollback on errors
    with pytest.raises(ValidationError):
        vod.prepare_zip_entries([])
    with pytest.raises(ValidationError):
        vod.prepare_zip_entries(["c1"] * (AppConstants.VOD_ZIP_MAX_CLIPS + 1))
    with pytest.raises(ResourceNotFoundError):
        vod.prepare_zip_entries(["c1", "does_not_exist"])
    assert "c1" not in leases.active_leased_ids()  # Lease rolled back!

    z_entries, z_leases = vod.prepare_zip_entries(["c1", "c2"])
    assert len(z_entries) == 2
    for lp in z_leases:
        vod.release_lease(lp)

    with pytest.raises(ResourceNotFoundError):
        await vod.export_concat_range(
            "1", "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z", tmp_path / "none.mp4"
        )
    merged, c_leases = await vod.export_concat_range(
        "1", "2026-12-05T10:00:00Z", "2026-12-05T10:09:00Z", tmp_path / "out.mp4"
    )
    assert merged.read_bytes() == b"CLIP1_DATACLIP2_DATA"
    for lp in c_leases:
        vod.release_lease(lp)

    transcoder.fail = True
    with pytest.raises(MediaServerError):
        await vod.export_concat_range(
            "1", "2026-12-05T10:00:00Z", "2026-12-05T10:09:00Z", tmp_path / "fail_out.mp4"
        )
    assert "c1" not in leases.active_leased_ids()

    # Exceed concat clip limit
    rec_repo.delete_by_ids(["esc", "gone"])
    vod.delete_clip(admin, "c1")
    assert rec_repo.get_by_id("c1") is None
    for idx in range(AppConstants.VOD_CONCAT_MAX_CLIPS + 1):
        rec_repo.upsert_clip(
            RecordingClip(
                f"bulk_{idx}",
                "1",
                "2026-12-06T00:00:00Z",
                "2026-12-06T00:01:00Z",
                60.0,
                10,
                1,
                "H265",
                800,
                448,
                True,
                f"{f2}_{idx}",
                False,
                "complete",
            )
        )
    with pytest.raises(ValidationError, match="Range export limited"):
        await vod.export_concat_range(
            "1", "2026-12-06T00:00:00Z", "2026-12-06T01:00:00Z", tmp_path / "too_many.mp4"
        )
