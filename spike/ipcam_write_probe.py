"""Phase H0b Recoverable Controlled Write-Probe & Standalone Restore CLI.

Safety Invariants:
- Requires ``--i-am-on-site`` and ``--from-nvr-camera`` (mechanically verifying
  ``enabled == 0`` via SQLite ``?mode=ro``) before issuing any write.
- Persists pre-probe state to a ``0600`` ``fsync``'d ``snapshot.json`` on disk
  **before the very first write**, paired with standalone ``--restore-from``.
- Never mutates ``NetworkMode``, ``ResetDefault``, or ``Format``.
- Excludes audible/flashing fields (siren, white light) unless ``--allow-audible``
  is explicitly passed during a supervised run.
- Restores ``SystemOperation.TimeSync`` via ``resync_clock`` (current NVR UTC),
  never by replaying a stale snapshot timestamp.

Usage (supervised on-site silent sweep):
    docker compose --profile test run --rm -u 1000:1000 \\
      -v "$PWD/data:/app/data" -v "/tmp:/tmp" nvr-test \\
      python -m spike.ipcam_write_probe --from-nvr-camera 880c12f8634a \\
      --i-am-on-site --snapshot-out /tmp/snapshot_50ft.json --stdout

Standalone recovery after interruption:
    docker compose --profile test run --rm -u 1000:1000 \\
      -v "$PWD/data:/app/data" -v "/tmp:/tmp" nvr-test \\
      python -m spike.ipcam_write_probe --from-nvr-camera 880c12f8634a \\
      --restore-from /tmp/snapshot_50ft.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import NvrError, ValidationError
from app.domain.hw_probe_spec import (
    DEFAULT_H0B_FIELD_SPECS,
    CandidateProbeOutcome,
    FieldProbeSummary,
    WriteProbeFieldSpec,
    build_nested_patch,
    build_restore_patch,
    build_time_sync_value,
    extract_nested_value,
    filter_probe_specs,
    is_write_reply_accepted,
    summarize_field_outcomes,
    validate_snapshot_document,
    values_match,
)
from app.domain.ipcam_sanitizer import sanitize_ipcam_payload, scan_fixture_hygiene
from spike.ipcam_probe import (
    Kp2pLiveSetupSession,
    SetupRpcSession,
    _extract_device_identity,
    _probe_single_node,
    build_readonly_envelope,
    load_target_from_readonly_nvr_db,
)


def build_write_envelope(
    username: str,
    password: str,
    ipcam_patch: dict[str, object],
) -> dict[str, object]:
    """Construct an IPCam 2.1.0 ``Method="set"`` write envelope."""
    return {
        "Version": AppConstants.P2PK_SETUP_VERSION,
        "Method": "set",
        "Authorization": {
            "Verify": "",
            "username": username,
            "password": password,
        },
        "IPCam": ipcam_patch,
    }


def write_snapshot_file(snapshot_doc: dict[str, object], snapshot_path: Path) -> Path:
    """Persist pre-probe *snapshot_doc* atomically with mode ``0600`` and ``fsync``."""
    resolved = snapshot_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(snapshot_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(resolved, flags, AppConstants.SECRET_FILE_MODE)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(resolved, AppConstants.SECRET_FILE_MODE)
    return resolved


def read_snapshot_file(snapshot_path: Path) -> dict[str, object]:
    """Read and validate a persisted H0b ``snapshot.json`` file."""
    resolved = snapshot_path.resolve()
    if not resolved.is_file():
        raise ValidationError(f"H0b snapshot file not found: {resolved}")
    try:
        parsed = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Malformed JSON in H0b snapshot {resolved}: {exc}") from exc
    return validate_snapshot_document(parsed)


async def capture_pre_probe_snapshot(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    specs: Sequence[WriteProbeFieldSpec],
    now_fn: Callable[[], float] = time.time,
    delay_sec: float = AppConstants.HW_PROBE_DELAY_BETWEEN_NODES_SEC,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    """Read current values for all target *specs* (strictly ``Method='get'``)."""
    cap_req = build_readonly_envelope(
        username, password, {"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}}
    )
    cap_reply = await session.execute(cap_req)
    primary_model, device_model, fw_version = _extract_device_identity(cap_reply)

    unique_nodes = list(dict.fromkeys([spec.query_node for spec in specs] + ["V2.System"]))
    node_replies: dict[str, dict[str, object]] = {}
    for idx, node in enumerate(unique_nodes):
        if idx > 0 and delay_sec > 0:
            await sleep_fn(delay_sec)
        node_replies[node] = await _probe_single_node(session, username, password, node)

    fields_map: dict[str, dict[str, object]] = {}
    for spec in specs:
        reply = node_replies.get(spec.query_node, {})
        found, value = extract_nested_value(reply, spec.read_path)
        fields_map[spec.key] = {
            "found": found,
            "original_value": value,
            "query_node": spec.query_node,
            "read_path": list(spec.read_path),
            "write_path": list(spec.write_path),
            "restore_strategy": spec.restore_strategy,
        }

    net_opt_found, net_opt_val = extract_nested_value(
        node_replies.get("V2.System", {}),
        ("IPCam", "V2", "System", "NetworkModeProperty", "opt"),
    )
    return {
        "schema_version": AppConstants.HW_PROBE_SNAPSHOT_SCHEMA_VERSION,
        "captured_at_utc": datetime.fromtimestamp(now_fn(), tz=UTC).isoformat(),
        "capability_model": primary_model,
        "device_model": device_model,
        "firmware_version": fw_version,
        "network_mode_options": net_opt_val if net_opt_found else [],
        "fields": fields_map,
    }


async def _poll_readback_settle(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    spec: WriteProbeFieldSpec,
    expected_value: object,
    settle_delays: Sequence[float],
    sleep_fn: Callable[[float], Awaitable[None]],
) -> tuple[bool, object | None, float | None]:
    """Poll read-back along *settle_delays* until *expected_value* matches or delays exhaust."""
    elapsed = 0.0
    last_val: object | None = None
    for delay in settle_delays:
        if delay > 0:
            await sleep_fn(delay)
            elapsed += delay
        reply = await _probe_single_node(session, username, password, spec.query_node)
        found, got = extract_nested_value(reply, spec.read_path)
        if found:
            last_val = got
            if values_match(spec, expected_value, got):
                return (True, got, round(elapsed, 3))
    return (False, last_val, None)


async def _restore_single_field(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    spec: WriteProbeFieldSpec,
    original_value: object,
    now_fn: Callable[[], float],
    settle_delays: Sequence[float],
    sleep_fn: Callable[[float], Awaitable[None]],
) -> bool:
    """Write restore patch honoring *spec.restore_strategy* and verify read-back."""
    now_ts = now_fn()
    expected: object = (
        build_time_sync_value(original_value, now_epoch_sec=now_ts)
        if spec.restore_strategy == "resync_clock"
        else original_value
    )
    patch = build_restore_patch(spec, original_value, now_epoch_sec=now_ts)
    try:
        reply = await session.execute(build_write_envelope(username, password, patch))
    except (NvrError, TimeoutError, OSError):
        return False
    if not is_write_reply_accepted(reply):
        return False
    matched, _got, _settle = await _poll_readback_settle(
        session,
        username=username,
        password=password,
        spec=spec,
        expected_value=expected,
        settle_delays=settle_delays,
        sleep_fn=sleep_fn,
    )
    return matched


async def restore_from_snapshot(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    snapshot_doc: dict[str, object],
    specs: Sequence[WriteProbeFieldSpec] = DEFAULT_H0B_FIELD_SPECS,
    now_fn: Callable[[], float] = time.time,
    settle_delays: Sequence[float] = AppConstants.HW_PROBE_SETTLE_CHECK_DELAYS_SEC,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, bool]:
    """Restore every snapshotted field via its configured restore strategy."""
    validated = validate_snapshot_document(snapshot_doc)
    raw_fields = validated["fields"]
    assert isinstance(raw_fields, dict)
    spec_by_key = {spec.key: spec for spec in specs}
    results: dict[str, bool] = {}
    for key, entry in raw_fields.items():
        if not isinstance(entry, dict) or not entry.get("found"):
            continue
        spec = spec_by_key.get(str(key))
        if spec is None:
            continue
        results[spec.key] = await _restore_single_field(
            session,
            username=username,
            password=password,
            spec=spec,
            original_value=entry.get("original_value"),
            now_fn=now_fn,
            settle_delays=settle_delays,
            sleep_fn=sleep_fn,
        )
    return results


async def _probe_one_candidate(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    spec: WriteProbeFieldSpec,
    candidate: object,
    original_value: object,
    now_fn: Callable[[], float],
    settle_delays: Sequence[float],
    sleep_fn: Callable[[float], Awaitable[None]],
) -> CandidateProbeOutcome:
    """Write one candidate value, measure settle read-back, and return typed outcome."""
    effective_value: object = (
        build_time_sync_value(original_value, now_epoch_sec=now_fn())
        if spec.restore_strategy == "resync_clock"
        else candidate
    )
    patch = build_nested_patch(spec.write_path, effective_value)
    try:
        reply = await session.execute(build_write_envelope(username, password, patch))
    except (NvrError, TimeoutError, OSError) as exc:
        return CandidateProbeOutcome(
            candidate=candidate,
            accepted=False,
            readback_value=None,
            matched_exact=False,
            coerced=False,
            settle_sec=None,
            write_reply={},
            error=f"{type(exc).__name__}: {exc}",
        )
    accepted = is_write_reply_accepted(reply)
    if not accepted:
        return CandidateProbeOutcome(
            candidate=candidate,
            accepted=False,
            readback_value=None,
            matched_exact=False,
            coerced=False,
            settle_sec=None,
            write_reply=reply,
        )
    matched, readback, settle_sec = await _poll_readback_settle(
        session,
        username=username,
        password=password,
        spec=spec,
        expected_value=effective_value,
        settle_delays=settle_delays,
        sleep_fn=sleep_fn,
    )
    return CandidateProbeOutcome(
        candidate=candidate,
        accepted=True,
        readback_value=readback,
        matched_exact=matched,
        coerced=not matched,
        settle_sec=settle_sec,
        write_reply=reply,
    )


async def run_controlled_write_probe(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    specs: Sequence[WriteProbeFieldSpec],
    snapshot_path: Path,
    now_fn: Callable[[], float] = time.time,
    settle_delays: Sequence[float] = AppConstants.HW_PROBE_SETTLE_CHECK_DELAYS_SEC,
    delay_sec: float = AppConstants.HW_PROBE_DELAY_BETWEEN_NODES_SEC,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    """Snapshot (`0600`+`fsync`) -> sweep candidates -> restore each field -> sanitize report."""
    snapshot_doc = await capture_pre_probe_snapshot(
        session,
        username=username,
        password=password,
        specs=specs,
        now_fn=now_fn,
        delay_sec=delay_sec,
        sleep_fn=sleep_fn,
    )
    write_snapshot_file(snapshot_doc, snapshot_path)

    fields_snap = snapshot_doc["fields"]
    assert isinstance(fields_snap, dict)
    summaries: list[FieldProbeSummary] = []
    for spec in specs:
        entry = fields_snap.get(spec.key)
        if not isinstance(entry, dict) or not entry.get("found"):
            continue
        original_value = entry.get("original_value")
        outcomes: list[CandidateProbeOutcome] = []
        for candidate in spec.candidates:
            outcomes.append(
                await _probe_one_candidate(
                    session,
                    username=username,
                    password=password,
                    spec=spec,
                    candidate=candidate,
                    original_value=original_value,
                    now_fn=now_fn,
                    settle_delays=settle_delays,
                    sleep_fn=sleep_fn,
                )
            )
        restored_ok = await _restore_single_field(
            session,
            username=username,
            password=password,
            spec=spec,
            original_value=original_value,
            now_fn=now_fn,
            settle_delays=settle_delays,
            sleep_fn=sleep_fn,
        )
        summaries.append(
            summarize_field_outcomes(spec, original_value, outcomes, restored_ok=restored_ok)
        )

    raw_report: dict[str, object] = {
        "schema_version": AppConstants.HW_PROBE_WRITE_REPORT_SCHEMA_VERSION,
        "probe_mode": "h0b_controlled_write",
        "capability_model": snapshot_doc["capability_model"],
        "device_model": snapshot_doc["device_model"],
        "firmware_version": snapshot_doc["firmware_version"],
        "network_mode_options": snapshot_doc["network_mode_options"],
        "all_restored_ok": all(summary.restored_ok for summary in summaries),
        "field_summaries": [asdict(summary) for summary in summaries],
    }
    sanitized = sanitize_ipcam_payload(raw_report)
    if not isinstance(sanitized, dict):  # pragma: no cover - defensive invariant
        raise ValidationError("Sanitized H0b report must be a JSON object")
    findings = scan_fixture_hygiene(sanitized)
    if findings:
        detail = ", ".join(f"{f.path} ({f.pattern})" for f in findings)
        raise ValidationError(f"Refusing to emit dirty H0b report: {detail}")
    return sanitized


async def measure_reboot_return_sec(
    trigger_reboot_fn: Callable[[], Awaitable[dict[str, object]]],
    probe_reconnect_fn: Callable[[], Awaitable[bool]],
    *,
    mono_fn: Callable[[], float] = time.monotonic,
    poll_interval_sec: float = AppConstants.HW_PROBE_REBOOT_POLL_INTERVAL_SEC,
    max_wait_sec: float = AppConstants.HW_PROBE_REBOOT_MAX_WAIT_SEC,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> float | None:
    """Trigger reboot and measure elapsed seconds until the camera answers again."""
    reply = await trigger_reboot_fn()
    if not is_write_reply_accepted(reply):
        return None
    started = mono_fn()
    while (mono_fn() - started) < max_wait_sec:
        await sleep_fn(poll_interval_sec)
        if await probe_reconnect_fn():
            return round(mono_fn() - started, 2)
    return None


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the Phase H0b write-probe and restore tool."""
    parser = argparse.ArgumentParser(
        description="NVR-Forge Phase H0b recoverable write-probe & restore CLI"
    )
    parser.add_argument(
        "--from-nvr-camera",
        required=True,
        help="Target NVR camera ID (verified enabled=false via SQLite ?mode=ro)",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("NVR_DATA_DIR", AppConstants.DEFAULT_DATA_DIR),
        help="NVR data directory containing nvr.db and .master.key (default: /app/data)",
    )
    parser.add_argument("--tls", action="store_true", help="Connect via wss:// relay port")
    parser.add_argument(
        "--i-am-on-site",
        action="store_true",
        help="Required safety acknowledgement that target camera is physically reachable",
    )
    parser.add_argument(
        "--allow-audible",
        action="store_true",
        help="Opt in to probing audible/flashing fields (siren, white light) during supervised run",
    )
    parser.add_argument(
        "--only-fields",
        default=None,
        help="Optional comma-separated field keys to probe (e.g. mode.ir_cut_filter)",
    )
    parser.add_argument(
        "--snapshot-out",
        default="snapshot_h0b.json",
        help="Path to write 0600 pre-probe snapshot before first write (gitignored)",
    )
    parser.add_argument(
        "--restore-from",
        default=None,
        help="Standalone recovery mode: restore camera state from a persisted snapshot JSON",
    )
    parser.add_argument(
        "--probe-reboot",
        action="store_true",
        help="After all fields restore cleanly, trigger one Reboot and measure return seconds",
    )
    parser.add_argument(
        "--report-out",
        default=None,
        help="Optional path to write sanitized H0b report JSON (otherwise printed to stdout)",
    )
    return parser.parse_args(argv)


async def _run_cli(args: argparse.Namespace) -> int:  # pragma: no cover - live CLI entrypoint
    target = load_target_from_readonly_nvr_db(
        args.from_nvr_camera,
        Path(args.data_dir),
        use_tls=args.tls,
        allow_enabled=False,
        env_master_key=os.environ.get("NVR_MASTER_KEY"),
    )

    if args.restore_from:
        snapshot_doc = read_snapshot_file(Path(args.restore_from))
        async with Kp2pLiveSetupSession(target, allow_writes=True) as session:
            restored = await restore_from_snapshot(
                session,
                username=target.username,
                password=target.password,
                snapshot_doc=snapshot_doc,
            )
        sys.stdout.write(json.dumps({"restored": restored}, indent=2, sort_keys=True) + "\n")
        return 0 if all(restored.values()) else 1

    if not args.i_am_on_site:
        raise ValidationError(
            "Phase H0b write-probe requires --i-am-on-site (camera must be physically reachable)"
        )

    only_keys = (
        frozenset(k.strip() for k in args.only_fields.split(",") if k.strip())
        if args.only_fields
        else None
    )
    specs = filter_probe_specs(
        DEFAULT_H0B_FIELD_SPECS,
        allow_audible=args.allow_audible,
        only_keys=only_keys,
    )
    async with Kp2pLiveSetupSession(target, allow_writes=True) as session:
        report = await run_controlled_write_probe(
            session,
            username=target.username,
            password=target.password,
            specs=specs,
            snapshot_path=Path(args.snapshot_out),
        )

    if args.probe_reboot and report.get("all_restored_ok"):
        async def _trigger_reboot() -> dict[str, object]:
            async with Kp2pLiveSetupSession(target, allow_writes=True) as reboot_session:
                req = build_write_envelope(
                    target.username, target.password, {"SystemOperation": {"Reboot": True}}
                )
                return await reboot_session.execute(req)

        async def _probe_back() -> bool:
            try:
                async with Kp2pLiveSetupSession(target) as check_session:
                    req = build_readonly_envelope(
                        target.username, target.password, {"IPCam": {"DeviceInfo": {}}}
                    )
                    reply = await check_session.execute(req)
                    return isinstance(reply.get("IPCam"), dict)
            except (NvrError, TimeoutError, OSError):
                return False

        report["reboot_return_sec"] = await measure_reboot_return_sec(
            _trigger_reboot, _probe_back
        )

    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report_out:
        Path(args.report_out).resolve().write_text(rendered, encoding="utf-8")
        sys.stderr.write(f"[h0b] Wrote sanitized report -> {args.report_out}\n")
    else:
        sys.stdout.write(rendered)
    return 0 if report.get("all_restored_ok") else 1


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - CLI entrypoint
    """Execute the Phase H0b write-probe / restore CLI and return a POSIX exit status."""
    args = _parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except (NvrError, OSError) as exc:
        sys.stderr.write(f"[h0b] ERROR: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
