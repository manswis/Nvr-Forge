"""Frozen Pydantic v2 request/response DTOs for authentication, users, and API keys.

Architectural Layer: Interface / API Contract Schemas.
Security Invariant: Response DTOs never expose password hashes or stored API key digests.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.domain.enums import UserRole
from app.domain.models import ApiKeyRecord, UserRecord


class AuthStatusResponse(BaseModel):
    """Public authentication state used by first-run onboarding and login UI."""

    model_config = ConfigDict(frozen=True)

    auth_mode: str
    needs_setup: bool
    authenticated: bool
    username: str | None = None
    role: UserRole | None = None
    no_auth_warning: str | None = None


class BootstrapAdminRequest(BaseModel):
    """Initial first-run administrator creation payload with optional auto-detected timezone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str
    password: str
    timezone: str = "UTC"


class LoginRequest(BaseModel):
    """Username and password login request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str
    password: str


class UserCreateRequest(BaseModel):
    """Admin request to add a local admin or viewer account."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str
    password: str
    role: UserRole = UserRole.VIEWER


class UserResponse(BaseModel):
    """Safe user DTO omitting Argon2id password hash."""

    model_config = ConfigDict(frozen=True)

    id: str
    username: str
    role: UserRole
    created_at: str

    @classmethod
    def from_record(cls, user: UserRecord) -> UserResponse:
        """Convert domain UserRecord into safe UserResponse."""
        return cls(
            id=user.id,
            username=user.username,
            role=UserRole(user.role),
            created_at=user.created_at,
        )


class ApiKeyCreateRequest(BaseModel):
    """Request to mint a new scoped Bearer API key."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    role: UserRole = UserRole.VIEWER


class ApiKeyResponse(BaseModel):
    """Safe API key metadata DTO (never exposes SHA-256 hash or plaintext secret)."""

    model_config = ConfigDict(frozen=True)

    id: str
    user_id: str
    name: str
    key_prefix: str
    role: UserRole
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None

    @classmethod
    def from_record(cls, rec: ApiKeyRecord) -> ApiKeyResponse:
        """Convert domain ApiKeyRecord into safe ApiKeyResponse."""
        return cls(
            id=rec.id,
            user_id=rec.user_id,
            name=rec.name,
            key_prefix=rec.key_prefix,
            role=UserRole(rec.role),
            created_at=rec.created_at,
            last_used_at=rec.last_used_at,
            revoked_at=rec.revoked_at,
        )


class ApiKeyCreatedResponse(BaseModel):
    """One-time response returned strictly at API key creation time."""

    model_config = ConfigDict(frozen=True)

    api_key: ApiKeyResponse
    plaintext_key: str
