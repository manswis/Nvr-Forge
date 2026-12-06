"""Exhaustive unit tests for MediaMTX authenticated WHEP & HLS reverse proxy."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Self

import httpx
import pytest

from app.config import AppConstants
from app.db.camera_repo import SqliteCameraRepository
from app.db.database import SqliteDatabase
from app.domain.enums import CameraDriver
from app.domain.errors import MediaServerError, ResourceNotFoundError, ValidationError
from app.domain.models import CameraRecord
from app.services.http_client import HttpTransportError
from app.services.mediamtx_manager import MediaMtxControlClient
from app.services.stream_proxy import (
    HttpxProxyClient,
    StreamProxyService,
    parse_stream_slug,
    parse_stream_variant,
    rewrite_whep_location,
    validate_hls_asset,
    validate_whep_session_id,
)


class _StubProxyHttp:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body
        self.calls: list[tuple[str, str, dict[str, str], bytes]] = []

    async def forward(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        timeout_sec: float,
    ) -> tuple[int, dict[str, str], bytes]:
        assert timeout_sec > 0
        self.calls.append((method, url, headers, content))
        return self.status, self.headers, self.body


@pytest.mark.unit
def test_stream_slug_session_hls_validators_and_location_rewrite() -> None:
    """Validates safe slugs, session IDs, HLS filenames, and WHEP Location rewriting."""
    assert parse_stream_slug("cam1") == ("cam1", False)
    assert parse_stream_slug("cam1_live") == ("cam1", True)
    assert parse_stream_variant("cam1") == ("cam1", "")
    assert parse_stream_variant("cam1_audio") == ("cam1", "_audio")
    assert parse_stream_variant("cam1_live") == ("cam1", "_live")
    with pytest.raises(ValidationError):
        parse_stream_slug("../evil")

    assert validate_whep_session_id("abc-123_XYZ") == "abc-123_XYZ"
    for bad_sid in ("", "../x", "a/b", "x" * 129):
        with pytest.raises(ValidationError):
            validate_whep_session_id(bad_sid)

    assert validate_hls_asset("index.m3u8") == "index.m3u8"
    assert validate_hls_asset("seg_001.m4s") == "seg_001.m4s"
    for bad_asset in ("", "../index.m3u8", "sub/index.m3u8", "secret.key", "a.txt"):
        with pytest.raises(ValidationError):
            validate_hls_asset(bad_asset)

    assert (
        rewrite_whep_location("/cam_1_live/whep/sess-99", "cam_1_live", "1_live")
        == "/stream/1_live/whep/sess-99"
    )
    assert (
        rewrite_whep_location("http://127.0.0.1:8889/cam_1/whep/s1", "cam_1", "1")
        == "/stream/1/whep/s1"
    )
    assert rewrite_whep_location("/other/path", "cam_1", "1") == "/other/path"


@pytest.mark.unit
async def test_httpx_proxy_client_success_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers HttpxProxyClient success forwarding and httpx.HTTPError translation."""

    class _FakeResp:
        def __init__(self) -> None:
            self.status_code = 201
            self.headers = {"Content-Type": "application/sdp", "Location": "/cam_1/whep/s1"}
            self.content = b"v=0\r\n"

    class _FakeAsyncClient:
        def __init__(self, fail: bool = False) -> None:
            self._fail = fail

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        async def request(self, **_kwargs: object) -> _FakeResp:
            if self._fail:
                raise httpx.ConnectError("refused")
            return _FakeResp()

    proxy = HttpxProxyClient()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: _FakeAsyncClient(fail=False))
    status, headers, body = await proxy.forward("POST", "http://127.0.0.1:8889/x", {}, b"sdp", 5.0)
    assert status == 201 and headers["content-type"] == "application/sdp" and body == b"v=0\r\n"

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: _FakeAsyncClient(fail=True))
    with pytest.raises(MediaServerError):
        await proxy.forward("POST", "http://127.0.0.1:8889/x", {}, b"sdp", 5.0)


@pytest.mark.unit
async def test_stream_proxy_service_whep_hls_auth_and_errors(tmp_path: Path) -> None:
    """Covers WHEP offer/PATCH/DELETE, HLS proxy, header filtering, and bounds errors."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    cam_repo.upsert(CameraRecord("1", "Cam 1", "6233744713", 0, "admin", "v1:pw"))

    with pytest.raises(ValidationError):
        StreamProxyService(cam_repo, internal_password="")

    http = _StubProxyHttp(
        201,
        {
            "content-type": "application/sdp",
            "location": "/cam_1_live/whep/sess-42",
            "x-internal-debug": "strip-me",
        },
        b"v=0\r\n",
    )
    svc = StreamProxyService(cam_repo, "boot-secret", http_client=http)

    offer = await svc.proxy_whep_offer("1_live", b"v=0\r\n")
    assert offer.status_code == 201
    assert offer.headers["Location"] == "/stream/1_live/whep/sess-42"
    assert "x-internal-debug" not in offer.headers
    assert http.calls[0][1] == "http://127.0.0.1:8889/cam_1_live/whep"
    assert http.calls[0][2]["Authorization"].startswith("Basic ")

    audio_offer = await svc.proxy_whep_offer("1_audio", b"v=0\r\n")
    assert audio_offer.status_code == 201
    assert http.calls[1][1] == "http://127.0.0.1:8889/cam_1_audio/whep"

    patch_r = await svc.proxy_whep_session(
        "PATCH", "1_live", "sess-42", b"a=candidate", "application/trickle-ice-sdpfrag"
    )
    assert patch_r.status_code == 201
    del_r = await svc.proxy_whep_session("DELETE", "1", "sess-42")
    assert del_r.status_code == 201
    hls_r = await svc.proxy_hls_asset("1", "index.m3u8")
    assert hls_r.status_code == 201
    assert http.calls[-1][1] == "http://127.0.0.1:8888/cam_1/index.m3u8"

    # Negative & boundary error paths
    with pytest.raises(ResourceNotFoundError):
        await svc.proxy_whep_offer("missing", b"sdp")
    with pytest.raises(ValidationError):
        await svc.proxy_whep_offer("1", b"x" * (AppConstants.STREAM_PROXY_MAX_BODY_BYTES + 1))
    with pytest.raises(ValidationError):
        await svc.proxy_whep_session("GET", "1", "sess-42")
    with pytest.raises(ValidationError):
        await svc.proxy_whep_session(
            "PATCH", "1", "sess-42", b"x" * (AppConstants.STREAM_PROXY_MAX_BODY_BYTES + 1)
        )


@pytest.mark.unit
async def test_stream_proxy_on_demand_wake_busy_timeout_disabled_and_release(
    tmp_path: Path,
) -> None:
    """Covers Phase R3 WHEP wake/poll/busy/paused/disabled/timeout and DELETE release_live."""
    db = SqliteDatabase(tmp_path / "r3_proxy.db")
    db.initialize()
    cam_repo = SqliteCameraRepository(db)
    kp2p_cam = CameraRecord("k1", "50ft", "6233744713", 0, "admin", "v1:pw")
    rtsp_cam = CameraRecord(
        "r1", "LAN", "rtsp:abc", 0, "admin", "v1:pw", driver=CameraDriver.RTSP.value
    )
    dis_cam = CameraRecord("d1", "Off", "6116915405", 0, "admin", "v1:pw", enabled=False)
    for c in (kp2p_cam, rtsp_cam, dis_cam):
        cam_repo.upsert(c)

    class _Clock:
        def __init__(self) -> None:
            self.mono = 100.0

        def now_epoch_sec(self) -> int:  # pragma: no cover
            return 1_800_000_000

        def monotonic(self) -> float:
            return self.mono

    class _FakeIpc:
        def __init__(self, responses: list[dict[str, object] | Exception]) -> None:
            self._responses = list(responses)
            self.calls: list[tuple[str, dict[str, object] | None]] = []

        async def call(
            self, action: str, params: dict[str, object] | None = None
        ) -> dict[str, object]:
            self.calls.append((action, params))
            nxt = self._responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    class _FakeMtxHttp:
        def __init__(self, responses: list[tuple[int, str] | Exception]) -> None:
            self._responses = list(responses)

        async def get_json(
            self, _url: str, _headers: dict[str, str], _timeout: float
        ) -> tuple[int, str]:
            nxt = self._responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        async def post_form(
            self, _u: str, _f: dict[str, str], _h: dict[str, str], _t: float
        ) -> tuple[int, str]:  # pragma: no cover
            raise NotImplementedError

        async def request_json(
            self, _m: str, _u: str, _b: dict[str, object] | None, _h: dict[str, str], _t: float
        ) -> tuple[int, str]:  # pragma: no cover
            raise NotImplementedError

    clock = _Clock()

    async def _advance_sleep(sec: float) -> None:
        clock.mono += sec

    http = _StubProxyHttp(201, {"content-type": "application/sdp"}, b"v=0\r\n")

    # 1. Disabled camera -> 409 disabled; RTSP bypasses KP2P wake; already-ready KP2P -> 0 sleeps
    ipc_ok = _FakeIpc(
        [
            {"ok": True, "data": {"status": "live"}},
            {"ok": True, "data": {"lease_until_mono": 115.0}},
            ConnectionRefusedError("ipc down on delete"),
        ]
    )
    mtx_ready = MediaMtxControlClient(
        "pw", http_client=_FakeMtxHttp([(200, '{"ready":true}')])
    )
    svc = StreamProxyService(
        cam_repo,
        "pw",
        http_client=http,
        ipc_client=ipc_ok,
        mediamtx=mtx_ready,
        sleep_fn=_advance_sleep,
        clock=clock,
    )
    r_dis = await svc.proxy_whep_offer("d1", b"v=0\r\n")
    assert r_dis.status_code == 409 and r_dis.headers["x-nvr-wake-status"] == "disabled"
    r_rtsp = await svc.proxy_whep_offer("r1", b"v=0\r\n")
    assert r_rtsp.status_code == 201
    r_ready = await svc.proxy_whep_offer("k1", b"v=0\r\n")
    assert r_ready.status_code == 201 and clock.mono == 100.0
    # DELETE calls best-effort release_live (success + OSError tolerated)
    assert (await svc.proxy_whep_session("DELETE", "k1", "s1")).status_code == 201
    assert (await svc.proxy_whep_session("DELETE", "k1", "s2")).status_code == 201
    assert [c[0] for c in ipc_ok.calls] == ["request_live", "release_live", "release_live"]

    # 2. Paused & upfront busy -> 409 paused / 409 busy
    ipc_pb = _FakeIpc(
        [
            {"ok": True, "data": {"status": "paused"}},
            {"ok": True, "data": {"status": "busy"}},
        ]
    )
    mtx_idle = MediaMtxControlClient("pw", http_client=_FakeMtxHttp([(404, ""), (404, "")]))
    svc_pb = StreamProxyService(
        cam_repo, "pw", http_client=http, ipc_client=ipc_pb, mediamtx=mtx_idle,
        sleep_fn=_advance_sleep, clock=clock,
    )
    r_paused = await svc_pb.proxy_whep_offer("k1", b"v=0\r\n")
    assert r_paused.status_code == 409 and r_paused.headers["x-nvr-wake-status"] == "paused"
    r_busy = await svc_pb.proxy_whep_offer("k1", b"v=0\r\n")
    assert r_busy.status_code == 409 and r_busy.headers["x-nvr-wake-status"] == "busy"

    # 3. Sleeping KP2P wakes after 2 polls (tolerating transient MediaServerError on get_path)
    ipc_wake = _FakeIpc([{"ok": True, "data": {"status": "waking"}}])
    mtx_wake = MediaMtxControlClient(
        "pw",
        http_client=_FakeMtxHttp(
            [HttpTransportError("transient"), (200, '{"ready":false}'), (200, '{"ready":true}')]
        ),
    )
    svc_wake = StreamProxyService(
        cam_repo, "pw", http_client=http, ipc_client=ipc_wake, mediamtx=mtx_wake,
        sleep_fn=_advance_sleep, clock=clock,
    )
    assert (await svc_wake.proxy_whep_offer("k1", b"v=0\r\n")).status_code == 201

    # 4. Wake timeout -> final check sees busy (409 busy) vs IPC failure/non-ok (504 timeout)
    max_polls = int(AppConstants.LIVE_WAKE_TIMEOUT_SEC / AppConstants.LIVE_WAKE_POLL_SEC) + 5
    clock.mono = 200.0
    ipc_late_busy = _FakeIpc(
        [{"ok": True, "data": {"status": "waking"}}, {"ok": True, "data": {"status": "busy"}}]
    )
    mtx_never = MediaMtxControlClient("pw", http_client=_FakeMtxHttp([(404, "")] * max_polls))
    svc_lb = StreamProxyService(
        cam_repo, "pw", http_client=http, ipc_client=ipc_late_busy, mediamtx=mtx_never,
        sleep_fn=_advance_sleep, clock=clock,
    )
    r_lb = await svc_lb.proxy_whep_offer("k1", b"v=0\r\n")
    assert r_lb.status_code == 409 and r_lb.headers["x-nvr-wake-status"] == "busy"

    clock.mono = 300.0
    ipc_err = _FakeIpc([OSError("sock down"), {"ok": False, "error": "nope"}])
    mtx_never2 = MediaMtxControlClient("pw", http_client=_FakeMtxHttp([(404, "")] * max_polls))
    svc_to = StreamProxyService(
        cam_repo, "pw", http_client=http, ipc_client=ipc_err, mediamtx=mtx_never2,
        sleep_fn=_advance_sleep, clock=clock,
    )
    r_to = await svc_to.proxy_whep_offer("k1", b"v=0\r\n")
    assert r_to.status_code == 504 and r_to.headers["x-nvr-wake-status"] == "timeout"
    assert replace(kp2p_cam, enabled=True).enabled is True
