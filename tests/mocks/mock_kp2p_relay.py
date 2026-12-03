"""Configurable mock KP2P WebSocket relay server for Phase 0b and integration tests."""

from __future__ import annotations

import asyncio
import socket
import struct
from dataclasses import dataclass, field
from typing import Self
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.server import Server, ServerConnection, serve

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType
from app.domain.models import IotPacket
from app.services.kp2p.crypto import Kp2pAesEcbCipher
from app.services.kp2p.protocol import (
    build_setup_json_payload,
    decode_iot_packet,
    decode_p2pk_packet,
    encode_iot_packet,
    encode_p2pk_packet,
)
from tests.conftest import build_raw_marf_packet


@dataclass(slots=True)
class MockRelayBehavior:
    """Behavior toggles simulating real Juancloud relay success and fault scenarios."""

    expected_username: str = "admin"
    expected_password: str = "secret123"
    offline: bool = False
    apconv_slot_busy: bool = False
    live_slot_busy: bool = False
    send_zero_fps_placeholder: bool = False
    reject_setup_with_unsupported: bool = False
    media_server: tuple[str, int] | None = None
    setup_json: dict[str, object] = field(
        default_factory=lambda: {
            "CapabilitySet": {"version": 1, "sdCard": True, "lte": True, "ptz": False}
        }
    )


def build_probe_online_payload(sid: int, media_ipv4: str, media_port: int) -> bytes:
    """Build 64-byte Stage 1 cmd=0x10 redirect payload pointing to Stage 2 media host/port."""
    buf = bytearray(AppConstants.IOT_PROBE_RSP_MIN_BYTES)
    struct.pack_into("<I", buf, 0, sid & 0xFFFFFFFF)
    struct.pack_into("<I", buf, AppConstants.IOT_PROBE_RSP_FLAG_OFFSET, 1)
    packed_ip = socket.inet_aton(media_ipv4)
    buf[AppConstants.IOT_PROBE_RSP_IPV4_OFFSET : AppConstants.IOT_PROBE_RSP_IPV4_END] = bytes(
        reversed(packed_ip)
    )
    struct.pack_into("<I", buf, AppConstants.IOT_PROBE_RSP_PORT_OFFSET, media_port)
    return bytes(buf)


class MockKp2pRelayServer:
    """Real loopback WebSocket relay implementing KP2P wire handshakes and media chunks."""

    def __init__(self, behavior: MockRelayBehavior | None = None) -> None:
        self.behavior = behavior or MockRelayBehavior()
        self._cipher = Kp2pAesEcbCipher()
        self._server: Server | None = None
        self.port: int = 0
        self.seen_conv_keys: list[str] = []
        self.live_close_received: bool = False
        self.keepalives_received: int = 0

    async def __aenter__(self) -> Self:
        self._server = await serve(self._handle_client, "127.0.0.1", 0)
        sockets = self._server.sockets
        assert sockets is not None and len(sockets) > 0
        self.port = int(sockets[0].getsockname()[1])
        return self

    async def __aexit__(self, *_args: object) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_client(self, conn: ServerConnection) -> None:
        """Speak outer 0xABBCCDDE and inner P2PK protocol for one WebSocket connection."""
        parsed = urlparse(conn.request.path if conn.request else "")
        conv_key = parse_qs(parsed.query).get("key", [""])[0]
        self.seen_conv_keys.append(conv_key)
        expected_auth = self._cipher.encrypt_zero_padded_32(
            self.behavior.expected_username
        ) + self._cipher.encrypt_zero_padded_32(self.behavior.expected_password)

        async for raw in conn:
            if not isinstance(raw, (bytes, bytearray)):
                continue
            pkt = decode_iot_packet(bytes(raw))
            should_continue = await self._dispatch_iot(conn, pkt, conv_key, expected_auth)
            if not should_continue:
                break

    async def _dispatch_iot(
        self,
        conn: ServerConnection,
        pkt: IotPacket,
        conv_key: str,
        expected_auth: bytes,
    ) -> bool:
        """Dispatch decoded IOT packet and emit scripted protocol response."""
        if pkt.cmd == AppConstants.IOT_CMD_PROBE_REQ:
            if self.behavior.offline:
                await conn.send(
                    encode_iot_packet(
                        AppConstants.IOT_CMD_PROBE_ONLINE,
                        pkt.sid,
                        ecode=AppConstants.IOT_ECODE_CAMERA_OFFLINE,
                    )
                )
                return False
            target_ip, target_port = self.behavior.media_server or ("127.0.0.1", self.port)
            await conn.send(
                encode_iot_packet(
                    AppConstants.IOT_CMD_PROBE_ONLINE,
                    pkt.sid,
                    payload=build_probe_online_payload(pkt.sid, target_ip, target_port),
                    ecode=0,
                )
            )
            return False

        if pkt.cmd == AppConstants.IOT_CMD_BIND_SID_REQ:
            await conn.send(encode_iot_packet(AppConstants.IOT_CMD_BIND_SID_RSP, pkt.sid, ecode=0))
            return True

        if pkt.cmd == AppConstants.IOT_CMD_HELLO_REQ:
            await conn.send(encode_iot_packet(AppConstants.IOT_CMD_HELLO_RSP, pkt.sid, b"25.2\x00"))
            return True

        if pkt.cmd == AppConstants.IOT_CMD_KEEPALIVE_REQ:
            self.keepalives_received += 1
            await conn.send(encode_iot_packet(AppConstants.IOT_CMD_KEEPALIVE_RSP, pkt.sid, b"\x00" * 16))
            return True

        if pkt.cmd in (AppConstants.IOT_CMD_DATA_PRIOR, AppConstants.IOT_CMD_MEDIA_DATA):
            return await self._dispatch_p2pk(conn, pkt.sid, pkt.payload, expected_auth)

        return True

    async def _dispatch_p2pk(
        self,
        conn: ServerConnection,
        sid: int,
        payload: bytes,
        expected_auth: bytes,
    ) -> bool:
        """Handle P2PK 0x0a auth, 0x50 setup, and 0x1e live streaming."""
        p2pk = decode_p2pk_packet(payload)
        if p2pk.cmd == AppConstants.P2PK_CMD_AUTH_REQ:
            res = AppConstants.P2PK_RESULT_OK if p2pk.payload == expected_auth else -1
            rsp = encode_p2pk_packet(AppConstants.P2PK_CMD_AUTH_RSP, p2pk.req_id, result=res)
            await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, rsp))
            return res == AppConstants.P2PK_RESULT_OK

        if p2pk.cmd == AppConstants.P2PK_CMD_SETUP_REQ:
            if self.behavior.reject_setup_with_unsupported:
                rsp = encode_p2pk_packet(
                    AppConstants.P2PK_CMD_SETUP_RSP,
                    p2pk.req_id,
                    result=AppConstants.P2PK_RESULT_UNSUPPORTED_NODE,
                )
            else:
                body = build_setup_json_payload(self.behavior.setup_json)
                rsp = encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_RSP, p2pk.req_id, payload=body)
            await conn.send(encode_iot_packet(AppConstants.IOT_CMD_DATA_PRIOR, sid, rsp))
            return True

        if p2pk.cmd == AppConstants.P2PK_CMD_LIVE_REQ:
            _ch, _stream, action = struct.unpack("<III", p2pk.payload)
            if action == 1:
                self.live_close_received = True
                return False
            if self.behavior.live_slot_busy:
                rsp = encode_p2pk_packet(
                    AppConstants.P2PK_CMD_LIVE_RSP,
                    p2pk.req_id,
                    result=AppConstants.P2PK_RESULT_SLOT_BUSY,
                )
                await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, rsp))
                return True
            if self.behavior.send_zero_fps_placeholder:
                fake = build_raw_marf_packet(
                    payload=b"\x00\x00\x00\x01\x65" + b"\x11" * 100,
                    codec=MediaCodec.H264,
                    frame_type=MediaFrameType.VIDEO_IDR,
                    fps_or_rate=0,
                    width_or_bits=704,
                    height_or_channels=480,
                )
                await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, fake))
                return True

            await self._emit_sample_stream(conn, sid)
            return True
        return True

    async def _emit_sample_stream(self, conn: ServerConnection, sid: int) -> None:
        """Emit pre-IDR P-frame, fragmented 70KB IDR, audio AAC, and trailing P-frame."""
        pre_p = build_raw_marf_packet(
            payload=b"\x00\x00\x00\x01\x02\x01\xde\xad",
            codec=MediaCodec.H265,
            frame_type=MediaFrameType.VIDEO_P,
            pts_ms=1796262823000,
        )
        await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, pre_p))

        big_idr = b"\x00\x00\x00\x01\x26\x01" + b"\xab" * 70000
        full_idr_marf = build_raw_marf_packet(
            payload=big_idr,
            codec=MediaCodec.H265,
            frame_type=MediaFrameType.VIDEO_IDR,
            pts_ms=1796262823534,
        )
        split = 40000
        await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, full_idr_marf[:split]))
        await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, full_idr_marf[split:]))

        aac = build_raw_marf_packet(
            payload=b"\xff\xf9\x6c\x40" + b"\x22" * 128,
            codec=MediaCodec.AAC1,
            frame_type=MediaFrameType.AUDIO,
            pts_ms=1796262823560,
            fps_or_rate=8000,
            width_or_bits=16,
            height_or_channels=1,
        )
        await conn.send(encode_iot_packet(AppConstants.IOT_CMD_MEDIA_DATA, sid, aac))
        await asyncio.sleep(0.05)
