"""Export an encrypted ``.hmiproj`` back into the canonical DSL (Phase 14).

Read-only bridge from the native SQLite project to ``ScreenSpec``/``ProjectSpec``:

* ``ScreenList`` rows become screens (normal/popup/template).  Tombstones
  (deletion rows hidden from the tree), system screens (``Id >= 40000``), and
  the DSL-unsupported kinds (``screen_in_screen``/``keyboard``) are skipped
  and collected into the report; nothing aborts mid-export.
* ``Screen`` widget rows become ``WidgetSpec`` entries through the profile
  catalog's ``native_class -> kind`` reverse map.  Geometry is recovered from
  the ``geometry``/``rect``/``line`` + ``pos`` envelope properties; every
  other observed property lands in ``extra`` as JSON-safe values.
* ``function`` rows with ``TableId == ScreenList.Id`` become DSL event actions
  (navigate/navigate_back/open_popup/close_popup/close_all_popups).  Rows with
  ``Sender == -1`` land on ``ScreenSpec.screen_events``; rows the five-entry
  projection cannot represent keep their raw slot/args/signal as ``native``
  actions.  Script calls (``Slot`` in ``ScriptList.Name``) and the verified
  ``SetValue``/``SetBitInTag``/``Random`` ``%1`` shapes are upgraded to
  semantic actions that still carry the exact raw text (Phase 27).  A
  ``BitButton``'s built-in screen switch (``writeTagMode=5`` +
  ``activeScreenId``) maps to the same navigate action.  Unrepresentable
  leftovers (dangling targets, orphan senders) are recorded, never dropped
  silently.

The exported dicts follow ``ProjectSpec.to_dict()``/``ScreenSpec.to_dict()``
shapes so they round-trip through ``ProjectSpec.from_dict`` and the DSL
validator without touching anything under ``dsl/``.

The implementation is split into sibling modules:
:mod:`~itpeasy.backend.file.export.reader`,
:mod:`~itpeasy.backend.file.export.projector`,
:mod:`~itpeasy.backend.file.export.mapping`,
:mod:`~itpeasy.backend.file.export.geometry`,
:mod:`~itpeasy.backend.file.export.variants` and
:mod:`~itpeasy.backend.file.export.models`, composed by
:class:`~itpeasy.backend.file.export.exporter.HmiprojExporter`.  This package
root keeps the historical module namespace unchanged.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION
from itpeasy.dsl.actions import (
    ActionParamsError,
    LogonArgs,
    PlaceholderDeltaFlagArgs,
    TagDeltaFlagArgs,
    TagRefArgs,
    WidgetRefArgs,
    get_action_codec_by_slot,
    is_empty_args,
    parse_bare_literal_args,
    parse_data_record_args,
    parse_logon_args,
    parse_placeholder_delta_flag_args,
    parse_publish_ref_args,
    parse_tag_delta_flag_args,
    parse_tag_literal_args,
    parse_tag_list_ref_args,
    parse_tag_ref_args,
    parse_widget_ref_args,
)
from itpeasy.dsl.models import (
    ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    DECREASE_VALUE_ACTION_TYPE,
    DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    INCREASE_VALUE_ACTION_TYPE,
    INVERT_BIT_IN_TAG_ACTION_TYPE,
    LOAD_DATA_RECORD_ACTION_TYPE,
    LOGOFF_ACTION_TYPE,
    LOGON_ACTION_TYPE,
    LOG_TAG_GROUP_ACTION_TYPE,
    OPEN_CONTROL_PANEL_ACTION_TYPE,
    PUBLISH_TAG_ACTION_TYPE,
    RANDOM_ACTION_TYPE,
    RECIPE_ACTION_ITEM_SHAPES,
    RESET_BIT_ACTION_TYPE,
    RUN_SCRIPT_ACTION_TYPE,
    SAVE_DATA_RECORD_ACTION_TYPE,
    SEMANTIC_ACTION_SLOTS,
    SET_BIT_ACTION_TYPE,
    SET_BIT_IN_TAG_ACTION_TYPE,
    SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
    SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
    SET_LANGUAGE_ACTION_TYPE,
    SET_RECIPE_TAGS_ACTION_TYPE,
    ActionSpec,
    CanvasSpec,
    EventSpec,
    ScreenSpec,
    WidgetSpec,
)
from itpeasy.qt.datastream import (
    QBitArrayValue,
    QBrushValue,
    QColorValue,
    QFontValue,
    QPaletteValue,
    QPenValue,
    QVariantValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

from ..codec import HmiprojCodecError, NativeSqliteCodec
from ..models import ScreenKind, ScreenRecord
from ..project import HmiprojProject, HmiprojProjectError, parse_group_child_ids
from ..serialize import BIT_BUTTON_NAV_MODE, BUILTIN_NAV_PARAM, bit_button_nav_target
from .exporter import HmiprojExporter, default_widget_catalog
from .geometry import extract_widget_geometry
from .mapping import (
    CANONICAL_CLASS_KIND,
    SIGNAL_TO_TRIGGER,
    SLOT_TO_ACTION,
    _group_event_rows,
    _native_action,
    _semantic_action,
    _variable_action,
    build_class_kind_map,
    map_function_row,
    parse_screen_ref_args,
)
from .models import (
    NATIVE_ACTION_TYPE,
    ExportIssue,
    ExportResult,
    HmiprojExportError,
    MappedEventRow,
    ScreenRefArgs,
    WidgetGeometry,
)
from .projector import ENVELOPE_PROPERTY_KEYS
from .reader import SYSTEM_SCREEN_ID_START
from .variants import (
    _json_value,
    _qcolor_json,
    _qpalette_json,
    _variant_envelope,
)

__all__ = [
    "ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE",
    "ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE",
    "ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE",
    "ActionParamsError",
    "ActionSpec",
    "Any",
    "BIT_BUTTON_NAV_MODE",
    "BUILTIN_NAV_PARAM",
    "CANONICAL_CLASS_KIND",
    "CanvasSpec",
    "Counter",
    "DECREASE_VALUE_ACTION_TYPE",
    "DELETE_DATA_RECORD_ACTION_TYPE",
    "DSL_SCHEMA_VERSION",
    "ENVELOPE_PROPERTY_KEYS",
    "EventSpec",
    "ExportIssue",
    "ExportResult",
    "GET_DATA_RECORD_FROM_PLC_ACTION_TYPE",
    "GET_DATA_RECORD_NAME_ACTION_TYPE",
    "GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE",
    "HmiprojCodecError",
    "HmiprojExportError",
    "HmiprojExporter",
    "HmiprojProject",
    "HmiprojProjectError",
    "INCREASE_VALUE_ACTION_TYPE",
    "INVERT_BIT_IN_TAG_ACTION_TYPE",
    "LOAD_DATA_RECORD_ACTION_TYPE",
    "LOGOFF_ACTION_TYPE",
    "LOGON_ACTION_TYPE",
    "LOG_TAG_GROUP_ACTION_TYPE",
    "LogonArgs",
    "MappedEventRow",
    "NATIVE_ACTION_TYPE",
    "NativeSqliteCodec",
    "OPEN_CONTROL_PANEL_ACTION_TYPE",
    "PUBLISH_TAG_ACTION_TYPE",
    "Path",
    "PlaceholderDeltaFlagArgs",
    "QBitArrayValue",
    "QBrushValue",
    "QColorValue",
    "QFontValue",
    "QPaletteValue",
    "QPenValue",
    "QVariantValue",
    "RANDOM_ACTION_TYPE",
    "RECIPE_ACTION_ITEM_SHAPES",
    "RESET_BIT_ACTION_TYPE",
    "RUN_SCRIPT_ACTION_TYPE",
    "SAVE_DATA_RECORD_ACTION_TYPE",
    "SEMANTIC_ACTION_SLOTS",
    "SET_BIT_ACTION_TYPE",
    "SET_BIT_IN_TAG_ACTION_TYPE",
    "SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE",
    "SET_DATA_RECORD_TO_PLC_ACTION_TYPE",
    "SET_LANGUAGE_ACTION_TYPE",
    "SET_RECIPE_TAGS_ACTION_TYPE",
    "SIGNAL_TO_TRIGGER",
    "SLOT_TO_ACTION",
    "SYSTEM_SCREEN_ID_START",
    "ScreenKind",
    "ScreenRecord",
    "ScreenRefArgs",
    "ScreenSpec",
    "TagDeltaFlagArgs",
    "TagRefArgs",
    "WidgetGeometry",
    "WidgetProperty",
    "WidgetRefArgs",
    "WidgetSpec",
    "annotations",
    "bit_button_nav_target",
    "build_class_kind_map",
    "dataclass",
    "default_widget_catalog",
    "encode_property_stream",
    "extract_widget_geometry",
    "field",
    "get_action_codec_by_slot",
    "is_empty_args",
    "map_function_row",
    "parse_bare_literal_args",
    "parse_data_record_args",
    "parse_group_child_ids",
    "parse_logon_args",
    "parse_placeholder_delta_flag_args",
    "parse_property_stream",
    "parse_publish_ref_args",
    "parse_screen_ref_args",
    "parse_tag_delta_flag_args",
    "parse_tag_list_ref_args",
    "parse_tag_literal_args",
    "parse_tag_ref_args",
    "parse_widget_ref_args",
    "re",
    "sqlite3",
]
