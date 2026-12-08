"""Folder-kind classification, id allocation, minimal data and preinit.

Split out of :mod:`itpeasy.backend.file.project` (P31-G); behaviour unchanged.
"""

from __future__ import annotations

import sys
from pathlib import Path

from itpeasy.backend.file.codec import PROTECTED_WRITE_DIRS, get_effective_protected_dirs
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)
from ..models import ScreenKind
from .constants import (
    ACCEPTANCE_DIR_PREFIX,
    DEFAULT_MINIMAL_Z_BOUNDS,
    FOLDER_ID_TO_KIND,
    FOLDER_NAME_TO_KIND,
    KIND_TO_FOLDER_ID,
    MINIMAL_Z_BOUNDS,
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_QRECTF,
    QT_TYPE_QSTRING,
    QT_TYPE_QSTRINGLIST,
    SCRATCH_DIR_MARKER,
    SYSTEM_SCREEN_ID_START,
    TEMPLATE_ID_MAX,
)
from .errors import HmiprojProjectError


def _protected_write_dirs() -> tuple[Path, ...]:
    """Return the protected roots, honouring package-level patches.

    ``tests/test_hmiproj_create_screen.py`` patches
    ``itpeasy.hmiproj.project.PROTECTED_WRITE_DIRS``; the compatibility shim
    forwards that write to this package module, so the lookup goes through the
    package attribute instead of a submodule-local copy.
    """

    package = sys.modules.get(__package__ or "")
    if package is not None:
        return tuple(getattr(package, "PROTECTED_WRITE_DIRS", PROTECTED_WRITE_DIRS))
    return tuple(PROTECTED_WRITE_DIRS)


def _normalize_folder_name(name: str | None) -> str:
    text = (name or "").casefold().replace("_", " ")
    return " ".join(text.split())


def classify_folder(folder_id: int, folder_name: str | None) -> str:
    """Return the :class:`ScreenKind` value for one ``ScreenFolder`` row.

    The folder **name** wins over its id; the id is only a fallback when the
    name is empty or unrecognised.  Unknown names *and* unknown ids yield
    ``unknown``.
    """

    by_name = FOLDER_NAME_TO_KIND.get(_normalize_folder_name(folder_name))
    if by_name is not None:
        return str(by_name)
    try:
        numeric_id = int(folder_id)
    except (TypeError, ValueError):
        return str(ScreenKind.UNKNOWN)
    return str(FOLDER_ID_TO_KIND.get(numeric_id, ScreenKind.UNKNOWN))


def screen_is_visible(screen_list_id: int, kind: str) -> bool:
    """Infer whether a ``ScreenList`` row is shown in the ITP screen tree.

    Phase 12b inference, **not yet confirmed by ITP screenshots**:

    * positive ids are real screens and always visible;
    * template screens are visible even though their ids are negative
      (``<= -40000``);
    * every other non-positive id is treated as a deletion tombstone
      (``-1 .. -39999``) and hidden.
    """

    identifier = int(screen_list_id)
    if identifier > 0:
        return True
    if str(kind) == ScreenKind.TEMPLATE and identifier <= TEMPLATE_ID_MAX:
        return True
    return False


def _validated_kind(kind: str) -> str:
    """Return the canonical :class:`ScreenKind` value or raise.

    Accepts a :class:`ScreenKind` member or one of its five string values;
    ``unknown`` is not a creatable kind.  Validation happens before any
    database access so bad kinds fail fast.
    """

    try:
        kind_value = str(ScreenKind(kind))
    except ValueError as exc:
        valid = ", ".join(sorted(KIND_TO_FOLDER_ID))
        raise HmiprojProjectError(
            f"unknown screen kind {kind!r}; expected one of: {valid}"
        ) from exc
    if kind_value not in KIND_TO_FOLDER_ID:
        raise HmiprojProjectError(f"screen kind {kind!r} cannot be created")
    return kind_value


def _is_within_dir(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def next_positive_screen_list_id(current_max: int | None) -> int:
    """Next positive ``ScreenList.Id`` for normal/sis/popup/keyboard screens.

    Phase 12a editor SQL: the usable positive range is ``0 < Id < 40000``
    (ids 40000+ are the reserved system alarm popups), so the allocation is
    ``max(0 < Id < 40000) + 1`` and is globally unique across all kinds.
    """

    next_id = (0 if current_max is None else int(current_max)) + 1
    if next_id >= SYSTEM_SCREEN_ID_START:
        raise HmiprojProjectError(
            f"no free positive ScreenList.Id below the system range {SYSTEM_SCREEN_ID_START}"
        )
    return next_id


def next_template_screen_list_id(current_min: int | None) -> int:
    """Next template ``ScreenList.Id``: ``MIN(Id <= -40000) - 1``.

    The first template in an empty project is ``-40001`` (vendor demo); later
    templates keep decrementing (``abs(Id)`` listing order in the editor SQL).
    """

    return (TEMPLATE_ID_MAX if current_min is None else int(current_min)) - 1


def build_minimal_screen_data(kind: str, name: str, *, qt_major: int = 4) -> bytes:
    """Encode the minimal ``ScreenList.Data`` property stream for one screen kind.

    Shapes follow the Phase 12a vendor evidence: normal screens carry the
    ``templateIds``/``showTemplate`` pair, popups carry ``sceneRect``/
    ``isModal``/``title``, and the remaining kinds only need the z-order
    bounds.  The result is verified to round-trip through
    :func:`parse_property_stream` before it is returned.
    """

    kind_value = _validated_kind(kind)
    z_max_value, z_min_value = MINIMAL_Z_BOUNDS.get(kind_value, DEFAULT_MINIMAL_Z_BOUNDS)
    z_max = WidgetProperty(key="zMaxValue", qtype=QT_TYPE_DOUBLE, is_null=0, value=z_max_value)
    z_min = WidgetProperty(key="zMinValue", qtype=QT_TYPE_DOUBLE, is_null=0, value=z_min_value)
    if kind_value == ScreenKind.NORMAL:
        props = [
            z_max,
            z_min,
            WidgetProperty(key="templateIds", qtype=QT_TYPE_QSTRINGLIST, is_null=0, value=[]),
            WidgetProperty(key="showTemplate", qtype=QT_TYPE_BOOL, is_null=0, value=True),
        ]
    elif kind_value == ScreenKind.POPUP:
        props = [
            z_max,
            z_min,
            WidgetProperty(
                key="sceneRect", qtype=QT_TYPE_QRECTF, is_null=0, value=(0.0, 0.0, 768.0, 384.0)
            ),
            WidgetProperty(key="isModal", qtype=QT_TYPE_BOOL, is_null=0, value=False),
            WidgetProperty(key="title", qtype=QT_TYPE_QSTRING, is_null=0, value=name),
        ]
    else:
        props = [z_max, z_min]

    blob = encode_property_stream(props, qt_major=qt_major)
    parsed = parse_property_stream(blob, qt_major=qt_major)
    if [prop.key for prop in parsed] != [prop.key for prop in props] or any(
        left.value != right.value or left.qtype != right.qtype
        for left, right in zip(parsed, props)
    ):
        raise AssertionError("minimal screen data does not round-trip")
    return blob


def register_popup_preinit(project_dir: Path, screen_list_id: int) -> None:
    """Append ``screen_list_id`` to a copy's ``runtime.ini`` ``PreInitPopupList``.

    Only acceptance copies (``_acceptance_*``) and scratch directories may be
    modified; the protected project/vendor directories are refused outright.
    The file is edited line-wise on raw bytes so its encoding, CRLF endings,
    and every other key survive untouched.  Appending an id that is already
    listed is a no-op.
    """

    directory = Path(project_dir)
    resolved = directory.resolve()
    for root in get_effective_protected_dirs(_protected_write_dirs()):
        if _is_within_dir(resolved, root):
            raise HmiprojProjectError(f"refusing to write inside protected directory: {root}")
    if not any(
        part.startswith(ACCEPTANCE_DIR_PREFIX) or SCRATCH_DIR_MARKER in part
        for part in resolved.parts
    ):
        raise HmiprojProjectError(
            "register_popup_preinit only writes _acceptance_*/scratch copies, "
            f"not {directory}"
        )
    ini_path = directory / "runtime.ini"
    if not ini_path.is_file():
        raise HmiprojProjectError(f"runtime.ini not found in {directory}")

    raw = ini_path.read_bytes()
    lines = raw.splitlines(keepends=True)
    general_index = None
    for index, line in enumerate(lines):
        if line.strip() == b"[General]":
            general_index = index
            break
    if general_index is None:
        raise HmiprojProjectError(f"runtime.ini has no [General] section: {ini_path}")

    section_end = len(lines)
    preinit_index = None
    for index in range(general_index + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith(b"[") and stripped.endswith(b"]"):
            section_end = index
            break
        if stripped.startswith(b"PreInitPopupList") and b"=" in stripped:
            preinit_index = index
            break

    entry = str(int(screen_list_id)).encode("ascii")
    if preinit_index is None:
        eol = b"\r\n" if lines[general_index].endswith(b"\r\n") else b"\n"
        insert_at = section_end
        while insert_at > general_index + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, b"PreInitPopupList=" + entry + eol)
    else:
        line = lines[preinit_index]
        eol = b"\r\n" if line.endswith(b"\r\n") else (b"\n" if line.endswith(b"\n") else b"")
        body = line[: len(line) - len(eol)] if eol else line
        _, _, value = body.partition(b"=")
        existing = [part.strip() for part in value.split(b",") if part.strip()]
        if entry in existing:
            return
        existing.append(entry)
        lines[preinit_index] = b"PreInitPopupList=" + b", ".join(existing) + eol
    ini_path.write_bytes(b"".join(lines))


_register_popup_preinit_file = register_popup_preinit
