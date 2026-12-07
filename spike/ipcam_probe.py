"""Phase H0a Standalone Read-Only IPCam 2.1.0 Firmware Probe & Allowlist Sanitizer CLI.

Never mutates production SQLite and strictly issues ``Method: "get"`` envelopes.
Captures ``CapabilitySet`` plus all candidate ``IPCam`` nodes (including P2PK
``-70`` unsupported-node replies), runs strict allowlist sanitization + PII
hygiene verification, and writes a reviewable fixture under ``tests/fixtures/ipcam/``.

Usage:
    NVR_PASS=<device_pw> python -m spike.ipcam_probe \\
        --device-id JAS5D86233744713 --user admin --out-dir tests/fixtures/ipcam

Optional SNTP container egress check (no camera connection needed):
    python -m spike.ipcam_probe --check-sntp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sqlite3
import struct
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import CameraDriver
from app.domain.errors import NvrError, ResourceNotFoundError, ValidationError
from app.domain.interfaces import BinaryStreamTransport
from app.domain.ipcam_sanitizer import (
    build_fixture_filename,
    sanitize_ipcam_payload,
    scan_fixture_hygiene,
)
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.ws_client import Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.vault import AesGcmVault, decode_master_key_material

_KP2P_DRIVERS = frozenset({CameraDriver.KP2P_CLOUD.value, CameraDriver.KP2P_LAN.value})

_SNTP_LI_VN_MODE_CLIENT = 0x1B  # LI=0, VN=3, Mode=3 (client)
_SNTP_FRAC_SCALE = float(1 << 32)
_SNTP_TIMESTAMPS_OFFSET = 32
_SNTP_UNPACK_FMT = "!IIII"  # T2_sec, T2_frac, T3_sec, T3_frac


class SetupRpcSession(Protocol):
    """Minimal read-only setup RPC session contract for testable H0a probing."""

    async def execute(self, request_body: dict[str, object]) -> dict[str, object]:
        """Execute one IPCam 2.1.0 P2PK 0x50 JSON RPC and return its decoded reply."""
        ...


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Sanitized Phase H0a capture plus its canonical target fixture filename."""

    model: str
    firmware_version: str
    filename: str
    payload: dict[str, object]


def build_readonly_envelope(
    username: str,
    password: str,
    nodes: dict[str, object],
) -> dict[str, object]:
    """Construct a strictly read-only IPCam 2.1.0 ``Method="get"`` envelope."""
    envelope: dict[str, object] = {
        "Version": AppConstants.P2PK_SETUP_VERSION,
        "Method": "get",
        "Authorization": {
            "Verify": "",
            "username": username,
            "password": password,
        },
    }
    envelope.update(nodes)
    return envelope


def _assert_readonly_request(request_body: dict[str, object]) -> None:
    """Fail closed if a non-read-only RPC envelope is ever constructed in H0a."""
    if request_body.get("Method") != "get":
        raise ValidationError(
            f"Phase H0a probe is strictly read-only; refused Method={request_body.get('Method')!r}"
        )


def _extract_device_identity(capability_reply: dict[str, object]) -> tuple[str, str, str]:
    """Extract ``(primary_model, device_model, firmware_version)`` from capability reply."""
    cap_model = ""
    cap_set = capability_reply.get("CapabilitySet")
    if isinstance(cap_set, dict):
        cap_model = str(cap_set.get("model", "")).strip()

    dev_model = AppConstants.HW_FIXTURE_UNKNOWN_MODEL
    raw_fw = AppConstants.HW_FIXTURE_UNKNOWN_FW
    ipcam = capability_reply.get("IPCam")
    if isinstance(ipcam, dict):
        dev_info = ipcam.get("DeviceInfo")
        if isinstance(dev_info, dict):
            dev_model = str(dev_info.get("Model", "")).strip() or dev_model
            raw_fw = str(dev_info.get("FWVersion", "")).strip() or raw_fw

    primary_model = cap_model or dev_model
    return (primary_model, dev_model, raw_fw)


def _build_nested_ipcam_query(dotted_node: str) -> dict[str, object]:
    """Expand ``'V2.System'`` -> ``{'V2': {'System': {}}}`` (including TimeSync + DST)."""
    parts = [part.strip() for part in dotted_node.split(".") if part.strip()]
    if not parts:
        raise ValidationError(f"Invalid empty IPCam probe node: {dotted_node!r}")
    if dotted_node == "SystemOperation.TimeSync":
        return {"SystemOperation": {"TimeSync": {}, "DaylightSavingTime": {}}}
    nested: dict[str, object] = {}
    cursor = nested
    for part in parts[:-1]:
        child: dict[str, object] = {}
        cursor[part] = child
        cursor = child
    cursor[parts[-1]] = {}
    return nested


async def _probe_single_node(
    session: SetupRpcSession,
    username: str,
    password: str,
    node_name: str,
) -> dict[str, object]:
    """Probe one ``IPCam`` node (supports dotted sub-paths) with ``Method='get'``."""
    ipcam_query = _build_nested_ipcam_query(node_name)
    req = build_readonly_envelope(username, password, {"IPCam": ipcam_query})
    _assert_readonly_request(req)
    try:
        return await session.execute(req)
    except (NvrError, TimeoutError, OSError) as exc:
        return {
            "node": node_name,
            "error_type": type(exc).__name__,
            "error_detail": str(exc),
        }


async def run_readonly_probe(
    session: SetupRpcSession,
    *,
    username: str,
    password: str,
    candidate_nodes: Sequence[str] = AppConstants.HW_PROBE_CANDIDATE_NODES,
    delay_sec: float = AppConstants.HW_PROBE_DELAY_BETWEEN_NODES_SEC,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ProbeResult:
    """Run the read-only H0a probe, allowlist-sanitize output, and enforce hygiene checks."""
    cap_req = build_readonly_envelope(
        username,
        password,
        {"IPCam": {"DeviceInfo": {}}, "CapabilitySet": {}},
    )
    _assert_readonly_request(cap_req)
    cap_reply = await session.execute(cap_req)
    primary_model, device_model, raw_fw = _extract_device_identity(cap_reply)

    node_replies: dict[str, object] = {}
    for idx, node in enumerate(candidate_nodes):
        if idx > 0 and delay_sec > 0:
            await sleep_fn(delay_sec)
        node_replies[node] = await _probe_single_node(session, username, password, node)

    raw_bundle: dict[str, object] = {
        "schema_version": AppConstants.HW_FIXTURE_SCHEMA_VERSION,
        "probe_mode": "h0a_readonly",
        "model": primary_model,
        "capability_model": primary_model,
        "device_model": device_model,
        "firmware_version": raw_fw,
        "probed_nodes": list(candidate_nodes),
        "capability_probe": cap_reply,
        "nodes": node_replies,
    }
    sanitized_obj = sanitize_ipcam_payload(raw_bundle)
    if not isinstance(sanitized_obj, dict):  # pragma: no cover - defensive invariant
        raise ValidationError("Sanitized probe bundle must be a JSON object")

    findings = scan_fixture_hygiene(sanitized_obj)
    if findings:
        summary = ", ".join(f"{f.path} ({f.pattern})" for f in findings)
        raise ValidationError(f"Refusing to emit fixture: hygiene scan failed: {summary}")

    clean_model = str(sanitized_obj.get("model", AppConstants.HW_FIXTURE_UNKNOWN_MODEL))
    clean_fw = str(sanitized_obj.get("firmware_version", AppConstants.HW_FIXTURE_UNKNOWN_FW))
    filename = build_fixture_filename(clean_model, clean_fw)
    return ProbeResult(
        model=clean_model,
        firmware_version=clean_fw,
        filename=filename,
        payload=sanitized_obj,
    )


def write_sanitized_fixture(result: ProbeResult, out_dir: Path) -> Path:
    """Persist *result* strictly inside canonicalized *out_dir* after verifying hygiene."""
    findings = scan_fixture_hygiene(result.payload)
    if findings:
        raise ValidationError(f"Refusing to write dirty fixture ({len(findings)} findings)")
    resolved_dir = out_dir.resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    target = (resolved_dir / result.filename).resolve()
    if target.parent != resolved_dir:
        raise ValidationError(f"Fixture path escapes output directory: {result.filename!r}")
    target.write_text(
        json.dumps(result.payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def build_sntp_request() -> bytes:
    """Build a 48-byte RFC 4330 SNTP client request packet."""
    pkt = bytearray(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
    pkt[0] = _SNTP_LI_VN_MODE_CLIENT
    return bytes(pkt)


def parse_sntp_response(raw: bytes, t1_unix: float, t4_unix: float) -> tuple[float, float]:
    """Compute ``(rtt_sec, offset_sec)`` from a 48-byte RFC 4330 SNTP response packet."""
    if len(raw) < AppConstants.HW_PROBE_SNTP_PACKET_BYTES:
        raise ValidationError(
            f"Truncated SNTP reply: expected {AppConstants.HW_PROBE_SNTP_PACKET_BYTES} bytes"
        )
    t2_sec, t2_frac, t3_sec, t3_frac = struct.unpack_from(
        _SNTP_UNPACK_FMT, raw, _SNTP_TIMESTAMPS_OFFSET
    )
    if t2_sec == 0 or t3_sec == 0:
        raise ValidationError("SNTP server returned zero transmit/receive timestamp")
    delta = AppConstants.HW_PROBE_SNTP_NTP_EPOCH_DELTA
    t2_unix = (t2_sec - delta) + (t2_frac / _SNTP_FRAC_SCALE)
    t3_unix = (t3_sec - delta) + (t3_frac / _SNTP_FRAC_SCALE)
    rtt = (t4_unix - t1_unix) - (t3_unix - t2_unix)
    offset = ((t2_unix - t1_unix) + (t3_unix - t4_unix)) / 2.0
    return (rtt, offset)


def check_sntp_offset(
    host: str = AppConstants.HW_PROBE_SNTP_HOST,
    port: int = AppConstants.HW_PROBE_SNTP_PORT,
    timeout_sec: float = AppConstants.HW_PROBE_SNTP_TIMEOUT_SEC,
) -> tuple[float, float]:  # pragma: no cover - live UDP network helper
    """Run one read-only SNTP UDP offset query to confirm container UDP 123 egress."""
    req = build_sntp_request()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout_sec)
        t1 = time.time()
        sock.sendto(req, (host, port))
        raw, _addr = sock.recvfrom(AppConstants.HW_PROBE_SNTP_PACKET_BYTES)
        t4 = time.time()
    return parse_sntp_response(raw, t1, t4)


class Kp2pLiveSetupSession:  # pragma: no cover - live 4G WebSocket relay session
    """Single Stage 2 ``amconv`` session (read-only by default unless ``allow_writes=True``)."""

    def __init__(self, target: SpikeTargetConfig, *, allow_writes: bool = False) -> None:
        self._target = target
        self._allow_writes = allow_writes
        self._locator = NgwRelayLocator()
        self._client = Kp2pRelayClient(transport_factory=WebSocketsTransportFactory())
        self._transport: BinaryStreamTransport | None = None
        self._sid: int = 0

    async def __aenter__(self) -> Self:
        endpoint = await self._locator.locate(self._target.device_id)
        media_target = await self._client._probe_dispatcher(
            endpoint, self._target, self._target.device_id
        )
        transport = await self._client._connect_media_target(
            endpoint=endpoint,
            media_target=media_target,
            use_tls=self._target.use_tls,
            timeout_sec=AppConstants.HANDSHAKE_TIMEOUT_SEC,
        )
        try:
            await self._client._perform_handshake(transport, endpoint, self._target)
        except Exception:
            with suppress(Exception):
                await transport.close()
            raise
        self._transport = transport
        self._sid = endpoint.sid
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._transport is not None:
            with suppress(Exception):
                await self._transport.close()
            self._transport = None

    async def execute(self, request_body: dict[str, object]) -> dict[str, object]:
        if not self._allow_writes:
            _assert_readonly_request(request_body)
        if self._transport is None:
            raise ValidationError("Kp2pLiveSetupSession must be entered before execute()")
        return await self._client.execute_setup_rpc(self._transport, self._sid, request_body)


def load_target_from_readonly_nvr_db(
    camera_id: str,
    data_dir: Path,
    *,
    use_tls: bool = False,
    allow_enabled: bool = False,
    env_master_key: str | None = None,
) -> SpikeTargetConfig:
    """Load KP2P camera credentials strictly via SQLite ``mode=ro`` without touching DB state.

    Verifies the target camera is disabled (``enabled == 0``) unless *allow_enabled*
    is explicitly set so the standalone probe never collides with an active worker.
    """
    resolved_dir = data_dir.resolve()
    db_path = resolved_dir / AppConstants.DB_FILENAME
    if not db_path.is_file():
        raise ValidationError(f"NVR database not found at {db_path}")

    if env_master_key is not None and env_master_key.strip():
        master_key = decode_master_key_material(env_master_key)
    else:
        key_path = resolved_dir / AppConstants.VAULT_MASTER_KEY_FILENAME
        if not key_path.is_file():
            raise ValidationError(f"Vault master key not found at {key_path}")
        master_key = decode_master_key_material(key_path.read_text(encoding="utf-8"))

    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(
        uri,
        uri=True,
        timeout=AppConstants.DB_BUSY_TIMEOUT_MS / 1000.0,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute(
            "SELECT device_id, username, password_enc, channel, driver, enabled "
            "FROM cameras WHERE id = ?",
            (camera_id.strip(),),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise ResourceNotFoundError(f"Camera {camera_id!r} not found in {db_path}")
    driver = str(row["driver"])
    if driver not in _KP2P_DRIVERS:
        raise ValidationError(f"Camera {camera_id!r} uses unsupported driver {driver!r}")
    if bool(row["enabled"]) and not allow_enabled:
        raise ValidationError(
            f"Camera {camera_id!r} is currently enabled; disable it in NVR-Forge before probing"
        )

    vault = AesGcmVault(master_key)
    password = vault.decrypt(str(row["password_enc"]))
    return SpikeTargetConfig(
        device_id=str(row["device_id"]),
        username=str(row["username"]),
        password=password,
        channel=int(row["channel"]),
        duration_sec=0.0,
        use_tls=use_tls,
        probe_setup=False,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the Phase H0a read-only probe."""
    parser = argparse.ArgumentParser(description="NVR-Forge Phase H0a read-only IPCam 2.1.0 probe")
    parser.add_argument("--device-id", default=None, help="Camera EseeID or 10-digit ID")
    parser.add_argument(
        "--from-nvr-camera",
        default=None,
        help="Read camera credentials strictly read-only (?mode=ro) from NVR SQLite + vault",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("NVR_DATA_DIR", AppConstants.DEFAULT_DATA_DIR),
        help="NVR data directory containing nvr.db and .master.key (default: /app/data)",
    )
    parser.add_argument(
        "--allow-enabled",
        action="store_true",
        help="Allow read-only probe even if camera is enabled in NVR-Forge",
    )
    parser.add_argument("--user", default="admin", help="Camera username (default: admin)")
    parser.add_argument("--password", default=None, help="Camera password (prefer NVR_PASS env)")
    parser.add_argument("--channel", type=int, default=0, help="0-based channel index")
    parser.add_argument("--tls", action="store_true", help="Connect via wss:// relay port")
    parser.add_argument(
        "--out-dir",
        default=AppConstants.HW_FIXTURE_DIR_RELATIVE,
        help="Output directory for sanitized fixture JSON (default: tests/fixtures/ipcam)",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print sanitized JSON to stdout without writing a file",
    )
    parser.add_argument(
        "--check-sntp",
        action="store_true",
        help="Run a read-only SNTP UDP 123 offset check (no camera connection needed)",
    )
    parser.add_argument(
        "--sntp-host",
        default=AppConstants.HW_PROBE_SNTP_HOST,
        help="SNTP hostname for --check-sntp (default: pool.ntp.org)",
    )
    return parser.parse_args(argv)


async def _run_cli(args: argparse.Namespace) -> int:  # pragma: no cover - CLI entrypoint
    if args.check_sntp:
        rtt, offset = check_sntp_offset(host=args.sntp_host)
        sntp_summary = {
            "sntp_host": args.sntp_host,
            "rtt_sec": round(rtt, 4),
            "offset_sec": round(offset, 4),
        }
        sys.stdout.write(json.dumps(sntp_summary) + "\n")
        if not args.device_id and not args.from_nvr_camera:
            return 0

    if args.from_nvr_camera:
        target = load_target_from_readonly_nvr_db(
            args.from_nvr_camera,
            Path(args.data_dir),
            use_tls=args.tls,
            allow_enabled=args.allow_enabled,
            env_master_key=os.environ.get("NVR_MASTER_KEY"),
        )
    elif args.device_id:
        password = args.password if args.password is not None else os.environ.get("NVR_PASS", "")
        target = SpikeTargetConfig(
            device_id=args.device_id.strip(),
            username=args.user.strip() or "admin",
            password=password,
            channel=args.channel,
            duration_sec=0.0,
            use_tls=args.tls,
            probe_setup=False,
        )
    else:
        raise ValidationError(
            "Provide --device-id or --from-nvr-camera unless running --check-sntp alone"
        )
    async with Kp2pLiveSetupSession(target) as session:
        result = await run_readonly_probe(
            session,
            username=target.username,
            password=target.password,
        )
    if args.stdout:
        sys.stdout.write(json.dumps(result.payload, indent=2, sort_keys=True) + "\n")
        return 0
    written = write_sanitized_fixture(result, Path(args.out_dir))
    sys.stderr.write(f"[h0a] Wrote sanitized fixture -> {written}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - CLI entrypoint
    """Execute the Phase H0a probe CLI and return a POSIX exit status."""
    args = _parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except (NvrError, OSError) as exc:
        sys.stderr.write(f"[h0a] ERROR: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
