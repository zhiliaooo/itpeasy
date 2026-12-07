"""Zero-dependency Win32 clipboard reader, writer, and dump utility."""

from __future__ import annotations

from collections.abc import Sequence
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time

ITP_FORMAT_PREFIX = "InoTouchPad/"

# Standard Windows clipboard formats
STANDARD_FORMATS: dict[int, str] = {
    1: "CF_TEXT",
    2: "CF_BITMAP",
    3: "CF_METAFILEPICT",
    4: "CF_SYLK",
    5: "CF_DIF",
    6: "CF_TIFF",
    7: "CF_OEMTEXT",
    8: "CF_DIB",
    9: "CF_PALETTE",
    10: "CF_PENDATA",
    11: "CF_RIFF",
    12: "CF_WAVE",
    13: "CF_UNICODETEXT",
    14: "CF_ENHMETAFILE",
    15: "CF_HDROP",
    16: "CF_LOCALE",
    17: "CF_DIBV5",
    0x0080: "CF_OWNERDISPLAY",
    0x0081: "CF_DSPTEXT",
    0x0082: "CF_DSPBITMAP",
    0x0083: "CF_DSPMETAFILEPICT",
    0x008E: "CF_DSPENHMETAFILE",
}

# GDI / non-HGLOBAL formats that must not be passed to GlobalLock
NON_HGLOBAL_FORMATS = {2, 3, 9, 14, 0x0080, 0x0082, 0x0083, 0x008E}

# OLE helper formats that should never be manually written back
OLE_INTERNAL_FORMATS = {"DataObject", "Ole Private Data"}

# Legacy filename suffix -> canonical ITP clipboard format mapping (for pre-manifest dumps)
LEGACY_FILENAME_FORMATS: dict[str, str] = {
    "InoTouchPad_ScreenContents_copyInfo": "InoTouchPad/ScreenContents/copyInfo",
    "InoTouchPad_Screen_projectName": "InoTouchPad/Screen/projectName",
    "InoTouchPad_Screen_reCopy": "InoTouchPad/Screen/reCopy",
    "InoTouchPad_Screen_copy": "InoTouchPad/Screen/copy",
}

GMEM_MOVEABLE = 0x0002


@dataclass(slots=True)
class ClipboardEntry:
    fmt_id: int
    name: str
    data: bytes | None
    note: str | None = None


def _load_win32_apis():
    if sys.platform != "win32":
        raise RuntimeError("Win32 clipboard API is only available on Windows.")

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL

    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL

    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT

    user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClipboardFormatNameW.restype = ctypes.c_int

    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE

    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p

    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    return user32, kernel32


def _open_clipboard_with_retry(user32, retries: int = 10, delay: float = 0.05) -> None:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return
        time.sleep(delay)
    err = ctypes.get_last_error()
    raise OSError(f"Unable to open Windows clipboard (WinError {err}).")


def _get_format_name(user32, fmt: int) -> str:
    if fmt in STANDARD_FORMATS:
        return STANDARD_FORMATS[fmt]
    buf = ctypes.create_unicode_buffer(256)
    length = user32.GetClipboardFormatNameW(fmt, buf, len(buf))
    if length > 0:
        return buf.value
    return f"UNKNOWN_0x{fmt:04X}"


def _read_hglobal_bytes(user32, kernel32, fmt: int) -> tuple[bytes | None, str | None]:
    if fmt in NON_HGLOBAL_FORMATS:
        return None, "GDI/non-HGLOBAL handle skipped"
    handle = user32.GetClipboardData(fmt)
    if not handle:
        err = ctypes.get_last_error()
        return None, f"GetClipboardData returned null (WinError {err})"
    size = kernel32.GlobalSize(handle)
    if size == 0:
        return b"", None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        err = ctypes.get_last_error()
        return None, f"GlobalLock failed (WinError {err})"
    try:
        return ctypes.string_at(ptr, size), None
    finally:
        kernel32.GlobalUnlock(handle)


def read_all_formats() -> list[ClipboardEntry]:
    """Read all currently available clipboard formats."""
    user32, kernel32 = _load_win32_apis()
    _open_clipboard_with_retry(user32)
    entries: list[ClipboardEntry] = []
    try:
        fmt = 0
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if fmt == 0:
                break
            name = _get_format_name(user32, fmt)
            data, note = _read_hglobal_bytes(user32, kernel32, fmt)
            entries.append(ClipboardEntry(fmt_id=fmt, name=name, data=data, note=note))
    finally:
        user32.CloseClipboard()
    return entries


def read_itp_formats() -> dict[str, bytes]:
    """Read only InoTouchPad/* custom formats from the live clipboard."""
    result: dict[str, bytes] = {}
    for entry in read_all_formats():
        if entry.name.startswith(ITP_FORMAT_PREFIX) and entry.data is not None:
            result[entry.name] = entry.data
    return result


def write_formats(items: Sequence[tuple[str, bytes]]) -> None:
    """Write custom named formats into the Windows clipboard (skipping OLE internals)."""
    user32, kernel32 = _load_win32_apis()
    _open_clipboard_with_retry(user32)
    try:
        if not user32.EmptyClipboard():
            raise OSError(f"EmptyClipboard failed (WinError {ctypes.get_last_error()})")

        for fmt_name, payload in items:
            if fmt_name in OLE_INTERNAL_FORMATS:
                continue
            fmt_id = user32.RegisterClipboardFormatW(fmt_name)
            if fmt_id == 0:
                raise OSError(f"RegisterClipboardFormatW({fmt_name!r}) failed")

            size = len(payload)
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, max(size, 1))
            if not hmem:
                raise MemoryError("GlobalAlloc failed")

            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                kernel32.GlobalFree(hmem)
                raise OSError("GlobalLock failed")
            try:
                if size > 0:
                    ctypes.memmove(ptr, payload, size)
            finally:
                kernel32.GlobalUnlock(hmem)

            if not user32.SetClipboardData(fmt_id, hmem):
                kernel32.GlobalFree(hmem)
                raise OSError(
                    f"SetClipboardData({fmt_name!r}) failed (WinError {ctypes.get_last_error()})"
                )
    finally:
        user32.CloseClipboard()


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or "format"


def hex_preview(data: bytes, max_bytes: int = 128) -> str:
    chunk = data[:max_bytes]
    lines: list[str] = []
    for offset in range(0, len(chunk), 16):
        part = chunk[offset : offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in part)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in part)
        lines.append(f"    {offset:04X}: {hex_part:<47}  |{ascii_part}|")
    if len(data) > max_bytes:
        lines.append(f"    ... ({len(data)} bytes total)")
    return "\n".join(lines)


def dump_to_dir(
    out_dir: Path,
    entries: Sequence[ClipboardEntry] | None = None,
) -> Path:
    """Dump clipboard entries into `out_dir` with raw `.bin`, `summary.txt`, and `manifest.json`."""
    if entries is None:
        entries = read_all_formats()

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    summary_lines = [f"Found {len(entries)} clipboard formats (dir: {out_dir})\n"]
    manifest_formats: list[dict[str, object]] = []

    for idx, entry in enumerate(entries, start=1):
        is_custom = entry.fmt_id >= 0xC000
        kind = "custom" if is_custom else "standard"
        size_str = f"{len(entry.data)} bytes" if entry.data is not None else "N/A"
        header = (
            f"[{idx}] ID={entry.fmt_id} (0x{entry.fmt_id:04X}) | {kind} | "
            f"name={entry.name!r} | size={size_str}"
        )
        summary_lines.append(header)

        record: dict[str, object] = {
            "index": idx,
            "format_id": entry.fmt_id,
            "name": entry.name,
            "is_custom": is_custom,
            "size": len(entry.data) if entry.data is not None else None,
            "file": None,
            "note": entry.note,
        }

        if entry.data is None:
            summary_lines.append(f"    ({entry.note})")
        else:
            bin_name = f"{idx:02d}_0x{entry.fmt_id:04X}_{sanitize_filename(entry.name)}.bin"
            (out_dir / bin_name).write_bytes(entry.data)
            record["file"] = bin_name
            summary_lines.append(hex_preview(entry.data))
            summary_lines.append(f"    -> saved: {bin_name}")
        summary_lines.append("")
        manifest_formats.append(record)

    (out_dir / "summary.txt").write_text("\n".join(summary_lines), encoding="utf-8")
    manifest = {
        "dumped_at": datetime.now().isoformat(timespec="seconds"),
        "format_count": len(entries),
        "formats": manifest_formats,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return out_dir


def load_dump_dir(dump_dir: Path) -> dict[str, bytes]:
    """Load clipboard format payloads from a dump directory (supports manifest.json and legacy dumps)."""
    dump_dir = Path(dump_dir)
    if not dump_dir.is_dir():
        raise FileNotFoundError(f"Dump directory not found: {dump_dir}")

    manifest_path = dump_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        result: dict[str, bytes] = {}
        for item in manifest.get("formats", []):
            file_name = item.get("file")
            name = item.get("name")
            if file_name and name:
                fp = dump_dir / file_name
                if fp.exists():
                    result[str(name)] = fp.read_bytes()
        return result

    # Fallback: parse summary.txt if present, else match legacy filenames
    result = {}
    summary_path = dump_dir / "summary.txt"
    if summary_path.exists():
        text = summary_path.read_text(encoding="utf-8", errors="replace")
        current_name: str | None = None
        for line in text.splitlines():
            m_name = re.search(r"(?:名称|name)='([^']+)'", line)
            if m_name:
                current_name = m_name.group(1)
            m_file = re.search(r"->\s*(?:已保存|saved):\s*(\S+\.bin)", line)
            if m_file and current_name:
                fp = dump_dir / m_file.group(1)
                if fp.exists():
                    result[current_name] = fp.read_bytes()
                current_name = None
        if result:
            return result

    for bin_file in sorted(dump_dir.glob("*.bin")):
        stem = bin_file.stem
        matched = False
        for suffix, fmt_name in LEGACY_FILENAME_FORMATS.items():
            if stem.endswith(suffix):
                result[fmt_name] = bin_file.read_bytes()
                matched = True
                break
        if not matched:
            result[stem] = bin_file.read_bytes()
    return result
