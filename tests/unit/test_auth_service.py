"""Exhaustive unit tests for SqliteAuthRepository, Argon2id, HKDF cookies, API keys, and RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from app.config import AppConstants
from app.db.auth_repo import SqliteAuthRepository
from app.db.database import SqliteDatabase
from app.db.event_repo import SqliteEventRepository
from app.domain.enums import UserRole
from app.domain.errors import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.models import ApiKeyRecord, AuthPrincipal, UserRecord
from app.services.auth_service import (
    Argon2PasswordHasher,
    AuthService,
    SessionTokenSigner,
    is_loopback_bind,
    validate_password_strength,
    validate_username,
)


class _Clock:
    def __init__(self, epoch: int = 1_796_500_000) -> None:
        self.epoch = epoch

    def now_epoch_sec(self) -> int:
        return self.epoch

    def monotonic(self) -> float:
        return float(self.epoch)


class _FastHasher:
    """Fast deterministic PasswordHasher for high-volume RBAC edge-case tests."""

    def hash_password(self, plaintext: str) -> str:
        return f"stub:{plaintext}"

    def verify_password(self, stored_hash: str, candidate: str) -> bool:
        return stored_hash == f"stub:{candidate}"


@pytest.mark.unit
def test_validators_argon2_hasher_and_session_signer_edges() -> None:
    """Stress-tests username/password validators, loopback checks, Argon2id, and HMAC tokens."""
    assert validate_username("  admin_01.ok-x  ") == "admin_01.ok-x"
    for bad_user in ("", "ab", "a" * 65, "bad space", "admin;drop"):
        with pytest.raises(ValidationError):
            validate_username(bad_user)

    validate_password_strength("StrongPass123")
    for bad_pw in ("short", " " * 10, "x" * 129):
        with pytest.raises(ValidationError):
            validate_password_strength(bad_pw)

    assert is_loopback_bind("127.0.0.1") is True
    assert is_loopback_bind("127.0.0.42") is True
    assert is_loopback_bind("::1") is True
    assert is_loopback_bind("localhost") is True
    assert is_loopback_bind("0.0.0.0") is False
    assert is_loopback_bind("192.168.1.10") is False
    assert is_loopback_bind("not-an-ip") is False

    # Real Argon2id positive + negative + malformed hash
    argon2 = Argon2PasswordHasher()
    hashed = argon2.hash_password("SuperSecretPass99")
    assert hashed.startswith("$argon2id$")
    assert argon2.verify_password(hashed, "SuperSecretPass99") is True
    assert argon2.verify_password(hashed, "WrongPassword") is False
    assert argon2.verify_password("not-an-argon2-hash", "SuperSecretPass99") is False

    # SessionTokenSigner validation & tamper/expiry matrix
    with pytest.raises(ValidationError):
        SessionTokenSigner(b"too-short")
    signer = SessionTokenSigner(b"K" * AppConstants.VAULT_KEY_BYTES)
    user = UserRecord("u1", "admin", hashed, UserRole.ADMIN.value, "2026-12-05T00:00:00Z")
    tok = signer.issue_token(user, now_epoch_sec=1000, ttl_sec=60)
    principal = signer.verify_token(tok, now_epoch_sec=1059)
    assert principal == AuthPrincipal("u1", "admin", UserRole.ADMIN, "cookie")

    # Exact expiry boundary
    with pytest.raises(AuthenticationError, match="expired"):
        signer.verify_token(tok, now_epoch_sec=1060)

    # Malformed format / bad base64 / tampered signature
    for bad_tok in ("", "onlyonepart", ".sig", "payload.", "a.!!!notb64!!!", f"{tok[:-2]}AA"):
        with pytest.raises(AuthenticationError):
            signer.verify_token(bad_tok, now_epoch_sec=1010)

    # Valid signature over corrupt JSON, non-dict JSON, incomplete claims, and invalid role
    def _sign_raw(raw_payload: bytes) -> str:
        p_b64 = base64.urlsafe_b64encode(raw_payload).rstrip(b"=").decode("ascii")
        sig = hmac.new(signer._signing_key, p_b64.encode("ascii"), hashlib.sha256).digest()
        s_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
        return f"{p_b64}.{s_b64}"

    for bad_payload in (
        b"{not-json",
        b"[]",
        json.dumps({"uid": "u1", "u": "admin", "r": "admin"}).encode(),
        json.dumps({"uid": "u1", "u": "admin", "r": "supergod", "exp": 2000}).encode(),
    ):
        with pytest.raises(AuthenticationError):
            signer.verify_token(_sign_raw(bad_payload), now_epoch_sec=1010)


@pytest.mark.unit
def test_auth_service_bootstrap_rbac_users_api_keys_and_no_auth_policy(tmp_path: Path) -> None:
    """Covers full AuthService lifecycle, RBAC enforcement, audit logs, and repr redaction."""
    db = SqliteDatabase(tmp_path / "nvr.db")
    db.initialize()
    auth_repo = SqliteAuthRepository(db)
    ev_repo = SqliteEventRepository(db)
    clock = _Clock()
    signer = SessionTokenSigner(b"M" * AppConstants.VAULT_KEY_BYTES)
    svc = AuthService(auth_repo, ev_repo, signer, hasher=_FastHasher(), clock=clock)

    assert svc.auth_mode == AppConstants.AUTH_DEFAULT_MODE
    assert svc.allow_no_auth is False
    assert svc.no_auth_warning is None
    assert svc.needs_setup() is True

    # First-admin bootstrap succeeds once, second attempt -> ConflictError
    admin = svc.bootstrap_admin("admin", "AdminPass123")
    assert svc.needs_setup() is False
    with pytest.raises(ConflictError):
        svc.bootstrap_admin("admin2", "AdminPass123")

    # Password auth + session cookie verification
    authed_user, cookie = svc.authenticate_password("admin", "AdminPass123")
    assert authed_user.id == admin.id
    admin_principal = svc.authenticate_session_cookie(cookie)
    assert admin_principal.role == UserRole.ADMIN
    refreshed = svc.issue_session_for_principal(admin_principal)
    assert refreshed is not None
    assert svc.authenticate_session_cookie(refreshed).user_id == admin.id
    ghost_principal = AuthPrincipal("deleted_id", "ghost", UserRole.VIEWER, "cookie")
    assert svc.issue_session_for_principal(ghost_principal) is None
    bad_creds = (
        ("", "AdminPass123"),
        ("admin", ""),
        ("ghost", "AdminPass123"),
        ("admin", "nope"),
    )
    for bad_u, bad_p in bad_creds:
        with pytest.raises(AuthenticationError):
            svc.authenticate_password(bad_u, bad_p)

    # Admin creates viewer & second admin; duplicate rejected
    viewer = svc.create_user(admin_principal, "viewer1", "ViewerPass123", UserRole.VIEWER)
    admin2 = svc.create_user(admin_principal, "admin2", "Admin2Pass123", UserRole.ADMIN)
    with pytest.raises(ConflictError):
        svc.create_user(admin_principal, "viewer1", "AnotherPass123", UserRole.VIEWER)
    assert [u.username for u in svc.list_users(admin_principal)] == ["admin", "admin2", "viewer1"]

    _, viewer_cookie = svc.authenticate_password("viewer1", "ViewerPass123")
    viewer_principal = svc.authenticate_session_cookie(viewer_cookie)

    # Viewer RBAC rejections
    with pytest.raises(AuthorizationError):
        svc.create_user(viewer_principal, "xuser", "ViewerPass123", UserRole.VIEWER)
    with pytest.raises(AuthorizationError):
        svc.list_users(viewer_principal)
    with pytest.raises(AuthorizationError):
        svc.delete_user(viewer_principal, admin.id)
    with pytest.raises(AuthorizationError):
        svc.create_api_key(viewer_principal, "escalate", UserRole.ADMIN)

    # API key creation, safe repr, authentication, scoping, and revocation
    with pytest.raises(ValidationError):
        svc.create_api_key(admin_principal, "   ", UserRole.ADMIN)
    admin_key, admin_raw = svc.create_api_key(admin_principal, "Automation", UserRole.ADMIN)
    viewer_key, viewer_raw = svc.create_api_key(viewer_principal, "HomeAssistant", UserRole.VIEWER)
    assert admin_raw.startswith(AppConstants.AUTH_API_KEY_PREFIX)
    assert admin_key.key_hash not in repr(admin_key)
    assert isinstance(admin_key, ApiKeyRecord)

    assert svc.authenticate_api_key(admin_raw).role == UserRole.ADMIN
    assert svc.authenticate_api_key(viewer_raw).role == UserRole.VIEWER
    with pytest.raises(AuthenticationError):
        svc.authenticate_api_key("wrong_prefix_key")
    with pytest.raises(AuthenticationError):
        svc.authenticate_api_key("nvr_nonexistent_token_123")

    assert len(svc.list_api_keys(admin_principal)) == 2
    assert [k.id for k in svc.list_api_keys(viewer_principal)] == [viewer_key.id]

    # Viewer cannot revoke admin's key; can revoke own; double revoke -> ConflictError
    with pytest.raises(ResourceNotFoundError):
        svc.revoke_api_key(viewer_principal, admin_key.id)
    svc.revoke_api_key(viewer_principal, viewer_key.id)
    with pytest.raises(ConflictError):
        svc.revoke_api_key(viewer_principal, viewer_key.id)
    with pytest.raises(AuthenticationError):
        svc.authenticate_api_key(viewer_raw)

    # User deletion guards: self-delete, missing user, deleting deleted user's cookie & API key
    with pytest.raises(ValidationError):
        svc.delete_user(admin_principal, admin.id)
    with pytest.raises(ResourceNotFoundError):
        svc.delete_user(admin_principal, "missing_uid")

    _, admin2_cookie = svc.authenticate_password("admin2", "Admin2Pass123")
    admin2_p = svc.authenticate_session_cookie(admin2_cookie)
    _, admin2_raw = svc.create_api_key(admin2_p, "TempKey", UserRole.ADMIN)
    svc.delete_user(admin_principal, admin2.id)
    with pytest.raises(AuthenticationError, match="no longer exists"):
        svc.authenticate_session_cookie(admin2_cookie)
    with pytest.raises(AuthenticationError, match="owner no longer exists"):
        svc.authenticate_api_key(admin2_raw)

    # Last-admin protection (admin_principal tries deleting last remaining admin when only 1 exists)
    # Delete viewer first, then simulate another actor trying to delete sole remaining admin
    svc.delete_user(admin_principal, viewer.id)
    synthetic_admin = AuthPrincipal("other_id", "ops", UserRole.ADMIN, "no_auth")
    with pytest.raises(ConflictError, match="last remaining administrator"):
        svc.delete_user(synthetic_admin, admin.id)

    # No-auth warning policy: warns on 0.0.0.0, silent on 127.0.0.1
    no_auth_exposed = AuthService(
        auth_repo, ev_repo, signer, allow_no_auth=True, bind_host="0.0.0.0"
    )
    assert no_auth_exposed.auth_mode == AppConstants.AUTH_NO_AUTH_MODE
    assert no_auth_exposed.no_auth_warning is not None
    assert no_auth_exposed.no_auth_principal().role == UserRole.ADMIN

    no_auth_loopback = AuthService(
        auth_repo, ev_repo, signer, allow_no_auth=True, bind_host="127.0.0.1"
    )
    assert no_auth_loopback.no_auth_warning is None
    assert len(ev_repo.list_audit(limit=50)) >= 6
