"""Phase 0b MPEG-TS Muxer Throughput Benchmark.

Measures CPU time and memory overhead of pure-Python ``MpegTsMuxer`` packetizing
realistic H.265 IDR/P-frame + AAC bursts without requiring external hardware.
"""

from __future__ import annotations

import time

from app.domain.enums import MediaCodec, MediaFrameType
from app.domain.models import MediaFrame
from app.services.kp2p.mpegts_muxer import MpegTsMuxer


def run_benchmark(num_seconds: int = 60, fps: int = 15) -> dict[str, float]:
    """Simulate ``num_seconds`` of H.265 SD + AAC traffic and report throughput."""
    muxer = MpegTsMuxer(video_codec=MediaCodec.H265, include_audio=True)
    idr_payload = b"\x00\x00\x00\x01\x26\x01" + b"\xaa" * 24000
    p_payload = b"\x00\x00\x00\x01\x02\x01" + b"\xbb" * 1800
    aac_payload = b"\xff\xf9\x6c\x40" + b"\xcc" * 256

    total_frames = num_seconds * fps
    total_ts_bytes = 0
    base_ms = 1796262823534
    start = time.perf_counter()

    for idx in range(total_frames):
        pts_ms = base_ms + (idx * 1000 // fps)
        is_idr = idx % (fps * 2) == 0
        v_frame = MediaFrame(
            codec=MediaCodec.H265,
            frame_type=MediaFrameType.VIDEO_IDR if is_idr else MediaFrameType.VIDEO_P,
            channel=0,
            pts_ms=pts_ms,
            frame_len=len(idr_payload if is_idr else p_payload),
            fps_or_rate=fps,
            width_or_bits=800,
            height_or_channels=448,
            payload=idr_payload if is_idr else p_payload,
        )
        total_ts_bytes += len(muxer.mux_frame(v_frame))

        a_frame = MediaFrame(
            codec=MediaCodec.AAC1,
            frame_type=MediaFrameType.AUDIO,
            channel=0,
            pts_ms=pts_ms,
            frame_len=len(aac_payload),
            fps_or_rate=8000,
            width_or_bits=16,
            height_or_channels=1,
            payload=aac_payload,
        )
        total_ts_bytes += len(muxer.mux_frame(a_frame))

    elapsed = time.perf_counter() - start
    return {
        "simulated_video_sec": float(num_seconds),
        "wall_elapsed_sec": round(elapsed, 4),
        "speedup_x_realtime": round(num_seconds / max(elapsed, 1e-6), 2),
        "total_ts_mb": round(total_ts_bytes / (1024 * 1024), 3),
    }


if __name__ == "__main__":  # pragma: no cover
    import json

    print(json.dumps(run_benchmark(), indent=2))
