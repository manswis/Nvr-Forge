"""Isolated one-time TrueCloud OpenAPI client and camera password decryptor.

Architectural Layer: Application Service (depends on FormHttpClient & AppConstants).
Security Invariant: User cloud credentials and tokens are ephemeral and never persisted.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from http import HTTPStatus
from urllib.parse import urlencode

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import AppConstants
from app.domain.errors import CloudAuthError, ValidationError
from app.domain.interfaces import FormHttpClient
from app.domain.models import DiscoveredCamera, TrueCloudSession
from app.services.http_client import HttpTransportError, UrllibFormHttpClient
from app.services.kp2p.protocol import normalize_device_id

_ASCII_PRINTABLE_MIN_ORD = 32


def compute_nonce_verify(
    nonce: str,
    verify_salt: str,
    confusion_id: str,
    request_id: str,
) -> str:
    """Compute the NonceInterceptor ``verify`` MD5 hex digest.

    Mirrors ``EncryptionUtil.encodeWithKey(-1, NONCE, USER, REQUEST_ID, KEY)``: libencrypt
    concatenates the array in order (the key index -1 suppresses its built-in key insert),
    then hex-encodes ``md5`` of that string.
    """
    if not nonce.strip() or not verify_salt or not request_id.strip():
        raise ValidationError("nonce, verify_salt, and request_id must be non-empty")
    material = f"{nonce.upper()}{confusion_id.upper()}{request_id.upper()}{verify_salt}"
    return hashlib.md5(material.encode("utf-8")).hexdigest()


def _candidate_device_keys(esee_id: str) -> tuple[bytes, ...]:
    """Return ordered 16-byte AES-128-CBC keys extracted from DeviceTool.calcDevicePassword."""
    md5_digest = hashlib.md5(
        f"{esee_id}{AppConstants.TRUECLOUD_DEV_PW_FALLBACK_SALT}".encode()
    ).digest()
    md5_hex_16 = hashlib.md5(
        f"{esee_id}{AppConstants.TRUECLOUD_DEV_PW_FALLBACK_SALT}".encode()
    ).hexdigest()[: AppConstants.TRUECLOUD_AES_BLOCK_BYTES].encode("ascii")
    return (AppConstants.TRUECLOUD_DEV_PW_AES_KEY, md5_digest, md5_hex_16)


def _try_aes_cbc_unpad(ciphertext: bytes, key: bytes, iv: bytes) -> str | None:
    """Attempt AES-128-CBC decryption + PKCS7 unpadding returning valid UTF-8 or None."""
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(AppConstants.TRUECLOUD_AES_BLOCK_BITS).unpadder()
    try:
        plain_bytes = unpadder.update(padded) + unpadder.finalize()
        decoded = plain_bytes.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if any(ord(ch) < _ASCII_PRINTABLE_MIN_ORD for ch in decoded):
        return None
    return decoded


def decrypt_truecloud_device_password(
    raw_password: str,
    esee_id: str,
    monopoly: object,
) -> str:
    """Decrypt ``device_password`` returned by TrueCloud ``list_v3`` into KP2P credential."""
    if not raw_password:
        return ""
    is_monopoly = (monopoly is True) or (str(monopoly).strip().lower() in ("1", "true"))
    if not is_monopoly:
        return raw_password

    try:
        ciphertext = base64.b64decode(raw_password, validate=True)
    except binascii.Error as exc:
        raise CloudAuthError("Invalid Base64 encrypted device password") from exc

    if not ciphertext or len(ciphertext) % AppConstants.TRUECLOUD_AES_BLOCK_BYTES != 0:
        raise CloudAuthError("Encrypted device password length is not a valid AES block multiple")

    for candidate_key in _candidate_device_keys(esee_id):
        result = _try_aes_cbc_unpad(ciphertext, candidate_key, AppConstants.TRUECLOUD_DEV_PW_AES_IV)
        if result is not None:
            return result

    raise CloudAuthError("Unable to decrypt TrueCloud monopoly device password")


def _extract_payload_dict(status: int, body: str, operation: str) -> dict[str, object]:
    """Decode and validate JSON object response from TrueCloud OpenAPI."""
    if status != HTTPStatus.OK:
        snippet = body.strip().replace("\n", " ")[:200]
        raise CloudAuthError(f"TrueCloud {operation} returned HTTP {status}: {snippet}")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise CloudAuthError(f"Malformed JSON from TrueCloud {operation}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CloudAuthError(f"Expected JSON object from TrueCloud {operation}")

    # TrueCloud endpoints sometimes signal errors in error/code while returning HTTP 200.
    err_code = parsed.get("code")
    if not isinstance(err_code, bool) and isinstance(err_code, int) and err_code not in (
        0,
        HTTPStatus.OK,
    ):
        err_msg = str(parsed.get("msg") or parsed.get("message") or "request rejected")
        raise CloudAuthError(f"TrueCloud {operation} rejected (code={err_code}): {err_msg}")
    err_val = parsed.get("error")
    if not isinstance(err_val, bool) and isinstance(err_val, int) and err_val != 0:
        raise CloudAuthError(f"TrueCloud {operation} rejected (error={err_val})")

    nested = parsed.get("data")
    if isinstance(nested, dict):
        return nested
    return parsed


def _require_non_empty_str(obj: dict[str, object], key: str, context: str) -> str:
    """Extract required non-empty string field or raise CloudAuthError."""
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise CloudAuthError(f"Missing required field {key!r} in TrueCloud {context}")
    return val.strip()


def _parse_int_field(obj: dict[str, object], key: str, default: int = 0) -> int:
    """Safely coerce optional int/numeric string field without throwing TypeError."""
    raw = obj.get(key, default)
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        return int(raw.strip())
    return default


class TrueCloudImporter:
    """Isolated client importing bound cameras from TrueCloud OpenAPI into NVR-Forge."""

    def __init__(
        self,
        http_client: FormHttpClient | None = None,
        base_url: str = AppConstants.TRUECLOUD_BASE_URL,
    ) -> None:
        self._http = http_client or UrllibFormHttpClient()
        self._base_url = base_url.rstrip("/")

    async def fetch_nonce(self) -> tuple[str, str]:
        """Request fresh server nonce and request_id from ``GET /nonce?method=get``."""
        url = f"{self._base_url}{AppConstants.TRUECLOUD_NONCE_PATH}?method=get"
        try:
            status, body = await self._http.get_json(
                url=url,
                headers={"Connection": "close"},
                timeout_sec=AppConstants.TRUECLOUD_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError as exc:
            raise CloudAuthError(f"TrueCloud nonce network failure: {exc}") from exc

        payload = _extract_payload_dict(status, body, "nonce")
        nonce = _require_non_empty_str(payload, "nonce", "nonce")
        request_id = _require_non_empty_str(payload, "request_id", "nonce")
        return nonce, request_id

    async def login(
        self,
        account: str,
        password: str,
        phone_imei: str | None = None,
    ) -> TrueCloudSession:
        """Authenticate against ``POST /user/user`` and return ephemeral access session."""
        clean_account = account.strip()
        if not clean_account or not password:
            raise ValidationError("TrueCloud account and password must be non-empty")

        nonce, request_id = await self.fetch_nonce()
        verify = compute_nonce_verify(
            nonce=nonce,
            verify_salt=AppConstants.TRUECLOUD_VERIFY_SALT,
            confusion_id=clean_account,
            request_id=request_id,
        )
        form_data = {
            "method": "login_v2",
            "user": clean_account,
            "password": hashlib.md5(password.encode("utf-8")).hexdigest(),
            "real_bundle": AppConstants.TRUECLOUD_APP_BUNDLE,
            "phone_imei": phone_imei or str(uuid.uuid4()),
            "phone_type": AppConstants.TRUECLOUD_PHONE_TYPE,
            "request_id": request_id,
            "verify": verify,
        }
        url = (
            f"{self._base_url}{AppConstants.TRUECLOUD_USER_PATH}"
            f"?{urlencode({'app_bundle': AppConstants.TRUECLOUD_APP_BUNDLE})}"
        )
        try:
            status, body = await self._http.post_form(
                url=url,
                form_data=form_data,
                headers={"Connection": "close"},
                timeout_sec=AppConstants.TRUECLOUD_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError as exc:
            raise CloudAuthError(f"TrueCloud login network failure: {exc}") from exc

        payload = _extract_payload_dict(status, body, "login_v2")
        access_token = _require_non_empty_str(payload, "access_token", "login_v2")
        return TrueCloudSession(
            access_token=access_token,
            refresh_token=str(payload.get("refresh_token", "")),
            esee_user=str(payload.get("esee_user", clean_account)),
            nickname=str(payload.get("nickname", "")),
            expires_in=_parse_int_field(payload, "expires_in", 0),
        )

    async def list_cameras(self, access_token: str) -> list[DiscoveredCamera]:
        """Fetch bound camera list from ``GET /device/device`` and decrypt credentials."""
        clean_token = access_token.strip()
        if not clean_token:
            raise ValidationError("TrueCloud access_token must be non-empty")

        query = urlencode(
            {
                "access_token": clean_token,
                "no_status": "",
                "method": "list_v3",
                "share": "",
                "app_bundle": AppConstants.TRUECLOUD_APP_BUNDLE,
            }
        )
        url = f"{self._base_url}{AppConstants.TRUECLOUD_DEVICE_PATH}?{query}"
        try:
            status, body = await self._http.get_json(
                url=url,
                headers={"Connection": "close"},
                timeout_sec=AppConstants.TRUECLOUD_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError as exc:
            raise CloudAuthError(f"TrueCloud list_v3 network failure: {exc}") from exc

        payload = _extract_payload_dict(status, body, "list_v3")
        raw_list = payload.get("list")
        if not isinstance(raw_list, list):
            raise CloudAuthError("Missing 'list' array in TrueCloud list_v3 response")

        cameras: list[DiscoveredCamera] = []
        for entry in raw_list:
            if not isinstance(entry, dict):
                raise CloudAuthError("Invalid non-object camera entry in TrueCloud list_v3")
            cameras.append(self._parse_camera_entry(entry))
        return cameras

    def _parse_camera_entry(self, entry: dict[str, object]) -> DiscoveredCamera:
        """Convert one ``list_v3`` device JSON dictionary into a DiscoveredCamera."""
        esee_id = _require_non_empty_str(entry, "eseeid", "list_v3")
        try:
            numeric_id = normalize_device_id(esee_id)
        except ValidationError as exc:
            raise CloudAuthError(f"Invalid eseeid in list_v3 response: {esee_id!r}") from exc

        monopoly_raw = entry.get("monopoly", "0")
        raw_pw = str(entry.get("device_password", ""))
        decrypted_pw = decrypt_truecloud_device_password(raw_pw, esee_id, monopoly_raw)
        is_monopoly = (monopoly_raw is True) or (str(monopoly_raw).strip().lower() in ("1", "true"))

        return DiscoveredCamera(
            esee_id=esee_id,
            numeric_id=numeric_id,
            nickname=str(entry.get("nickname") or numeric_id),
            device_user=str(entry.get("device_user") or "admin"),
            device_password=decrypted_pw,
            channel_count=max(1, _parse_int_field(entry, "channel_count", 1)),
            device_type=str(entry.get("devicetype", "")),
            status=_parse_int_field(entry, "status", 0),
            monopoly=is_monopoly,
        )

    async def discover_cameras(
        self,
        account: str,
        password: str,
        phone_imei: str | None = None,
    ) -> list[DiscoveredCamera]:
        """Log in transiently and return bound cameras with decrypted KP2P device passwords."""
        session = await self.login(account, password, phone_imei=phone_imei)
        return await self.list_cameras(session.access_token)
