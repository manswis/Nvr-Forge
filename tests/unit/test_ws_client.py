"""Exhaustive unit tests for Kp2pRelayClient handshake, keepalive, fallback, and errors."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import (
    CameraSessionOutcome,
    MediaCodec,
    MediaFrameType,
    SetupRpcMode,
)
from app.domain.errors import (
    CameraOfflineError,
    MediaServerError,
    ProtocolParseError,
    SlotBusyError,
)
from app.domain.interfaces import BinaryStreamTransport
from app.domain.models import IotPacket, P2pkPacket, RelayEndpoint
from app.services.kp2p.protocol import (
    build_setup_json_payload,
    decode_iot_packet,
    decode_p2pk_packet,
    encode_iot_packet,
    encode_p2pk_packet,
)
from app.services.kp2p.ws_client import InBandRpcChannel, Kp2pRelayClient
from tests.conftest import FakeClock, MemoryTsSink, build_raw_marf_packet
from tests.mocks.mock_kp2p_relay import build_probe_online_payload


class FakeTransport:
    """Deterministic async BinaryStreamTransport driven by a handler callback."""

    def __init__(
        self,
        on_send: Callable[[bytes, FakeTransport], Awaitable[None]],
        clock: FakeClock | None = None,
        idle_step_sec: float | None = None,
        on_idle: Callable[[FakeTransport, FakeClock], Awaitable[None]] | None = None,
    ) -> None:
        self.inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []
        self.closed = False
        self._on_send = on_send
        self._clock = clock
        self._idle_step_sec = idle_step_sec
        self._on_idle = on_idle

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)
        await self._on_send(data, self)

    async def recv_bytes(self, timeout_sec: float) -> bytes | None:
        await asyncio.sleep(0)
        if not self.inbox.empty():
            return self.inbox.get_nowait()
        if self._clock is not None:
            step = (
                min(timeout_sec, self._idle_step_sec)
                if self._idle_step_sec is not None
                else timeout_sec
            )
            self._clock.advance(step)
            if self._on_idle is not None:
                await self._on_idle(self, self._clock)
            if not self.inbox.empty():
                return self.inbox.get_nowait()
            raise TimeoutError
        return await asyncio.wait_for(self.inbox.get(), timeout=timeout_sec)

    async def close(self) -> None:
        self.closed = True


class ScriptedTransportFactory:
    """Connects Stage 1 dispatcher and Stage 2 media FakeTransports deterministically."""

    def __init__(
        self,
        handlers_by_key: dict[str, Callable[[bytes, FakeTransport], Awaitable[None]]],
        fail_connect_keys: set[str] | None = None,
        clock: FakeClock | None = None,
        idle_step_sec: float | None = None,
        on_idle: Callable[[FakeTransport, FakeClock], Awaitable[None]] | None = None,
        dispatcher_handler: Callable[[bytes, FakeTransport], Awaitable[None]] | None = None,
    ) -> None:
        self.handlers_by_key = handlers_by_key
        self.fail_connect_keys = fail_connect_keys or set()
        self.connect_urls: list[str] = []
        self._clock = clock
        self._idle_step_sec = idle_step_sec
        self._on_idle = on_idle
        self._dispatcher_handler = dispatcher_handler

    @staticmethod
    async def _default_dispatcher(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if pkt.cmd == AppConstants.IOT_CMD_PROBE_REQ:
            assert len(raw) == 80
            assert pkt.ecode == AppConstants.IOT_ECODE_CLIENT_INIT
            payload = build_probe_online_payload(pkt.sid, "161.118.183.133", 19999)
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_PROBE_ONLINE, pkt.sid, payload))

    async def connect(
        self,
        url: str,
        headers: dict[str, str],
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        self.connect_urls.append(url)
        client_id = headers["clientid"]
        is_dispatcher = f":{AppConstants.WS_PLAIN_PORT}/" in url or (
            use_tls and "161-118-184-0" in url
        )
        if is_dispatcher and client_id not in self.handlers_by_key:
            return FakeTransport(
                self._dispatcher_handler or self._default_dispatcher,
                clock=self._clock,
                idle_step_sec=self._idle_step_sec,
                on_idle=self._on_idle,
            )
        if client_id in self.fail_connect_keys:
            raise OSError(f"Refused connection for conv={client_id}")
        return FakeTransport(
            self.handlers_by_key[client_id],
            clock=self._clock,
            idle_step_sec=self._idle_step_sec,
            on_idle=self._on_idle,
        )


async def _reply_ok_handshake(pkt: IotPacket, tr: FakeTransport, auth_ok: bool = True) -> bool:
    """Respond cleanly to Stage 2 media handshake commands (no 0x2d on Stage 2); return True if handled."""
    assert pkt.cmd != AppConstants.IOT_CMD_PROBE_REQ, "cmd=0x2d must not be sent on Stage 2 socket"
    if pkt.cmd == AppConstants.IOT_CMD_BIND_SID_REQ:
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_BIND_SID_RSP, pkt.sid, ecode=0))
        return True
    if pkt.cmd == AppConstants.IOT_CMD_HELLO_REQ:
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid, b"25.2"))
        return True
    if pkt.cmd == AppConstants.IOT_CMD_KEEPALIVE_REQ:
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_KEEPALIVE_RSP, pkt.sid, b"\x00" * 16))
        return True
    if pkt.cmd == AppConstants.IOT_CMD_DATA_PRIOR:
        p2pk = decode_p2pk_packet(pkt.payload)
        if p2pk.cmd == AppConstants.P2PK_CMD_AUTH_REQ:
            res = 0 if auth_ok else -2
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_MEDIA_DATA,
                    pkt.sid,
                    encode_p2pk_packet(AppConstants.P2PK_CMD_AUTH_RSP, p2pk.req_id, result=res),
                )
            )
            return True
    return False


@pytest.mark.unit
async def test_client_offline_camera_ecode_minus_1003_returns_immediately(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Offline -1003 on Stage 1 cmd=0x2d stops immediately without opening Stage 2."""

    async def _offline_handler(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if pkt.cmd == AppConstants.IOT_CMD_PROBE_REQ:
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_PROBE_ONLINE,
                    pkt.sid,
                    ecode=AppConstants.IOT_ECODE_CAMERA_OFFLINE,
                )
            )

    factory = ScriptedTransportFactory({}, dispatcher_handler=_offline_handler)
    client = Kp2pRelayClient(transport_factory=factory, clock=FakeClock())
    sink = MemoryTsSink()
    target = SpikeTargetConfig("6116915405", "admin", "pw", duration_sec=60)

    metrics = await client.run_spike_session(sample_endpoint, target, sink)
    assert metrics.outcome == CameraSessionOutcome.CAMERA_OFFLINE.value
    assert metrics.bytes_muxed_ts == 0
    assert sink.data == b""
    assert len(factory.connect_urls) == 1
    assert f"key={sample_endpoint.apconv}" in factory.connect_urls[0]


@pytest.mark.unit
async def test_client_wrong_password_stops_without_retry_storm(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Non-zero AUTH_RSP produces auth_failed after one attempt."""
    auth_attempts = 0

    async def _bad_auth(raw: bytes, tr: FakeTransport) -> None:
        nonlocal auth_attempts
        pkt = decode_iot_packet(raw)
        if pkt.cmd == AppConstants.IOT_CMD_DATA_PRIOR:
            auth_attempts += 1
        await _reply_ok_handshake(pkt, tr, auth_ok=False)

    factory = ScriptedTransportFactory({str(sample_endpoint.amconv): _bad_auth})
    client = Kp2pRelayClient(transport_factory=factory, clock=FakeClock())
    target = SpikeTargetConfig("6233744713", "admin", "wrong", duration_sec=60, probe_setup=False)

    metrics = await client.run_spike_session(sample_endpoint, target, MemoryTsSink())
    assert metrics.outcome == CameraSessionOutcome.AUTH_FAILED.value
    assert auth_attempts == 1


@pytest.mark.unit
async def test_client_slot_busy_minus_40_and_zero_fps_placeholder(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Handles both explicit P2PK -40 refusal and silent 0-fps H.264 placeholder picture."""

    async def _busy_40(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            p2pk = decode_p2pk_packet(pkt.payload)
            if p2pk.cmd == AppConstants.P2PK_CMD_LIVE_REQ:
                rsp = encode_p2pk_packet(
                    AppConstants.P2PK_CMD_LIVE_RSP,
                    p2pk.req_id,
                    result=AppConstants.P2PK_RESULT_SLOT_BUSY,
                )
                await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, pkt.sid, rsp))

    factory = ScriptedTransportFactory({str(sample_endpoint.amconv): _busy_40})
    client = Kp2pRelayClient(transport_factory=factory, clock=FakeClock())
    target = SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=60, probe_setup=False)
    m_40 = await client.run_spike_session(sample_endpoint, target, MemoryTsSink())
    assert m_40.outcome == CameraSessionOutcome.SLOT_BUSY.value

    async def _zero_fps(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            fake = build_raw_marf_packet(
                b"\x00\x00\x00\x01\x65\x11",
                codec=MediaCodec.H264,
                frame_type=MediaFrameType.VIDEO_IDR,
                fps_or_rate=0,
            )
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, pkt.sid, fake))

    factory2 = ScriptedTransportFactory({str(sample_endpoint.amconv): _zero_fps})
    client2 = Kp2pRelayClient(transport_factory=factory2, clock=FakeClock())
    m_0fps = await client2.run_spike_session(sample_endpoint, target, MemoryTsSink())
    assert m_0fps.outcome == CameraSessionOutcome.PLACEHOLDER_BUSY.value


@pytest.mark.unit
async def test_client_apconv_fallback_to_shared_amconv_and_keepalive_mux(
    sample_endpoint: RelayEndpoint,
) -> None:
    """When apconv connection fails, 0x50 Setup RPC seamlessly runs on amconv with keepalives."""
    clock = FakeClock()
    active_sid = sample_endpoint.sid

    async def _emit_keep_alive_p_frame(tr: FakeTransport, clk: FakeClock) -> None:
        p_frame = build_raw_marf_packet(
            b"\x00\x00\x00\x01\x02\x01\x55",
            codec=MediaCodec.H265,
            frame_type=MediaFrameType.VIDEO_P,
            pts_ms=1796262823534 + int((clk.monotonic_sec - 100.0) * 1000),
        )
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, active_sid, p_frame))

    async def _shared_amconv(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        p2pk = decode_p2pk_packet(pkt.payload)
        if p2pk.cmd == AppConstants.P2PK_CMD_SETUP_REQ:
            rsp_body = build_setup_json_payload({"CapabilitySet": {"sdCard": True}})
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_DATA_PRIOR,
                    pkt.sid,
                    encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_RSP, p2pk.req_id, rsp_body),
                )
            )
            return
        if p2pk.cmd == AppConstants.P2PK_CMD_LIVE_REQ:
            idr = build_raw_marf_packet(
                b"\x00\x00\x00\x01\x26\x01\x99",
                codec=MediaCodec.H265,
                frame_type=MediaFrameType.VIDEO_IDR,
                pts_ms=1796262823534,
            )
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, pkt.sid, idr))

    factory = ScriptedTransportFactory(
        handlers_by_key={str(sample_endpoint.amconv): _shared_amconv},
        clock=clock,
        idle_step_sec=4.0,
        on_idle=_emit_keep_alive_p_frame,
    )
    client = Kp2pRelayClient(transport_factory=factory, clock=clock)
    sink = MemoryTsSink()
    target = SpikeTargetConfig("6233744713", "admin", "pw", use_tls=True, duration_sec=25, probe_setup=True)

    metrics = await client.run_spike_session(sample_endpoint, target, sink)
    assert metrics.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value
    assert metrics.used_setup_mode == SetupRpcMode.SHARED_MEDIA_AMCONV.value
    assert metrics.capabilities == {"CapabilitySet": {"sdCard": True}}
    assert metrics.video_frames >= 5
    assert metrics.keepalives_sent == 2
    assert metrics.keepalive_acks == 2
    assert metrics.bytes_muxed_ts % AppConstants.TS_PACKET_BYTES == 0
    assert sink.flushed is True
    assert len(factory.connect_urls) == 2
    assert factory.connect_urls[0].startswith("wss://161-118-184-0.kp2p.dvr163.com:19001")
    assert factory.connect_urls[1].startswith("ws://161.118.183.133:19999")


@pytest.mark.unit
async def test_client_stall_watchdog_triggers_after_8s_video_silence(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Video freeze exceeding STALL_TIMEOUT_SEC terminates cleanly with stream_stalled."""
    clock = FakeClock()

    async def _stall_handler(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            idr = build_raw_marf_packet(
                b"\x00\x00\x00\x01\x26\x01\x88",
                codec=MediaCodec.H265,
                frame_type=MediaFrameType.VIDEO_IDR,
            )
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, pkt.sid, idr))

    factory = ScriptedTransportFactory({str(sample_endpoint.amconv): _stall_handler}, clock=clock)
    client = Kp2pRelayClient(transport_factory=factory, clock=clock)
    target = SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=60, probe_setup=False)

    metrics = await client.run_spike_session(sample_endpoint, target, MemoryTsSink())
    assert metrics.outcome == CameraSessionOutcome.STREAM_STALLED.value
    assert metrics.video_frames == 1
    assert any(u.startswith("ws://161.118.184.0:19000") for u in factory.connect_urls)
    assert any(u.startswith("ws://161.118.183.133:19999") for u in factory.connect_urls)


@pytest.mark.unit
@pytest.mark.parametrize(
    "fault_stage",
    [
        "eof",
        "probe_bad_cmd",
        "bind_reject",
        "hello_bad_cmd",
        "auth_bad_outer_cmd",
        "auth_wrong_p2pk",
    ],
)
async def test_client_handshake_protocol_faults_raise_protocol_error(
    sample_endpoint: RelayEndpoint,
    fault_stage: str,
) -> None:
    """Every malformed handshake step fails explicitly with ProtocolParseError."""

    async def _faulty(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if pkt.cmd == AppConstants.IOT_CMD_PROBE_REQ:
            if fault_stage == "eof":
                await tr.inbox.put(None)
                return
            if fault_stage == "probe_bad_cmd":
                await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid, ecode=-5))
                return
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_PROBE_ONLINE, pkt.sid, ecode=0))
            return
        if pkt.cmd == AppConstants.IOT_CMD_BIND_SID_REQ:
            cmd = AppConstants.IOT_CMD_HELLO_RSP if fault_stage == "bind_reject" else AppConstants.IOT_CMD_BIND_SID_RSP
            await tr.inbox.put(encode_iot_packet(cmd, pkt.sid, ecode=0))
            return
        if pkt.cmd == AppConstants.IOT_CMD_HELLO_REQ:
            cmd = AppConstants.IOT_CMD_PROBE_ONLINE if fault_stage == "hello_bad_cmd" else AppConstants.IOT_CMD_HELLO_RSP
            await tr.inbox.put(encode_iot_packet(cmd, pkt.sid, b"25.2"))
            return
        if pkt.cmd == AppConstants.IOT_CMD_DATA_PRIOR:
            p2pk = decode_p2pk_packet(pkt.payload)
            if fault_stage == "auth_bad_outer_cmd":
                await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid))
                return
            if fault_stage == "auth_wrong_p2pk":
                await tr.inbox.put(
                    encode_iot_packet(
                        AppConstants.IOT_CMD_MEDIA_DATA,
                        pkt.sid,
                        encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_RSP, p2pk.req_id, result=0),
                    )
                )
                return
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_MEDIA_DATA,
                    pkt.sid,
                    encode_p2pk_packet(AppConstants.P2PK_CMD_AUTH_RSP, p2pk.req_id, result=0),
                )
            )
            return

    factory = ScriptedTransportFactory(
        {str(sample_endpoint.amconv): _faulty},
        dispatcher_handler=_faulty,
    )
    client = Kp2pRelayClient(transport_factory=factory, clock=FakeClock())
    target = SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=10, probe_setup=False)

    with pytest.raises(ProtocolParseError):
        await client.run_spike_session(sample_endpoint, target, MemoryTsSink())


@pytest.mark.unit
async def test_client_fallback_to_endpoint_when_probe_has_no_redirect(
    sample_endpoint: RelayEndpoint,
) -> None:
    """When 0x10 lacks a 64B redirect payload, Stage 2 falls back cleanly to endpoint.ipv4:tcp_port."""

    async def _no_redirect_dispatcher(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if pkt.cmd == AppConstants.IOT_CMD_PROBE_REQ:
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_PROBE_ONLINE, pkt.sid, ecode=0))

    async def _stage2_eof(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            await tr.inbox.put(None)

    factory = ScriptedTransportFactory(
        {str(sample_endpoint.amconv): _stage2_eof},
        dispatcher_handler=_no_redirect_dispatcher,
    )
    client = Kp2pRelayClient(transport_factory=factory, clock=FakeClock())
    target = SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=0, probe_setup=False)
    metrics = await client.run_spike_session(sample_endpoint, target, MemoryTsSink())
    assert metrics.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value
    assert factory.connect_urls[1].startswith(f"ws://{sample_endpoint.ipv4}:{sample_endpoint.tcp_port}/")


@pytest.mark.unit
async def test_client_query_capability_set_edge_branches(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Covers -1003 offline, skipped non-media cmd, -40 busy, -70 unsupported, and 10-read timeout."""
    target = SpikeTargetConfig("6233744713", "admin", "pw")

    async def _send_offline(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_PROBE_ONLINE, pkt.sid, ecode=-1003))

    tr_off = FakeTransport(_send_offline)
    with pytest.raises(CameraOfflineError):
        await Kp2pRelayClient(ScriptedTransportFactory({})).query_capability_set(tr_off, 1, target)

    async def _send_busy(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        p2pk = decode_p2pk_packet(pkt.payload)
        await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid))
        await tr.inbox.put(
            encode_iot_packet(
                AppConstants.IOT_CMD_DATA_PRIOR,
                pkt.sid,
                encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_RSP, p2pk.req_id, result=0),
            )
        )
        await tr.inbox.put(
            encode_iot_packet(
                AppConstants.IOT_CMD_DATA_PRIOR,
                pkt.sid,
                encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_RSP, p2pk.req_id, result=-40),
            )
        )

    tr_busy = FakeTransport(_send_busy)
    with pytest.raises(SlotBusyError):
        await Kp2pRelayClient(ScriptedTransportFactory({})).query_capability_set(tr_busy, 1, target)

    async def _send_unsupported(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        p2pk = decode_p2pk_packet(pkt.payload)
        await tr.inbox.put(
            encode_iot_packet(
                AppConstants.IOT_CMD_DATA_PRIOR,
                pkt.sid,
                encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_RSP, p2pk.req_id, result=-70),
            )
        )

    res = await Kp2pRelayClient(ScriptedTransportFactory({})).query_capability_set(
        FakeTransport(_send_unsupported), 1, target
    )
    assert res == {"_p2pk_result": -70}

    async def _send_unrelated_forever(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        for _ in range(AppConstants.P2PK_MAX_SETUP_READ_ATTEMPTS):
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_KEEPALIVE_RSP, pkt.sid))

    with pytest.raises(ProtocolParseError):
        await Kp2pRelayClient(ScriptedTransportFactory({})).query_capability_set(
            FakeTransport(_send_unrelated_forever), 1, target
        )


@pytest.mark.unit
async def test_client_stream_loop_eof_timeout_and_midstream_offline(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Covers clean EOF break, socket silence timeout break, benign LIVE_RSP, and mid-stream offline."""

    async def _eof_and_benign_packets(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            p2pk = decode_p2pk_packet(pkt.payload)
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid))
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_MEDIA_DATA,
                    pkt.sid,
                    encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_RSP, p2pk.req_id, result=0),
                )
            )
            await tr.inbox.put(None)

    m_eof = await Kp2pRelayClient(
        ScriptedTransportFactory({str(sample_endpoint.amconv): _eof_and_benign_packets}),
        clock=FakeClock(),
    ).run_spike_session(
        sample_endpoint,
        SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=0, probe_setup=False),
        MemoryTsSink(),
    )
    assert m_eof.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value

    shared_clock = FakeClock()
    live_opened = False

    async def _silence_timeout(raw: bytes, tr: FakeTransport) -> None:
        nonlocal live_opened
        pkt = decode_iot_packet(raw)
        if live_opened:
            return  # Dead silent relay after live stream starts -> hits SOCKET_FRAME_TIMEOUT_SEC
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            live_opened = True

    m_silent = await Kp2pRelayClient(
        ScriptedTransportFactory({str(sample_endpoint.amconv): _silence_timeout}, clock=shared_clock),
        clock=shared_clock,
    ).run_spike_session(
        sample_endpoint,
        SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=0, probe_setup=False),
        MemoryTsSink(),
    )
    assert m_silent.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value

    async def _mid_offline(raw: bytes, tr: FakeTransport) -> None:
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            await tr.inbox.put(
                encode_iot_packet(
                    AppConstants.IOT_CMD_PROBE_ONLINE,
                    pkt.sid,
                    ecode=AppConstants.IOT_ECODE_CAMERA_OFFLINE,
                )
            )

    m_off = await Kp2pRelayClient(
        ScriptedTransportFactory({str(sample_endpoint.amconv): _mid_offline}),
        clock=FakeClock(),
    ).run_spike_session(
        sample_endpoint,
        SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=10, probe_setup=False),
        MemoryTsSink(),
    )
    assert m_off.outcome == CameraSessionOutcome.CAMERA_OFFLINE.value


@pytest.mark.unit
async def test_inband_rpc_channel_and_live_stream_injection_all_branches(
    sample_endpoint: RelayEndpoint,
) -> None:
    """Covers in-band P2PK 0x50/0x51 injection on active amconv plus every channel edge case."""
    ch = InBandRpcChannel()

    # 1. Timeout removes both queued and registered-pending futures cleanly
    with pytest.raises(MediaServerError, match="Timed out"):
        await ch.execute({"IPCam": {}}, timeout_sec=0.01)
    assert ch.drain_outgoing() == []

    async def _timeout_after_pending() -> None:
        task = asyncio.create_task(ch.execute({"IPCam": {}}, timeout_sec=0.02))
        await asyncio.sleep(0)
        batch = ch.drain_outgoing()
        assert len(batch) == 1
        ch.register_pending(77, batch[0][1])
        with pytest.raises(MediaServerError, match="Timed out"):
            await task
        assert 77 not in ch._pending

    await _timeout_after_pending()

    # 2. Resolve reply edge cases: unmatched, fallback req_id, -40 busy, -70 code, corrupt JSON
    loop = asyncio.get_running_loop()
    assert ch.resolve_reply(P2pkPacket(1, 99, AppConstants.P2PK_CMD_SETUP_RSP, 0, b"")) is False

    done_fut: asyncio.Future[dict[str, object]] = loop.create_future()
    done_fut.set_result({"ok": True})
    ch.register_pending(10, done_fut)  # ignored because already done
    assert ch.resolve_reply(P2pkPacket(1, 10, AppConstants.P2PK_CMD_SETUP_RSP, 0, b"")) is False

    f_busy: asyncio.Future[dict[str, object]] = loop.create_future()
    ch.register_pending(11, f_busy)
    busy_pkt = P2pkPacket(
        1,
        999,
        AppConstants.P2PK_CMD_SETUP_RSP,
        AppConstants.P2PK_RESULT_SLOT_BUSY,
        b"",
    )
    assert ch.resolve_reply(busy_pkt) is True
    with pytest.raises(SlotBusyError):
        f_busy.result()

    f_unsup: asyncio.Future[dict[str, object]] = loop.create_future()
    ch.register_pending(12, f_unsup)
    assert (
        ch.resolve_reply(
            P2pkPacket(
                1,
                12,
                AppConstants.P2PK_CMD_SETUP_RSP,
                AppConstants.P2PK_RESULT_UNSUPPORTED_NODE,
                b"",
            )
        )
        is True
    )
    assert f_unsup.result() == {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}

    f_bad: asyncio.Future[dict[str, object]] = loop.create_future()
    ch.register_pending(13, f_bad)
    assert ch.resolve_reply(P2pkPacket(1, 13, AppConstants.P2PK_CMD_SETUP_RSP, 0, b"\x00")) is True
    with pytest.raises(ProtocolParseError):
        f_bad.result()

    # 3. close_with_error fails queued & pending futures and rejects future executes
    f_queued: asyncio.Future[dict[str, object]] = loop.create_future()
    f_inflight: asyncio.Future[dict[str, object]] = loop.create_future()
    f_already_done: asyncio.Future[dict[str, object]] = loop.create_future()
    f_already_done.set_result({})
    ch._outgoing.append(({}, f_queued))
    ch._outgoing.append(({}, f_already_done))
    ch._pending[20] = f_inflight
    ch._pending[21] = f_already_done
    ch.close_with_error(MediaServerError("closed"))
    with pytest.raises(MediaServerError):
        f_queued.result()
    with pytest.raises(MediaServerError):
        f_inflight.result()
    with pytest.raises(MediaServerError, match="closed"):
        await ch.execute({"IPCam": {}})

    # 4. End-to-end active stream in-band LightManCtrl RPC interleaved with media
    live_ch = InBandRpcChannel()
    cancelled_fut: asyncio.Future[dict[str, object]] = loop.create_future()
    cancelled_fut.cancel()
    live_ch._outgoing.append(({"ignored": True}, cancelled_fut))
    seen_setup_json: list[bytes] = []
    rpc_task: asyncio.Task[dict[str, object]] | None = None

    async def _stream_with_inband_rpc(raw: bytes, tr: FakeTransport) -> None:
        nonlocal rpc_task
        pkt = decode_iot_packet(raw)
        if await _reply_ok_handshake(pkt, tr):
            return
        if pkt.cmd == AppConstants.IOT_CMD_MEDIA_DATA:
            if rpc_task is not None:
                return
            # Queue an in-band light toggle right after live open
            rpc_task = asyncio.create_task(
                live_ch.execute(
                    {
                        "IPCam": {"V2": {"R/LightManCtrl": {"Operate": "ON", "DurSec": 600}}},
                        "Version": "2.1.0",
                        "Method": "set",
                    }
                )
            )
            marf = build_raw_marf_packet(
                b"\x00\x00\x00\x01\x26",
                codec=MediaCodec.H265,
                frame_type=MediaFrameType.VIDEO_IDR,
                pts_ms=0,
            )
            await tr.inbox.put(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, pkt.sid, marf))
            return
        if pkt.cmd == AppConstants.IOT_CMD_DATA_PRIOR:
            p2pk = decode_p2pk_packet(pkt.payload)
            if p2pk.cmd == AppConstants.P2PK_CMD_SETUP_REQ:
                seen_setup_json.append(p2pk.payload)
                reply_bytes = build_setup_json_payload({"option": "success"})
                await tr.inbox.put(
                    encode_iot_packet(
                        AppConstants.IOT_CMD_DATA_PRIOR,
                        pkt.sid,
                        encode_p2pk_packet(
                            AppConstants.P2PK_CMD_SETUP_RSP, p2pk.req_id, reply_bytes, result=0
                        ),
                    )
                )
                await tr.inbox.put(None)

    client_for_rpc = Kp2pRelayClient(
        ScriptedTransportFactory({str(sample_endpoint.amconv): _stream_with_inband_rpc}),
        clock=FakeClock(),
    )
    # Also cover benign non-LIVE / rpc_channel=None SETUP_RSP branch in _handle_control_reply
    client_for_rpc._handle_control_reply(
        P2pkPacket(1, 1, AppConstants.P2PK_CMD_SETUP_RSP, 0, b""),
        rpc_channel=None,
    )
    metrics = await client_for_rpc.run_spike_session(
        sample_endpoint,
        SpikeTargetConfig("6233744713", "admin", "pw", duration_sec=0, probe_setup=False),
        MemoryTsSink(),
        rpc_channel=live_ch,
    )
    assert metrics.outcome == CameraSessionOutcome.STREAMING_COMPLETED.value
    assert rpc_task is not None
    assert await rpc_task == {"option": "success"}
    assert seen_setup_json and rb"R\/LightManCtrl" in seen_setup_json[0]
