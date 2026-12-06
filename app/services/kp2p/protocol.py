"""Pure KP2P, P2PK, NGW signing, and MARF/NARF media frame codecs.

Architectural Layer: Domain Protocol Core (zero network, filesystem, or sleep I/O).
"""

from __future__ import annotations

import hashlib
import json
import re
import socket
import struct
from dataclasses import dataclass
from urllib.parse import urlencode

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType, StreamAction, StreamProfile
from app.domain.errors import (
    CameraOfflineError,
    ProtocolParseError,
    RelayLookupError,
    ValidationError,
)
from app.domain.interfaces import BlockCipher
from app.domain.models import (
    IotPacket,
    MediaFrame,
    MediaRelayTarget,
    P2pkPacket,
    RelayEndpoint,
)

_ESEE_ID_RE = re.compile(r"^(?:[A-Z][A-Z0-9]*?)?(\d{10})$")
_IPV4_RE = re.compile(
    r"^(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$"
)
# Outer 0xABBCCDDE header: 4B magic + cmd, 4B BE version, seq, sid, reserved, int32 ecode, payload_len.
_IOT_STRUCT = struct.Struct("<4sI4sIIIiI")
# Inner P2PK header: magic(0x4B503250), version, req_id, cmd, int32 result, payload_len.
_P2PK_STRUCT = struct.Struct("<IIIIiI")
_PROBE_PREFIX_STRUCT = struct.Struct("<II")
_LIVE_REQ_STRUCT = struct.Struct("<III")
_UINT32_STRUCT = struct.Struct("<I")
_MARF_META_STRUCT = struct.Struct("<4sIIIQII8sIII")

_VALID_CODECS = {
    AppConstants.CODEC_H265: MediaCodec.H265,
    AppConstants.CODEC_H264: MediaCodec.H264,
    AppConstants.CODEC_AAC1: MediaCodec.AAC1,
}


def normalize_device_id(raw_id: str) -> str:
    """Normalize a 10-digit numeric ID or prefixed EseeID (e.g. ``JAS5D86233744713``).

    Args:
        raw_id: Raw device identifier entered by the user or cloud API.

    Returns:
        Canonical 10-digit numeric relay ID string.

    Raises:
        ValidationError: If ``raw_id`` is empty, contains invalid characters, or
            lacks an unambiguous 10-digit suffix.
    """
    if not isinstance(raw_id, str):
        raise ValidationError("Device ID must be a string")
    cleaned = raw_id.strip()
    if len(cleaned) == AppConstants.DEVICE_NUMERIC_ID_LEN and cleaned.isdigit():
        return cleaned
    if len(cleaned) > AppConstants.DEVICE_NUMERIC_ID_LEN:
        match = _ESEE_ID_RE.fullmatch(cleaned)
        # Disallow pure 11+ digit strings to prevent silent truncation of corrupt IDs.
        if match and any(ch.isalpha() for ch in cleaned[:-AppConstants.DEVICE_NUMERIC_ID_LEN]):
            return match.group(1)
    raise ValidationError(f"Invalid EseeID or 10-digit camera ID: {raw_id!r}")


def ngw_sign(dev_id: str, ch_count: int, extconv: int, r: int, timestamp: int) -> str:
    """Compute verified NGW ``clientV2`` MD5 signature (``link_ngw_sign4app``).

    Args:
        dev_id: Normalized 10-digit camera identifier.
        ch_count: Channel count parameter sent in query string.
        extconv: External conversation count parameter.
        r: Unsigned 32-bit random request integer.
        timestamp: Unix epoch seconds timestamp.

    Returns:
        Lowercase 32-character hexadecimal MD5 signature.

    Raises:
        ValidationError: If numeric inputs or device ID are out of valid bounds.
    """
    canonical_id = normalize_device_id(dev_id)
    if ch_count < 1 or extconv < 0 or timestamp < 0 or not (0 <= r <= 0xFFFFFFFF):
        raise ValidationError("Invalid NGW signing parameters")

    query = (
        f"CH_COUNT={ch_count}&EXTCONV={extconv}&ID={canonical_id}"
        f"&R={r}&TIMESTAMP={timestamp}"
    )
    sign1 = hashlib.md5(query.encode("ascii")).hexdigest()
    offset = timestamp % AppConstants.NGW_SIGN_OFFSET_MOD
    length = (timestamp // 10) % AppConstants.NGW_SIGN_LENGTH_MOD + AppConstants.NGW_SIGN_MIN_LENGTH
    salted = f"{sign1[offset : offset + length]}{AppConstants.NGW_SIGN_SALT}{timestamp}"
    return hashlib.md5(salted.encode("ascii")).hexdigest()


def build_client_v2_url(
    dev_id: str,
    r: int,
    timestamp: int,
    ch_count: int = AppConstants.NGW_DEFAULT_CH_COUNT,
    extconv: int = AppConstants.NGW_DEFAULT_EXTCONV,
    base_url: str = AppConstants.NGW_BASE_URL,
) -> str:
    """Build signed ``clientV2`` relay lookup URL preserving wire parameter order."""
    canonical_id = normalize_device_id(dev_id)
    sig = ngw_sign(canonical_id, ch_count, extconv, r, timestamp)
    params = urlencode(
        {
            "id": canonical_id,
            "ch_count": ch_count,
            "extconv": extconv,
            "timestamp": timestamp,
            "sign": sig,
            "r": r,
        }
    )
    return f"{base_url.rstrip('/')}{AppConstants.NGW_CLIENT_V2_PATH}?{params}"


def _require_int_field(data: dict[str, object], key: str) -> int:
    """Parse an integer-like field cleanly from decoded JSON."""
    raw = data.get(key)
    if isinstance(raw, bool) or raw is None:
        raise RelayLookupError(f"Missing required clientV2 integer field: {key}")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    raise RelayLookupError(f"Invalid clientV2 integer field {key}: {raw!r}")


def parse_client_v2_response(body_text: str) -> RelayEndpoint:
    """Parse and validate JSON returned by ``/address/clientV2``.

    Raises:
        RelayLookupError: If JSON is malformed or essential relay fields are invalid.
    """
    try:
        parsed = json.loads(body_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RelayLookupError(f"Malformed clientV2 JSON response: {exc}") from exc

    if not isinstance(parsed, dict):
        raise RelayLookupError("clientV2 response must be a JSON object")

    ipv4 = parsed.get("ipv4")
    if not isinstance(ipv4, str) or not _IPV4_RE.fullmatch(ipv4.strip()):
        raise RelayLookupError(f"Invalid relay IPv4 address: {ipv4!r}")

    ext_raw = parsed.get("extconv") or []
    if not isinstance(ext_raw, list) or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in ext_raw
    ):
        raise RelayLookupError("Invalid clientV2 extconv array")

    force_tcp_raw = parsed.get("forcetcp", 0)
    force_tcp = bool(int(force_tcp_raw)) if isinstance(force_tcp_raw, (int, str)) else False

    return RelayEndpoint(
        ipv4=ipv4.strip(),
        tcp_port=_require_int_field(parsed, "tcpport"),
        ssl_port=_require_int_field(parsed, "sslport"),
        sid=_require_int_field(parsed, "sid"),
        apconv=_require_int_field(parsed, "apconv"),
        amconv=_require_int_field(parsed, "amconv"),
        adconv=_require_int_field(parsed, "adconv"),
        force_tcp=force_tcp,
        raw_extconv=tuple(ext_raw),
    )


def build_target_ws_url(
    ipv4: str,
    plain_port: int,
    ssl_port: int,
    relay_hostname: str,
    conv_key: int,
    use_tls: bool = False,
) -> str:
    """Construct plain ``ws://`` or TLS ``wss://<dash-ip>.kp2p.dvr163.com`` relay URL."""
    if conv_key <= 0:
        raise ValidationError(f"Conversation key must be positive, got {conv_key}")
    if not (1 <= plain_port <= AppConstants.MAX_TCP_PORT and 1 <= ssl_port <= AppConstants.MAX_TCP_PORT):
        raise ValidationError(f"Relay port out of range: plain={plain_port}, ssl={ssl_port}")
    query = urlencode(
        {
            "key": conv_key,
            "version": AppConstants.WS_URL_VERSION,
            "timeout": AppConstants.WS_URL_TIMEOUT_SEC,
            "TEST": "true",
        }
    )
    if use_tls:
        return f"wss://{relay_hostname}:{ssl_port}{AppConstants.WS_PATH}?{query}"
    return f"ws://{ipv4}:{plain_port}{AppConstants.WS_PATH}?{query}"


def build_target_ws_headers(ipv4: str, relay_hostname: str, conv_key: int) -> dict[str, str]:
    """Build captured WebSocket upgrade headers expected by Juancloud relays."""
    return {
        "Host": relay_hostname,
        "Origin": f"http://{ipv4}",
        "clientid": str(conv_key),
    }


def build_ws_relay_url(endpoint: RelayEndpoint, conv_key: int, use_tls: bool = False) -> str:
    """Construct plain ``ws://:<tcp_port>`` or TLS ``wss://<dash-ip>.kp2p.dvr163.com:<ssl_port>`` URL."""
    return build_target_ws_url(
        ipv4=endpoint.ipv4,
        plain_port=endpoint.tcp_port,
        ssl_port=endpoint.ssl_port,
        relay_hostname=endpoint.relay_hostname,
        conv_key=conv_key,
        use_tls=use_tls,
    )


def build_ws_headers(endpoint: RelayEndpoint, conv_key: int) -> dict[str, str]:
    """Build captured WebSocket upgrade headers expected by Juancloud relays."""
    return build_target_ws_headers(endpoint.ipv4, endpoint.relay_hostname, conv_key)


def encode_iot_packet(
    cmd: int,
    sid: int,
    payload: bytes = b"",
    seq: int = 0,
    ecode: int = 0,
    version: int = AppConstants.IOT_VERSION_DEFAULT,
) -> bytes:
    """Encode an outer 32-byte ``0xABBCCDDE`` KP2P packet (BE version field per capture)."""
    if len(payload) > AppConstants.MAX_FRAME_BYTES:
        raise ValidationError(f"Payload exceeds MAX_FRAME_BYTES: {len(payload)}")
    ver_bytes = (version & 0xFFFFFFFF).to_bytes(4, "big")
    header = _IOT_STRUCT.pack(
        AppConstants.IOT_MAGIC_BYTES,
        cmd,
        ver_bytes,
        seq,
        sid & 0xFFFFFFFF,
        0,
        ecode,
        len(payload),
    )
    return header + payload


def decode_iot_packet(raw: bytes) -> IotPacket:
    """Decode and validate an incoming 32-byte ``0xABBCCDDE`` binary message."""
    if len(raw) < AppConstants.IOT_HEADER_BYTES:
        raise ProtocolParseError(f"Truncated IOT packet: {len(raw)} bytes")

    magic, cmd, ver_bytes, seq, sid, reserved, ecode, payload_len = _IOT_STRUCT.unpack_from(raw, 0)
    version = int.from_bytes(ver_bytes, "big")
    if magic != AppConstants.IOT_MAGIC_BYTES:
        raise ProtocolParseError(f"Invalid IOT magic bytes: {magic!r}")
    if payload_len > AppConstants.MAX_FRAME_BYTES:
        raise ProtocolParseError(f"IOT payload_len exceeds limit: {payload_len}")

    expected_total = AppConstants.IOT_HEADER_BYTES + payload_len
    if len(raw) < expected_total:
        raise ProtocolParseError(
            f"Truncated IOT payload: declared {payload_len}, actual {len(raw) - AppConstants.IOT_HEADER_BYTES}"
        )

    payload = raw[AppConstants.IOT_HEADER_BYTES : expected_total]
    return IotPacket(
        cmd=cmd,
        version=version,
        seq=seq,
        sid=sid,
        reserved=reserved,
        ecode=ecode,
        payload=payload,
    )


def encode_p2pk_packet(
    cmd: int,
    req_id: int,
    payload: bytes = b"",
    result: int = AppConstants.P2PK_RESULT_OK,
    version: int = AppConstants.P2PK_VERSION_DEFAULT,
) -> bytes:
    """Encode a 24-byte inner ``P2PK`` frame."""
    header = _P2PK_STRUCT.pack(
        AppConstants.P2PK_MAGIC_INT,
        version,
        req_id & 0xFFFFFFFF,
        cmd,
        result,
        len(payload),
    )
    return header + payload


def decode_p2pk_packet(raw: bytes) -> P2pkPacket:
    """Decode and bounds-check an inner 24-byte ``P2PK`` packet."""
    if len(raw) < AppConstants.P2PK_HEADER_BYTES:
        raise ProtocolParseError(f"Truncated P2PK header: {len(raw)} bytes")

    magic, version, req_id, cmd, result, payload_len = _P2PK_STRUCT.unpack_from(raw, 0)
    if magic != AppConstants.P2PK_MAGIC_INT:
        raise ProtocolParseError(f"Invalid P2PK magic: 0x{magic:08x}")
    if payload_len > AppConstants.MAX_CONTROL_MESSAGE_BYTES:
        raise ProtocolParseError(f"P2PK payload_len exceeds control limit: {payload_len}")

    expected_total = AppConstants.P2PK_HEADER_BYTES + payload_len
    if len(raw) < expected_total:
        raise ProtocolParseError("Truncated P2PK payload")

    return P2pkPacket(
        version=version,
        req_id=req_id,
        cmd=cmd,
        result=result,
        payload=raw[AppConstants.P2PK_HEADER_BYTES : expected_total],
    )


def build_probe_payload(conv_key: int, device_id: str) -> bytes:
    """Build 40-byte ``cmd=0x2d`` online/offline relay probe payload."""
    canonical_id = normalize_device_id(device_id)
    id_bytes = canonical_id.encode("ascii").ljust(AppConstants.DEVICE_ID_PADDED_32_BYTES, b"\x00")
    return _PROBE_PREFIX_STRUCT.pack(0, conv_key & 0xFFFFFFFF) + id_bytes


def build_probe_packet(sid: int, conv_key: int, device_id: str, seq: int = 1) -> bytes:
    """Build full 80-byte Stage 1 ``cmd=0x2d`` probe packet including captured 8-byte trailer."""
    header_and_payload = encode_iot_packet(
        cmd=AppConstants.IOT_CMD_PROBE_REQ,
        sid=sid,
        payload=build_probe_payload(conv_key, device_id),
        seq=seq,
        ecode=AppConstants.IOT_ECODE_CLIENT_INIT,
    )
    return header_and_payload + AppConstants.IOT_PROBE_TRAILER_BYTES


def parse_probe_response(pkt: IotPacket) -> MediaRelayTarget | None:
    """Decode Stage 1 Dispatcher ``cmd=0x10`` reply, raising offline or extracting Stage 2 relay.

    Returns ``None`` if the reply indicates online status without a populated 64-byte redirect.
    """
    if pkt.ecode == AppConstants.IOT_ECODE_CAMERA_OFFLINE:
        raise CameraOfflineError(pkt.ecode)
    if pkt.cmd != AppConstants.IOT_CMD_PROBE_ONLINE or pkt.ecode != AppConstants.IOT_ECODE_OK:
        raise ProtocolParseError(f"Unexpected probe reply: cmd=0x{pkt.cmd:02x} ecode={pkt.ecode}")

    if len(pkt.payload) < AppConstants.IOT_PROBE_RSP_MIN_BYTES:
        return None

    has_addr = int.from_bytes(
        pkt.payload[
            AppConstants.IOT_PROBE_RSP_FLAG_OFFSET : AppConstants.IOT_PROBE_RSP_IPV4_OFFSET
        ],
        "little",
    )
    if has_addr == 0:
        return None

    ipv4_reversed = pkt.payload[
        AppConstants.IOT_PROBE_RSP_IPV4_OFFSET : AppConstants.IOT_PROBE_RSP_IPV4_END
    ]
    media_port = int.from_bytes(
        pkt.payload[
            AppConstants.IOT_PROBE_RSP_PORT_OFFSET : AppConstants.IOT_PROBE_RSP_PORT_END
        ],
        "little",
    )
    ipv4 = socket.inet_ntoa(bytes(reversed(ipv4_reversed)))
    if ipv4 == "0.0.0.0" or not (1 <= media_port <= AppConstants.MAX_TCP_PORT):
        return None
    return MediaRelayTarget(ipv4=ipv4, port=media_port)


def build_bind_sid_payload(_sid: int) -> bytes:
    """Build captured empty ``cmd=0x24`` session bind payload (``sid`` lives in header)."""
    return b""


def build_hello_payload(sid: int) -> bytes:
    """Build 8-byte ``cmd=0x14`` version hello payload (``sid`` + uint32 ``0x10``)."""
    return struct.pack("<II", sid & 0xFFFFFFFF, AppConstants.IOT_HELLO_VERSION_BYTE)


def build_keepalive_id_payload(device_id: str) -> bytes:
    """Build 96-byte zero-padded ``cmd=0x11`` registration & keepalive payload."""
    canonical_id = normalize_device_id(device_id)
    return canonical_id.encode("ascii").ljust(AppConstants.DEVICE_ID_PADDED_96_BYTES, b"\x00")


def build_auth_payload(username: str, password: str, cipher: BlockCipher) -> bytes:
    """Build 64-byte AES-128-ECB ``P2PK 0x0a`` login payload."""
    user_block = cipher.encrypt_zero_padded_32(username)
    pass_block = cipher.encrypt_zero_padded_32(password)
    return user_block + pass_block


def build_live_stream_payload(
    channel: int,
    profile: StreamProfile,
    action: StreamAction,
) -> bytes:
    """Build 12-byte ``P2PK 0x1e`` live stream request payload."""
    if channel < 0:
        raise ValidationError(f"Channel must be non-negative, got {channel}")
    return _LIVE_REQ_STRUCT.pack(channel, int(profile), int(action))


def build_setup_json_payload(body: dict[str, object]) -> bytes:
    """Encode a 2052-byte ``P2PK 0x50`` IPCam JSON setup payload.

    Escapes forward slashes (``/`` -> ``\\/``) to match the TrueCloud Android wire format
    for V2 paths such as ``R\\/LightManCtrl`` while remaining 100% RFC 8259 valid JSON.
    """
    raw_json = json.dumps(body, separators=(",", ":")).replace("/", r"\/").encode("utf-8")
    if len(raw_json) > AppConstants.P2PK_SETUP_MAX_JSON_BYTES:
        raise ValidationError(
            f"Setup JSON exceeds max {AppConstants.P2PK_SETUP_MAX_JSON_BYTES} bytes: {len(raw_json)}"
        )
    buf = bytearray(AppConstants.P2PK_SETUP_BUFFER_BYTES)
    _UINT32_STRUCT.pack_into(buf, 0, len(raw_json))
    end = AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES + len(raw_json)
    buf[AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES : end] = raw_json
    return bytes(buf)


def decode_setup_json_payload(p2pk_payload: bytes) -> dict[str, object]:
    """Extract UTF-8 JSON object from a ``P2PK 0x51`` response payload."""
    if len(p2pk_payload) < AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES:
        raise ProtocolParseError("Truncated setup length prefix")
    json_len = _UINT32_STRUCT.unpack_from(p2pk_payload, 0)[0]
    if json_len == 0 or json_len > len(p2pk_payload) - AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES:
        raise ProtocolParseError(f"Invalid setup json_len: {json_len}")

    raw_slice = p2pk_payload[
        AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES : AppConstants.P2PK_SETUP_LENGTH_PREFIX_BYTES
        + json_len
    ]
    try:
        decoded = json.loads(raw_slice.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolParseError(f"Malformed setup JSON response: {exc}") from exc
    if not isinstance(decoded, dict):
        raise ProtocolParseError("Setup response JSON must be an object")
    # Never propagate plaintext credentials echoed by the camera into caller telemetry.
    decoded.pop("Authorization", None)
    return decoded


def is_complete_p2pk_frame(payload: bytes) -> bool:
    """Return True when ``payload`` is a well-formed standalone inner P2PK packet."""
    if len(payload) < AppConstants.P2PK_HEADER_BYTES:
        return False
    magic, _ver, _req_id, _cmd, _res, declared_len = _P2PK_STRUCT.unpack_from(payload, 0)
    return bool(
        magic == AppConstants.P2PK_MAGIC_INT
        and declared_len == (len(payload) - AppConstants.P2PK_HEADER_BYTES)
    )


def _strip_optional_narf(data: bytes) -> bytes:
    """Locate the MARF header inside a raw or NARF-prefixed (36 B / 40 B) media packet."""
    if data[:4] == AppConstants.MARF_MAGIC_BYTES:
        return data
    if data[:4] != AppConstants.NARF_MAGIC_BYTES:
        raise ProtocolParseError("Media payload missing MARF/NARF magic")
    marf_pos = data.find(AppConstants.MARF_MAGIC_BYTES, 4, AppConstants.MARF_HEADER_BYTES + 16)
    if marf_pos == -1:
        raise ProtocolParseError("NARF wrapper missing nested MARF header")
    return data[marf_pos:]


@dataclass(slots=True)
class _FragmentState:
    """Internal reassembly buffer for a multi-chunk MARF media frame."""

    codec: MediaCodec
    frame_type: MediaFrameType
    channel: int
    pts_ms: int
    frame_len: int
    fps_or_rate: int
    width_or_bits: int
    height_or_channels: int
    chunks: list[bytes]
    collected_bytes: int

    def to_media_frame(self) -> MediaFrame:
        """Finalize exact ``frame_len`` payload slice into an immutable MediaFrame."""
        joined = b"".join(self.chunks)[: self.frame_len]
        return MediaFrame(
            codec=self.codec,
            frame_type=self.frame_type,
            channel=self.channel,
            pts_ms=self.pts_ms,
            frame_len=self.frame_len,
            fps_or_rate=self.fps_or_rate,
            width_or_bits=self.width_or_bits,
            height_or_channels=self.height_or_channels,
            payload=joined,
        )


class MarfReassembler:
    """Bounded, hardened reassembler for KP2P ``cmd=0x13`` MARF/P2PK messages."""

    def __init__(self, max_frame_bytes: int = AppConstants.MAX_FRAME_BYTES) -> None:
        if max_frame_bytes <= 0:
            raise ValidationError("max_frame_bytes must be positive")
        self._max_frame_bytes = max_frame_bytes
        self._frag: _FragmentState | None = None

    @property
    def has_pending_fragment(self) -> bool:
        """Return True when waiting on continuation WebSocket chunks."""
        return self._frag is not None

    def reset(self) -> None:
        """Discard any in-flight fragment buffer."""
        self._frag = None

    def feed(self, iot_payload: bytes) -> tuple[P2pkPacket | None, MediaFrame | None]:
        """Consume an ``IOT_CMD_MEDIA_DATA`` or ``IOT_CMD_DATA_PRIOR`` payload.

        Returns:
            ``(p2pk_packet, None)`` for control RPC replies, ``(None, media_frame)`` when a
            complete media frame finishes assembling, or ``(None, None)`` while awaiting
            remaining fragment chunks.

        Raises:
            ProtocolParseError: On malformed headers, unknown codecs, or oversized frames.
        """
        if is_complete_p2pk_frame(iot_payload):
            return decode_p2pk_packet(iot_payload), None

        if self._frag is not None:
            return None, self._append_continuation(iot_payload)

        return None, self._start_new_marf(iot_payload)

    def _append_continuation(self, chunk: bytes) -> MediaFrame | None:
        """Append continuation bytes safely, enforcing chunk and byte ceilings."""
        assert self._frag is not None
        if len(self._frag.chunks) >= AppConstants.MAX_REASSEMBLY_CHUNKS:
            self.reset()
            raise ProtocolParseError("Exceeded MAX_REASSEMBLY_CHUNKS limit")

        self._frag.chunks.append(chunk)
        self._frag.collected_bytes += len(chunk)
        if self._frag.collected_bytes < self._frag.frame_len:
            return None

        frame = self._frag.to_media_frame()
        self._frag = None
        return frame

    def _start_new_marf(self, payload: bytes) -> MediaFrame | None:
        """Validate new MARF 64-byte header and emit frame or stage fragment buffer."""
        marf = _strip_optional_narf(payload)
        if len(marf) < AppConstants.MARF_HEADER_BYTES:
            raise ProtocolParseError(f"Truncated MARF header: {len(marf)} bytes")

        (
            _magic_bytes,
            _version,
            head_type,
            frame_len,
            pts_ms,
            frame_type_int,
            channel,
            codec_raw,
            fps_or_rate,
            width_or_bits,
            height_or_channels,
        ) = _MARF_META_STRUCT.unpack_from(marf, 0)

        if head_type != AppConstants.MARF_HEAD_TYPE_MEDIA:
            return None
        if frame_len == 0 or frame_len > self._max_frame_bytes:
            raise ProtocolParseError(f"MARF frame_len out of bounds: {frame_len}")

        try:
            codec_str = codec_raw.split(b"\x00", 1)[0].decode("ascii", errors="strict")
        except UnicodeDecodeError as exc:
            raise ProtocolParseError("Non-ASCII codec bytes in MARF header") from exc
        codec = _VALID_CODECS.get(codec_str)
        if codec is None:
            raise ProtocolParseError(f"Unsupported MARF codec: {codec_str!r}")

        try:
            frame_type = MediaFrameType(frame_type_int)
        except ValueError as exc:
            raise ProtocolParseError(f"Unknown MARF frame_type: {frame_type_int}") from exc

        elementary = marf[AppConstants.MARF_PAYLOAD_OFFSET :]
        frag = _FragmentState(
            codec=codec,
            frame_type=frame_type,
            channel=channel,
            pts_ms=pts_ms,
            frame_len=frame_len,
            fps_or_rate=fps_or_rate,
            width_or_bits=width_or_bits,
            height_or_channels=height_or_channels,
            chunks=[elementary],
            collected_bytes=len(elementary),
        )
        if frag.collected_bytes >= frag.frame_len:
            return frag.to_media_frame()

        self._frag = frag
        return None
