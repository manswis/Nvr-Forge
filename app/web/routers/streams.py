"""Authenticated WebRTC WHEP and HLS streaming reverse-proxy router.

Architectural Layer: Interface / HTTP Router.
Security Invariant: Every live stream endpoint enforces authenticated PrincipalDep
(admin or viewer) before forwarding to loopback MediaMTX with injected internal auth.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.web.dependencies import ContainerDep, PrincipalDep

router = APIRouter(prefix="/stream", tags=["streams"])


@router.post("/{stream_slug}/whep")
async def whep_offer(
    stream_slug: str,
    request: Request,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> Response:
    """Proxy authenticated WebRTC WHEP SDP offer to loopback MediaMTX."""
    body = await request.body()
    content_type = request.headers.get("content-type", "application/sdp")
    proxied = await container.stream_proxy.proxy_whep_offer(stream_slug, body, content_type)
    return Response(
        content=proxied.body,
        status_code=proxied.status_code,
        headers=proxied.headers,
    )


@router.patch("/{stream_slug}/whep/{session_id}")
async def whep_trickle_ice(
    stream_slug: str,
    session_id: str,
    request: Request,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> Response:
    """Proxy authenticated WebRTC WHEP trickle-ICE PATCH."""
    body = await request.body()
    content_type = request.headers.get("content-type", "application/trickle-ice-sdpfrag")
    proxied = await container.stream_proxy.proxy_whep_session(
        "PATCH", stream_slug, session_id, body, content_type
    )
    return Response(
        content=proxied.body,
        status_code=proxied.status_code,
        headers=proxied.headers,
    )


@router.delete("/{stream_slug}/whep/{session_id}")
async def whep_teardown(
    stream_slug: str,
    session_id: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> Response:
    """Proxy authenticated WebRTC WHEP session teardown DELETE."""
    proxied = await container.stream_proxy.proxy_whep_session("DELETE", stream_slug, session_id)
    return Response(
        content=proxied.body,
        status_code=proxied.status_code,
        headers=proxied.headers,
    )


@router.get("/{stream_slug}/hls/{asset_name}")
async def hls_asset(
    stream_slug: str,
    asset_name: str,
    container: ContainerDep,
    _actor: PrincipalDep,
) -> Response:
    """Proxy authenticated HLS playlist or media segment from loopback MediaMTX."""
    proxied = await container.stream_proxy.proxy_hls_asset(stream_slug, asset_name)
    return Response(
        content=proxied.body,
        status_code=proxied.status_code,
        headers=proxied.headers,
    )
