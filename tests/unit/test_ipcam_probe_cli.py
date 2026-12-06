"""Unit tests for the standalone Phase H0a read-only IPCam probe CLI."""

from __future__ import annotations

import base64
import json
import sqlite3
import struct
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.enums import CameraDriver
from app.domain.errors import (
    CameraOfflineError,
    ResourceNotFoundError,
    SlotBusyError,
    ValidationError,
)
from app.domain.ipcam_sanitizer import HygieneFinding
from app.services.vault import AesGcmVault
from spike import ipcam_probe


class _FakeSetupSession:
    """In-memory fake SetupRpcSession asserting strictly read-only Method='get' traffic."""

    def __init__(self, responses: dict[str, dict[str, object] | Exception]) -> None:
        self._responses = responses
        self.seen_requests: list[dict[str, object]] = []

    async def execute(self, request_body: dict[str, object]) -> dict[str, object]:
        self.seen_requests.append(request_body)
        if "CapabilitySet" in request_body:
            res = self._responses["CapabilitySet"]
        else:
            ipcam = request_body.get("IPCam")
            assert isinstance(ipcam, dict)
            top = next(iter(ipcam.keys()))
            val = ipcam[top]
            if isinstance(val, dict) and val:
                sub = next(iter(val.keys()))
                key = f"{top}.{sub}"
            else:
                key = top
            default_reply: dict[str, object] = {
                "_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE
            }
            res = self._responses.get(key, self._responses.get(top, default_reply))
        if isinstance(res, Exception):
            raise res
        return res


@pytest.mark.unit
def test_readonly_envelope_and_guard() -> None:
    """Read-only envelope sets Method='get' and guard rejects mutating methods."""
    env = ipcam_probe.build_readonly_envelope("admin", "pw", {"CapabilitySet": {}})
    assert env["Method"] == "get"
    assert env["Version"] == AppConstants.P2PK_SETUP_VERSION
    ipcam_probe._assert_readonly_request(env)

    with pytest.raises(ValidationError, match="strictly read-only"):
        ipcam_probe._assert_readonly_request({"Method": "set"})


@pytest.mark.unit
def test_extract_device_identity_and_nested_query_builder() -> None:
    """Identity extraction prefers CapabilitySet.model and nested query builder expands paths."""
    assert ipcam_probe._extract_device_identity({}) == (
        AppConstants.HW_FIXTURE_UNKNOWN_MODEL,
        AppConstants.HW_FIXTURE_UNKNOWN_MODEL,
        AppConstants.HW_FIXTURE_UNKNOWN_FW,
    )
    assert ipcam_probe._extract_device_identity({"IPCam": {"DeviceInfo": "bad"}}) == (
        AppConstants.HW_FIXTURE_UNKNOWN_MODEL,
        AppConstants.HW_FIXTURE_UNKNOWN_MODEL,
        AppConstants.HW_FIXTURE_UNKNOWN_FW,
    )
    assert ipcam_probe._extract_device_identity(
        {
            "CapabilitySet": {"model": "C3-Q-APS-4G"},
            "IPCam": {"DeviceInfo": {"Model": "T18185-A", "FWVersion": "4.6.24.5"}},
        }
    ) == ("C3-Q-APS-4G", "T18185-A", "4.6.24.5")

    assert ipcam_probe._build_nested_ipcam_query("V2.System") == {"V2": {"System": {}}}
    assert ipcam_probe._build_nested_ipcam_query("SystemOperation.TimeSync") == {
        "SystemOperation": {"TimeSync": {}, "DaylightSavingTime": {}}
    }
    with pytest.raises(ValidationError, match="empty IPCam probe node"):
        ipcam_probe._build_nested_ipcam_query("...")


@pytest.mark.unit
async def test_run_readonly_probe_sanitizes_and_captures_errors(tmp_path: Path) -> None:
    """Probe runs read-only, paces requests, captures -70 and errors, and writes clean fixture."""
    session = _FakeSetupSession(
        {
            "CapabilitySet": {
                "IPCam": {
                    "DeviceInfo": {
                        "Model": "T18185-A",
                        "FWVersion": "4.6.24.5",
                        "MAC": "AA:BB:CC:DD:EE:FF",
                        "ID": "JAS5D86233744713",
                    }
                },
                "CapabilitySet": {"version": 1, "maxChannel": 1, "model": "C3-Q-APS-4G"},
            },
            "DeviceInfo": {
                "IPCam": {
                    "DeviceInfo": {
                        "Model": "C3-Q-APS-4G",
                        "FWVersion": "4.6.24.5",
                        "SerialNumber": "SN-SECRET-01",
                    }
                }
            },
            "Network": {
                "IPCam": {
                    "Network": {
                        "IPAddress": "10.22.33.44",
                        "WifiSSID": "LabWifi",
                        "NetworkMode": "Lte",
                        "UnknownVendorField": "carrier-internal-string",
                    }
                }
            },
            "V2.System": {"IPCam": {"V2": {"System": {"NetworkMode": "Auto"}}}},
            "PTZ": {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE},
            "Light": SlotBusyError("slot busy on 192.168.86.100"),
            "Audio": CameraOfflineError(AppConstants.IOT_ECODE_CAMERA_OFFLINE),
        }
    )
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    nodes = ("DeviceInfo", "Network", "V2.System", "PTZ", "Light", "Audio")
    result = await ipcam_probe.run_readonly_probe(
        session,
        username="admin",
        password="secret",
        candidate_nodes=nodes,
        delay_sec=0.1,
        sleep_fn=_fake_sleep,
    )

    assert len(session.seen_requests) == 1 + len(nodes)
    assert all(req["Method"] == "get" for req in session.seen_requests)
    assert sleeps == [0.1, 0.1, 0.1, 0.1, 0.1]
    assert result.model == "C3-Q-APS-4G"
    assert result.firmware_version == "4.6.24.5"
    assert result.filename == "c3-q-aps-4g__4.6.24.5.json"

    written = ipcam_probe.write_sanitized_fixture(result, tmp_path)
    assert written == (tmp_path / "c3-q-aps-4g__4.6.24.5.json").resolve()
    parsed = json.loads(written.read_text(encoding="utf-8"))
    assert parsed["device_model"] == "T18185-A"
    assert parsed["nodes"]["V2.System"]["IPCam"]["V2"]["System"]["NetworkMode"] == "Auto"
    assert parsed["nodes"]["PTZ"] == {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
    assert parsed["nodes"]["Network"]["IPCam"]["Network"]["IPAddress"] == (
        AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    )
    assert parsed["nodes"]["Network"]["IPCam"]["Network"]["UnknownVendorField"] == (
        AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
    )
    assert parsed["nodes"]["Light"]["error_type"] == "SlotBusyError"
    assert parsed["nodes"]["Light"]["error_detail"] == AppConstants.HW_FIXTURE_PLACEHOLDER_IP
    assert parsed["nodes"]["Audio"]["error_type"] == "CameraOfflineError"


@pytest.mark.unit
async def test_run_readonly_probe_refuses_dirty_hygiene_and_write_guards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Probe and writer both fail closed on hygiene findings or path traversal."""
    session = _FakeSetupSession({"CapabilitySet": {"CapabilitySet": {}}})
    monkeypatch.setattr(
        ipcam_probe,
        "scan_fixture_hygiene",
        lambda _payload: [HygieneFinding(path="$.x", pattern="mac", value_preview="aa:bb")],
    )
    with pytest.raises(ValidationError, match="hygiene scan failed"):
        await ipcam_probe.run_readonly_probe(
            session,
            username="admin",
            password="pw",
            candidate_nodes=(),
        )

    dirty_result = ipcam_probe.ProbeResult(
        model="m",
        firmware_version="1.0",
        filename="m__1.0.json",
        payload={"leak": "AA:BB:CC:DD:EE:FF"},
    )
    with pytest.raises(ValidationError, match="dirty fixture"):
        ipcam_probe.write_sanitized_fixture(dirty_result, tmp_path)

    monkeypatch.setattr(ipcam_probe, "scan_fixture_hygiene", lambda _payload: [])
    traversal_result = ipcam_probe.ProbeResult(
        model="m",
        firmware_version="1.0",
        filename="../escape.json",
        payload={"ok": True},
    )
    with pytest.raises(ValidationError, match="escapes output directory"):
        ipcam_probe.write_sanitized_fixture(traversal_result, tmp_path)


@pytest.mark.unit
def test_sntp_packet_build_parse_and_errors() -> None:
    """SNTP request/response helpers compute accurate RTT and offset and reject malformed replies."""
    req = ipcam_probe.build_sntp_request()
    assert len(req) == AppConstants.HW_PROBE_SNTP_PACKET_BYTES
    assert req[0] == 0x1B

    t1 = 1_765_000_000.000
    t2 = 1_765_000_000.550  # server clock +0.50s ahead, 50ms one-way
    t3 = 1_765_000_000.560  # 10ms server processing
    t4 = 1_765_000_000.110  # 110ms total elapsed -> RTT=100ms, offset=+0.50s
    delta = AppConstants.HW_PROBE_SNTP_NTP_EPOCH_DELTA
    pkt = bytearray(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
    struct.pack_into(
        "!IIII",
        pkt,
        32,
        int(t2) + delta,
        int((t2 - int(t2)) * (1 << 32)),
        int(t3) + delta,
        int((t3 - int(t3)) * (1 << 32)),
    )
    rtt, offset = ipcam_probe.parse_sntp_response(bytes(pkt), t1, t4)
    assert rtt == pytest.approx(0.10, abs=1e-4)
    assert offset == pytest.approx(0.50, abs=1e-4)

    with pytest.raises(ValidationError, match="Truncated SNTP reply"):
        ipcam_probe.parse_sntp_response(b"\x00" * 16, t1, t4)

    with pytest.raises(ValidationError, match="zero transmit/receive"):
        ipcam_probe.parse_sntp_response(bytes(AppConstants.HW_PROBE_SNTP_PACKET_BYTES), t1, t4)


@pytest.mark.unit
def test_parse_args_supports_probe_and_sntp_flags() -> None:
    """CLI argument parser exposes expected defaults and H0a options."""
    args = ipcam_probe._parse_args(["--check-sntp"])
    assert args.check_sntp is True
    assert args.device_id is None
    assert args.out_dir == AppConstants.HW_FIXTURE_DIR_RELATIVE

    args2 = ipcam_probe._parse_args(
        ["--device-id", "JAS5D86233744713", "--user", "admin", "--stdout", "--tls"]
    )
    assert args2.device_id == "JAS5D86233744713"
    assert args2.stdout is True
    assert args2.tls is True

    args3 = ipcam_probe._parse_args(
        ["--from-nvr-camera", "880c12f8634a", "--data-dir", "/tmp/d", "--allow-enabled"]
    )
    assert args3.from_nvr_camera == "880c12f8634a"
    assert args3.data_dir == "/tmp/d"
    assert args3.allow_enabled is True


def _seed_probe_db(
    data_dir: Path,
    *,
    cam_id: str,
    driver: str = CameraDriver.KP2P_CLOUD.value,
    enabled: int = 0,
    write_key_file: bool = True,
) -> str:
    """Create a minimal SQLite cameras DB + vault key for read-only loader tests."""
    master_key = bytes(range(AppConstants.VAULT_KEY_BYTES))
    encoded_key = base64.urlsafe_b64encode(master_key).decode("ascii")
    if write_key_file:
        (data_dir / AppConstants.VAULT_MASTER_KEY_FILENAME).write_text(
            encoded_key + "\n", encoding="utf-8"
        )
    vault = AesGcmVault(master_key)
    enc_pw = vault.encrypt("derived-monopoly-pass")
    conn = sqlite3.connect(data_dir / AppConstants.DB_FILENAME)
    try:
        conn.execute(
            "CREATE TABLE cameras ("
            "id TEXT PRIMARY KEY, device_id TEXT, username TEXT, "
            "password_enc TEXT, channel INTEGER, driver TEXT, enabled INTEGER)"
        )
        conn.execute(
            "INSERT INTO cameras VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cam_id, "JAS5D86233744713", "admin", enc_pw, 0, driver, enabled),
        )
        conn.commit()
    finally:
        conn.close()
    return encoded_key


@pytest.mark.unit
def test_load_target_from_readonly_nvr_db_happy_and_env_key(tmp_path: Path) -> None:
    """Read-only loader decrypts disabled KP2P camera via .master.key or env key."""
    encoded_key = _seed_probe_db(tmp_path, cam_id="880c12f8634a", enabled=0)
    target = ipcam_probe.load_target_from_readonly_nvr_db("880c12f8634a", tmp_path, use_tls=True)
    assert target.device_id == "JAS5D86233744713"
    assert target.username == "admin"
    assert target.password == "derived-monopoly-pass"
    assert target.use_tls is True

    (tmp_path / AppConstants.VAULT_MASTER_KEY_FILENAME).unlink()
    target_env = ipcam_probe.load_target_from_readonly_nvr_db(
        "880c12f8634a", tmp_path, env_master_key=encoded_key
    )
    assert target_env.password == "derived-monopoly-pass"


@pytest.mark.unit
def test_load_target_from_readonly_nvr_db_error_and_safety_guards(tmp_path: Path) -> None:
    """Loader rejects missing DB/key, unknown camera, non-KP2P driver, and enabled camera."""
    with pytest.raises(ValidationError, match="database not found"):
        ipcam_probe.load_target_from_readonly_nvr_db("missing", tmp_path)

    _seed_probe_db(tmp_path, cam_id="cam_enabled", enabled=1, write_key_file=False)
    with pytest.raises(ValidationError, match="master key not found"):
        ipcam_probe.load_target_from_readonly_nvr_db("cam_enabled", tmp_path)

    enabled_dir = tmp_path / "enabled_case"
    enabled_dir.mkdir()
    _seed_probe_db(enabled_dir, cam_id="cam_enabled", enabled=1)
    with pytest.raises(ValidationError, match="currently enabled"):
        ipcam_probe.load_target_from_readonly_nvr_db("cam_enabled", enabled_dir)
    allowed = ipcam_probe.load_target_from_readonly_nvr_db(
        "cam_enabled", enabled_dir, allow_enabled=True
    )
    assert allowed.password == "derived-monopoly-pass"

    with pytest.raises(ResourceNotFoundError, match="not found"):
        ipcam_probe.load_target_from_readonly_nvr_db("nonexistent", enabled_dir)

    rtsp_dir = tmp_path / "rtsp_case"
    rtsp_dir.mkdir()
    _seed_probe_db(rtsp_dir, cam_id="cam_rtsp", driver=CameraDriver.RTSP.value, enabled=0)
    with pytest.raises(ValidationError, match="unsupported driver"):
        ipcam_probe.load_target_from_readonly_nvr_db("cam_rtsp", rtsp_dir)
