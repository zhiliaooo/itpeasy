"""Custom image asset staging for offline ``.hmiproj`` project rebuilds.

InoTouchPad loads widget images referenced by ``pixmapName`` (``GraphicsView``,
``SimpleGraphicsView``, ``GifDisplayItem``) and ``iconName`` (``Button``) from
the ``images/`` folder beside the ``.hmiproj`` file.

This module validates image filenames and magic headers, copies/decodes
project-level ``ProjectSpec.images[]`` entries into ``<out_dir>/images/``, and
automatically stages local file paths supplied directly in ``extra.pixmapName``
or ``extra.iconName`` (rewriting the widget property to the plain filename that
InoTouchPad expects).
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any

SUPPORTED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".svg"}
)

_IMAGE_EXTRA_KEYS: tuple[str, ...] = ("pixmapName", "iconName")

_SCREEN_COLLECTIONS: tuple[str, ...] = (
    "templates",
    "screen_in_screens",
    "popups",
    "keyboards",
    "screens",
)


class HmiprojAssetError(ValueError):
    """Raised when a custom image asset is invalid, missing, or collides."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_asset_filename(name: str) -> str:
    clean = str(name or "").strip()
    if not clean:
        raise HmiprojAssetError("image asset name must be non-empty")
    if "/" in clean or "\\" in clean or ".." in clean or Path(clean).name != clean:
        raise HmiprojAssetError(
            f"image asset name {clean!r} must be a plain filename without path separators"
        )
    ext = Path(clean).suffix.lower()
    if ext not in SUPPORTED_IMAGE_EXTENSIONS:
        raise HmiprojAssetError(
            f"image asset {clean!r} has unsupported extension {ext!r} "
            f"(supported: {', '.join(sorted(SUPPORTED_IMAGE_EXTENSIONS))})"
        )
    return clean


def _validate_image_bytes(name: str, data: bytes) -> None:
    if not data:
        raise HmiprojAssetError(f"image asset {name!r} is empty")
    ext = Path(name).suffix.lower()
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HmiprojAssetError(f"image asset {name!r} does not have a valid PNG header")
    if ext in (".jpg", ".jpeg") and not data.startswith(b"\xff\xd8\xff"):
        raise HmiprojAssetError(f"image asset {name!r} does not have a valid JPEG header")
    if ext == ".bmp" and not data.startswith(b"BM"):
        raise HmiprojAssetError(f"image asset {name!r} does not have a valid BMP header")
    if ext == ".gif" and not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        raise HmiprojAssetError(f"image asset {name!r} does not have a valid GIF header")
    if ext == ".svg":
        head = data[:512].lstrip()
        if b"<svg" not in head.lower() and not head.startswith(b"<?xml"):
            raise HmiprojAssetError(f"image asset {name!r} does not look like valid SVG XML")


def _write_asset_file(images_dir: Path, name: str, data: bytes) -> str:
    clean = _validate_asset_filename(name)
    _validate_image_bytes(clean, data)
    images_dir.mkdir(parents=True, exist_ok=True)
    dest = images_dir / clean
    digest = _sha256_bytes(data)
    if dest.is_file():
        existing_digest = _sha256_bytes(dest.read_bytes())
        if existing_digest == digest:
            return clean
        raise HmiprojAssetError(
            f"image asset collision at {dest}: existing file differs from new content"
        )
    dest.write_bytes(data)
    return clean


def _load_asset_bytes(asset: dict[str, Any], *, base_dir: Path | None = None) -> tuple[str, bytes]:
    raw_name = asset.get("name")
    raw_path = asset.get("path")
    raw_b64 = asset.get("base64")

    if raw_b64 is not None:
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise HmiprojAssetError("base64 image asset requires a non-empty 'name'")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise HmiprojAssetError(f"image asset {raw_name!r} 'base64' must be a non-empty string")
        payload = raw_b64.strip()
        if "," in payload and payload.lower().startswith("data:"):
            payload = payload.split(",", 1)[1]
        try:
            data = base64.b64decode(payload, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise HmiprojAssetError(
                f"image asset {raw_name!r} carries invalid base64 data: {exc}"
            ) from exc
        return raw_name.strip(), data

    if isinstance(raw_path, str) and raw_path.strip():
        src = Path(raw_path.strip())
        if not src.is_absolute() and base_dir is not None:
            candidate = base_dir / src
            if candidate.is_file():
                src = candidate
        if not src.is_file():
            raise HmiprojAssetError(f"image asset source file not found: {src}")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else src.name
        return name, src.read_bytes()

    raise HmiprojAssetError(
        f"image asset {raw_name!r} requires either 'path' or 'base64'"
    )


def stage_project_images(
    spec: dict[str, Any],
    out_dir: Path,
    *,
    spec_dir: Path | None = None,
    warnings: list[str] | None = None,
) -> list[str]:
    """Copy/decode custom images into ``<out_dir>/images/`` and normalize widget refs.

    1. Stages every entry in ``spec["images"]``.
    2. Inspects every widget's ``extra.pixmapName`` and ``extra.iconName``:
       if a value contains a path separator or resolves to an existing local
       file, stages that file into ``<out_dir>/images/<basename>`` and rewrites
       the widget property to ``<basename>``.
    3. Emits a warning if a widget references a custom filename that does not
       exist in ``<out_dir>/images/`` (skipping built-in ``item_*.svg`` defaults).

    Returns the sorted list of staged image filenames.
    """
    images_dir = Path(out_dir) / "images"
    staged: set[str] = set()

    for asset in spec.get("images") or []:
        if not isinstance(asset, dict):
            raise HmiprojAssetError("each entry in spec.images must be an object")
        name, data = _load_asset_bytes(asset, base_dir=spec_dir)
        staged.add(_write_asset_file(images_dir, name, data))

    for coll in _SCREEN_COLLECTIONS:
        for screen in spec.get(coll) or []:
            if not isinstance(screen, dict):
                continue
            for widget in screen.get("widgets") or []:
                if not isinstance(widget, dict):
                    continue
                extra = widget.get("extra")
                if not isinstance(extra, dict):
                    continue
                for key in _IMAGE_EXTRA_KEYS:
                    val = extra.get(key)
                    if not isinstance(val, str) or not val.strip():
                        continue
                    text = val.strip()
                    has_sep = "/" in text or "\\" in text
                    candidate = Path(text)
                    if not candidate.is_absolute() and spec_dir is not None and not (images_dir / text).is_file():
                        rel_candidate = spec_dir / candidate
                        if rel_candidate.is_file():
                            candidate = rel_candidate
                    if has_sep or candidate.is_file():
                        if not candidate.is_file():
                            raise HmiprojAssetError(
                                f"widget {widget.get('name') or widget.get('type')!r} "
                                f"extra.{key} references missing file: {text}"
                            )
                        fname = _write_asset_file(images_dir, candidate.name, candidate.read_bytes())
                        extra[key] = fname
                        staged.add(fname)
                    elif (
                        warnings is not None
                        and not text.startswith("item_")
                        and not (images_dir / text).is_file()
                    ):
                        warnings.append(
                            f"widget {widget.get('name') or widget.get('type')!r} "
                            f"references extra.{key}={text!r}, which is not present in {images_dir}"
                        )

    return sorted(staged)


__all__ = [
    "HmiprojAssetError",
    "SUPPORTED_IMAGE_EXTENSIONS",
    "stage_project_images",
]
