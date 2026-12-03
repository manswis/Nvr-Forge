"""Full-stack in-process integration tests over real loopback WebSockets."""

from __future__ import annotations

import pytest

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import CameraSessionOutcome, SetupRpcMode
from app.domain.interfaces import BinaryStreamTransport
from app.domain.models import RelayEndpoint
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from spike.mux_benchmark import run_benchmark
from tests.conftest import MemoryTsSink
from tests.mocks.mock_kp2p_relay import MockKp2pRelayServer, MockRelayBehavior


class _LocalhostPortTransportFactory(WebSocketsTransportFactory):
    """Redirect resolved relay URL cleanly to ephemeral MockKp2pRelayServer port."""

    def __init__(self, target_port: int) -> None:
        self._target_port = target_port

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        rewritten = url.replace(":19000/", f":{self._target_port}/")
        return await super().connect(rewritten, headers, use_tls=False, timeout_sec=timeout_sec)


def _loopback_endpoint() -> RelayEndpoint:
    return RelayEndpoint(
        ipv4="127.0.0.1",
        tcp_port=19000,
        ssl_port=19001,
        sid=657328313,
        apconv=523936411,
        amconv=523944099,
        adconv=523940255,
        force_tcp=True,
    )


@pytest.mark.integration
async def test_integration_full_live_stream_mux_and_close_over_websocket() -> None:
    """Real WebSockets client connects to mock relay, probes setup fallback, muxes IDR+AAC to TS."""
    behavior = MockRelayBehavior(
        expected_username="admin",
        expected_password="cam_pw_123",
        apconv_slot_busy=True,  # Force Phase 0b apconv -> amconv single-socket fallback path
    )
    async with MockKp2pRelayServer(behavior) as relay:
        client = Kp2pRelayClient(transport_factory=_LocalhostPortTransportFactory(relay.port))
        sink = MemoryTsSink()
        target = SpikeTargetConfig(
            device_id="JAS5D86233744713",
            username="admin",
            password="cam_pw_123",
            stream_profile=1,
            duration_sec=2.0,
            probe_setup=True,
        )

        metrics = await client.run_spike_session(_loopback_endpoint(), target, sink)
        assert metrics.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value
        assert metrics.used_setup_mode == SetupRpcMode.SHARED_MEDIA_AMCONV.value
        assert metrics.capabilities is not None
        assert metrics.video_frames == 1  # Pre-IDR P-frame dropped; fragmented 70KB IDR muxed
        assert metrics.audio_frames == 1
        assert metrics.first_video_codec == "H265"
        assert metrics.bytes_muxed_ts == len(sink.data)
        assert len(sink.data) > 70_000
        assert len(sink.data) % AppConstants.TS_PACKET_BYTES == 0
        assert sink.data[0] == AppConstants.TS_SYNC_BYTE


@pytest.mark.integration
async def test_integration_split_apconv_and_offline_camera_over_websocket() -> None:
    """Proves Stage 1->2 redirect, shared amconv setup success, and -1003 offline exit over real WS."""
    async with MockKp2pRelayServer(MockRelayBehavior(expected_password="pw")) as media_relay:
        disp_behavior = MockRelayBehavior(media_server=("127.0.0.1", media_relay.port))
        async with MockKp2pRelayServer(disp_behavior) as disp_relay:
            client = Kp2pRelayClient(transport_factory=_LocalhostPortTransportFactory(disp_relay.port))
            sink = MemoryTsSink()
            target = SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=0.5, probe_setup=True)
            metrics = await client.run_spike_session(_loopback_endpoint(), target, sink)
            assert metrics.used_setup_mode == SetupRpcMode.SHARED_MEDIA_AMCONV.value
            assert disp_relay.seen_conv_keys == ["523936411"]
            assert media_relay.seen_conv_keys == ["523944099"]

    async with MockKp2pRelayServer(MockRelayBehavior(offline=True)) as offline_relay:
        client2 = Kp2pRelayClient(transport_factory=_LocalhostPortTransportFactory(offline_relay.port))
        sink2 = MemoryTsSink()
        target2 = SpikeTargetConfig("6116915405", "admin", "pw", duration_sec=2.0)
        m2 = await client2.run_spike_session(_loopback_endpoint(), target2, sink2)
        assert m2.outcome == CameraSessionOutcome.CAMERA_OFFLINE.value
        assert sink2.data == b""


@pytest.mark.integration
def test_integration_mux_benchmark_runs_cleanly() -> None:
    """Verify spike/mux_benchmark executes deterministically and outputs aligned metrics."""
    res = run_benchmark(num_seconds=2, fps=15)
    assert res["simulated_video_sec"] == 2.0
    assert res["total_ts_mb"] > 0.0
