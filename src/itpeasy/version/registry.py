"""Profile discovery and strict-by-default version routing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import fnmatch
import importlib
from pathlib import Path

from itpeasy.profiles.base import BaseProfileAdapter, ProfileManifest


class ResolutionStatus(str, Enum):
    EXACT = "exact"
    FAMILY_FALLBACK = "family_fallback"
    FORCED = "forced"
    UNSUPPORTED = "unsupported"


@dataclass(slots=True)
class ProfileResolution:
    status: ResolutionStatus
    detected_version: str | None
    manifest: ProfileManifest | None
    adapter: BaseProfileAdapter | None
    warning: str | None = None
    error: str | None = None

    @property
    def is_usable(self) -> bool:
        return self.adapter is not None and self.status != ResolutionStatus.UNSUPPORTED


class ProfileRegistry:
    """Loads versioned profile manifests under `profiles/` and routes target ITP versions."""

    def __init__(self, profiles_root: Path | None = None) -> None:
        if profiles_root is None:
            profiles_root = Path(__file__).resolve().parent.parent / "profiles"
        self.profiles_root = profiles_root
        self._manifests: dict[str, ProfileManifest] = {}
        self._load_all()

    def _load_all(self) -> None:
        if not self.profiles_root.is_dir():
            return
        for manifest_path in sorted(self.profiles_root.glob("*/manifest.json")):
            manifest = ProfileManifest.from_json_file(manifest_path)
            self._manifests[manifest.version_id] = manifest

    def list_versions(self) -> list[str]:
        return sorted(self._manifests.keys())

    def get_manifest(self, version_id: str) -> ProfileManifest | None:
        return self._manifests.get(version_id)

    def _build_adapter(self, manifest: ProfileManifest) -> BaseProfileAdapter:
        adapter_file = manifest.profile_dir / "adapter.py"
        if adapter_file.exists():
            mod_name = f"itpeasy.profiles.{manifest.profile_dir.name}.adapter"
            try:
                mod = importlib.import_module(mod_name)
                adapter_cls = getattr(mod, "ADAPTER_CLASS", None)
                if adapter_cls is not None:
                    return adapter_cls(manifest)
            except ImportError:
                pass
        # Default fallback adapter for configuration-only minor/Level-A profiles
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter

        return V1R7C03SPC2Adapter(manifest)

    def resolve(
        self,
        detected_version: str | None,
        *,
        force_profile: str | None = None,
    ) -> ProfileResolution:
        if force_profile:
            manifest = self._manifests.get(force_profile)
            if manifest is None:
                return ProfileResolution(
                    status=ResolutionStatus.UNSUPPORTED,
                    detected_version=detected_version,
                    manifest=None,
                    adapter=None,
                    error=(
                        f"Forced profile {force_profile!r} not found. "
                        f"Available profiles: {self.list_versions()}"
                    ),
                )
            return ProfileResolution(
                status=ResolutionStatus.FORCED,
                detected_version=detected_version,
                manifest=manifest,
                adapter=self._build_adapter(manifest),
                warning=(
                    f"Force-using profile {force_profile!r} for detected version "
                    f"{detected_version!r}. Verify output carefully in ITP."
                ),
            )

        if not detected_version:
            return ProfileResolution(
                status=ResolutionStatus.UNSUPPORTED,
                detected_version=None,
                manifest=None,
                adapter=None,
                error=(
                    "Unable to detect ITP version from clipboard, registry, or environment. "
                    "Copy any widget in ITP and retry, set ITP_TARGET_VERSION, or pass force_profile."
                ),
            )

        # 1. Exact version match
        if detected_version in self._manifests:
            manifest = self._manifests[detected_version]
            return ProfileResolution(
                status=ResolutionStatus.EXACT,
                detected_version=detected_version,
                manifest=manifest,
                adapter=self._build_adapter(manifest),
            )

        # 2. Family pattern match (e.g. V1R7C03SPC5 -> V1R7C03*)
        for manifest in self._manifests.values():
            for pattern in manifest.family_patterns:
                if fnmatch.fnmatchcase(detected_version.upper(), pattern.upper()):
                    return ProfileResolution(
                        status=ResolutionStatus.FAMILY_FALLBACK,
                        detected_version=detected_version,
                        manifest=manifest,
                        adapter=self._build_adapter(manifest),
                        warning=(
                            f"Exact profile for {detected_version!r} not found; falling back to "
                            f"family baseline {manifest.version_id!r} (matched {pattern!r}). "
                            "Call MCP tool `itp_probe_clipboard_version` to verify compatibility."
                        ),
                    )

        # 3. Unknown major/minor version -> Strict-by-Default reject
        return ProfileResolution(
            status=ResolutionStatus.UNSUPPORTED,
            detected_version=detected_version,
            manifest=None,
            adapter=None,
            error=(
                f"Unsupported ITP version {detected_version!r} (known: {self.list_versions()}). "
                "Refusing to write potentially incompatible binary data. "
                "Copy a sample widget in ITP and call MCP tool `itp_probe_clipboard_version` first."
            ),
        )
