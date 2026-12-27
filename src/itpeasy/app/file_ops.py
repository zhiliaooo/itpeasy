"""Offline ``.hmiproj`` file-backend use cases shared by MCP and CLI."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from itpeasy.backend.capabilities import FILE_BACKEND, check_capabilities
from itpeasy.backend.facade import (
    HmiprojExporter,
    HmiprojProject,
    NativeSqliteCodec,
    apply_hmiproj_patch,
    rebuild_from_spec,
)
from itpeasy.backend.file import (
    EngineeringExportResult,
    apply_i18n_to_hmiproj,
    audit_i18n_completeness,
    export_engineering_data,
    export_i18n_from_hmiproj,
    read_alarm_logs,
    read_data_logs,
    read_mqtt_config,
    read_recipes,
    read_schedulers,
    read_scripts,
    read_trends,
    write_alarm_logs,
    write_data_logs,
    write_mqtt_topics,
    write_recipes,
    write_schedulers,
    write_scripts,
    write_trends,
)
from itpeasy.backend.file.codec import discover_default_base_project
from itpeasy.backend.file.append import append_to_hmiproj
from itpeasy.backend.file.connections import write_connections
from itpeasy.backend.file.patch import apply_patch_on_connection
from itpeasy.backend.file.tags import summarize_tags, write_tags
from itpeasy.dsl.models import ProjectSpec
from itpeasy.dsl.point_table import (
    merge_point_table_into_spec,
    parse_point_table,
)
from itpeasy.dsl.script_lint import lint_qtscript
from itpeasy.dsl.validator import validate_project
from itpeasy.runtime import (
    RUNTIME_DB_LOCKED,
    SimulatorStep,
    check_runtime_db_locks,
    compile_project_hidden,
    inspect_compile_artifacts,
    inspect_project_resources,
    is_bare_project_output,
    run_simulator_verification,
)

from .itp_preflight import attach_warning, check_itp_open
from .device_models import extract_project_device, read_project_device, validate_project_device
from .device_templates import resolve_device_template, resolve_device_type


def inspect_hmiproj(
    project_path: str | Path,
    *,
    include_tags: bool = True,
    tag_query: str | None = None,
    tag_offset: int = 0,
    tag_limit: int = 200,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Read summary metadata, all 5-kind screens, and the variable list (read-only).

    ``tags`` carries the total positive ``Tags`` count, the ``TagList`` group
    summary, and a paged name/item window.  ``tag_query`` accepts a short or
    full variable name (case-insensitive, unambiguous suffix match); matching
    items always report the project's full name plus ``group_id`` /
    ``group_name`` so a PLC variable imported as ``Application.HMI.<name>`` is
    discoverable by its short name.
    """

    path = Path(project_path)
    active_codec = codec if codec is not None else NativeSqliteCodec()
    info = active_codec.read_info(path)
    project = HmiprojProject(codec=active_codec, path=path)
    screens = project.list_screens()
    try:
        device = {"ok": True, **extract_project_device(project)}
    except Exception as exc:  # noqa: BLE001 - device inspection stays non-fatal
        device = {"ok": False, "error": str(exc)}

    tags_summary: dict[str, Any] | None = None
    if include_tags:
        try:
            with active_codec.open_working_db(path, write=False) as con:
                tags_summary = summarize_tags(
                    con,
                    query=tag_query,
                    offset=tag_offset,
                    limit=tag_limit,
                )
        except Exception as exc:  # noqa: BLE001 - info must stay readable
            tags_summary = {
                "error": str(exc),
                "count": 0,
                "returned": 0,
                "offset": 0,
                "limit": tag_limit,
                "truncated": False,
                "query": tag_query,
                "names": [],
                "items": [],
                "groups": [],
            }

    payload: dict[str, Any] = {
        "ok": True,
        "path": str(path),
        "info": info.to_dict(),
        "device": device,
        "screen_count": len(screens),
        "screens": [
            {
                "screen_list_id": s.screen_list_id,
                "name": s.name,
                "kind": str(s.kind),
                "folder_id": s.folder_id,
                "widget_count": s.widget_count,
                "visible": s.visible,
            }
            for s in screens
        ],
    }
    if tags_summary is not None:
        payload["tags_count"] = int(tags_summary.get("count", 0) or 0)
        payload["tags"] = tags_summary
    return payload


def export_hmiproj_spec(
    project_path: str | Path,
    *,
    out_spec_path: str | Path | None = None,
    screen_id: int | None = None,
    include_provenance: bool = True,
    include_spec: bool = True,
    include_engineering_data: bool = True,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Export an existing ``.hmiproj`` project (or one screen) into Canonical DSL JSON."""
    src = Path(project_path)
    active_codec = codec if codec is not None else NativeSqliteCodec()
    exporter = HmiprojExporter(codec=active_codec)

    eng_summary: dict[str, Any] | None = None
    eng: EngineeringExportResult | None = None
    if (
        screen_id is None
        and include_engineering_data
        and src.is_file()
        and hasattr(active_codec, "open_working_db")
    ):
        try:
            eng = export_engineering_data(src, codec=active_codec)
        except Exception as exc:  # noqa: BLE001 - keep screen export resilient
            eng_summary = {"error": str(exc)}

    # Join widget ``tagId`` to the variable names embedded in this spec.  Only
    # exported tags qualify: a widget bound to a row ``export_tags`` skipped
    # must not reference a name that is absent from ``tags[]``.
    tag_names_by_id: dict[int, str] | None = None
    if eng is not None:
        exported_names = {str(tag["name"]) for tag in eng.tags}
        tag_names_by_id = {
            tag_id: name
            for tag_id, name in exporter.read_tag_names(src).items()
            if name in exported_names
        }

    if screen_id is not None:
        result = exporter.export_screen(src, int(screen_id))
    else:
        result = exporter.export_project(src, tag_names_by_id=tag_names_by_id)

    if eng is not None:
        if isinstance(result.spec, dict):
            if eng.connections:
                result.spec["connections"] = list(eng.connections)
            if eng.tags:
                result.spec["tags"] = list(eng.tags)
            if eng.alarm_classes:
                result.spec["alarm_classes"] = list(eng.alarm_classes)
            if eng.alarms:
                result.spec["alarms"] = list(eng.alarms)
        eng_summary = {
            "stats": dict(eng.stats),
            "unsupported_connections": list(eng.unsupported_connections),
            "warnings": list(eng.warnings),
        }

    written_spec: str | None = None
    written_provenance: str | None = None
    if out_spec_path is not None:
        out_path = Path(out_spec_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(result.spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        written_spec = str(out_path)
        if include_provenance and result.provenance is not None:
            sidecar = Path(str(out_path) + ".provenance.json")
            sidecar.write_text(
                json.dumps(result.provenance, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            written_provenance = str(sidecar)

    payload: dict[str, Any] = {
        "ok": True,
        "mode": result.mode,
        "source": str(src),
        "spec_path": written_spec,
        "provenance_path": written_provenance,
        "report": result.report(),
    }
    if eng_summary is not None:
        payload["engineering_data"] = eng_summary
    if include_spec:
        payload["spec"] = result.spec
    return payload


def _parse_project_spec_for_gate(raw_spec: dict[str, Any]) -> ProjectSpec | None:
    """Convert raw ProjectSpec JSON into a model for capability checks when applicable."""
    if not isinstance(raw_spec, dict):
        return None
    if any(
        key in raw_spec
        for key in ("screens", "templates", "popups", "screen_in_screens", "keyboards")
    ):
        return ProjectSpec.from_dict(raw_spec)
    return None


def _normalize_output_project_name(raw: str | None) -> str | None:
    """Return a safe ``<name>.hmiproj`` file name, or ``None`` when unset."""

    candidate = str(raw or "").strip()
    if not candidate:
        return None
    if (
        "/" in candidate
        or "\\" in candidate
        or ".." in candidate
        or Path(candidate).name != candidate
    ):
        raise ValueError(f"project_name {raw!r} must be a plain file name")
    return candidate if candidate.lower().endswith(".hmiproj") else f"{candidate}.hmiproj"


def _source_empty_screen_names(
    path: Path, *, codec: NativeSqliteCodec | None = None
) -> set[str]:
    """Names of source-project screens that already carry zero widget rows."""

    if not path.is_file():
        return set()
    try:
        active_codec = codec if codec is not None else NativeSqliteCodec()
        with active_codec.open_working_db(path, write=False) as con:
            rows = con.execute(
                'SELECT sl."Name" FROM "ScreenList" sl WHERE sl."Id" > 0 '
                'AND NOT EXISTS (SELECT 1 FROM "Screen" s WHERE s."ScreenId" = sl."Id")'
            ).fetchall()
        return {str(row[0]) for row in rows if row and row[0]}
    except Exception:  # noqa: BLE001 - missing/corrupt source fails later in rebuild
        return set()


def _update_project_info_names(project_dir: Path, project_name: str) -> dict[str, Any]:
    """Retarget the copied sample ``projectInfo.xml`` at the new project name."""

    path = project_dir / "projectInfo.xml"
    if not path.is_file():
        return {"updated": False, "reason": "projectInfo.xml not present"}
    try:
        import xml.etree.ElementTree as ET

        text = path.read_text(encoding="utf-8-sig")
        root = ET.fromstring(text)
        changed = False
        for language in root.findall("Language"):
            name_node = language.find("projectName")
            if name_node is not None and (name_node.text or "") != project_name:
                name_node.text = project_name
                changed = True
            hint_node = language.find("projectHint")
            if hint_node is not None and (hint_node.text or ""):
                hint_node.text = ""
                changed = True
        if changed:
            path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
        return {"updated": changed, "path": str(path)}
    except Exception as exc:  # noqa: BLE001 - sample metadata is non-fatal
        return {"updated": False, "warning": f"projectInfo.xml not updated: {exc}"}


def rebuild_hmiproj_spec(
    spec: str | Path | dict[str, Any] | ProjectSpec,
    out_dir: str | Path,
    *,
    source_project: str | Path | None = None,
    base_project: str | Path | None = None,
    force: bool = False,
    allow_unsafe_widgets: bool = False,
    allow_partial: bool = False,
    align_z_value: bool = False,
    transaction_mode: str = "single",
    acknowledge_itp_open: bool = False,
    project_name: str | None = None,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Validate backend capabilities and rebuild an encrypted ``.hmiproj`` copy from DSL.

    ``spec`` may be a path to a spec JSON file, an in-memory ``dict``, or a
    :class:`ProjectSpec`.  When ``source_project`` is omitted (``--no-source``
    compiled rebuild), ``base_project`` is required.

    ``allow_partial`` defaults to ``False``: a source-mode rebuild whose spec
    does not list every base screen aborts before writing instead of silently
    clearing the unlisted screens.  Pass ``True`` to keep the legacy behaviour.
    """
    src_path = Path(source_project) if source_project is not None else None
    base_path = Path(base_project) if base_project is not None else None
    base_explicit = base_path is not None
    base_auto_discovered = False
    base_from_device_template = False
    device_report: dict[str, Any] | None = None
    device_template: dict[str, Any] | None = None

    raw_spec_dict: dict[str, Any] | None = None
    original_spec_path: Path | None = None
    tmp_dir_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if isinstance(spec, ProjectSpec):
            raw_spec_dict = spec.to_dict()
        elif isinstance(spec, dict):
            raw_spec_dict = dict(spec)
        else:
            original_spec_path = Path(spec)
            spec_path = original_spec_path
            if original_spec_path.is_file():
                raw_spec_dict = json.loads(original_spec_path.read_text(encoding="utf-8"))

        if raw_spec_dict is not None:
            model = str(raw_spec_dict.get("device_model") or "").strip()
            device_template = resolve_device_template(model) if model else None
            registered_device_type = (
                int(device_template["device_type"])
                if device_template is not None
                and isinstance(device_template.get("device_type"), int)
                and not isinstance(device_template.get("device_type"), bool)
                else (resolve_device_type(model) if model else None)
            )
            device_report = validate_project_device(
                raw_spec_dict,
                resolved_device_type=registered_device_type,
            )
            if device_report["errors"]:
                raise ValueError("; ".join(device_report["errors"]))
            explicit_device_type = raw_spec_dict.get("device_type")
            if (
                explicit_device_type is not None
                and registered_device_type is not None
                and int(explicit_device_type) != int(registered_device_type)
            ):
                raise ValueError(
                    f"device_type {explicit_device_type} conflicts with the registered "
                    f"template for {model!r} (DeviceType {registered_device_type})."
                )
            if model and explicit_device_type is None and registered_device_type is not None:
                raw_spec_dict["device_type"] = int(registered_device_type)
                device_report["warnings"].append(
                    f"device_type {registered_device_type} resolved from the registered "
                    f"device template for {model}."
                )
            if model and raw_spec_dict.get("device_type") is None:
                raise ValueError(
                    f"DEVICE_MODEL_NOT_CALIBRATED: device_model {model!r} has no registered "
                    "device template and no explicit device_type. Register a blank ITP project "
                    "with itp_register_device_template(model=..., project_path=...), or pass the "
                    "model's DeviceType integer explicitly."
                )
            if device_template is not None and src_path is None and not base_explicit:
                base_path = Path(device_template["template_project"])
                base_from_device_template = True
                base_auto_discovered = False
            elif device_template is not None and base_explicit:
                device_report["warnings"].append(
                    f"Registered template for {model} exists, but the explicit base_project wins; "
                    "only DeviceType was written, not the template's other model-specific settings."
                )
            if src_path is not None and (
                model or raw_spec_dict.get("device_type") is not None
            ):
                device_report["warnings"].append(
                    "Source-mode rebuild keeps the source project's metadata byte-for-byte; "
                    "device_model/device_type/is_rotate are not written."
                )

            tmp_dir_ctx = tempfile.TemporaryDirectory(prefix="itpeasy_spec_")
            spec_path = Path(tmp_dir_ctx.name) / "spec.json"
            spec_path.write_text(
                json.dumps(raw_spec_dict, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            if original_spec_path is not None:
                original_provenance = Path(str(original_spec_path) + ".provenance.json")
                if original_provenance.is_file():
                    shutil.copy2(
                        original_provenance,
                        Path(str(spec_path) + ".provenance.json"),
                    )

        if src_path is not None and str(project_name or "").strip():
            raise ValueError(
                "project_name is only supported for new-project rebuilds; "
                "source mode preserves the source project identity."
            )
        requested_project_name = str(project_name or "").strip()
        if not requested_project_name and src_path is None and raw_spec_dict is not None:
            requested_project_name = str(raw_spec_dict.get("project_name") or "").strip()
        output_name = _normalize_output_project_name(requested_project_name)

        if src_path is None and base_path is None:
            base_path = discover_default_base_project()
            if base_path is not None:
                base_auto_discovered = True
            else:
                raise ValueError(
                    "base_project is required when source_project is omitted and no "
                    "official InoTouchPad sample .hmiproj was found under <vendor_dir>/examples/."
                )

        guard_project = src_path if src_path is not None else base_path
        hard_error: dict[str, Any] | None = None
        warning: dict[str, Any] | None = None
        if guard_project is not None:
            hard_error, warning = check_itp_open(
                guard_project,
                output_dir=Path(out_dir),
                acknowledge=bool(acknowledge_itp_open),
            )
            if hard_error is not None:
                return hard_error

        capability_issues: list[dict[str, Any]] = []
        if raw_spec_dict is not None:
            proj_model = _parse_project_spec_for_gate(raw_spec_dict)
            if proj_model is not None:
                issues = check_capabilities(proj_model, FILE_BACKEND)
                if src_path is not None:
                    source_empty = _source_empty_screen_names(src_path, codec=codec)
                    if source_empty:
                        issues = [
                            issue
                            for issue in issues
                            if not (
                                issue.code == "EMPTY_SCREEN_UNSUPPORTED"
                                and str(issue.context.get("screen", ""))
                                in source_empty
                            )
                        ]
                capability_issues = [issue.to_dict() for issue in issues]
                errors = [issue for issue in issues if issue.severity == "error"]
                if errors:
                    msg = "; ".join(f"[{e.code}] {e.message}" for e in errors)
                    raise ValueError(f"File backend capability check failed: {msg}")

        result = rebuild_from_spec(
            spec_path,
            src_path,
            Path(out_dir),
            base_project=base_path,
            force=bool(force),
            allow_unsafe_widgets=bool(allow_unsafe_widgets),
            allow_partial=bool(allow_partial),
            transaction_mode=transaction_mode,
            align_z_value=bool(align_z_value),
            output_name=output_name,
            codec=codec,
        )
        payload = result.to_dict()
        payload["ok"] = bool(result.integrity_ok and result.still_encrypted)
        payload["success"] = payload["ok"]
        payload["base_project_auto_discovered"] = base_auto_discovered
        payload["base_project_from_device_template"] = base_from_device_template
        try:
            out_project_path = Path(result.out_project)
        except TypeError:
            out_project_path = None
        payload["project_name"] = (
            out_project_path.stem if out_project_path is not None else requested_project_name
        )
        project_info: dict[str, Any] | None = None
        if requested_project_name and out_project_path is not None:
            project_info = _update_project_info_names(
                out_project_path.parent, requested_project_name
            )
            if project_info.get("warning"):
                payload.setdefault("warnings", []).append(project_info["warning"])
        payload["project_info"] = project_info
        if device_report is not None:
            payload["device_request"] = device_report
        if device_template is not None:
            payload["device_template"] = {
                "model": device_template.get("model"),
                "device_type": device_template.get("device_type"),
                "template_project": device_template.get("template_project"),
            }
        try:
            payload["device"] = read_project_device(result.out_project, codec=codec)
        except Exception as exc:  # noqa: BLE001 - readback must stay non-fatal
            payload["device"] = {"ok": False, "error": str(exc)}
        if capability_issues:
            payload["capability_issues"] = capability_issues
        return attach_warning(payload, warning)
    finally:
        if tmp_dir_ctx is not None:
            tmp_dir_ctx.cleanup()


def append_hmiproj_spec(
    base_project: str | Path,
    out_dir: str | Path,
    *,
    action: str,
    screen: dict[str, Any] | None = None,
    widgets: list[dict[str, Any]] | None = None,
    target: str | int | None = None,
    tag_bindings: list[dict[str, Any]] | None = None,
    bindings: list[dict[str, Any]] | None = None,
    devxml_path: str | Path | None = None,
    devxml_connection: str | int | None = None,
    project_name: str | None = None,
    force: bool = False,
    acknowledge_itp_open: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Incrementally append a normal screen or widgets to an ``.hmiproj`` copy.

    ``action="screen"`` adds one normal screen (widgets + i18n + images) and
    ``action="widgets"`` appends widgets to an existing screen.  The base
    project is never modified; a failure or a failed row-level audit leaves
    ``out_dir`` untouched.
    """
    base_path = Path(base_project)
    output_name = base_path.name
    if project_name is not None and str(project_name).strip():
        candidate = str(project_name).strip()
        output_name = candidate if candidate.lower().endswith(".hmiproj") else f"{candidate}.hmiproj"
    out_project = Path(out_dir) / output_name
    hard_error, warning = check_itp_open(
        base_path,
        output_path=out_project,
        acknowledge=bool(acknowledge_itp_open),
    )
    if hard_error is not None:
        return hard_error

    result = append_to_hmiproj(
        base_path,
        Path(out_dir),
        action=action,
        screen=screen,
        widgets=widgets,
        target=target,
        tag_bindings=tag_bindings,
        bindings=bindings,
        devxml_path=devxml_path,
        devxml_connection=devxml_connection,
        project_name=project_name,
        force=bool(force),
        codec=codec,
    )
    return attach_warning(result, warning)


def patch_hmiproj(
    project_path: str | Path,
    out_path: str | Path,
    ops: list[dict[str, Any]],
    *,
    force: bool = False,
    copy_project_dir: bool = True,
    acknowledge_itp_open: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Apply non-destructive surgical patch operations to an ``.hmiproj`` copy."""
    hard_error, warning = check_itp_open(
        Path(project_path),
        output_path=Path(out_path),
        acknowledge=bool(acknowledge_itp_open),
    )
    if hard_error is not None:
        return hard_error

    result = apply_hmiproj_patch(
        Path(project_path),
        Path(out_path),
        ops,
        force=bool(force),
        codec=codec,
        copy_project_dir=bool(copy_project_dir),
    )
    payload = result.to_dict()
    payload["ok"] = bool(result.audit.passed)
    payload["success"] = payload["ok"]
    return attach_warning(payload, warning)


def verify_hmiproj_simulator(
    project_dir: str | Path,
    *,
    run_simulator: bool = True,
    auto_compile: bool = False,
    force_compile: bool = False,
    compile_timeout_s: float = 90.0,
    steps: list[dict[str, Any]] | None = None,
    output_dir: str | Path | None = None,
    screen_size: list[int] | tuple[int, int] | None = None,
    window_timeout_s: float = 30.0,
    settle_seconds: float = 2.0,
) -> dict[str, Any]:
    """Inspect compile artifacts, optionally auto-compile silently, and verify on hidden HMISimulator."""
    root = Path(project_dir)
    if root.is_file() and root.suffix.lower() == ".hmiproj":
        root = root.parent
    artifacts = inspect_compile_artifacts(root)
    compile_info: dict[str, Any] | None = None

    # 编译/模拟前先看 runtime.db 是否被其它进程占用；被占用时 ITP 会静默丢资源，
    # 此时任何「ready/ok」都是假阳性，必须明确阻断。
    lock = check_runtime_db_locks(root)
    if lock.locked:
        return {
            "ok": False,
            "status": "blocked",
            "project_dir": str(root),
            "artifacts": artifacts.to_dict(),
            "error_code": RUNTIME_DB_LOCKED,
            "error": lock.error,
        }

    if auto_compile and (force_compile or not artifacts.complete):
        missing_resources = inspect_project_resources(root)
        if missing_resources and is_bare_project_output(root):
            return {
                "ok": False,
                "status": "blocked",
                "error_code": "PROJECT_RESOURCES_MISSING",
                "project_dir": str(root),
                "missing_resources": list(missing_resources),
                "artifacts": artifacts.to_dict(),
                "error": (
                    "输出目录只有 .hmiproj 且缺工程资源（"
                    + ", ".join(missing_resources)
                    + "），InoTouchPad 无法完成编译；请用 copy_project_dir=true "
                    "重新生成输出目录，或补齐缺失资源后重试。"
                ),
            }
        comp = compile_project_hidden(
            root,
            clean_existing=True,
            compile_timeout_s=float(compile_timeout_s),
            diagnostic_dir=output_dir,
        )
        compile_info = comp.to_dict()
        artifacts = inspect_compile_artifacts(root)
        if comp.status != "compiled":
            return {
                "ok": False,
                "status": comp.status,
                "project_dir": str(root),
                "artifacts": artifacts.to_dict(),
                "compile": compile_info,
                "diagnostic_screenshot": comp.diagnostic_screenshot,
                "itp_open": compile_info.get("itp_open") if compile_info else None,
                "error": comp.error,
            }

    if not run_simulator:
        payload: dict[str, Any] = {
            "ok": bool(artifacts.complete),
            "status": "ready" if artifacts.complete else "blocked",
            "project_dir": str(root),
            "artifacts": artifacts.to_dict(),
        }
        if compile_info is not None:
            payload["compile"] = compile_info
        return payload

    parsed_steps: list[SimulatorStep] = []
    for idx, raw in enumerate(steps or [], start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"simulator step[{idx - 1}] must be an object")
        parsed_steps.append(
            SimulatorStep(
                name=str(raw.get("name") or f"step_{idx}"),
                action=str(raw.get("action") or "capture"),
                x=int(raw["x"]) if raw.get("x") is not None else None,
                y=int(raw["y"]) if raw.get("y") is not None else None,
                wait_s=float(raw.get("wait_s", 0.6)),
            )
        )

    size_tuple: tuple[int, int] | None = None
    if screen_size is not None:
        if len(screen_size) != 2:
            raise ValueError("screen_size must be a 2-element [width, height] list")
        size_tuple = (int(screen_size[0]), int(screen_size[1]))

    result = run_simulator_verification(
        root,
        steps=parsed_steps or None,
        output_dir=output_dir,
        screen_size=size_tuple,
        window_timeout_s=float(window_timeout_s),
        settle_seconds=float(settle_seconds),
    )
    payload = result.to_dict()
    payload["ok"] = result.status == "passed"
    if compile_info is not None:
        payload["compile"] = compile_info
    return payload


def manage_hmiproj_i18n(
    project_path: str | Path,
    *,
    action: str = "export",
    out_path: str | Path | None = None,
    updates: list[dict[str, Any]] | None = None,
    required_langs: list[str] | None = None,
    class_names: list[str] | None = None,
    include_system: bool = False,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Export, audit, or batch-update 32-language ``i18n`` translations in ``.hmiproj``."""
    mode = str(action or "export").strip().lower()
    src = Path(project_path)
    if mode == "export":
        entries = export_i18n_from_hmiproj(
            src,
            class_names=class_names,
            include_system=bool(include_system),
            codec=codec,
        )
        return {
            "ok": True,
            "action": "export",
            "source": str(src),
            "entry_count": len(entries),
            "entries": [entry.to_dict() for entry in entries],
        }
    if mode == "audit":
        if not required_langs:
            raise ValueError("action='audit' requires non-empty 'required_langs' (e.g. ['zh_CN', 'en_US'])")
        entries = export_i18n_from_hmiproj(
            src,
            class_names=class_names,
            include_system=bool(include_system),
            codec=codec,
        )
        report = audit_i18n_completeness(entries, required_langs)
        return {
            "ok": True,
            "action": "audit",
            "source": str(src),
            "report": report.to_dict(),
        }
    if mode == "apply":
        if out_path is None:
            raise ValueError("action='apply' requires 'out_path'")
        if not updates:
            raise ValueError("action='apply' requires non-empty 'updates'")
        res = apply_i18n_to_hmiproj(
            src,
            Path(out_path),
            updates,
            force=bool(force),
            codec=codec,
        )
        return {
            "ok": True,
            "action": "apply",
            "source": str(src),
            "out_path": str(out_path),
            "result": res.to_dict(),
        }
    raise ValueError(f"unsupported i18n action {action!r} (expected 'export', 'audit', or 'apply')")


def lint_qtscript_code(
    source: str,
    *,
    script_name: str = "<script>",
    known_tags: dict[str, str] | None = None,
    params: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Run static 9-trap InoTouchPad QtScript validation without touching any file."""
    result = lint_qtscript(
        source,
        script_name=script_name,
        known_tags=known_tags,
        params=params,
    )
    payload = result.to_dict()
    payload["ok"] = result.valid
    return payload


def configure_hmiproj_subsystems(
    project_path: str | Path,
    *,
    action: str = "read",
    out_path: str | Path | None = None,
    scripts: list[dict[str, Any]] | None = None,
    schedulers: list[dict[str, Any]] | None = None,
    data_logs: list[dict[str, Any]] | None = None,
    alarm_logs: list[dict[str, Any]] | None = None,
    trends: list[dict[str, Any]] | None = None,
    recipes: list[dict[str, Any]] | None = None,
    mqtt: dict[str, Any] | None = None,
    strict_lint: bool = True,
    replace_existing: bool = False,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Read or atomically configure engineering subsystems in an ``.hmiproj`` file.

    Supported subsystems: ``scripts``, ``schedulers``, ``data_logs``,
    ``alarm_logs``, ``trends``, ``recipes``, and ``mqtt`` (broker/publishes/subscribes).
    """
    mode = str(action or "read").strip().lower()
    src = Path(project_path)
    active_codec = codec if codec is not None else NativeSqliteCodec()

    if mode == "read":
        with active_codec.open_working_db(src, write=False) as con:
            return {
                "ok": True,
                "action": "read",
                "source": str(src),
                "scripts": [rec.to_dict() for rec in read_scripts(con)],
                "schedulers": [rec.to_dict() for rec in read_schedulers(con)],
                "data_logs": read_data_logs(con),
                "alarm_logs": read_alarm_logs(con),
                "trends": read_trends(con),
                "recipes": read_recipes(con),
                "mqtt": read_mqtt_config(con),
            }

    if mode != "write":
        raise ValueError(f"unsupported configure action {action!r} (expected 'read' or 'write')")
    if out_path is None:
        raise ValueError("action='write' requires 'out_path'")
    if not any(
        x is not None
        for x in (scripts, schedulers, data_logs, alarm_logs, trends, recipes, mqtt)
    ):
        raise ValueError(
            "action='write' requires at least one subsystem payload "
            "(scripts, schedulers, data_logs, alarm_logs, trends, recipes, or mqtt)"
        )

    summary: dict[str, Any] = {}
    with active_codec.open_working_db(src, out=Path(out_path), force=bool(force), write=True) as con:
        script_ids: dict[str, int] | None = None
        if scripts is not None:
            script_ids = write_scripts(
                con,
                scripts,
                strict_lint=bool(strict_lint),
                replace_existing=bool(replace_existing),
            )
            summary["scripts"] = {"written": len(script_ids), "ids": script_ids}
        if schedulers is not None:
            sched_ids = write_schedulers(con, schedulers, script_ids=script_ids)
            summary["schedulers"] = {"written": len(sched_ids), "ids": sched_ids}
        data_log_ids: dict[str, int] | None = None
        if data_logs is not None:
            data_log_ids = write_data_logs(con, data_logs)
            summary["data_logs"] = {"written": len(data_log_ids), "ids": data_log_ids}
        if alarm_logs is not None:
            alarm_log_ids = write_alarm_logs(con, alarm_logs)
            summary["alarm_logs"] = {"written": len(alarm_log_ids), "ids": alarm_log_ids}
        if trends is not None:
            trend_keys = write_trends(
                con,
                trends,
                data_log_ids=data_log_ids,
                replace_view=bool(replace_existing),
            )
            summary["trends"] = {"written": len(trend_keys), "keys": [list(k) for k in trend_keys]}
        if recipes is not None:
            recipe_ids = write_recipes(con, recipes)
            summary["recipes"] = {"written": len(recipe_ids), "ids": recipe_ids}
        if mqtt is not None:
            mqtt_res = write_mqtt_topics(
                con,
                publishes=mqtt.get("publishes") or (),
                subscribes=mqtt.get("subscribes") or (),
                broker=mqtt.get("broker"),
                iot_publishes=mqtt.get("iot_publishes") or (),
                replace_existing=bool(replace_existing),
            )
            summary["mqtt"] = mqtt_res.to_dict()

    return {
        "ok": True,
        "action": "write",
        "source": str(src),
        "out_path": str(out_path),
        "summary": summary,
    }


def import_plc_point_table(
    source: str | Path | dict[str, Any],
    *,
    mode: str = "parse",
    format: str = "auto",
    default_connection: dict[str, Any] | None = None,
    project_spec: dict[str, Any] | str | Path | None = None,
    project_path: str | Path | None = None,
    out_path: str | Path | None = None,
    update_existing: bool = False,
    force: bool = False,
    acknowledge_itp_open: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Import a CSV / TSV / JSON PLC point table into DSL JSON or an ``.hmiproj`` copy.

    Modes:
      * ``parse``: validate and return normalized ``connections``, ``tags``, ``bindings``.
      * ``merge_spec``: merge into ``project_spec`` (dict or JSON path) and run
        :func:`validate_project`.
      * ``apply_hmiproj``: write connections, tags, and optional control tag
        bindings directly into an encrypted ``.hmiproj`` copy (non-destructive).
    """
    action = str(mode or "parse").strip().lower()
    if action not in ("parse", "merge_spec", "apply_hmiproj"):
        raise ValueError(
            f"unsupported point-table mode {mode!r} (expected 'parse', 'merge_spec', or 'apply_hmiproj')"
        )

    existing_conns: dict[str, str] = {}
    base_spec_dict: dict[str, Any] | None = None
    if action == "merge_spec":
        if project_spec is None:
            raise ValueError("mode='merge_spec' requires 'project_spec'")
        if isinstance(project_spec, dict):
            base_spec_dict = project_spec
        else:
            base_spec_dict = json.loads(Path(project_spec).read_text(encoding="utf-8"))
        for c in base_spec_dict.get("connections") or []:
            if isinstance(c, dict) and c.get("name") and c.get("driver"):
                existing_conns[str(c["name"])] = str(c["driver"])

    itp_warning: dict[str, Any] | None = None
    if action == "apply_hmiproj":
        if project_path is None or out_path is None:
            raise ValueError("mode='apply_hmiproj' requires both 'project_path' and 'out_path'")
        hard_error, itp_warning = check_itp_open(
            Path(project_path),
            output_path=Path(out_path),
            acknowledge=bool(acknowledge_itp_open),
        )
        if hard_error is not None:
            return hard_error
        active_codec = codec if codec is not None else NativeSqliteCodec()
        with active_codec.open_working_db(Path(project_path), write=False) as con:
            for cname, drv in con.execute(
                'SELECT Name, Driver FROM "Connections" WHERE Id > 0'
            ).fetchall():
                if cname and drv:
                    existing_conns[str(cname)] = str(drv)

    parsed = parse_point_table(
        source,
        format=format,
        default_connection=default_connection,
        existing_connections=existing_conns or None,
    )

    if action == "parse":
        return {
            "ok": True,
            "mode": "parse",
            "connection_count": len(parsed.connections),
            "tag_count": len(parsed.tags),
            "binding_count": len(parsed.bindings),
            **parsed.to_dict(),
        }

    if action == "merge_spec":
        assert base_spec_dict is not None
        merged = merge_point_table_into_spec(
            base_spec_dict, parsed, update_existing=bool(update_existing)
        )
        proj_model = ProjectSpec.from_dict(merged)
        val = validate_project(proj_model)
        return {
            "ok": bool(val.valid),
            "mode": "merge_spec",
            "connection_count": len(parsed.connections),
            "tag_count": len(parsed.tags),
            "binding_count": len(parsed.bindings),
            "validation": val.to_dict(),
            "spec": merged,
        }

    # mode == "apply_hmiproj"
    assert project_path is not None and out_path is not None
    active_codec = codec if codec is not None else NativeSqliteCodec()
    src = Path(project_path)
    dst = Path(out_path)
    with active_codec.open_working_db(src, out=dst, force=bool(force), write=True) as con:
        conn_ids = write_connections(con, parsed.connections) if parsed.connections else None
        tag_notes: list[str] = []
        tag_ids = write_tags(
            con, parsed.tags, connection_ids=conn_ids, notes=tag_notes
        )
        binding_results: list[dict[str, Any]] = []
        if parsed.bindings:
            patch_ops = [
                {
                    "op": "bind_control_tag",
                    "screen": b["screen"],
                    "control": b["control"],
                    "tag": b["tag"],
                }
                for b in parsed.bindings
            ]
            op_results, _audit = apply_patch_on_connection(con, patch_ops)
            binding_results = [r.to_dict() for r in op_results]
    payload = {
        "ok": True,
        "mode": "apply_hmiproj",
        "source": str(src),
        "out_path": str(dst),
        "connections_written": len(parsed.connections),
        "tags_written": len(tag_ids),
        "tag_ids": tag_ids,
        "bindings_applied": len(binding_results),
        "binding_results": binding_results,
        "warnings": tag_notes,
    }
    return attach_warning(payload, itp_warning)


__all__ = [
    "append_hmiproj_spec",
    "configure_hmiproj_subsystems",
    "export_hmiproj_spec",
    "import_plc_point_table",
    "inspect_hmiproj",
    "lint_qtscript_code",
    "manage_hmiproj_i18n",
    "patch_hmiproj",
    "rebuild_hmiproj_spec",
    "verify_hmiproj_simulator",
]
