"""FastAPI dependencies for RBAC authentication and centralized domain error mapping.

Architectural Layer: Interface / HTTP Security Boundary.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.errors import (
    AuthenticationError,
    AuthorizationError,
    ClipLockedError,
    CloudAuthError,
    ConflictError,
    HardwareBusyError,
    HardwareStaleVersionError,
    MediaServerError,
    NvrError,
    RangeNotSatisfiableError,
    ResourceNotFoundError,
    StorageUnavailableError,
    ValidationError,
)
from app.domain.models import AuthPrincipal
from app.web.container import WebAppContainer

_DOMAIN_STATUS_MAP: tuple[tuple[type[NvrError], int], ...] = (
    (AuthenticationError, HTTPStatus.UNAUTHORIZED),
    (AuthorizationError, HTTPStatus.FORBIDDEN),
    (ResourceNotFoundError, HTTPStatus.NOT_FOUND),
    (ConflictError, HTTPStatus.CONFLICT),
    (ClipLockedError, HTTPStatus.CONFLICT),
    (RangeNotSatisfiableError, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE),
    (ValidationError, HTTPStatus.UNPROCESSABLE_ENTITY),
    (StorageUnavailableError, HTTPStatus.SERVICE_UNAVAILABLE),
    (CloudAuthError, HTTPStatus.BAD_GATEWAY),
    (MediaServerError, HTTPStatus.BAD_GATEWAY),
)


def get_container(request: Request) -> WebAppContainer:
    """Resolve injected WebAppContainer from FastAPI application state."""
    container: WebAppContainer = request.app.state.container
    return container


def _extract_bearer_token(auth_header: str | None) -> str | None:
    """Extract Bearer token from Authorization header if present."""
    if not auth_header:
        return None
    if auth_header.startswith(AppConstants.AUTH_BEARER_SCHEME):
        token = auth_header[len(AppConstants.AUTH_BEARER_SCHEME) :].strip()
        return token or None
    return None


def resolve_principal(request: Request, container: WebAppContainer) -> AuthPrincipal:
    """Authenticate caller from Bearer API key, signed session cookie, or no-auth mode."""
    bearer = _extract_bearer_token(request.headers.get("authorization"))
    if bearer is not None:
        return container.auth_service.authenticate_api_key(bearer)

    cookie_token = request.cookies.get(AppConstants.AUTH_COOKIE_NAME)
    if cookie_token:
        return container.auth_service.authenticate_session_cookie(cookie_token)

    if container.auth_service.allow_no_auth:
        return container.auth_service.no_auth_principal()

    raise AuthenticationError("Authentication required")


ContainerDep = Annotated[WebAppContainer, Depends(get_container)]


def get_current_principal(
    request: Request,
    container: ContainerDep,
) -> AuthPrincipal:
    """FastAPI dependency enforcing an authenticated admin or viewer caller."""
    return resolve_principal(request, container)


def get_optional_principal(
    request: Request,
    container: ContainerDep,
) -> AuthPrincipal | None:
    """FastAPI dependency returning authenticated principal or None without raising 401."""
    try:
        return resolve_principal(request, container)
    except AuthenticationError:
        return None


PrincipalDep = Annotated[AuthPrincipal, Depends(get_current_principal)]
OptionalPrincipalDep = Annotated[AuthPrincipal | None, Depends(get_optional_principal)]


def require_admin(principal: PrincipalDep) -> AuthPrincipal:
    """FastAPI dependency enforcing ``UserRole.ADMIN`` privileges."""
    if principal.role != UserRole.ADMIN:
        raise AuthorizationError("Administrator privileges required")
    return principal


AdminDep = Annotated[AuthPrincipal, Depends(require_admin)]


def is_https_request(request: Request) -> bool:
    """Return True when request arrived directly over HTTPS or via HTTPS reverse proxy."""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized NvrError -> HTTP JSON response handlers on FastAPI app."""

    @app.exception_handler(NvrError)
    async def _handle_nvr_error(_request: Request, exc: NvrError) -> JSONResponse:
        if isinstance(exc, HardwareStaleVersionError):
            return JSONResponse(
                status_code=int(HTTPStatus.CONFLICT),
                content={"code": "stale", "detail": str(exc), "snapshot": exc.snapshot},
            )
        if isinstance(exc, HardwareBusyError):
            return JSONResponse(
                status_code=int(HTTPStatus.SERVICE_UNAVAILABLE),
                content={"code": "busy", "detail": str(exc)},
                headers={"Retry-After": str(exc.retry_after_sec)},
            )
        status_code = int(HTTPStatus.INTERNAL_SERVER_ERROR)
        for err_type, mapped_status in _DOMAIN_STATUS_MAP:
            if isinstance(exc, err_type):
                status_code = int(mapped_status)
                break
        body: dict[str, object] = {"detail": str(exc)}
        if isinstance(exc, AuthorizationError):
            body["code"] = "forbidden"
        elif isinstance(exc, ValidationError):
            body["code"] = "invalid_request"
        return JSONResponse(status_code=status_code, content=body)
