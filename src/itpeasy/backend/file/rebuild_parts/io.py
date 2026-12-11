"""Spec/provenance IO and source-row reads for rebuild (P31-G)."""

from __future__ import annotations

import binascii
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, Iterable

from ..codec import NativeSqliteCodec, ensure_write_target_allowed
from ..project import QT_TYPE_DOUBLE
from ..serialize import SerializeBridgeError, rewrite_widget_zvalue
from itpeasy.qt.datastream import parse_property_stream

from .errors import HmiprojRebuildError


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_spec_and_provenance(
    spec_path: Path, *, require_provenance: bool = True
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    spec_path = Path(spec_path)
    if not spec_path.is_file():
        raise HmiprojRebuildError(f"spec JSON not found: {spec_path}")
    sidecar_path = Path(str(spec_path) + ".provenance.json")
    if not sidecar_path.is_file():
        if not require_provenance:
            return json.loads(spec_path.read_text(encoding="utf-8")), None
        raise HmiprojRebuildError(
            f"provenance side-car not found: {sidecar_path} "
            "(export-spec writes it by default; --no-provenance disables it)"
        )
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        provenance = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HmiprojRebuildError(f"cannot read spec/side-car: {exc}") from exc
    if not isinstance(spec, dict) or not isinstance(provenance, dict):
        raise HmiprojRebuildError("spec and provenance must both be JSON objects")
    return spec, provenance


def _prepare_out_dir(
    base_project: Path,
    out_dir: Path,
    *,
    force: bool,
    output_name: str | None = None,
) -> Path:
    """Copy the base project directory wholesale and return its .hmiproj path.

    The whole directory (``runtime.ini``, ``fonts/``, ``history/``, ...) is
    required for ITP to open the copy — copying just the ``.hmiproj`` file
    would produce a project ITP cannot load.

    ``output_name`` optionally renames the copied ``.hmiproj`` file inside
    ``out_dir`` (the directory itself is already the user's chosen project
    folder, so inheriting the donor sample's file name is meaningless).
    """

    base_project = Path(base_project)
    out_dir = Path(out_dir)
    if not base_project.is_file():
        raise HmiprojRebuildError(f"base project .hmiproj not found: {base_project}")
    base_dir = base_project.parent
    if out_dir.exists() and not out_dir.is_dir():
        raise HmiprojRebuildError(f"out_dir exists and is not a directory: {out_dir}")
    if out_dir.is_dir() and any(out_dir.iterdir()) and not force:
        raise HmiprojRebuildError(
            f"out_dir is not empty: {out_dir} (pass --force to overwrite)"
        )
    target_name = str(output_name or "").strip() or base_project.name
    if Path(target_name).name != target_name or not target_name.lower().endswith(".hmiproj"):
        raise HmiprojRebuildError(
            f"output_name must be a plain *.hmiproj file name: {target_name!r}"
        )
    out_project = out_dir / target_name
    # Writes must never land in the protected project/vendor directories; the
    # source file itself is never a legal target either.
    ensure_write_target_allowed(src=base_project, out=out_project, force=True)
    if out_dir.exists():
        shutil.copytree(base_dir, out_dir, dirs_exist_ok=True)
    else:
        shutil.copytree(base_dir, out_dir)
    copied_base = out_dir / base_project.name
    if target_name != base_project.name:
        if not copied_base.is_file():
            raise HmiprojRebuildError(
                f"copied base project is missing: {copied_base}"
            )
        if out_project.exists():
            out_project.unlink()
        copied_base.rename(out_project)
    return out_project


def _screen_entries(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """All spec screens in rebuild order: templates, sis, popups, keyboards, normal."""

    entries: list[tuple[str, dict[str, Any]]] = []
    for collection in ("templates", "screen_in_screens", "popups", "keyboards", "screens"):
        for index, screen in enumerate(spec.get(collection) or []):
            entry = dict(screen)
            entry["_collection"] = collection
            entry["_collection_index"] = index
            entries.append(entry)
    if not entries:
        raise HmiprojRebuildError(
            "spec carries no screen collections; "
            "rebuild_from_spec expects a ProjectSpec-shaped dict (a single "
            "ScreenSpec would rebuild zero screens silently)"
        )
    return entries


#: Row-id chunk size for the bulk source ``Screen`` read.  Keeping the
#: statement short avoids huge request payloads for very large projects.
SOURCE_ROW_CHUNK = 500


def _load_source_widget_rows(
    codec: NativeSqliteCodec, source_project: Path, row_ids: Iterable[int]
) -> dict[int, dict[str, Any]]:
    """Bulk-load the source ``Screen`` rows the provenance points at.

    One bridge round-trip per :data:`SOURCE_ROW_CHUNK` ids replaces the
    per-widget reads of the legacy copy path.  A missing row is simply absent
    from the result (the caller emits the ``widget copy failed`` warning).
    """

    ids = sorted({int(value) for value in row_ids})
    rows_by_id: dict[int, dict[str, Any]] = {}
    for start in range(0, len(ids), SOURCE_ROW_CHUNK):
        chunk = ids[start : start + SOURCE_ROW_CHUNK]
        id_list = ", ".join(str(value) for value in chunk)
        rows = codec.query(
            source_project,
            'SELECT Id, Name, ClassName, Data IS NULL, hex(Data) FROM "Screen" '
            f"WHERE Id IN ({id_list})",
        )
        for row in rows:
            row_id = int(row[0])
            blob: bytes | None = None
            if row[3] not in ("1", 1):
                blob = binascii.unhexlify(row[4] or "")
            rows_by_id[row_id] = {
                "name": row[1] or "",
                "class_name": row[2] or "",
                "data": blob,
            }
    return rows_by_id


def _source_z_value_matches_row(
    blob: bytes, row_id: int, *, qt_major: int
) -> tuple[bool, str | None]:
    """Check the vendor ``zValue == Screen.Id`` convention before aligning.

    Returns ``(ok, reason)``.  ``ok`` also requires a byte-exact rewrite
    preflight, so the later rewrite to the *new* id (same fixed-width double)
    is expected to succeed.  A refusal never changes the copied bytes; the
    caller reports ``reason`` as a warning.
    """

    try:
        properties = parse_property_stream(blob, qt_major=qt_major)
    except Exception as exc:  # noqa: BLE001 - unparsable rows copy verbatim
        return False, f"source row cannot be parsed ({exc})"
    prop = next((item for item in properties if item.key == "zValue"), None)
    if prop is None:
        return False, "source row has no zValue property"
    if prop.qtype != QT_TYPE_DOUBLE:
        return False, (
            f"source zValue has qtype {prop.qtype}, expected {QT_TYPE_DOUBLE}"
        )
    try:
        current = float(prop.value)
    except (TypeError, ValueError):
        return False, f"source zValue {prop.value!r} is not numeric"
    if current != float(int(row_id)):
        return False, (
            f"source zValue {current:g} != source Screen.Id {int(row_id)}; "
            "custom stacking is kept"
        )
    try:
        rewrite_widget_zvalue(blob, float(int(row_id)) + 1.0, qt_major=qt_major)
    except SerializeBridgeError as exc:
        return False, f"source zValue cannot be rewritten byte-exactly ({exc})"
    return True, None
