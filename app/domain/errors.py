"""Typed domain exception hierarchy for NVR-Forge.

Architectural Layer: Domain Core.
"""

from __future__ import annotations


class NvrError(Exception):
    """Base exception for all NVR-Forge domain and protocol errors."""


class ValidationError(NvrError):
    """Raised when caller arguments or configuration inputs fail validation."""


class ProtocolParseError(NvrError):
    """Raised when untrusted wire bytes violate KP2P, P2PK, or MARF framing bounds."""


class CameraOfflineError(NvrError):
    """Raised when the relay signals the remote camera is offline (ecode=-1003)."""

    def __init__(self, ecode: int, message: str = "Camera offline at relay") -> None:
        super().__init__(f"{message} (ecode={ecode})")
        self.ecode = ecode


class RelayAuthError(NvrError):
    """Raised when camera device authentication is rejected (AUTH_RSP != 0)."""

    def __init__(self, result_code: int, message: str = "Camera authentication failed") -> None:
        super().__init__(f"{message} (result={result_code})")
        self.result_code = result_code


class SlotBusyError(NvrError):
    """Raised when camera rejects live stream with -40 or 0-fps placeholder."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RelayLookupError(NvrError):
    """Raised when NGW relay discovery fails or returns malformed JSON."""


class MuxerError(NvrError):
    """Raised when an invalid frame or codec cannot be packetized into MPEG-TS."""


class CloudAuthError(NvrError):
    """Raised when TrueCloud OpenAPI authentication or device discovery fails."""


class VaultError(NvrError):
    """Raised when master key loading, encryption, or authenticated decryption fails."""


class DatabaseError(NvrError):
    """Raised when SQLite WAL initialization, migration, or repository operations fail."""


class StorageUnavailableError(NvrError):
    """Raised when external USB storage is missing, read-only, or invalid filesystem."""


class ClipLockedError(NvrError):
    """Raised when an operation attempts to delete or overwrite a locked or leased clip."""


class MediaServerError(NvrError):
    """Raised when MediaMTX configuration or Control API v3 synchronization fails."""


class AuthenticationError(NvrError):
    """Raised when credentials, session cookies, or Bearer API keys are invalid or expired."""


class AuthorizationError(NvrError):
    """Raised when an authenticated principal lacks required RBAC permissions."""


class ResourceNotFoundError(NvrError):
    """Raised when a requested domain entity (camera, user, provider account, key) is absent."""


class ConflictError(NvrError):
    """Raised when a mutation violates uniqueness or lifecycle preconditions."""


class RangeNotSatisfiableError(NvrError):
    """Raised when an HTTP Range header cannot be satisfied for the target clip."""


class HardwareStaleVersionError(ConflictError):
    """Raised when PATCH expected_version differs from cached settings_version (HTTP 409 stale)."""

    def __init__(self, snapshot: dict[str, object], message: str = "Stale hardware version") -> None:
        super().__init__(message)
        self.snapshot = snapshot


class HardwareBusyError(NvrError):
    """Raised when camera RPC lock, cooldown, or recording precedence defers a request (503)."""

    def __init__(self, retry_after_sec: float, message: str = "Camera hardware RPC busy") -> None:
        super().__init__(message)
        self.retry_after_sec = max(1, round(retry_after_sec))
