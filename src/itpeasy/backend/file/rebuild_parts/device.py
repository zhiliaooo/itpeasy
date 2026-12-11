"""Project-level device model / orientation write-back (P31-G split).

Kept separate from ``properties.py`` so the per-model ``DeviceType`` policy
does not push that module past its size budget.  The legacy resolution fallback
stays in ``_apply_project_canvas``; this module only runs when the spec requests
an explicit ``device_type``, ``device_model``, or ``is_rotate``.
"""

from __future__ import annotations

import binascii
from pathlib import Path
from typing import Any

from itpeasy.qt.datastream import parse_property_stream

from ..codec import NativeSqliteCodec
from ..project import (
    QT_TYPE_BOOL,
    QT_TYPE_INT,
    QT_TYPE_QSTRING,
    HmiprojProject,
    HmiprojProjectError,
    HmiprojWriteBatch,
)
from .constants import (
    METADATA_SCREEN_LIST_ID,
    PROJECT_DEVICE_TYPE_KEY,
    PROJECT_IS_ROTATE_KEY,
    PROJECT_NAME_KEY,
    PROJECT_SCREEN_SIZE_KEY,
)
from .properties import _apply_project_canvas


def apply_project_metadata(
    writer: HmiprojProject | HmiprojWriteBatch,
    spec: dict[str, Any],
    *,
    codec: NativeSqliteCodec,
    out_project: Path,
    qt_major: int,
    warnings: list[str],
) -> dict[str, Any]:
    """Apply the project canvas and the explicit device selection in one call."""

    return {
        PROJECT_SCREEN_SIZE_KEY: _apply_project_canvas(
            writer,
            spec,
            codec=codec,
            out_project=out_project,
            qt_major=qt_major,
            warnings=warnings,
        ),
        PROJECT_NAME_KEY: _apply_project_name(
            writer,
            spec,
            codec=codec,
            out_project=out_project,
            qt_major=qt_major,
            warnings=warnings,
        ),
        "device": _apply_project_device(
            writer,
            spec,
            codec=codec,
            out_project=out_project,
            qt_major=qt_major,
            warnings=warnings,
        ),
    }


def _apply_project_name(
    writer: HmiprojProject | HmiprojWriteBatch,
    spec: dict[str, Any],
    *,
    codec: NativeSqliteCodec,
    out_project: Path,
    qt_major: int,
    warnings: list[str],
) -> dict[str, Any]:
    """Write ``ScreenList.Id=-1`` ``Name`` from ``ProjectSpec.project_name``.

    The output file name is chosen by the caller; this keeps the internal
    project name in sync instead of retaining the donor sample's name.
    """

    report: dict[str, Any] = {
        "written": 0,
        "failed": 0,
        "skipped": 0,
        "target": None,
        "skip_reasons": [],
    }
    name = str(spec.get("project_name") or "").strip()
    if not name:
        report["skipped"] += 1
        report["skip_reasons"].append("project_name is empty")
        return report
    report["target"] = name
    rows = codec.query(
        out_project,
        'SELECT Data IS NULL, hex(Data) FROM "ScreenList" WHERE Id = -1',
    )
    if not rows or rows[0][0] in ("1", 1):
        report["failed"] += 1
        warnings.append(
            "project metadata row ScreenList.Id=-1 is missing or empty; "
            "project name was not written"
        )
        return report
    try:
        properties = parse_property_stream(
            binascii.unhexlify(rows[0][1] or ""), qt_major=qt_major
        )
    except Exception as exc:  # noqa: BLE001 - unparsable metadata is reported
        report["failed"] += 1
        warnings.append(f"project metadata row cannot be parsed; project name not written: {exc}")
        return report

    existing = next((prop for prop in properties if prop.key == PROJECT_NAME_KEY), None)
    if existing is None:
        report["failed"] += 1
        warnings.append(
            "project metadata row has no Name property; project name was not written"
        )
    elif existing.qtype != QT_TYPE_QSTRING:
        report["failed"] += 1
        warnings.append(
            f"Name has qtype {existing.qtype}, expected {QT_TYPE_QSTRING}; project name not written"
        )
    elif existing.value == name:
        report["skipped"] += 1
        report["skip_reasons"].append("Name already matches the target")
    else:
        try:
            writer.set_screen_property(
                METADATA_SCREEN_LIST_ID,
                PROJECT_NAME_KEY,
                name,
                qtype=QT_TYPE_QSTRING,
            )
            report["written"] += 1
        except HmiprojProjectError as exc:
            report["failed"] += 1
            warnings.append(f"project name not written: {exc}")
    return report


def _apply_project_device(
    writer: HmiprojProject | HmiprojWriteBatch,
    spec: dict[str, Any],
    *,
    codec: NativeSqliteCodec,
    out_project: Path,
    qt_major: int,
    warnings: list[str],
) -> dict[str, Any]:
    """Write the spec's model selection into the project metadata row.

    Selection precedence:

    1. explicit ``device_type`` (authoritative, per-model integer);
    2. ``device_model`` without a type: preserve the base/template DeviceType.

    When neither is requested this pass is a no-op; the legacy resolution
    fallback stays in ``_apply_project_canvas`` so existing rebuilds keep their
    byte-level behaviour.

    The metadata row is read-only until this pass.  Missing properties are
    never appended by guess; they produce warnings instead.
    """

    report: dict[str, Any] = {
        "device_model": str(spec.get("device_model") or "").strip() or None,
        "device_type": {
            "written": 0,
            "failed": 0,
            "skipped": 0,
            "target": None,
            "source": None,
            "skip_reasons": [],
        },
        "is_rotate": {
            "written": 0,
            "failed": 0,
            "skipped": 0,
            "target": None,
            "skip_reasons": [],
        },
    }
    raw_device_type = spec.get("device_type")
    device_model = str(spec.get("device_model") or "").strip()
    raw_is_rotate = spec.get("is_rotate")
    if raw_device_type is None and not device_model and raw_is_rotate is None:
        report["device_type"]["skipped"] += 1
        report["device_type"]["skip_reasons"].append(
            "no explicit device_type/device_model requested"
        )
        report["is_rotate"]["skipped"] += 1
        report["is_rotate"]["skip_reasons"].append("no explicit is_rotate requested")
        return report

    rows = codec.query(
        out_project,
        'SELECT Data IS NULL, hex(Data) FROM "ScreenList" WHERE Id = -1',
    )
    if not rows or rows[0][0] in ("1", 1):
        warnings.append(
            "project metadata row ScreenList.Id=-1 is missing or empty; "
            "DeviceType/IsRotate were not written"
        )
        report["device_type"]["failed"] += 1
        report["is_rotate"]["failed"] += 1
        return report
    try:
        properties = parse_property_stream(
            binascii.unhexlify(rows[0][1] or ""), qt_major=qt_major
        )
    except Exception as exc:  # noqa: BLE001 - unparsable metadata is reported
        warnings.append(f"project metadata row cannot be parsed; device fields not written: {exc}")
        report["device_type"]["failed"] += 1
        report["is_rotate"]["failed"] += 1
        return report

    if raw_device_type is not None:
        try:
            target_device_type = int(raw_device_type)
        except (TypeError, ValueError):
            target_device_type = None
        if target_device_type is None or target_device_type < 0:
            report["device_type"]["failed"] += 1
            warnings.append(f"spec device_type {raw_device_type!r} is not a non-negative integer")
        else:
            report["device_type"]["target"] = target_device_type
            report["device_type"]["source"] = "explicit"
    elif device_model:
        # A registered template already carries the exact model enum; do not
        # replace it with a resolution default (that is what caused AP70X to
        # become IT7150E before the template feature existed).
        report["device_type"]["source"] = "device_model_preserved"
        report["device_type"]["skipped"] += 1
        report["device_type"]["skip_reasons"].append(
            "device_model was supplied without device_type; base/template DeviceType is preserved"
        )
        target_device_type = None

    if target_device_type is not None:
        existing_dev = next(
            (prop for prop in properties if prop.key == PROJECT_DEVICE_TYPE_KEY), None
        )
        if existing_dev is None:
            report["device_type"]["failed"] += 1
            warnings.append(
                "project metadata row has no DeviceType property; device model was not written"
            )
        elif existing_dev.qtype != QT_TYPE_INT:
            report["device_type"]["failed"] += 1
            warnings.append(
                f"DeviceType has qtype {existing_dev.qtype}, expected {QT_TYPE_INT}; "
                "no property is appended or retyped by guess"
            )
        elif existing_dev.value == target_device_type:
            report["device_type"]["skipped"] += 1
            report["device_type"]["skip_reasons"].append("DeviceType already matches the target")
        else:
            try:
                writer.set_screen_property(
                    METADATA_SCREEN_LIST_ID,
                    PROJECT_DEVICE_TYPE_KEY,
                    target_device_type,
                    qtype=QT_TYPE_INT,
                )
                report["device_type"]["written"] += 1
            except HmiprojProjectError as exc:
                report["device_type"]["failed"] += 1
                warnings.append(f"project DeviceType not written: {exc}")

    if raw_is_rotate is not None:
        if not isinstance(raw_is_rotate, bool):
            report["is_rotate"]["failed"] += 1
            warnings.append(f"spec is_rotate {raw_is_rotate!r} is not a boolean")
        else:
            existing_rotate = next(
                (prop for prop in properties if prop.key == PROJECT_IS_ROTATE_KEY), None
            )
            report["is_rotate"]["target"] = raw_is_rotate
            if existing_rotate is None:
                report["is_rotate"]["failed"] += 1
                warnings.append(
                    "project metadata row has no IsRotate property; orientation was not written"
                )
            elif existing_rotate.qtype not in (QT_TYPE_BOOL, QT_TYPE_INT):
                report["is_rotate"]["failed"] += 1
                warnings.append(
                    f"IsRotate has qtype {existing_rotate.qtype}; orientation was not written"
                )
            elif bool(existing_rotate.value) == raw_is_rotate:
                report["is_rotate"]["skipped"] += 1
                report["is_rotate"]["skip_reasons"].append("IsRotate already matches the target")
            else:
                value = raw_is_rotate if existing_rotate.qtype == QT_TYPE_BOOL else int(raw_is_rotate)
                try:
                    writer.set_screen_property(
                        METADATA_SCREEN_LIST_ID,
                        PROJECT_IS_ROTATE_KEY,
                        value,
                        qtype=existing_rotate.qtype,
                    )
                    report["is_rotate"]["written"] += 1
                except HmiprojProjectError as exc:
                    report["is_rotate"]["failed"] += 1
                    warnings.append(f"project IsRotate not written: {exc}")
    return report