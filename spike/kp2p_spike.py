"""Phase 0b Live Walking-Skeleton Spike CLI for real camera relay & mux verification.

Usage:
    NVR_PASS=<device_pw> python -m spike.kp2p_spike \\
        --device-id JAS5D86233744713 --stream 1 --duration 600 \\
        --out spike/output/cam1_test.ts
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from app.config import AppConstants, SpikeTargetConfig
from app.domain.interfaces import BinaryStreamTransport
from app.domain.models import RelayEndpoint
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory


class FileTsSink:
    """Writes muxed 188-byte MPEG-TS chunks cleanly to a binary file or stdout."""

    def __init__(self, output_path: Path | None) -> None:
        self._fp = output_path.open("wb") if output_path is not None else sys.stdout.buffer

    def write(self, chunk: bytes) -> None:
        self._fp.write(chunk)

    def flush(self) -> None:
        self._fp.flush()

    def close(self) -> None:
        if self._fp is not sys.stdout.buffer:
            self._fp.close()


class _PortOverrideFactory(WebSocketsTransportFactory):
    """Test helper allowing Phase 0b CLI to test alternate relay ports."""

    def __init__(self, port_override: int | None = None) -> None:
        self._port_override = port_override

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        target_url = url
        if self._port_override is not None:
            parsed = urlparse(url)
            if parsed.hostname is not None and parsed.port is not None:
                target_url = url.replace(
                    f"{parsed.hostname}:{parsed.port}",
                    f"{parsed.hostname}:{self._port_override}",
                    1,
                )
        sys.stderr.write(f"[spike] connecting -> {target_url} (tls={use_tls})\n")
        return await super().connect(target_url, headers, use_tls, timeout_sec)


def _probe_tcp_ports(endpoint: RelayEndpoint, ports: list[int], timeout_sec: float = 3.0) -> None:
    """Check raw TCP reachability for relay IPv4 and dashed SNI hostname."""
    results: dict[str, str] = {}
    for port in ports:
        label = f"{endpoint.ipv4}:{port}"
        try:
            with socket.create_connection((endpoint.ipv4, port), timeout=timeout_sec):
                results[label] = "OPEN"
        except OSError as exc:
            results[label] = f"FAIL ({type(exc).__name__}: {exc})"
    sys.stderr.write(f"[spike] TCP probe: {json.dumps(results)}\n")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="NVR-Forge Phase 0b KP2P live spike")
    parser.add_argument("--device-id", required=True, help="10-digit ID or full EseeID")
    parser.add_argument("--user", default="admin", help="Camera username (default: admin)")
    parser.add_argument("--password", default=None, help="Camera password (prefer NVR_PASS env)")
    parser.add_argument("--channel", type=int, default=0, help="0-based camera channel")
    parser.add_argument("--stream", type=int, default=1, choices=[0, 1], help="0=HD, 1=SD")
    parser.add_argument("--duration", type=float, default=600.0, help="Run seconds (0=forever)")
    parser.add_argument("--tls", action="store_true", help="Test wss:// sslport 19001 with SNI")
    parser.add_argument("--ws-port", type=int, default=None, help="Override WebSocket target port")
    parser.add_argument("--probe-only", action="store_true", help="Resolve clientV2 + TCP ports only")
    parser.add_argument("--skip-setup", action="store_true", help="Skip 0x50 CapabilitySet probe")
    parser.add_argument("--out", default="-", help="Output .ts file path or '-' for stdout")
    return parser.parse_args()


async def _run_async(args: argparse.Namespace) -> int:
    password = args.password if args.password is not None else os.environ.get("NVR_PASS", "")
    target = SpikeTargetConfig(
        device_id=args.device_id,
        username=args.user,
        password=password,
        channel=args.channel,
        stream_profile=args.stream,
        use_tls=args.tls,
        duration_sec=args.duration,
        probe_setup=not args.skip_setup,
    )

    locator = NgwRelayLocator()
    endpoint = await locator.locate(target.device_id)
    sys.stderr.write(
        "[spike] clientV2 -> "
        + json.dumps(
            {
                "ipv4": endpoint.ipv4,
                "relay_hostname": endpoint.relay_hostname,
                "tcp_port": endpoint.tcp_port,
                "ssl_port": endpoint.ssl_port,
                "sid": endpoint.sid,
                "force_tcp": endpoint.force_tcp,
            }
        )
        + "\n"
    )
    candidate_ports = list(dict.fromkeys([AppConstants.WS_PLAIN_PORT, endpoint.tcp_port, endpoint.ssl_port]))
    _probe_tcp_ports(endpoint, candidate_ports)
    if args.probe_only:
        return 0

    out_path = None if args.out == "-" else Path(args.out)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)

    sink = FileTsSink(out_path)
    try:
        factory = _PortOverrideFactory(port_override=args.ws_port)
        client = Kp2pRelayClient(transport_factory=factory)
        metrics = await client.run_spike_session(endpoint=endpoint, target=target, sink=sink)
        sys.stderr.write(json.dumps(asdict(metrics), indent=2) + "\n")
        return 0 if metrics.outcome == "streaming_completed" else 1
    finally:
        sink.close()


def main() -> int:  # pragma: no cover
    """CLI entrypoint for Phase 0b spike."""
    args = _parse_args()
    if args.duration < 0 or AppConstants.MAX_FRAME_BYTES <= 0:
        return 2
    return asyncio.run(_run_async(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
