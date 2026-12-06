"""MediaMTX loopback YAML generator, ICE host discovery, and Control API v3 client.

Architectural Layer: Application Service / Media Infrastructure Adapter.
Security Invariant: Loopback listeners bind strictly to 127.0.0.1 with internal auth.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import secrets
import socket
from http import HTTPStatus
from pathlib import Path
from urllib.parse import quote

from app.config import AppConstants
from app.domain.errors import MediaServerError, ValidationError
from app.domain.interfaces import FormHttpClient
from app.services.http_client import HttpTransportError, UrllibFormHttpClient
from app.services.providers.rtsp_provider import validate_rtsp_url

_PATH_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SRT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_TAILSCALE_NET = ipaddress.IPv4Network(AppConstants.MEDIAMTX_TAILSCALE_CIDR)


def validate_camera_slug(camera_id: str) -> str:
    """Validate canonical safe camera slug for MediaMTX paths and filenames."""
    clean = camera_id.strip()
    if not _PATH_SLUG_RE.fullmatch(clean):
        raise ValidationError(f"Unsafe camera slug for MediaMTX path: {camera_id!r}")
    return clean


def _is_advertisable_ipv4(raw_ip: str) -> bool:
    """Return True for valid unicast LAN or Tailscale IPv4 addresses (excluding loopback)."""
    try:
        addr = ipaddress.IPv4Address(raw_ip.strip())
    except ValueError:
        return False
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast:
        return False
    return addr.is_private or (addr in _TAILSCALE_NET)


def detect_webrtc_ice_hosts(
    extra_hosts_csv: str | None = None,
    candidate_ips: list[str] | None = None,
) -> list[str]:
    """Collect deduplicated non-loopback LAN/Tailscale IPv4s plus valid user overrides."""
    discovered: list[str] = []
    seen: set[str] = set()

    if candidate_ips is None:
        raw_candidates: list[str] = []
        try:
            _, _, ips = socket.gethostbyname_ex(socket.gethostname())
            raw_candidates.extend(ips)
        except OSError:
            pass
    else:
        raw_candidates = list(candidate_ips)

    for raw in raw_candidates:
        cleaned = raw.strip()
        if _is_advertisable_ipv4(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            discovered.append(cleaned)

    if extra_hosts_csv:
        for item in extra_hosts_csv.split(","):
            host = item.strip()
            if not host:
                continue
            try:
                ipaddress.ip_address(host)
            except ValueError as exc:
                raise ValidationError(f"Invalid WebRTC additional host IP: {host!r}") from exc
            if host not in seen:
                seen.add(host)
                discovered.append(host)

    return discovered


def build_rtsp_url(
    path_name: str,
    username: str | None = None,
    password: str | None = None,
    host: str = AppConstants.MEDIAMTX_LOOPBACK_HOST,
    port: int = AppConstants.MEDIAMTX_RTSP_PORT,
) -> str:
    """Construct loopback RTSP URL with optional URL-encoded internal credentials."""
    clean_path = validate_camera_slug(path_name)
    if username and password:
        creds = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    else:
        creds = ""
    return f"rtsp://{creds}{host}:{port}/{clean_path}"


def build_srt_publish_url(
    path_name: str,
    username: str,
    password: str,
    host: str = AppConstants.MEDIAMTX_LOOPBACK_HOST,
    port: int = AppConstants.MEDIAMTX_SRT_PORT,
) -> str:
    """Construct loopback SRT publish URL (``streamid=publish:<path>:<user>:<pass>``).

    FFmpeg does not percent-decode ``streamid``, so credentials are restricted to
    URL-safe token characters instead of being escaped.
    """
    clean_path = validate_camera_slug(path_name)
    if not _SRT_TOKEN_RE.fullmatch(username) or not _SRT_TOKEN_RE.fullmatch(password):
        raise ValidationError("SRT credentials must be 1-128 chars of [A-Za-z0-9_-]")
    stream_id = f"publish:{clean_path}:{username}:{password}"
    return f"srt://{host}:{port}?streamid={stream_id}"


def generate_internal_secret() -> str:
    """Generate high-entropy per-boot internal MediaMTX credential."""
    return secrets.token_urlsafe(24)


def _camera_audio_run_on_demand(
    raw_path: str,
    audio_path: str,
    internal_user: str,
    internal_password: str,
) -> str:
    """Build zero-video-transcode FFmpeg command (video copy + 48 kHz Opus) for HEVC WebRTC audio."""
    src_url = build_rtsp_url(raw_path, internal_user, internal_password)
    dst_url = build_rtsp_url(audio_path, internal_user, internal_password)
    return (
        f"ffmpeg -hide_banner -loglevel error -fflags +igndts -rtsp_transport tcp "
        f"-analyzeduration {AppConstants.MEDIAMTX_FFMPEG_PROBE_US} "
        f"-probesize {AppConstants.MEDIAMTX_FFMPEG_PROBESIZE_BYTES} "
        f"-i {src_url} "
        f"-c:v copy "
        f"-af {AppConstants.MEDIAMTX_AUDIO_RESAMPLE_FILTER} "
        f"-c:a libopus -ar {AppConstants.MEDIAMTX_OPUS_SAMPLE_RATE} "
        f"-ac {AppConstants.MEDIAMTX_OPUS_CHANNELS} "
        f"-b:a {AppConstants.MEDIAMTX_OPUS_BITRATE} "
        f"-f rtsp -rtsp_transport tcp -pkt_size {AppConstants.MEDIAMTX_RTSP_RTP_PKT_SIZE} "
        f"{dst_url}"
    )


def _camera_live_run_on_demand(
    raw_path: str,
    live_path: str,
    internal_user: str,
    internal_password: str,
) -> str:
    """Build single-line FFmpeg compat command for non-HEVC browser WebRTC clients."""
    src_url = build_rtsp_url(raw_path, internal_user, internal_password)
    dst_url = build_rtsp_url(live_path, internal_user, internal_password)
    return (
        f"ffmpeg -hide_banner -loglevel error -rtsp_transport tcp "
        f"-analyzeduration {AppConstants.MEDIAMTX_FFMPEG_PROBE_US} "
        f"-probesize {AppConstants.MEDIAMTX_FFMPEG_PROBESIZE_BYTES} "
        f"-i {src_url} "
        f"-c:v libx264 -preset ultrafast -tune zerolatency "
        f"-pix_fmt {AppConstants.MEDIAMTX_VIDEO_PIX_FMT} "
        f"-af {AppConstants.MEDIAMTX_AUDIO_RESAMPLE_FILTER} "
        f"-c:a libopus -ar {AppConstants.MEDIAMTX_OPUS_SAMPLE_RATE} "
        f"-ac {AppConstants.MEDIAMTX_OPUS_CHANNELS} "
        f"-b:a {AppConstants.MEDIAMTX_OPUS_BITRATE} "
        f"-f rtsp -rtsp_transport tcp -pkt_size {AppConstants.MEDIAMTX_RTSP_RTP_PKT_SIZE} "
        f"{dst_url}"
    )


def validate_segment_duration_sec(segment_sec: int) -> int:
    """Validate customizable global or per-camera segment duration (30s..3600s)."""
    if not (AppConstants.MIN_SEGMENT_SEC <= segment_sec <= AppConstants.MAX_SEGMENT_SEC):
        raise ValidationError(
            f"segment_sec must be in {AppConstants.MIN_SEGMENT_SEC}.."
            f"{AppConstants.MAX_SEGMENT_SEC}, got {segment_sec}"
        )
    return segment_sec


def _render_single_camera_paths(
    camera_id: str,
    internal_user: str,
    internal_password: str,
    pull_rtsp_url: str | None = None,
    segment_sec_override: int | None = None,
    record_enabled: bool = True,
    source_on_demand: bool = False,
) -> list[str]:
    """Render ``cam_<id>``, ``cam_<id>_audio`` (copy+Opus), and ``cam_<id>_live`` YAML lines."""
    slug = validate_camera_slug(camera_id)
    raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{slug}"
    audio_path = f"{raw_path}{AppConstants.MEDIAMTX_AUDIO_SUFFIX}"
    live_path = f"{raw_path}{AppConstants.MEDIAMTX_LIVE_SUFFIX}"
    audio_cmd = _camera_audio_run_on_demand(raw_path, audio_path, internal_user, internal_password)
    live_cmd = _camera_live_run_on_demand(raw_path, live_path, internal_user, internal_password)
    record_flag = "yes" if record_enabled else "no"
    if pull_rtsp_url is not None:
        clean_url = validate_rtsp_url(pull_rtsp_url)
        sod_flag = "yes" if source_on_demand else "no"
        raw_lines = [
            f"  {raw_path}:",
            f"    source: {json.dumps(clean_url)}",
            f"    sourceOnDemand: {sod_flag}",
            f"    rtspTransport: {AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT}",
            f"    record: {record_flag}",
        ]
        if source_on_demand:
            raw_lines.append(
                f"    sourceOnDemandCloseAfter: {AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER}"
            )
    else:
        raw_lines = [
            f"  {raw_path}:",
            "    source: publisher",
            f"    record: {record_flag}",
        ]
    if segment_sec_override is not None:
        valid_override = validate_segment_duration_sec(segment_sec_override)
        raw_lines.append(f"    recordSegmentDuration: {valid_override}s")
    return [
        *raw_lines,
        f"  {audio_path}:",
        "    source: publisher",
        "    record: no",
        f"    runOnDemand: {json.dumps(audio_cmd)}",
        "    runOnDemandRestart: yes",
        f"    runOnDemandCloseAfter: {AppConstants.MEDIAMTX_RUN_ON_DEMAND_CLOSE_AFTER}",
        f"  {live_path}:",
        "    source: publisher",
        "    record: no",
        f"    runOnDemand: {json.dumps(live_cmd)}",
        "    runOnDemandRestart: yes",
        f"    runOnDemandCloseAfter: {AppConstants.MEDIAMTX_RUN_ON_DEMAND_CLOSE_AFTER}",
    ]


def render_mediamtx_config(
    camera_ids: list[str],
    internal_password: str,
    storage_dir: Path = Path(AppConstants.DEFAULT_STORAGE_DIR),
    segment_sec: int = AppConstants.DEFAULT_SEGMENT_SEC,
    webrtc_ice_hosts: list[str] | None = None,
    segment_complete_cmd: str | None = None,
    internal_user: str = AppConstants.MEDIAMTX_INTERNAL_USER,
    pull_sources: dict[str, str] | None = None,
    camera_segment_overrides: dict[str, int] | None = None,
    camera_record_enabled: dict[str, bool] | None = None,
    camera_source_on_demand: dict[str, bool] | None = None,
) -> str:
    """Render locked-down MediaMTX YAML configuration enforcing 127.0.0.1 + internal auth."""
    if not internal_password or not internal_user:
        raise ValidationError("MediaMTX internal credentials must not be empty")
    validate_segment_duration_sec(segment_sec)

    record_template = str(storage_dir / "recordings" / "%path" / "%Y-%m-%d_%H-%M-%S-%f")
    ice_hosts = webrtc_ice_hosts or []
    lines = [
        "logLevel: info",
        "logDestinations: [stdout]",
        "rtsp: yes",
        f"rtspAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_RTSP_PORT}",
        "rtmp: no",
        "moq: no",
        "srt: yes",
        f"srtAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_SRT_PORT}",
        "hls: yes",
        f"hlsAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_HLS_PORT}",
        "webrtc: yes",
        f"webrtcAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_WEBRTC_PORT}",
        f"webrtcLocalUDPAddress: :{AppConstants.MEDIAMTX_ICE_PORT}",
        f"webrtcLocalTCPAddress: :{AppConstants.MEDIAMTX_ICE_PORT}",
        f"webrtcAdditionalHosts: {json.dumps(ice_hosts)}",
        "api: yes",
        f"apiAddress: {AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_API_PORT}",
        "authMethod: internal",
        "authInternalUsers:",
        f"  - user: {json.dumps(internal_user)}",
        f"    pass: {json.dumps(internal_password)}",
        "    ips: []",
        "    permissions:",
        "      - action: publish",
        "      - action: read",
        "      - action: playback",
        "      - action: api",
        "pathDefaults:",
        "  record: yes",
        f"  recordPath: {json.dumps(record_template)}",
        f"  recordFormat: {AppConstants.MEDIAMTX_RECORD_FORMAT}",
        f"  recordSegmentDuration: {segment_sec}s",
        f"  recordDeleteAfter: {AppConstants.MEDIAMTX_RECORD_DELETE_AFTER}",
    ]
    if segment_complete_cmd:
        lines.append(f"  runOnRecordSegmentComplete: {json.dumps(segment_complete_cmd)}")

    pull_map = pull_sources or {}
    seg_overrides = camera_segment_overrides or {}
    rec_map = camera_record_enabled or {}
    sod_map = camera_source_on_demand or {}
    lines.append("paths:")
    if not camera_ids:
        lines.append("  all_others:")
        lines.append("    source: publisher")
    else:
        for cid in camera_ids:
            lines.extend(
                _render_single_camera_paths(
                    cid,
                    internal_user,
                    internal_password,
                    pull_rtsp_url=pull_map.get(cid),
                    segment_sec_override=seg_overrides.get(cid),
                    record_enabled=rec_map.get(cid, True),
                    source_on_demand=sod_map.get(cid, False),
                )
            )

    return "\n".join(lines) + "\n"


class MediaMtxControlClient:
    """Async MediaMTX v3 Control API client operating strictly against loopback."""

    def __init__(
        self,
        internal_password: str,
        internal_user: str = AppConstants.MEDIAMTX_INTERNAL_USER,
        http_client: FormHttpClient | None = None,
        base_url: str | None = None,
    ) -> None:
        if not internal_password or not internal_user:
            raise ValidationError("MediaMTX Control API credentials must be non-empty")
        self._user = internal_user
        self._password = internal_password
        self._http = http_client or UrllibFormHttpClient()
        self._base_url = (
            base_url
            or f"http://{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_API_PORT}"
        ).rstrip("/")

    def _auth_headers(self) -> dict[str, str]:
        token = base64.b64encode(f"{self._user}:{self._password}".encode()).decode("ascii")
        return {"Authorization": f"Basic {token}", "Connection": "close"}

    async def upsert_camera_paths(
        self,
        camera_id: str,
        pull_rtsp_url: str | None = None,
        segment_sec_override: int | None = None,
        record_enabled: bool = True,
        source_on_demand: bool = False,
    ) -> None:
        """Register or update raw recording, zero-video-transcode audio, and live compat paths."""
        slug = validate_camera_slug(camera_id)
        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{slug}"
        audio_path = f"{raw_path}{AppConstants.MEDIAMTX_AUDIO_SUFFIX}"
        live_path = f"{raw_path}{AppConstants.MEDIAMTX_LIVE_SUFFIX}"
        audio_cmd = _camera_audio_run_on_demand(raw_path, audio_path, self._user, self._password)
        live_cmd = _camera_live_run_on_demand(raw_path, live_path, self._user, self._password)

        if pull_rtsp_url is not None:
            raw_body: dict[str, object] = {
                "source": validate_rtsp_url(pull_rtsp_url),
                "sourceOnDemand": bool(source_on_demand),
                "rtspTransport": AppConstants.MEDIAMTX_RTSP_PULL_TRANSPORT,
                "record": bool(record_enabled),
            }
            if source_on_demand:
                raw_body["sourceOnDemandCloseAfter"] = (
                    AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER
                )
        else:
            raw_body = {"source": "publisher", "record": bool(record_enabled)}
        if segment_sec_override is not None:
            valid_sec = validate_segment_duration_sec(segment_sec_override)
            raw_body["recordSegmentDuration"] = f"{valid_sec}s"

        await self._upsert_path(raw_path, raw_body)
        await self._upsert_path(
            audio_path,
            {
                "source": "publisher",
                "record": False,
                "runOnDemand": audio_cmd,
                "runOnDemandRestart": True,
                "runOnDemandCloseAfter": AppConstants.MEDIAMTX_RUN_ON_DEMAND_CLOSE_AFTER,
            },
        )
        await self._upsert_path(
            live_path,
            {
                "source": "publisher",
                "record": False,
                "runOnDemand": live_cmd,
                "runOnDemandRestart": True,
                "runOnDemandCloseAfter": AppConstants.MEDIAMTX_RUN_ON_DEMAND_CLOSE_AFTER,
            },
        )

    async def _upsert_path(self, path_name: str, body: dict[str, object]) -> None:
        """PATCH existing MediaMTX path first (zero boot-log errors), falling back to POST add."""
        headers = self._auth_headers()
        patch_url = f"{self._base_url}/v3/config/paths/patch/{path_name}"
        try:
            status, text = await self._http.request_json(
                "PATCH", patch_url, body, headers, AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC
            )
        except HttpTransportError as exc:
            raise MediaServerError(f"MediaMTX API patch failed for {path_name}: {exc}") from exc

        if status in (HTTPStatus.OK, HTTPStatus.CREATED):
            return
        if status in (HTTPStatus.NOT_FOUND, HTTPStatus.BAD_REQUEST):
            add_url = f"{self._base_url}/v3/config/paths/add/{path_name}"
            try:
                a_status, a_text = await self._http.request_json(
                    "POST", add_url, body, headers, AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC
                )
            except HttpTransportError as exc:
                raise MediaServerError(f"MediaMTX API add failed for {path_name}: {exc}") from exc
            if a_status in (HTTPStatus.OK, HTTPStatus.CREATED):
                return
            raise MediaServerError(
                f"MediaMTX API add rejected {path_name}: HTTP {a_status} {a_text[:120]}"
            )
        raise MediaServerError(
            f"MediaMTX API patch rejected {path_name}: HTTP {status} {text[:120]}"
        )

    async def delete_camera_paths(self, camera_id: str) -> None:
        """Remove raw, audio-opus, and live compat MediaMTX paths, ignoring 404 absence."""
        slug = validate_camera_slug(camera_id)
        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{slug}"
        audio_path = f"{raw_path}{AppConstants.MEDIAMTX_AUDIO_SUFFIX}"
        live_path = f"{raw_path}{AppConstants.MEDIAMTX_LIVE_SUFFIX}"
        headers = self._auth_headers()
        for path_name in (live_path, audio_path, raw_path):
            url = f"{self._base_url}/v3/config/paths/delete/{path_name}"
            try:
                status, text = await self._http.request_json(
                    "DELETE", url, None, headers, AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC
                )
            except HttpTransportError as exc:
                raise MediaServerError(f"MediaMTX delete failed for {path_name}: {exc}") from exc
            if status not in (HTTPStatus.OK, HTTPStatus.NO_CONTENT, HTTPStatus.NOT_FOUND):
                raise MediaServerError(
                    f"MediaMTX delete rejected {path_name}: HTTP {status} {text[:120]}"
                )

    def _parse_json_object(self, body: str, operation: str) -> dict[str, object]:
        """Decode MediaMTX Control API JSON response strictly as a dictionary."""
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MediaServerError(f"Malformed MediaMTX {operation} JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise MediaServerError(f"Expected JSON object from MediaMTX {operation}")
        return parsed

    async def patch_path_recording(
        self,
        camera_id: str,
        record: bool,
        source_on_demand: bool | None = None,
        source_on_demand_close_after: str | None = None,
    ) -> None:
        """Hot-patch ``record`` (and optional RTSP ``sourceOnDemand``) on ``cam_<id>``."""
        slug = validate_camera_slug(camera_id)
        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{slug}"
        body: dict[str, object] = {"record": bool(record)}
        if source_on_demand is not None:
            body["sourceOnDemand"] = bool(source_on_demand)
        if source_on_demand_close_after is not None:
            clean_close = source_on_demand_close_after.strip()
            if not clean_close:
                raise ValidationError("source_on_demand_close_after must be non-empty")
            body["sourceOnDemandCloseAfter"] = clean_close

        patch_url = f"{self._base_url}/v3/config/paths/patch/{raw_path}"
        try:
            status, text = await self._http.request_json(
                "PATCH",
                patch_url,
                body,
                self._auth_headers(),
                AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC,
            )
        except HttpTransportError as exc:
            raise MediaServerError(
                f"MediaMTX recording hot-patch failed for {raw_path}: {exc}"
            ) from exc
        if status not in (HTTPStatus.OK, HTTPStatus.CREATED):
            raise MediaServerError(
                f"MediaMTX recording hot-patch rejected {raw_path}: HTTP {status} {text[:120]}"
            )

    async def get_path(self, path_name: str) -> dict[str, object] | None:
        """Query ``GET /v3/paths/get/<name>`` runtime state, returning None if 404."""
        clean_name = validate_camera_slug(path_name)
        url = f"{self._base_url}/v3/paths/get/{clean_name}"
        try:
            status, body = await self._http.get_json(
                url, self._auth_headers(), AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC
            )
        except HttpTransportError as exc:
            raise MediaServerError(
                f"MediaMTX get_path network failure for {clean_name}: {exc}"
            ) from exc
        if status == HTTPStatus.NOT_FOUND:
            return None
        if status != HTTPStatus.OK:
            raise MediaServerError(
                f"MediaMTX get_path returned HTTP {status} for {clean_name}: {body[:120]}"
            )
        return self._parse_json_object(body, "get_path")

    async def list_paths(self) -> dict[str, object]:
        """Query ``GET /v3/paths/list`` runtime state from loopback MediaMTX API."""
        url = f"{self._base_url}/v3/paths/list"
        try:
            status, body = await self._http.get_json(
                url, self._auth_headers(), AppConstants.MEDIAMTX_HTTP_TIMEOUT_SEC
            )
        except HttpTransportError as exc:
            raise MediaServerError(f"MediaMTX list_paths network failure: {exc}") from exc
        if status != HTTPStatus.OK:
            raise MediaServerError(f"MediaMTX list_paths returned HTTP {status}: {body[:120]}")
        return self._parse_json_object(body, "list_paths")
