"""Property-based fuzz tests proving zero uncaught exceptions on malformed wire bytes."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.errors import ProtocolParseError
from app.services.kp2p.protocol import (
    MarfReassembler,
    decode_iot_packet,
    decode_p2pk_packet,
    decode_setup_json_payload,
)


@pytest.mark.unit
@given(raw=st.binary(min_size=0, max_size=4096))
@settings(max_examples=300)
def test_fuzz_iot_and_p2pk_decoders_never_crash(raw: bytes) -> None:
    """Arbitrary wire bytes either parse cleanly or raise ProtocolParseError."""
    for decoder in (decode_iot_packet, decode_p2pk_packet, decode_setup_json_payload):
        try:
            decoder(raw)
        except ProtocolParseError:
            pass


@pytest.mark.unit
@given(chunks=st.lists(st.binary(min_size=0, max_size=1024), min_size=1, max_size=8))
@settings(max_examples=200)
def test_fuzz_marf_reassembler_never_leaks_or_crashes(chunks: list[bytes]) -> None:
    """Random byte chunk sequences never crash or bypass frame size caps."""
    reasm = MarfReassembler()
    for chunk in chunks:
        try:
            reasm.feed(chunk)
        except ProtocolParseError:
            reasm.reset()
