"""Byte-exact property-stream rewriting helpers and Group constructors.

Split out of :mod:`itpeasy.backend.file.project` (P31-G); behaviour unchanged.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from itpeasy.qt.datastream import (
    QVariantValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)
from ..serialize import SerializeBridgeError, rewrite_widget_zvalue
from .constants import (
    QT_TYPE_DOUBLE,
    QT_TYPE_QSTRING,
    QT_TYPE_QSTRINGLIST,
    QT_TYPE_QVARIANTLIST,
)
from .errors import HmiprojProjectError

def rewrite_widget_position(
    blob: bytes,
    *,
    x: float | None = None,
    y: float | None = None,
    qt_major: int = 4,
) -> bytes:
    """Return ``blob`` with only the widget's ``pos`` property changed.

    ``geometry`` in the recovered streams is centred on the widget origin, so
    moving a widget only needs ``pos``; every other property is re-encoded and
    compared byte-for-byte before the result is returned.
    """

    if x is None and y is None:
        return blob
    properties = parse_property_stream(blob, qt_major=qt_major)
    index = next((i for i, prop in enumerate(properties) if prop.key == "pos"), None)
    if index is None:
        raise HmiprojProjectError("widget property stream has no 'pos' property")
    original = properties[index]
    value = original.value
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise HmiprojProjectError(f"'pos' is not a point: {value!r}")
    new_value = (
        float(value[0]) if x is None else float(x),
        float(value[1]) if y is None else float(y),
    )
    if new_value == (float(value[0]), float(value[1])):
        return blob

    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise HmiprojProjectError("property stream is not byte-exact; refusing to rewrite it")
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    try:
        new_piece = encode_property_stream([replacement], qt_major=qt_major)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HmiprojProjectError(f"position {new_value!r} cannot be encoded") from exc
    if len(new_piece) != len(pieces[index]):
        raise HmiprojProjectError("position re-encode changed the property size")
    new_pieces = list(pieces)
    new_pieces[index] = new_piece
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def append_group_child_id(
    blob: bytes,
    widget_id: int,
    *,
    qt_major: int = 4,
) -> bytes:
    """Append ``widget_id`` to a Group property stream's ``childIds`` text.

    The vendor format is a comma-separated list with a trailing comma
    (``'2,1,'``).  An id that is already present is left untouched.
    """

    properties = parse_property_stream(blob, qt_major=qt_major)
    index = next((i for i, prop in enumerate(properties) if prop.key == "childIds"), None)
    if index is None:
        raise HmiprojProjectError("Group property stream has no 'childIds' property")
    original = properties[index]
    if original.value is not None and not isinstance(original.value, str):
        raise HmiprojProjectError(f"'childIds' is not text: {original.value!r}")
    current = original.value or ""
    existing = [part for part in current.split(",") if part]
    if str(int(widget_id)) in existing:
        return blob
    delimiter = "" if current.endswith(",") or not current else ","
    new_value = f"{current}{delimiter}{int(widget_id)},"

    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise HmiprojProjectError("property stream is not byte-exact; refusing to rewrite it")
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    new_pieces = list(pieces)
    new_pieces[index] = encode_property_stream([replacement], qt_major=qt_major)
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def parse_group_child_ids(value: Any) -> list[int]:
    """Parse a Group ``childIds`` text into source widget ids.

    The vendor format is a comma-separated list with a trailing comma
    (``"125,127,123,"``).  Empty segments are ignored; a non-text value or a
    non-integer segment raises :class:`HmiprojProjectError`.
    """

    if value is None:
        return []
    if not isinstance(value, str):
        raise HmiprojProjectError(f"'childIds' is not text: {value!r}")
    result: list[int] = []
    for part in value.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            result.append(int(text))
        except ValueError as exc:
            raise HmiprojProjectError(
                f"'childIds' contains a non-integer segment {text!r}"
            ) from exc
    return result


def rewrite_group_child_ids(
    blob: bytes,
    id_map: dict[int, int],
    *,
    qt_major: int = 4,
) -> bytes:
    """Replace source child ids in a Group ``childIds`` text.

    Order and the vendor trailing-comma style are preserved; every other
    property keeps its exact bytes.  A child id that has no rebuilt target
    raises instead of writing a dangling reference.
    """

    properties = parse_property_stream(blob, qt_major=qt_major)
    index = next(
        (i for i, prop in enumerate(properties) if prop.key == "childIds"), None
    )
    if index is None:
        raise HmiprojProjectError("Group property stream has no 'childIds' property")
    original = properties[index]
    if not isinstance(original.value, str):
        raise HmiprojProjectError(
            f"'childIds' is not text: {original.value!r}"
        )
    trailing = original.value.endswith(",")
    new_ids: list[str] = []
    missing: list[int] = []
    for part in original.value.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            old_id = int(text)
        except ValueError as exc:
            raise HmiprojProjectError(
                f"'childIds' contains a non-integer segment {text!r}"
            ) from exc
        new_id = id_map.get(old_id)
        if new_id is None:
            missing.append(old_id)
            continue
        if int(new_id) < 0:
            raise HmiprojProjectError(
                f"Group child id {old_id} mapped to a negative id {new_id}"
            )
        new_ids.append(str(int(new_id)))
    if missing:
        raise HmiprojProjectError(
            f"Group childIds reference id(s) that were not rebuilt: "
            f"{sorted(set(missing))}"
        )
    new_value = ",".join(new_ids) + ("," if trailing and new_ids else "")
    if new_value == original.value:
        return blob

    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise HmiprojProjectError("property stream is not byte-exact; refusing to rewrite it")
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    new_pieces = list(pieces)
    new_pieces[index] = encode_property_stream([replacement], qt_major=qt_major)
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def build_group_data(
    child_ids: Iterable[int],
    *,
    qt_major: int = 4,
) -> bytes:
    """Build the minimal vendor-shaped ``Group`` property stream.

    Mirrors the Phase 22 182 B sample exactly:

    1. ``section`` (qtype 10) ``'AbstractItem'``;
    2. ``childIds`` (qtype 10 QString) — decimal ids in the given order, each
       followed by a comma (the vendor trailing comma is part of the format);
    3. ``zValue`` (qtype 6 double) — placeholder ``0.0`` that
       :func:`rewrite_group_zvalue` replaces with the new row id (or an
       explicit spec value) behind the byte-exact guard;
    4. ``section`` (qtype 10) ``'WidgetItemAnimation'``.

    ``childIds`` order is independent of the Z order (Phase 22: 145/215
    Groups are non-monotonic), so the sequence is written verbatim.  The
    encoded stream is parsed back and compared byte-for-byte before it is
    returned; a mismatch refuses to produce bytes.
    """

    ids = [int(child_id) for child_id in child_ids]
    if not ids:
        raise HmiprojProjectError("Group childIds must not be empty")
    if any(child_id < 0 for child_id in ids):
        raise HmiprojProjectError(
            f"Group childIds must be positive Screen.Id values (got {ids!r})"
        )
    if len(set(ids)) != len(ids):
        raise HmiprojProjectError(f"Group childIds contain duplicates: {ids!r}")
    child_text = "".join(f"{child_id}," for child_id in ids)
    blob = encode_property_stream(
        [
            WidgetProperty(
                key="section", qtype=QT_TYPE_QSTRING, is_null=0, value="AbstractItem"
            ),
            WidgetProperty(
                key="childIds", qtype=QT_TYPE_QSTRING, is_null=0, value=child_text
            ),
            WidgetProperty(
                key="zValue", qtype=QT_TYPE_DOUBLE, is_null=0, value=0.0
            ),
            WidgetProperty(
                key="section",
                qtype=QT_TYPE_QSTRING,
                is_null=0,
                value="WidgetItemAnimation",
            ),
        ],
        qt_major=qt_major,
    )
    if (
        encode_property_stream(parse_property_stream(blob, qt_major=qt_major), qt_major=qt_major)
        != blob
    ):
        raise HmiprojProjectError(
            "Group data is not byte-exact after a parse/encode round-trip"
        )
    return blob


def rewrite_group_zvalue(
    blob: bytes,
    *,
    new_group_id: int,
    z_value: float | None = None,
    align_z_value: bool = False,
    qt_major: int = 4,
) -> bytes:
    """Rewrite a Group row's ``zValue`` for a freshly allocated row id.

    ``align_z_value=True`` writes the new ``Screen.Id`` (the ``--no-source``
    convention shared with compiled widget rows); ``z_value`` writes one
    explicit finite double.  Neither option (the source-mode default) returns
    ``blob`` untouched.  Only the ``zValue`` property segment is replaced; the
    shared byte guard refuses any re-encode that would change other bytes.
    """

    if align_z_value and z_value is not None:
        raise HmiprojProjectError(
            "Group zValue accepts either z_value or align_z_value, not both"
        )
    if not align_z_value and z_value is None:
        return blob
    target = float(new_group_id) if align_z_value else float(z_value)
    if not math.isfinite(target):
        raise HmiprojProjectError(
            f"Group zValue must be a finite double (got {target!r})"
        )
    try:
        return rewrite_widget_zvalue(blob, target, qt_major=qt_major)
    except SerializeBridgeError as exc:
        raise HmiprojProjectError(f"Group zValue rewrite failed: {exc}") from exc


def rewrite_screen_property(
    blob: bytes,
    key: str,
    value: Any,
    *,
    append_missing: bool = False,
    qtype: int | None = None,
    qt_major: int = 4,
    context: str = "",
) -> bytes:
    """Return ``blob`` with one ``ScreenList.Data`` property replaced or appended.

    Every parsed property is re-encoded and compared byte-for-byte against the
    original before the change, so untouched properties keep their exact bytes
    (same safety pattern as :func:`rewrite_widget_position`).  When ``key`` is
    absent, ``append_missing=True`` appends a ``qtype``-encoded property;
    otherwise the call fails instead of guessing a slot.  When the property
    exists, its own qtype is kept and a supplied ``qtype`` must match it.
    """

    try:
        properties = parse_property_stream(blob, qt_major=qt_major)
    except Exception as exc:
        raise HmiprojProjectError(f"cannot parse property stream: {exc}") from exc
    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise HmiprojProjectError("property stream is not byte-exact; refusing to rewrite it")

    index = next((i for i, prop in enumerate(properties) if prop.key == key), None)
    if index is None:
        if not append_missing:
            raise HmiprojProjectError(f"property {key!r} not found{context}")
        if qtype is None:
            raise HmiprojProjectError(
                f"qtype is required to append the missing property {key!r}"
            )
        replacement = WidgetProperty(
            key=key, qtype=int(qtype), is_null=0, value=value
        )
        try:
            new_piece = encode_property_stream([replacement], qt_major=qt_major)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HmiprojProjectError(
                f"value {value!r} does not fit property {key!r} (qtype={qtype})"
            ) from exc
        return blob + new_piece

    original = properties[index]
    if qtype is not None and original.qtype != int(qtype):
        raise HmiprojProjectError(
            f"property {key!r} has qtype {original.qtype}, expected {qtype}"
        )
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=value
    )
    try:
        new_piece = encode_property_stream([replacement], qt_major=qt_major)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HmiprojProjectError(
            f"value {value!r} does not fit property {key!r} (qtype={original.qtype})"
        ) from exc

    new_pieces = list(pieces)
    new_pieces[index] = new_piece
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


# Internal alias kept for HmiprojWriteBatch call sites.
_rewrite_property_blob = rewrite_screen_property


def _bind_template_blob(
    blob: bytes,
    template_id: int,
    *,
    qt_major: int = 4,
    context: str = "",
) -> bytes | None:
    """Return ``blob`` with ``template_id`` appended to ``templateIds``.

    ``None`` means the template is already bound and no write is needed.
    Shared by :meth:`HmiprojProject.bind_template` and
    :class:`HmiprojWriteBatch`.
    """

    template_value = int(template_id)
    try:
        properties = parse_property_stream(blob, qt_major=qt_major)
    except Exception as exc:
        raise HmiprojProjectError(f"cannot parse property stream: {exc}") from exc
    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise HmiprojProjectError("property stream is not byte-exact; refusing to rewrite it")

    index = next(
        (i for i, prop in enumerate(properties) if prop.key == "templateIds"), None
    )
    if index is None:
        new_prop = WidgetProperty(
            key="templateIds",
            qtype=QT_TYPE_QSTRINGLIST,
            is_null=0,
            value=[str(template_value)],
        )
        pieces.append(encode_property_stream([new_prop], qt_major=qt_major))
    else:
        original = properties[index]
        if original.qtype == QT_TYPE_QSTRINGLIST:
            current = list(original.value or [])
            entry = str(template_value)
            if entry in current:
                return None
            new_value = current + [entry]
        elif original.qtype == QT_TYPE_QVARIANTLIST:
            current = list(original.value or [])
            if any(
                isinstance(item, QVariantValue) and int(item.value) == template_value
                for item in current
            ):
                return None
            new_value = current + [
                QVariantValue(qtype=2, is_null=0, value=template_value)
            ]
        else:
            raise HmiprojProjectError(
                f"'templateIds' has unsupported qtype {original.qtype}{context}"
            )
        replacement = WidgetProperty(
            key=original.key, qtype=original.qtype, is_null=0, value=new_value
        )
        pieces[index] = encode_property_stream([replacement], qt_major=qt_major)
    return b"".join(pieces)
