"""Zero-temp-bloat asynchronous streaming ZIP (STORE) archive generator.

Architectural Layer: Application Service / Export Streaming.
Why STORE (method 0): H.265/H.264 fMP4 recordings are already entropy-compressed; deflate
wastes CPU for <1% gain while streaming STORE with Data Descriptors (flag bit 3) requires
zero full-archive temporary files and O(64 KiB) constant RAM.
"""

from __future__ import annotations

import asyncio
import struct
import zlib
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.config import AppConstants
from app.domain.errors import ValidationError

_ZIP_LOCAL_SIG = 0x04034B50
_ZIP_DATA_DESC_SIG = 0x08074B50
_ZIP_CENTRAL_SIG = 0x02014B50
_ZIP_EOCD_SIG = 0x06054B50
_ZIP_VERSION_NEEDED = 20
_ZIP_FLAG_DATA_DESC_UTF8 = 0x0808
_ZIP_METHOD_STORE = 0
_ZIP_DEFAULT_DOS_TIME = 0
_ZIP_DEFAULT_DOS_DATE = 0x5821  # 2024-01-01 fallback DOS date
_CRC_MASK_32 = 0xFFFFFFFF


@dataclass(frozen=True, slots=True)
class _CentralEntry:
    """Metadata tracked per streamed ZIP entry to emit the Central Directory at EOF."""

    name_bytes: bytes
    crc32: int
    size: int
    local_header_offset: int


def sanitize_zip_member_name(name: str) -> str:
    """Sanitize ZIP member path preventing ZIP Slip (``..``, leading slashes, NULs)."""
    cleaned = name.replace("\\", "/").replace("\x00", "").strip("/")
    parts = [part for part in cleaned.split("/") if part and part not in (".", "..")]
    if not parts:
        raise ValidationError(f"Unsafe or empty ZIP archive member name: {name!r}")
    return "/".join(parts)


async def stream_zip_files(
    entries: Sequence[tuple[str, Path]],
    chunk_bytes: int = AppConstants.VOD_STREAM_CHUNK_BYTES,
) -> AsyncIterator[bytes]:
    """Stream valid uncompressed ZIP archive chunks directly from disk files."""
    if not entries:
        raise ValidationError("ZIP export requires at least one file entry")
    if chunk_bytes <= 0:
        raise ValidationError("chunk_bytes must be positive")

    central_entries: list[_CentralEntry] = []
    offset = 0

    for member_name, file_path in entries:
        safe_name = sanitize_zip_member_name(member_name)
        name_bytes = safe_name.encode("utf-8")
        local_offset = offset

        local_header = struct.pack(
            "<IHHHHHIIIHH",
            _ZIP_LOCAL_SIG,
            _ZIP_VERSION_NEEDED,
            _ZIP_FLAG_DATA_DESC_UTF8,
            _ZIP_METHOD_STORE,
            _ZIP_DEFAULT_DOS_TIME,
            _ZIP_DEFAULT_DOS_DATE,
            0,
            0,
            0,
            len(name_bytes),
            0,
        ) + name_bytes
        offset += len(local_header)
        yield local_header

        crc = 0
        size = 0
        with file_path.open("rb") as fh:
            while True:
                chunk = await asyncio.to_thread(fh.read, chunk_bytes)
                if not chunk:
                    break
                crc = zlib.crc32(chunk, crc) & _CRC_MASK_32
                size += len(chunk)
                offset += len(chunk)
                yield chunk

        data_desc = struct.pack("<IIII", _ZIP_DATA_DESC_SIG, crc, size, size)
        offset += len(data_desc)
        yield data_desc
        central_entries.append(_CentralEntry(name_bytes, crc, size, local_offset))

    cd_start = offset
    cd_size = 0
    for entry in central_entries:
        cd_header = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            _ZIP_CENTRAL_SIG,
            _ZIP_VERSION_NEEDED,
            _ZIP_VERSION_NEEDED,
            _ZIP_FLAG_DATA_DESC_UTF8,
            _ZIP_METHOD_STORE,
            _ZIP_DEFAULT_DOS_TIME,
            _ZIP_DEFAULT_DOS_DATE,
            entry.crc32,
            entry.size,
            entry.size,
            len(entry.name_bytes),
            0,
            0,
            0,
            0,
            0,
            entry.local_header_offset,
        ) + entry.name_bytes
        cd_size += len(cd_header)
        yield cd_header

    eocd = struct.pack(
        "<IHHHHIIH",
        _ZIP_EOCD_SIG,
        0,
        0,
        len(central_entries),
        len(central_entries),
        cd_size,
        cd_start,
        0,
    )
    yield eocd
