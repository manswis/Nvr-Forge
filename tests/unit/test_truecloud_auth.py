"""Exhaustive unit tests for TrueCloudImporter, nonce signing, and AES-CBC decryption."""

from __future__ import annotations

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import AppConstants
from app.domain.errors import CloudAuthError, ValidationError
from app.services.http_client import HttpTransportError
from app.services.truecloud_auth import (
    TrueCloudImporter,
    compute_nonce_verify,
    decrypt_truecloud_device_password,
)


def _encrypt_monopoly_pw(plaintext: str, key: bytes) -> str:
    """Independent reference helper encrypting AES-128-CBC + PKCS7 like DeviceTool."""
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(AppConstants.TRUECLOUD_DEV_PW_AES_IV)).encryptor()
    raw = enc.update(padded) + enc.finalize()
    return base64.b64encode(raw).decode("ascii")


class FakeFormHttpClient:
    """Controllable FormHttpClient stub queueing HTTP responses or transport faults."""

    def __init__(self, routes: dict[str, tuple[int, str] | Exception]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        assert timeout_sec > 0
        self.calls.append(("GET", url, headers))
        return self._resolve(url)

    async def post_form(
        self,
        url: str,
        form_data: dict[str, str],
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        assert timeout_sec > 0
        self.calls.append(("POST", url, form_data))
        return self._resolve(url)

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

    def _resolve(self, url: str) -> tuple[int, str]:
        for needle, outcome in self.routes.items():
            if needle in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise AssertionError(f"Unexpected test URL: {url}")


@pytest.mark.unit
def test_compute_nonce_verify_and_validation() -> None:
    """Matches uppercase nonce/confusion/request concatenation + MD5 formula and rejects blanks."""
    sig = compute_nonce_verify("ab12", "Japass^2>.j", "user@example.com", "req99")
    expected = hashlib.md5(b"AB12USER@EXAMPLE.COMREQ99Japass^2>.j").hexdigest()
    assert sig == expected

    for args in (("", "salt", "u", "r"), ("n", "", "u", "r"), ("n", "salt", "u", "   ")):
        with pytest.raises(ValidationError):
            compute_nonce_verify(*args)


@pytest.mark.unit
def test_decrypt_truecloud_device_password_all_variants_and_failures() -> None:
    """Covers empty, non-monopoly, primary key, MD5 digest fallback, hex16 fallback, and bad inputs."""
    assert decrypt_truecloud_device_password("", "JAS5D86233744713", "1") == ""
    assert decrypt_truecloud_device_password("plainPW", "JAS5D86233744713", "0") == "plainPW"
    assert decrypt_truecloud_device_password("plainPW", "JAS5D86233744713", False) == "plainPW"

    # Primary JA*%abDef!EeHJa( key
    enc_primary = _encrypt_monopoly_pw("62)fa31b85", AppConstants.TRUECLOUD_DEV_PW_AES_KEY)
    assert decrypt_truecloud_device_password(enc_primary, "JAS5D86233744713", "1") == "62)fa31b85"

    # Raw 16-byte MD5 fallback key
    esee = "JAS5D86116915405"
    fb_digest = hashlib.md5(f"{esee}{AppConstants.TRUECLOUD_DEV_PW_FALLBACK_SALT}".encode()).digest()
    enc_fb1 = _encrypt_monopoly_pw("fbPass123", fb_digest)
    assert decrypt_truecloud_device_password(enc_fb1, esee, 1) == "fbPass123"

    # ASCII hex[:16] fallback key
    fb_hex16 = (
        hashlib.md5(f"{esee}{AppConstants.TRUECLOUD_DEV_PW_FALLBACK_SALT}".encode())
        .hexdigest()[:16]
        .encode("ascii")
    )
    enc_fb2 = _encrypt_monopoly_pw("hexKeyPw", fb_hex16)
    assert decrypt_truecloud_device_password(enc_fb2, esee, True) == "hexKeyPw"

    # Control chars inside plaintext rejected cleanly -> falls through to CloudAuthError
    enc_ctrl = _encrypt_monopoly_pw("bad\x01pw", AppConstants.TRUECLOUD_DEV_PW_AES_KEY)
    with pytest.raises(CloudAuthError):
        decrypt_truecloud_device_password(enc_ctrl, esee, "1")

    # Wrong key -> CloudAuthError
    enc_wrong = _encrypt_monopoly_pw("secret", b"0123456789ABCDEF")
    with pytest.raises(CloudAuthError):
        decrypt_truecloud_device_password(enc_wrong, esee, "1")

    # Bad Base64 & unaligned block length
    with pytest.raises(CloudAuthError, match="Invalid Base64"):
        decrypt_truecloud_device_password("not!valid!b64", esee, "1")
    with pytest.raises(CloudAuthError, match="block multiple"):
        decrypt_truecloud_device_password(base64.b64encode(b"short").decode(), esee, "1")


@pytest.mark.unit
async def test_truecloud_importer_discover_cameras_success_and_nested_data() -> None:
    """Proves full login_v2 -> list_v3 discovery decrypting both monopoly & plain cameras."""
    cam1_enc = _encrypt_monopoly_pw("62)fa31b85", AppConstants.TRUECLOUD_DEV_PW_AES_KEY)
    routes: dict[str, tuple[int, str] | Exception] = {
        "/message/nonce": (200, json.dumps({"nonce": "n987", "request_id": "req111"})),
        "/user/user": (
            200,
            json.dumps(
                {
                    "code": 0,
                    "data": {
                        "access_token": "tok_abc",
                        "refresh_token": "ref_xyz",
                        "esee_user": "u123",
                        "nickname": "Manoj",
                        "expires_in": "7200",
                    },
                }
            ),
        ),
        "/device/device": (
            200,
            json.dumps(
                {
                    "count": 2,
                    "list": [
                        {
                            "eseeid": "JAS5D86233744713",
                            "nickname": "Farm Gate",
                            "device_user": "admin",
                            "device_password": cam1_enc,
                            "monopoly": "1",
                            "channel_count": "1",
                            "devicetype": "4G-IPC",
                            "status": 1,
                        },
                        {
                            "eseeid": "6116915405",
                            "nickname": "",
                            "device_user": "",
                            "device_password": "open_pw",
                            "monopoly": False,
                            "channel_count": True,
                            "devicetype": "4G-IPC",
                            "status": "bad",
                        },
                    ],
                }
            ),
        ),
    }
    http = FakeFormHttpClient(routes)
    importer = TrueCloudImporter(http_client=http)
    cameras = await importer.discover_cameras("user@example.com", "MyAppPass!", phone_imei="imei-1")

    assert len(cameras) == 2
    assert cameras[0].numeric_id == "6233744713"
    assert cameras[0].device_password == "62)fa31b85"
    assert cameras[0].monopoly is True
    assert cameras[0].status == 1

    assert cameras[1].numeric_id == "6116915405"
    assert cameras[1].nickname == "6116915405"
    assert cameras[1].device_user == "admin"
    assert cameras[1].device_password == "open_pw"
    assert cameras[1].status == 0

    # Verify MD5 password hashing in POST payload (never plaintext password)
    post_call = next(c for c in http.calls if c[0] == "POST")
    assert post_call[2]["password"] == hashlib.md5(b"MyAppPass!").hexdigest()


@pytest.mark.unit
async def test_truecloud_importer_negative_and_malformed_paths() -> None:
    """Covers empty inputs, HTTP errors, JSON/API rejection codes, and malformed camera entries."""
    importer_unused = TrueCloudImporter(http_client=FakeFormHttpClient({}))
    with pytest.raises(ValidationError):
        await importer_unused.login("", "pw")
    with pytest.raises(ValidationError):
        await importer_unused.list_cameras("   ")

    # Network exceptions map cleanly to CloudAuthError
    net_fail = TrueCloudImporter(
        http_client=FakeFormHttpClient({"/message/nonce": HttpTransportError("timeout")})
    )
    with pytest.raises(CloudAuthError, match="nonce network failure"):
        await net_fail.fetch_nonce()

    net_fail_login = TrueCloudImporter(
        http_client=FakeFormHttpClient(
            {
                "/message/nonce": (200, '{"nonce":"n","request_id":"r"}'),
                "/user/user": HttpTransportError("reset"),
            }
        )
    )
    with pytest.raises(CloudAuthError, match="login network failure"):
        await net_fail_login.login("u", "p")

    net_fail_list = TrueCloudImporter(
        http_client=FakeFormHttpClient({"/device/device": HttpTransportError("reset")})
    )
    with pytest.raises(CloudAuthError, match="list_v3 network failure"):
        await net_fail_list.list_cameras("tok")

    # HTTP non-200, invalid JSON, non-dict JSON, API error code/error, missing required keys
    for bad_route in (
        (500, "err"),
        (200, "{broken"),
        (200, "[]"),
        (200, json.dumps({"code": 1001, "msg": "bad login"})),
        (200, json.dumps({"error": -5})),
        (200, json.dumps({"nonce": "n"})),  # missing request_id
    ):
        imp = TrueCloudImporter(http_client=FakeFormHttpClient({"/message/nonce": bad_route}))
        with pytest.raises(CloudAuthError):
            await imp.fetch_nonce()

    # Malformed list_v3 payloads
    for bad_list in (
        {"count": 0},
        {"list": ["not-a-dict"]},
        {"list": [{"eseeid": "bad_id"}]},
    ):
        imp = TrueCloudImporter(
            http_client=FakeFormHttpClient({"/device/device": (200, json.dumps(bad_list))})
        )
        with pytest.raises(CloudAuthError):
            await imp.list_cameras("tok")
