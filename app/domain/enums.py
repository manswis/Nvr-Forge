"""Domain enumerations for KP2P streams, frame types, and connection states.

Architectural Layer: Domain Core (Zero external I/O imports).
"""

from __future__ import annotations

from enum import Enum, IntEnum


class StreamProfile(IntEnum):
    """KP2P camera stream quality profiles."""

    MAIN_HD = 0
    SUB_SD = 1


class StreamAction(IntEnum):
    """KP2P live stream control actions (P2PK 0x1e payload)."""

    CLOSE = 1
    OPEN = 2


class MediaFrameType(IntEnum):
    """MARF frame_type values observed at offset +24."""

    AUDIO = 0
    VIDEO_IDR = 1
    VIDEO_P = 2


class MediaCodec(str, Enum):
    """Normalized elementary stream codec identifiers."""

    H265 = "H265"
    H264 = "H264"
    AAC1 = "AAC1"


class SetupRpcMode(str, Enum):
    """Socket strategy used for IPCam 2.1.0 CMD_SETUP (0x50) queries."""

    SPLIT_CONTROL_APCONV = "apconv"
    SHARED_MEDIA_AMCONV = "amconv"


class CameraSessionOutcome(str, Enum):
    """Structured outcomes of a KP2P relay session attempt."""

    STREAMING_COMPLETED = "streaming_completed"
    CAMERA_OFFLINE = "camera_offline"
    AUTH_FAILED = "auth_failed"
    SLOT_BUSY = "slot_busy"
    PLACEHOLDER_BUSY = "placeholder_busy"
    STREAM_STALLED = "stream_stalled"
    PROTOCOL_ERROR = "protocol_error"
