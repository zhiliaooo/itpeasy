"""Clipboard protocol probe & compatibility diff against baseline ITP profiles."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from itpeasy.profiles.base import ClipboardXmlMeta, scan_clipboard_xml
from itpeasy.version.registry import ProfileRegistry


class ProbeLevel(str, Enum):
    MATCH_EXACT = "MATCH_EXACT"
    LEVEL_A_VERSION_ONLY = "LEVEL_A_VERSION_ONLY"
    LEVEL_B_SCHEMA_DIFF = "LEVEL_B_SCHEMA_DIFF"
    LEVEL_C_FRAMING_BREAKING = "LEVEL_C_FRAMING_BREAKING"


@dataclass(slots=True)
class ProbeReport:
    level: ProbeLevel
    baseline_version: str
    detected_version: str | None
    project_name: str | None
    present_itp_formats: list[str]
    missing_expected_formats: list[str]
    extra_itp_formats: list[str]
    header_hex: str | None
    magic_prefix_matched: bool
    xml_meta: dict[str, Any] | None
    roundtrip_ok: bool
    widget_class_name: str | None = None
    property_count: int | None = None
    canvas_size: tuple[float, float] | None = None
    parse_error: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["level"] = self.level.value
        return d


def probe_payloads(
    formats: dict[str, bytes],
    *,
    baseline_version: str = "V1R7C03SPC2",
    registry: ProfileRegistry | None = None,
) -> ProbeReport:
    """Analyze captured ITP clipboard payloads and classify compatibility vs baseline profile."""
    registry = registry or ProfileRegistry()
    res = registry.resolve(baseline_version, force_profile=baseline_version)
    if res.manifest is None or res.adapter is None:
        raise ValueError(f"Baseline profile {baseline_version!r} could not be loaded.")

    manifest = res.manifest
    adapter = res.adapter
    expected_formats = set(manifest.clipboard_formats.values())
    present_itp = sorted(k for k in formats if k.startswith("InoTouchPad/"))
    missing = sorted(expected_formats - set(present_itp))
    extra = sorted(set(present_itp) - expected_formats)

    project_name = None
    proj_fmt = manifest.clipboard_formats["project_name"]
    if proj_fmt in formats:
        project_name = formats[proj_fmt].decode("utf-8", errors="replace").strip("\x00")

    copy_fmt = manifest.clipboard_formats["screen_copy"]
    screen_copy = formats.get(copy_fmt)
    if screen_copy is None:
        return ProbeReport(
            level=ProbeLevel.LEVEL_C_FRAMING_BREAKING,
            baseline_version=baseline_version,
            detected_version=None,
            project_name=project_name,
            present_itp_formats=present_itp,
            missing_expected_formats=missing,
            extra_itp_formats=extra,
            header_hex=None,
            magic_prefix_matched=False,
            xml_meta=None,
            roundtrip_ok=False,
            parse_error=f"Missing required format {copy_fmt!r}",
            notes=["Ensure you copied widget(s) inside an open InoTouchPad screen editor."],
        )

    header_size = int(manifest.framing.get("header_size", 28))
    header_hex = screen_copy[:header_size].hex(" ")
    expected_magic = manifest.framing.get("magic_prefix_hex", "").lower()
    magic_matched = screen_copy.hex().startswith(expected_magic) if expected_magic else True

    scanned_xml: ClipboardXmlMeta | None = scan_clipboard_xml(screen_copy)
    xml_dict = (
        {
            "project": scanned_xml.project,
            "uid": scanned_xml.uid,
            "version": scanned_xml.version,
            "child_versions": scanned_xml.child_versions,
        }
        if scanned_xml
        else None
    )
    detected_ver = scanned_xml.version if scanned_xml else None
    if scanned_xml and scanned_xml.project and not project_name:
        project_name = scanned_xml.project

    notes: list[str] = []
    if missing:
        notes.append(f"Missing expected clipboard formats: {missing}")
    if extra:
        notes.append(f"Additional ITP clipboard formats found: {extra}")
    if not magic_matched:
        notes.append(
            f"Header prefix differs from baseline {baseline_version} (expected {expected_magic})."
        )

    roundtrip_ok = False
    widget_class_name = None
    prop_count = None
    canvas_size = None
    parse_error = None

    try:
        parsed = adapter.parse_screen_copy(screen_copy)
        re_encoded = adapter.encode_screen_copy(parsed)
        roundtrip_ok = re_encoded == screen_copy
        prop_count = len(parsed.widget_props)
        prop_map = parsed.prop_map()
        widget_class_name = (
            str(prop_map["className"]) if "className" in prop_map else None
        )
        if parsed.canvas_width is not None and parsed.canvas_height is not None:
            canvas_size = (parsed.canvas_width, parsed.canvas_height)
        if not roundtrip_ok:
            notes.append("Parsed successfully, but re-encoded bytes differed from raw payload.")
    except Exception as exc:
        parse_error = str(exc)
        notes.append(f"Baseline parser failed: {exc}")

    # Classify compatibility level
    if parse_error is not None or not roundtrip_ok or not magic_matched or missing:
        level = ProbeLevel.LEVEL_C_FRAMING_BREAKING
        notes.append(
            "Framing or binary structure differs from baseline. Inspect dump offsets and create a "
            "custom adapter.py for this version or multi-widget format."
        )
    elif detected_ver == baseline_version:
        level = ProbeLevel.MATCH_EXACT
        notes.append(f"100% compatible with baseline {baseline_version} (lossless round-trip passed).")
    elif scanned_xml and scanned_xml.child_versions == manifest.xml_meta.get("child_versions"):
        level = ProbeLevel.LEVEL_A_VERSION_ONLY
        notes.append(
            f"Framing & lossless round-trip match {baseline_version}; only Version tag changed to "
            f"{detected_ver!r}. Safe to clone profile manifest for this version."
        )
    else:
        level = ProbeLevel.LEVEL_B_SCHEMA_DIFF
        notes.append(
            "Framing matches baseline, but XML child schema versions or widget metadata changed. "
            "Review diff before enabling auto-paste."
        )

    return ProbeReport(
        level=level,
        baseline_version=baseline_version,
        detected_version=detected_ver,
        project_name=project_name,
        present_itp_formats=present_itp,
        missing_expected_formats=missing,
        extra_itp_formats=extra,
        header_hex=header_hex,
        magic_prefix_matched=magic_matched,
        xml_meta=xml_dict,
        roundtrip_ok=roundtrip_ok,
        widget_class_name=widget_class_name,
        property_count=prop_count,
        canvas_size=canvas_size,
        parse_error=parse_error,
        notes=notes,
    )
