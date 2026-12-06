"""Exhaustive unit tests for MediaMTX YAML generation, ICE host discovery, and Control API."""

from __future__ import annotations

import json
import socket
from collections.abc import Sequence
from pathlib import Path

import pytest

from app.config import AppConstants
from app.domain.errors import MediaServerError, ValidationError
from app.services.http_client import HttpTransportError
from app.services.mediamtx_manager import (
    MediaMtxControlClient,
    build_rtsp_url,
    build_srt_publish_url,
    detect_webrtc_ice_hosts,
    generate_internal_secret,
    render_mediamtx_config,
    validate_camera_slug,
)


class FakeMediaMtxHttp:
    """Stub FormHttpClient simulating MediaMTX v3 Control API responses and failures."""

    def __init__(self, responses: Sequence[tuple[int, str] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, object] | None, dict[str, str]]] = []

    async def get_json(
        self,
        url: str,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        assert timeout_sec > 0
        self.calls.append(("GET", url, None, headers))
        return self._next()

    async def post_form(
        self,
        url: str,
        form_data: dict[str, str],
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:  # pragma: no cover
        raise NotImplementedError

    async def request_json(
        self,
        method: str,
        url: str,
        body: dict[str, object] | None,
        headers: dict[str, str],
        timeout_sec: float,
    ) -> tuple[int, str]:
        assert timeout_sec > 0
        self.calls.append((method, url, body, headers))
        return self._next()

    def _next(self) -> tuple[int, str]:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.unit
def test_build_srt_publish_url_valid_and_rejects_unsafe_credentials() -> None:
    """Builds MediaMTX SRT publish streamid and rejects separators/injection characters."""
    url = build_srt_publish_url("cam_1", "nvr_internal", "abc-DEF_123")
    assert url == "srt://127.0.0.1:8890?streamid=publish:cam_1:nvr_internal:abc-DEF_123"

    for user, pw in (
        ("bad:user", "pw"),
        ("user", "p@ss"),
        ("user", ""),
        ("", "pw"),
        ("user", "x" * 129),
        ("user", "pw&streamid=evil"),
    ):
        with pytest.raises(ValidationError):
            build_srt_publish_url("cam_1", user, pw)
    with pytest.raises(ValidationError):
        build_srt_publish_url("../x", "user", "pw")


@pytest.mark.unit
def test_validate_camera_slug_and_rtsp_url_encoding() -> None:
    """Rejects traversal/shell chars and percent-encodes internal credentials safely."""
    assert validate_camera_slug("  front_cam-01  ") == "front_cam-01"
    for bad in ("", "../etc/passwd", "cam 1", "cam;rm", "a" * 65):
        with pytest.raises(ValidationError):
            validate_camera_slug(bad)

    url_auth = build_rtsp_url("cam_1", "nvr_internal", "p@ss:w/ord")
    assert url_auth == "rtsp://nvr_internal:p%40ss%3Aw%2Ford@127.0.0.1:8554/cam_1"
    assert build_rtsp_url("cam_1") == "rtsp://127.0.0.1:8554/cam_1"


@pytest.mark.unit
def test_detect_webrtc_ice_hosts_filters_and_merges_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Includes LAN and Tailscale 100.64.0.0/10 IPs, ignores loopback/public/junk, honors CSV."""
    hosts = detect_webrtc_ice_hosts(
        extra_hosts_csv="192.168.1.50, 100.88.1.2, 192.168.1.50",
        candidate_ips=["127.0.0.1", "0.0.0.0", "224.0.0.1", "192.168.1.50", "8.8.8.8", "not-ip"],
    )
    assert hosts == ["192.168.1.50", "100.88.1.2"]

    with pytest.raises(ValidationError):
        detect_webrtc_ice_hosts(extra_hosts_csv="not_an_ip", candidate_ips=[])

    # Cover socket resolution success + OSError graceful fallback
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda _h: ("host", [], ["10.0.0.5"]))
    assert detect_webrtc_ice_hosts() == ["10.0.0.5"]

    def _boom(_h: str) -> object:
        raise OSError("no resolver")

    monkeypatch.setattr(socket, "gethostbyname_ex", _boom)
    assert detect_webrtc_ice_hosts(extra_hosts_csv=" , ") == []


@pytest.mark.unit
def test_render_mediamtx_config_security_invariants_and_errors(tmp_path: Path) -> None:
    """Renders 127.0.0.1 bindings, internal auth, fMP4 zero-delete, hook, and empty fallback."""
    secret = generate_internal_secret()
    assert len(secret) >= 24

    cfg = render_mediamtx_config(
        camera_ids=["1", "2"],
        internal_password=secret,
        storage_dir=tmp_path,
        segment_sec=300,
        webrtc_ice_hosts=["192.168.1.10", "100.64.0.5"],
        segment_complete_cmd="/usr/bin/nvr-hook $MTX_SEGMENT_PATH",
        pull_sources={"2": "rtsp://admin:pw@192.168.1.50:554/stream1"},
        camera_segment_overrides={"1": 600},
    )
    assert "rtspAddress: 127.0.0.1:8554" in cfg
    assert "apiAddress: 127.0.0.1:9997" in cfg
    assert "rtmp: no" in cfg
    assert "moq: no" in cfg
    assert "srt: yes" in cfg and "srtAddress: 127.0.0.1:8890" in cfg
    assert "authMethod: internal" in cfg
    assert "recordFormat: fmp4" in cfg
    assert "recordSegmentDuration: 300s" in cfg
    assert "recordSegmentDuration: 600s" in cfg
    assert "recordDeleteAfter: 0s" in cfg
    assert "runOnRecordSegmentComplete:" in cfg
    assert "cam_1:" in cfg and "cam_1_audio:" in cfg and "cam_1_live:" in cfg
    assert "cam_2_audio:" in cfg and "cam_2_live:" in cfg
    assert "-analyzeduration 500000 -probesize 500000" in cfg
    assert "-c:v copy -af aresample=async=1:first_pts=0 -c:a libopus -ar 48000 -ac 2 -b:a 32k" in cfg
    assert "-pix_fmt yuv420p" in cfg
    assert "-fflags +igndts" in cfg
    assert f"-pkt_size {AppConstants.MEDIAMTX_RTSP_RTP_PKT_SIZE}" in cfg
    assert "    record: no" in cfg
    assert '"rtsp://admin:pw@192.168.1.50:554/stream1"' in cfg
    assert "sourceOnDemand: no" in cfg
    assert "rtspTransport: tcp" in cfg
    assert AppConstants.MEDIAMTX_PATH_PREFIX == "cam_"

    with pytest.raises(ValidationError):
        render_mediamtx_config(["1"], secret, segment_sec=5)
    with pytest.raises(ValidationError):
        render_mediamtx_config(["1"], secret, segment_sec=3601)
    with pytest.raises(ValidationError):
        render_mediamtx_config(
            ["2"],
            secret,
            pull_sources={"2": "http://not-rtsp.local/stream"},
        )

    empty_cfg = render_mediamtx_config(camera_ids=[], internal_password="pw")
    assert "all_others:" in empty_cfg

    with pytest.raises(ValidationError):
        render_mediamtx_config(["1"], "")
    with pytest.raises(ValidationError):
        render_mediamtx_config(["1"], "pw", segment_sec=0)


@pytest.mark.unit
async def test_mediamtx_control_client_upsert_patch_delete_list_and_errors() -> None:
    """Covers PATCH-first upsert, 404->POST fallback, DELETE 200/404, list_paths, and errors."""
    with pytest.raises(ValidationError):
        MediaMtxControlClient(internal_password="")

    # Successful upsert (PATCH existing + 404->POST add + RTSP direct pull) + delete + list
    http_ok = FakeMediaMtxHttp(
        [
            (200, "{}"),
            (404, "not found"),
            (200, "{}"),
            (200, "{}"),
            (200, "{}"),
            (200, "{}"),
            (200, "{}"),
            (404, "not found"),
            (200, "{}"),
            (200, "{}"),
            (200, json.dumps({"items": [{"name": "cam_1"}]})),
        ]
    )
    client = MediaMtxControlClient(internal_password="boot-secret", http_client=http_ok)
    await client.upsert_camera_paths("1")
    await client.upsert_camera_paths(
        "2",
        pull_rtsp_url="rtsp://admin:pw@192.168.1.50:554/s1",
        segment_sec_override=600,
    )
    await client.delete_camera_paths("1")
    listed = await client.list_paths()
    assert listed == {"items": [{"name": "cam_1"}]}
    assert all("Basic " in c[3]["Authorization"] for c in http_ok.calls)
    pull_call = next(c for c in http_ok.calls if c[1].endswith("/paths/patch/cam_2"))
    assert pull_call[2] == {
        "source": "rtsp://admin:pw@192.168.1.50:554/s1",
        "sourceOnDemand": False,
        "rtspTransport": "tcp",
        "record": True,
        "recordSegmentDuration": "600s",
    }

    # Phase R3: record_enabled=False & source_on_demand=True on both YAML render and upsert API
    r3_yaml = render_mediamtx_config(
        ["c1", "c2"],
        "boot-secret",
        pull_sources={"c2": "rtsp://admin:pw@192.168.1.50:554/s1"},
        camera_record_enabled={"c1": False, "c2": False},
        camera_source_on_demand={"c2": True},
    )
    assert "    record: no\n" in r3_yaml
    assert "    sourceOnDemand: yes\n" in r3_yaml
    assert (
        f"    sourceOnDemandCloseAfter: {AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER}\n"
        in r3_yaml
    )

    http_r3 = FakeMediaMtxHttp([(200, "{}")] * 3)
    client_r3 = MediaMtxControlClient("boot-secret", http_client=http_r3)
    await client_r3.upsert_camera_paths(
        "c2",
        pull_rtsp_url="rtsp://admin:pw@192.168.1.50:554/s1",
        record_enabled=False,
        source_on_demand=True,
    )
    assert http_r3.calls[0][2] == {
        "source": "rtsp://admin:pw@192.168.1.50:554/s1",
        "sourceOnDemand": True,
        "rtspTransport": "tcp",
        "record": False,
        "sourceOnDemandCloseAfter": AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER,
    }

    # Error matrix across patch, 404->add, delete, and list_paths
    upsert_errors: tuple[Sequence[tuple[int, str] | Exception], ...] = (
        [HttpTransportError("down")],
        [(500, "boom")],
        [(404, "missing"), HttpTransportError("add net err")],
        [(404, "missing"), (500, "add bad")],
    )
    for responses in upsert_errors:
        bad_upsert = MediaMtxControlClient("pw", http_client=FakeMediaMtxHttp(responses))
        with pytest.raises(MediaServerError):
            await bad_upsert.upsert_camera_paths("1")

    for del_resp in ([HttpTransportError("down")], [(500, "err")]):
        bad_del = MediaMtxControlClient("pw", http_client=FakeMediaMtxHttp(del_resp))
        with pytest.raises(MediaServerError):
            await bad_del.delete_camera_paths("1")

    for list_resp in (
        [HttpTransportError("down")],
        [(401, "unauth")],
        [(200, "{bad")],
        [(200, "[]")],
    ):
        bad_list = MediaMtxControlClient("pw", http_client=FakeMediaMtxHttp(list_resp))
        with pytest.raises(MediaServerError):
            await bad_list.list_paths()


@pytest.mark.unit
async def test_mediamtx_control_client_get_path_and_patch_recording_all_branches() -> None:
    """Covers get_path (200/404/5xx/bad JSON/traversal) and patch_path_recording branches."""
    http_ok = FakeMediaMtxHttp(
        [
            (200, json.dumps({"name": "cam_1", "ready": True, "readers": []})),
            (404, "not found"),
            (200, "{}"),
            (201, "{}"),
        ]
    )
    client = MediaMtxControlClient("boot-secret", http_client=http_ok)

    # Positive get_path + 404 None
    path_info = await client.get_path("cam_1")
    assert path_info == {"name": "cam_1", "ready": True, "readers": []}
    assert await client.get_path("cam_missing") is None

    # Positive patch_path_recording (record-only and RTSP sourceOnDemand)
    await client.patch_path_recording("1", record=False)
    await client.patch_path_recording(
        "2",
        record=False,
        source_on_demand=True,
        source_on_demand_close_after=AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER,
    )
    assert http_ok.calls[2][0] == "PATCH"
    assert http_ok.calls[2][1].endswith("/v3/config/paths/patch/cam_1")
    assert http_ok.calls[2][2] == {"record": False}
    assert http_ok.calls[3][1].endswith("/v3/config/paths/patch/cam_2")
    assert http_ok.calls[3][2] == {
        "record": False,
        "sourceOnDemand": True,
        "sourceOnDemandCloseAfter": "15s",
    }

    # Adversarial / validation failures
    with pytest.raises(ValidationError):
        await client.get_path("../etc")
    with pytest.raises(ValidationError):
        await client.patch_path_recording("../evil", record=True)
    with pytest.raises(ValidationError):
        await client.patch_path_recording("1", record=False, source_on_demand_close_after="   ")

    # Failure & malformed JSON branches
    for get_resp in (
        [HttpTransportError("down")],
        [(500, "err")],
        [(200, "{broken")],
        [(200, "[]")],
    ):
        bad_get = MediaMtxControlClient("pw", http_client=FakeMediaMtxHttp(get_resp))
        with pytest.raises(MediaServerError):
            await bad_get.get_path("cam_1")

    for patch_resp in ([HttpTransportError("down")], [(404, "missing")], [(500, "err")]):
        bad_patch = MediaMtxControlClient("pw", http_client=FakeMediaMtxHttp(patch_resp))
        with pytest.raises(MediaServerError):
            await bad_patch.patch_path_recording("1", record=True)
