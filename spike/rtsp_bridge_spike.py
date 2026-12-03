"""Phase 0b Live Bridge Spike: KP2P -> MPEG-TS -> FFmpeg -> MediaMTX (fMP4 + WebRTC).

Launches an ephemeral loopback MediaMTX instance asynchronously, streams live
H.265/AAC MPEG-TS from KP2P into FFmpeg RTSP copy output, cuts real fMP4
segments, and cleanly finalizes active segments on exit.

Usage:
    NVR_PASS=<device_pw> python3 -m spike.rtsp_bridge_spike \
        --device-id JAS5D86233744713 --stream 1 --duration 35 --segment-sec 10
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from app.config import AppConstants, SpikeTargetConfig
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.mediamtx_manager import (
    build_srt_publish_url,
    detect_webrtc_ice_hosts,
    generate_internal_secret,
    render_mediamtx_config,
)


class AsyncStreamWriterTsSink:
    """Forwards 188-byte MPEG-TS packets into an asyncio StreamWriter pipe."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._bytes_written = 0

    def write(self, chunk: bytes) -> None:
        if self._writer.is_closing():
            return
        self._writer.write(chunk)
        self._bytes_written += len(chunk)

    def flush(self) -> None:
        pass


def _parse_args() -> argparse.Namespace:  # pragma: no cover
    parser = argparse.ArgumentParser(description="NVR-Forge KP2P -> MediaMTX fMP4 Bridge Spike")
    parser.add_argument("--device-id", required=True, help="10-digit ID or prefixed EseeID")
    parser.add_argument("--user", default="admin", help="Camera username")
    parser.add_argument("--channel", type=int, default=0, help="0-based camera channel")
    parser.add_argument("--stream", type=int, default=1, choices=[0, 1], help="0=HD, 1=SD")
    parser.add_argument("--duration", type=float, default=35.0, help="Capture seconds")
    parser.add_argument("--segment-sec", type=int, default=10, help="fMP4 segment seconds")
    parser.add_argument("--out-dir", default="/storage/spike_fmp4", help="Output storage root")
    return parser.parse_args()


async def _wait_tcp_ready(host: str, port: int, timeout_sec: float = 8.0) -> None:  # pragma: no cover
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            _reader, writer = await asyncio.open_connection(host, port)
            writer.close()
            await writer.wait_closed()
            return
        except OSError:
            await asyncio.sleep(0.1)
    raise TimeoutError(f"MediaMTX did not open {host}:{port} within {timeout_sec}s")


async def _run_bridge(args: argparse.Namespace) -> int:  # pragma: no cover
    password = os.environ.get("NVR_PASS", "")
    storage_root = Path(args.out_dir)
    storage_root.mkdir(parents=True, exist_ok=True)
    secret = generate_internal_secret()
    ice_hosts = detect_webrtc_ice_hosts(os.environ.get("NVR_WEBRTC_ADDITIONAL_HOSTS"))

    cfg_yaml = render_mediamtx_config(
        camera_ids=["1"],
        internal_password=secret,
        storage_dir=storage_root,
        segment_sec=args.segment_sec,
        webrtc_ice_hosts=ice_hosts,
    )
    # SRT carries the MPEG-TS verbatim (-c copy): avoids the RTSP muxer's ADTS/extradata limit.
    srt_url = build_srt_publish_url(
        f"{AppConstants.MEDIAMTX_PATH_PREFIX}1",
        AppConstants.MEDIAMTX_INTERNAL_USER,
        secret,
    )

    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as tf:
        tf.write(cfg_yaml)
        cfg_path = Path(tf.name)

    mtx_proc = await asyncio.create_subprocess_exec(
        "mediamtx",
        str(cfg_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    ffmpeg_proc: asyncio.subprocess.Process | None = None
    try:
        await _wait_tcp_ready(AppConstants.MEDIAMTX_LOOPBACK_HOST, AppConstants.MEDIAMTX_RTSP_PORT)
        ffmpeg_proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-fflags",
            "+genpts",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-f",
            "mpegts",
            srt_url,
            stdin=asyncio.subprocess.PIPE,
        )
        assert ffmpeg_proc.stdin is not None
        target = SpikeTargetConfig(
            device_id=args.device_id,
            username=args.user,
            password=password,
            channel=args.channel,
            stream_profile=args.stream,
            duration_sec=args.duration,
            probe_setup=False,
        )
        endpoint = await NgwRelayLocator().locate(target.device_id)
        client = Kp2pRelayClient(transport_factory=WebSocketsTransportFactory())
        sink = AsyncStreamWriterTsSink(ffmpeg_proc.stdin)
        metrics = await client.run_spike_session(endpoint=endpoint, target=target, sink=sink)
        sys.stderr.write(json.dumps(asdict(metrics), indent=2) + "\n")
    finally:
        if ffmpeg_proc is not None:
            if ffmpeg_proc.stdin is not None and not ffmpeg_proc.stdin.is_closing():
                ffmpeg_proc.stdin.close()
                with suppress(Exception):
                    await asyncio.wait_for(ffmpeg_proc.stdin.wait_closed(), timeout=3.0)
            with suppress(TimeoutError):
                await asyncio.wait_for(ffmpeg_proc.wait(), timeout=5.0)
        mtx_proc.terminate()
        try:
            await asyncio.wait_for(mtx_proc.wait(), timeout=8.0)
        except TimeoutError:
            mtx_proc.kill()
            await asyncio.wait_for(mtx_proc.wait(), timeout=2.0)
        cfg_path.unlink(missing_ok=True)

    segments = sorted((storage_root / "recordings" / "cam_1").glob("*.mp4"))
    summary = [{"path": str(p), "size_bytes": p.stat().st_size} for p in segments]
    sys.stdout.write(json.dumps({"fmp4_segments": summary}, indent=2) + "\n")
    return 0 if summary else 1


def main() -> int:  # pragma: no cover
    args = _parse_args()
    return asyncio.run(_run_bridge(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
