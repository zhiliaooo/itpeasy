"""Application service wrapper for stateful, guided design-import sessions.

Coordinates :class:`~itpeasy.importers.session.ImportSessionManager` with the
offline ``.hmiproj`` rebuild & hidden-desktop verification pipeline so models
never need to hand-copy or mutate the generated ``ScreenSpec`` / ``ProjectSpec``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION
from itpeasy.importers.session import ImportSessionError, ImportSessionManager

from .file_ops import rebuild_hmiproj_spec, verify_hmiproj_simulator

VALID_SESSION_ACTIONS: frozenset[str] = frozenset({"start", "status", "submit", "compile"})


def _ensure_project_spec(spec_dict: dict[str, Any], *, kind: str, project_name: str = "") -> dict[str, Any]:
    """Wrap a single-page ``ScreenSpec`` dict into a ``ProjectSpec`` dict for ``.hmiproj`` rebuild."""
    if kind == "project" or isinstance(spec_dict.get("screens"), list):
        return spec_dict
    screen_key = str(spec_dict.get("screen_key") or "main")
    screen_copy = dict(spec_dict)
    screen_copy.setdefault("screen_key", screen_key)
    screen_copy.setdefault("screen_kind", "normal")
    return {
        "dsl_version": str(spec_dict.get("dsl_version") or DSL_SCHEMA_VERSION),
        "project_name": project_name or str(spec_dict.get("screen_name") or "ImportedHMI"),
        "theme": str(spec_dict.get("theme") or "industrial_light_blue"),
        "canvas": dict(spec_dict.get("canvas") or {"width": 1024, "height": 768}),
        "start_screen": screen_key,
        "screens": [screen_copy],
    }


def handle_import_session(
    args: dict[str, Any],
    *,
    sessions_dir: Path | None = None,
    controller: Any = None,
    codec: Any = None,
) -> dict[str, Any]:
    """Dispatch ``itp_import_session`` actions: ``start``, ``status``, ``submit``, ``compile``."""
    action = str(args.get("action") or "").strip().lower()
    if action not in VALID_SESSION_ACTIONS:
        raise ImportSessionError(
            f"Unsupported action {args.get('action')!r} "
            f"(expected one of {sorted(VALID_SESSION_ACTIONS)})."
        )

    mgr = ImportSessionManager(base_dir=sessions_dir)

    if action == "start":
        start_kwargs: dict[str, Any] = {
            "source": str(args.get("source") or "ardot"),
            "file_url": str(args.get("file_url") or ""),
            "image_path": args.get("image_path") or args.get("path"),
            "node_id": args.get("node_id"),
            "canvas": args.get("canvas"),
            "fit_mode": str(args.get("fit_mode") or ("fit" if str(args.get("source") or "").strip().lower() == "image" else "strict")),
            "theme": str(args.get("theme") or "industrial_light_blue"),
            "project_name": str(args.get("project_name") or ""),
            "target_version": args.get("target_version"),
        }
        if args.get("max_diff_ratio") is not None:
            start_kwargs["max_diff_ratio"] = float(args["max_diff_ratio"])
        if args.get("max_worst_zone_diff") is not None:
            start_kwargs["max_worst_zone_diff"] = float(args["max_worst_zone_diff"])
        if args.get("max_refine_rounds") is not None:
            start_kwargs["max_refine_rounds"] = int(args["max_refine_rounds"])
        if args.get("aspect_policy") is not None:
            start_kwargs["aspect_policy"] = str(args["aspect_policy"])
        if args.get("auto_trim_margins") is not None:
            start_kwargs["auto_trim_margins"] = bool(args["auto_trim_margins"])
        return mgr.start(**start_kwargs)

    session_id = str(args.get("session_id") or "").strip()
    if not session_id:
        raise ImportSessionError(f"Action {action!r} requires 'session_id'.")

    if action == "status":
        return mgr.status(session_id)

    if action == "submit":
        artifact = str(args.get("artifact") or "").strip()
        if not artifact:
            raise ImportSessionError(
                "Action 'submit' requires 'artifact' "
                "(ardot: tree/subtree/layout/visual_props/styles/dev_css; image: crops/html)."
            )
        return mgr.submit(
            session_id,
            artifact,
            data=args.get("data"),
            url=args.get("url"),
            path=args.get("path"),
        )

    # action == "compile"
    out_hmiproj_dir = args.get("out_hmiproj_dir")
    include_spec = args.get("include_spec")
    if include_spec is None:
        # Omit large raw spec_dict by default when writing directly to .hmiproj so we
        # do not flood smaller models' context windows (the full spec is on disk at spec_path).
        include_spec = out_hmiproj_dir is None

    compiled = mgr.compile(
        session_id,
        out_spec_path=args.get("out_spec_path"),
        allow_incomplete=bool(args.get("allow_incomplete", False)),
        strict_fidelity=bool(args.get("strict_fidelity", True)),
        fit_mode=args.get("fit_mode"),
        theme=args.get("theme"),
        project_name=args.get("project_name"),
        auto_apply=bool(args.get("auto_apply", False)),
        apply_mode=str(args.get("mode") or "auto_paste"),
        capture_screenshot=bool(args.get("capture_screenshot", False)),
        accept_defaults=bool(args.get("accept_defaults", False)),
        controller=controller,
    )

    spec_dict = compiled.get("spec_dict")
    if not compiled.get("ok"):
        if not include_spec:
            compiled.pop("spec_dict", None)
        return compiled

    # Optional end-to-end offline .hmiproj rebuild directly from the compiled spec
    if out_hmiproj_dir and isinstance(spec_dict, dict):
        state = mgr.load(session_id)
        project_spec = _ensure_project_spec(
            spec_dict,
            kind=str(compiled.get("kind") or "screen"),
            project_name=str(args.get("project_name") or state.project_name or ""),
        )
        # Also persist the ProjectSpec JSON next to spec.json for auditability
        proj_spec_path = Path(compiled["spec_path"]).with_name("project_spec.json")
        proj_spec_path.write_text(
            json.dumps(project_spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        compiled["project_spec_path"] = str(proj_spec_path)

        rb = rebuild_hmiproj_spec(
            project_spec,
            out_hmiproj_dir,
            base_project=args.get("base_project"),
            force=bool(args.get("force", True)),
            allow_unsafe_widgets=bool(args.get("allow_unsafe_widgets", False)),
            codec=codec,
        )
        compiled["rebuild_result"] = rb
        if not rb.get("ok"):
            compiled["ok"] = False
            compiled["error"] = rb.get("error") or "Offline .hmiproj rebuild failed."

        if rb.get("ok") and bool(args.get("verify", False)):
            ver = verify_hmiproj_simulator(
                out_hmiproj_dir,
                run_simulator=True,
                auto_compile=bool(args.get("auto_compile", True)),
                force_compile=bool(args.get("force_compile", True)),
                compile_timeout_s=float(args.get("compile_timeout_s", 90.0)),
                output_dir=args.get("verify_output_dir"),
            )
            compiled["verify_result"] = ver
            if not ver.get("ok"):
                compiled["ok"] = False
                compiled["error"] = ver.get("error") or "Simulator verification failed."

    if not include_spec:
        compiled.pop("spec_dict", None)
    return compiled


__all__ = [
    "VALID_SESSION_ACTIONS",
    "handle_import_session",
]
