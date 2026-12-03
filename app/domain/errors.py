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
