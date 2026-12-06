"""Authentication, first-admin onboarding, RBAC user CRUD, and Bearer API key router.

Architectural Layer: Interface / HTTP Router.
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Request, Response

from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.models import AuthPrincipal
from app.schemas.auth import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
    AuthStatusResponse,
    BootstrapAdminRequest,
    LoginRequest,
    UserCreateRequest,
    UserResponse,
)
from app.services.settings_service import GlobalSettingsUpdate
from app.web.dependencies import (
    AdminDep,
    ContainerDep,
    OptionalPrincipalDep,
    PrincipalDep,
    is_https_request,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    """Attach a 30-day sliding HttpOnly SameSite=Lax session cookie to ``response``."""
    response.set_cookie(
        key=AppConstants.AUTH_COOKIE_NAME,
        value=token,
        max_age=AppConstants.AUTH_SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )


def _refresh_sliding_cookie(
    response: Response,
    request: Request,
    container: ContainerDep,
    principal: AuthPrincipal | None,
) -> None:
    """Renew sliding 30-day cookie for cookie-authenticated PWA sessions."""
    if principal is None or principal.auth_method != "cookie":
        return
    refreshed = container.auth_service.issue_session_for_principal(principal)
    if refreshed is not None:
        _set_session_cookie(response, request, refreshed)


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(
    request: Request,
    response: Response,
    container: ContainerDep,
    principal: OptionalPrincipalDep,
) -> AuthStatusResponse:
    """Return onboarding/auth mode state and active caller identity if signed in."""
    _refresh_sliding_cookie(response, request, container, principal)
    svc = container.auth_service
    return AuthStatusResponse(
        auth_mode=svc.auth_mode,
        needs_setup=svc.needs_setup(),
        authenticated=principal is not None,
        username=principal.username if principal is not None else None,
        role=principal.role if principal is not None else None,
        no_auth_warning=svc.no_auth_warning,
    )


@router.post("/setup", response_model=UserResponse, status_code=HTTPStatus.CREATED)
async def bootstrap_admin(
    payload: BootstrapAdminRequest,
    request: Request,
    response: Response,
    container: ContainerDep,
) -> UserResponse:
    """Create initial admin account, save browser timezone, and set 30-day cookie."""
    user = container.auth_service.bootstrap_admin(payload.username, payload.password)
    if payload.timezone.strip() and payload.timezone.strip() != "UTC":
        actor = AuthPrincipal(user.id, user.username, UserRole.ADMIN, "cookie")
        container.settings_service.update_settings(
            actor,
            GlobalSettingsUpdate(timezone=payload.timezone.strip()),
        )
    _, token = container.auth_service.authenticate_password(payload.username, payload.password)
    _set_session_cookie(response, request, token)
    return UserResponse.from_record(user)


@router.post("/login", response_model=UserResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    container: ContainerDep,
) -> UserResponse:
    """Authenticate local credentials and issue 30-day sliding HTTP-only cookie."""
    user, token = container.auth_service.authenticate_password(payload.username, payload.password)
    _set_session_cookie(response, request, token)
    return UserResponse.from_record(user)


@router.post("/logout", status_code=HTTPStatus.NO_CONTENT)
async def logout(response: Response) -> None:
    """Clear active HTTP-only session cookie."""
    response.delete_cookie(key=AppConstants.AUTH_COOKIE_NAME, path="/")


@router.get("/me", response_model=AuthStatusResponse)
async def get_me(
    request: Request,
    response: Response,
    container: ContainerDep,
    principal: PrincipalDep,
) -> AuthStatusResponse:
    """Return authenticated principal identity and slide session cookie expiry."""
    _refresh_sliding_cookie(response, request, container, principal)
    svc = container.auth_service
    return AuthStatusResponse(
        auth_mode=svc.auth_mode,
        needs_setup=svc.needs_setup(),
        authenticated=True,
        username=principal.username,
        role=principal.role,
        no_auth_warning=svc.no_auth_warning,
    )


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    container: ContainerDep,
    actor: AdminDep,
) -> list[UserResponse]:
    """List all configured local accounts (admin-only)."""
    return [UserResponse.from_record(u) for u in container.auth_service.list_users(actor)]


@router.post("/users", response_model=UserResponse, status_code=HTTPStatus.CREATED)
async def create_user(
    payload: UserCreateRequest,
    container: ContainerDep,
    actor: AdminDep,
) -> UserResponse:
    """Create a local admin or viewer account (admin-only)."""
    user = container.auth_service.create_user(
        actor=actor,
        username=payload.username,
        password=payload.password,
        role=payload.role,
    )
    return UserResponse.from_record(user)


@router.delete("/users/{user_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_user(
    user_id: str,
    container: ContainerDep,
    actor: AdminDep,
) -> Response:
    """Delete a local account (admin-only, guarded against self/last-admin deletion)."""
    container.auth_service.delete_user(actor, user_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.get("/api-keys", response_model=list[ApiKeyResponse])
async def list_api_keys(
    container: ContainerDep,
    actor: PrincipalDep,
) -> list[ApiKeyResponse]:
    """List Bearer API keys (all for admins, own keys for viewers)."""
    return [ApiKeyResponse.from_record(k) for k in container.auth_service.list_api_keys(actor)]


@router.post("/api-keys", response_model=ApiKeyCreatedResponse, status_code=HTTPStatus.CREATED)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    container: ContainerDep,
    actor: PrincipalDep,
) -> ApiKeyCreatedResponse:
    """Mint a new scoped Bearer API key (plaintext returned once)."""
    rec, plaintext = container.auth_service.create_api_key(
        actor=actor,
        name=payload.name,
        role=payload.role,
    )
    return ApiKeyCreatedResponse(
        api_key=ApiKeyResponse.from_record(rec),
        plaintext_key=plaintext,
    )


@router.delete("/api-keys/{key_id}", status_code=HTTPStatus.NO_CONTENT)
async def revoke_api_key(
    key_id: str,
    container: ContainerDep,
    actor: PrincipalDep,
) -> Response:
    """Revoke an active Bearer API key."""
    container.auth_service.revoke_api_key(actor, key_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)
