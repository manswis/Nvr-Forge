"""Cryptographic adapters for KP2P device authentication.

Architectural Layer: Infrastructure Adapter implementing domain BlockCipher.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import AppConstants
from app.domain.errors import ValidationError


def _truncate_utf8_bytes(value: str, max_bytes: int) -> bytes:
    """Encode ``value`` to UTF-8 and truncate cleanly on character boundaries."""
    raw = value.encode("utf-8")
    if len(raw) <= max_bytes:
        return raw
    # Walk backward until trailing continuation bytes form valid UTF-8.
    trimmed = raw[:max_bytes]
    while trimmed:
        try:
            trimmed.decode("utf-8")
            return trimmed
        except UnicodeDecodeError:
            trimmed = trimmed[:-1]
    return b""  # pragma: no cover


class Kp2pAesEcbCipher:
    """AES-128-ECB (NoPadding) cipher for 32-byte zero-padded KP2P login fields."""

    def __init__(self, key: bytes = AppConstants.KP2P_AES_KEY) -> None:
        """Initialize cipher with a validated 16-byte AES-128 key."""
        if len(key) != 16:
            raise ValidationError(f"KP2P AES-128 key must be 16 bytes, got {len(key)}")
        self._key = key

    def encrypt_zero_padded_32(self, value: str) -> bytes:
        """Pad ``value`` (max 31 UTF-8 bytes) with NUL bytes to 32 B and encrypt."""
        if not isinstance(value, str):
            raise ValidationError("Credential field must be a string")
        encoded = _truncate_utf8_bytes(value, AppConstants.KP2P_AUTH_MAX_TEXT_BYTES)
        block = encoded.ljust(AppConstants.KP2P_AUTH_FIELD_BYTES, b"\x00")
        encryptor = Cipher(algorithms.AES(self._key), modes.ECB()).encryptor()
        return encryptor.update(block) + encryptor.finalize()
