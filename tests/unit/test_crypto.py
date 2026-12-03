"""Exhaustive unit tests for Kp2pAesEcbCipher and credential field truncation."""

from __future__ import annotations

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.services.kp2p.crypto import Kp2pAesEcbCipher


@pytest.mark.unit
def test_aes_ecb_matches_trueview_pcap_frame_1834_vector() -> None:
    """Username 'admin' encrypts byte-for-byte identically to trueview.pcapng Frame 1834."""
    cipher = Kp2pAesEcbCipher(AppConstants.KP2P_AES_KEY)
    expected_hex = "c85f111a922abe0691cc43859ab119f3998a2144ca6a3e9306197b414157bbbd"
    assert cipher.encrypt_zero_padded_32("admin").hex() == expected_hex


@pytest.mark.unit
@pytest.mark.parametrize(
    "value",
    [
        "",
        "a",
        "exact_31_bytes_credential_value",
        "over_31_bytes_string_that_must_truncate_cleanly_at_31",
        "🔑" * 10,  # 40-byte multi-byte UTF-8 emojis: must not split mid-codepoint!
    ],
)
def test_aes_ecb_field_boundaries_always_return_32_bytes(value: str) -> None:
    """Empty, 31-byte, oversized ASCII, and multi-byte UTF-8 credentials always produce 32 B."""
    cipher = Kp2pAesEcbCipher()
    block = cipher.encrypt_zero_padded_32(value)
    assert len(block) == AppConstants.KP2P_AUTH_FIELD_BYTES


@pytest.mark.unit
def test_aes_ecb_truncates_utf8_equivalently_to_31_byte_prefix() -> None:
    """Multi-byte boundary truncation produces same ciphertext as manually sliced valid UTF-8."""
    cipher = Kp2pAesEcbCipher()
    raw_value = "a" * 29 + "€"  # 29 + 3 = 32 UTF-8 bytes -> trims euro sign cleanly to 29 'a's
    assert cipher.encrypt_zero_padded_32(raw_value) == cipher.encrypt_zero_padded_32("a" * 29)


@pytest.mark.unit
@pytest.mark.parametrize("bad_key", [b"", b"short", b"17_bytes_long_key"])
def test_aes_ecb_invalid_key_length_raises_validation_error(bad_key: bytes) -> None:
    """Non-16-byte AES keys must fail loudly in constructor."""
    with pytest.raises(ValidationError):
        Kp2pAesEcbCipher(bad_key)


@pytest.mark.unit
def test_aes_ecb_non_string_input_raises_validation_error() -> None:
    """Non-string credential inputs fail safely."""
    cipher = Kp2pAesEcbCipher()
    with pytest.raises(ValidationError):
        cipher.encrypt_zero_padded_32(12345)  # type: ignore[arg-type]
