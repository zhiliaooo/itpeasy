"""Pure-Python parsing of the 24-byte clear header of an InoTouchPad ``.hmiproj`` file.

The vendor ``sqlite3.dll`` encrypts every database page but leaves the first 24
bytes of page 1 clear.  The layout recovered from a real sample is::

    offset 0x00..0x07   vendor magic      1f be 32 e5 f7 a4 a9 d0
    offset 0x08..0x0f   file-specific     8 bytes, regenerated on every write
    offset 0x10..0x17   SQLite scheme     10 00 01 01 00 40 20 20

Bytes 16..23 keep the normal SQLite header layout: page size (big-endian u16,
``1`` meaning 65536) followed by the file format write/read versions, reserved
bytes per page, and the three payload fractions.  Everything from offset 24 on
is encrypted, so the authoritative page count comes from the file size.

No DLL is required for anything in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAGIC = bytes.fromhex("1fbe32e5f7a4a9d0")
SCHEME = bytes.fromhex("1000010100402020")
HEADER_SIZE = 24
SQLITE_MAGIC = b"SQLite format 3\x00"

_MAGIC_RANGE = slice(0, 8)
_FILE_SPECIFIC_RANGE = slice(8, 16)
_SCHEME_RANGE = slice(16, 24)


class HmiprojHeaderError(ValueError):
    """Raised when a buffer is too short to contain the clear header."""


@dataclass(slots=True, frozen=True)
class HmiprojHeader:
    """Decoded view of the clear 24-byte header."""

    raw_hex: str
    magic_ok: bool
    scheme_ok: bool
    encrypted: bool
    file_specific_hex: str
    page_size: int
    write_version: int
    read_version: int
    reserved_bytes_per_page: int
    max_payload_fraction: int
    min_payload_fraction: int
    leaf_payload_fraction: int

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_hex": self.raw_hex,
            "magic_ok": self.magic_ok,
            "scheme_ok": self.scheme_ok,
            "encrypted": self.encrypted,
            "file_specific_hex": self.file_specific_hex,
            "page_size": self.page_size,
            "write_version": self.write_version,
            "read_version": self.read_version,
            "reserved_bytes_per_page": self.reserved_bytes_per_page,
            "max_payload_fraction": self.max_payload_fraction,
            "min_payload_fraction": self.min_payload_fraction,
            "leaf_payload_fraction": self.leaf_payload_fraction,
        }


def is_encrypted(raw: bytes | bytearray) -> bool:
    """Return True unless the buffer starts with the plaintext SQLite magic."""

    return bytes(raw[: len(SQLITE_MAGIC)]) != SQLITE_MAGIC


def is_hmiproj_header(raw: bytes | bytearray) -> bool:
    """Return True when both the vendor magic and the scheme word match."""

    return len(raw) >= HEADER_SIZE and bytes(raw[_MAGIC_RANGE]) == MAGIC and bytes(raw[_SCHEME_RANGE]) == SCHEME


def decode_page_size(raw: bytes | bytearray) -> int:
    """Decode the SQLite page size field at offset 16 (big-endian, 1 => 65536)."""

    if len(raw) < HEADER_SIZE:
        raise HmiprojHeaderError(f"header needs {HEADER_SIZE} bytes, got {len(raw)}")
    value = int.from_bytes(bytes(raw[16:18]), "big")
    return 65536 if value == 1 else value


def parse_header(raw: bytes | bytearray) -> HmiprojHeader:
    """Decode a clear ``.hmiproj`` header without opening the database."""

    if len(raw) < HEADER_SIZE:
        raise HmiprojHeaderError(f"header needs {HEADER_SIZE} bytes, got {len(raw)}")
    header = bytes(raw[:HEADER_SIZE])
    return HmiprojHeader(
        raw_hex=header.hex(),
        magic_ok=header[_MAGIC_RANGE] == MAGIC,
        scheme_ok=header[_SCHEME_RANGE] == SCHEME,
        encrypted=is_encrypted(header),
        file_specific_hex=header[_FILE_SPECIFIC_RANGE].hex(),
        page_size=decode_page_size(header),
        write_version=header[18],
        read_version=header[19],
        reserved_bytes_per_page=header[20],
        max_payload_fraction=header[21],
        min_payload_fraction=header[22],
        leaf_payload_fraction=header[23],
    )


def read_file_header(path: str | Path) -> HmiprojHeader:
    """Read and decode the first 24 bytes of ``path``."""

    with Path(path).open("rb") as handle:
        return parse_header(handle.read(HEADER_SIZE))