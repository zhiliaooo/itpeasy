"""Protocol constants shared by the file project model and writers.

Split out of :mod:`itpeasy.backend.file.project` (P31-G); names and values are
unchanged.
"""

from __future__ import annotations

from itpeasy.backend.screen_kinds import FOLDER_ID_TO_KIND, KIND_TO_FOLDER_ID
from ..models import ScreenKind

SYSTEM_SCREEN_ID_START = 40000
WIDGET_ID_LIMIT = 40000

#: Template screens carry ids at or below this value (vendor demo: ``-40001``).
TEMPLATE_ID_MAX = -40000

# QVariant metatype ids observed in recovered ScreenList.Data streams
# (qt_major=4; see tests/test_hmiproj_project.py frozen blobs).
QT_TYPE_BOOL = 1
QT_TYPE_INT = 2
QT_TYPE_DOUBLE = 6
QT_TYPE_QVARIANTLIST = 9
QT_TYPE_QSTRING = 10
QT_TYPE_QSTRINGLIST = 11
#: Screen-level ``i18nFonts`` (QMap<QString, QFont> payload) is a raw
#: QByteArray; the rebuild writes the exporter's hex back verbatim.
QT_TYPE_QBYTEARRAY = 12
QT_TYPE_QRECTF = 20
#: Project-metadata ``ScreenSize`` (``ScreenList.Id=-1``) is a QSize (two ints).
QT_TYPE_QSIZE = 21
#: ``backgroundBrush`` in ``ScreenList.Data`` (probed on c3/v7 vendor rows).
QT_TYPE_QBRUSH = 66

#: Popup titles are i18n-backed: ITP reads the title text from the ``i18n``
#: table row (``ClassName='ScreenList'``, ``RefId=<ScreenList.Id>``,
#: ``propName='title'``).  Writing only ``ScreenList.Data.title`` leaves the
#: editor's title field empty until the user types/saves a title.
I18N_TABLE = "i18n"
I18N_SCREEN_LIST_CLASS = "ScreenList"
I18N_SCREEN_SCENE_CLASS = "ScreenScene"
I18N_TITLE_PROP = "title"
#: ``runtime.ini`` in the V1R7 baseline uses ``currentLanguage=zh_CN`` and the
#: editor writes the title into ``i18n_2`` (see the P22 manual acceptance).
I18N_DEFAULT_LOCALE_COLUMN = "i18n_2"
_I18N_LOCALE_COLUMNS = frozenset(f"i18n_{index}" for index in range(1, 17))

#: Directory-name prefix that marks an ITP acceptance copy.
ACCEPTANCE_DIR_PREFIX = "_acceptance_"
#: Directory-name marker that marks a scratch directory.
SCRATCH_DIR_MARKER = "_scratch"

#: Screen kind -> ``ScreenFolder.Id``.  The protocol table lives in
#: :mod:`itpeasy.backend.screen_kinds`; this module keeps the historical names
#: for callers and tests.

#: ``zMaxValue``/``zMinValue`` written by :func:`build_minimal_screen_data` when
#: no same-kind row exists to copy.  ``(1.0, 0.0)`` matches the visible user
#: sample popup (Id=40000); the template pair matches the vendor demo template
#: blob (``-40001``) whose shape survived the Phase 12a ITP acceptance.
MINIMAL_Z_BOUNDS: dict[str, tuple[float, float]] = {
    ScreenKind.TEMPLATE: (-127521.0, -127535.0),
}
DEFAULT_MINIMAL_Z_BOUNDS: tuple[float, float] = (1.0, 0.0)

#: ``ScreenFolder.Name`` -> kind, after :func:`_normalize_folder_name` (casefolded,
#: underscores treated as spaces, whitespace collapsed).  Both the vendor and
#: user samples spell the popup/template folders as plural nouns; the singular
#: aliases are tolerated so a localised variant does not collapse to ``unknown``.
FOLDER_NAME_TO_KIND: dict[str, ScreenKind] = {
    "<undefined>": ScreenKind.NORMAL,
    "undefined": ScreenKind.NORMAL,
    "root": ScreenKind.NORMAL,
    "screen in screens": ScreenKind.SCREEN_IN_SCREEN,
    "screen in screen": ScreenKind.SCREEN_IN_SCREEN,
    "screens in screens": ScreenKind.SCREEN_IN_SCREEN,
    "popup screens": ScreenKind.POPUP,
    "popup screen": ScreenKind.POPUP,
    "popups": ScreenKind.POPUP,
    "templates": ScreenKind.TEMPLATE,
    "template": ScreenKind.TEMPLATE,
    "keyboard screens": ScreenKind.KEYBOARD,
    "keyboard screen": ScreenKind.KEYBOARD,
    "keyboards": ScreenKind.KEYBOARD,
}

#: Id fallback used only when ``ScreenFolder.Name`` is absent/unknown.
#: (Re-exported from the protocol table above for historical callers.)
