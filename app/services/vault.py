"""AES-256-GCM credential encryption vault and master-key lifecycle helpers.

Architectural Layer: Security Infrastructure Adapter implementing SecretVault.
Security Invariant: Master key files are created with strict 0600 permissions.
"""

from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import AppConstants
from app.domain.errors import VaultError

_HEX_KEY_CHARS = 64


def decode_master_key_material(raw: str) -> bytes:
    """Decode a 32-byte AES-256 master key from 64-char hex or URL-safe Base64."""
    stripped = raw.strip()
    if not stripped:
        raise VaultError("Master key material must not be empty")

    if len(stripped) == _HEX_KEY_CHARS:
        try:
            key = bytes.fromhex(stripped)
        except ValueError:
            key = b""
        if len(key) == AppConstants.VAULT_KEY_BYTES:
            return key

    try:
        decoded = base64.urlsafe_b64decode(stripped)
    except (binascii.Error, ValueError) as exc:
        raise VaultError("Malformed master key encoding") from exc

    if len(decoded) != AppConstants.VAULT_KEY_BYTES:
        raise VaultError(
            f"Master key must decode to {AppConstants.VAULT_KEY_BYTES} bytes, got {len(decoded)}"
        )
    return decoded


def load_or_create_master_key(
    data_dir: Path,
    env_master_key: str | None = None,
) -> bytes:
    """Load master key from ``env_master_key`` or ``data_dir/.master.key`` (mode 0600)."""
    if env_master_key is not None and env_master_key.strip():
        return decode_master_key_material(env_master_key)

    key_path = data_dir / AppConstants.VAULT_MASTER_KEY_FILENAME
    if key_path.exists():
        return decode_master_key_material(key_path.read_text(encoding="utf-8"))

    data_dir.mkdir(parents=True, exist_ok=True)
    generated = os.urandom(AppConstants.VAULT_KEY_BYTES)
    encoded = base64.urlsafe_b64encode(generated).decode("ascii")
    fd = os.open(
        key_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        AppConstants.SECRET_FILE_MODE,
    )
    try:
        os.write(fd, (encoded + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(key_path, AppConstants.SECRET_FILE_MODE)
    return generated


def mask_secret(value: str | None) -> str:
    """Return fixed masked glyph for non-empty secret strings."""
    if not value:
        return ""
    return AppConstants.VAULT_MASKED_DISPLAY


class AesGcmVault:
    """Authenticated AES-256-GCM symmetric cipher implementing Domain SecretVault."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != AppConstants.VAULT_KEY_BYTES:
            raise VaultError(
                f"AesGcmVault requires {AppConstants.VAULT_KEY_BYTES}-byte key, got {len(master_key)}"
            )
        self._aesgcm = AESGCM(master_key)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt UTF-8 plaintext into a versioned authenticated token (``v1:...``)."""
        if not isinstance(plaintext, str):
            raise VaultError("Vault plaintext must be a string")
        nonce = os.urandom(AppConstants.VAULT_NONCE_BYTES)
        sealed = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
        token_b64 = base64.urlsafe_b64encode(nonce + sealed).decode("ascii")
        return f"{AppConstants.VAULT_VERSION_PREFIX}{token_b64}"

    def decrypt(self, ciphertext: str) -> str:
        """Verify and decrypt a versioned ``v1:`` AES-256-GCM vault token."""
        if not isinstance(ciphertext, str) or not ciphertext.startswith(
            AppConstants.VAULT_VERSION_PREFIX
        ):
            raise VaultError("Unsupported or malformed vault token prefix")

        encoded = ciphertext[len(AppConstants.VAULT_VERSION_PREFIX) :]
        try:
            raw = base64.urlsafe_b64decode(encoded)
        except (binascii.Error, ValueError) as exc:
            raise VaultError("Invalid Base64 inside vault token") from exc

        min_bytes = AppConstants.VAULT_NONCE_BYTES + AppConstants.VAULT_TAG_BYTES
        if len(raw) < min_bytes:
            raise VaultError("Truncated vault ciphertext token")

        nonce = raw[: AppConstants.VAULT_NONCE_BYTES]
        payload = raw[AppConstants.VAULT_NONCE_BYTES :]
        try:
            plain_bytes = self._aesgcm.decrypt(nonce, payload, None)
        except InvalidTag as exc:
            raise VaultError("Vault authentication tag verification failed") from exc

        try:
            return plain_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VaultError("Decrypted vault bytes are not valid UTF-8") from exc
