"""Compiler-DB bridge (Phase 16): DSL widget dicts -> ``Screen.Data`` row bytes.

The compiler models the *clipboard* ``Screen/copy`` property stream; the
database stores one ``Screen.Data`` row per widget without the clipboard
envelope.  Phase 16-① diffed the two shapes (``docs/re/phase-16-compiler-db-bridge.md``):

* the clipboard stream opens with ``className``/``id``/``objectName`` — those
  live in the ``Screen`` columns on the DB side and are stripped here;
* DB rows carry a ``zValue`` property (vendor rows write ``zValue ==
  Screen.Id``) which the clipboard stream never has — it is inserted right
  after ``transform`` (vendor order: ``section, transform, zValue, …``);
* everything else keeps the compiler's key order, including both ``section``
  markers (the first one is the ITP class-boundary marker; writing it wrong
  makes ITP silently drop the widget — Phase 6);
* geometry needs **no** translation: for every ``geometry_mode`` the top-left
  corner is ``pos + geometry.x/y`` on both sides, so the compiler's ``pos`` /
  ``geometry`` / ``rect`` / ``line`` values are copied verbatim.

The compiler and profiles are used read-only (import side); nothing under
``dsl/`` / ``profiles/`` is modified.
"""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.compiler import compile_screen
from itpeasy.dsl.models import CanvasSpec, ScreenSpec, WidgetSpec
from itpeasy.dsl.themes import _variant_defaults, get_theme
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

#: Theme the bridge screen compiles with (``ScreenSpec.theme`` default).  The
#: padded ``number_field`` coalescing below must resolve the same defaults the
#: clipboard compiler would have used for the outer frame.
BRIDGE_THEME = "industrial_light_blue"

#: Horizontal text inset the clipboard compiler subtracts before lowering
#: ``padding_x`` into the inset widget (``NATIVE_TEXT_INSET_X``).
_NATIVE_TEXT_INSET_X = 4

#: ``build_widget_qss`` gives an un-padded NumberIOField ``padding: 0px 8px``;
#: the inset widget therefore carries this extra content inset.
_FIELD_INNER_PADDING_X = 8

#: DSL border-style spellings -> QSS border-style keywords.
_QSS_BORDER_STYLES = {
    "solid": "solid",
    "dashed": "dashed",
    "dotted": "dotted",
    "dash_dot": "dash-dot",
    "dash_dot_dot": "dash-dot-dot",
    "none": "none",
}

#: QVariant metatype id of ``zValue`` (double; matches the project-side
#: ``QT_TYPE_DOUBLE`` and every vendor ``Screen.Data`` row observed).
QT_TYPE_DOUBLE = 6

#: QVariant metatype id of the ``BitButton`` built-in switch properties
#: (``writeTagMode``/``activeScreenId`` are native ``int`` properties).
QT_TYPE_INT = 2

#: ``BitButton`` built-in screen-switch value of ``writeTagMode``
#: (``phase-10b``: built-in switch and ``function`` rows are mutually exclusive
#: storage forms).
BIT_BUTTON_NAV_MODE = 5

#: ``ActionSpec.params`` flag an exporter sets on a ``navigate`` action that is
#: already stored as the BitButton built-in (``writeTagMode=5`` +
#: ``activeScreenId``).  Rebuild uses it to keep exactly one carrier.
BUILTIN_NAV_PARAM = "builtin"

#: Encoded size of the ``activeScreenId`` property fragment: QString key +
#: qtype 2 + int32 value (41 B probed on V1R7C03SPC2, matching the parallel
#: Phase 21 format forensics).  The value occupies the trailing 4 bytes.
ACTIVE_SCREEN_ID_FRAGMENT_SIZE = 41

#: Clipboard envelope keys that live in ``Screen`` columns on the DB side.
#: ``className`` -> ``Screen.ClassName``, ``id`` -> ``Screen.Id``,
#: ``objectName`` -> ``Screen.Name``.
CLIPBOARD_ENVELOPE_KEYS: frozenset[str] = frozenset({"className", "id", "objectName"})

#: DB-only property every vendor ``Screen.Data`` row carries.  Vendor rows
#: write ``zValue == Screen.Id``; :func:`rewrite_widget_zvalue` re-points the
#: placeholder at the real row id inside ``HmiprojProject.add_widget_data``.
#: Insert position: right after ``transform`` (vendor key order
#: ``section, transform, zValue, geometry, pos, …``).
ZVALUE_PLACEHOLDER: float = 0.0

DEFAULT_BRIDGE_CANVAS: tuple[float, float] = (1024.0, 768.0)


class SerializeBridgeError(RuntimeError):
    """Raised when a DSL widget dict cannot be converted into row bytes."""


def rewrite_widget_zvalue(
    blob: bytes,
    z_value: float,
    *,
    qt_major: int = 4,
) -> bytes:
    """Return ``blob`` with only the widget's ``zValue`` property changed.

    The stream is re-encoded property by property and compared byte-for-byte
    against the original first (same safety pattern as
    ``rewrite_widget_position``); the replacement keeps the property size, so
    untouched segments stay byte-identical.
    """

    properties = parse_property_stream(blob, qt_major=qt_major)
    index = next((i for i, prop in enumerate(properties) if prop.key == "zValue"), None)
    if index is None:
        raise SerializeBridgeError("widget property stream has no 'zValue' property")
    original = properties[index]
    if original.qtype != QT_TYPE_DOUBLE:
        raise SerializeBridgeError(
            f"'zValue' has unexpected qtype {original.qtype}; refusing to rewrite"
        )
    new_value = float(z_value)
    if new_value == float(original.value):
        return blob

    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise SerializeBridgeError(
            "property stream is not byte-exact; refusing to rewrite it"
        )
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    new_pieces = list(pieces)
    new_pieces[index] = encode_property_stream([replacement], qt_major=qt_major)
    if len(new_pieces[index]) != len(pieces[index]):
        raise SerializeBridgeError("zValue re-encode changed the property size")
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def bit_button_nav_target(props: list[WidgetProperty]) -> int | None:
    """Return the built-in screen target of a parsed BitButton row, or ``None``.

    Only ``writeTagMode == 5`` with a positive ``activeScreenId`` is a carrier;
    ``-1`` is the documented "no target" sentinel (``phase-10b``).
    """

    mode = next((prop.value for prop in props if prop.key == "writeTagMode"), None)
    target = next((prop.value for prop in props if prop.key == "activeScreenId"), None)
    if mode != BIT_BUTTON_NAV_MODE or target is None:
        return None
    try:
        target_id = int(target)
    except (TypeError, ValueError):
        return None
    if target_id <= 0:
        return None
    return target_id


def rewrite_widget_screen_ref(
    blob: bytes,
    new_screen_id: int,
    *,
    old_screen_id: int | None = None,
    qt_major: int = 4,
) -> bytes:
    """Return ``blob`` with only the widget's ``activeScreenId`` changed.

    This is the rebuild-side remap of a BitButton built-in screen switch: the
    stream is re-encoded property by property and compared byte-for-byte
    against the original first (same safety pattern as
    :func:`rewrite_widget_zvalue`), so every other property keeps its exact
    bytes.  ``old_screen_id`` acts as a guard: when given, the stream must
    currently point at that id, otherwise the rewrite is refused instead of
    silently retargeting an unexpected screen.  Rewriting the same id is a
    no-op.
    """

    properties = parse_property_stream(blob, qt_major=qt_major)
    index = next(
        (i for i, prop in enumerate(properties) if prop.key == "activeScreenId"),
        None,
    )
    if index is None:
        raise SerializeBridgeError(
            "widget property stream has no 'activeScreenId' property"
        )
    original = properties[index]
    if original.qtype != QT_TYPE_INT:
        raise SerializeBridgeError(
            f"'activeScreenId' has unexpected qtype {original.qtype}; "
            "refusing to rewrite"
        )
    try:
        current_id = int(original.value)
    except (TypeError, ValueError) as exc:
        raise SerializeBridgeError(
            f"'activeScreenId' is not an integer: {original.value!r}"
        ) from exc
    if old_screen_id is not None and current_id != int(old_screen_id):
        raise SerializeBridgeError(
            f"'activeScreenId' points at {current_id}, expected {old_screen_id}; "
            "refusing to rewrite"
        )
    new_value = int(new_screen_id)
    if new_value <= 0:
        raise SerializeBridgeError(
            f"refusing to write non-positive 'activeScreenId' {new_value}"
        )
    if new_value == current_id:
        return blob

    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in properties]
    if b"".join(pieces) != blob:
        raise SerializeBridgeError(
            "property stream is not byte-exact; refusing to rewrite it"
        )
    if len(pieces[index]) != ACTIVE_SCREEN_ID_FRAGMENT_SIZE:
        raise SerializeBridgeError(
            f"'activeScreenId' fragment is {len(pieces[index])} B, expected "
            f"{ACTIVE_SCREEN_ID_FRAGMENT_SIZE}; refusing to rewrite"
        )
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    new_pieces = list(pieces)
    new_pieces[index] = encode_property_stream([replacement], qt_major=qt_major)
    if len(new_pieces[index]) != len(pieces[index]):
        raise SerializeBridgeError("activeScreenId re-encode changed the property size")
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise AssertionError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def _build_bridge_screen(
    widgets: list[WidgetSpec],
    canvas: tuple[float, float],
    *,
    screen_name: str = "bridge",
    screen_kind: str = "normal",
    screen_id: int | None = None,
) -> ScreenSpec:
    """Build the synthetic screen widget rows are compiled against.

    ``screen_name``/``screen_kind``/``screen_id`` only describe the hosting
    screen to the compiler (``close_popup: self`` resolves through
    ``self_screen``); widget-only paste ignores them.
    """

    from itpeasy import DSL_SCHEMA_VERSION

    return ScreenSpec(
        widgets=widgets,
        dsl_version=DSL_SCHEMA_VERSION,
        project_name="",
        screen_name=screen_name,
        screen_kind=screen_kind,
        screen_id=screen_id,
        canvas=CanvasSpec(width=float(canvas[0]), height=float(canvas[1])),
    )


def _validate_block_keys(props: list[WidgetProperty]) -> None:
    """Guard the class-boundary marker contract before returning row bytes.

    Every observed stream starts with a ``section`` class-boundary marker and
    carries at least one more ``section`` (animation segment).  The tail shape
    is class-specific — some captured classes end ``…, section(动画),
    section('GraphicsProxyWidget'), transform`` — so nothing past the head is
    enforced; everything is kept verbatim.
    """

    if not props:
        raise SerializeBridgeError("compiled widget block is empty")
    if props[0].key != "section":
        raise SerializeBridgeError(
            "compiled widget block does not start with the 'section' "
            "class-boundary marker"
        )
    section_count = sum(1 for prop in props if prop.key == "section")
    if section_count < 2:
        raise SerializeBridgeError(
            "compiled widget block carries fewer than two 'section' markers "
            f"({section_count})"
        )


def _qss_line(value: str, prop: str) -> str:
    return f"    {prop}: {value};"


_COALESCED_SELECTORS: dict[str, str] = {
    "text": "QLabel, QWidget",
    "number_field": "QSSLineEdit",
    "string_field": "QSSLineEdit",
    "datetime": "QSSLineEdit",
}


def _coalesce_padded_number_field(item: dict[str, Any]) -> dict[str, Any]:
    """Fold a padded/boxed widget's two-block lowering back into one DB row.

    The clipboard compiler lowers a padded ``number_field``/``string_field``/
    ``datetime`` or a rounded/bordered ``text`` into an outer ``RectItem`` frame
    plus an inset transparent widget (two blocks).  That is correct for clipboard
    pasting but not representable as a single ``Screen.Data`` row --
    :func:`widget_class_and_row_data` maps one DSL widget to one DB row.

    This bridge-local pre-pass (clipboard output is untouched) keeps the widget
    as a single DB row and expresses the same visual box through its native
    ``styleSheet``: background, border, radius, font, and horizontal insets.
    Widgets that would *not* produce an outer frame are returned unchanged.
    """
    wtype = item.get("type")
    if wtype not in _COALESCED_SELECTORS or item.get("qss"):
        return item
    try:
        widget = WidgetSpec.from_dict(dict(item))
    except (KeyError, TypeError, ValueError):
        # Let the normal bridge path surface the original validation error.
        return item
    pad_l = widget.padding_left if widget.padding_left is not None else (widget.padding_x or 0)
    pad_r = widget.padding_right if widget.padding_right is not None else (widget.padding_x or 0)
    needs_padding = pad_l > 0 or pad_r > 0

    palette = get_theme(BRIDGE_THEME)
    vdef = _variant_defaults(widget, palette)
    bg_hex = widget.bg_color if widget.bg_color is not None else vdef.get("bg_color")
    bd_hex = widget.border_color if widget.border_color is not None else vdef.get("border_color")
    bd_raw = widget.border_width if widget.border_width is not None else vdef.get("border_width")
    bd_w = max(0, int(round(bd_raw))) if bd_raw is not None else 0
    radius_raw = (
        widget.border_radius if widget.border_radius is not None else vdef.get("border_radius")
    )
    radius = max(0, int(round(radius_raw))) if radius_raw is not None else 0
    fg_hex = widget.color if widget.color is not None else vdef.get("color")
    fsize_raw = widget.font_size if widget.font_size is not None else vdef.get("font_size")
    fbold = widget.bold if widget.bold is not None else bool(vdef.get("bold", False))
    has_bg = isinstance(bg_hex, str) and bg_hex.startswith("#")
    has_border = bd_w > 0 and isinstance(bd_hex, str) and bd_hex.startswith("#")
    has_outer_frame = has_bg or has_border
    needs_text_box_lowering = wtype == "text" and has_outer_frame and (has_border or radius > 0)
    if not needs_padding and not needs_text_box_lowering:
        return item
    if not has_outer_frame:
        # No outer frame -> the compiler already returns a single block.
        return item

    # Mirror `_expand_padded_widget` insets; QSS padding sits inside the border.
    min_inset = bd_w if has_outer_frame else 0
    inset_l = max(min_inset, pad_l - _NATIVE_TEXT_INSET_X) if pad_l > 0 else min_inset
    inset_r = max(min_inset, pad_r - _NATIVE_TEXT_INSET_X) if pad_r > 0 else min_inset
    extra_inner = _FIELD_INNER_PADDING_X if wtype != "text" else 0
    pad_css_l = max(0, inset_l + extra_inner - bd_w)
    pad_css_r = max(0, inset_r + extra_inner - bd_w)

    rules: list[str] = []
    if isinstance(fg_hex, str) and fg_hex:
        rules.append(_qss_line(fg_hex, "color"))
    if has_bg:
        rules.append(_qss_line(str(bg_hex), "background-color"))
    elif bg_hex == "transparent":
        rules.append(_qss_line("transparent", "background-color"))
    if has_border:
        style = _QSS_BORDER_STYLES.get((widget.border_style or "solid").lower(), "solid")
        if style == "none":
            rules.append(_qss_line("none", "border"))
        else:
            rules.append(_qss_line(f"{bd_w}px {style} {bd_hex}", "border"))
    else:
        rules.append(_qss_line("none", "border"))
    if radius > 0:
        rules.append(_qss_line(f"{radius}px", "border-radius"))
    if fsize_raw is not None:
        rules.append(_qss_line(f"{int(fsize_raw)}px", "font-size"))
    if fbold:
        rules.append(_qss_line("bold", "font-weight"))
    if pad_css_l > 0 or wtype != "text":
        rules.append(_qss_line(f"{pad_css_l}px", "padding-left"))
    if pad_css_r > 0 or wtype != "text":
        rules.append(_qss_line(f"{pad_css_r}px", "padding-right"))
    selector = _COALESCED_SELECTORS[wtype]
    qss = f"{selector} {{\n" + "\n".join(rules) + "\n}"

    merged = dict(item)
    merged["qss"] = qss
    merged["padding_x"] = None
    merged["padding_left"] = None
    merged["padding_right"] = None
    return merged


def widget_class_and_row_data(
    widget_dicts: list[dict[str, Any]],
    *,
    canvas: tuple[float, float] = DEFAULT_BRIDGE_CANVAS,
    qt_major: int = 4,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    screen_name: str = "bridge",
    screen_kind: str = "normal",
    screen_id: int | None = None,
    target_version: str | None = None,
    expand_styled_text: bool = False,
) -> list[tuple[str, bytes]]:
    """Compile DSL widget dicts in one pass and return ``(class_name, data)`` per widget.

    Each dict follows the ``WidgetSpec.to_dict()`` shape.  Widgets are compiled
    together (one ``compile_screen`` call, so the profile/catalog loads once)
    and each widget block is converted to DB row shape: envelope keys stripped,
    ``zValue`` placeholder inserted after ``transform``, everything else kept
    in the compiler's key order.  Every row is verified to round-trip through
    :func:`parse_property_stream` before it is returned.

    ``screen_targets``/``popup_targets`` are forwarded verbatim to
    :func:`~itpeasy.dsl.compiler.compile_screen`, so a navigation/popup action
    that names its target (no ``screen_id``) resolves to the id supplied by the
    caller.  ``screen_name``/``screen_kind``/``screen_id`` describe the hosting
    screen; the pre-Phase-25 defaults keep the old bridge screen (``"bridge"``,
    kind ``normal``, no id) and therefore the old byte output.
    """

    if not widget_dicts:
        return []
    try:
        # Bridge-local pre-pass: padded IO/datetime widgets lower to QSSLineEdit
        # (which natively honors QSS border/radius/padding) to keep 1 row.
        # In contrast, Qt4 TextField (QGraphicsItem) ignores QSS border and
        # border-radius, so when ``expand_styled_text=True`` we let the compiler
        # emit the two-block RectItem frame + transparent TextField pair.
        prepared = [
            dict(item)
            if (expand_styled_text and item.get("type") == "text")
            else _coalesce_padded_number_field(dict(item))
            for item in widget_dicts
        ]
        widgets = [WidgetSpec.from_dict(dict(item)) for item in prepared]
    except (KeyError, TypeError, ValueError) as exc:
        raise SerializeBridgeError(f"invalid DSL widget dict: {exc}") from exc

    screen = _build_bridge_screen(
        widgets,
        canvas,
        screen_name=screen_name,
        screen_kind=screen_kind,
        screen_id=screen_id,
    )
    try:
        compiled = compile_screen(
            screen,
            paste_scope="widgets",
            target_version=target_version or "V1R7C03SPC2",
            screen_targets=screen_targets,
            popup_targets=popup_targets,
        )
    except Exception as exc:  # compile raises on validation/resolution errors
        raise SerializeBridgeError(f"compile_screen failed: {exc}") from exc
    if not compiled.validation.valid:
        details = "; ".join(
            f"{issue.code}: {issue.message}" for issue in compiled.validation.errors
        )
        raise SerializeBridgeError(f"DSL validation failed: {details}")
    if not expand_styled_text and len(compiled.widgets) != len(widgets):
        raise SerializeBridgeError(
            f"compiler produced {len(compiled.widgets)} blocks for "
            f"{len(widgets)} widgets"
        )
    if expand_styled_text and len(compiled.widgets) < len(widgets):
        raise SerializeBridgeError(
            f"compiler produced {len(compiled.widgets)} blocks for "
            f"{len(widgets)} widgets"
        )

    results: list[tuple[str, bytes]] = []
    for block in compiled.widgets:
        class_name = block.class_name
        block_name = next(
            (prop.value for prop in block.props if prop.key == "objectName"),
            class_name,
        )
        row_props = [
            prop for prop in block.props if prop.key not in CLIPBOARD_ENVELOPE_KEYS
        ]
        _validate_block_keys(row_props)
        transform_index = next(
            (i for i, prop in enumerate(row_props) if prop.key == "transform"), None
        )
        insert_at = transform_index + 1 if transform_index is not None else 1
        row_props.insert(
            insert_at,
            WidgetProperty(
                key="zValue", qtype=QT_TYPE_DOUBLE, is_null=0, value=ZVALUE_PLACEHOLDER
            ),
        )
        try:
            blob = encode_property_stream(row_props, qt_major=qt_major)
        except (TypeError, ValueError, OverflowError) as exc:
            raise SerializeBridgeError(
                f"widget {block_name!r} ({class_name}) cannot be encoded: {exc}"
            ) from exc
        parsed = parse_property_stream(blob, qt_major=qt_major)
        if [prop.key for prop in parsed] != [prop.key for prop in row_props]:
            raise SerializeBridgeError(
                f"widget {block_name!r} ({class_name}) row does not round-trip"
            )
        results.append((class_name, blob))
    return results


def widget_row_data(
    spec_dict: dict[str, Any],
    *,
    canvas: tuple[float, float] = DEFAULT_BRIDGE_CANVAS,
    qt_major: int = 4,
) -> bytes:
    """Convert one DSL widget dict into its ``Screen.Data`` row bytes.

    Thin single-widget wrapper over :func:`widget_class_and_row_data`; the
    row's ``zValue`` is a placeholder — ``HmiprojProject.add_widget_data``
    rewrites it to the real ``Screen.Id`` after allocation (vendor rows carry
    ``zValue == Screen.Id``).
    """

    return widget_class_and_row_data(
        [spec_dict], canvas=canvas, qt_major=qt_major
    )[0][1]


def widget_class_name(spec_dict: dict[str, Any]) -> str:
    """Return the native ``ClassName`` a DSL widget dict compiles to."""

    return widget_class_and_row_data([spec_dict])[0][0]


def row_class_name(data: bytes, *, qt_major: int = 4) -> str | None:
    """Best-effort native class name from a DB row (no ``className`` inside).

    The DB stream has no ``className`` property; the ``Screen.ClassName``
    column is authoritative.  This helper only inspects the first ``section``
    marker and is meant for diagnostics, not for insertion paths.
    """

    try:
        props = parse_property_stream(data, qt_major=qt_major)
    except Exception:
        return None
    if not props or props[0].key != "section":
        return None
    return str(props[0].value)
