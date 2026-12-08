"""Screen-kind vocabulary and protocol table shared by the DSL, profiles, and backends.

Keeping the enum and its protocol constants in this dependency-free module
eliminates the ``profiles -> backend -> dsl`` import cycle while maintaining a
single source of truth for:

* ``ScreenList.FolderId`` (encrypted ``.hmiproj`` SQLite database),
* ``ScreenTree/copy`` / ``ScreenContents/copy`` Qt type flag,
* whether a kind may legitimately carry no widgets or screen events.

:mod:`itpeasy.backend.screen_kinds` re-exports this table for backward
compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping


class ScreenKind(StrEnum):
    """Screen category as stored in ITP (``ScreenList.FolderId``).

    ``UNKNOWN`` is only used by the file backend when a row cannot be
    classified; it is not a creatable DSL kind.
    """

    NORMAL = "normal"
    SCREEN_IN_SCREEN = "screen_in_screen"
    POPUP = "popup"
    TEMPLATE = "template"
    KEYBOARD = "keyboard"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ScreenKindSpec:
    """Protocol identity for one creatable screen kind."""

    kind: str
    folder_id: int
    qt_type_flag: int
    may_be_empty: bool
    label: str


#: Kinds a DSL project may create.  Order is stable for diagnostics/tests.
SPEC_SCREEN_KINDS: frozenset[str] = frozenset(
    kind.value for kind in ScreenKind if kind is not ScreenKind.UNKNOWN
)

SCREEN_KIND_SPECS: Mapping[str, ScreenKindSpec] = MappingProxyType(
    {
        ScreenKind.NORMAL.value: ScreenKindSpec(
            kind=ScreenKind.NORMAL.value,
            folder_id=-1,
            qt_type_flag=-1,
            may_be_empty=False,
            label="normal screen",
        ),
        ScreenKind.SCREEN_IN_SCREEN.value: ScreenKindSpec(
            kind=ScreenKind.SCREEN_IN_SCREEN.value,
            folder_id=0,
            qt_type_flag=0,
            may_be_empty=True,
            label="screen in screen",
        ),
        ScreenKind.POPUP.value: ScreenKindSpec(
            kind=ScreenKind.POPUP.value,
            folder_id=1,
            qt_type_flag=1,
            may_be_empty=False,
            label="popup screen",
        ),
        ScreenKind.TEMPLATE.value: ScreenKindSpec(
            kind=ScreenKind.TEMPLATE.value,
            folder_id=2,
            qt_type_flag=2,
            may_be_empty=False,
            label="template screen",
        ),
        ScreenKind.KEYBOARD.value: ScreenKindSpec(
            kind=ScreenKind.KEYBOARD.value,
            folder_id=3,
            qt_type_flag=3,
            may_be_empty=True,
            label="keyboard screen",
        ),
    }
)

#: Kind -> ``ScreenFolder.Id``.
KIND_TO_FOLDER_ID: Mapping[str, int] = MappingProxyType(
    {kind: spec.folder_id for kind, spec in SCREEN_KIND_SPECS.items()}
)

#: ``ScreenFolder.Id`` -> kind.
FOLDER_ID_TO_KIND: Mapping[int, str] = MappingProxyType(
    {spec.folder_id: kind for kind, spec in SCREEN_KIND_SPECS.items()}
)

#: Kind -> the type flag written at the tail of screen-copy payloads.
SCREEN_TYPE_FLAGS: Mapping[str, int] = MappingProxyType(
    {kind: spec.qt_type_flag for kind, spec in SCREEN_KIND_SPECS.items()}
)

#: Kinds that may legitimately carry no widgets or screen events.
EMPTY_SCREEN_KINDS: frozenset[str] = frozenset(
    kind for kind, spec in SCREEN_KIND_SPECS.items() if spec.may_be_empty
)

#: Backwards-compatible alias used by ``dsl.validator`` and older callers.
VALID_SCREEN_KINDS: frozenset[str] = SPEC_SCREEN_KINDS


def screen_kind_spec(kind: str) -> ScreenKindSpec:
    """Return the protocol spec for *kind*, raising ``ValueError`` if unknown."""
    try:
        return SCREEN_KIND_SPECS[str(kind)]
    except KeyError as exc:
        valid = ", ".join(sorted(SCREEN_KIND_SPECS))
        raise ValueError(f"unknown screen kind {kind!r}; expected one of: {valid}") from exc


def assert_screen_kind_table_complete() -> None:
    """Fail fast if the protocol table drifts from the DSL vocabulary."""
    if set(SCREEN_KIND_SPECS) != set(SPEC_SCREEN_KINDS):
        missing = sorted(set(SPEC_SCREEN_KINDS) - set(SCREEN_KIND_SPECS))
        extra = sorted(set(SCREEN_KIND_SPECS) - set(SPEC_SCREEN_KINDS))
        raise AssertionError(
            f"screen-kind protocol table mismatch: missing={missing}, extra={extra}"
        )


assert_screen_kind_table_complete()
