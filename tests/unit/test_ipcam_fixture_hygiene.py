"""Automated CI fixture-hygiene gate scanning committed tests/fixtures/ipcam/ JSON files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.ipcam_sanitizer import HygieneFinding, scan_fixture_hygiene

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_DIR = _REPO_ROOT / AppConstants.HW_FIXTURE_DIR_RELATIVE


def _scan_directory(directory: Path) -> tuple[int, dict[str, list[HygieneFinding]]]:
    """Parse and hygiene-scan every ``*.json`` file under *directory*."""
    if not directory.is_dir():
        raise AssertionError(f"Expected fixture directory to exist: {directory}")
    violations: dict[str, list[HygieneFinding]] = {}
    json_files = sorted(directory.glob("*.json"))
    for path in json_files:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        findings = scan_fixture_hygiene(parsed)
        if findings:
            violations[path.name] = findings
    return len(json_files), violations


@pytest.mark.unit
def test_committed_ipcam_fixtures_pass_pii_hygiene_scan() -> None:
    """Every committed JSON fixture under tests/fixtures/ipcam/ must have zero PII findings."""
    _count, violations = _scan_directory(_FIXTURE_DIR)
    assert violations == {}, f"Unredacted PII found in committed IPCam fixtures: {violations}"


@pytest.mark.unit
def test_fixture_directory_scanner_accepts_clean_and_rejects_dirty(tmp_path: Path) -> None:
    """Scanner accepts 4-part firmware versions and rejects MAC, IP, IMEI, ICCID, and SSID."""
    clean_file = tmp_path / "c3-q-aps-4g__4.6.24.5.json"
    clean_file.write_text(
        json.dumps(
            {
                "model": "C3-Q-APS-4G",
                "firmware_version": "4.6.24.5",
                "nodes": {
                    "DeviceInfo": {
                        "Model": "C3-Q-APS-4G",
                        "FWVersion": "4.6.24.5",
                        "MAC": AppConstants.HW_FIXTURE_PLACEHOLDER_MAC,
                    },
                    "V2": {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE},
                },
            }
        ),
        encoding="utf-8",
    )
    count, violations = _scan_directory(tmp_path)
    assert count == 1
    assert violations == {}

    dirty_file = tmp_path / "leaky__1.0.0.json"
    dirty_file.write_text(
        json.dumps(
            {
                "DeviceInfo": {"MAC": "AA:BB:CC:DD:EE:FF", "IMEI": "356938035643809"},
                "Network": {"IPAddress": "192.168.86.10", "WifiSSID": "PrivateSSID"},
            }
        ),
        encoding="utf-8",
    )
    count_dirty, dirty_violations = _scan_directory(tmp_path)
    assert count_dirty == 2
    assert "leaky__1.0.0.json" in dirty_violations
    patterns = {f.pattern for f in dirty_violations["leaky__1.0.0.json"]}
    assert patterns == {"sensitive_key"}


@pytest.mark.unit
def test_fixture_directory_scanner_rejects_missing_dir(tmp_path: Path) -> None:
    """Missing fixture directory raises AssertionError instead of silently passing."""
    with pytest.raises(AssertionError, match="Expected fixture directory"):
        _scan_directory(tmp_path / "nonexistent")
