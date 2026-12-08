"""Trend channels (``Trends``) and ``TrendView`` linkage for the file backend.

Verified V1R7C03SPC2 layout (``PRAGMA table_info`` plus the installed
``examples/Trend/Trend.hmiproj`` rows):

* ``Trends`` primary key is the composite ``(TrendViewId, Id)``.  The vendor
  editor nevertheless assigns ``Id`` as a table-wide increasing number; the
  writer keeps that convention so the editor's own lists stay stable.
* ``TrendViewId`` is the ``Screen.Id`` of the ``TrendView`` widget (the widget
  row), while ``ScreenNumber`` is that widget's ``Screen.ScreenId`` (the
  ``ScreenList`` page id).  A view can therefore be addressed either by
  ``trend_view_id`` or by ``(screen, control)`` names.
* ``TrendType``: 0 Buffer bit triggered, 1 Realtime bit triggered,
  2 Realtime cyclic, 3 Historical.  The historical value 3 and
  ``RecordEntry = DataLogs.Id`` are verified by the vendor Trend sample and the
  reference R26 evidence.
* Bit-triggered rows (0/1) bind ``TrendRequest``/``TrendTransfer1`` to
  ``Tags.Id`` and ``Bit`` to the trigger bit (0..15).  Historical rows bind
  ``RecordEntry`` to ``DataLogs.Id``; all other rows use -1.
* Other verified semantics: ``Display`` 0 Bars / 1 Steps / 2 Point / 3 Lines,
  ``LineType`` 0 Dash / 1 Solid, ``Side`` 0 Left / 1 Right, ``Pulse`` in
  0.1..65530.0 seconds, ``Samples`` 1..65535, ``BarWidth`` 50 for bars and 1
  otherwise.
* The widget's own ``Screen.Data`` stream carries ``trendId`` (QPoint
  ``(screenId, widgetId)``) and ``trendInfomation`` (``"name,Id;name,Id"``,
  no trailing semicolon).  :func:`write_trends` rewrites those two properties
  losslessly, leaving every other property byte-identical.
"""

from __future__ import annotations

from collections.abc import Iterable as AbcIterable
from dataclasses import dataclass
import math
from pathlib import Path
import re
from typing import Any, Iterable

from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

from .codec import NativeSqliteCodec
from .connections import (
    quote_identifier,
    table_columns,
    table_exists,
)

#: ``Trends.Display`` semantics.
DISPLAY_MODES: dict[str, int] = {
    "bars": 0,
    "steps": 1,
    "point": 2,
    "points": 2,
    "lines": 3,
}

#: ``Trends.LineType`` semantics.
LINE_TYPES: dict[str, int] = {"dash": 0, "solid": 1}

#: ``Trends.TrendType`` semantics (0/1/2 from the vendor DDL comment, 3 from
#: the reference R26 evidence and the vendor Trend sample rows).
TREND_TYPES: dict[str, int] = {
    "bufferbit": 0,
    "bufferbittriggered": 0,
    "buffertriggered": 0,
    "realtimebit": 1,
    "realtimebittriggered": 1,
    "bittrigger": 1,
    "realtimecyclic": 2,
    "realtimecyclictriggered": 2,
    "cyclic": 2,
    "datalog": 3,
    "historical": 3,
    "history": 3,
}

#: ``Trends.Side`` semantics.
SIDES: dict[str, int] = {"left": 0, "right": 1}

#: Tag DataType ids that can drive a trend curve: Word/Int16=3, UInt16=4,
#: Int32=5, Float=7, Double=8.  Bit (9) and String (10) are rejected.
NUMERIC_TAG_DATA_TYPE_CODES = frozenset({3, 4, 5, 7, 8})

COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
SAMPLE_MIN = 1
SAMPLE_MAX = 65_535
PULSE_MIN = 0.1
PULSE_MAX = 65_530.0
BIT_MIN = 0
BIT_MAX = 15
NAME_MAX_LENGTH = 64
DEFAULT_DISPLAY = "lines"
DEFAULT_LINE_TYPE = "solid"
DEFAULT_SAMPLES = 100
DEFAULT_TREND_TYPE = "realtime_cyclic"
DEFAULT_SIDE = "left"
DEFAULT_COLOR = "#000000"
DEFAULT_UPPER_LIMIT_COLOR = "#ff0000"
DEFAULT_LOWER_LIMIT_COLOR = "#ffff00"
DEFAULT_UNCERTAIN_STATUS_COLOR = "#0000ff"
BAR_WIDTH_FOR_BARS = 50
BAR_WIDTH_FOR_OTHERS = 1
DEFAULT_PULSE = 1.0
DEFAULT_TRIGGER_BIT = 1

_CHANNEL_KEYS = frozenset(
    {
        "name",
        "trend_view_id",
        "screen",
        "control",
        "screen_number",
        "tag",
        "display",
        "line_type",
        "samples",
        "bar_width",
        "display_limit_line",
        "trend_type",
        "side",
        "color",
        "upper_limit_color",
        "lower_limit_color",
        "uncertain_status_color",
        "pulse",
        "request_tag",
        "transfer_tag",
        "trigger_bit",
        "data_log",
        "array_count",
    }
)


class HmiprojTrendError(ValueError):
    """Raised when a trend channel cannot be resolved or encoded safely."""


@dataclass(slots=True)
class TrendChannelSpec:
    """One ``Trends`` row.

    A channel identifies its view either with ``trend_view_id`` (the
    ``Screen.Id`` of a ``TrendView`` widget) or with ``screen``/``control``
    names.  ``screen_number`` is the low-level escape hatch for a synthetic
    view that has no ``Screen`` row yet; when the row exists its ``ScreenId``
    is authoritative and must agree.
    """

    name: str
    trend_view_id: int | None = None
    screen: str | int | None = None
    control: str | None = None
    screen_number: int | None = None
    tag: str | int | None = None
    display: str | int = DEFAULT_DISPLAY
    line_type: str | int = DEFAULT_LINE_TYPE
    samples: int = DEFAULT_SAMPLES
    bar_width: int | None = None
    display_limit_line: bool = False
    trend_type: str | int = DEFAULT_TREND_TYPE
    side: str | int = DEFAULT_SIDE
    color: str = DEFAULT_COLOR
    upper_limit_color: str = DEFAULT_UPPER_LIMIT_COLOR
    lower_limit_color: str = DEFAULT_LOWER_LIMIT_COLOR
    uncertain_status_color: str = DEFAULT_UNCERTAIN_STATUS_COLOR
    pulse: float = DEFAULT_PULSE
    request_tag: str | int | None = None
    transfer_tag: str | int | None = None
    trigger_bit: int = DEFAULT_TRIGGER_BIT
    data_log: str | int | None = None
    array_count: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrendChannelSpec":
        if not isinstance(data, dict):
            raise HmiprojTrendError(
                f"trend channel spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _CHANNEL_KEYS
        if unknown:
            raise HmiprojTrendError(
                f"trend channel spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_CHANNEL_KEYS)})"
            )
        return cls(**data)


@dataclass(slots=True)
class _PreparedChannel:
    values: dict[str, Any]
    view_id: int
    screen_id: int


@dataclass(slots=True)
class _TagInfo:
    id: int
    name: str
    data_type: int
    data_log_id: int


def _semantic_key(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _enum_value(
    value: Any,
    mapping: dict[str, int],
    field_name: str,
    *,
    maximum: int,
) -> int:
    if isinstance(value, bool):
        raise HmiprojTrendError(f"{field_name} must be a semantic name or integer")
    if isinstance(value, int):
        if not 0 <= value <= maximum:
            raise HmiprojTrendError(f"{field_name} must be in 0..{maximum}")
        return value
    if isinstance(value, str):
        code = mapping.get(_semantic_key(value))
        if code is None:
            names = ", ".join(sorted(mapping))
            raise HmiprojTrendError(
                f"unsupported {field_name} {value!r} (supported names: {names})"
            )
        return code
    raise HmiprojTrendError(f"{field_name} must be a semantic name or integer")


def _color(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or COLOR_RE.fullmatch(value) is None:
        raise HmiprojTrendError(f"{field_name} must be #RRGGBB (got {value!r})")
    return value


def _int_in_range(
    value: Any, field_name: str, minimum: int, maximum: int
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HmiprojTrendError(f"{field_name} must be an integer")
    if not minimum <= value <= maximum:
        raise HmiprojTrendError(
            f"{field_name} must be in {minimum}..{maximum} (got {value})"
        )
    return value


def _positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise HmiprojTrendError(f"{field_name} must be a positive integer")
    return value


def _pulse(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HmiprojTrendError("pulse must be a finite number of seconds")
    number = float(value)
    if not math.isfinite(number):
        raise HmiprojTrendError("pulse must be a finite number of seconds")
    if not PULSE_MIN <= number <= PULSE_MAX:
        raise HmiprojTrendError(
            f"pulse must be in {PULSE_MIN}..{PULSE_MAX} seconds (got {number})"
        )
    return number


def _normalize_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HmiprojTrendError(f"{where}.name must be a non-empty string")
    if len(value) > NAME_MAX_LENGTH:
        raise HmiprojTrendError(
            f"{where}.name must be at most {NAME_MAX_LENGTH} characters"
        )
    return value


def _resolve_screen_list_id(
    con: Any,
    screen: str | int,
    screen_ids: dict[str, int] | None,
    where: str,
) -> int:
    if isinstance(screen, bool):
        raise HmiprojTrendError(f"{where}.screen must be a name or positive id")
    if isinstance(screen, int):
        if screen <= 0:
            raise HmiprojTrendError(f"{where}.screen id must be positive")
        if table_exists(con, "ScreenList") and con.execute(
            'SELECT 1 FROM "ScreenList" WHERE Id = ?', (screen,)
        ).fetchone() is None:
            raise HmiprojTrendError(
                f"{where}.screen id {screen} does not exist in 'ScreenList'"
            )
        return screen
    if not isinstance(screen, str) or not screen.strip():
        raise HmiprojTrendError(
            f"{where}.screen must be a non-empty name or positive id"
        )
    if not table_exists(con, "ScreenList"):
        raise HmiprojTrendError(
            f"{where}.screen is a name, but the project has no 'ScreenList' table"
        )
    if screen_ids is not None and screen in screen_ids:
        screen_id = screen_ids[screen]
        if isinstance(screen_id, bool) or not isinstance(screen_id, int) or screen_id <= 0:
            raise HmiprojTrendError(
                f"{where}: screen_ids[{screen!r}] must be a positive integer"
            )
        row = con.execute(
            'SELECT Name FROM "ScreenList" WHERE Id = ?', (screen_id,)
        ).fetchone()
        if row is None:
            raise HmiprojTrendError(
                f"{where}: screen {screen!r} maps to Id {screen_id}, but no "
                "ScreenList row exists"
            )
        if row[0] != screen:
            raise HmiprojTrendError(
                f"{where}: screen {screen!r} maps to Id {screen_id}, but that "
                f"row is {row[0]!r}"
            )
        return int(screen_id)
    row = con.execute(
        'SELECT Id FROM "ScreenList" WHERE Name = ? AND Id > 0 '
        "ORDER BY Id LIMIT 1",
        (screen,),
    ).fetchone()
    if row is None:
        raise HmiprojTrendError(f"{where} references unknown screen {screen!r}")
    return int(row[0])


def resolve_trend_view(
    con: Any,
    spec: TrendChannelSpec,
    *,
    screen_ids: dict[str, int] | None = None,
) -> tuple[int, int]:
    """Resolve a channel to ``(Screen.Id, Screen.ScreenId)``.

    The first element is the ``TrendView`` widget id stored in
    ``Trends.TrendViewId``; the second is the page id stored in
    ``Trends.ScreenNumber``.
    """

    where = f"trend channel {spec.name!r}"
    if spec.trend_view_id is not None:
        view_id = _positive_int(spec.trend_view_id, f"{where}.trend_view_id")
        if table_exists(con, "Screen"):
            row = con.execute(
                'SELECT ScreenId, ClassName FROM "Screen" WHERE Id = ?',
                (view_id,),
            ).fetchone()
            if row is not None:
                class_name = row[1]
                if class_name not in (None, "TrendView"):
                    raise HmiprojTrendError(
                        f"{where}: Screen.Id {view_id} is {class_name!r}, not "
                        "'TrendView'"
                    )
                if row[0] is None:
                    raise HmiprojTrendError(
                        f"{where}: TrendView {view_id} has no ScreenId"
                    )
                screen_number = int(row[0])
                if spec.screen_number is not None:
                    requested = _positive_int(
                        spec.screen_number, f"{where}.screen_number"
                    )
                    if requested != screen_number:
                        raise HmiprojTrendError(
                            f"{where}: screen_number {requested} disagrees "
                            f"with Screen.ScreenId {screen_number}"
                        )
                return view_id, screen_number
        if spec.screen_number is not None:
            return view_id, _positive_int(
                spec.screen_number, f"{where}.screen_number"
            )
        raise HmiprojTrendError(
            f"{where}: Screen.Id {view_id} does not exist; provide "
            "screen_number for a synthetic TrendView"
        )

    if spec.screen is None or spec.control is None:
        raise HmiprojTrendError(
            f"{where} needs either trend_view_id or both screen and control"
        )
    screen_id = _resolve_screen_list_id(con, spec.screen, screen_ids, where)
    if not table_exists(con, "Screen"):
        raise HmiprojTrendError(
            f"{where}: the project has no 'Screen' table, so the TrendView "
            "widget cannot be resolved"
        )
    if not isinstance(spec.control, str) or not spec.control.strip():
        raise HmiprojTrendError(f"{where}.control must be a non-empty string")
    rows = con.execute(
        'SELECT Id, ScreenId, ClassName FROM "Screen" '
        "WHERE ScreenId = ? AND Name = ? ORDER BY Id",
        (screen_id, spec.control),
    ).fetchall()
    matches = [row for row in rows if row[2] == "TrendView"]
    if len(matches) != 1:
        classes = ", ".join(sorted({str(row[2]) for row in rows})) or "none"
        raise HmiprojTrendError(
            f"{where}: expected exactly one TrendView named {spec.control!r} on "
            f"screen {spec.screen!r}, found {len(matches)} (classes: {classes})"
        )
    row_id, row_screen_id, _class_name = matches[0]
    if row_screen_id is None:
        raise HmiprojTrendError(f"{where}: TrendView {spec.control!r} has no ScreenId")
    screen_number = int(row_screen_id)
    if spec.screen_number is not None:
        requested = _positive_int(
            spec.screen_number, f"{where}.screen_number"
        )
        if requested != screen_number:
            raise HmiprojTrendError(
                f"{where}: screen_number {requested} disagrees with "
                f"Screen.ScreenId {screen_number}"
            )
    return int(row_id), screen_number


def _resolve_tag_info(
    con: Any,
    ref: Any,
    tag_ids: dict[str, int] | None,
    where: str,
) -> _TagInfo:
    if isinstance(ref, bool) or ref is None:
        raise HmiprojTrendError(f"{where}.tag must be a tag name or positive id")
    if not table_exists(con, "Tags"):
        raise HmiprojTrendError(
            f"{where}.tag is set, but the project has no 'Tags' table"
        )
    has_data_log = "DataLogId" in set(table_columns(con, "Tags"))
    data_log_column = "DataLogId" if has_data_log else "-1 AS DataLogId"
    select_tag = (
        f'SELECT Id, Name, DataType, {data_log_column} FROM "Tags" '
    )
    row: Any = None
    if isinstance(ref, int):
        if ref <= 0:
            raise HmiprojTrendError(f"{where}.tag id must be positive")
        row = con.execute(
            select_tag + "WHERE Id = ?",
            (ref,),
        ).fetchone()
        if row is None:
            raise HmiprojTrendError(f"{where}: Tags.Id {ref} does not exist")
    elif isinstance(ref, str) and ref.strip():
        if tag_ids is not None and ref in tag_ids:
            tag_id = tag_ids[ref]
            if isinstance(tag_id, bool) or not isinstance(tag_id, int) or tag_id <= 0:
                raise HmiprojTrendError(
                    f"{where}: tag_ids[{ref!r}] must be a positive integer"
                )
            row = con.execute(
                select_tag + "WHERE Id = ?",
                (tag_id,),
            ).fetchone()
            if row is None:
                raise HmiprojTrendError(
                    f"{where}: tag {ref!r} maps to Id {tag_id}, but no Tags "
                    "row exists"
                )
            if row[1] != ref:
                raise HmiprojTrendError(
                    f"{where}: tag {ref!r} maps to Id {tag_id}, but that row "
                    f"is {row[1]!r}"
                )
        else:
            row = con.execute(
                select_tag + "WHERE Name = ? AND Id > 0 ORDER BY Id LIMIT 1",
                (ref,),
            ).fetchone()
            if row is None:
                raise HmiprojTrendError(
                    f"{where} references undeclared tag {ref!r}"
                )
    else:
        raise HmiprojTrendError(f"{where}.tag must be a tag name or positive id")
    data_type = int(row[2] or 0)
    if data_type not in NUMERIC_TAG_DATA_TYPE_CODES:
        raise HmiprojTrendError(
            f"{where}: trend curves need a numeric tag, {row[1]!r} has "
            f"DataType={data_type}"
        )
    return _TagInfo(
        id=int(row[0]),
        name=str(row[1]),
        data_type=data_type,
        data_log_id=int(row[3] or -1),
    )


def _resolve_data_log_id(
    con: Any,
    ref: Any,
    data_log_ids: dict[str, int] | None,
    where: str,
) -> int:
    if isinstance(ref, bool) or ref is None:
        raise HmiprojTrendError(
            f"{where}.data_log must be a data log name or positive id"
        )
    if not table_exists(con, "DataLogs"):
        raise HmiprojTrendError(
            f"{where}.data_log is set, but the project has no 'DataLogs' table"
        )
    if isinstance(ref, int):
        if ref <= 0:
            raise HmiprojTrendError(f"{where}.data_log id must be positive")
        row = con.execute(
            'SELECT Id FROM "DataLogs" WHERE Id = ?', (ref,)
        ).fetchone()
        if row is None:
            raise HmiprojTrendError(
                f"{where}: data log id {ref} does not exist in 'DataLogs'"
            )
        return int(ref)
    if not isinstance(ref, str) or not ref.strip():
        raise HmiprojTrendError(
            f"{where}.data_log must be a data log name or positive id"
        )
    if data_log_ids is not None and ref in data_log_ids:
        data_log_id = data_log_ids[ref]
        if (
            isinstance(data_log_id, bool)
            or not isinstance(data_log_id, int)
            or data_log_id <= 0
        ):
            raise HmiprojTrendError(
                f"{where}: data_log_ids[{ref!r}] must be a positive integer"
            )
        row = con.execute(
            'SELECT Name FROM "DataLogs" WHERE Id = ?', (data_log_id,)
        ).fetchone()
        if row is None:
            raise HmiprojTrendError(
                f"{where}: data log {ref!r} maps to Id {data_log_id}, but no "
                "DataLogs row exists"
            )
        if row[0] != ref:
            raise HmiprojTrendError(
                f"{where}: data log {ref!r} maps to Id {data_log_id}, but that "
                f"row is {row[0]!r}"
            )
        return int(data_log_id)
    row = con.execute(
        'SELECT Id FROM "DataLogs" WHERE Name = ? AND Id > 0 '
        "ORDER BY Id LIMIT 1",
        (ref,),
    ).fetchone()
    if row is None:
        raise HmiprojTrendError(f"{where} references unknown data log {ref!r}")
    return int(row[0])


def _prepare_channel(
    con: Any,
    spec: TrendChannelSpec,
    *,
    tag_ids: dict[str, int] | None,
    data_log_ids: dict[str, int] | None,
    screen_ids: dict[str, int] | None,
    index: int,
) -> _PreparedChannel:
    where = f"trend_channels[{index}]"
    if not isinstance(spec, TrendChannelSpec):
        raise HmiprojTrendError(
            f"{where} must be TrendChannelSpec or dict (got {type(spec).__name__})"
        )
    name = _normalize_name(spec.name, where)
    where = f"trend channel {name!r}"
    view_id, screen_id = resolve_trend_view(con, spec, screen_ids=screen_ids)

    tag_info = _resolve_tag_info(con, spec.tag, tag_ids, where)
    trend_type = _enum_value(
        spec.trend_type, TREND_TYPES, f"{where}.trend_type", maximum=3
    )
    display = _enum_value(
        spec.display, DISPLAY_MODES, f"{where}.display", maximum=3
    )
    line_type = _enum_value(
        spec.line_type, LINE_TYPES, f"{where}.line_type", maximum=1
    )
    side = _enum_value(spec.side, SIDES, f"{where}.side", maximum=1)
    samples = _int_in_range(spec.samples, f"{where}.samples", SAMPLE_MIN, SAMPLE_MAX)
    array_count = _int_in_range(
        spec.array_count, f"{where}.array_count", SAMPLE_MIN, SAMPLE_MAX
    )
    bar_width = spec.bar_width
    if bar_width is None:
        bar_width = BAR_WIDTH_FOR_BARS if display == 0 else BAR_WIDTH_FOR_OTHERS
    else:
        bar_width = _int_in_range(
            bar_width, f"{where}.bar_width", SAMPLE_MIN, SAMPLE_MAX
        )
    if not isinstance(spec.display_limit_line, bool):
        raise HmiprojTrendError(f"{where}.display_limit_line must be a boolean")
    pulse = _pulse(spec.pulse)
    color = _color(spec.color, f"{where}.color")
    upper_color = _color(
        spec.upper_limit_color, f"{where}.upper_limit_color"
    )
    lower_color = _color(
        spec.lower_limit_color, f"{where}.lower_limit_color"
    )
    uncertain_color = _color(
        spec.uncertain_status_color, f"{where}.uncertain_status_color"
    )

    is_bit_trigger = trend_type in (0, 1)
    request_id = -1
    transfer_id = -1
    trigger_bit = DEFAULT_TRIGGER_BIT
    if is_bit_trigger:
        if spec.request_tag is None or spec.transfer_tag is None:
            raise HmiprojTrendError(
                f"{where}: bit-triggered trends need request_tag and transfer_tag"
            )
        request_info = _resolve_tag_info(
            con, spec.request_tag, tag_ids, f"{where}.request_tag"
        )
        transfer_info = _resolve_tag_info(
            con, spec.transfer_tag, tag_ids, f"{where}.transfer_tag"
        )
        request_id = request_info.id
        transfer_id = transfer_info.id
        trigger_bit = _int_in_range(
            spec.trigger_bit, f"{where}.trigger_bit", BIT_MIN, BIT_MAX
        )
    else:
        if spec.request_tag is not None or spec.transfer_tag is not None:
            raise HmiprojTrendError(
                f"{where}: request_tag/transfer_tag are only valid for "
                "buffer_bit or realtime_bit trends"
            )

    record_entry = -1
    if trend_type == 3:
        record_entry = tag_info.data_log_id
        if spec.data_log is not None:
            explicit = _resolve_data_log_id(
                con, spec.data_log, data_log_ids, where
            )
            if record_entry > 0 and record_entry != explicit:
                raise HmiprojTrendError(
                    f"{where}: tag {tag_info.name!r} is bound to DataLogs.Id "
                    f"{record_entry}, but data_log resolves to {explicit}"
                )
            if record_entry <= 0:
                raise HmiprojTrendError(
                    f"{where}: historical trend tag {tag_info.name!r} is not "
                    "bound to a data log; bind it with history.write_data_logs "
                    "first"
                )
            record_entry = explicit
        if record_entry <= 0:
            raise HmiprojTrendError(
                f"{where}: historical trend tag {tag_info.name!r} is not bound "
                "to a data log; bind it with history.write_data_logs first"
            )
    elif spec.data_log is not None:
        raise HmiprojTrendError(
            f"{where}: data_log is only valid for trend_type='data_log'"
        )

    values: dict[str, Any] = {
        "Name": name,
        "Display": display,
        "LineType": line_type,
        "BarWidth": bar_width,
        "Samples": samples,
        "DisplayLimitLine": 1 if spec.display_limit_line else 0,
        "TrendType": trend_type,
        "TrendTag": tag_info.id,
        "Side": side,
        "ForegroundColor": color,
        "UpperLimitColor": upper_color,
        "LowerLimitColor": lower_color,
        "UncertainStatusColor": uncertain_color,
        "TrendViewId": view_id,
        "Pulse": pulse,
        "TrendRequest": request_id,
        "TrendTransfer1": transfer_id,
        "TrendBuffer2": -1,
        "TrendTransfer2": -1,
        "Bit": trigger_bit,
        "SelectTrendBuffer2": 0,
        "RecordEntry": record_entry,
        "ArrayCount": array_count,
        "ScreenNumber": screen_id,
    }
    return _PreparedChannel(values=values, view_id=view_id, screen_id=screen_id)


def _link_blob(
    blob: bytes,
    *,
    view_id: int,
    screen_id: int,
    information: str,
) -> bytes:
    """Rewrite ``trendId``/``trendInfomation`` in a ``TrendView`` Data stream."""

    props = parse_property_stream(bytes(blob), qt_major=4)
    pieces = [encode_property_stream([prop], qt_major=4) for prop in props]
    if b"".join(pieces) != bytes(blob):
        raise HmiprojTrendError(
            f"TrendView {view_id} property stream is not byte-exact; refusing "
            "to rewrite trendId/trendInfomation"
        )
    counts = {
        key: sum(1 for prop in props if prop.key == key)
        for key in ("trendId", "trendInfomation")
    }
    for key, count in counts.items():
        if count > 1:
            raise HmiprojTrendError(
                f"TrendView {view_id} carries {count} {key!r} properties"
            )
    if not any(counts.values()):
        raise HmiprojTrendError(
            f"TrendView {view_id} has neither trendId nor trendInfomation"
        )
    rewritten: list[WidgetProperty] = []
    replaced: set[str] = set()
    for prop in props:
        if prop.key == "trendId":
            if prop.qtype != 25:
                raise HmiprojTrendError(
                    f"TrendView {view_id}: trendId has QMetaType {prop.qtype}, "
                    "expected 25 (QPoint)"
                )
            rewritten.append(
                WidgetProperty(
                    key="trendId", qtype=25, is_null=0,
                    value=(int(screen_id), int(view_id)),
                )
            )
            replaced.add("trendId")
        elif prop.key == "trendInfomation":
            if prop.qtype != 10:
                raise HmiprojTrendError(
                    f"TrendView {view_id}: trendInfomation has QMetaType "
                    f"{prop.qtype}, expected 10 (QString)"
                )
            rewritten.append(
                WidgetProperty(
                    key="trendInfomation", qtype=10, is_null=0,
                    value=str(information),
                )
            )
            replaced.add("trendInfomation")
        else:
            rewritten.append(prop)
    new_pieces = [encode_property_stream([prop], qt_major=4) for prop in rewritten]
    for index, prop in enumerate(props):
        if prop.key not in replaced and pieces[index] != new_pieces[index]:
            raise HmiprojTrendError(
                f"TrendView {view_id}: unmodified property {prop.key!r} changed "
                "during re-encode"
            )
    return b"".join(new_pieces)


def _screen_link_blob(
    con: Any,
    *,
    view_id: int,
    screen_id: int,
    information: str,
) -> bytes | None:
    if not table_exists(con, "Screen"):
        return None
    row = con.execute(
        'SELECT Data FROM "Screen" WHERE Id = ?', (int(view_id),)
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return _link_blob(
        bytes(row[0]),
        view_id=int(view_id),
        screen_id=int(screen_id),
        information=information,
    )


def _insert_row(con: Any, values: dict[str, Any], columns: set[str]) -> None:
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f'INSERT INTO "Trends" ({names}) VALUES ({placeholders})',
        tuple(usable.values()),
    )


def _update_row(
    con: Any,
    row_id: int,
    view_id: int,
    values: dict[str, Any],
    columns: set[str],
) -> None:
    usable = {
        key: value
        for key, value in values.items()
        if key in columns and key != "Id" and key != "TrendViewId"
    }
    assignments = ", ".join(f"{quote_identifier(key)} = ?" for key in usable)
    con.execute(
        f'UPDATE "Trends" SET {assignments} '
        "WHERE TrendViewId = ? AND Id = ?",
        tuple(usable.values()) + (int(view_id), int(row_id)),
    )


def read_trends(
    con: Any,
    *,
    trend_view_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return ``Trends`` rows as column-keyed dicts, ordered by view then id."""

    if not table_exists(con, "Trends"):
        return []
    columns = table_columns(con, "Trends")
    if trend_view_id is None:
        rows = con.execute(
            'SELECT * FROM "Trends" ORDER BY TrendViewId, Id'
        ).fetchall()
    else:
        view_id = _positive_int(trend_view_id, "trend_view_id")
        rows = con.execute(
            'SELECT * FROM "Trends" WHERE TrendViewId = ? ORDER BY Id',
            (view_id,),
        ).fetchall()
    return [dict(zip(columns, row)) for row in rows]


def write_trends(
    con: Any,
    channels: Iterable[TrendChannelSpec | dict[str, Any]],
    *,
    tag_ids: dict[str, int] | None = None,
    data_log_ids: dict[str, int] | None = None,
    screen_ids: dict[str, int] | None = None,
    replace_view: bool = False,
) -> list[tuple[int, int]]:
    """Insert or update trend channels; return ``[(TrendViewId, Id), ...]``.

    Every channel is resolved and validated before the first row is written,
    so an invalid channel never leaves a partially written view.  With
    ``replace_view=True`` all rows of every touched view are replaced; with
    the default the rows are matched by ``(TrendViewId, Name)`` and keep their
    ids.  The linked ``TrendView`` widget's ``Screen.Data`` is rewritten to
    carry the final ``trendId``/``trendInfomation`` values.
    """

    if not table_exists(con, "Trends"):
        raise HmiprojTrendError("the project has no 'Trends' table")
    if isinstance(channels, (str, bytes)) or not isinstance(channels, AbcIterable):
        raise HmiprojTrendError("channels must be a list of trend channel specs")
    prepared: list[_PreparedChannel] = []
    seen: set[tuple[int, str]] = set()
    for index, item in enumerate(channels):
        spec = TrendChannelSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, TrendChannelSpec):
            raise HmiprojTrendError(
                f"trend_channels[{index}] must be TrendChannelSpec or dict "
                f"(got {type(item).__name__})"
            )
        channel = _prepare_channel(
            con,
            spec,
            tag_ids=tag_ids,
            data_log_ids=data_log_ids,
            screen_ids=screen_ids,
            index=index,
        )
        key = (channel.view_id, channel.values["Name"])
        if key in seen:
            raise HmiprojTrendError(
                f"duplicate trend channel {channel.values['Name']!r} on view "
                f"{channel.view_id}"
            )
        seen.add(key)
        prepared.append(channel)
    if not prepared:
        return []

    columns = set(table_columns(con, "Trends"))
    views = sorted({item.view_id for item in prepared})
    existing: dict[tuple[int, str], int] = {}
    existing_rows: dict[int, dict[int, str]] = {view: {} for view in views}
    for view in views:
        if replace_view:
            continue
        rows = con.execute(
            'SELECT Id, Name FROM "Trends" WHERE TrendViewId = ? ORDER BY Id',
            (view,),
        ).fetchall()
        for row_id, name in rows:
            if name is None:
                continue
            key = (view, str(name))
            existing.setdefault(key, int(row_id))
            existing_rows[view].setdefault(int(row_id), str(name))

    base_row = con.execute(
        'SELECT COALESCE(MAX(Id), 0) FROM "Trends"'
    ).fetchone()
    next_id = int(base_row[0] or 0) + 1
    assignments: list[tuple[_PreparedChannel, int]] = []
    for item in prepared:
        key = (item.view_id, item.values["Name"])
        row_id = existing.get(key)
        if row_id is None:
            row_id = next_id
            next_id += 1
        assignments.append((item, row_id))

    final_rows: dict[int, dict[int, str]] = {view: {} for view in views}
    for view in views:
        if not replace_view:
            final_rows[view].update(existing_rows[view])
    for item, row_id in assignments:
        final_rows[item.view_id][row_id] = item.values["Name"]

    link_blobs: dict[int, bytes] = {}
    for view in views:
        screen_id = next(
            item.screen_id for item in prepared if item.view_id == view
        )
        ordered = sorted(final_rows[view].items())
        information = ";".join(f"{name},{row_id}" for row_id, name in ordered)
        blob = _screen_link_blob(
            con,
            view_id=view,
            screen_id=screen_id,
            information=information,
        )
        if blob is not None:
            link_blobs[view] = blob

    if replace_view:
        for view in views:
            con.execute(
                'DELETE FROM "Trends" WHERE TrendViewId = ?', (view,)
            )
    results: list[tuple[int, int]] = []
    for item, row_id in assignments:
        key = (item.view_id, item.values["Name"])
        if not replace_view and key in existing:
            _update_row(
                con, row_id, item.view_id, item.values, columns
            )
        else:
            payload = dict(item.values)
            payload["Id"] = row_id
            _insert_row(con, payload, columns)
        results.append((item.view_id, row_id))
    for view, blob in link_blobs.items():
        con.execute(
            'UPDATE "Screen" SET Data = ? WHERE Id = ?',
            (blob, int(view)),
        )
    return results


def write_trends_to_hmiproj(
    src: str | Path,
    out: str | Path,
    channels: Iterable[TrendChannelSpec | dict[str, Any]],
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
    tag_ids: dict[str, int] | None = None,
    data_log_ids: dict[str, int] | None = None,
    screen_ids: dict[str, int] | None = None,
    replace_view: bool = False,
) -> list[tuple[int, int]]:
    """Write trend channels into an encrypted copy of ``src`` at ``out``."""

    channel_items = list(channels)
    if not channel_items:
        raise HmiprojTrendError("write_trends_to_hmiproj needs at least one channel")
    effective_codec = codec or NativeSqliteCodec()
    with effective_codec.open_working_db(
        Path(src), out=Path(out), write=True, force=force
    ) as con:
        return write_trends(
            con,
            channel_items,
            tag_ids=tag_ids,
            data_log_ids=data_log_ids,
            screen_ids=screen_ids,
            replace_view=replace_view,
        )


__all__ = [
    "BAR_WIDTH_FOR_BARS",
    "BAR_WIDTH_FOR_OTHERS",
    "DISPLAY_MODES",
    "LINE_TYPES",
    "NUMERIC_TAG_DATA_TYPE_CODES",
    "SIDES",
    "TREND_TYPES",
    "HmiprojTrendError",
    "TrendChannelSpec",
    "read_trends",
    "resolve_trend_view",
    "write_trends",
    "write_trends_to_hmiproj",
]