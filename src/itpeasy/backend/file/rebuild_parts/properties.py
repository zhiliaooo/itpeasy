"""Screen-level property write-back stages (P31-G)."""

from __future__ import annotations

import binascii
import math
import struct
from pathlib import Path
from typing import Any

from itpeasy.qt.datastream import (
    QBrushValue,
    QColorValue,
    WidgetProperty,
    parse_property_stream,
)

from ..codec import NativeSqliteCodec
from ..device_catalog import RESOLUTION_DEVICE_TYPE_DEFAULTS
from ..models import ScreenKind
from ..project import (
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_INT,
    QT_TYPE_QBRUSH,
    QT_TYPE_QBYTEARRAY,
    QT_TYPE_QSTRING,
    QT_TYPE_QSIZE,
    HmiprojProject,
    HmiprojProjectError,
    HmiprojWriteBatch,
)

from .constants import (
    METADATA_SCREEN_LIST_ID,
    MODAL_SCREEN_KINDS,
    PRESERVED_SCREEN_KINDS,
    PROJECT_DEVICE_TYPE_KEY,
    PROJECT_SCREEN_SIZE_KEY,
    SCREEN_ANIMATION_KEY,
    SCREEN_BACKGROUND_KEY,
    SCREEN_I18N_FONTS_KEY,
    SCREEN_IS_MODAL_KEY,
    SCREEN_POPUP_TITLE_KEY,
    SCREEN_SHOW_TEMPLATE_KEY,
    SCREEN_TITLE_I18N_KEY,
    SCREEN_TITLE_KEY,
    SCREEN_Z_MAX_KEY,
    SCREEN_Z_MIN_KEY,
    TITLE_ENABLED_SCREEN_KINDS,
    TITLE_SCREEN_KINDS,
)
from .io import _screen_entries
from .widgets import screen_background_brush


def _read_widget_props(
    codec: NativeSqliteCodec,
    source_project: Path,
    row_id: int,
    qt_major: int,
) -> list[WidgetProperty] | None:
    """Read one source ``Screen`` row's property stream, or ``None``."""

    rows = codec.query(
        source_project,
        'SELECT Data IS NULL, hex(Data) FROM "Screen" '
        f"WHERE Id = {int(row_id)}",
    )
    if not rows or rows[0][0] in ("1", 1):
        return None
    blob = binascii.unhexlify(rows[0][1] or "")
    if not blob:
        return None
    try:
        return parse_property_stream(blob, qt_major=qt_major)
    except Exception:
        return None


def _read_screen_props(
    codec: NativeSqliteCodec,
    source_project: Path,
    screen_list_id: int,
    qt_major: int,
) -> list[WidgetProperty] | None:
    """Read one source ``ScreenList`` row's property stream, or ``None``."""

    rows = codec.query(
        source_project,
        'SELECT Data IS NULL, hex(Data) FROM "ScreenList" '
        f"WHERE Id = {int(screen_list_id)}",
    )
    if not rows or rows[0][0] in ("1", 1):
        return None
    blob = binascii.unhexlify(rows[0][1] or "")
    if not blob:
        return None
    try:
        return parse_property_stream(blob, qt_major=qt_major)
    except Exception:
        return None


def _record_screen_property_skip(section: dict[str, Any], reason: str) -> None:
    """Count one skipped screen-level property and aggregate its reason."""

    section["skipped"] += 1
    reasons = section["skip_reasons"]
    reasons[reason] = reasons.get(reason, 0) + 1


def _screen_property_section() -> dict[str, Any]:
    """Fresh counters for one optional screen-level property."""

    return {"written": 0, "failed": 0, "skipped": 0, "skip_reasons": {}}


def _write_optional_screen_property(
    writer: HmiprojProject | HmiprojWriteBatch,
    section: dict[str, Any],
    key: str,
    screen_list_id: int,
    value: Any,
    *,
    qtype: int,
    name: str,
    warnings: list[str],
) -> None:
    """Append/replace one optional property; failures warn instead of aborting."""

    try:
        writer.set_screen_property(
            screen_list_id, key, value, append_missing=True, qtype=qtype
        )
    except (HmiprojProjectError, ValueError, struct.error) as exc:
        section["failed"] += 1
        warnings.append(
            f"screen {name!r}: {key} {value!r} was not written: {exc}"
        )
    else:
        section["written"] += 1


def _apply_screen_level_properties(
    writer: HmiprojProject | HmiprojWriteBatch,
    spec: dict[str, Any],
    screen_id_map: dict[int, int],
    *,
    new_screen_id_by_entry: dict[tuple[str, int], int] | None = None,
    codec: NativeSqliteCodec,
    source_project: Path | None,
    qt_major: int,
    warnings: list[str],
) -> dict[str, Any]:
    """Write ``bg_color``/``title_enabled``/``show_template``/popup ``title``.

    Runs after all screens are created so writing one screen's Data cannot
    leak into a later same-kind ``create_screen`` copy.  ``bg_color`` is legal
    on every kind (the clipboard builder writes ``backgroundBrush`` for
    normal/template/popup); ``title_enabled`` and ``title`` are popup-only, so
    other kinds are skipped and accounted for in the returned report instead
    of guessed.  ``show_template`` is written only as an explicit ``False``:
    the minimal normal stream already carries ``showTemplate=True`` and a
    missing property also displays templates (P18), so True/None must not
    touch the bytes.

    Phase 24 adds the remaining properties with a proven screen-level carrier:
    ``zMaxValue``/``zMinValue`` (doubles, every kind), popup ``isModal``
    (bool), ``ScreenAnimation`` (int) and the raw ``i18nFonts``
    byte array.  A missing/None spec value writes nothing, so specs exported
    before Phase 24 keep their pre-Phase-24 bytes.
    """

    report: dict[str, Any] = {
        SCREEN_BACKGROUND_KEY: {"written": 0, "failed": 0},
        SCREEN_TITLE_KEY: {"written": 0, "skipped": 0, "skip_reasons": {}},
        SCREEN_SHOW_TEMPLATE_KEY: {
            "written": 0,
            "failed": 0,
            "skipped": 0,
            "skip_reasons": {},
        },
        SCREEN_POPUP_TITLE_KEY: {
            "written": 0,
            "failed": 0,
            "skipped": 0,
            "skip_reasons": {},
        },
        SCREEN_TITLE_I18N_KEY: {
            "written": 0,
            "failed": 0,
            "skipped": 0,
            "skip_reasons": {},
        },
        SCREEN_Z_MAX_KEY: _screen_property_section(),
        SCREEN_Z_MIN_KEY: _screen_property_section(),
        SCREEN_IS_MODAL_KEY: _screen_property_section(),
        SCREEN_ANIMATION_KEY: _screen_property_section(),
        SCREEN_I18N_FONTS_KEY: _screen_property_section(),
    }
    for entry in _screen_entries(spec):
        old_id: int | None
        try:
            old_id = int(entry.get("screen_id"))
        except (TypeError, ValueError):
            old_id = None
        new_id = screen_id_map.get(old_id) if old_id is not None else None
        if new_id is None and new_screen_id_by_entry is not None:
            new_id = new_screen_id_by_entry.get(
                (entry["_collection"], entry["_collection_index"])
            )
        if new_id is None:
            continue
        kind = str(entry.get("screen_kind") or ScreenKind.NORMAL).strip().lower()
        if source_project is not None and kind in PRESERVED_SCREEN_KINDS:
            # Exact source bytes are the compatibility guarantee here.
            continue
        name = entry.get("screen_name") or ""

        bg_color = entry.get("bg_color")
        if isinstance(bg_color, str) and bg_color.strip():
            source_brush: QBrushValue | None = None
            if source_project is not None and old_id is not None:
                source_props = _read_screen_props(
                    codec, source_project, old_id, qt_major
                )
                if source_props:
                    source_brush = next(
                        (
                            prop.value
                            for prop in source_props
                            if prop.key == SCREEN_BACKGROUND_KEY
                            and isinstance(prop.value, QBrushValue)
                        ),
                        None,
                    )
            try:
                if kind == str(ScreenKind.SCREEN_IN_SCREEN):
                    # Vendor sis sample carries a bare QColor (qtype 67), not QBrush.
                    value = QColorValue.from_hex(bg_color)
                    qtype = 67
                else:
                    value = screen_background_brush(bg_color, template=source_brush)
                    qtype = QT_TYPE_QBRUSH
                writer.set_screen_property(
                    new_id,
                    SCREEN_BACKGROUND_KEY,
                    value,
                    append_missing=True,
                    qtype=qtype,
                )
            except (HmiprojProjectError, ValueError) as exc:
                report[SCREEN_BACKGROUND_KEY]["failed"] += 1
                warnings.append(
                    f"screen {name!r}: bg_color {bg_color!r} was not written as "
                    f"{SCREEN_BACKGROUND_KEY}: {exc}"
                )
            else:
                report[SCREEN_BACKGROUND_KEY]["written"] += 1

        title_enabled = entry.get("title_enabled")
        if isinstance(title_enabled, bool):
            if kind in TITLE_ENABLED_SCREEN_KINDS:
                try:
                    writer.set_screen_property(
                        new_id,
                        SCREEN_TITLE_KEY,
                        title_enabled,
                        append_missing=True,
                        qtype=QT_TYPE_BOOL,
                    )
                except (HmiprojProjectError, ValueError) as exc:
                    warnings.append(
                        f"screen {name!r}: title_enabled {title_enabled!r} was not "
                        f"written as {SCREEN_TITLE_KEY}: {exc}"
                    )
                else:
                    report[SCREEN_TITLE_KEY]["written"] += 1
            else:
                report[SCREEN_TITLE_KEY]["skipped"] += 1
                reason = (
                    f"{SCREEN_TITLE_KEY} is carried only by popup screen data; "
                    f"skipped on {kind} screens"
                )
                reasons = report[SCREEN_TITLE_KEY]["skip_reasons"]
                reasons[reason] = reasons.get(reason, 0) + 1

        show_template = entry.get("show_template")
        if show_template is False:
            try:
                writer.set_screen_property(
                    new_id,
                    SCREEN_SHOW_TEMPLATE_KEY,
                    False,
                    append_missing=True,
                    qtype=QT_TYPE_BOOL,
                )
            except (HmiprojProjectError, ValueError) as exc:
                report[SCREEN_SHOW_TEMPLATE_KEY]["failed"] += 1
                warnings.append(
                    f"screen {name!r}: show_template False was not written as "
                    f"{SCREEN_SHOW_TEMPLATE_KEY}: {exc}"
                )
            else:
                report[SCREEN_SHOW_TEMPLATE_KEY]["written"] += 1
        elif isinstance(show_template, bool):
            _record_screen_property_skip(
                report[SCREEN_SHOW_TEMPLATE_KEY],
                "show_template is True; the minimal stream's showTemplate=True "
                "is kept (ITP already displays templates)",
            )
        elif show_template is not None:
            _record_screen_property_skip(
                report[SCREEN_SHOW_TEMPLATE_KEY],
                "show_template is not a bool; only an explicit False is written",
            )

        title = entry.get("title")
        if isinstance(title, str):
            if kind not in TITLE_SCREEN_KINDS:
                _record_screen_property_skip(
                    report[SCREEN_POPUP_TITLE_KEY],
                    f"{SCREEN_POPUP_TITLE_KEY} is carried only by popup screen "
                    f"data; skipped on {kind} screens",
                )
            elif title == name:
                _record_screen_property_skip(
                    report[SCREEN_POPUP_TITLE_KEY],
                    "title equals the screen name; the minimal popup title is "
                    "already correct",
                )
            else:
                try:
                    writer.set_screen_property(
                        new_id,
                        SCREEN_POPUP_TITLE_KEY,
                        title,
                        append_missing=True,
                        qtype=QT_TYPE_QSTRING,
                    )
                except (HmiprojProjectError, ValueError) as exc:
                    report[SCREEN_POPUP_TITLE_KEY]["failed"] += 1
                    warnings.append(
                        f"screen {name!r}: title {title!r} was not written as "
                        f"{SCREEN_POPUP_TITLE_KEY}: {exc}"
                    )
                else:
                    report[SCREEN_POPUP_TITLE_KEY]["written"] += 1
                    # The editor resolves the popup title through the i18n
                    # table; without this companion row the title field stays
                    # empty even though ScreenList.Data carries the text.
                    if not writer.has_i18n_table():
                        _record_screen_property_skip(
                            report[SCREEN_TITLE_I18N_KEY],
                            "project has no i18n table; title text written to "
                            "ScreenList.Data only",
                        )
                    else:
                        try:
                            writer.set_screen_titlei18n(new_id, title)
                        except (HmiprojProjectError, ValueError) as exc:
                            report[SCREEN_TITLE_I18N_KEY]["failed"] += 1
                            warnings.append(
                                f"screen {name!r}: title i18n row for "
                                f"ScreenList.Id={new_id} was not written: {exc}"
                            )
                        else:
                            report[SCREEN_TITLE_I18N_KEY]["written"] += 1
        elif title is not None:
            _record_screen_property_skip(
                report[SCREEN_POPUP_TITLE_KEY],
                "title is not a string; the value is ignored",
            )

        # -- Phase 24: remaining screen-level properties --------------------
        for field, key in (
            ("z_max_value", SCREEN_Z_MAX_KEY),
            ("z_min_value", SCREEN_Z_MIN_KEY),
        ):
            raw = entry.get(field)
            if raw is None:
                continue
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                _record_screen_property_skip(
                    report[key],
                    f"{field} is not a number; the value is ignored",
                )
                continue
            try:
                value = float(raw)
            except (OverflowError, ValueError):
                _record_screen_property_skip(
                    report[key],
                    f"{field} does not fit a double; the value is ignored",
                )
                continue
            if not math.isfinite(value):
                _record_screen_property_skip(
                    report[key],
                    f"{field} is not finite; the value is ignored",
                )
                continue
            _write_optional_screen_property(
                writer,
                report[key],
                key,
                new_id,
                value,
                qtype=QT_TYPE_DOUBLE,
                name=name,
                warnings=warnings,
            )

        is_modal = entry.get("is_modal")
        if isinstance(is_modal, bool):
            if kind in MODAL_SCREEN_KINDS:
                _write_optional_screen_property(
                    writer,
                    report[SCREEN_IS_MODAL_KEY],
                    SCREEN_IS_MODAL_KEY,
                    new_id,
                    is_modal,
                    qtype=QT_TYPE_BOOL,
                    name=name,
                    warnings=warnings,
                )
            else:
                _record_screen_property_skip(
                    report[SCREEN_IS_MODAL_KEY],
                    f"{SCREEN_IS_MODAL_KEY} is carried only by popup screen "
                    f"data; skipped on {kind} screens",
                )
        elif is_modal is not None:
            _record_screen_property_skip(
                report[SCREEN_IS_MODAL_KEY],
                "is_modal is not a bool; the value is ignored",
            )

        screen_animation = entry.get("screen_animation")
        if isinstance(screen_animation, int) and not isinstance(
            screen_animation, bool
        ):
            if not -(2**31) <= screen_animation <= 2**31 - 1:
                _record_screen_property_skip(
                    report[SCREEN_ANIMATION_KEY],
                    "screen_animation is outside the Qt int32 range; the value "
                    "is ignored",
                )
            else:
                _write_optional_screen_property(
                    writer,
                    report[SCREEN_ANIMATION_KEY],
                    SCREEN_ANIMATION_KEY,
                    new_id,
                    screen_animation,
                    qtype=QT_TYPE_INT,
                    name=name,
                    warnings=warnings,
                )
        elif screen_animation is not None:
            _record_screen_property_skip(
                report[SCREEN_ANIMATION_KEY],
                "screen_animation is not an int; the value is ignored",
            )

        i18n_fonts_hex = entry.get("i18n_fonts_hex")
        if isinstance(i18n_fonts_hex, str):
            try:
                i18n_fonts = bytes.fromhex(i18n_fonts_hex)
            except ValueError:
                _record_screen_property_skip(
                    report[SCREEN_I18N_FONTS_KEY],
                    "i18n_fonts_hex is not valid hex; the value is ignored",
                )
            else:
                _write_optional_screen_property(
                    writer,
                    report[SCREEN_I18N_FONTS_KEY],
                    SCREEN_I18N_FONTS_KEY,
                    new_id,
                    i18n_fonts,
                    qtype=QT_TYPE_QBYTEARRAY,
                    name=name,
                    warnings=warnings,
                )
        elif i18n_fonts_hex is not None:
            _record_screen_property_skip(
                report[SCREEN_I18N_FONTS_KEY],
                "i18n_fonts_hex is not a string; the value is ignored",
            )
    return report


def _apply_project_canvas(
    writer: HmiprojProject | HmiprojWriteBatch,
    spec: dict[str, Any],
    *,
    codec: NativeSqliteCodec,
    out_project: Path,
    qt_major: int,
    warnings: list[str],
) -> dict[str, Any]:
    """Write the spec project canvas into the ``ScreenList.Id=-1`` metadata row.

    ``--no-source`` rebuilds start from a base project whose metadata row the
    copy keeps; without this pass the rewritten screens would keep the base
    canvas even when the spec asks for another one.  Only the pre-existing
    ``ScreenSize`` QSize is rewritten (qtype 21, two ints).  A missing metadata
    row, a missing ``ScreenSize`` key, or a non-integral spec canvas warns and
    writes nothing — no row/property is ever appended by guess.
    """

    report = _screen_property_section()
    canvas = spec.get("canvas") or {}
    try:
        width = float(canvas.get("width"))
        height = float(canvas.get("height"))
    except (AttributeError, OverflowError, TypeError, ValueError):
        _record_screen_property_skip(
            report, "spec canvas is missing or not numeric; ScreenSize not written"
        )
        return report
    if width <= 0 or height <= 0:
        _record_screen_property_skip(
            report,
            "spec canvas has non-positive dimensions; ScreenSize not written",
        )
        return report
    if not (width.is_integer() and height.is_integer()):
        # QSize stores two ints; rounding here would silently move the canvas.
        _record_screen_property_skip(
            report,
            "spec canvas is not integral; QSize needs integer width/height",
        )
        return report
    if not (
        0 < int(width) <= 2**31 - 1 and 0 < int(height) <= 2**31 - 1
    ):
        _record_screen_property_skip(
            report,
            "spec canvas exceeds the QSize int32 range",
        )
        return report
    value = (int(width), int(height))

    rows = codec.query(
        out_project,
        'SELECT Data IS NULL, hex(Data) FROM "ScreenList" WHERE Id = -1',
    )
    if not rows:
        report["failed"] += 1
        warnings.append(
            "project metadata row ScreenList.Id=-1 does not exist; project "
            f"canvas {value!r} was not written as {PROJECT_SCREEN_SIZE_KEY}"
        )
        return report
    if rows[0][0] in ("1", 1):
        report["failed"] += 1
        warnings.append(
            "project metadata row ScreenList.Id=-1 has no Data blob; project "
            f"canvas {value!r} was not written as {PROJECT_SCREEN_SIZE_KEY}"
        )
        return report
    try:
        properties = parse_property_stream(
            binascii.unhexlify(rows[0][1] or ""), qt_major=qt_major
        )
    except Exception as exc:  # noqa: BLE001 - unparsable metadata is reported
        report["failed"] += 1
        warnings.append(
            "project metadata row cannot be parsed; project canvas "
            f"{value!r} was not written as {PROJECT_SCREEN_SIZE_KEY}: {exc}"
        )
        return report

    existing = next(
        (prop for prop in properties if prop.key == PROJECT_SCREEN_SIZE_KEY), None
    )
    if existing is None:
        report["failed"] += 1
        warnings.append(
            "project metadata row has no "
            f"{PROJECT_SCREEN_SIZE_KEY} property; project canvas {value!r} "
            "was not written (no property is appended by guess)"
        )
        return report
    if existing.qtype != QT_TYPE_QSIZE:
        report["failed"] += 1
        warnings.append(
            f"{PROJECT_SCREEN_SIZE_KEY} has qtype {existing.qtype}, expected "
            f"{QT_TYPE_QSIZE}; project canvas {value!r} was not written"
        )
        return report
    if (
        isinstance(existing.value, (tuple, list))
        and len(existing.value) == 2
        and all(isinstance(item, int) for item in existing.value)
    ):
        if (int(existing.value[0]), int(existing.value[1])) == value:
            _record_screen_property_skip(
                report,
                f"{PROJECT_SCREEN_SIZE_KEY} already matches the spec canvas",
            )
            return report

    _write_optional_screen_property(
        writer,
        report,
        PROJECT_SCREEN_SIZE_KEY,
        METADATA_SCREEN_LIST_ID,
        value,
        qtype=QT_TYPE_QSIZE,
        name="<project>",
        warnings=warnings,
    )
    # Legacy resolution fallback: only when the spec does not request an exact
    # model/type.  Explicit selection is handled by ``_apply_project_device``
    # so a registered template's DeviceType (e.g. AP70X=13) is never
    # overwritten by the 1024x768 default (IT7150E=10).
    if spec.get("device_type") is None and not str(spec.get("device_model") or "").strip():
        target_device = RESOLUTION_DEVICE_TYPE_DEFAULTS.get(value)
        if target_device is not None:
            existing_dev = next(
                (prop for prop in properties if prop.key == PROJECT_DEVICE_TYPE_KEY), None
            )
            if (
                existing_dev is not None
                and existing_dev.qtype == QT_TYPE_INT
                and existing_dev.value != target_device
            ):
                try:
                    writer.set_screen_property(
                        METADATA_SCREEN_LIST_ID,
                        PROJECT_DEVICE_TYPE_KEY,
                        target_device,
                        qtype=QT_TYPE_INT,
                    )
                except HmiprojProjectError as exc:
                    warnings.append(f"project DeviceType not synced to {target_device}: {exc}")
    return report
