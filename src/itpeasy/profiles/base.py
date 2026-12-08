"""Base abstractions for versioned ITP protocol profiles."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from itpeasy.qt.datastream import QVariantValue, WidgetProperty


@dataclass(slots=True)
class ClipboardXmlMeta:
    project: str | None
    uid: str | None
    version: str | None
    child_versions: dict[str, str] = field(default_factory=dict)
    raw_xml: str = ""


@dataclass(slots=True)
class WidgetBlock:
    """Single widget inside `InoTouchPad/Screen/copy` Block #1."""

    props: list[WidgetProperty]

    def prop_map(self) -> dict[str, Any]:
        return {p.key: p.value for p in self.props}

    @property
    def class_name(self) -> str:
        val = self.prop_map().get("className")
        return str(val) if val is not None else "Unknown"

    @property
    def item_id(self) -> int | None:
        val = self.prop_map().get("id")
        return int(val) if val is not None else None

    @property
    def object_name(self) -> str:
        val = self.prop_map().get("objectName")
        return str(val) if val is not None else ""


def split_widget_blocks(props: list[WidgetProperty]) -> list[WidgetBlock]:
    """Split a flat Block #1 property stream into per-widget blocks keyed by `className`."""
    if not props:
        return []
    blocks: list[WidgetBlock] = []
    current: list[WidgetProperty] = []
    for prop in props:
        if prop.key == "className" and current:
            blocks.append(WidgetBlock(props=current))
            current = [prop]
        else:
            current.append(prop)
    if current:
        blocks.append(WidgetBlock(props=current))
    return blocks


@dataclass(slots=True)
class ScreenEvent:
    """Single event row in the `InoTouchPad/Screen/copy` header event table.

    ``args_expr`` is ``None`` for a native SQL-NULL Args payload.  The clipboard
    table is a Qt ``QStringList``, which can still distinguish a null QString
    (``0xFFFFFFFF`` length prefix) from an empty string (zero length), so the
    encoder preserves the NULL instead of normalizing it to ``""`` or ``"()"``.
    ITP's acceptance of a null QString in this row has not yet been verified on
    the desktop; see ``docs/re/phase-28-paste-screen-events.md``.
    """

    event_id: str
    sender_id: int
    signal: str
    function_name: str
    args_expr: str | None

    def to_string_list(self) -> list[str | None]:
        return [
            str(self.event_id),
            str(self.sender_id),
            str(self.signal),
            str(self.function_name),
            None if self.args_expr is None else str(self.args_expr),
        ]

    @classmethod
    def from_string_list(cls, items: list[str | None]) -> "ScreenEvent":
        if len(items) < 5:
            raise ValueError(
                f"Expected at least 5 items in ScreenEvent QStringList, got {len(items)}: {items!r}"
            )
        return cls(
            event_id=str(items[0] or ""),
            sender_id=int(items[1] or 0),
            signal=str(items[2] or ""),
            function_name=str(items[3] or ""),
            # Keep a null QString as SQL NULL; an empty string stays distinct.
            args_expr=None if items[4] is None else str(items[4]),
        )


@dataclass(slots=True)
class ParsedScreenCopy:
    header_raw: bytes
    item_id: int
    widgets: list[WidgetBlock]
    block1_is_null: int
    block2: QVariantValue
    block3: QVariantValue
    block4: QVariantValue
    xml_meta: ClipboardXmlMeta | None
    tail_raw: bytes
    canvas_width: float | None = None
    canvas_height: float | None = None
    tail_reserved: int | None = None
    tail_pid: int | None = None
    events: list[ScreenEvent] = field(default_factory=list)
    extra_header_rows: list[list[str | None]] = field(default_factory=list)

    @property
    def widget_props(self) -> list[WidgetProperty]:
        """Flattened property list across all widgets (backward compatible with single-widget code)."""
        flat: list[WidgetProperty] = []
        for w in self.widgets:
            flat.extend(w.props)
        return flat

    def prop_map(self) -> dict[str, Any]:
        """Return property map for the first widget (backward compatible)."""
        if not self.widgets:
            return {}
        return self.widgets[0].prop_map()


@dataclass(slots=True)
class ProfileManifest:
    version_id: str
    family_patterns: list[str]
    status: str
    qt_major: int
    clipboard_formats: dict[str, str]
    xml_meta: dict[str, Any]
    framing: dict[str, Any]
    window_hints: dict[str, Any]
    supported_widgets: list[str]
    profile_dir: Path

    @classmethod
    def from_json_file(cls, path: Path) -> "ProfileManifest":
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            version_id=data["version_id"],
            family_patterns=list(data.get("family_patterns", [])),
            status=data.get("status", "experimental"),
            qt_major=int(data.get("qt_major", 5)),
            clipboard_formats=dict(data.get("clipboard_formats", {})),
            xml_meta=dict(data.get("xml_meta", {})),
            framing=dict(data.get("framing", {})),
            window_hints=dict(data.get("window_hints", {})),
            supported_widgets=list(data.get("supported_widgets", [])),
            profile_dir=path.parent,
        )


def parse_clipboard_xml(xml_bytes: bytes) -> ClipboardXmlMeta | None:
    """Parse `<ClipBoard Project=... UID=... Version=...>` XML payload."""
    try:
        text = xml_bytes.decode("utf-8", errors="strict").strip("\x00\r\n\t ")
    except UnicodeDecodeError:
        return None
    if not text.startswith("<ClipBoard"):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    children: dict[str, str] = {}
    for child in root:
        ver = child.attrib.get("Ver")
        if ver is not None:
            children[child.tag] = ver

    return ClipboardXmlMeta(
        project=root.attrib.get("Project"),
        uid=root.attrib.get("UID"),
        version=root.attrib.get("Version"),
        child_versions=children,
        raw_xml=text,
    )


def scan_clipboard_xml(raw_bytes: bytes) -> ClipboardXmlMeta | None:
    """Fallback scanner that locates `<ClipBoard ...>...</ClipBoard>` anywhere in a byte stream."""
    start = raw_bytes.find(b"<ClipBoard")
    if start < 0:
        return None
    end_tag = b"</ClipBoard>"
    end = raw_bytes.find(end_tag, start)
    if end < 0:
        return None
    return parse_clipboard_xml(raw_bytes[start : end + len(end_tag)])


class BaseProfileAdapter(ABC):
    def __init__(self, manifest: ProfileManifest) -> None:
        self.manifest = manifest

    @abstractmethod
    def parse_screen_copy(self, data: bytes) -> ParsedScreenCopy:
        """Decode `InoTouchPad/Screen/copy` binary stream."""

    @abstractmethod
    def encode_screen_copy(self, parsed: ParsedScreenCopy) -> bytes:
        """Encode `ParsedScreenCopy` back into `InoTouchPad/Screen/copy` bytes."""

    @abstractmethod
    def parse_copy_info(self, data: bytes) -> dict[str, QVariantValue]:
        """Decode `InoTouchPad/ScreenContents/copyInfo` QVariantMap."""

    @abstractmethod
    def build_pure_ui_clipboard(
        self,
        widgets: list[WidgetBlock],
        *,
        project_name: str = "itpeasy_project",
        canvas_width: float = 1024.0,
        canvas_height: float = 768.0,
        pid: int = 10000,
        uid: int = 1000,
        **kwargs: Any,
    ) -> list[tuple[str, bytes]]:
        """Compile one or more pure-UI widgets into all 4 ITP clipboard format payloads from scratch."""

    def build_whole_screen_clipboard(
        self,
        widgets: list[WidgetBlock],
        *,
        screen_name: str = "画面",
        screen_id: int = 100,
        bg_color: str = "#F0F0F0",
        project_name: str = "itpeasy_project",
        canvas_width: float = 1024.0,
        canvas_height: float = 768.0,
        pid: int = 10000,
        uid: int = 1000,
        **kwargs: Any,
    ) -> list[tuple[str, bytes]]:
        """Compile a whole-screen payload for pasting via the ITP Project Tree."""
        raise NotImplementedError(
            f"{type(self).__name__} does not implement build_whole_screen_clipboard"
        )

    def load_widget_catalog(self) -> dict[str, Any]:
        """Load the profile's hand-authored widget catalog JSON (empty dict if absent)."""
        return {}

    def load_class_properties(self) -> dict[str, Any]:
        """Load the profile's recovered class-property schema JSON (empty dict if absent)."""
        return {}

    def load_native_templates(self) -> dict[str, Any]:
        """Load the profile's captured native widget templates JSON (empty dict if absent)."""
        return {}

    def load_unsafe_classes(self) -> dict[str, Any]:
        """Load the profile's context-dependent unsafe widget metadata JSON (empty dict if absent)."""
        return {}
