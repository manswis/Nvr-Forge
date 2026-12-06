"""Asynchronous KP2P WebSocket relay session client for Phase 0b and Phase 1.

Architectural Layer: Application Service (depends strictly on Domain Protocols).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import (
    CameraSessionOutcome,
    SetupRpcMode,
    StreamAction,
    StreamProfile,
)
from app.domain.errors import (
    CameraOfflineError,
    MediaServerError,
    ProtocolParseError,
    RelayAuthError,
    SlotBusyError,
)
from app.domain.interfaces import (
    BinaryStreamTransport,
    BinaryTransportFactory,
    BlockCipher,
    Clock,
    TsPacketSink,
)
from app.domain.models import (
    IotPacket,
    MediaFrame,
    MediaRelayTarget,
    P2pkPacket,
    RelayEndpoint,
    SpikeMetrics,
)
from app.services.kp2p.crypto import Kp2pAesEcbCipher
from app.services.kp2p.mpegts_muxer import MpegTsMuxer
from app.services.kp2p.ngw_locator import SystemClock
from app.services.kp2p.protocol import (
    MarfReassembler,
    build_auth_payload,
    build_bind_sid_payload,
    build_hello_payload,
    build_keepalive_id_payload,
    build_live_stream_payload,
    build_probe_packet,
    build_setup_json_payload,
    build_target_ws_headers,
    build_target_ws_url,
    build_ws_headers,
    build_ws_relay_url,
    decode_iot_packet,
    decode_setup_json_payload,
    encode_iot_packet,
    encode_p2pk_packet,
    normalize_device_id,
    parse_probe_response,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _StreamCounters:
    """Mutable session telemetry counters isolated to a single stream loop."""

    video: int = 0
    audio: int = 0
    rx_bytes: int = 0
    ts_bytes: int = 0
    ka_sent: int = 0
    ka_acks: int = 0
    first_codec: str | None = None
    first_res: str | None = None
    first_fps: int | None = None
    started_video: bool = False


class InBandRpcChannel:
    """Asyncio channel injecting P2PK 0x50 setup RPCs onto an active ``amconv`` stream."""

    def __init__(self) -> None:
        self._outgoing: list[tuple[dict[str, object], asyncio.Future[dict[str, object]]]] = []
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._closed_error: Exception | None = None

    async def execute(
        self,
        request_body: dict[str, object],
        timeout_sec: float = AppConstants.INBAND_RPC_TIMEOUT_SEC,
    ) -> dict[str, object]:
        """Queue one P2PK 0x50 setup RPC on the active stream and await its 0x51 reply."""
        if self._closed_error is not None:
            raise self._closed_error
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, object]] = loop.create_future()
        self._outgoing.append((request_body, fut))
        try:
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        except TimeoutError as exc:
            raise MediaServerError("Timed out waiting for in-band camera setup RPC reply") from exc
        finally:
            self._remove_future(fut)

    def _remove_future(self, fut: asyncio.Future[dict[str, object]]) -> None:
        self._outgoing = [(body, item) for body, item in self._outgoing if item is not fut]
        for req_id in [k for k, v in self._pending.items() if v is fut]:
            del self._pending[req_id]

    def drain_outgoing(
        self,
    ) -> list[tuple[dict[str, object], asyncio.Future[dict[str, object]]]]:
        """Pop all queued outgoing setup RPC requests ready for wire transmission."""
        batch = self._outgoing
        self._outgoing = []
        return batch

    def register_pending(self, req_id: int, fut: asyncio.Future[dict[str, object]]) -> None:
        """Track an in-flight setup RPC future by its wire P2PK ``req_id``."""
        if not fut.done():
            self._pending[req_id] = fut

    def resolve_reply(self, p2pk: P2pkPacket) -> bool:
        """Resolve matching in-flight future from an incoming ``P2PK 0x51`` reply packet."""
        fut = self._pending.pop(p2pk.req_id, None)
        if fut is None and self._pending:
            oldest_key = next(iter(self._pending))
            fut = self._pending.pop(oldest_key)
        if fut is None or fut.done():
            return False
        if p2pk.result == AppConstants.P2PK_RESULT_SLOT_BUSY:
            fut.set_exception(SlotBusyError("In-band setup RPC rejected with -40"))
            return True
        if p2pk.result != AppConstants.P2PK_RESULT_OK:
            fut.set_result({"_p2pk_result": p2pk.result})
            return True
        try:
            decoded = decode_setup_json_payload(p2pk.payload)
        except ProtocolParseError as exc:
            fut.set_exception(exc)
            return True
        fut.set_result(decoded)
        return True

    def close_with_error(self, exc: Exception) -> None:
        """Fail all queued and in-flight RPC futures when the active stream terminates."""
        self._closed_error = exc
        for _body, fut in self.drain_outgoing():
            if not fut.done():
                fut.set_exception(exc)
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()


class Kp2pRelayClient:
    """Drives KP2P relay handshake, keepalive, IPCam setup probe, and MPEG-TS streaming."""

    def __init__(
        self,
        transport_factory: BinaryTransportFactory,
        cipher: BlockCipher | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._transport_factory = transport_factory
        self._cipher = cipher or Kp2pAesEcbCipher()
        self._clock = clock or SystemClock()
        self._seq: int = 0
        self._req_id: int = 0

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _next_req_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _send_iot(
        self,
        transport: BinaryStreamTransport,
        cmd: int,
        sid: int,
        payload: bytes = b"",
        ecode: int = AppConstants.IOT_ECODE_OK,
    ) -> None:
        """Pack and transmit an outer 0xABBCCDDE packet."""
        packet = encode_iot_packet(
            cmd=cmd,
            sid=sid,
            payload=payload,
            seq=self._next_seq(),
            ecode=ecode,
        )
        await transport.send_bytes(packet)

    async def _recv_iot(
        self,
        transport: BinaryStreamTransport,
        timeout_sec: float = AppConstants.SOCKET_FRAME_TIMEOUT_SEC,
    ) -> IotPacket:
        """Receive and decode the next outer 0xABBCCDDE packet."""
        raw = await transport.recv_bytes(timeout_sec)
        if raw is None:
            raise ProtocolParseError("Relay closed WebSocket unexpectedly")
        return decode_iot_packet(raw)

    async def _probe_dispatcher(
        self,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
        dev_id: str,
    ) -> MediaRelayTarget:
        """Query Stage 1 Dispatcher (apconv, cmd=0x2d) for offline status or Stage 2 media host."""
        disp_url = build_ws_relay_url(endpoint, endpoint.apconv, use_tls=target.use_tls)
        disp_headers = build_ws_headers(endpoint, endpoint.apconv)
        disp_transport = await self._transport_factory.connect(
            disp_url,
            disp_headers,
            use_tls=target.use_tls,
            timeout_sec=AppConstants.HANDSHAKE_TIMEOUT_SEC,
        )
        try:
            probe_pkt = build_probe_packet(
                sid=endpoint.sid,
                conv_key=endpoint.apconv,
                device_id=dev_id,
                seq=self._next_seq(),
            )
            await disp_transport.send_bytes(probe_pkt)
            reply = await self._recv_iot(disp_transport, AppConstants.HANDSHAKE_TIMEOUT_SEC)
            media_target = parse_probe_response(reply)
            if media_target is not None:
                return media_target
            return MediaRelayTarget(ipv4=endpoint.ipv4, port=endpoint.tcp_port)
        finally:
            with suppress(Exception):
                await disp_transport.close()

    async def _perform_handshake(
        self,
        transport: BinaryStreamTransport,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
    ) -> None:
        """Execute Stage 2 media handshake: bind sid -> hello -> AES auth -> ID register."""
        dev_id = normalize_device_id(target.device_id)
        await self._bind_session(transport, endpoint.sid)
        await self._exchange_hello(transport, endpoint.sid)
        await self._authenticate(transport, endpoint.sid, target.username, target.password)
        await self._send_keepalive_id(transport, endpoint.sid, dev_id)

    async def _bind_session(self, transport: BinaryStreamTransport, sid: int) -> None:
        """Bind session UID via cmd=0x24 (ecode=-1, empty payload) -> 0x25."""
        await self._send_iot(
            transport,
            AppConstants.IOT_CMD_BIND_SID_REQ,
            sid,
            build_bind_sid_payload(sid),
            ecode=AppConstants.IOT_ECODE_CLIENT_INIT,
        )
        pkt = await self._recv_iot(transport, AppConstants.HANDSHAKE_TIMEOUT_SEC)
        if pkt.ecode != AppConstants.IOT_ECODE_OK or pkt.cmd != AppConstants.IOT_CMD_BIND_SID_RSP:
            raise ProtocolParseError(f"Session bind rejected: cmd=0x{pkt.cmd:02x} ecode={pkt.ecode}")

    async def _exchange_hello(self, transport: BinaryStreamTransport, sid: int) -> None:
        """Exchange 8-byte version banner via cmd=0x14 -> 0x15."""
        await self._send_iot(
            transport,
            AppConstants.IOT_CMD_HELLO_REQ,
            sid,
            build_hello_payload(sid),
        )
        pkt = await self._recv_iot(transport, AppConstants.HANDSHAKE_TIMEOUT_SEC)
        if pkt.cmd != AppConstants.IOT_CMD_HELLO_RSP:
            raise ProtocolParseError(f"Expected hello rsp 0x15, got 0x{pkt.cmd:02x}")

    async def _authenticate(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        username: str,
        password: str,
    ) -> None:
        """Send AES-128-ECB login (P2PK 0x0a) and fail fast on non-zero result."""
        auth_bytes = build_auth_payload(username, password, self._cipher)
        p2pk = encode_p2pk_packet(AppConstants.P2PK_CMD_AUTH_REQ, self._next_req_id(), auth_bytes)
        await self._send_iot(transport, AppConstants.IOT_CMD_DATA_PRIOR, sid, p2pk)

        reasm = MarfReassembler()
        pkt = await self._recv_iot(transport, AppConstants.HANDSHAKE_TIMEOUT_SEC)
        if pkt.cmd not in (AppConstants.IOT_CMD_DATA_PRIOR, AppConstants.IOT_CMD_MEDIA_DATA):
            raise ProtocolParseError(f"Unexpected cmd during auth: 0x{pkt.cmd:02x}")
        parsed_p2pk, _frame = reasm.feed(pkt.payload)
        if parsed_p2pk is None or parsed_p2pk.cmd != AppConstants.P2PK_CMD_AUTH_RSP:
            raise ProtocolParseError("Missing P2PK 0x0b auth response")
        if parsed_p2pk.result != AppConstants.P2PK_RESULT_OK:
            raise RelayAuthError(parsed_p2pk.result)

    async def _send_keepalive_id(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        dev_id: str,
    ) -> None:
        """Send 96-byte device ID registration (0x11); relay acks asynchronously during stream."""
        await self._send_iot(
            transport,
            AppConstants.IOT_CMD_KEEPALIVE_REQ,
            sid,
            build_keepalive_id_payload(dev_id),
        )

    async def execute_setup_rpc(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        req_body: dict[str, object],
    ) -> dict[str, object]:
        """Send one IPCam 2.1.0 P2PK 0x50 setup RPC and decode its matching 0x51 reply."""
        setup_bytes = build_setup_json_payload(req_body)
        p2pk = encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_REQ, self._next_req_id(), setup_bytes)
        await self._send_iot(transport, AppConstants.IOT_CMD_DATA_PRIOR, sid, p2pk)

        reasm = MarfReassembler()
        for _ in range(AppConstants.P2PK_MAX_SETUP_READ_ATTEMPTS):
            pkt = await self._recv_iot(transport, AppConstants.HANDSHAKE_TIMEOUT_SEC)
            if pkt.ecode == AppConstants.IOT_ECODE_CAMERA_OFFLINE:
                raise CameraOfflineError(pkt.ecode)
            if pkt.cmd not in (AppConstants.IOT_CMD_MEDIA_DATA, AppConstants.IOT_CMD_DATA_PRIOR):
                continue
            parsed, _ = reasm.feed(pkt.payload)
            if parsed is not None and parsed.cmd == AppConstants.P2PK_CMD_SETUP_RSP:
                if parsed.result == AppConstants.P2PK_RESULT_SLOT_BUSY:
                    raise SlotBusyError("Control setup RPC rejected with -40")
                if parsed.result != AppConstants.P2PK_RESULT_OK:
                    return {"_p2pk_result": parsed.result}
                return decode_setup_json_payload(parsed.payload)
        raise ProtocolParseError("Timed out waiting for P2PK 0x51 setup response")

    async def query_capability_set(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        target: SpikeTargetConfig,
    ) -> dict[str, object]:
        """Issue IPCam 2.1.0 CapabilitySet & DeviceInfo query via P2PK 0x50 on amconv."""
        req_body: dict[str, object] = {
            "IPCam": {"DeviceInfo": {}},
            "CapabilitySet": {},
            "Version": AppConstants.P2PK_SETUP_VERSION,
            "Method": "get",
            "Authorization": {
                "Verify": "",
                "username": target.username,
                "password": target.password,
            },
        }
        return await self.execute_setup_rpc(transport, sid, req_body)

    async def _connect_media_target(
        self,
        endpoint: RelayEndpoint,
        media_target: MediaRelayTarget,
        use_tls: bool,
        timeout_sec: float,
    ) -> BinaryStreamTransport:
        """Open Stage 2 WebSocket to media host, keeping TLS scoped to non-redirected SSL ports."""
        media_use_tls = use_tls and media_target.port == endpoint.tcp_port
        url = build_target_ws_url(
            ipv4=media_target.ipv4,
            plain_port=media_target.port,
            ssl_port=endpoint.ssl_port,
            relay_hostname=media_target.relay_hostname,
            conv_key=endpoint.amconv,
            use_tls=media_use_tls,
        )
        headers = build_target_ws_headers(
            ipv4=media_target.ipv4,
            relay_hostname=media_target.relay_hostname,
            conv_key=endpoint.amconv,
        )
        return await self._transport_factory.connect(
            url,
            headers,
            use_tls=media_use_tls,
            timeout_sec=timeout_sec,
        )

    async def _probe_setup(
        self,
        media_transport: BinaryStreamTransport,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
    ) -> tuple[SetupRpcMode | None, dict[str, object] | None]:
        """Run IPCam 0x50 setup RPC directly on the shared amconv Stage 2 socket."""
        if not target.probe_setup:
            return None, None
        caps = await self.query_capability_set(media_transport, endpoint.sid, target)
        return SetupRpcMode.SHARED_MEDIA_AMCONV, caps

    async def run_spike_session(
        self,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
        sink: TsPacketSink,
        rpc_channel: InBandRpcChannel | None = None,
    ) -> SpikeMetrics:
        """Probe Stage 1 dispatcher, connect Stage 2 media relay, and mux frames to ``sink``."""
        started = self._clock.monotonic()
        dev_id = normalize_device_id(target.device_id)
        try:
            media_target = await self._probe_dispatcher(endpoint, target, dev_id)
        except CameraOfflineError as exc:
            return SpikeMetrics(
                outcome=CameraSessionOutcome.CAMERA_OFFLINE.value,
                video_frames=0,
                audio_frames=0,
                bytes_received=0,
                bytes_muxed_ts=0,
                keepalives_sent=0,
                keepalive_acks=0,
                elapsed_sec=self._clock.monotonic() - started,
                error_detail=str(exc),
            )

        transport = await self._connect_media_target(
            endpoint=endpoint,
            media_target=media_target,
            use_tls=target.use_tls,
            timeout_sec=AppConstants.HANDSHAKE_TIMEOUT_SEC,
        )
        try:
            return await self._drive_session(
                transport, endpoint, target, dev_id, sink, started, rpc_channel=rpc_channel
            )
        except CameraOfflineError as exc:
            return SpikeMetrics(
                outcome=CameraSessionOutcome.CAMERA_OFFLINE.value,
                video_frames=0,
                audio_frames=0,
                bytes_received=0,
                bytes_muxed_ts=0,
                keepalives_sent=0,
                keepalive_acks=0,
                elapsed_sec=self._clock.monotonic() - started,
                error_detail=str(exc),
            )
        except RelayAuthError as exc:
            return SpikeMetrics(
                outcome=CameraSessionOutcome.AUTH_FAILED.value,
                video_frames=0,
                audio_frames=0,
                bytes_received=0,
                bytes_muxed_ts=0,
                keepalives_sent=0,
                keepalive_acks=0,
                elapsed_sec=self._clock.monotonic() - started,
                error_detail=str(exc),
            )
        except SlotBusyError as exc:
            outcome = (
                CameraSessionOutcome.PLACEHOLDER_BUSY.value
                if "placeholder" in str(exc).lower()
                else CameraSessionOutcome.SLOT_BUSY.value
            )
            return SpikeMetrics(
                outcome=outcome,
                video_frames=0,
                audio_frames=0,
                bytes_received=0,
                bytes_muxed_ts=0,
                keepalives_sent=0,
                keepalive_acks=0,
                elapsed_sec=self._clock.monotonic() - started,
                error_detail=str(exc),
            )
        finally:
            with suppress(Exception):
                await transport.close()

    async def _drive_session(
        self,
        transport: BinaryStreamTransport,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
        dev_id: str,
        sink: TsPacketSink,
        started: float,
        rpc_channel: InBandRpcChannel | None = None,
    ) -> SpikeMetrics:
        """Perform handshake, open live stream, sustain keepalives, and mux frames."""
        try:
            await self._perform_handshake(transport, endpoint, target)
            setup_mode, caps = await self._probe_setup(transport, endpoint, target)

            open_payload = build_live_stream_payload(
                target.channel,
                StreamProfile(target.stream_profile),
                StreamAction.OPEN,
            )
            await self._send_iot(
                transport,
                AppConstants.IOT_CMD_MEDIA_DATA,
                endpoint.sid,
                encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_REQ, self._next_req_id(), open_payload),
            )

            metrics = await self._stream_loop(
                transport=transport,
                endpoint=endpoint,
                target=target,
                dev_id=dev_id,
                sink=sink,
                started=started,
                setup_mode=setup_mode,
                caps=caps,
                rpc_channel=rpc_channel,
            )
            await self._send_close_best_effort(transport, endpoint.sid, target)
            sink.flush()
            return metrics
        finally:
            if rpc_channel is not None:
                rpc_channel.close_with_error(
                    MediaServerError("Active camera stream closed during setup RPC")
                )

    async def _send_close_best_effort(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        target: SpikeTargetConfig,
    ) -> None:
        """Politely send P2PK 0x1e CLOSE so the relay releases the stream slot quickly."""
        close_payload = build_live_stream_payload(
            target.channel,
            StreamProfile(target.stream_profile),
            StreamAction.CLOSE,
        )
        with suppress(Exception):
            await self._send_iot(
                transport,
                AppConstants.IOT_CMD_MEDIA_DATA,
                sid,
                encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_REQ, self._next_req_id(), close_payload),
            )

    def _compute_recv_slice(
        self,
        now: float,
        next_ka: float,
        end_at: float,
        has_rpc_channel: bool = False,
    ) -> float:
        """Bound socket recv timeout to trigger keepalive, RPC polling, and duration deadlines."""
        limits = [AppConstants.SOCKET_FRAME_TIMEOUT_SEC, max(0.01, next_ka - now)]
        if end_at != float("inf"):
            limits.append(max(0.01, end_at - now))
        if has_rpc_channel:
            limits.append(AppConstants.INBAND_RPC_POLL_SLICE_SEC)
        return min(limits)

    async def _flush_inband_rpcs(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        rpc_channel: InBandRpcChannel | None,
    ) -> None:
        """Transmit any queued in-band P2PK 0x50 setup RPCs over ``IOT_CMD_DATA_PRIOR``."""
        if rpc_channel is None:
            return
        for req_body, fut in rpc_channel.drain_outgoing():
            if fut.done():
                continue
            req_id = self._next_req_id()
            setup_bytes = build_setup_json_payload(req_body)
            p2pk = encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_REQ, req_id, setup_bytes)
            rpc_channel.register_pending(req_id, fut)
            logger.info(
                "KP2P in-band setup_rpc TX sid=%s req_id=%s bytes=%d", sid, req_id, len(p2pk)
            )
            await self._send_iot(transport, AppConstants.IOT_CMD_DATA_PRIOR, sid, p2pk)

    async def _maybe_send_keepalive(
        self,
        transport: BinaryStreamTransport,
        sid: int,
        dev_id: str,
        now: float,
        next_ka: float,
        counters: _StreamCounters,
    ) -> float:
        """Send cmd=0x11 keepalive when interval elapses and return next deadline."""
        if now < next_ka:
            return next_ka
        await self._send_iot(
            transport,
            AppConstants.IOT_CMD_KEEPALIVE_REQ,
            sid,
            build_keepalive_id_payload(dev_id),
        )
        counters.ka_sent += 1
        return now + AppConstants.KEEPALIVE_INTERVAL_SEC

    async def _stream_loop(
        self,
        transport: BinaryStreamTransport,
        endpoint: RelayEndpoint,
        target: SpikeTargetConfig,
        dev_id: str,
        sink: TsPacketSink,
        started: float,
        setup_mode: SetupRpcMode | None,
        caps: dict[str, object] | None,
        rpc_channel: InBandRpcChannel | None = None,
    ) -> SpikeMetrics:
        """Receive media packets, emit keepalives every 10s, and mux complete frames."""
        reasm = MarfReassembler()
        muxer: MpegTsMuxer | None = None
        counters = _StreamCounters()
        next_ka = started + AppConstants.KEEPALIVE_INTERVAL_SEC
        last_video_at = started
        last_any_rx = started
        end_at = started + target.duration_sec if target.duration_sec > 0 else float("inf")

        while self._clock.monotonic() < end_at:
            now = self._clock.monotonic()
            await self._flush_inband_rpcs(transport, endpoint.sid, rpc_channel)
            next_ka = await self._maybe_send_keepalive(
                transport, endpoint.sid, dev_id, now, next_ka, counters
            )
            if counters.started_video and (now - last_video_at) > AppConstants.STALL_TIMEOUT_SEC:
                return self._build_metrics(
                    CameraSessionOutcome.STREAM_STALLED.value,
                    counters,
                    now - started,
                    setup_mode,
                    caps,
                    "Video stream frozen beyond STALL_TIMEOUT_SEC",
                )

            slice_sec = self._compute_recv_slice(
                now, next_ka, end_at, has_rpc_channel=rpc_channel is not None
            )
            try:
                raw = await transport.recv_bytes(slice_sec)
            except TimeoutError:
                if (self._clock.monotonic() - last_any_rx) >= AppConstants.SOCKET_FRAME_TIMEOUT_SEC:
                    break
                continue

            if raw is None:
                break
            last_any_rx = self._clock.monotonic()
            pkt = decode_iot_packet(raw)
            if pkt.ecode == AppConstants.IOT_ECODE_CAMERA_OFFLINE:
                raise CameraOfflineError(pkt.ecode)
            if pkt.cmd == AppConstants.IOT_CMD_KEEPALIVE_RSP:
                counters.ka_acks += 1
                continue
            if pkt.cmd not in (AppConstants.IOT_CMD_MEDIA_DATA, AppConstants.IOT_CMD_DATA_PRIOR):
                continue

            p2pk, frame = reasm.feed(pkt.payload)
            if p2pk is not None:
                self._handle_control_reply(p2pk, rpc_channel=rpc_channel)
                continue
            if frame is not None:
                muxer = self._ensure_muxer(muxer, frame, counters)
                last_video_at = self._process_frame(frame, muxer, sink, counters, last_video_at)

        return self._build_metrics(
            CameraSessionOutcome.STREAMING_COMPLETED.value,
            counters,
            self._clock.monotonic() - started,
            setup_mode,
            caps,
            None,
        )

    def _handle_control_reply(
        self,
        p2pk: P2pkPacket,
        rpc_channel: InBandRpcChannel | None = None,
    ) -> None:
        """Handle P2PK live-slot refusals (-40) and in-band setup RPC replies (0x51)."""
        if p2pk.cmd == AppConstants.P2PK_CMD_LIVE_RSP and p2pk.result == AppConstants.P2PK_RESULT_SLOT_BUSY:
            raise SlotBusyError("Live stream request rejected with result=-40 (busy slot)")
        if p2pk.cmd == AppConstants.P2PK_CMD_SETUP_RSP and rpc_channel is not None:
            matched = rpc_channel.resolve_reply(p2pk)
            logger.info(
                "KP2P in-band setup_rpc RX req_id=%s result=%s matched=%s",
                p2pk.req_id,
                p2pk.result,
                matched,
            )

    def _ensure_muxer(
        self,
        muxer: MpegTsMuxer | None,
        frame: MediaFrame,
        counters: _StreamCounters,
    ) -> MpegTsMuxer | None:
        """Validate initial video metadata (rejecting 0-fps busy placeholders) and init muxer."""
        if frame.is_video and not counters.started_video:
            if frame.fps_or_rate == 0:
                raise SlotBusyError("Received 0 fps busy placeholder picture")
            if frame.is_keyframe:
                counters.started_video = True
                counters.first_codec = frame.codec.value
                counters.first_res = f"{frame.width_or_bits}x{frame.height_or_channels}"
                counters.first_fps = frame.fps_or_rate
                return MpegTsMuxer(video_codec=frame.codec, include_audio=True)
        return muxer

    def _process_frame(
        self,
        frame: MediaFrame,
        muxer: MpegTsMuxer | None,
        sink: TsPacketSink,
        counters: _StreamCounters,
        last_video_at: float,
    ) -> float:
        """Drop pre-IDR frames, mux synchronized frames to MPEG-TS, and update counters."""
        if muxer is None:
            return last_video_at

        ts_chunk = muxer.mux_frame(frame)
        if ts_chunk:
            sink.write(ts_chunk)
            counters.ts_bytes += len(ts_chunk)

        counters.rx_bytes += len(frame.payload)
        if frame.is_video:
            counters.video += 1
            return self._clock.monotonic()
        counters.audio += 1
        return last_video_at

    def _build_metrics(
        self,
        outcome: str,
        counters: _StreamCounters,
        elapsed: float,
        setup_mode: SetupRpcMode | None,
        caps: dict[str, object] | None,
        error_detail: str | None,
    ) -> SpikeMetrics:
        """Construct immutable SpikeMetrics snapshot from loop counters."""
        return SpikeMetrics(
            outcome=outcome,
            video_frames=counters.video,
            audio_frames=counters.audio,
            bytes_received=counters.rx_bytes,
            bytes_muxed_ts=counters.ts_bytes,
            keepalives_sent=counters.ka_sent,
            keepalive_acks=counters.ka_acks,
            elapsed_sec=round(elapsed, 3),
            used_setup_mode=setup_mode.value if setup_mode else None,
            capabilities=caps,
            first_video_codec=counters.first_codec,
            first_resolution=counters.first_res,
            first_fps=counters.first_fps,
            error_detail=error_detail,
        )
