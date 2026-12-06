"""Argon2id local authentication, HKDF-HMAC signed cookies, Bearer API keys, and RBAC.

Architectural Layer: Security Application Service.
Security Invariant: Passwords use Argon2id, API keys store only SHA-256 digests, and
session signing keys are HKDF-derived from master key (never reusing raw cipher key).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import uuid
from datetime import UTC, datetime

from argon2 import PasswordHasher as _Argon2Hasher
from argon2.exceptions import Argon2Error, InvalidHashError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import AppConstants
from app.domain.enums import UserRole
from app.domain.errors import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    ResourceNotFoundError,
    ValidationError,
)
from app.domain.interfaces import AuthRepository, Clock, EventRepository, PasswordHasher
from app.domain.models import ApiKeyRecord, AuthPrincipal, UserRecord
from app.services.retention_reaper import SystemClock

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_API_KEY_NAME_MAX_LEN = 80
_TOKEN_PART_COUNT = 2
_NO_AUTH_PRINCIPAL = AuthPrincipal(
    user_id="no_auth_local",
    username="local_admin",
    role=UserRole.ADMIN,
    auth_method="no_auth",
)


def _utc_iso(epoch_sec: int) -> str:
    """Format Unix epoch seconds as canonical UTC ISO-8601 timestamp."""
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64url_encode(raw: bytes) -> str:
    """Encode bytes into unpadded URL-safe Base64."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    """Decode unpadded URL-safe Base64, raising AuthenticationError on invalid input."""
    padding = "=" * ((4 - (len(encoded) % 4)) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + padding)
    except (binascii.Error, ValueError) as exc:
        raise AuthenticationError("Malformed session token encoding") from exc


def hash_api_key(raw_key: str) -> str:
    """Return SHA-256 hex digest of a Bearer API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def validate_username(username: str) -> str:
    """Validate and normalize a local NVR-Forge username."""
    clean = username.strip()
    if not (AppConstants.AUTH_USERNAME_MIN_LEN <= len(clean) <= AppConstants.AUTH_USERNAME_MAX_LEN):
        raise ValidationError(
            f"Username must be {AppConstants.AUTH_USERNAME_MIN_LEN}.."
            f"{AppConstants.AUTH_USERNAME_MAX_LEN} characters"
        )
    if not _USERNAME_RE.fullmatch(clean):
        raise ValidationError("Username may only contain letters, digits, '.', '_', and '-'")
    return clean


def validate_password_strength(password: str) -> None:
    """Enforce minimum and maximum password length boundaries."""
    lo = AppConstants.AUTH_MIN_PASSWORD_LEN
    hi = AppConstants.AUTH_MAX_PASSWORD_LEN
    if not (lo <= len(password) <= hi):
        raise ValidationError(f"Password must be {lo}..{hi} characters")
    if not password.strip():
        raise ValidationError("Password must not be whitespace-only")


def is_loopback_bind(bind_host: str) -> bool:
    """Return True when ``bind_host`` targets strictly loopback interfaces."""
    clean = bind_host.strip().lower()
    if clean in AppConstants.WEB_LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


class Argon2PasswordHasher:
    """Argon2id PasswordHasher adapter backed by ``argon2-cffi``."""

    def __init__(self) -> None:
        self._hasher = _Argon2Hasher()

    def hash_password(self, plaintext: str) -> str:
        """Hash password with Argon2id random salt."""
        return self._hasher.hash(plaintext)

    def verify_password(self, stored_hash: str, candidate: str) -> bool:
        """Verify ``candidate`` against ``stored_hash`` in constant time."""
        try:
            return bool(self._hasher.verify(stored_hash, candidate))
        except (Argon2Error, InvalidHashError):
            return False


class SessionTokenSigner:
    """HMAC-SHA256 stateless session cookie signer using HKDF-derived subkey."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != AppConstants.VAULT_KEY_BYTES:
            raise ValidationError(
                f"SessionTokenSigner requires {AppConstants.VAULT_KEY_BYTES}-byte master key"
            )
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=AppConstants.VAULT_KEY_BYTES,
            salt=None,
            info=AppConstants.AUTH_SESSION_HKDF_INFO,
        )
        self._signing_key = hkdf.derive(master_key)

    def issue_token(
        self,
        user: UserRecord,
        now_epoch_sec: int,
        ttl_sec: int = AppConstants.AUTH_SESSION_TTL_SEC,
    ) -> str:
        """Issue a signed URL-safe session token bound to user ID, username, role, and expiry."""
        payload = {
            "uid": user.id,
            "u": user.username,
            "r": user.role,
            "exp": now_epoch_sec + ttl_sec,
        }
        payload_b64 = _b64url_encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        sig = hmac.new(self._signing_key, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return f"{payload_b64}.{_b64url_encode(sig)}"

    def verify_token(self, token: str, now_epoch_sec: int) -> AuthPrincipal:
        """Verify HMAC signature and expiry, returning AuthPrincipal or raising auth error."""
        parts = token.strip().split(".")
        if len(parts) != _TOKEN_PART_COUNT or not parts[0] or not parts[1]:
            raise AuthenticationError("Malformed session token")
        payload_b64, sig_b64 = parts
        expected_sig = hmac.new(
            self._signing_key, payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthenticationError("Invalid session token signature")

        raw_json = _b64url_decode(payload_b64)
        try:
            claims = json.loads(raw_json.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthenticationError("Corrupt session token payload") from exc
        if not isinstance(claims, dict):
            raise AuthenticationError("Session token claims must be a JSON object")

        exp = claims.get("exp")
        uid = claims.get("uid")
        username = claims.get("u")
        role_raw = claims.get("r")
        if (
            not isinstance(exp, int)
            or not isinstance(uid, str)
            or not isinstance(username, str)
            or not isinstance(role_raw, str)
        ):
            raise AuthenticationError("Incomplete session token claims")
        if now_epoch_sec >= exp:
            raise AuthenticationError("Session token expired")
        try:
            role = UserRole(role_raw)
        except ValueError as exc:
            raise AuthenticationError("Unsupported role inside session token") from exc
        return AuthPrincipal(user_id=uid, username=username, role=role, auth_method="cookie")


class AuthService:
    """Orchestrates first-admin bootstrap, login, RBAC user/key management, and audit logging."""

    def __init__(
        self,
        auth_repo: AuthRepository,
        event_repo: EventRepository,
        signer: SessionTokenSigner,
        hasher: PasswordHasher | None = None,
        clock: Clock | None = None,
        allow_no_auth: bool = False,
        bind_host: str = AppConstants.WEB_DEFAULT_HOST,
    ) -> None:
        self._auth_repo = auth_repo
        self._event_repo = event_repo
        self._signer = signer
        self._hasher = hasher or Argon2PasswordHasher()
        self._clock = clock or SystemClock()
        self._allow_no_auth = allow_no_auth
        self._bind_host = bind_host

    @property
    def auth_mode(self) -> str:
        """Return active authentication mode (``local`` or ``none``)."""
        if self._allow_no_auth:
            return AppConstants.AUTH_NO_AUTH_MODE
        return AppConstants.AUTH_DEFAULT_MODE

    @property
    def allow_no_auth(self) -> bool:
        """Return True when operator explicitly opted into unauthenticated local mode."""
        return self._allow_no_auth

    @property
    def no_auth_warning(self) -> str | None:
        """Return loud security warning when no-auth mode is bound beyond loopback."""
        if self._allow_no_auth and not is_loopback_bind(self._bind_host):
            return (
                f"WARNING: NVR_ALLOW_NO_AUTH=true on non-loopback bind {self._bind_host!r}; "
                "restrict access via Nginx/Tailscale firewall or re-enable local authentication."
            )
        return None

    def no_auth_principal(self) -> AuthPrincipal:
        """Return synthetic local admin principal when ``allow_no_auth`` is enabled."""
        return _NO_AUTH_PRINCIPAL

    def needs_setup(self) -> bool:
        """Return True when no local accounts exist and first-run onboarding is required."""
        return self._auth_repo.count_users() == 0

    def bootstrap_admin(self, username: str, password: str) -> UserRecord:
        """Create the initial administrator account exactly once on an empty database."""
        if not self.needs_setup():
            raise ConflictError("Initial admin setup has already been completed")
        clean_user = validate_username(username)
        validate_password_strength(password)
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        user = UserRecord(
            id=uuid.uuid4().hex,
            username=clean_user,
            password_hash=self._hasher.hash_password(password),
            role=UserRole.ADMIN.value,
            created_at=now_iso,
        )
        self._auth_repo.upsert_user(user)
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=clean_user,
            action="auth.bootstrap_admin",
            target=f"user:{user.id}",
            detail=f"Initialized first admin account {clean_user!r}",
        )
        return user

    def authenticate_password(self, username: str, password: str) -> tuple[UserRecord, str]:
        """Validate username/password credentials and mint a signed session cookie token."""
        clean_user = username.strip()
        if not clean_user or not password:
            raise AuthenticationError("Invalid username or password")
        user = self._auth_repo.get_user_by_username(clean_user)
        if user is None or not self._hasher.verify_password(user.password_hash, password):
            raise AuthenticationError("Invalid username or password")
        token = self._signer.issue_token(user, self._clock.now_epoch_sec())
        return user, token

    def authenticate_session_cookie(self, token: str) -> AuthPrincipal:
        """Verify signed session cookie and confirm backing user still exists."""
        principal = self._signer.verify_token(token, self._clock.now_epoch_sec())
        live_user = self._auth_repo.get_user_by_id(principal.user_id)
        if live_user is None:
            raise AuthenticationError("Session user no longer exists")
        return AuthPrincipal(
            user_id=live_user.id,
            username=live_user.username,
            role=UserRole(live_user.role),
            auth_method="cookie",
        )

    def issue_session_for_principal(self, principal: AuthPrincipal) -> str | None:
        """Issue a refreshed sliding session cookie token for an existing authenticated user."""
        live_user = self._auth_repo.get_user_by_id(principal.user_id)
        if live_user is None:
            return None
        return self._signer.issue_token(live_user, self._clock.now_epoch_sec())

    def authenticate_api_key(self, raw_key: str) -> AuthPrincipal:
        """Verify ``nvr_...`` Bearer API key against SHA-256 hash store and revocation state."""
        cleaned = raw_key.strip()
        if not cleaned.startswith(AppConstants.AUTH_API_KEY_PREFIX):
            raise AuthenticationError("Invalid API key format")
        record = self._auth_repo.get_api_key_by_hash(hash_api_key(cleaned))
        if record is None or record.revoked_at is not None:
            raise AuthenticationError("API key is invalid or revoked")
        owner = self._auth_repo.get_user_by_id(record.user_id)
        if owner is None:
            raise AuthenticationError("API key owner no longer exists")
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        self._auth_repo.touch_api_key(record.id, now_iso)
        return AuthPrincipal(
            user_id=owner.id,
            username=owner.username,
            role=UserRole(record.role),
            auth_method="api_key",
        )

    def create_user(
        self,
        actor: AuthPrincipal,
        username: str,
        password: str,
        role: UserRole,
    ) -> UserRecord:
        """Create a new local admin or viewer account (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may create users")
        clean_user = validate_username(username)
        validate_password_strength(password)
        if self._auth_repo.get_user_by_username(clean_user) is not None:
            raise ConflictError(f"Username {clean_user!r} already exists")
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        record = UserRecord(
            id=uuid.uuid4().hex,
            username=clean_user,
            password_hash=self._hasher.hash_password(password),
            role=role.value,
            created_at=now_iso,
        )
        self._auth_repo.upsert_user(record)
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="auth.create_user",
            target=f"user:{record.id}",
            detail=f"Created user {clean_user!r} with role={role.value}",
        )
        return record

    def list_users(self, actor: AuthPrincipal) -> list[UserRecord]:
        """List all local web accounts (admin-only)."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may list users")
        return self._auth_repo.list_users()

    def delete_user(self, actor: AuthPrincipal, user_id: str) -> None:
        """Delete a local account while guarding against self-lockout and last-admin removal."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may delete users")
        if actor.user_id == user_id:
            raise ValidationError("Administrators cannot delete their own active account")
        target = self._auth_repo.get_user_by_id(user_id)
        if target is None:
            raise ResourceNotFoundError(f"User {user_id!r} not found")
        if target.role == UserRole.ADMIN.value:
            admins = [u for u in self._auth_repo.list_users() if u.role == UserRole.ADMIN.value]
            if len(admins) <= 1:
                raise ConflictError("Cannot delete the last remaining administrator account")
        self._auth_repo.delete_user(user_id)
        self._event_repo.append_audit(
            ts_utc=_utc_iso(self._clock.now_epoch_sec()),
            actor=actor.username,
            action="auth.delete_user",
            target=f"user:{user_id}",
            detail=f"Deleted user {target.username!r}",
        )

    def create_api_key(
        self,
        actor: AuthPrincipal,
        name: str,
        role: UserRole,
    ) -> tuple[ApiKeyRecord, str]:
        """Mint a scoped ``nvr_...`` Bearer API key returning ``(record, one_time_plaintext)``."""
        clean_name = name.strip()
        if not clean_name or len(clean_name) > _API_KEY_NAME_MAX_LEN:
            raise ValidationError(f"API key name must be 1..{_API_KEY_NAME_MAX_LEN} characters")
        if actor.role != UserRole.ADMIN and role == UserRole.ADMIN:
            raise AuthorizationError("Viewer accounts cannot mint admin-scoped API keys")

        raw_secret = (
            f"{AppConstants.AUTH_API_KEY_PREFIX}"
            f"{secrets.token_urlsafe(AppConstants.AUTH_API_KEY_RANDOM_BYTES)}"
        )
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        record = ApiKeyRecord(
            id=uuid.uuid4().hex,
            user_id=actor.user_id,
            name=clean_name,
            key_prefix=raw_secret[: AppConstants.AUTH_API_KEY_DISPLAY_PREFIX_LEN],
            key_hash=hash_api_key(raw_secret),
            role=role.value,
            created_at=now_iso,
        )
        self._auth_repo.insert_api_key(record)
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="auth.create_api_key",
            target=f"api_key:{record.id}",
            detail=f"Created API key {clean_name!r} ({record.key_prefix}...) role={role.value}",
        )
        return record, raw_secret

    def list_api_keys(self, actor: AuthPrincipal) -> list[ApiKeyRecord]:
        """List all API keys for admins or strictly own keys for viewers."""
        scope_uid = None if actor.role == UserRole.ADMIN else actor.user_id
        return self._auth_repo.list_api_keys(user_id=scope_uid)

    def revoke_api_key(self, actor: AuthPrincipal, key_id: str) -> None:
        """Revoke an active API key enforcing ownership for non-admin accounts."""
        visible = self.list_api_keys(actor)
        target = next((k for k in visible if k.id == key_id), None)
        if target is None:
            raise ResourceNotFoundError(f"API key {key_id!r} not found")
        now_iso = _utc_iso(self._clock.now_epoch_sec())
        if not self._auth_repo.revoke_api_key(key_id, now_iso):
            raise ConflictError(f"API key {key_id!r} is already revoked")
        self._event_repo.append_audit(
            ts_utc=now_iso,
            actor=actor.username,
            action="auth.revoke_api_key",
            target=f"api_key:{key_id}",
            detail=f"Revoked API key {target.name!r} ({target.key_prefix}...)",
        )
