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
    calc_device_password,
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
def test_calc_device_password_all_eseeid_and_seed_paths() -> None:
    """Covers standard/special/prefixed IDs, AES-CBC seed unwrap, and negative failure paths."""
    salt = AppConstants.TRUECLOUD_CONNECT_CONFUSED_SALT

    # 10-digit standard EseeID + 6-char seed
    assert calc_device_password("6233744713", "ab1234") == hashlib.md5(
        f"6233744713ab1234{salt}".encode()
    ).hexdigest()

    # 9-digit standard EseeID gets left-padded with "0"
    assert calc_device_password("123456789", "ab1234") == hashlib.md5(
        f"0123456789ab1234{salt}".encode()
    ).hexdigest()

    # Special zs-prefixed EseeID kept intact (not truncated to 10 chars)
    assert calc_device_password("zs6233744713", "ab1234") == hashlib.md5(
        f"zs6233744713ab1234{salt}".encode()
    ).hexdigest()

    # Non-numeric prefixed EseeID uses first 10 chars matching DeviceTool.calcDevicePassword
    assert calc_device_password("JAS5D86233744713", "ab1234") == hashlib.md5(
        f"JAS5D86233ab1234{salt}".encode()
    ).hexdigest()

    # Non-6-char AES-128-CBC encrypted seed gets decrypted before MD5
    enc_seed = _encrypt_monopoly_pw("ab1234", AppConstants.TRUECLOUD_DEV_PW_AES_KEY)
    assert calc_device_password("6233744713", enc_seed) == hashlib.md5(
        f"6233744713ab1234{salt}".encode()
    ).hexdigest()

    # Negative validation: short esee_id or empty seed
    with pytest.raises(ValidationError):
        calc_device_password("12345678", "ab1234")
    with pytest.raises(ValidationError):
        calc_device_password("6233744713", "")

    # Negative AES unwrap: invalid Base64, non-block length, wrong key, control chars, empty decoded
    with pytest.raises(CloudAuthError, match="Invalid Base64"):
        calc_device_password("6233744713", "not!valid!b64")
    with pytest.raises(CloudAuthError, match="block multiple"):
        calc_device_password("6233744713", base64.b64encode(b"short").decode())
    with pytest.raises(CloudAuthError, match="Unable to decrypt"):
        calc_device_password(
            "6233744713", _encrypt_monopoly_pw("ab1234", b"0123456789ABCDEF")
        )
    with pytest.raises(CloudAuthError, match="invalid characters"):
        calc_device_password(
            "6233744713",
            _encrypt_monopoly_pw("bad\x01pw", AppConstants.TRUECLOUD_DEV_PW_AES_KEY),
        )
    with pytest.raises(CloudAuthError, match="invalid characters"):
        calc_device_password(
            "6233744713",
            _encrypt_monopoly_pw("", AppConstants.TRUECLOUD_DEV_PW_AES_KEY),
        )


@pytest.mark.unit
def test_decrypt_truecloud_device_password_all_variants() -> None:
    """Mirrors DeviceListManager monopoly rules: 6-char seed derivation vs verbatim passwords."""
    salt = AppConstants.TRUECLOUD_CONNECT_CONFUSED_SALT

    assert decrypt_truecloud_device_password("", "JAS5D86233744713", "1") == ""
    assert decrypt_truecloud_device_password("plainPW", "JAS5D86233744713", "0") == "plainPW"
    assert decrypt_truecloud_device_password("123456", "JAS5D86233744713", False) == "123456"

    # Monopoly 10-char DeviceTool.getRandomPassword value returned verbatim (no Base64 error)
    assert (
        decrypt_truecloud_device_password(
            "62)fa31b85", "6233744713", "1", serial_id="JAS5D86233744713"
        )
        == "62)fa31b85"
    )

    # Monopoly 6-char seed with empty or non-exempt serial derives MD5 password
    expected_md5 = hashlib.md5(f"6233744713654321{salt}".encode()).hexdigest()
    assert decrypt_truecloud_device_password("654321", "6233744713", "1") == expected_md5
    assert (
        decrypt_truecloud_device_password("654321", "6233744713", True, serial_id="JAS5D86233744713")
        == expected_md5
    )

    # Exempt serial prefixes (JAN / JAD / JAT) keep 6-char password verbatim
    for exempt_serial in ("JAN12345", "JAD99999", "JAT00001"):
        assert (
            decrypt_truecloud_device_password("654321", "6233744713", "1", serial_id=exempt_serial)
            == "654321"
        )


@pytest.mark.unit
async def test_truecloud_importer_discover_cameras_success_and_nested_data() -> None:
    """Proves full login_v2 -> list_v3 discovery for verbatim, 6-char seed, and plain cameras."""
    salt = AppConstants.TRUECLOUD_CONNECT_CONFUSED_SALT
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
                    "count": 3,
                    "list": [
                        {
                            "eseeid": "6233744713",
                            "serial_id": "JAS5D86233744713",
                            "nickname": "Farm Gate",
                            "device_user": "admin",
                            "device_password": "62)fa31b85",
                            "monopoly": "1",
                            "channel_count": "1",
                            "devicetype": "4G-IPC",
                            "status": 1,
                        },
                        {
                            "eseeid": "6116915405",
                            "serial_id": "JAS5D86116915405",
                            "nickname": "Seed Cam",
                            "device_user": "admin",
                            "device_password": "654321",
                            "monopoly": "1",
                            "channel_count": 1,
                            "devicetype": None,
                            "status": 0,
                        },
                        {
                            "eseeid": "6116915406",
                            "nickname": "",
                            "device_user": "",
                            "device_password": None,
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

    assert len(cameras) == 3
    assert cameras[0].numeric_id == "6233744713"
    assert cameras[0].device_password == "62)fa31b85"
    assert cameras[0].monopoly is True
    assert cameras[0].status == 1

    assert cameras[1].numeric_id == "6116915405"
    expected_seed_pw = hashlib.md5(f"6116915405654321{salt}".encode()).hexdigest()
    assert cameras[1].device_password == expected_seed_pw
    assert cameras[1].device_type == ""

    assert cameras[2].numeric_id == "6116915406"
    assert cameras[2].nickname == "6116915406"
    assert cameras[2].device_user == "admin"
    assert cameras[2].device_password == ""
    assert cameras[2].status == 0

    # Verify MD5 password hashing in POST payload (never plaintext password) and integer share flag
    post_call = next(c for c in http.calls if c[0] == "POST")
    assert post_call[2]["password"] == hashlib.md5(b"MyAppPass!").hexdigest()
    list_call = next(c for c in http.calls if "/device/device" in c[1])
    assert f"share={AppConstants.TRUECLOUD_LIST_INCLUDE_SHARED}" in list_call[1]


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
