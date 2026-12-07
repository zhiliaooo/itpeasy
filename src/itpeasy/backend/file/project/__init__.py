"""Engineering model over an encrypted ``.hmiproj`` SQLite database.

Recovered layout (Phase 9, verified on the V1R7C03SPC2 baseline and four
vendor examples):

* ``ScreenList`` holds one row per screen/folder entry; ``ScreenList.Data`` is
  the screen property stream (``zMaxValue``/``zMinValue``/``backgroundBrush``/
  ``templateIds``, plus ``sceneRect``/``isModal``/``title`` for popups).
* ``Screen`` holds one row per widget; ``Screen.ScreenId`` points at
  ``ScreenList.Id``.  ``Screen.Data`` is that widget's property stream, starting
  with a ``section`` property (``AbstractItem``, ``GraphicsWidget`` or
  ``ShapeItemAnimation`` depending on the class).

Binary columns never pass through the UTF-8 text bridge: reads use
``hex(Data)``/``hex(Password)`` and writes use ``x'..'`` literals.  All writes go
through ``NativeSqliteCodec._execute(read_only=False, ...)`` so the file stays
encrypted.
"""


from __future__ import annotations

import binascii
import math
from pathlib import Path
from typing import Any, Iterable

from itpeasy.backend.file.codec import NativeSqliteCodec, PROTECTED_WRITE_DIRS
from itpeasy.backend.file.models import (
    DuplicateScreenResult,
    ScreenKind,
    ScreenRecord,
)
from itpeasy.backend.file.serialize import SerializeBridgeError, rewrite_widget_zvalue
from itpeasy.backend.screen_kinds import FOLDER_ID_TO_KIND, KIND_TO_FOLDER_ID
from itpeasy.qt.datastream import (
    QVariantValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

from .batch import HmiprojWriteBatch
from .components import (
    append_group_child_id,
    build_group_data,
    parse_group_child_ids,
    rewrite_group_child_ids,
    rewrite_group_zvalue,
    rewrite_screen_property,
    rewrite_widget_position,
)
from .constants import (
    ACCEPTANCE_DIR_PREFIX,
    DEFAULT_MINIMAL_Z_BOUNDS,
    FOLDER_NAME_TO_KIND,
    I18N_DEFAULT_LOCALE_COLUMN,
    I18N_SCREEN_LIST_CLASS,
    I18N_TABLE,
    I18N_TITLE_PROP,
    MINIMAL_Z_BOUNDS,
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_INT,
    QT_TYPE_QBRUSH,
    QT_TYPE_QBYTEARRAY,
    QT_TYPE_QRECTF,
    QT_TYPE_QSIZE,
    QT_TYPE_QSTRING,
    QT_TYPE_QSTRINGLIST,
    QT_TYPE_QVARIANTLIST,
    SCRATCH_DIR_MARKER,
    SYSTEM_SCREEN_ID_START,
    TEMPLATE_ID_MAX,
    WIDGET_ID_LIMIT,
)
from .errors import HmiprojProjectError, ZValueAlignmentError
from .kinds import (
    build_minimal_screen_data,
    classify_folder,
    next_positive_screen_list_id,
    next_template_screen_list_id,
    register_popup_preinit,
    screen_is_visible,
)
from .model import HmiprojProject

# Private helpers that lived at the pre-split module root stay reachable from
# the package root (the compatibility shim forwards unknown attributes here).
from .batch import _GROUP_UNKNOWN
from .components import _bind_template_blob, _rewrite_property_blob
from .constants import _I18N_LOCALE_COLUMNS
from .kinds import (
    _is_within_dir,
    _normalize_folder_name,
    _register_popup_preinit_file,
    _validated_kind,
)

# Keep the pre-split repr/pickle identity: these classes were defined by the
# historical single module ``itpeasy.backend.file.project``.
HmiprojProjectError.__module__ = __name__
ZValueAlignmentError.__module__ = __name__
HmiprojProject.__module__ = __name__
HmiprojWriteBatch.__module__ = __name__

__all__ = [
    "ACCEPTANCE_DIR_PREFIX",
    "Any",
    "DEFAULT_MINIMAL_Z_BOUNDS",
    "DuplicateScreenResult",
    "FOLDER_ID_TO_KIND",
    "FOLDER_NAME_TO_KIND",
    "HmiprojProject",
    "HmiprojProjectError",
    "HmiprojWriteBatch",
    "I18N_DEFAULT_LOCALE_COLUMN",
    "I18N_SCREEN_LIST_CLASS",
    "I18N_TABLE",
    "I18N_TITLE_PROP",
    "Iterable",
    "KIND_TO_FOLDER_ID",
    "MINIMAL_Z_BOUNDS",
    "NativeSqliteCodec",
    "PROTECTED_WRITE_DIRS",
    "Path",
    "QT_TYPE_BOOL",
    "QT_TYPE_DOUBLE",
    "QT_TYPE_INT",
    "QT_TYPE_QBRUSH",
    "QT_TYPE_QBYTEARRAY",
    "QT_TYPE_QRECTF",
    "QT_TYPE_QSIZE",
    "QT_TYPE_QSTRING",
    "QT_TYPE_QSTRINGLIST",
    "QT_TYPE_QVARIANTLIST",
    "QVariantValue",
    "SCRATCH_DIR_MARKER",
    "SYSTEM_SCREEN_ID_START",
    "ScreenKind",
    "ScreenRecord",
    "SerializeBridgeError",
    "TEMPLATE_ID_MAX",
    "WIDGET_ID_LIMIT",
    "WidgetProperty",
    "ZValueAlignmentError",
    "annotations",
    "append_group_child_id",
    "binascii",
    "build_group_data",
    "build_minimal_screen_data",
    "classify_folder",
    "encode_property_stream",
    "math",
    "next_positive_screen_list_id",
    "next_template_screen_list_id",
    "parse_group_child_ids",
    "parse_property_stream",
    "register_popup_preinit",
    "rewrite_group_child_ids",
    "rewrite_group_zvalue",
    "rewrite_screen_property",
    "rewrite_widget_position",
    "rewrite_widget_zvalue",
    "screen_is_visible",
]
