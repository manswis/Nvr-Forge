"""Pure allowlist sanitizer, PII hygiene scanner, and fixture naming for IPCam captures.

Architectural Layer: Domain Core (zero disk, network, or framework I/O).
Security Invariant: Unknown leaf string values fail closed to
``<REDACTED_NON_ALLOWLISTED>``; known sensitive keys map to typed placeholders;
defense-in-depth regex checks prevent raw MAC, IP, IMEI, ICCID, or EseeID values
from entering committed fixtures while allowlisting firmware version keys.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import AppConstants
from app.domain.errors import ValidationError

_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_ICCID_RE = re.compile(r"\b89\d{16,20}\b")
_IMEI_RE = re.compile(r"\b\d{15}\b")
_ESEEID_RE = re.compile(r"\bJA[A-Z0-9]{10,20}\b")
_IPV4_RE = re.compile(
    r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"
)
_IPV6_FULL_RE = re.compile(r"\b(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}\b")
_IPV6_COMPRESSED_RE = re.compile(
    r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{1,4}:){1,7}:"
    r"(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4})*)?(?![0-9A-Za-z:])"
    r"|(?<![0-9A-Za-z:])::(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4})*)?(?![0-9A-Za-z:])"
)
_SLUG_UNSAFE_RE = re.compile(r"[^a-z0-9._-]+")


def _normalize_key(key: str) -> str:
    """Normalize an IPCam JSON key for case- and separator-insensitive matching."""
    return key.strip().lower().replace("_", "").replace("-", "")


_VERSION_KEYS_NORM: frozenset[str] = frozenset(
    _normalize_key(k) for k in AppConstants.HW_FIXTURE_VERSION_KEYS
)
_ALLOWLIST_SAFE_KEYS_NORM: frozenset[str] = frozenset(
    _normalize_key(k) for k in AppConstants.HW_FIXTURE_ALLOWLIST_SAFE_KEYS
) | _VERSION_KEYS_NORM

_SENSITIVE_KEY_TO_PLACEHOLDER: dict[str, str] = {
    _normalize_key(k): placeholder
    for placeholder, keys in AppConstants.HW_FIXTURE_SENSITIVE_KEY_GROUPS
    for k in keys
}

_ALL_PLACEHOLDERS: frozenset[str] = frozenset(_SENSITIVE_KEY_TO_PLACEHOLDER.values()) | {
    AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
}


@dataclass(frozen=True, slots=True)
class HygieneFinding:
    """One unredacted PII or credential finding discovered inside a fixture."""

    path: str
    pattern: str
    value_preview: str


def _detect_string_pii(text: str, *, allow_ipv4: bool) -> tuple[str, str] | None:
    """Return ``(pattern_name, typed_placeholder)`` if *text* contains PII, else ``None``."""
    if _MAC_RE.search(text):
        return ("mac", AppConstants.HW_FIXTURE_PLACEHOLDER_MAC)
    if _ICCID_RE.search(text):
        return ("iccid", AppConstants.HW_FIXTURE_PLACEHOLDER_ICCID)
    if _IMEI_RE.search(text):
        return ("imei", AppConstants.HW_FIXTURE_PLACEHOLDER_IMEI)
    if _ESEEID_RE.search(text):
        return ("device_id", AppConstants.HW_FIXTURE_PLACEHOLDER_DEVICE_ID)
    if not allow_ipv4 and _IPV4_RE.search(text):
        return ("ipv4", AppConstants.HW_FIXTURE_PLACEHOLDER_IP)
    if _IPV6_FULL_RE.search(text) or _IPV6_COMPRESSED_RE.search(text):
        return ("ipv6", AppConstants.HW_FIXTURE_PLACEHOLDER_IP)
    return None


def _detect_int_pii(value: int) -> tuple[str, str] | None:
    """Detect numeric ICCID or IMEI integers stored without quotes."""
    digits = str(abs(value))
    n = len(digits)
    min_iccid = AppConstants.HW_FIXTURE_ICCID_MIN_DIGITS
    max_iccid = AppConstants.HW_FIXTURE_ICCID_MAX_DIGITS
    if digits.startswith(AppConstants.HW_FIXTURE_ICCID_PREFIX) and min_iccid <= n <= max_iccid:
        return ("iccid", AppConstants.HW_FIXTURE_PLACEHOLDER_ICCID)
    if n == AppConstants.HW_FIXTURE_IMEI_DIGITS:
        return ("imei", AppConstants.HW_FIXTURE_PLACEHOLDER_IMEI)
    return None


def _sanitize_leaf_string(value: str, key_norm: str) -> str:
    """Sanitize a leaf string under *key_norm* using strict allowlist + value checks."""
    if value == "" or value in _ALL_PLACEHOLDERS:
        return value
    is_version_key = key_norm in _VERSION_KEYS_NORM
    detected = _detect_string_pii(value, allow_ipv4=is_version_key)
    if detected is not None:
        return detected[1]
    if key_norm in _ALLOWLIST_SAFE_KEYS_NORM:
        return value
    return AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN


def _sanitize_value(value: object, *, parent_key_norm: str, depth: int) -> object:
    """Recursively sanitize a JSON value with bounded depth and allowlist defaults."""
    if depth > AppConstants.HW_FIXTURE_MAX_RECURSION_DEPTH:
        return AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN
    if value is None or isinstance(value, bool):
        return value
    if parent_key_norm in _SENSITIVE_KEY_TO_PLACEHOLDER:
        if (
            parent_key_norm == "id"
            and isinstance(value, int)
            and 0 <= value < AppConstants.HW_FIXTURE_SMALL_INT_ID_LIMIT
        ):
            return value
        return _SENSITIVE_KEY_TO_PLACEHOLDER[parent_key_norm]
    if isinstance(value, int):
        int_pii = _detect_int_pii(value)
        return int_pii[1] if int_pii is not None else value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return _sanitize_leaf_string(value, parent_key_norm)
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_value(item, parent_key_norm=parent_key_norm, depth=depth + 1)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v, parent_key_norm=_normalize_key(str(k)), depth=depth + 1)
            for k, v in value.items()
        }
    return AppConstants.HW_FIXTURE_PLACEHOLDER_UNKNOWN


def sanitize_ipcam_payload(payload: object) -> object:
    """Sanitize an IPCam capture payload using strict key-allowlist & PII redaction.

    Structural container keys (dicts/lists) are preserved for schema discovery,
    known sensitive keys map to typed placeholders, and unknown leaf strings
    fail closed to ``<REDACTED_NON_ALLOWLISTED>``.
    """
    return _sanitize_value(payload, parent_key_norm="", depth=0)


def _scan_node(
    node: object,
    *,
    path: str,
    parent_key_norm: str,
    findings: list[HygieneFinding],
    depth: int,
) -> None:
    """Walk *node* and append any unredacted PII or credential findings."""
    if depth > AppConstants.HW_FIXTURE_MAX_RECURSION_DEPTH:
        findings.append(HygieneFinding(path=path, pattern="max_depth", value_preview="<deep>"))
        return
    if node is None or isinstance(node, bool):
        return
    if isinstance(node, int):
        int_pii = _detect_int_pii(node)
        if int_pii is not None:
            findings.append(HygieneFinding(path=path, pattern=int_pii[0], value_preview=str(node)))
        elif parent_key_norm in _SENSITIVE_KEY_TO_PLACEHOLDER and not (
            parent_key_norm == "id" and 0 <= node < AppConstants.HW_FIXTURE_SMALL_INT_ID_LIMIT
        ):
            findings.append(
                HygieneFinding(path=path, pattern="sensitive_key", value_preview=str(node))
            )
        return
    if isinstance(node, str):
        if node in _ALL_PLACEHOLDERS or node == "":
            return
        preview_len = AppConstants.HW_FIXTURE_PREVIEW_MAX_CHARS
        if parent_key_norm in _SENSITIVE_KEY_TO_PLACEHOLDER:
            findings.append(
                HygieneFinding(path=path, pattern="sensitive_key", value_preview=node[:preview_len])
            )
            return
        detected = _detect_string_pii(node, allow_ipv4=parent_key_norm in _VERSION_KEYS_NORM)
        if detected is not None:
            findings.append(
                HygieneFinding(path=path, pattern=detected[0], value_preview=node[:preview_len])
            )
        return
    if isinstance(node, (list, tuple)):
        for idx, item in enumerate(node):
            _scan_node(
                item,
                path=f"{path}[{idx}]",
                parent_key_norm=parent_key_norm,
                findings=findings,
                depth=depth + 1,
            )
        return
    if isinstance(node, dict):
        for key, val in node.items():
            key_str = str(key)
            _scan_node(
                val,
                path=f"{path}.{key_str}",
                parent_key_norm=_normalize_key(key_str),
                findings=findings,
                depth=depth + 1,
            )


def scan_fixture_hygiene(payload: object) -> list[HygieneFinding]:
    """Scan a parsed fixture payload for unredacted MAC, IP, IMEI, ICCID, EseeID, or secrets.

    Keys listed in ``AppConstants.HW_FIXTURE_VERSION_KEYS`` are exempt from IPv4
    matching so 4-part firmware versions (e.g. ``4.6.24.5``) do not trigger false
    positives.
    """
    findings: list[HygieneFinding] = []
    _scan_node(payload, path="$", parent_key_norm="", findings=findings, depth=0)
    return findings


def _slugify_segment(raw: str, label: str) -> str:
    """Convert a model or firmware label into a safe lowercase filename segment."""
    cleaned = raw.strip().lower()
    if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise ValidationError(f"Invalid {label} for fixture filename: {raw!r}")
    slug = _SLUG_UNSAFE_RE.sub("-", cleaned).strip("-.")
    if not slug:
        raise ValidationError(f"Empty normalized {label} for fixture filename: {raw!r}")
    return slug


def build_fixture_filename(model: str, firmware_version: str) -> str:
    """Return a canonical, path-safe fixture filename ``<model>__<fw>.json``."""
    model_slug = _slugify_segment(model, "model")
    fw_slug = _slugify_segment(firmware_version, "firmware_version")
    filename = f"{model_slug}__{fw_slug}.json"
    if len(filename) > AppConstants.HW_FIXTURE_FILENAME_MAX_LEN:
        raise ValidationError(
            f"Fixture filename exceeds {AppConstants.HW_FIXTURE_FILENAME_MAX_LEN} characters"
        )
    return filename
