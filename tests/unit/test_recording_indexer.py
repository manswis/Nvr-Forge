"""Exhaustive stress unit tests for RecordingIndexer, FFprobe parser, and .locked sidecars."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.database import SqliteDatabase
from app.db.recording_repo import SqliteRecordingRepository
from app.domain.enums import RecordingStatus
from app.domain.errors import ValidationError
from app.domain.models import CameraRecord, ProbedMediaInfo
from app.services.recording_indexer import (
    FfprobeMediaProber,
    RecordingIndexer,
    parse_ffprobe_json,
    parse_segment_start_utc,
    remove_lock_sidecar,
    sidecar_path_for_clip,
    write_lock_sidecar,
)


class _StubProber:
    """Controllable MediaProber returning per-filename ProbedMediaInfo or None."""

    def __init__(self, responses: dict[str, ProbedMediaInfo | None]) -> None:
        self._responses = responses

    def probe(self, file_path: Path) -> ProbedMediaInfo | None:
        return self._responses.get(file_path.name)


@pytest.mark.unit
def test_parse_ffprobe_json_positive_and_adversarial_inputs() -> None:
    """Covers H265/H264/unknown codecs, duration fallback, audio detection, and corrupt JSON."""
    valid_hevc = json.dumps(
        {
            "streams": [
                "not-a-dict",
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 800,
                    "height": 448,
                    "duration": "180.0",
                },
                {"codec_type": "video", "codec_name": "h264", "width": 100, "height": 100},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
            "format": {"duration": "179.85"},
        }
    )
    info = parse_ffprobe_json(valid_hevc)
    assert info == ProbedMediaInfo(179.85, AppConstants.CODEC_H265, 800, 448, True)

    # Stream-level duration fallback, string/invalid dims, H264 video-only, custom/empty codec
    h264_stream_dur = json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": "1920",
                    "height": True,
                    "duration": "12.5",
                }
            ],
            "format": {"duration": "NaN"},
        }
    )
    info2 = parse_ffprobe_json(h264_stream_dur)
    assert info2 == ProbedMediaInfo(12.5, AppConstants.CODEC_H264, 1920, 0, False)

    custom_codec = json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "width": -10,
                    "height": "bad",
                    "duration": "5.0",
                }
            ],
            "format": "not-a-dict",
        }
    )
    assert parse_ffprobe_json(custom_codec) == ProbedMediaInfo(5.0, "VP9", 0, 0, False)

    blank_codec = json.dumps(
        {
            "streams": [{"codec_type": "video", "codec_name": " ", "duration": "3.0"}],
            "format": {"duration": True},
        }
    )
    assert parse_ffprobe_json(blank_codec) == ProbedMediaInfo(3.0, "UNKNOWN", 0, 0, False)

    # Adversarial / malformed inputs must all return None safely
    for bad in (
        "{broken",
        "[]",
        json.dumps({"streams": "not-a-list"}),
        json.dumps({"streams": [{"codec_type": "audio"}]}),
        json.dumps({"streams": [{"codec_type": "video", "duration": "0"}]}),
        json.dumps({"streams": [{"codec_type": "video", "duration": "-5"}]}),
        json.dumps({"streams": [{"codec_type": "video", "duration": "inf"}]}),
        json.dumps({"streams": [{"codec_type": "video", "duration": "abc"}]}),
        json.dumps({"streams": [{"codec_type": "video"}], "format": {}}),
    ):
        assert parse_ffprobe_json(bad) is None


@pytest.mark.unit
def test_ffprobe_media_prober_subprocess_paths(tmp_path: Path) -> None:
    """Covers ffprobe success, non-zero exit code, TimeoutExpired, and OSError."""
    clip = tmp_path / "sample.mp4"
    clip.write_bytes(b"mp4")
    ok_stdout = json.dumps(
        {
            "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 800, "height": 448}],
            "format": {"duration": "10.0"},
        }
    )

    def _ok_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["ffprobe"], returncode=0, stdout=ok_stdout)

    assert FfprobeMediaProber(runner=_ok_runner).probe(clip) == ProbedMediaInfo(
        10.0, AppConstants.CODEC_H265, 800, 448, False
    )

    def _fail_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["ffprobe"], returncode=1, stdout="", stderr="err")

    assert FfprobeMediaProber(runner=_fail_runner).probe(clip) is None

    def _timeout_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=10.0)

    assert FfprobeMediaProber(runner=_timeout_runner).probe(clip) is None

    def _oserr_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise OSError("ffprobe not installed")

    assert FfprobeMediaProber(runner=_oserr_runner).probe(clip) is None


@pytest.mark.unit
def test_sidecars_and_segment_start_timestamp_parsing(tmp_path: Path) -> None:
    """Covers .locked sidecar write/remove errors and UTC filename/mtime parsing."""
    f_micro = tmp_path / "2026-12-05_14-03-01-123456.mp4"
    f_micro.write_bytes(b"x")
    assert parse_segment_start_utc(f_micro) == datetime(2026, 12, 5, 14, 3, 1, 123456, tzinfo=UTC)

    f_sec = tmp_path / "2026-12-05_14-03-01.mp4"
    f_sec.write_bytes(b"x")
    assert parse_segment_start_utc(f_sec) == datetime(2026, 12, 5, 14, 3, 1, tzinfo=UTC)

    f_custom = tmp_path / "custom_clip.mp4"
    f_custom.write_bytes(b"x")
    os.utime(f_custom, (1796479200, 1796479200))
    assert parse_segment_start_utc(f_custom) == datetime.fromtimestamp(1796479200, tz=UTC)

    sidecar = write_lock_sidecar(f_micro)
    assert sidecar == sidecar_path_for_clip(f_micro)
    assert sidecar.is_file()
    remove_lock_sidecar(f_micro)
    assert not sidecar.exists()
    remove_lock_sidecar(f_micro)  # Idempotent when absent

    with pytest.raises(ValidationError):
        write_lock_sidecar(tmp_path / "missing.mp4")


@pytest.mark.unit
def test_recording_indexer_single_and_reconcile_stress(tmp_path: Path) -> None:
    """Tests traversal guard, 0B/sub-1s deletion, partial/complete indexing, and sidecar restore."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    rec_repo = SqliteRecordingRepository(db)
    rec_root = tmp_path / "storage" / "recordings"
    cam_dir = rec_root / "cam_1" / "2026-12-05"
    cam_dir.mkdir(parents=True)

    complete_f = cam_dir / "2026-12-05_10-00-00-000000.mp4"
    partial_f = cam_dir / "2026-12-05_10-03-00-000000.mp4"
    locked_f = cam_dir / "2026-12-05_10-06-00-000000.mp4"
    zero_f = cam_dir / "2026-12-05_10-09-00-000000.mp4"
    short_f = cam_dir / "2026-12-05_10-12-00-000000.mp4"
    corrupt_f = cam_dir / "2026-12-05_10-15-00-000000.mp4"
    weird_dir = cam_dir / "weird_dir.mp4"
    weird_dir.mkdir()

    complete_f.write_bytes(b"A" * 5000)
    partial_f.write_bytes(b"B" * 2000)
    locked_f.write_bytes(b"C" * 5000)
    write_lock_sidecar(locked_f)
    zero_f.write_bytes(b"")
    short_f.write_bytes(b"S" * 100)
    corrupt_f.write_bytes(b"BAD")

    prober = _StubProber(
        {
            complete_f.name: ProbedMediaInfo(180.0, "H265", 800, 448, True),
            partial_f.name: ProbedMediaInfo(25.0, "H265", 800, 448, True),
            locked_f.name: ProbedMediaInfo(179.0, "H265", 2304, 1296, True),
            short_f.name: ProbedMediaInfo(0.4, "H265", 800, 448, False),
            corrupt_f.name: None,
        }
    )
    indexer = RecordingIndexer(rec_root, rec_repo, prober=prober)

    # Validation & path-traversal security checks
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"secret")
    with pytest.raises(ValidationError):
        indexer.index_segment("", complete_f)
    with pytest.raises(ValidationError):
        indexer.index_segment("1", complete_f, expected_segment_sec=0)
    with pytest.raises(ValidationError, match="escapes recordings root"):
        indexer.index_segment("1", outside)
    assert outside.exists()  # Never touched

    # Missing file returns skipped_unreadable
    miss_res = indexer.index_segment("1", cam_dir / "missing.mp4")
    assert miss_res.clip is None and miss_res.action == "skipped_unreadable"

    # Full reconciliation across 2 cameras (cam_2 folder absent -> gracefully skipped)
    cams = [
        CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:a", segment_sec_override=180),
        CameraRecord("2", "Cam 2", "6116915405", 0, "admin", "v1:b"),
    ]
    summary = indexer.reconcile_storage(cams)
    assert summary.indexed == 3
    assert summary.deleted_empty == 3  # zero_f, short_f, corrupt_f
    assert summary.locks_restored == 1
    assert summary.skipped == 1  # weird_dir.mp4 directory

    assert not zero_f.exists() and not short_f.exists() and not corrupt_f.exists()
    assert complete_f.exists() and partial_f.exists() and locked_f.exists()

    clips = rec_repo.list_in_range("1", "2026-12-05T00:00:00Z", "2026-12-05T23:59:59Z")
    assert len(clips) == 3
    by_path = {Path(c.file_path).name: c for c in clips}
    assert by_path[complete_f.name].status == RecordingStatus.COMPLETE.value
    assert by_path[partial_f.name].status == RecordingStatus.PARTIAL.value
    assert by_path[locked_f.name].is_locked is True

    # Second reconcile_storage skips ffprobe completely for already-indexed unchanged clips
    class _NeverProbe:
        def probe(self, _file_path: Path) -> ProbedMediaInfo | None:  # pragma: no cover
            raise AssertionError("ffprobe must be skipped for unchanged indexed clips")

    fast_indexer = RecordingIndexer(rec_root, rec_repo, prober=_NeverProbe())
    second = fast_indexer.reconcile_storage(cams)
    assert second.indexed == 3 and second.locks_restored == 1

    # Default FfprobeMediaProber construction path works without error
    assert RecordingIndexer(rec_root, rec_repo) is not None
