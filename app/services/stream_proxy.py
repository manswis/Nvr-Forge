"""Authenticated loopback MediaMTX WHEP and HLS reverse-proxy service.

Architectural Layer: Application Service / Media Streaming Proxy.
Security Invariant: Upstream targets strictly 127.0.0.1:8889 (WHEP) and 127.0.0.1:8888 (HLS)
with injected per-boot internal credentials, rewriting WHEP Location headers back to /stream/.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http import HTTPStatus
from urllib.parse import urlsplit

import httpx

from app.config import AppConstants
from app.domain.enums import CameraDriver
from app.domain.errors import MediaServerError, ResourceNotFoundError, ValidationError
from app.domain.interfaces import CameraRepository, Clock, ProxyHttpClient, RecorderIpcClient
from app.domain.models import CameraRecord
from app.services.mediamtx_manager import MediaMtxControlClient, validate_camera_slug
from app.services.retention_reaper import SystemClock

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_HLS_ASSET_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_FORWARDED_RESP_HEADERS = frozenset(
    {"content-type", "etag", "link", "accept-patch", "cache-control"}
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProxyResponse:
    """Normalized upstream response returned to FastAPI stream router."""

    status_code: int
    headers: dict[str, str]
    body: bytes


def parse_stream_variant(stream_slug: str) -> tuple[str, str]:
    """Parse ``<camera_id>``, ``<camera_id>_audio``, or ``<camera_id>_live`` into ``(id, suffix)``."""
    clean = stream_slug.strip()
    for suffix in (AppConstants.MEDIAMTX_LIVE_SUFFIX, AppConstants.MEDIAMTX_AUDIO_SUFFIX):
        if clean.endswith(suffix):
            return validate_camera_slug(clean[: -len(suffix)]), suffix
    return validate_camera_slug(clean), ""


def parse_stream_slug(stream_slug: str) -> tuple[str, bool]:
    """Parse ``<camera_id>`` or ``<camera_id>_live`` returning ``(camera_id, use_live_compat)``."""
    cam_id, suffix = parse_stream_variant(stream_slug)
    return cam_id, suffix == AppConstants.MEDIAMTX_LIVE_SUFFIX


def validate_whep_session_id(session_id: str) -> str:
    """Validate WHEP trickle-ICE/teardown session token against traversal/injection."""
    clean = session_id.strip()
    if not _SESSION_ID_RE.fullmatch(clean):
        raise ValidationError(f"Invalid WHEP session identifier: {session_id!r}")
    return clean


def validate_hls_asset(asset_name: str) -> str:
    """Validate HLS playlist or segment asset filename strictly."""
    clean = asset_name.strip()
    if ".." in clean or not _HLS_ASSET_RE.fullmatch(clean):
        raise ValidationError(f"Unsafe HLS asset name: {asset_name!r}")
    if not any(clean.lower().endswith(ext) for ext in AppConstants.STREAM_ALLOWED_HLS_EXTS):
        raise ValidationError(f"Disallowed HLS asset extension: {asset_name!r}")
    return clean


def rewrite_whep_location(raw_location: str, mtx_path: str, stream_slug: str) -> str:
    """Rewrite MediaMTX ``Location: /cam_<id>.../whep/<sid>`` to ``/stream/<slug>/whep/<sid>``."""
    parsed_path = urlsplit(raw_location.strip()).path
    expected_prefix = f"/{mtx_path}/whep/"
    if parsed_path.startswith(expected_prefix):
        suffix = parsed_path[len(expected_prefix) :]
        return f"/stream/{stream_slug}/whep/{suffix}"
    return raw_location.strip()


class HttpxProxyClient:
    """Async httpx adapter implementing Domain ProxyHttpClient for loopback MediaMTX."""

    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:
        """Forward HTTP request to loopback MediaMTX without following external redirects."""
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=timeout_sec) as client:
                resp = await client.request(method=method, url=url, headers=headers, content=content)
        except httpx.HTTPError as exc:
            raise MediaServerError(f"MediaMTX proxy request failed: {exc}") from exc
        return resp.status_code, {k.lower(): v for k, v in resp.headers.items()}, resp.content


def _wake_error_response(status_code: int, wake_status: str, detail: str) -> ProxyResponse:
    """Build typed JSON error response for disabled, paused, busy, or timed-out live wakes."""
    payload = json.dumps({"detail": detail, "wake_status": wake_status}).encode("utf-8")
    return ProxyResponse(
        status_code=status_code,
        headers={
            "content-type": "application/json",
            "x-nvr-wake-status": wake_status,
        },
        body=payload,
    )


class StreamProxyService:
    """Proxies authenticated WebRTC WHEP and HLS requests to loopback MediaMTX."""

    def __init__(
        self,
        camera_repo: CameraRepository,
        internal_password: str,
        internal_user: str = AppConstants.MEDIAMTX_INTERNAL_USER,
        http_client: ProxyHttpClient | None = None,
        webrtc_base_url: str | None = None,
        hls_base_url: str | None = None,
        ipc_client: RecorderIpcClient | None = None,
        mediamtx: MediaMtxControlClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        if not internal_password or not internal_user:
            raise ValidationError("StreamProxyService requires non-empty MediaMTX credentials")
        self._camera_repo = camera_repo
        self._http = http_client or HttpxProxyClient()
        self._ipc = ipc_client
        self._mediamtx = mediamtx
        self._sleep = sleep_fn or asyncio.sleep
        self._clock = clock or SystemClock()
        token = base64.b64encode(f"{internal_user}:{internal_password}".encode()).decode("ascii")
        self._auth_header = f"Basic {token}"
        self._webrtc_base = (
            webrtc_base_url
            or f"http://{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_WEBRTC_PORT}"
        ).rstrip("/")
        self._hls_base = (
            hls_base_url
            or f"http://{AppConstants.MEDIAMTX_LOOPBACK_HOST}:{AppConstants.MEDIAMTX_HLS_PORT}"
        ).rstrip("/")

    def _resolve_camera_and_path(self, stream_slug: str) -> tuple[CameraRecord, str, str]:
        """Validate camera existence and compute ``(camera, clean_slug, mediamtx_path_name)``."""
        camera_id, suffix = parse_stream_variant(stream_slug)
        cam = self._camera_repo.get_by_id(camera_id)
        if cam is None:
            raise ResourceNotFoundError(f"Camera {camera_id!r} not found")
        return cam, f"{camera_id}{suffix}", f"{AppConstants.MEDIAMTX_PATH_PREFIX}{camera_id}{suffix}"

    async def _safe_get_path(
        self,
        mediamtx: MediaMtxControlClient,
        raw_path: str,
    ) -> dict[str, object] | None:
        """Query single-path MediaMTX runtime state safely, returning None on error."""
        try:
            return await mediamtx.get_path(raw_path)
        except MediaServerError:
            return None

    async def _request_live_status(
        self,
        ipc: RecorderIpcClient,
        camera_id: str,
    ) -> str | None:
        """Invoke ``request_live`` over UDS IPC and return normalized status string or None."""
        try:
            reply = await ipc.call("request_live", {"camera_id": camera_id})
        except (OSError, TimeoutError):
            return None
        data = reply.get("data")
        if reply.get("ok") and isinstance(data, dict):
            return str(data.get("status", ""))
        return None

    async def _ensure_kp2p_stream_ready(
        self,
        camera_id: str,
        ipc: RecorderIpcClient,
        mediamtx: MediaMtxControlClient,
    ) -> ProxyResponse | None:
        """Wake an idle KP2P camera on-demand and wait up to 8s for MediaMTX readiness."""
        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{camera_id}"
        info = await self._safe_get_path(mediamtx, raw_path)
        status = await self._request_live_status(ipc, camera_id)
        if status == "paused":
            return _wake_error_response(
                int(HTTPStatus.CONFLICT), "paused", "Camera is paused for mobile app"
            )
        if status == "busy":
            return _wake_error_response(
                int(HTTPStatus.CONFLICT), "busy", "Camera busy (mobile app active)"
            )
        if info is not None and bool(info.get("ready")):
            return None

        deadline = self._clock.monotonic() + AppConstants.LIVE_WAKE_TIMEOUT_SEC
        while self._clock.monotonic() < deadline:
            await self._sleep(AppConstants.LIVE_WAKE_POLL_SEC)
            info = await self._safe_get_path(mediamtx, raw_path)
            if info is not None and bool(info.get("ready")):
                return None

        final_status = await self._request_live_status(ipc, camera_id)
        if final_status == "busy":
            return _wake_error_response(
                int(HTTPStatus.CONFLICT), "busy", "Camera busy (mobile app active)"
            )
        return _wake_error_response(
            int(HTTPStatus.GATEWAY_TIMEOUT),
            "timeout",
            "Timed out waiting for camera to wake",
        )

    def _filter_headers(
        self,
        raw_headers: dict[str, str],
        mtx_path: str | None = None,
        stream_slug: str | None = None,
    ) -> dict[str, str]:
        """Pass only safe streaming headers downstream, rewriting WHEP Location when present."""
        out: dict[str, str] = {}
        for key, value in raw_headers.items():
            lower = key.lower()
            if lower in _FORWARDED_RESP_HEADERS:
                out[key] = value
            elif lower == "location" and mtx_path is not None and stream_slug is not None:
                out["Location"] = rewrite_whep_location(value, mtx_path, stream_slug)
        return out

    async def proxy_whep_offer(
        self,
        stream_slug: str,
        sdp_body: bytes,
        content_type: str = "application/sdp",
    ) -> ProxyResponse:
        """Proxy WebRTC WHEP SDP offer, waking idle KP2P cameras on-demand when needed."""
        if len(sdp_body) > AppConstants.STREAM_PROXY_MAX_BODY_BYTES:
            raise ValidationError("WHEP SDP payload exceeds maximum size")
        cam, clean_slug, mtx_path = self._resolve_camera_and_path(stream_slug)
        if not cam.enabled:
            return _wake_error_response(
                int(HTTPStatus.CONFLICT), "disabled", "Camera is disabled"
            )
        if (
            self._ipc is not None
            and self._mediamtx is not None
            and cam.driver != CameraDriver.RTSP.value
        ):
            wake_err = await self._ensure_kp2p_stream_ready(cam.id, self._ipc, self._mediamtx)
            if wake_err is not None:
                return wake_err

        url = f"{self._webrtc_base}/{mtx_path}/whep"
        headers = {"Authorization": self._auth_header, "Content-Type": content_type}
        status, resp_headers, body = await self._http.forward(
            "POST", url, headers, sdp_body, AppConstants.STREAM_PROXY_TIMEOUT_SEC
        )
        sdp_lower = body.decode("ascii", errors="ignore").lower()
        logger.info(
            "WHEP offer slug=%s status=%s has_video=%s has_audio=%s has_opus=%s",
            clean_slug,
            status,
            "m=video" in sdp_lower,
            "m=audio" in sdp_lower,
            "opus/" in sdp_lower,
        )
        return ProxyResponse(
            status_code=status,
            headers=self._filter_headers(resp_headers, mtx_path=mtx_path, stream_slug=clean_slug),
            body=body,
        )

    async def proxy_whep_session(
        self,
        method: str,
        stream_slug: str,
        session_id: str,
        body: bytes = b"",
        content_type: str | None = None,
    ) -> ProxyResponse:
        """Proxy WHEP trickle-ICE PATCH or teardown DELETE (releasing on-demand lease)."""
        upper = method.upper()
        if upper not in ("PATCH", "DELETE"):
            raise ValidationError(f"Unsupported WHEP session method: {method!r}")
        if len(body) > AppConstants.STREAM_PROXY_MAX_BODY_BYTES:
            raise ValidationError("WHEP session payload exceeds maximum size")
        cam, clean_slug, mtx_path = self._resolve_camera_and_path(stream_slug)
        clean_sid = validate_whep_session_id(session_id)
        url = f"{self._webrtc_base}/{mtx_path}/whep/{clean_sid}"
        headers = {"Authorization": self._auth_header}
        if content_type:
            headers["Content-Type"] = content_type
        status, resp_headers, resp_body = await self._http.forward(
            upper, url, headers, body, AppConstants.STREAM_PROXY_TIMEOUT_SEC
        )
        if upper == "DELETE" and self._ipc is not None:
            try:
                await self._ipc.call("release_live", {"camera_id": cam.id})
            except (OSError, TimeoutError):
                pass
        return ProxyResponse(
            status_code=status,
            headers=self._filter_headers(resp_headers, mtx_path=mtx_path, stream_slug=clean_slug),
            body=resp_body,
        )

    async def proxy_hls_asset(self, stream_slug: str, asset_name: str) -> ProxyResponse:
        """Proxy authenticated HLS playlist (``.m3u8``) or segment asset from MediaMTX."""
        _, _, mtx_path = self._resolve_camera_and_path(stream_slug)
        clean_asset = validate_hls_asset(asset_name)
        url = f"{self._hls_base}/{mtx_path}/{clean_asset}"
        headers = {"Authorization": self._auth_header}
        status, resp_headers, resp_body = await self._http.forward(
            "GET", url, headers, b"", AppConstants.STREAM_PROXY_TIMEOUT_SEC
        )
        return ProxyResponse(
            status_code=status,
            headers=self._filter_headers(resp_headers),
            body=resp_body,
        )
