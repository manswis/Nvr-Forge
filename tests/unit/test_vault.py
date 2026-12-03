"""Exhaustive unit tests for AES-256-GCM SecretVault, master key loading, and masking."""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import AppConstants
from app.domain.errors import VaultError
from app.services.vault import (
    AesGcmVault,
    decode_master_key_material,
    load_or_create_master_key,
    mask_secret,
)


@pytest.mark.unit
def test_decode_master_key_material_hex_b64_and_invalid() -> None:
    """Accepts 64-char hex or URL-safe Base64 32-byte keys; rejects blank/corrupt lengths."""
    raw_key = bytes(range(32))
    assert decode_master_key_material(raw_key.hex()) == raw_key
    assert decode_master_key_material(base64.urlsafe_b64encode(raw_key).decode()) == raw_key

    # 64-char non-hex string fails both hex and 32-byte b64 decode
    with pytest.raises(VaultError):
        decode_master_key_material("Z" * 64)

    for bad in ("", "   ", "not!b64!!", base64.urlsafe_b64encode(b"too_short").decode()):
        with pytest.raises(VaultError):
            decode_master_key_material(bad)


@pytest.mark.unit
def test_load_or_create_master_key_env_and_disk_0600(tmp_path: Path) -> None:
    """Uses env override directly or persists new 0600 .master.key cleanly on internal disk."""
    env_key = os.urandom(32)
    assert load_or_create_master_key(tmp_path, env_key.hex()) == env_key
    assert not (tmp_path / AppConstants.VAULT_MASTER_KEY_FILENAME).exists()

    generated = load_or_create_master_key(tmp_path, None)
    assert len(generated) == 32
    key_file = tmp_path / AppConstants.VAULT_MASTER_KEY_FILENAME
    assert key_file.exists()
    mode = stat.S_IMODE(key_file.stat().st_mode)
    assert mode == 0o600

    # Reloading existing disk file yields exact same key
    reloaded = load_or_create_master_key(tmp_path, "   ")
    assert reloaded == generated


@pytest.mark.unit
def test_aes_gcm_vault_roundtrip_uniqueness_and_tamper_detection() -> None:
    """Enforces randomized nonces, UTF-8 preservation, wrong-key/tamper rejection, and length checks."""
    key = os.urandom(32)
    vault = AesGcmVault(key)

    for plain in ("", "62)fa31b85", "unicode-pw-🔐-हिंदी"):
        t1 = vault.encrypt(plain)
        t2 = vault.encrypt(plain)
        assert t1.startswith(AppConstants.VAULT_VERSION_PREFIX)
        assert t1 != t2  # Random 96-bit nonce per call
        assert vault.decrypt(t1) == plain
        assert vault.decrypt(t2) == plain

    # Wrong key size
    with pytest.raises(VaultError):
        AesGcmVault(b"short")

    # Non-string plaintext or token
    with pytest.raises(VaultError):
        vault.encrypt(None)  # type: ignore[arg-type]
    with pytest.raises(VaultError):
        vault.decrypt(123)  # type: ignore[arg-type]
    with pytest.raises(VaultError, match="prefix"):
        vault.decrypt("v2:abc")
    with pytest.raises(VaultError, match="Invalid Base64"):
        vault.decrypt("v1:not!valid!b64")
    with pytest.raises(VaultError, match="Truncated"):
        vault.decrypt("v1:" + base64.urlsafe_b64encode(b"short").decode())

    # Bit-flipped ciphertext rejected by GCM tag
    tok = vault.encrypt("secret")
    raw = bytearray(base64.urlsafe_b64decode(tok[3:]))
    raw[-1] ^= 0xFF
    tampered = "v1:" + base64.urlsafe_b64encode(bytes(raw)).decode()
    with pytest.raises(VaultError, match="authentication tag"):
        vault.decrypt(tampered)

    # Wrong key fails tag verification
    other_vault = AesGcmVault(os.urandom(32))
    with pytest.raises(VaultError, match="authentication tag"):
        other_vault.decrypt(tok)

    # Valid AES-GCM ciphertext containing invalid UTF-8 bytes fails cleanly
    nonce = os.urandom(12)
    bad_utf8_ct = AESGCM(key).encrypt(nonce, b"\xff\xfe\xfd", None)
    bad_utf8_tok = "v1:" + base64.urlsafe_b64encode(nonce + bad_utf8_ct).decode()
    with pytest.raises(VaultError, match="not valid UTF-8"):
        vault.decrypt(bad_utf8_tok)


@pytest.mark.unit
def test_mask_secret_helper() -> None:
    """Masks non-empty secrets while keeping None/empty explicitly blank."""
    assert mask_secret(None) == ""
    assert mask_secret("") == ""
    assert mask_secret("62)fa31b85") == AppConstants.VAULT_MASKED_DISPLAY
