"""InoTouchPad physical-device catalog (model -> screen resolution).

The vendor ships the authoritative model list as plain XML inside the
InoTouchPad installation directory::

    <vendor_dir>/UnifiedDevices/PhysicalDevices/deviceType.xml

This module parses that file at runtime instead of hard-coding model names, so
new ITP releases and locally installed device packs are picked up without a
code change.  The catalog answers three questions:

* Which models exist, and which resolution does each use?
* Which models match a requested canvas (landscape or rotated)?
* Which models are plausible candidates for a source image of a given size?

The catalog intentionally does **not** guess the internal ``DeviceType`` enum
value.  That value is stored in ``.hmiproj`` metadata and is only calibrated
for the three resolutions the rebuild engine already knows about
(:data:`RESOLUTION_DEVICE_TYPE_DEFAULTS`).  Callers must pass an explicit
``device_type`` when an exact model must be written.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import xml.etree.ElementTree as ET

from .codec import discover_vendor_dirs


#: Relative location of the vendor device catalog inside an ITP install.
DEVICE_CATALOG_REL = Path("UnifiedDevices") / "PhysicalDevices" / "deviceType.xml"

#: Calibrated resolution -> ``ScreenList.Id=-1`` ``DeviceType`` values.
#: Only these three pairs are verified; other resolutions must keep the base
#: project's ``DeviceType`` or receive an explicit ``device_type``.
RESOLUTION_DEVICE_TYPE_DEFAULTS: dict[tuple[int, int], int] = {
    (800, 480): 2,
    (1024, 768): 10,
    (1920, 1080): 5,
}


@dataclass(slots=True, frozen=True)
class DeviceModel:
    """One physical device type from ``deviceType.xml``."""

    name: str
    series: str
    width: int
    height: int

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def rotated_resolution(self) -> str:
        return f"{self.height}x{self.width}"

    def matches(self, width: int, height: int, *, is_rotate: bool = False) -> bool:
        expected = (self.height, self.width) if is_rotate else (self.width, self.height)
        return expected == (int(width), int(height))

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "series": self.series,
            "width": self.width,
            "height": self.height,
            "resolution": self.resolution,
            "rotated_resolution": self.rotated_resolution,
        }


@dataclass(slots=True)
class DeviceCatalog:
    """Parsed vendor device catalog plus any read/parse diagnostics."""

    models: list[DeviceModel] = field(default_factory=list)
    source: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.models)

    @property
    def series(self) -> list[str]:
        seen: list[str] = []
        for model in self.models:
            if model.series not in seen:
                seen.append(model.series)
        return seen

    def find(self, name: str) -> DeviceModel | None:
        needle = str(name or "").strip().casefold()
        if not needle:
            return None
        return next((m for m in self.models if m.name.casefold() == needle), None)

    def candidates_for(
        self,
        width: int,
        height: int,
        *,
        is_rotate: bool = False,
        series: str | None = None,
    ) -> list[DeviceModel]:
        series_key = str(series or "").strip().casefold()
        return [
            model
            for model in self.models
            if model.matches(width, height, is_rotate=is_rotate)
            and (not series_key or model.series.casefold() == series_key)
        ]

    def filter(
        self,
        *,
        series: str | None = None,
        resolution: str | None = None,
        query: str | None = None,
    ) -> list[DeviceModel]:
        """Filter models by series, resolution (base or rotated), and name substring."""

        series_key = str(series or "").strip().casefold()
        query_key = str(query or "").strip().casefold()
        size = parse_resolution(resolution) if resolution else None
        out: list[DeviceModel] = []
        for model in self.models:
            if series_key and model.series.casefold() != series_key:
                continue
            if size is not None and not (
                (model.width, model.height) == size
                or (model.height, model.width) == size
            ):
                continue
            if query_key and query_key not in model.name.casefold():
                continue
            out.append(model)
        return out

    def to_dict(self, models: list[DeviceModel] | None = None) -> dict[str, object]:
        selected = list(self.models if models is None else models)
        groups: dict[str, list[str]] = {}
        for model in selected:
            groups.setdefault(model.series, []).append(model.name)
        return {
            "source": self.source,
            "count": len(selected),
            "series": list(groups),
            "groups": groups,
            "models": [model.to_dict() for model in selected],
            "resolution_device_type_defaults": {
                f"{width}x{height}": value
                for (width, height), value in sorted(RESOLUTION_DEVICE_TYPE_DEFAULTS.items())
            },
            "warnings": list(self.warnings),
        }


def parse_resolution(value: str | None) -> tuple[int, int] | None:
    """Parse ``"1024x768"`` (also ``1024X768``) into ``(1024, 768)``."""

    text = str(value or "").strip().lower().replace("×", "x")
    if not text:
        return None
    parts = text.split("x")
    if len(parts) != 2:
        return None
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def discover_device_catalog_path(vendor_dir: str | Path | None = None) -> Path | None:
    """Return the first existing ``deviceType.xml`` under the installed ITP dirs."""

    roots: list[Path] = []
    if vendor_dir is not None:
        roots.append(Path(vendor_dir))
    else:
        roots.extend(discover_vendor_dirs())
    for root in roots:
        candidate = Path(root) / DEVICE_CATALOG_REL
        if candidate.is_file():
            return candidate
    return None


def load_device_catalog(
    path: str | Path | None = None,
    *,
    vendor_dir: str | Path | None = None,
) -> DeviceCatalog:
    """Parse the vendor device catalog.

    A missing or malformed file is reported as an empty catalog with a warning
    instead of raising: offline rebuilds must keep working on machines without
    a local InoTouchPad installation.
    """

    target = Path(path) if path is not None else discover_device_catalog_path(vendor_dir)
    if target is None:
        return DeviceCatalog(
            models=[],
            source=None,
            warnings=[
                "InoTouchPad device catalog not found "
                "(expected <vendor_dir>/UnifiedDevices/PhysicalDevices/deviceType.xml)."
            ],
        )
    if not target.is_file():
        return DeviceCatalog(
            models=[],
            source=str(target),
            warnings=[f"InoTouchPad device catalog not found: {target}"],
        )
    try:
        text = target.read_text(encoding="utf-8-sig")
        root = ET.fromstring(text)
    except Exception as exc:  # noqa: BLE001 - report vendor-file problems
        return DeviceCatalog(
            models=[],
            source=str(target),
            warnings=[f"InoTouchPad device catalog cannot be parsed: {target}: {exc}"],
        )

    warnings: list[str] = []
    parent = {child: node for node in root.iter() for child in node}
    models: list[DeviceModel] = []
    seen: dict[str, DeviceModel] = {}
    for info in root.iter("Info"):
        name = (info.findtext("DeviceTypeName") or "").strip()
        raw_size = (info.findtext("ScreenSize") or "").strip()
        if not name:
            continue
        size = parse_resolution(raw_size)
        if size is None:
            warnings.append(f"device {name!r} has unsupported ScreenSize {raw_size!r}; skipped")
            continue
        series = _series_of(info, parent, root)
        model = DeviceModel(name=name, series=series, width=size[0], height=size[1])
        previous = seen.get(model.name.casefold())
        if previous is not None:
            if (previous.width, previous.height) != (model.width, model.height):
                warnings.append(
                    f"device {model.name!r} appears twice with different resolutions "
                    f"({previous.resolution} vs {model.resolution}); keeping the first"
                )
            continue
        seen[model.name.casefold()] = model
        models.append(model)

    if not models:
        warnings.append(f"InoTouchPad device catalog contains no usable models: {target}")
    return DeviceCatalog(models=models, source=str(target), warnings=warnings)


def _series_of(
    info: ET.Element,
    parent: dict[ET.Element, ET.Element],
    root: ET.Element,
) -> str:
    node = parent.get(info)
    while node is not None and node is not root:
        if node.tag not in ("context", "Info"):
            return node.tag
        node = parent.get(node)
    return "unknown"


def device_type_for_resolution(
    width: int,
    height: int,
    *,
    is_rotate: bool = False,
) -> int | None:
    """Return the calibrated ``DeviceType`` default for a canvas, if known."""

    if is_rotate:
        return None
    return RESOLUTION_DEVICE_TYPE_DEFAULTS.get((int(width), int(height)))