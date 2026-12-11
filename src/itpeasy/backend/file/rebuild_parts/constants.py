"""Protocol constants shared by the rebuild stages (P31-G)."""

from __future__ import annotations

from ..models import ScreenKind
from ..project import KIND_TO_FOLDER_ID


#: Upper bound of the positive ``ScreenList.Id`` range considered by the clear
#: pass.  The system alarm popups (``Id >= 40000``) stay untouched; the gap
#: ``32768..39999`` is not observed in any sample and is left alone either way.
#: ``screen_in_screen`` / ``keyboard`` rows inside this range are preserved
#: instead of cleared when the DSL does not express them (Phase 22).
CLEAR_ID_UPPER_BOUND = 32767

#: ``function.Slot`` value for each DSL action type (inverse of the export map).
ACTION_TO_SLOT: dict[str, str] = {
    "navigate": "ActivateScreen",
    "navigate_back": "ActivatePreviousScreen",
    "open_popup": "ShowPopup",
    "close_popup": "HidePopup",
    "close_all_popups": "HideAllPopups",
}

#: Native widget ``Signal`` for each DSL event trigger (inverse of the export map).
TRIGGER_TO_SIGNAL: dict[str, str] = {
    "press": "pressed()",
    "release": "released()",
    "click": "clicked()",
}

#: ``ScreenList.Id`` of the engineering-metadata row kept across the clear pass.
METADATA_SCREEN_LIST_ID = -1

#: Native ``ScreenList.Data`` keys backed by ``ScreenSpec`` screen-level fields.
SCREEN_BACKGROUND_KEY = "backgroundBrush"
SCREEN_TITLE_KEY = "isTitleEnabled"
#: ``showTemplate`` (normal/template screens) and the popup ``title`` are
#: written only from an explicit spec value, never inferred from the source
#: stream.  ``showTemplate`` is only ever written as ``False``: the P18 probe
#: proved that a missing/True property already means "show the template", so a
#: True/None spec value must not change the minimal stream's bytes.
SCREEN_SHOW_TEMPLATE_KEY = "showTemplate"
SCREEN_POPUP_TITLE_KEY = "title"
#: Screen z-order bounds (QVariant doubles on every observed visible screen).
SCREEN_Z_MAX_KEY = "zMaxValue"
SCREEN_Z_MIN_KEY = "zMinValue"
#: Popup modality flag (``ScreenList.Data`` bool on popups only).
SCREEN_IS_MODAL_KEY = "isModal"
#: Per-screen switch animation id (QVariant int; demo normal rows carry it).
SCREEN_ANIMATION_KEY = "ScreenAnimation"
#: Screen-level i18n font map (opaque QMap<QString, QFont> bytes).
SCREEN_I18N_FONTS_KEY = "i18nFonts"
#: Project-level display name (QVariant QString) in the metadata row.
PROJECT_NAME_KEY = "Name"
#: Project-level canvas, stored in the ``ScreenList.Id=-1`` metadata row.
PROJECT_SCREEN_SIZE_KEY = "ScreenSize"
#: Project-level device model enum, stored in the same metadata row.  The
#: value is per-model (verified: IT7150E=10 and AP70X=13 at 1024x768).
PROJECT_DEVICE_TYPE_KEY = "DeviceType"
#: Project-level orientation flag (QVariant bool on vendor samples, int on
#: some user projects; write back using the property's existing qtype).
PROJECT_IS_ROTATE_KEY = "IsRotate"
#: Popup titles are i18n-backed; the editor reads the display text from the
#: ``i18n`` table.  This report key tracks that companion write.
SCREEN_TITLE_I18N_KEY = "titlei18n"

#: Kinds whose screen data legally carries ``isTitleEnabled``.  The clipboard
#: whole-screen builder writes it only for popups, and every observed DB popup
#: carries it; normal/template rows never do (export defaults the flag to True,
#: so skipping the write still round-trips for those kinds).
TITLE_ENABLED_SCREEN_KINDS: frozenset[str] = frozenset({str(ScreenKind.POPUP)})

#: ``title`` is a popup-only property (minimal popup shape already carries it).
TITLE_SCREEN_KINDS: frozenset[str] = frozenset({str(ScreenKind.POPUP)})

#: ``isModal`` is observed only on popup rows; normal/template streams never
#: carry it, so writing it on those kinds would invent a key.
MODAL_SCREEN_KINDS: frozenset[str] = frozenset({str(ScreenKind.POPUP)})

#: Screen kinds the DSL cannot rebuild yet.  Their rows survive the clear pass
#: untouched (unless the spec explicitly names them), so a rebuild of a base
#: project no longer deletes picture-in-picture / keyboard screens wholesale.
PRESERVED_SCREEN_KINDS: frozenset[str] = frozenset(
    {str(ScreenKind.SCREEN_IN_SCREEN), str(ScreenKind.KEYBOARD)}
)

#: ``ScreenFolder.Id`` of the template folder; the clear pass always removes
#: these rows (their ids are negative and fall outside the positive range).
TEMPLATE_FOLDER_ID = int(KIND_TO_FOLDER_ID[ScreenKind.TEMPLATE])
