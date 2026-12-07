"""Unit tests for Phase H0b recoverable write-probe and standalone restore CLI."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import SlotBusyError, ValidationError
from app.domain.hw_probe_spec import DEFAULT_H0B_FIELD_SPECS, WriteProbeFieldSpec
from app.domain.ipcam_sanitizer import HygieneFinding, scan_fixture_hygiene
from spike import ipcam_write_probe


class _StatefulFakeCameraSession:
    """Fake IPCam 2.1.0 device simulating settle delay, coercion, and snapshot order."""

    def __init__(self, snapshot_path: Path) -> None:
        self._snapshot_path = snapshot_path
        self.state: dict[str, object] = {
            "LedEnabled": True,
            "SensitivityLevel": "normal",
            "TimeZone": 530,
            "UTCTime": "1796600000",
        }
        self._pending_sensitivity: str | None = None
        self.set_calls: list[dict[str, object]] = []
        self.saw_snapshot_before_first_write = False
        self.fail_next_set: Exception | None = None
        self.reject_value: object = "__NEVER__"

    async def execute(self, request_body: dict[str, object]) -> dict[str, object]:
        method = request_body.get("Method")
        if method == "get":
            return self._handle_get(request_body)
        if not self.set_calls:
            self.saw_snapshot_before_first_write = self._snapshot_path.is_file()
        self.set_calls.append(request_body)
        if self.fail_next_set is not None:
            exc = self.fail_next_set
            self.fail_next_set = None
            raise exc
        return self._handle_set(request_body)

    def _handle_get(self, req: dict[str, object]) -> dict[str, object]:
        if "CapabilitySet" in req:
            return {
                "CapabilitySet": {"model": "C3-Q-APS-4G"},
                "IPCam": {
                    "DeviceInfo": {
                        "Model": "T18185-A",
                        "FWVersion": "4.6.24.5",
                        "MAC": "AA:BB:CC:DD:EE:FF",
                        "IP": "10.1.2.3",
                    }
                },
            }
        ipcam = req.get("IPCam")
        assert isinstance(ipcam, dict)
        if "ModeSetting" in ipcam:
            return {"IPCam": {"ModeSetting": {"LedEnabled": self.state["LedEnabled"]}}}
        if "AlarmSetting" in ipcam:
            current = self.state["SensitivityLevel"]
            if self._pending_sensitivity is not None:
                self.state["SensitivityLevel"] = self._pending_sensitivity
                self._pending_sensitivity = None
            return {
                "IPCam": {
                    "AlarmSetting": {
                        "MotionDetection": {"SensitivityLevel": current}
                    }
                }
            }
        if "SystemOperation" in ipcam:
            return {
                "IPCam": {
                    "SystemOperation": {
                        "TimeSync": {
                            "TimeZone": self.state["TimeZone"],
                            "UTCTime": self.state["UTCTime"],
                        }
                    }
                }
            }
        if "V2" in ipcam:
            return {
                "IPCam": {
                    "V2": {
                        "System": {
                            "NetworkMode": "Auto",
                            "NetworkModeProperty": {"opt": ["Auto", "Wifi", "Gsm"]},
                        }
                    }
                }
            }
        return {"IPCam": {}}

    def _handle_set(self, req: dict[str, object]) -> dict[str, object]:
        ipcam = req.get("IPCam")
        assert isinstance(ipcam, dict)
        if "ModeSetting" in ipcam:
            ms = ipcam["ModeSetting"]
            assert isinstance(ms, dict)
            val = ms["LedEnabled"]
            if val == self.reject_value:
                return {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
            self.state["LedEnabled"] = val
            return {"option": "success"}
        if "AlarmSetting" in ipcam:
            al = ipcam["AlarmSetting"]
            assert isinstance(al, dict)
            md = al["MotionDetection"]
            assert isinstance(md, dict)
            val = md["SensitivityLevel"]
            if val == "medium":
                # Simulate firmware coercing "medium" -> "normal"
                self.state["SensitivityLevel"] = "normal"
            elif val == "high":
                # Simulate 1-poll async settle delay
                self._pending_sensitivity = "high"
            elif val == "bad_opt":
                return {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}
            else:
                self.state["SensitivityLevel"] = val
            return {"option": "success"}
        if "SystemOperation" in ipcam:
            so = ipcam["SystemOperation"]
            assert isinstance(so, dict)
            ts = so["TimeSync"]
            assert isinstance(ts, dict)
            self.state["UTCTime"] = str(ts["UTCTime"])
            if "TimeZone" in ts:
                self.state["TimeZone"] = ts["TimeZone"]
            return {"option": "success"}
        return {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}


@pytest.mark.unit
def test_snapshot_file_0600_roundtrip_and_errors(tmp_path: Path) -> None:
    """Snapshot writer enforces 0600 mode and reader validates schema and JSON syntax."""
    snap_path = tmp_path / "snapshot_test.json"
    doc: dict[str, object] = {
        "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
        "fields": {"mode.led_enabled": {"found": True, "restore_strategy": "replay"}},
    }
    written = ipcam_write_probe.write_snapshot_file(doc, snap_path)
    assert stat.S_IMODE(written.stat().st_mode) == AppConstants.SECRET_FILE_MODE
    assert ipcam_write_probe.read_snapshot_file(written) == doc

    with pytest.raises(ValidationError, match="not found"):
        ipcam_write_probe.read_snapshot_file(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValidationError, match="Malformed JSON"):
        ipcam_write_probe.read_snapshot_file(bad_json)


@pytest.mark.unit
async def test_controlled_write_probe_persists_snapshot_first_and_restores_clock(
    tmp_path: Path,
) -> None:
    """Write-probe persists 0600 snapshot before first set, measures settle/coercion, restores."""
    snap_path = tmp_path / "snapshot_h0b.json"
    session = _StatefulFakeCameraSession(snap_path)
    clock_now = 1_796_601_000.0

    def _tick_clock() -> float:
        nonlocal clock_now
        clock_now += 50.0
        return clock_now

    async def _no_sleep(_sec: float) -> None:
        return None

    specs = (
        WriteProbeFieldSpec(
            key="mode.led_enabled",
            query_node="ModeSetting",
            read_path=("IPCam", "ModeSetting", "LedEnabled"),
            write_path=("ModeSetting", "LedEnabled"),
            candidates=(False, True),
            restore_strategy="replay",
        ),
        WriteProbeFieldSpec(
            key="alarm.sensitivity",
            query_node="AlarmSetting.MotionDetection",
            read_path=("IPCam", "AlarmSetting", "MotionDetection", "SensitivityLevel"),
            write_path=("AlarmSetting", "MotionDetection", "SensitivityLevel"),
            candidates=("high", "medium", "bad_opt"),
            restore_strategy="replay",
        ),
        WriteProbeFieldSpec(
            key="system.time_sync",
            query_node="SystemOperation.TimeSync",
            read_path=("IPCam", "SystemOperation", "TimeSync"),
            write_path=("SystemOperation", "TimeSync"),
            candidates=("__RESYNC_NOW__",),
            restore_strategy="resync_clock",
        ),
        WriteProbeFieldSpec(
            key="missing.node",
            query_node="PromptSounds",
            read_path=("IPCam", "PromptSounds", "Enabled"),
            write_path=("PromptSounds", "Enabled"),
            candidates=(True,),
            restore_strategy="replay",
        ),
    )

    report = await ipcam_write_probe.run_controlled_write_probe(
        session,
        username="admin",
        password="pw",
        specs=specs,
        snapshot_path=snap_path,
        now_fn=_tick_clock,
        settle_delays=(0.0, 0.5),
        delay_sec=0.0,
        sleep_fn=_no_sleep,
    )

    assert session.saw_snapshot_before_first_write is True
    assert stat.S_IMODE(snap_path.stat().st_mode) == AppConstants.SECRET_FILE_MODE
    assert report["all_restored_ok"] is True
    assert report["network_mode_options"] == ["Auto", "Wifi", "Gsm"]
    assert scan_fixture_hygiene(report) == []

    summaries = report["field_summaries"]
    assert isinstance(summaries, list)
    by_key = {s["field_key"]: s for s in summaries}
    assert "missing.node" not in by_key
    assert by_key["mode.led_enabled"]["accepted_values"] == [False, True]
    assert by_key["alarm.sensitivity"]["accepted_values"] == ["high"]
    assert by_key["alarm.sensitivity"]["recommended_settle_sec"] == 0.5
    assert by_key["alarm.sensitivity"]["coerced_entries"] == [
        {"candidate": "medium", "readback_value": "normal"}
    ]
    # TimeSync restored via resync_clock (current clock_now, NOT stale 1_796_600_000!)
    assert session.state["UTCTime"] == str(int(clock_now))
    assert int(str(session.state["UTCTime"])) > 1_796_601_100
    assert session.state["TimeZone"] == 530
    assert session.state["LedEnabled"] is True
    assert session.state["SensitivityLevel"] == "normal"


@pytest.mark.unit
async def test_standalone_restore_from_snapshot_and_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standalone --restore-from replays saved fields, re-syncs clock, and handles failures."""
    snap_path = tmp_path / "snapshot.json"
    session = _StatefulFakeCameraSession(snap_path)
    # Simulate camera left mutated after an interrupted probe
    session.state["LedEnabled"] = False
    session.state["UTCTime"] = "1700000000"

    snapshot_doc: dict[str, object] = {
        "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
        "fields": {
            "mode.led_enabled": {
                "found": True,
                "original_value": True,
                "restore_strategy": "replay",
            },
            "system.time_sync": {
                "found": True,
                "original_value": {"TimeZone": 530, "UTCTime": "1700000000"},
                "restore_strategy": "resync_clock",
            },
            "prompt.enabled": {"found": False, "original_value": None, "restore_strategy": "replay"},
            "unknown.key": {"found": True, "original_value": 1, "restore_strategy": "replay"},
        },
    }

    async def _no_sleep(_sec: float) -> None:
        return None

    restored = await ipcam_write_probe.restore_from_snapshot(
        session,
        username="admin",
        password="pw",
        snapshot_doc=snapshot_doc,
        specs=DEFAULT_H0B_FIELD_SPECS,
        now_fn=lambda: 1_800_000_555.0,
        settle_delays=(0.0,),
        sleep_fn=_no_sleep,
    )
    assert restored == {"mode.led_enabled": True, "system.time_sync": True}
    assert session.state["LedEnabled"] is True
    assert session.state["UTCTime"] == "1800000555"

    # Transport exception & rejected write during restore return False safely
    session.fail_next_set = SlotBusyError("busy")
    failed_restore = await ipcam_write_probe.restore_from_snapshot(
        session,
        username="admin",
        password="pw",
        snapshot_doc={
            "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
            "fields": {
                "mode.led_enabled": {
                    "found": True,
                    "original_value": True,
                    "restore_strategy": "replay",
                }
            },
        },
        specs=DEFAULT_H0B_FIELD_SPECS,
        now_fn=lambda: 1_800_000_555.0,
        settle_delays=(0.0,),
        sleep_fn=_no_sleep,
    )
    assert failed_restore == {"mode.led_enabled": False}

    session.reject_value = True
    rejected_restore = await ipcam_write_probe.restore_from_snapshot(
        session,
        username="admin",
        password="pw",
        snapshot_doc={
            "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
            "fields": {
                "mode.led_enabled": {
                    "found": True,
                    "original_value": True,
                    "restore_strategy": "replay",
                }
            },
        },
        specs=DEFAULT_H0B_FIELD_SPECS,
        now_fn=lambda: 1_800_000_555.0,
        settle_delays=(0.0,),
        sleep_fn=_no_sleep,
    )
    assert rejected_restore == {"mode.led_enabled": False}

    # Dirty hygiene finding blocks report emission
    session.reject_value = "__NEVER__"
    monkeypatch.setattr(
        ipcam_write_probe,
        "scan_fixture_hygiene",
        lambda _doc: [HygieneFinding(path="$.x", pattern="mac", value_preview="aa:bb")],
    )
    with pytest.raises(ValidationError, match="dirty H0b report"):
        await ipcam_write_probe.run_controlled_write_probe(
            session,
            username="admin",
            password="pw",
            specs=(),
            snapshot_path=tmp_path / "snap2.json",
            delay_sec=0.0,
            sleep_fn=_no_sleep,
        )


@pytest.mark.unit
async def test_measure_reboot_return_and_cli_args() -> None:
    """Reboot timer measures reconnect latency, handles rejection and timeout, and parses args."""
    now = 100.0

    async def _sleep(sec: float) -> None:
        nonlocal now
        now += sec

    attempts = iter([False, False, True])

    async def _ok_reboot() -> dict[str, object]:
        return {"option": "success"}

    async def _probe() -> bool:
        return next(attempts)

    elapsed = await ipcam_write_probe.measure_reboot_return_sec(
        _ok_reboot,
        _probe,
        mono_fn=lambda: now,
        poll_interval_sec=5.0,
        max_wait_sec=30.0,
        sleep_fn=_sleep,
    )
    assert elapsed == 15.0

    async def _rejected_reboot() -> dict[str, object]:
        return {"_p2pk_result": AppConstants.P2PK_RESULT_UNSUPPORTED_NODE}

    assert (
        await ipcam_write_probe.measure_reboot_return_sec(
            _rejected_reboot, _probe, mono_fn=lambda: now, sleep_fn=_sleep
        )
        is None
    )

    now = 0.0

    async def _never_back() -> bool:
        return False

    assert (
        await ipcam_write_probe.measure_reboot_return_sec(
            _ok_reboot,
            _never_back,
            mono_fn=lambda: now,
            poll_interval_sec=5.0,
            max_wait_sec=10.0,
            sleep_fn=_sleep,
        )
        is None
    )

    args = ipcam_write_probe._parse_args(
        [
            "--from-nvr-camera",
            "880c12f8634a",
            "--i-am-on-site",
            "--allow-audible",
            "--only-fields",
            "mode.led_enabled",
            "--probe-reboot",
            "--snapshot-out",
            "/tmp/snap.json",
        ]
    )
    assert args.from_nvr_camera == "880c12f8634a"
    assert args.i_am_on_site is True
    assert args.allow_audible is True
    assert args.probe_reboot is True
    assert args.snapshot_out == "/tmp/snap.json"

    # Also verify candidate error path inside _probe_one_candidate
    err_session = _StatefulFakeCameraSession(Path("/tmp/unused.json"))
    err_session.fail_next_set = SlotBusyError("slot busy")
    spec = next(s for s in DEFAULT_H0B_FIELD_SPECS if s.key == "mode.led_enabled")
    err_out = await ipcam_write_probe._probe_one_candidate(
        err_session,
        username="admin",
        password="pw",
        spec=spec,
        candidate=False,
        original_value=True,
        now_fn=lambda: 1_800_000_000.0,
        settle_delays=(0.0,),
        sleep_fn=_sleep,
    )
    assert err_out.accepted is False
    assert err_out.error is not None and "SlotBusyError" in err_out.error
