"""Phase R0 live integration gate against pinned MediaMTX v1.22.1 hot-patch semantics.

Verifies empirical behavior of ``PATCH /v3/config/paths/patch/cam_<id>`` for:
  1. Active KP2P/SRT publisher path toggling ``record: true -> false -> true``.
  2. Active RTSP pull path toggling ``record: false`` alone vs ``record: false`` +
     ``sourceOnDemand: true`` while a reader is attached.

Security Invariant: Binds strictly to ephemeral 127.0.0.1 loopback ports with isolated
temporary storage and cleans up all subprocesses deterministically on exit.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import time
from contextlib import suppress
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import MediaServerError
from app.services.mediamtx_manager import (
    MediaMtxControlClient,
    build_rtsp_url,
    build_srt_publish_url,
)

_R0_INTERNAL_USER = "nvr_r0"
_R0_INTERNAL_PASS = "r0_loopback_secret_123"
_R0_SEGMENT_DURATION_SEC = 2
_R0_POLL_INTERVAL_SEC = 0.2
_R0_READY_TIMEOUT_SEC = 10.0
_R0_RECORD_WAIT_SEC = 4.5
_R0_QUIET_CHECK_SEC = 2.6


def _alloc_free_tcp_port() -> int:
    """Allocate an unused ephemeral loopback TCP port cleanly."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((AppConstants.MEDIAMTX_LOOPBACK_HOST, 0))
        return int(sock.getsockname()[1])


def _alloc_free_udp_port() -> int:
    """Allocate an unused ephemeral loopback UDP port cleanly."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((AppConstants.MEDIAMTX_LOOPBACK_HOST, 0))
        return int(sock.getsockname()[1])


def _render_r0_mediamtx_yaml(
    storage_dir: Path,
    rtsp_port: int,
    srt_port: int,
    api_port: int,
) -> str:
    """Render minimal isolated loopback MediaMTX YAML for Phase R0 hot-patch probing."""
    rec_tpl = str(storage_dir / "recordings" / "%path" / "%Y-%m-%d_%H-%M-%S-%f")
    kp2p_rtsp = build_rtsp_url(
        "cam_r0_kp2p",
        username=_R0_INTERNAL_USER,
        password=_R0_INTERNAL_PASS,
        port=rtsp_port,
    )
    lines = [
        "logLevel: warn",
        "logDestinations: [stdout]",
        "rtsp: yes",
        f"rtspAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{rtsp_port}",
        "rtmp: no",
        "hls: no",
        "webrtc: no",
        "moq: no",
        "srt: yes",
        f"srtAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{srt_port}",
        "api: yes",
        f"apiAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{api_port}",
        "authMethod: internal",
        "authInternalUsers:",
        f"  - user: {json.dumps(_R0_INTERNAL_USER)}",
        f"    pass: {json.dumps(_R0_INTERNAL_PASS)}",
        "    ips: []",
        "    permissions:",
        "      - action: publish",
        "      - action: read",
        "      - action: api",
        "pathDefaults:",
        "  record: yes",
        f"  recordPath: {json.dumps(rec_tpl)}",
        f"  recordFormat: {AppConstants.MEDIAMTX_RECORD_FORMAT}",
        f"  recordSegmentDuration: {_R0_SEGMENT_DURATION_SEC}s",
        f"  recordDeleteAfter: {AppConstants.MEDIAMTX_RECORD_DELETE_AFTER}",
        "paths:",
        "  cam_r0_kp2p:",
        "    source: publisher",
        "    record: yes",
        "  cam_r0_rtsp:",
        f"    source: {json.dumps(kp2p_rtsp)}",
        "    sourceOnDemand: no",
        "    rtspTransport: tcp",
        "    record: yes",
    ]
    return "\n".join(lines) + "\n"


def _extract_source_id(path_state: dict[str, object]) -> str | None:
    """Extract publisher/source session ID from MediaMTX ``/v3/paths/get`` payload."""
    src = path_state.get("source")
    if isinstance(src, dict) and src.get("id") is not None:
        return str(src["id"])
    return None


def _extract_reader_ids(path_state: dict[str, object]) -> set[str]:
    """Extract active reader session IDs from MediaMTX ``/v3/paths/get`` payload."""
    readers = path_state.get("readers")
    if not isinstance(readers, list):
        return set()
    return {
        str(item["id"])
        for item in readers
        if isinstance(item, dict) and item.get("id") is not None
    }


def _list_mp4_files(storage_dir: Path, path_name: str) -> list[Path]:
    """Return all recorded ``.mp4`` files for ``path_name`` sorted chronologically."""
    folder = storage_dir / "recordings" / path_name
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.mp4"))


async def _wait_for_path(
    client: MediaMtxControlClient,
    path_name: str,
    require_reader: bool = False,
    timeout_sec: float = _R0_READY_TIMEOUT_SEC,
) -> dict[str, object]:
    """Poll ``get_path`` until ``path_name`` is ready (and optionally has a reader)."""
    deadline = time.monotonic() + timeout_sec
    last_state: dict[str, object] | None = None
    while time.monotonic() < deadline:
        try:
            state = await client.get_path(path_name)
        except MediaServerError:
            state = None
        if state is not None and state.get("ready") is True:
            last_state = state
            if not require_reader or len(_extract_reader_ids(state)) > 0:
                return state
        await asyncio.sleep(_R0_POLL_INTERVAL_SEC)
    raise AssertionError(f"Path {path_name!r} did not reach ready/reader state: {last_state!r}")


async def _wait_for_new_mp4(
    storage_dir: Path,
    path_name: str,
    previous_names: set[str],
    timeout_sec: float = _R0_RECORD_WAIT_SEC,
) -> list[Path]:
    """Wait until at least one new non-empty fMP4 file appears for ``path_name``."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        files = _list_mp4_files(storage_dir, path_name)
        fresh = [f for f in files if f.name not in previous_names and f.stat().st_size > 0]
        if fresh:
            return files
        await asyncio.sleep(_R0_POLL_INTERVAL_SEC)
    raise AssertionError(f"No new non-empty .mp4 segment written for {path_name!r}")


async def _terminate_proc(proc: asyncio.subprocess.Process | None) -> None:
    """Terminate an async subprocess cleanly with bounded SIGKILL escalation."""
    if proc is None or proc.returncode is not None:
        return
    with suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        with suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=2.0)


@pytest.mark.integration
async def test_phase_r0_mediamtx_v1221_hotpatch_kp2p_and_rtsp(tmp_path: Path) -> None:
    """Empirically verifies MediaMTX v1.22.1 record & sourceOnDemand hot-patch behavior."""
    mediamtx_bin = shutil.which("mediamtx")
    ffmpeg_bin = shutil.which("ffmpeg")
    if mediamtx_bin is None or ffmpeg_bin is None:
        pytest.skip("mediamtx and ffmpeg binaries required for Phase R0 integration probe")

    rtsp_port = _alloc_free_tcp_port()
    srt_port = _alloc_free_udp_port()
    api_port = _alloc_free_tcp_port()

    cfg_path = tmp_path / "mediamtx_r0.yml"
    cfg_path.write_text(
        _render_r0_mediamtx_yaml(tmp_path, rtsp_port, srt_port, api_port),
        encoding="utf-8",
    )

    mtx_proc: asyncio.subprocess.Process | None = None
    pub_proc: asyncio.subprocess.Process | None = None
    kp2p_reader: asyncio.subprocess.Process | None = None
    rtsp_reader: asyncio.subprocess.Process | None = None

    try:
        mtx_proc = await asyncio.create_subprocess_exec(
            mediamtx_bin,
            str(cfg_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        client = MediaMtxControlClient(
            internal_password=_R0_INTERNAL_PASS,
            internal_user=_R0_INTERNAL_USER,
            base_url=f"http://{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{api_port}",
        )

        # Wait for Control API readiness
        api_deadline = time.monotonic() + _R0_READY_TIMEOUT_SEC
        while time.monotonic() < api_deadline:
            try:
                await client.list_paths()
                break
            except MediaServerError:
                await asyncio.sleep(_R0_POLL_INTERVAL_SEC)
        else:
            raise AssertionError("MediaMTX v1.22.1 Control API failed to become ready")

        # 1. Start synthetic H.264+AAC SRT publisher into cam_r0_kp2p
        srt_url = build_srt_publish_url(
            "cam_r0_kp2p",
            _R0_INTERNAL_USER,
            _R0_INTERNAL_PASS,
            port=srt_port,
        )
        pub_proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-re",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=15",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-g",
            "15",
            "-c:a",
            "aac",
            "-b:a",
            "32k",
            "-f",
            "mpegts",
            srt_url,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        await _wait_for_path(client, "cam_r0_kp2p")
        kp2p_read_url = build_rtsp_url(
            "cam_r0_kp2p", _R0_INTERNAL_USER, _R0_INTERNAL_PASS, port=rtsp_port
        )
        kp2p_reader = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            kp2p_read_url,
            "-f",
            "null",
            "-",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        # --- PROBE A: KP2P / SRT Publisher Path (record: true -> false -> true) ---
        kp2p_before = await _wait_for_path(client, "cam_r0_kp2p", require_reader=True)
        kp2p_src_before = _extract_source_id(kp2p_before)
        kp2p_readers_before = _extract_reader_ids(kp2p_before)
        initial_kp2p_files = await _wait_for_new_mp4(tmp_path, "cam_r0_kp2p", set())
        assert len(initial_kp2p_files) >= 1

        # Patch record=False while publisher + reader are active
        await client.patch_path_recording("r0_kp2p", record=False)
        await asyncio.sleep(AppConstants.MEDIAMTX_HOTPATCH_SETTLE_SEC)
        kp2p_after_off = await _wait_for_path(client, "cam_r0_kp2p", require_reader=True)
        kp2p_src_after_off = _extract_source_id(kp2p_after_off)
        kp2p_readers_after_off = _extract_reader_ids(kp2p_after_off)

        # Confirm NO new .mp4 segments appear after record=False settles
        settled_names = {f.name for f in _list_mp4_files(tmp_path, "cam_r0_kp2p")}
        await asyncio.sleep(_R0_QUIET_CHECK_SEC)
        post_quiet_names = {f.name for f in _list_mp4_files(tmp_path, "cam_r0_kp2p")}
        assert post_quiet_names == settled_names, "record=False must stop creating new segments"

        # Patch record=True and confirm new fMP4 segment writes resume
        await client.patch_path_recording("r0_kp2p", record=True)
        resumed_files = await _wait_for_new_mp4(tmp_path, "cam_r0_kp2p", post_quiet_names)
        assert len(resumed_files) > len(post_quiet_names)
        kp2p_after_on = await _wait_for_path(client, "cam_r0_kp2p", require_reader=True)

        # --- PROBE B: RTSP Pull Path (record=False alone vs record=False + sourceOnDemand=True) ---
        rtsp_read_url = build_rtsp_url(
            "cam_r0_rtsp", _R0_INTERNAL_USER, _R0_INTERNAL_PASS, port=rtsp_port
        )
        rtsp_reader = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_read_url,
            "-f",
            "null",
            "-",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        rtsp_before = await _wait_for_path(client, "cam_r0_rtsp", require_reader=True)
        rtsp_src_before = _extract_source_id(rtsp_before)
        rtsp_readers_before = _extract_reader_ids(rtsp_before)
        await _wait_for_new_mp4(tmp_path, "cam_r0_rtsp", set())

        # Sub-probe B1: Patch record=False ONLY (keep sourceOnDemand unchanged)
        await client.patch_path_recording("r0_rtsp", record=False)
        await asyncio.sleep(AppConstants.MEDIAMTX_HOTPATCH_SETTLE_SEC)
        rtsp_after_rec_only = await _wait_for_path(client, "cam_r0_rtsp", require_reader=True)
        rtsp_src_b1 = _extract_source_id(rtsp_after_rec_only)
        rtsp_readers_b1 = _extract_reader_ids(rtsp_after_rec_only)
        rtsp_settled = {f.name for f in _list_mp4_files(tmp_path, "cam_r0_rtsp")}
        await asyncio.sleep(_R0_QUIET_CHECK_SEC)
        assert {f.name for f in _list_mp4_files(tmp_path, "cam_r0_rtsp")} == rtsp_settled

        # Sub-probe B2: Patch record=False + sourceOnDemand=True while reader is active
        await client.patch_path_recording(
            "r0_rtsp",
            record=False,
            source_on_demand=True,
            source_on_demand_close_after=AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER,
        )
        await asyncio.sleep(AppConstants.MEDIAMTX_HOTPATCH_SETTLE_SEC)
        rtsp_after_sod = await client.get_path("cam_r0_rtsp")
        rtsp_src_b2 = _extract_source_id(rtsp_after_sod) if rtsp_after_sod else None
        rtsp_readers_b2 = _extract_reader_ids(rtsp_after_sod) if rtsp_after_sod else set()

        # Verify publisher survived & emit empirical Phase R0 telemetry summary
        assert pub_proc.returncode is None, "SRT publisher process must stay alive across patches"
        assert kp2p_after_on.get("ready") is True
        report = {
            "kp2p_record_off_source_preserved": kp2p_src_before == kp2p_src_after_off,
            "kp2p_record_off_reader_preserved": bool(
                kp2p_readers_before & kp2p_readers_after_off
            ),
            "kp2p_record_on_source_preserved": kp2p_src_before
            == _extract_source_id(kp2p_after_on),
            "rtsp_record_only_source_preserved": rtsp_src_before == rtsp_src_b1,
            "rtsp_record_only_reader_preserved": bool(rtsp_readers_before & rtsp_readers_b1),
            "rtsp_source_on_demand_path_ready": bool(
                rtsp_after_sod and rtsp_after_sod.get("ready")
            ),
            "rtsp_source_on_demand_source_preserved": rtsp_src_b1 == rtsp_src_b2,
            "rtsp_source_on_demand_reader_preserved": bool(rtsp_readers_b1 & rtsp_readers_b2),
            "rtsp_reader_exit_code": rtsp_reader.returncode,
            "kp2p_reader_exit_code": kp2p_reader.returncode,
        }
        print(f"\n[PHASE-R0-MEDIAMTX-V1.22.1] {json.dumps(report, sort_keys=True)}")
    finally:
        await _terminate_proc(rtsp_reader)
        await _terminate_proc(kp2p_reader)
        await _terminate_proc(pub_proc)
        await _terminate_proc(mtx_proc)
