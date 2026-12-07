"""Exhaustive unit tests for pure IPCam allowlist sanitizer and PII hygiene scanner."""

from __future__ import annotations

import pytest

from app.config import AppConstants
from app.domain.errors import ValidationError
from app.domain.ipcam_sanitizer import (
    build_fixture_filename,
    sanitize_ipcam_payload,
    scan_fixture_hygiene,
)


@pytest.mark.unit
def test_sanitize_preserves_safe_allowlisted_fields_and_versions() -> None:
    """Allowlisted enums, scalars, -70 replies, empty strings, and 4-part FW versions pass."""
    raw: dict[str, object] = {
        "Model": "C3-Q-APS-4G",
        "FWVersion": "4.6.24.5",
        "Version": "2.1.0",
        "Method": "get",
        "NetworkMode": "Lte",
        "SupportedModes": ["auto", "ir", "fullcolor"],
        "Options": ("a", "b"),
        "Volume": 80,
        "Ratio": 1.5,
        "Enabled": True,
        "Optional": None,
        "BlankField": "",
        "ID": 0,
        "AlreadyRedacted": AppConstants.HW_FIXTURE_PLACEHOLDER_MAC,
        "UnsupportedNode": {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE},
        "TimeDisplay": "18:30:00",
    }

    sanitized = sanitize_ipcam_payload(raw)
    assert isinstance(sanitized, dict)
    assert sanitized["Model"] == "C3-Q-APS-4G"
    assert sanitized["FWVersion"] == "4.6.24.5"
    assert sanitized["Version"] == "2.1.0"
    assert sanitized["NetworkMode"] == "Lte"
    assert sanitized["SupportedModes"] == ["auto", "ir", "fullcolor"]
    assert sanitized["Options"] == ["a", "b"]
    assert sanitized["Volume"] == 80
    assert sanitized["Ratio"] == 1.5
    assert sanitized["Enabled"] is True
    assert sanitized["Optional"] is None
    assert sanitized["BlankField"] == ""
    assert sanitized["ID"] == 0
    assert sanitized["AlreadyRedacted"] == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
    assert sanitized["UnsupportedNode"] == {
        "_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE
    }
    assert sanitized["TimeDisplay"] == AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
    assert scan_fixture_hygiene(sanitized) == []


@pytest.mark.unit
def test_sanitize_redacts_all_sensitive_key_categories() -> None:
    """Known sensitive keys map deterministically to their typed placeholders."""
    raw: dict[str, object] = {
        "Authorization": {"username": "admin", "password": "secret"},
        "DeviceInfo": {
            "MAC": "AA:BB:CC:DD:EE:FF",
            "ID": "JAS5D86233744713",
            "SerialNumber": "SN-99887766",
            "IMEI": "861234567890123",
            "SimICCID": "89910001234567890123",
        },
        "Network": {
            "IPAddress": "10.123.45.67",
            "Gateway": "10.123.45.1",
            "DNS": ["8.8.8.8", "1.1.1.1"],
            "WifiSSID": "HomeRouter_5G",
            "Password": "wifi_password",
            "DeviceID": 1234567890,
            "NumericIdObj": {"ID": 1234567890},
            "HasPassword": True,
        },
    }

    sanitized = sanitize_ipcam_payload(raw)
    assert isinstance(sanitized, dict)
    assert sanitized["Authorization"] == AppConstants.HW_FIXTURE_PLACEHOLDER_SECRET
    dev = sanitized["DeviceInfo"]
    assert isinstance(dev, dict)
    assert dev["MAC"] == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
    assert dev["ID"] == AppConstants.HW_FIXTURE_PLACEHOLDER_DEVICE_ID
    assert dev["SerialNumber"] == AppConstants.HW_FIXTURE_PLACEHOLDER_SERIAL
    assert dev["IMEI"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IMEI
    assert dev["SimICCID"] == AppConstants.HW_FIXTURE_PLACEHOLDER_ICCID

    net = sanitized["Network"]
    assert isinstance(net, dict)
    assert net["IPAddress"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert net["Gateway"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert net["DNS"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert net["WifiSSID"] == AppConstants.HW_FIXTURE_PLACEHOLDER_SSID
    assert net["Password"] == AppConstants.HW_FIXTURE_PLACEHOLDER_SECRET
    assert net["DeviceID"] == AppConstants.HW_FIXTURE_PLACEHOLDER_DEVICE_ID
    assert net["NumericIdObj"] == {"ID": AppConstants.HW_FIXTURE_PLACEHOLDER_DEVICE_ID}
    assert net["HasPassword"] is True
    assert scan_fixture_hygiene(sanitized) == []


@pytest.mark.unit
def test_sanitize_defense_in_depth_value_pii_and_fail_closed_unknowns() -> None:
    """PII values inside allowlisted keys, ints, unknown keys, and deep trees fail closed."""
    raw: dict[str, object] = {
        "Mode": "aa-bb-cc-dd-ee-ff",
        "Status": "89012345678901234567",
        "State": "123456789012345",
        "Result": "JAS5D86233744713",
        "Message": "connect 192.168.86.100 failed",
        "Type": "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
        "Profile": "fe80::1",
        "FWVersion": "AA:BB:CC:DD:EE:FF",
        "NumericImei": 123456789012345,
        "NumericIccid": 89910001234567890123,
        "UnknownLeaf": "some-unreviewed-vendor-text",
        "UnknownList": ["secret-carrier-1", "secret-carrier-2"],
        "NonJsonObj": object(),
    }

    sanitized = sanitize_ipcam_payload(raw)
    assert isinstance(sanitized, dict)
    assert sanitized["Mode"] == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
    assert sanitized["Status"] == AppConstants.HW_FIXTURE_PLACEHOLDER_ICCID
    assert sanitized["State"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IMEI
    assert sanitized["Result"] == AppConstants.HW_FIXTURE_PLACEHOLDER_DEVICE_ID
    assert sanitized["Message"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert sanitized["Type"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert sanitized["Profile"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert sanitized["FWVersion"] == AppConstants.HW_FIXTURE_PLACEHOLDER_MAC
    assert sanitized["NumericImei"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IMEI
    assert sanitized["NumericIccid"] == AppConstants.HW_FIXTURE_PLACEHOLDER_ICCID
    assert sanitized["UnknownLeaf"] == AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
    assert sanitized["UnknownList"] == [
        AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN,
        AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN,
    ]
    assert sanitized["NonJsonObj"] == AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
    assert scan_fixture_hygiene(sanitized) == []


@pytest.mark.unit
def test_sanitize_and_scan_enforce_max_recursion_depth() -> None:
    """Deeply nested payloads exceeding max depth truncate safely and trigger scan findings."""
    deep: dict[str, object] = {"leaf": "ok"}
    for _ in range(AppConstants.HW_FIXTURE_MAX_RECURSION_DEPTH + 2):
        deep = {"nest": deep}

    sanitized = sanitize_ipcam_payload(deep)
    assert isinstance(sanitized, dict)
    cursor: object = sanitized
    for _ in range(AppConstants.HW_FIXTURE_MAX_RECURSION_DEPTH + 1):
        assert isinstance(cursor, dict)
        cursor = cursor["nest"]
    assert cursor == AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN

    findings = scan_fixture_hygiene(deep)
    assert any(f.pattern == "max_depth" for f in findings)


@pytest.mark.unit
def test_scan_fixture_hygiene_detects_all_unredacted_pii_and_ignores_safe_values() -> None:
    """Scanner catches all PII types while allowing 4-part firmware versions and timestamps."""
    dirty: dict[str, object] = {
        "FWVersion": "4.6.24.5",
        "Timestamp": "18:30:00",
        "CppStyle": "std::vector",
        "SmallChannel": {"ID": 0},
        "Volume": 50,
        "FloatVal": 3.14,
        "BoolVal": False,
        "NoneVal": None,
        "Blank": "",
        "SafePlaceholder": AppConstants.HW_FIXTURE_PLACEHOLDER_IP,
        "LeakMac": "11:22:33:44:55:66",
        "LeakIccidStr": "89012345678901234567",
        "LeakIccidInt": 89012345678901234567,
        "LeakImeiStr": "356938035643809",
        "LeakImeiInt": 356938035643809,
        "LeakEsee": "JAS5D86233744713",
        "LeakIpv4": "192.168.1.50",
        "LeakIpv6Full": "2001:0db8:0000:0000:0000:ff00:0042:8329",
        "LeakIpv6Comp": "::1",
        "SSID": "MySecretWifi",
        "DeviceID": 1234567890,
        "BigChannelId": {"ID": 1234567890},
        "ListLeak": ["10.0.0.1"],
    }

    findings = scan_fixture_hygiene(dirty)
    by_path = {f.path: f.pattern for f in findings}

    assert "$.FWVersion" not in by_path
    assert "$.Timestamp" not in by_path
    assert "$.CppStyle" not in by_path
    assert "$.SmallChannel.ID" not in by_path
    assert "$.Volume" not in by_path
    assert "$.FloatVal" not in by_path
    assert "$.SafePlaceholder" not in by_path

    assert by_path["$.LeakMac"] == "mac"
    assert by_path["$.LeakIccidStr"] == "iccid"
    assert by_path["$.LeakIccidInt"] == "iccid"
    assert by_path["$.LeakImeiStr"] == "imei"
    assert by_path["$.LeakImeiInt"] == "imei"
    assert by_path["$.LeakEsee"] == "device_id"
    assert by_path["$.LeakIpv4"] == "ipv4"
    assert by_path["$.LeakIpv6Full"] == "ipv6"
    assert by_path["$.LeakIpv6Comp"] == "ipv6"
    assert by_path["$.SSID"] == "sensitive_key"
    assert by_path["$.DeviceID"] == "sensitive_key"
    assert by_path["$.BigChannelId.ID"] == "sensitive_key"
    assert by_path["$.ListLeak[0]"] == "ipv4"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "fw", "expected"),
    [
        ("C3-Q-APS-4G", "4.6.24.5", "c3-q-aps-4g__4.6.24.5.json"),
        (" T18185-A ", "2.1.0_build 7", "t18185-a__2.1.0_build-7.json"),
    ],
)
def test_build_fixture_filename_valid(model: str, fw: str, expected: str) -> None:
    """Canonical fixture filenames normalize case and spaces cleanly."""
    assert build_fixture_filename(model, fw) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "fw"),
    [
        ("", "4.6.24.5"),
        ("C3-Q-APS-4G", "   "),
        ("../etc", "4.6.24.5"),
        ("C3/Q", "4.6.24.5"),
        ("C3\\Q", "4.6.24.5"),
        ("!!!", "4.6.24.5"),
        ("a" * 80, "b" * 80),
    ],
)
def test_build_fixture_filename_rejects_invalid_and_traversal(model: str, fw: str) -> None:
    """Path traversal, empty, symbol-only, and overlong fixture names raise ValidationError."""
    with pytest.raises(ValidationError):
        build_fixture_filename(model, fw)
