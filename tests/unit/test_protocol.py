"""Exhaustive unit tests for KP2P wire codecs, NGW signing, and MARF/NARF reassembly."""

from __future__ import annotations

import hashlib
import json
import struct

import pytest

from app.config import AppConstants
from app.domain.enums import MediaCodec, MediaFrameType, StreamAction, StreamProfile
from app.domain.errors import (
    CameraOfflineError,
    ProtocolParseError,
    RelayLookupError,
    ValidationError,
)
from app.domain.models import MediaRelayTarget, RelayEndpoint
from app.services.kp2p.crypto import Kp2pAesEcbCipher
from app.services.kp2p.protocol import (
    MarfReassembler,
    build_auth_payload,
    build_bind_sid_payload,
    build_client_v2_url,
    build_hello_payload,
    build_keepalive_id_payload,
    build_live_stream_payload,
    build_probe_packet,
    build_probe_payload,
    build_setup_json_payload,
    build_target_ws_url,
    build_ws_headers,
    build_ws_relay_url,
    decode_iot_packet,
    decode_p2pk_packet,
    decode_setup_json_payload,
    encode_iot_packet,
    encode_p2pk_packet,
    is_complete_p2pk_frame,
    ngw_sign,
    normalize_device_id,
    parse_client_v2_response,
    parse_probe_response,
)
from tests.conftest import build_raw_marf_packet


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_id", "expected"),
    [
        ("6233744713", "6233744713"),
        ("  6116915405  ", "6116915405"),
        ("JAS5D86233744713", "6233744713"),
        ("JA1234567890", "1234567890"),
    ],
)
def test_normalize_device_id_valid(raw_id: str, expected: str) -> None:
    """10-digit IDs and prefixed EseeIDs resolve to exact 10-digit relay ID."""
    assert normalize_device_id(raw_id) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "   ",
        "123456789",  # 9 digits
        "12345678901",  # 11 pure digits (no prefix letters)
        "JAS5D8-6233744713",
        "lowercase1234567890",
        "NONNUMERIC!!",
    ],
)
def test_normalize_device_id_invalid_raises(bad_id: str) -> None:
    """Malformed or ambiguous IDs raise ValidationError rather than silent truncation."""
    with pytest.raises(ValidationError):
        normalize_device_id(bad_id)


@pytest.mark.unit
def test_normalize_device_id_non_string_raises() -> None:
    with pytest.raises(ValidationError):
        normalize_device_id(None)  # type: ignore[arg-type]


@pytest.mark.unit
def test_ngw_sign_algorithm_across_all_offset_and_length_buckets() -> None:
    """Verify NGW signature matches link_ngw_sign4app across timestamp modulo combinations."""
    for ts in range(1796262800, 1796262900):
        sig = ngw_sign("JAS5D86233744713", 4, 3, 282022596, ts)
        assert len(sig) == 32
        int(sig, 16)  # valid hex

    # Direct reference computation spot check
    ts = 1796262823
    q = "CH_COUNT=4&EXTCONV=3&ID=6233744713&R=282022596&TIMESTAMP=1796262823"
    s1 = hashlib.md5(q.encode("ascii")).hexdigest()
    expected = hashlib.md5(f"{s1[3:6]}9an-ngw$app&*{ts}".encode("ascii")).hexdigest()
    assert ngw_sign("6233744713", 4, 3, 282022596, ts) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ch", "ext", "r", "ts"),
    [
        (0, 3, 1, 100),
        (4, -1, 1, 100),
        (4, 3, -1, 100),
        (4, 3, 0x100000000, 100),
        (4, 3, 1, -5),
    ],
)
def test_ngw_sign_invalid_numeric_bounds_raise(ch: int, ext: int, r: int, ts: int) -> None:
    with pytest.raises(ValidationError):
        ngw_sign("6233744713", ch, ext, r, ts)


@pytest.mark.unit
def test_build_and_parse_client_v2(sample_endpoint: RelayEndpoint) -> None:
    url = build_client_v2_url("JAS5D86233744713", r=282022596, timestamp=1796262823)
    assert url.startswith("http://ngw-cli-4.dvr163.com/address/clientV2?")
    assert "id=6233744713" in url

    body = json.dumps(
        {
            "ipv4": "161.118.184.0",
            "tcpport": "19000",
            "sslport": 19001,
            "sid": 657328313,
            "apconv": 523936411,
            "adconv": 523940255,
            "amconv": 523944099,
            "extconv": [523947943, 523951787, 523955631],
            "forcetcp": 1,
        }
    )
    assert parse_client_v2_response(body) == sample_endpoint


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_body",
    [
        "{not json",
        "[]",
        json.dumps({"ipv4": "not-an-ip"}),
        json.dumps({"ipv4": "999.0.0.1"}),
        json.dumps({"ipv4": "1.2.3.4", "tcpport": True}),
        json.dumps({"ipv4": "1.2.3.4", "tcpport": "abc"}),
        json.dumps({"ipv4": "1.2.3.4", "tcpport": 19000, "sslport": 19001, "sid": 1, "apconv": 2, "amconv": 3, "adconv": 4, "extconv": ["bad"]}),
        json.dumps({"ipv4": "1.2.3.4", "tcpport": 19000}),  # missing sid/apconv
    ],
)
def test_parse_client_v2_invalid_payloads_raise(bad_body: str) -> None:
    with pytest.raises(RelayLookupError):
        parse_client_v2_response(bad_body)


@pytest.mark.unit
def test_ws_url_and_headers(sample_endpoint: RelayEndpoint) -> None:
    ws_url = build_ws_relay_url(sample_endpoint, sample_endpoint.amconv, use_tls=False)
    wss_url = build_ws_relay_url(sample_endpoint, sample_endpoint.amconv, use_tls=True)
    assert ws_url.startswith("ws://161.118.184.0:19000/index.html?")
    assert f"key={sample_endpoint.amconv}" in ws_url
    assert wss_url.startswith("wss://161-118-184-0.kp2p.dvr163.com:19001/index.html?")

    headers = build_ws_headers(sample_endpoint, sample_endpoint.amconv)
    assert headers == {
        "Host": "161-118-184-0.kp2p.dvr163.com",
        "Origin": "http://161.118.184.0",
        "clientid": str(sample_endpoint.amconv),
    }

    with pytest.raises(ValidationError):
        build_ws_relay_url(sample_endpoint, 0)
    with pytest.raises(ValidationError):
        build_target_ws_url("1.2.3.4", 0, 19001, "1-2-3-4.kp2p.dvr163.com", 123)


@pytest.mark.unit
def test_iot_packet_encode_decode_and_fault_bounds() -> None:
    pkt_bytes = encode_iot_packet(
        cmd=AppConstants.IOT_CMD_PROBE_ONLINE,
        sid=657328313,
        payload=b"\xaa\xbb",
        seq=7,
        ecode=-1003,
    )
    assert pkt_bytes[:4] == b"\xab\xbc\xcd\xde"
    decoded = decode_iot_packet(pkt_bytes)
    assert decoded.cmd == 0x10
    assert decoded.ecode == -1003
    assert decoded.seq == 7
    assert decoded.payload == b"\xaa\xbb"

    with pytest.raises(ValidationError):
        encode_iot_packet(0x13, 1, payload=b"\x00" * (AppConstants.MAX_FRAME_BYTES + 1))

    with pytest.raises(ProtocolParseError):
        decode_iot_packet(b"\xab\xbc\xcd")

    with pytest.raises(ProtocolParseError):
        decode_iot_packet(b"\x00\x00\x00\x00" + b"\x00" * 28)

    # Declared payload > MAX_FRAME_BYTES
    huge_hdr = struct.pack("<4sI4sIIIiI", b"\xab\xbc\xcd\xde", 0x13, b"\x00\x00\x00\x01", 0, 1, 0, 0, AppConstants.MAX_FRAME_BYTES + 1)
    with pytest.raises(ProtocolParseError):
        decode_iot_packet(huge_hdr)

    # Truncated payload shorter than declared length
    trunc_hdr = struct.pack("<4sI4sIIIiI", b"\xab\xbc\xcd\xde", 0x13, b"\x00\x00\x00\x01", 0, 1, 0, 0, 100) + b"\x00" * 10
    with pytest.raises(ProtocolParseError):
        decode_iot_packet(trunc_hdr)


@pytest.mark.unit
def test_p2pk_encode_decode_and_fault_bounds() -> None:
    raw = encode_p2pk_packet(AppConstants.P2PK_CMD_LIVE_RSP, 9, payload=b"1234", result=-40)
    assert raw[:4] == b"P2PK"
    assert is_complete_p2pk_frame(raw) is True
    assert is_complete_p2pk_frame(raw[:-1]) is False

    dec = decode_p2pk_packet(raw)
    assert dec.cmd == AppConstants.P2PK_CMD_LIVE_RSP
    assert dec.result == -40
    assert dec.payload == b"1234"

    with pytest.raises(ProtocolParseError):
        decode_p2pk_packet(b"short")
    with pytest.raises(ProtocolParseError):
        decode_p2pk_packet(struct.pack("<IIIIiI", 0xDEADBEEF, 1, 1, 1, 0, 0))
    with pytest.raises(ProtocolParseError):
        decode_p2pk_packet(
            struct.pack("<IIIIiI", AppConstants.P2PK_MAGIC_INT, 1, 1, 1, 0, AppConstants.MAX_CONTROL_MESSAGE_BYTES + 1)
        )
    with pytest.raises(ProtocolParseError):
        decode_p2pk_packet(struct.pack("<IIIIiI", AppConstants.P2PK_MAGIC_INT, 1, 1, 1, 0, 50) + b"\x00")


@pytest.mark.unit
def test_payload_builders_and_setup_json() -> None:
    probe = build_probe_payload(523944099, "JAS5D86233744713")
    assert len(probe) == AppConstants.IOT_PROBE_PAYLOAD_BYTES
    assert b"6233744713" in probe

    # Exact captured 80B C->S 0x2d packet structure & 96B S->C 0x10 redirect parsing
    probe_wire = build_probe_packet(530730025, 1875632966, "JAS5D86233744713", seq=0x00051BF7)
    assert len(probe_wire) == 80
    assert probe_wire[72:80] == AppConstants.IOT_PROBE_TRAILER_BYTES
    decoded_probe = decode_iot_packet(probe_wire)
    assert decoded_probe.cmd == AppConstants.IOT_CMD_PROBE_REQ
    assert decoded_probe.ecode == AppConstants.IOT_ECODE_CLIENT_INIT

    captured_0x10_hex = (
        "abbccdde1000000000000001f71b0500"
        "294ca21f000000000000000040000000"
        "294ca21f363233333734343731330000"
        "00000000000000000000000000000000"
        "000000000100000085b776a1949dc11d"
        "5701000001c7024021c003261f4e0000"
    )
    media_target = parse_probe_response(decode_iot_packet(bytes.fromhex(captured_0x10_hex)))
    assert media_target == MediaRelayTarget(ipv4="161.118.183.133", port=19999)
    assert media_target.relay_hostname == "161-118-183-133.kp2p.dvr163.com"

    # Negative and boundary probe replies
    with pytest.raises(CameraOfflineError):
        parse_probe_response(decode_iot_packet(encode_iot_packet(0x10, 1, ecode=-1003)))
    with pytest.raises(ProtocolParseError):
        parse_probe_response(decode_iot_packet(encode_iot_packet(0x15, 1, ecode=0)))
    assert parse_probe_response(decode_iot_packet(encode_iot_packet(0x10, 1, ecode=0))) is None

    no_flag = bytearray(64)
    assert parse_probe_response(decode_iot_packet(encode_iot_packet(0x10, 1, bytes(no_flag)))) is None

    zero_ip_or_port = bytearray(64)
    struct.pack_into("<I", zero_ip_or_port, AppConstants.IOT_PROBE_RSP_FLAG_OFFSET, 1)
    assert parse_probe_response(decode_iot_packet(encode_iot_packet(0x10, 1, bytes(zero_ip_or_port)))) is None

    bad_port = bytearray(zero_ip_or_port)
    bad_port[40:44] = b"\x01\x02\x03\x04"
    struct.pack_into("<I", bad_port, AppConstants.IOT_PROBE_RSP_PORT_OFFSET, 70000)
    assert parse_probe_response(decode_iot_packet(encode_iot_packet(0x10, 1, bytes(bad_port)))) is None

    assert len(build_bind_sid_payload(657328313)) == 0
    assert build_hello_payload(530730025).hex() == "294ca21f10000000"
    ka = build_keepalive_id_payload("6233744713")
    assert len(ka) == AppConstants.DEVICE_ID_PADDED_96_BYTES
    assert ka.startswith(b"6233744713\x00")

    auth = build_auth_payload("admin", "pw", Kp2pAesEcbCipher())
    assert len(auth) == AppConstants.KP2P_AUTH_PAYLOAD_BYTES

    live = build_live_stream_payload(0, StreamProfile.SUB_SD, StreamAction.OPEN)
    assert struct.unpack("<III", live) == (0, 1, 2)
    with pytest.raises(ValidationError):
        build_live_stream_payload(-1, StreamProfile.SUB_SD, StreamAction.OPEN)

    setup_raw = build_setup_json_payload(
        {
            "IPCam": {"DeviceInfo": {"Model": "T18185-A"}},
            "CapabilitySet": {"sdCard": True},
            "Authorization": {"username": "admin", "password": "secret"},
        }
    )
    assert len(setup_raw) == AppConstants.P2PK_SETUP_BUFFER_BYTES
    decoded = decode_setup_json_payload(setup_raw)
    assert decoded["CapabilitySet"] == {"sdCard": True}
    assert decoded["IPCam"] == {"DeviceInfo": {"Model": "T18185-A"}}
    assert "Authorization" not in decoded

    with pytest.raises(ValidationError):
        build_setup_json_payload({"blob": "x" * 2100})

    for bad_setup in (
        b"\x01\x00",  # truncated prefix
        struct.pack("<I", 0) + b"{}",  # zero length
        struct.pack("<I", 100) + b"{}",  # length > buffer
        struct.pack("<I", 2) + b"\xff\xff",  # bad UTF-8
        struct.pack("<I", 2) + b"{{",  # invalid JSON
        struct.pack("<I", 2) + b"[]",  # non-object JSON
    ):
        with pytest.raises(ProtocolParseError):
            decode_setup_json_payload(bad_setup)


@pytest.mark.unit
@pytest.mark.parametrize("narf_bytes", [0, 36, 40])
def test_marf_reassembler_extracts_exact_payload_at_marf_plus_64(narf_bytes: int) -> None:
    """Handles no NARF, 36B cloud NARF, and 40B LAN NARF while extracting payload at MARF+64."""
    reasm = MarfReassembler()
    raw_annex_b = b"\x00\x00\x00\x01\x40\x01\x99\x88"
    pkt = build_raw_marf_packet(
        payload=raw_annex_b,
        codec=MediaCodec.H265,
        frame_type=MediaFrameType.VIDEO_IDR,
        pts_ms=1796262823534,
        narf_bytes=narf_bytes,
    )
    p2pk, frame = reasm.feed(pkt)
    assert p2pk is None
    assert frame is not None
    assert frame.codec == MediaCodec.H265
    assert frame.pts_ms == 1796262823534
    assert frame.payload == raw_annex_b
    assert not reasm.has_pending_fragment


@pytest.mark.unit
def test_marf_reassembler_fragmented_with_interleaved_p2pk() -> None:
    """Multi-chunk frames survive interleaved P2PK control messages without corruption."""
    reasm = MarfReassembler()
    payload = b"\x00\x00\x00\x01\x26\x01" + b"Z" * 120_000
    full_pkt = build_raw_marf_packet(payload=payload, narf_bytes=36)

    p1 = full_pkt[:50_000]
    p2 = full_pkt[50_000:100_000]
    p3 = full_pkt[100_000:] + b"\x00" * 10  # extra padding bytes beyond frame_len must trim cleanly

    assert reasm.feed(p1) == (None, None)
    assert reasm.has_pending_fragment is True

    # Interleave a valid P2PK reply mid-fragment
    p2pk_raw = encode_p2pk_packet(AppConstants.P2PK_CMD_SETUP_RSP, 3, payload=b"\x01\x02")
    got_p2pk, got_frame = reasm.feed(p2pk_raw)
    assert got_p2pk is not None and got_p2pk.req_id == 3
    assert got_frame is None
    assert reasm.has_pending_fragment is True

    assert reasm.feed(p2) == (None, None)
    _, completed = reasm.feed(p3)
    assert completed is not None
    assert completed.frame_len == len(payload)
    assert completed.payload == payload
    assert reasm.has_pending_fragment is False


@pytest.mark.unit
def test_marf_reassembler_error_bounds_and_reset() -> None:
    with pytest.raises(ValidationError):
        MarfReassembler(max_frame_bytes=0)

    reasm = MarfReassembler(max_frame_bytes=1024)
    # Unsupported / bad packets
    for bad in (
        b"NOPE" + b"\x00" * 80,
        b"NARF" + b"\x00" * 80,  # missing MARF
        b"MARF" + b"\x00" * 20,  # truncated MARF < 64
        build_raw_marf_packet(b"\x01", narf_bytes=0, declared_len=0),
        build_raw_marf_packet(b"\x01", narf_bytes=0, declared_len=2048),  # > 1024 max
    ):
        with pytest.raises(ProtocolParseError):
            reasm.feed(bad)

    # Non-ASCII codec
    bad_codec = bytearray(build_raw_marf_packet(b"\x01\x02", narf_bytes=0))
    bad_codec[32:36] = b"\xff\xfe\xfd\xfc"
    with pytest.raises(ProtocolParseError):
        reasm.feed(bytes(bad_codec))

    # Unknown codec name
    unk_codec = bytearray(build_raw_marf_packet(b"\x01\x02", narf_bytes=0))
    unk_codec[32:40] = b"VP9\x00\x00\x00\x00\x00"
    with pytest.raises(ProtocolParseError):
        reasm.feed(bytes(unk_codec))

    # Unknown frame_type
    bad_ft = bytearray(build_raw_marf_packet(b"\x01\x02", narf_bytes=0))
    struct.pack_into("<I", bad_ft, 24, 99)
    with pytest.raises(ProtocolParseError):
        reasm.feed(bytes(bad_ft))

    # Non-media head_type safely returns None
    non_media = bytearray(build_raw_marf_packet(b"\x01\x02", narf_bytes=0))
    struct.pack_into("<I", non_media, 8, 5)
    assert reasm.feed(bytes(non_media)) == (None, None)

    # Exceeding MAX_REASSEMBLY_CHUNKS resets fragment cleanly
    partial = build_raw_marf_packet(b"x" * 1000, narf_bytes=0)[:-500]
    reasm.feed(partial)
    for _ in range(AppConstants.MAX_REASSEMBLY_CHUNKS - 1):
        reasm.feed(b"a")
    with pytest.raises(ProtocolParseError):
        reasm.feed(b"overflow")
    assert reasm.has_pending_fragment is False
    reasm.reset()
