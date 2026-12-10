"""Stateful, guided design-import session engine (client-agnostic MCP workflow).

Why this module exists:
    External design MCP servers (e.g. Ardot, Figma, Pixso) return large scene
    trees across multiple calls (structure tree, truncated subtrees, computed
    Auto-Layout bounds, supplementary stroke/radius/effect properties, shared
    styles) and often return download URLs for large JSONL payloads.

    Relying on an LLM to remember every required call, download JSONL files,
    stitch truncated nodes, and pass 5 optional JSON blobs into one tool call
    is brittle—especially on smaller/weaker models.

    This module replaces free-form prompting with a deterministic state machine:
    1. ``start`` creates a persisted session directory and emits the exact first
       ``next_required_call`` JSON template.
    2. ``submit`` accepts raw tool outputs, local file paths, or HTTP(S) JSONL
       download URLs (automatically fetching & storing them on disk), inspects
       what is missing or truncated, and emits the single next required call.
    3. ``compile`` enforces a strict completeness & fidelity gate, runs the
       7-stage deterministic import workflow, and writes ``spec.json`` to disk
       so downstream ``.hmiproj`` rebuild/apply never needs the LLM to re-emit
       or hand-edit the generated ScreenSpec/ProjectSpec.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
from typing import Any, Protocol
import urllib.parse
import urllib.request
import uuid

from itpeasy.paths import get_import_sessions_dir

from .image_blueprint import inspect_image_size
from .image_session import (
    DEFAULT_MAX_DIFF_RATIO,
    DEFAULT_MAX_REFINE_ROUNDS,
    DEFAULT_MAX_WORST_ZONE_DIFF,
    ImageSessionAdapter,
    check_image_canvas_gate,
    initialize_image_session,
    submit_image_crops,
    submit_image_html,
)
from .ir import ImportOptions
from .mapper import DECISION_TYPES
from .workflow import parse_canvas_spec, run_import_workflow

#: Ardot visual properties omitted by default ``batch_read`` that are required
#: for faithful borders, dashes, corner radii, opacity, and shadows.
ARDOT_VISUAL_PROPERTIES: tuple[str, ...] = (
    "dashPattern",
    "strokeWeight",
    "strokeTopWeight",
    "strokeRightWeight",
    "strokeBottomWeight",
    "strokeLeftWeight",
    "cornerRadius",
    "topLeftRadius",
    "topRightRadius",
    "bottomRightRadius",
    "bottomLeftRadius",
    "opacity",
    "effects",
)

#: Allowed artifact kinds for ``submit``.
VALID_ARTIFACT_KINDS: frozenset[str] = frozenset(
    {
        "tree",
        "subtree",
        "layout",
        "visual_props",
        "styles",
        "dev_css",
        "crops",
        "html",
        "decisions",
    }
)

#: Allowed widget types for a user-confirmed decision (including number_field variants).
VALID_DECISION_VALUES: frozenset[str] = frozenset(
    set(DECISION_TYPES) | {"number_field:output", "number_field:input", "number_readout", "readout"}
)

_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB safety cap for remote JSONL/JSON
_DOWNLOAD_TIMEOUT_S = 30.0
_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+", re.IGNORECASE)
_STYLE_ID_KEYS: tuple[str, ...] = (
    "fillStyleId",
    "strokeStyleId",
    "textStyleId",
    "effectStyleId",
)
_DOWNLOAD_URL_FIELD_CANDIDATES: tuple[str, ...] = (
    "downloadUrl",
    "download_url",
    "jsonlUrl",
    "jsonl_url",
    "resultUrl",
    "result_url",
    "dataUrl",
    "data_url",
    "url",
)


class ImportSessionError(ValueError):
    """Raised when an import session request or artifact is invalid."""


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    low = value.strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def _parse_json_or_jsonl_text(text: str) -> Any:
    stripped = (text or "").lstrip("\ufeff").strip()
    if not stripped:
        raise ImportSessionError("Submitted artifact content is empty.")
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if not lines:
            raise ImportSessionError("Submitted artifact content is empty.")
        parsed: list[Any] = []
        for idx, line in enumerate(lines):
            try:
                parsed.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ImportSessionError(
                    f"Artifact is neither valid JSON nor valid JSONL (line {idx + 1}: {exc})."
                ) from exc
        return parsed


def _extract_node_id_from_file_url(file_url: str) -> str | None:
    """Extract and URL-decode ``node_id`` from an Ardot ``fileUrl`` if present."""
    if not isinstance(file_url, str) or not file_url.strip():
        return None
    try:
        parsed = urllib.parse.urlparse(file_url.strip())
        qs = urllib.parse.parse_qs(parsed.query)
        vals = qs.get("node_id") or qs.get("nodeId")
        if vals and vals[0].strip():
            return vals[0].strip()
    except Exception:
        return None
    return None


def _download_http_text(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "itpeasy-import-session/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=_DOWNLOAD_TIMEOUT_S) as resp:
            raw = resp.read(_MAX_DOWNLOAD_BYTES + 1)
    except Exception as exc:
        raise ImportSessionError(f"Failed to download artifact URL {url!r}: {exc}") from exc
    if len(raw) > _MAX_DOWNLOAD_BYTES:
        raise ImportSessionError(
            f"Downloaded artifact from {url!r} exceeds {_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MiB limit."
        )
    return raw.decode("utf-8", errors="replace")


def _extract_embedded_download_url(
    obj: Any,
    *,
    ignore_url: str | None = None,
) -> tuple[str | None, list[str]]:
    """Detect an Ardot large-response summary wrapper containing a JSONL/JSON download URL.

    Returns ``(download_url_or_None, omitted_ids_from_wrapper)``.
    """
    omitted: list[str] = []
    ignore_norm = (ignore_url or "").strip()

    def _looks_like_data_url(candidate: str) -> bool:
        c = candidate.strip()
        if not _is_http_url(c):
            return False
        if ignore_norm and c == ignore_norm:
            return False
        low = c.lower()
        # Never mistake the Ardot design file URL itself for a JSONL download URL
        if "/file/" in low and ".json" not in low:
            return False
        return True

    if isinstance(obj, dict):
        raw_omitted = obj.get("omitted")
        if isinstance(raw_omitted, list):
            for item in raw_omitted:
                if isinstance(item, str) and item.strip():
                    omitted.append(item.strip())
        # Only treat as a download wrapper if it doesn't already carry full node geometry/children
        has_inline_tree = isinstance(obj.get("children"), list) or isinstance(obj.get("nodes"), list)
        if not has_inline_tree:
            for key in _DOWNLOAD_URL_FIELD_CANDIDATES:
                val = obj.get(key)
                if isinstance(val, str) and _looks_like_data_url(val):
                    return val.strip(), omitted
            # Wrapped plain-text summaries (e.g. {"_text": "... https://...jsonl?sign=..."})
            for text_key in ("_text", "text", "message", "summary"):
                tval = obj.get(text_key)
                if isinstance(tval, str) and tval.strip():
                    sub_url, sub_omitted = _extract_embedded_download_url(
                        tval, ignore_url=ignore_url
                    )
                    omitted.extend(sub_omitted)
                    if sub_url:
                        return sub_url, omitted
            # Some MCP responses wrap JSON inside {"content": [{"type": "text", "text": "..."}]}
            content = obj.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        sub_url, sub_omitted = _extract_embedded_download_url(
                            part["text"], ignore_url=ignore_url
                        )
                        omitted.extend(sub_omitted)
                        if sub_url:
                            return sub_url, omitted
        return None, omitted

    if isinstance(obj, str):
        stripped = obj.strip()
        if _looks_like_data_url(stripped) and "\n" not in stripped and " " not in stripped:
            return stripped, omitted
        for match in _URL_RE.findall(stripped):
            cleaned = match.rstrip(".,;:")
            if _looks_like_data_url(cleaned) and (
                ".jsonl" in cleaned.lower()
                or ".json" in cleaned.lower()
                or "download" in cleaned.lower()
                or "oss" in cleaned.lower()
                or "cos." in cleaned.lower()
            ):
                return cleaned, omitted
    return None, omitted


def _collect_tree_signals(
    obj: Any,
    *,
    root_ids: list[str],
    fetched_parent_ids: set[str],
    truncated_ids: list[str],
    omitted_ids: list[str],
    style_ids: set[str],
) -> None:
    """Recursively scan parsed Ardot JSON/JSONL to find roots, truncations, and style refs."""
    if isinstance(obj, list):
        for item in obj:
            _collect_tree_signals(
                item,
                root_ids=root_ids,
                fetched_parent_ids=fetched_parent_ids,
                truncated_ids=truncated_ids,
                omitted_ids=omitted_ids,
                style_ids=style_ids,
            )
        return
    if not isinstance(obj, dict):
        return

    # Capture top-level omitted arrays
    raw_omitted = obj.get("omitted")
    if isinstance(raw_omitted, list):
        for oid in raw_omitted:
            if isinstance(oid, str) and oid.strip() and oid.strip() not in omitted_ids:
                omitted_ids.append(oid.strip())

    # Unwrap common response envelopes
    for wrap_key in ("nodes", "data", "result"):
        wrapped = obj.get(wrap_key)
        if isinstance(wrapped, (list, dict)):
            _collect_tree_signals(
                wrapped,
                root_ids=root_ids,
                fetched_parent_ids=fetched_parent_ids,
                truncated_ids=truncated_ids,
                omitted_ids=omitted_ids,
                style_ids=style_ids,
            )

    nid = obj.get("id")
    nid_str = nid.strip() if isinstance(nid, str) and nid.strip() else None
    node_type = str(obj.get("type") or "").upper()
    if nid_str and not root_ids and node_type not in ("", "DOCUMENT"):
        root_ids.append(nid_str)

    for skey in _STYLE_ID_KEYS:
        sval = obj.get(skey)
        if isinstance(sval, str) and sval.strip():
            style_ids.add(sval.strip())

    children = obj.get("children")
    if isinstance(children, str) and children.strip() == "...":
        if nid_str and nid_str not in truncated_ids:
            truncated_ids.append(nid_str)
    elif isinstance(children, list):
        if nid_str:
            fetched_parent_ids.add(nid_str)
        for child in children:
            _collect_tree_signals(
                child,
                root_ids=root_ids,
                fetched_parent_ids=fetched_parent_ids,
                truncated_ids=truncated_ids,
                omitted_ids=omitted_ids,
                style_ids=style_ids,
            )
    elif nid_str and "children" not in obj:
        # Leaf node returned in a subtree fetch without a `children` key counts as expanded.
        fetched_parent_ids.add(nid_str)


_LAYOUT_CONTAINER_TYPES: frozenset[str] = frozenset(
    {"FRAME", "INSTANCE", "COMPONENT", "COMPONENT_SET", "GROUP", "SECTION"}
)
_PAGE_WRAPPER_TYPES: frozenset[str] = frozenset({"DOCUMENT", "PAGE", "CANVAS"})

#: Envelopes Ardot wraps around ``batch_read`` node payloads.
_ROOT_ENVELOPE_KEYS: tuple[str, ...] = ("nodes", "data", "result")

#: Ardot nests one ``PAGE`` node per page under a ``DOCUMENT`` root, so those
#: page nodes are selectable candidates in addition to plain layout containers.
_DOCUMENT_PAGE_CHILD_TYPES: frozenset[str] = _LAYOUT_CONTAINER_TYPES | {"PAGE", "CANVAS"}


def _iter_root_nodes(obj: Any) -> list[dict[str, Any]]:
    """Return candidate root node dicts at the top level of a submitted tree payload."""
    if isinstance(obj, list):
        return [item for item in obj if isinstance(item, dict)]
    if not isinstance(obj, dict):
        return []
    nid = obj.get("id")
    ntype = str(obj.get("type") or "").upper()
    if ntype and isinstance(nid, str) and nid.strip():
        return [obj]
    for key in _ROOT_ENVELOPE_KEYS:
        wrapped = obj.get(key)
        if isinstance(wrapped, (list, dict)):
            return _iter_root_nodes(wrapped)
    # Ardot sometimes returns a ``{"<node_id>": {node}, ...}`` map instead of a list.
    values = [v for v in obj.values() if isinstance(v, dict)]
    if values and all(str(v.get("type") or "").upper() for v in values):
        return values
    return []


def _node_metric(node: dict[str, Any], key: str) -> float | None:
    """Read a numeric ``width``/``height`` from a node or its bounding box wrapper."""
    val = node.get(key)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    for box_key in ("absoluteBoundingBox", "bounds", "rect"):
        box = node.get(box_key)
        if isinstance(box, dict):
            box_val = box.get(key)
            if isinstance(box_val, (int, float)) and not isinstance(box_val, bool):
                return float(box_val)
    return None


def _node_box(node: dict[str, Any]) -> tuple[float, float, float, float] | None:
    x = _node_metric(node, "x")
    y = _node_metric(node, "y")
    width = _node_metric(node, "width")
    height = _node_metric(node, "height")
    if x is None or y is None or width is None or height is None:
        return None
    return x, y, width, height


def _box_contains(
    outer: tuple[float, float, float, float],
    inner: tuple[float, float, float, float],
) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ox <= ix and oy <= iy and ox + ow >= ix + iw and oy + oh >= iy + ih


def _layered_containers(boxes: list[tuple[float, float, float, float] | None]) -> bool:
    """True when a container is a full-width/height band inside a larger sibling.

    Ardot designers often put a visual "content area" on top of a "main frame"
    inside one page; such stacked bands compose a single screen and must not be
    mistaken for multiple pages of a file.  Plain page grids, stacked pages at
    identical coordinates, and oversized background frames do not qualify, so
    real multi-page files still hit the selection gate.
    """
    if any(box is None for box in boxes):
        return False
    for i, outer in enumerate(boxes):
        for j, inner in enumerate(boxes):
            if i == j:
                continue
            assert outer is not None and inner is not None
            if not _box_contains(outer, inner):
                continue
            ox, oy, ow, oh = outer
            ix, iy, iw, ih = inner
            if ow * oh <= iw * ih:
                continue
            if (ox == ix and ow == iw) or (oy == iy and oh == ih):
                return True
    return False


def _collect_page_candidates(
    obj: Any,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Detect a multi-page root and list its direct visible page containers.

    Only roots typed ``PAGE``/``DOCUMENT``/``CANVAS`` qualify: a normal ``FRAME``
    root that happens to contain several children is still a single screen and
    must never be gated.  Layered full-width/height bands are sections of a
    single page, not separate pages (see :func:`_layered_containers`).
    """
    for root in _iter_root_nodes(obj):
        root_type = str(root.get("type") or "").upper()
        if root_type not in _PAGE_WRAPPER_TYPES:
            continue
        children = root.get("children")
        if not isinstance(children, list):
            continue
        allowed = (
            _DOCUMENT_PAGE_CHILD_TYPES
            if root_type == "DOCUMENT"
            else _LAYOUT_CONTAINER_TYPES
        )
        candidates: list[dict[str, Any]] = []
        boxes: list[tuple[float, float, float, float] | None] = []
        for child in children:
            if not isinstance(child, dict) or child.get("visible") is False:
                continue
            ctype = str(child.get("type") or "").upper()
            if ctype not in allowed:
                continue
            cid = child.get("id")
            if not isinstance(cid, str) or not cid.strip():
                continue
            kids = child.get("children")
            candidates.append(
                {
                    "id": cid.strip(),
                    "name": str(child.get("name") or ""),
                    "width": _node_metric(child, "width"),
                    "height": _node_metric(child, "height"),
                    "child_count": len(kids) if isinstance(kids, list) else 0,
                }
            )
            boxes.append(_node_box(child))
        if len(candidates) > 1:
            if root_type in ("PAGE", "CANVAS") and _layered_containers(boxes):
                continue
            return root, candidates
    return None, []


def _collect_layout_targets(obj: Any) -> list[str]:
    """Return container node IDs valid for Ardot ``capture_layout(parentId=...)``.

    Ardot rejects ``PAGE``/``CANVAS``/``DOCUMENT`` as ``capture_layout`` roots
    ("Root node must be a container, not a page").  When the submitted tree is
    rooted at a ``PAGE``, unwrap one level to collect its top-level visible
    container children (``FRAME`` / ``INSTANCE`` / ``GROUP`` ...).
    """
    targets: list[str] = []

    def _walk(item: Any) -> None:
        if isinstance(item, list):
            for sub in item:
                _walk(sub)
            return
        if not isinstance(item, dict):
            return
        if "_meta" in item or "_resolvedComponent" in item or "_propertyMap" in item:
            return
        for wrap_key in ("nodes", "data", "result"):
            wrapped = item.get(wrap_key)
            if isinstance(wrapped, (list, dict)):
                _walk(wrapped)
                return
        ntype = str(item.get("type") or "").upper()
        if ntype in _PAGE_WRAPPER_TYPES:
            children = item.get("children")
            if isinstance(children, list):
                for ch in children:
                    if not isinstance(ch, dict):
                        continue
                    if ch.get("visible") is False:
                        continue
                    cid = ch.get("id")
                    ctype = str(ch.get("type") or "").upper()
                    if isinstance(cid, str) and cid.strip() and ctype in _LAYOUT_CONTAINER_TYPES:
                        if cid.strip() not in targets:
                            targets.append(cid.strip())
            return
        nid = item.get("id")
        if isinstance(nid, str) and nid.strip() and ntype in _LAYOUT_CONTAINER_TYPES:
            if item.get("visible") is not False and nid.strip() not in targets:
                targets.append(nid.strip())

    _walk(obj)
    return targets


def _extract_layout_node_ids(obj: Any) -> set[str]:
    """Return all node IDs carrying numeric bounding boxes in a layout payload."""
    ids: set[str] = set()

    def _walk(item: Any) -> None:
        if isinstance(item, list):
            for sub in item:
                _walk(sub)
            return
        if not isinstance(item, dict):
            return
        nid = item.get("id") or item.get("node_id")
        if isinstance(nid, str) and nid.strip():
            box_src = item.get("bounds") or item.get("absoluteBoundingBox") or item.get("rect") or item
            if isinstance(box_src, dict) and all(
                isinstance(box_src.get(k), (int, float)) and not isinstance(box_src.get(k), bool)
                for k in ("x", "y", "width", "height")
            ):
                ids.add(nid.strip())
        for k in ("children", "nodes", "data", "layouts", "capture_layout", "layout", "rects", "items"):
            if k in item:
                _walk(item[k])

    _walk(obj)
    return ids


def _extract_layout_node_count(obj: Any) -> int:
    """Count nodes with numeric bounding boxes inside a submitted layout artifact."""
    return len(_extract_layout_node_ids(obj))


@dataclass(slots=True)
class SessionState:
    """Persisted state of one guided design-import session."""

    session_id: str
    source: str
    file_url: str = ""
    node_id: str | None = None
    canvas_width: float = 1024.0
    canvas_height: float = 768.0
    fit_mode: str = "strict"
    theme: str = "industrial_light_blue"
    project_name: str = ""
    target_version: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    #: Saved file paths (relative to session dir) per artifact kind.
    artifacts: dict[str, list[str]] = field(default_factory=dict)
    #: Detected root node ID from submitted tree if caller omitted node_id.
    detected_root_id: str | None = None
    #: Node IDs that were truncated in ``tree``/``subtree`` and need follow-up ``batch_read``.
    pending_truncated_ids: list[str] = field(default_factory=list)
    #: Node IDs already expanded via ``subtree`` submissions.
    resolved_truncated_ids: list[str] = field(default_factory=list)
    #: Container node IDs that still need ``capture_layout`` (handles PAGE with multiple frames).
    pending_layout_ids: list[str] = field(default_factory=list)
    #: Container node IDs whose layout bounds have already been captured.
    resolved_layout_ids: list[str] = field(default_factory=list)
    #: Shared style IDs referenced in submitted tree/visual_props.
    referenced_style_ids: list[str] = field(default_factory=list)
    #: User-confirmed widget types: ``{source_node_id_or_question_id: hmi_type}``.
    type_decisions: dict[str, str] = field(default_factory=dict)
    #: Low-confidence widget classification questions waiting for user confirmation.
    pending_classification_questions: list[dict[str, Any]] = field(default_factory=list)
    #: Last compiled spec path (if compile succeeded).
    compiled_spec_path: str | None = None
    #: Image-session specific state (normalized source, ruler, crops, diff rounds).
    image_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "source": self.source,
            "file_url": self.file_url,
            "node_id": self.node_id,
            "canvas_width": self.canvas_width,
            "canvas_height": self.canvas_height,
            "fit_mode": self.fit_mode,
            "theme": self.theme,
            "project_name": self.project_name,
            "target_version": self.target_version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "artifacts": {k: list(v) for k, v in self.artifacts.items()},
            "detected_root_id": self.detected_root_id,
            "pending_truncated_ids": list(self.pending_truncated_ids),
            "resolved_truncated_ids": list(self.resolved_truncated_ids),
            "pending_layout_ids": list(self.pending_layout_ids),
            "resolved_layout_ids": list(self.resolved_layout_ids),
            "referenced_style_ids": list(self.referenced_style_ids),
            "type_decisions": dict(self.type_decisions),
            "pending_classification_questions": list(self.pending_classification_questions),
            "compiled_spec_path": self.compiled_spec_path,
            "image_meta": dict(self.image_meta),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionState":
        return cls(
            session_id=str(data["session_id"]),
            source=str(data["source"]),
            file_url=str(data.get("file_url") or ""),
            node_id=data.get("node_id"),
            canvas_width=float(data.get("canvas_width", 1024.0)),
            canvas_height=float(data.get("canvas_height", 768.0)),
            fit_mode=str(data.get("fit_mode", "strict")),
            theme=str(data.get("theme", "industrial_light_blue")),
            project_name=str(data.get("project_name") or ""),
            target_version=data.get("target_version"),
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            artifacts={
                str(k): [str(p) for p in (v or [])]
                for k, v in (data.get("artifacts") or {}).items()
            },
            detected_root_id=data.get("detected_root_id"),
            pending_truncated_ids=[str(x) for x in (data.get("pending_truncated_ids") or [])],
            resolved_truncated_ids=[str(x) for x in (data.get("resolved_truncated_ids") or [])],
            pending_layout_ids=[str(x) for x in (data.get("pending_layout_ids") or [])],
            resolved_layout_ids=[str(x) for x in (data.get("resolved_layout_ids") or [])],
            referenced_style_ids=[str(x) for x in (data.get("referenced_style_ids") or [])],
            type_decisions={
                str(k): str(v) for k, v in (data.get("type_decisions") or {}).items()
            },
            pending_classification_questions=[
                dict(q)
                for q in (data.get("pending_classification_questions") or [])
                if isinstance(q, dict)
            ],
            compiled_spec_path=data.get("compiled_spec_path"),
            image_meta=dict(data.get("image_meta") or {}),
        )


class ImportSessionAdapter(Protocol):
    """Source-specific guided collection protocol (Ardot, Figma, Pixso, ...)."""

    source_id: str

    def validate_start(self, state: SessionState) -> None: ...

    def compute_next_step(self, state: SessionState) -> dict[str, Any] | None: ...

    def missing_requirements(self, state: SessionState) -> list[str]: ...


class ArdotSessionAdapter:
    """Deterministic guided collector for Tencent Ardot MCP."""

    source_id: str = "ardot"

    def validate_start(self, state: SessionState) -> None:
        if not state.file_url.strip():
            raise ImportSessionError(
                "Ardot import session requires 'file_url' (e.g. 'https://ardot.tencent.com/file/<id>?node_id=...')."
            )
        if not state.node_id:
            extracted = _extract_node_id_from_file_url(state.file_url)
            if extracted:
                state.node_id = extracted

    def _effective_root_id(self, state: SessionState) -> str | None:
        return state.node_id or state.detected_root_id

    def missing_requirements(self, state: SessionState) -> list[str]:
        missing: list[str] = []
        if not state.artifacts.get("tree"):
            missing.append("tree (full Ardot batch_read scene tree)")
        if state.pending_truncated_ids:
            missing.append(
                f"subtree ({len(state.pending_truncated_ids)} truncated node(s): "
                f"{', '.join(state.pending_truncated_ids[:5])})"
            )
        if state.pending_layout_ids:
            missing.append(
                f"layout ({len(state.pending_layout_ids)} container(s) remaining: "
                f"{', '.join(state.pending_layout_ids[:5])})"
            )
        elif not state.artifacts.get("layout"):
            missing.append("layout (Ardot capture_layout with problemsOnly=false)")
        if not state.artifacts.get("visual_props"):
            missing.append("visual_props (Ardot batch_read for strokeWeight/cornerRadius/dashPattern/opacity/effects)")
        if state.referenced_style_ids and not state.artifacts.get("styles"):
            missing.append(
                f"styles ({len(state.referenced_style_ids)} referenced styleId(s) via fetch_styles)"
            )
        return missing

    def compute_next_step(self, state: SessionState) -> dict[str, Any] | None:
        # Step 1: Full scene tree
        if not state.artifacts.get("tree"):
            args: dict[str, Any] = {
                "fileUrl": state.file_url,
                "readDepth": -1,
                "resolveInstances": True,
                "resolveVariables": True,
            }
            if state.node_id:
                args["nodeIds"] = [state.node_id]
            return {
                "step": "fetch_tree",
                "artifact": "tree",
                "tool": "batch_read",
                "arguments": args,
                "reason": "Fetch the complete Ardot node tree with instances and variables resolved.",
                "submit_hint": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "tree",
                        "data": "<PASS_FULL_BATCH_READ_RESULT_OR_JSONL_URL>",
                    },
                },
            }

        # Step 2: Expand any truncated subtrees (`children: "..."` or `omitted`)
        if state.pending_truncated_ids:
            batch_ids = state.pending_truncated_ids[:20]
            return {
                "step": "fetch_truncated_subtrees",
                "artifact": "subtree",
                "tool": "batch_read",
                "arguments": {
                    "fileUrl": state.file_url,
                    "nodeIds": batch_ids,
                    "readDepth": -1,
                    "resolveInstances": True,
                    "resolveVariables": True,
                },
                "reason": (
                    f"{len(state.pending_truncated_ids)} node(s) were truncated in the tree "
                    "(children='...' or omitted). Fetch their full subtrees before continuing."
                ),
                "submit_hint": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "subtree",
                        "data": "<PASS_FULL_BATCH_READ_RESULT_OR_JSONL_URL>",
                    },
                },
            }

        # Step 3: Exact computed Auto-Layout pixel bounds (one container at a time if PAGE has multiple)
        if state.pending_layout_ids or not state.artifacts.get("layout"):
            parent_id = (
                state.pending_layout_ids[0]
                if state.pending_layout_ids
                else self._effective_root_id(state)
            )
            args = {
                "fileUrl": state.file_url,
                "problemsOnly": False,
                "maxDepth": 10,
            }
            if parent_id:
                args["parentId"] = parent_id
            rem_note = (
                f" ({len(state.pending_layout_ids)} container(s) remaining)"
                if len(state.pending_layout_ids) > 1
                else ""
            )
            return {
                "step": "fetch_layout",
                "artifact": "layout",
                "tool": "capture_layout",
                "arguments": args,
                "reason": f"Capture exact computed pixel rectangles for container {parent_id!r}{rem_note}.",
                "submit_hint": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "layout",
                        "data": "<PASS_FULL_CAPTURE_LAYOUT_RESULT_OR_JSONL_URL>",
                    },
                },
            }

        # Step 4: Supplementary visual properties omitted by default batch_read
        if not state.artifacts.get("visual_props"):
            root_id = self._effective_root_id(state)
            args = {
                "fileUrl": state.file_url,
                "readDepth": -1,
                "resolveInstances": True,
                "resolveVariables": True,
                "properties": list(ARDOT_VISUAL_PROPERTIES),
            }
            if root_id:
                args["nodeIds"] = [root_id]
            return {
                "step": "fetch_visual_props",
                "artifact": "visual_props",
                "tool": "batch_read",
                "arguments": args,
                "reason": (
                    "Fetch stroke weights, dash patterns, corner radii, opacity, and effects "
                    "omitted from the default batch_read response."
                ),
                "submit_hint": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "visual_props",
                        "data": "<PASS_FULL_BATCH_READ_RESULT_OR_JSONL_URL>",
                    },
                },
            }

        # Step 5 (conditional): Shared styles referenced in the tree
        if state.referenced_style_ids and not state.artifacts.get("styles"):
            return {
                "step": "fetch_styles",
                "artifact": "styles",
                "tool": "fetch_styles",
                "arguments": {
                    "fileUrl": state.file_url,
                    "styleIds": state.referenced_style_ids[:50],
                },
                "reason": (
                    f"Resolve {len(state.referenced_style_ids)} shared styleId reference(s) "
                    "used by nodes in this screen."
                ),
                "submit_hint": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "styles",
                        "data": "<PASS_FULL_FETCH_STYLES_RESULT>",
                    },
                },
            }

        return None


_ADAPTERS: dict[str, ImportSessionAdapter] = {
    "ardot": ArdotSessionAdapter(),
    "image": ImageSessionAdapter(),
}


def get_session_adapter(source: str) -> ImportSessionAdapter:
    key = (source or "").strip().lower()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        supported = ", ".join(sorted(_ADAPTERS))
        raise ImportSessionError(
            f"Unsupported import session source {source!r} (currently supported: {supported})."
        )
    return adapter


class ImportSessionManager:
    """Persists and drives deterministic multi-step design import sessions."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else get_import_sessions_dir()

    def _session_dir(self, session_id: str) -> Path:
        clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(session_id or ""))
        if not clean or clean != str(session_id):
            raise ImportSessionError(f"Invalid session_id {session_id!r}.")
        return self.base_dir / clean

    def _state_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "state.json"

    def _save(self, state: SessionState) -> None:
        sdir = self._session_dir(state.session_id)
        sdir.mkdir(parents=True, exist_ok=True)
        state.updated_at = time.time()
        tmp = sdir / "state.json.tmp"
        tmp.write_text(json.dumps(state.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(sdir / "state.json")

    def load(self, session_id: str) -> SessionState:
        spath = self._state_path(session_id)
        if not spath.is_file():
            raise ImportSessionError(f"Import session {session_id!r} not found.")
        raw = json.loads(spath.read_text(encoding="utf-8"))
        return SessionState.from_dict(raw)

    def _status_payload(
        self,
        state: SessionState,
        adapter: ImportSessionAdapter,
        *,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        next_step = adapter.compute_next_step(state)
        missing = adapter.missing_requirements(state)
        ready = next_step is None and not missing
        payload: dict[str, Any] = {
            "ok": True,
            "session_id": state.session_id,
            "source": state.source,
            "file_url": state.file_url,
            "node_id": state.node_id or state.detected_root_id,
            "canvas": {"width": state.canvas_width, "height": state.canvas_height},
            "collected_artifacts": {k: len(v) for k, v in state.artifacts.items() if v},
            "pending_truncated_ids": list(state.pending_truncated_ids),
            "pending_layout_ids": list(state.pending_layout_ids),
            "referenced_style_ids": list(state.referenced_style_ids),
            "missing_requirements": missing,
            "ready_to_compile": ready,
            "next_required_call": next_step,
        }
        if state.pending_classification_questions:
            payload["pending_classification_questions"] = list(
                state.pending_classification_questions[:12]
            )
            payload["pending_question_count"] = len(state.pending_classification_questions)
            payload["confirmation_hint"] = {
                "submit_decisions": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "decisions",
                        "data": {"decisions": [{"id": "q01", "hmi_type": "<confirmed type>"}]},
                    },
                },
                "accept_all_recommended": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "compile",
                        "session_id": state.session_id,
                        "accept_defaults": True,
                    },
                },
            }
        if state.source == "image" and state.image_meta:
            meta = state.image_meta
            payload["image_session"] = {
                "source_image": meta.get("source_image"),
                "source_size": meta.get("source_size"),
                "normalized_source_path": meta.get("normalized_source_path"),
                "annotated_ruler_path": meta.get("annotated_ruler_path"),
                "crops": meta.get("crops") or [],
                "html_rounds": meta.get("html_rounds", 0),
                "max_refine_rounds": meta.get("max_refine_rounds", DEFAULT_MAX_REFINE_ROUNDS),
                "diff_passed": bool(meta.get("diff_passed", False)),
                "latest_diff": meta.get("latest_diff"),
            }
        if ready:
            payload["compile_hint"] = {
                "tool": "itp_import_session",
                "arguments": {
                    "action": "compile",
                    "session_id": state.session_id,
                },
            }
        if extra:
            payload.update(extra)
        return payload

    def _parse_type_decisions(self, state: "SessionState", parsed: Any) -> dict[str, str]:
        """Normalize user-confirmed widget types from a decisions artifact."""
        raw: Any = parsed
        if isinstance(raw, dict) and isinstance(raw.get("decisions"), (list, dict)):
            raw = raw["decisions"]
        if isinstance(raw, dict):
            raw = [{"id": k, "hmi_type": v} for k, v in raw.items()]
        if not isinstance(raw, list) or not raw:
            raise ImportSessionError(
                f"Unsupported decisions artifact type {type(parsed).__name__}."
            )
        by_id: dict[str, dict] = {}
        for q in state.pending_classification_questions:
            if isinstance(q, dict) and q.get("id"):
                by_id[str(q["id"])] = q
        out: dict[str, str] = {}
        for item in raw:
            if not isinstance(item, dict):
                raise ImportSessionError(
                    f"Decision entry must be a dict, got {type(item).__name__}."
                )
            hmi_type = str(item.get("hmi_type") or item.get("type") or "").strip().lower()
            if hmi_type not in VALID_DECISION_VALUES:
                raise ImportSessionError(
                    f"Unsupported hmi_type {hmi_type!r} "
                    f"(expected one of {sorted(VALID_DECISION_VALUES)})."
                )
            key = str(
                item.get("id")
                or item.get("source_id")
                or item.get("source_name")
                or item.get("widget_name")
                or ""
            ).strip()
            if not key:
                raise ImportSessionError("Decision entry requires 'id' or 'source_id'.")
            if key in by_id:
                source = str(by_id[key].get("source_id") or key)
            else:
                source = key
            out[source] = hmi_type
        return out

    def _classification_gate(
        self,
        state: "SessionState",
        wf_res: Any,
        *,
        accept_defaults: bool,
    ) -> dict[str, Any] | None:
        """Return a confirmation request when widget-type judgements are uncertain."""
        report = wf_res.report or {}
        questions = [
            dict(q)
            for q in (report.get("classification_questions") or [])
            if isinstance(q, dict)
        ]
        sdir = self._session_dir(state.session_id)
        qpath = sdir / "output" / "classification_questions.json"
        if questions:
            qpath.parent.mkdir(parents=True, exist_ok=True)
            qpath.write_text(
                json.dumps(questions, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        state.pending_classification_questions = questions
        if not questions or accept_defaults:
            state.pending_classification_questions = []
            self._save(state)
            return None
        draft_path: str | None = None
        if wf_res.spec_dict is not None:
            draft = sdir / "output" / "draft_spec.json"
            draft.parent.mkdir(parents=True, exist_ok=True)
            draft.write_text(
                json.dumps(wf_res.spec_dict, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            draft_path = str(draft)
        self._save(state)
        inline_limit = 12
        return {
            "ok": False,
            "needs_user_input": True,
            "error_code": "WIDGET_TYPE_CONFIRMATION_REQUIRED",
            "error": (
                "Widget-type judgement is ambiguous for some nodes; ask the user to confirm "
                "the widget type before compiling."
            ),
            "question": (
                f"检测到 {len(questions)} 个控件的类型置信度不足（按钮/静态文本、可编辑数值/只读数值）。"
                "请逐条向用户确认 questions[] 中的候选项，收集答复后提交 artifact='decisions' "
                "或经用户同意后以 accept_defaults=true 重新编译；严禁自行替用户决定。"
            ),
            "session_id": state.session_id,
            "source": state.source,
            "question_count": len(questions),
            "questions": questions[:inline_limit],
            "remaining_questions": max(0, len(questions) - inline_limit),
            "questions_path": str(qpath),
            "draft_spec_path": draft_path,
            "how_to_answer": {
                "accept_all_recommended": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "compile",
                        "session_id": state.session_id,
                        "accept_defaults": True,
                    },
                },
                "per_widget": {
                    "tool": "itp_import_session",
                    "arguments": {
                        "action": "submit",
                        "session_id": state.session_id,
                        "artifact": "decisions",
                        "data": {
                            "decisions": [
                                {"id": "q01", "hmi_type": "<button|text|number_field|...>"}
                            ]
                        },
                    },
                },
            },
        }

    def _page_selection_gate(
        self,
        state: SessionState,
        *,
        parsed: Any,
        raw_text: str,
    ) -> dict[str, Any] | None:
        """Stop multi-page tree submissions and ask the user to pick one page.

        The full-file tree is staged on disk for inspection only; it is never
        registered as the session ``tree`` artifact, so ``compile`` stays
        blocked by ``INCOMPLETE_SESSION`` until a single-page tree arrives.
        """
        root, candidates = _collect_page_candidates(parsed)
        if root is None or len(candidates) <= 1:
            return None

        sdir = self._session_dir(state.session_id)
        art_dir = sdir / "artifacts"
        art_dir.mkdir(parents=True, exist_ok=True)
        seq = len(list(art_dir.glob("tree_page_gate_*.json"))) + 1
        staged = art_dir / f"tree_page_gate_{seq:02d}.json"
        staged.write_text(raw_text, encoding="utf-8")

        root_id = str(root.get("id") or "").strip()
        root_name = str(root.get("name") or "")
        root_type = str(root.get("type") or "").upper()
        count = len(candidates)
        canvas = f"{int(round(state.canvas_width))}x{int(round(state.canvas_height))}"
        return {
            "ok": False,
            "needs_user_input": True,
            "error_code": "PAGE_SELECTION_REQUIRED",
            "error": (
                f"Submitted tree root {root_id or '<unknown>'} is a {root_type or 'PAGE'} containing "
                f"{count} visible page container(s); import one page at a time instead of the whole file."
            ),
            "session_id": state.session_id,
            "source": state.source,
            "file_url": state.file_url,
            "tree_root": {"id": root_id, "name": root_name, "type": root_type},
            "page_candidate_count": count,
            "page_candidates": candidates,
            "question": (
                f"提交的是多页设计文件（根节点 {root_id or '<unknown>'} · {root_type or 'PAGE'}，"
                f"包含 {count} 个可见页面容器）。请先向用户确认要导入的目标页，严禁直接编译整份文件；"
                "确认目标页后，用该页的 node_id 重新调用 "
                "itp_import_session(action='start', source='ardot', file_url=..., "
                "node_id=<page_frame_id>, canvas=...)。"
            ),
            "how_to_answer": {
                "tool": "itp_import_session",
                "arguments": {
                    "action": "start",
                    "source": state.source,
                    "file_url": state.file_url,
                    "node_id": "<page_frame_id>",
                    "canvas": canvas,
                },
                "instruction": (
                    "Pick the target page from page_candidates, then restart the session with "
                    "that page frame's node_id; do not reuse this session for the full-file tree."
                ),
            },
            "staged_tree_path": str(staged),
            "note": (
                "The full-file tree was staged for inspection only and is NOT registered as the "
                "session 'tree' artifact; compile remains blocked by INCOMPLETE_SESSION."
            ),
        }

    def start(
        self,
        *,
        source: str = "ardot",
        file_url: str = "",
        image_path: str | Path | None = None,
        node_id: str | None = None,
        canvas: Any = None,
        fit_mode: str = "strict",
        theme: str = "industrial_light_blue",
        project_name: str = "",
        target_version: str | None = None,
        max_diff_ratio: float = DEFAULT_MAX_DIFF_RATIO,
        max_worst_zone_diff: float = DEFAULT_MAX_WORST_ZONE_DIFF,
        max_refine_rounds: int = DEFAULT_MAX_REFINE_ROUNDS,
        aspect_policy: str = "auto",
        auto_trim_margins: bool = True,
    ) -> dict[str, Any]:
        adapter = get_session_adapter(source)
        if adapter.source_id == "image":
            raw_img = str(image_path or file_url or "").strip()
            if not raw_img:
                raise ImportSessionError(
                    "Image import session requires 'image_path' (local PNG/JPEG/WEBP/BMP file path)."
                )
            try:
                gate_resp = check_image_canvas_gate(raw_img, canvas)
            except ValueError as exc:
                raise ImportSessionError(str(exc)) from exc
            if gate_resp is not None:
                return gate_resp
            if canvas is None or (isinstance(canvas, str) and canvas.strip().lower() in ("", "preserve")):
                src_w, src_h = inspect_image_size(Path(raw_img).expanduser())
                cw, ch = float(src_w), float(src_h)
                canvas_source = "exact_image_match"
            else:
                cw, ch = parse_canvas_spec(canvas)
                canvas_source = "explicit"
            sid = f"imp_{uuid.uuid4().hex[:12]}"
            state = SessionState(
                session_id=sid,
                source="image",
                file_url=str(Path(raw_img).expanduser().resolve()),
                node_id=None,
                canvas_width=cw,
                canvas_height=ch,
                fit_mode=(fit_mode or "fit").strip().lower(),
                theme=(theme or "industrial_light_blue").strip(),
                project_name=(project_name or Path(raw_img).stem).strip(),
                target_version=target_version,
                image_meta={"source_image": str(Path(raw_img).expanduser().resolve())},
            )
            try:
                adapter.validate_start(state)
                bp = initialize_image_session(
                    state,
                    self._session_dir(sid),
                    max_diff_ratio=max_diff_ratio,
                    max_worst_zone_diff=max_worst_zone_diff,
                    max_refine_rounds=max_refine_rounds,
                    aspect_policy=aspect_policy,
                    auto_trim_margins=auto_trim_margins,
                )
            except ValueError as exc:
                raise ImportSessionError(str(exc)) from exc
            self._save(state)
            return self._status_payload(
                state,
                adapter,
                extra={
                    "canvas_source": canvas_source,
                    "annotated_ruler_path": bp["annotated_ruler_path"],
                    "layout_blueprint": bp,
                    "instructions": (
                        "1. Inspect `annotated_ruler.png` and `layout_blueprint` (exact horizontal_bands, "
                        "vertical_columns, detected_boxes, palette). "
                        "2. For non-standard icons/logos/diagrams, call `submit(artifact='crops', data=[...])` "
                        "to cut lossless PNGs into `assets/<name>.png` and reference them via `<img src='assets/<name>.png'>`. "
                        "3. Call `submit(artifact='html', data=...)` with exact canvas HTML; the engine renders it "
                        "in headless Edge and gates on pixel diff until aligned, then call `compile`."
                    ),
                },
            )

        cw, ch = parse_canvas_spec(canvas)
        sid = f"imp_{uuid.uuid4().hex[:12]}"
        state = SessionState(
            session_id=sid,
            source=adapter.source_id,
            file_url=(file_url or "").strip(),
            node_id=(node_id.strip() if isinstance(node_id, str) and node_id.strip() else None),
            canvas_width=cw,
            canvas_height=ch,
            fit_mode=(fit_mode or "strict").strip().lower(),
            theme=(theme or "industrial_light_blue").strip(),
            project_name=(project_name or "").strip(),
            target_version=target_version,
        )
        adapter.validate_start(state)
        self._save(state)
        return self._status_payload(
            state,
            adapter,
            extra={
                "instructions": (
                    "Execute `next_required_call` verbatim using the design tool MCP, "
                    "then pass the ENTIRE raw result (or download URL) into "
                    "`itp_import_session(action='submit', ...)` without editing or summarizing. "
                    "Repeat until `ready_to_compile` is true, then call `action='compile'`."
                ),
            },
        )

    def status(self, session_id: str) -> dict[str, Any]:
        state = self.load(session_id)
        adapter = get_session_adapter(state.source)
        return self._status_payload(state, adapter)

    def _resolve_artifact_payload(
        self,
        state: SessionState,
        *,
        data: Any = None,
        url: str | None = None,
        path: str | None = None,
    ) -> tuple[Any, str, list[str], str | None]:
        """Resolve submitted ``data`` / ``url`` / ``path`` into parsed JSON + raw text.

        Returns ``(parsed_obj, raw_text, wrapper_omitted_ids, downloaded_url)``.
        """
        wrapper_omitted: list[str] = []
        downloaded_url: str | None = None

        if url and str(url).strip():
            u = str(url).strip()
            if not _is_http_url(u):
                raise ImportSessionError(f"'url' must start with http:// or https:// (got {u!r}).")
            raw_text = _download_http_text(u)
            downloaded_url = u
            return _parse_json_or_jsonl_text(raw_text), raw_text, wrapper_omitted, downloaded_url

        if path and str(path).strip():
            p = Path(str(path).strip())
            if not p.is_file():
                raise ImportSessionError(f"Artifact file not found: {p}")
            raw_text = p.read_text(encoding="utf-8")
            parsed = _parse_json_or_jsonl_text(raw_text)
            embedded_url, wrapper_omitted = _extract_embedded_download_url(
                parsed, ignore_url=state.file_url
            )
            if embedded_url:
                raw_text = _download_http_text(embedded_url)
                downloaded_url = embedded_url
                parsed = _parse_json_or_jsonl_text(raw_text)
            return parsed, raw_text, wrapper_omitted, downloaded_url

        if data is None:
            raise ImportSessionError(
                "Submit requires one of 'data' (raw tool response), 'url' (JSONL/JSON download URL), or 'path' (local file)."
            )

        # Check if `data` is an Ardot summary wrapper or bare URL string
        embedded_url, wrapper_omitted = _extract_embedded_download_url(
            data, ignore_url=state.file_url
        )
        if embedded_url:
            raw_text = _download_http_text(embedded_url)
            downloaded_url = embedded_url
            return _parse_json_or_jsonl_text(raw_text), raw_text, wrapper_omitted, downloaded_url

        if isinstance(data, str):
            # Also support passing a local file path inside `data`
            maybe_path = Path(data.strip())
            if len(data.strip()) < 260 and maybe_path.is_file():
                raw_text = maybe_path.read_text(encoding="utf-8")
                return _parse_json_or_jsonl_text(raw_text), raw_text, wrapper_omitted, None
            parsed = _parse_json_or_jsonl_text(data)
            # Re-check in case `data` was a JSON-encoded string containing a download URL wrapper
            embedded_url2, omitted2 = _extract_embedded_download_url(
                parsed, ignore_url=state.file_url
            )
            wrapper_omitted.extend(omitted2)
            if embedded_url2:
                raw_text = _download_http_text(embedded_url2)
                downloaded_url = embedded_url2
                return _parse_json_or_jsonl_text(raw_text), raw_text, wrapper_omitted, downloaded_url
            return parsed, data, wrapper_omitted, None

        if isinstance(data, (dict, list)):
            raw_text = json.dumps(data, ensure_ascii=False)
            return data, raw_text, wrapper_omitted, None

        raise ImportSessionError(f"Unsupported artifact 'data' type: {type(data).__name__}.")

    def submit(
        self,
        session_id: str,
        artifact: str,
        *,
        data: Any = None,
        url: str | None = None,
        path: str | None = None,
    ) -> dict[str, Any]:
        kind = (artifact or "").strip().lower()
        if kind not in VALID_ARTIFACT_KINDS:
            raise ImportSessionError(
                f"Unsupported artifact kind {artifact!r} (expected one of {sorted(VALID_ARTIFACT_KINDS)})."
            )
        state = self.load(session_id)
        adapter = get_session_adapter(state.source)

        if state.source == "image":
            sdir = self._session_dir(state.session_id)
            if kind == "crops":
                try:
                    cropped = submit_image_crops(state, sdir, data=data, path=path)
                except (ValueError, OSError) as exc:
                    raise ImportSessionError(str(exc)) from exc
                self._save(state)
                return self._status_payload(
                    state,
                    adapter,
                    extra={"submitted": "crops", "cropped_assets": cropped},
                )
            if kind == "html":
                try:
                    diag = submit_image_html(state, sdir, data=data, path=path)
                except (ValueError, OSError, RuntimeError) as exc:
                    raise ImportSessionError(str(exc)) from exc
                self._save(state)
                return self._status_payload(
                    state,
                    adapter,
                    extra={
                        "submitted": "html",
                        "diff_image_path": diag.get("diff_image_path"),
                        "diagnostics": diag,
                    },
                )
            raise ImportSessionError(
                f"Image import session accepts artifact 'crops' or 'html' (got {artifact!r})."
            )

        parsed, raw_text, wrapper_omitted, downloaded_url = self._resolve_artifact_payload(
            state, data=data, url=url, path=path
        )

        if kind == "decisions":
            decided = self._parse_type_decisions(state, parsed)
            merged = dict(state.type_decisions)
            merged.update(decided)
            state.type_decisions = merged
            state.pending_classification_questions = []
            art_dir = self._session_dir(state.session_id) / "artifacts"
            art_dir.mkdir(parents=True, exist_ok=True)
            rel_name = f"artifacts/decisions_{len(state.artifacts.get('decisions') or []) + 1:02d}.json"
            (self._session_dir(state.session_id) / rel_name).write_text(
                json.dumps(decided, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            state.artifacts.setdefault("decisions", []).append(rel_name)
            self._save(state)
            return self._status_payload(
                state,
                adapter,
                extra={
                    "submitted": "decisions",
                    "applied_decisions": decided,
                    "type_decisions": merged,
                    "note": "Type decisions recorded; call action='compile' again to apply them.",
                },
            )

        # Multi-page guard: a PAGE/DOCUMENT/CANVAS root carrying more than one
        # visible page container must not be silently imported as a single screen.
        if kind == "tree":
            page_gate = self._page_selection_gate(state, parsed=parsed, raw_text=raw_text)
            if page_gate is not None:
                return page_gate

        # Basic sanity checks per artifact kind
        diagnostics: dict[str, Any] = {}
        if downloaded_url:
            diagnostics["downloaded_from_url"] = downloaded_url

        if kind == "layout":
            found_ids = _extract_layout_node_ids(parsed)
            if not found_ids:
                raise ImportSessionError(
                    "Submitted 'layout' artifact contains 0 nodes with bounding boxes. "
                    "Make sure you called `capture_layout(problemsOnly=false)` and passed the full result."
                )
            resolved_layouts = set(state.resolved_layout_ids) | found_ids
            state.resolved_layout_ids = sorted(resolved_layouts)
            state.pending_layout_ids = [
                cid for cid in state.pending_layout_ids if cid not in resolved_layouts
            ]
            diagnostics["layout_boxes"] = len(found_ids)
            diagnostics["remaining_layout_containers"] = len(state.pending_layout_ids)

        if kind in ("tree", "subtree", "visual_props"):
            root_ids: list[str] = []
            fetched_parents: set[str] = set()
            truncated: list[str] = []
            omitted: list[str] = list(wrapper_omitted)
            styles: set[str] = set()
            _collect_tree_signals(
                parsed,
                root_ids=root_ids,
                fetched_parent_ids=fetched_parents,
                truncated_ids=truncated,
                omitted_ids=omitted,
                style_ids=styles,
            )
            if kind == "tree":
                if root_ids and not state.detected_root_id:
                    state.detected_root_id = root_ids[0]
                layout_targets = _collect_layout_targets(parsed)
                if layout_targets:
                    resolved_layouts = set(state.resolved_layout_ids)
                    state.pending_layout_ids = [
                        cid for cid in layout_targets if cid not in resolved_layouts
                    ]
                    diagnostics["detected_layout_containers"] = layout_targets
            if styles:
                merged_styles = sorted(set(state.referenced_style_ids) | styles)
                state.referenced_style_ids = merged_styles

            if kind in ("tree", "subtree"):
                resolved = set(state.resolved_truncated_ids) | fetched_parents
                state.resolved_truncated_ids = sorted(resolved)
                # Combine previous pending + newly discovered truncated/omitted IDs, minus resolved
                new_candidates: list[str] = []
                for nid in list(state.pending_truncated_ids) + truncated + omitted:
                    if nid not in resolved and nid not in new_candidates:
                        new_candidates.append(nid)
                state.pending_truncated_ids = new_candidates
                diagnostics["newly_resolved_parents"] = len(fetched_parents)
                diagnostics["remaining_truncated"] = len(new_candidates)

        # Persist artifact file in session directory
        art_dir = self._session_dir(state.session_id) / "artifacts"
        art_dir.mkdir(parents=True, exist_ok=True)
        existing = list(state.artifacts.get(kind) or [])
        seq = len(existing) + 1
        ext = ".jsonl" if (isinstance(parsed, list) and "\n" in raw_text.strip() and not raw_text.lstrip().startswith("[")) else ".json"
        rel_name = f"artifacts/{kind}_{seq:02d}{ext}"
        out_file = self._session_dir(state.session_id) / rel_name
        out_file.write_text(raw_text, encoding="utf-8")

        if kind in ("tree", "styles"):
            # Replace-semantics for single-slot primary artifacts (keep file history on disk, use latest)
            state.artifacts[kind] = [rel_name]
        else:
            existing.append(rel_name)
            state.artifacts[kind] = existing

        self._save(state)
        return self._status_payload(
            state,
            adapter,
            extra={"submitted": kind, "stored_path": str(out_file), "diagnostics": diagnostics},
        )

    def _load_artifact_json(self, session_id: str, rel_path: str) -> Any:
        full = self._session_dir(session_id) / rel_path
        return _parse_json_or_jsonl_text(full.read_text(encoding="utf-8"))

    def compile(
        self,
        session_id: str,
        *,
        out_spec_path: str | Path | None = None,
        allow_incomplete: bool = False,
        strict_fidelity: bool = True,
        fit_mode: str | None = None,
        theme: str | None = None,
        project_name: str | None = None,
        auto_apply: bool = False,
        apply_mode: str = "auto_paste",
        capture_screenshot: bool = False,
        accept_defaults: bool = False,
        controller: Any = None,
    ) -> dict[str, Any]:
        """Enforce completeness & fidelity gates, run 7-stage import, and write ``spec.json``."""
        state = self.load(session_id)
        adapter = get_session_adapter(state.source)
        next_step = adapter.compute_next_step(state)
        missing = adapter.missing_requirements(state)

        if not allow_incomplete and (next_step is not None or missing):
            return {
                "ok": False,
                "error_code": "INCOMPLETE_SESSION",
                "error": (
                    "Cannot compile design yet; required artifacts are missing: "
                    + "; ".join(missing)
                ),
                "session_id": state.session_id,
                "missing_requirements": missing,
                "ready_to_compile": False,
                "next_required_call": next_step,
            }

        sdir = self._session_dir(state.session_id)

        if state.source == "image":
            html_files = state.artifacts.get("html") or []
            if not html_files:
                raise ImportSessionError("Cannot compile image session: no 'html' artifact submitted.")
            html_path = str(sdir / html_files[-1])
            opts = ImportOptions(
                source="html",
                target_width=state.canvas_width,
                target_height=state.canvas_height,
                fit_mode=(fit_mode or "fit").strip().lower(),
                theme=(theme or state.theme or "industrial_light_blue").strip(),
                project_name=(project_name if project_name is not None else state.project_name),
                target_version=state.target_version,
                stop_after="apply_to_itp" if auto_apply else "validate_dsl",
                auto_apply=auto_apply,
                apply_mode=apply_mode,
                capture_screenshot=capture_screenshot,
                use_browser=True,
                type_decisions=dict(state.type_decisions),
            )
            wf_res = run_import_workflow(
                html_path,
                options=opts,
                profile_registry=controller.registry if controller is not None else None,
                controller=controller,
            )
            extract_stage = next(
                (st for st in wf_res.stages if st.get("stage") == "extract_ir"), None
            )
            fidelity = (extract_stage or {}).get("summary", {}).get("fidelity") or {}
            gate = self._classification_gate(state, wf_res, accept_defaults=accept_defaults)
            if gate is not None:
                return gate
            spec_path_str: str | None = None
            if wf_res.ok and wf_res.spec_dict is not None:
                target_spec = (
                    Path(out_spec_path)
                    if out_spec_path is not None
                    else (sdir / "output" / "spec.json")
                )
                target_spec.parent.mkdir(parents=True, exist_ok=True)
                target_spec.write_text(
                    json.dumps(wf_res.spec_dict, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                spec_path_str = str(target_spec)
                state.compiled_spec_path = spec_path_str
                self._save(state)
            return {
                "ok": wf_res.ok,
                "session_id": state.session_id,
                "source": state.source,
                "kind": wf_res.kind,
                "spec_path": spec_path_str,
                "fidelity": fidelity,
                "latest_diff": state.image_meta.get("latest_diff"),
                "validation": wf_res.validation,
                "report": wf_res.report,
                "apply_result": wf_res.apply_result,
                "stages": wf_res.stages,
                "error": wf_res.error,
                "spec_dict": wf_res.spec_dict,
            }

        tree_files = state.artifacts.get("tree") or []
        if not tree_files:
            raise ImportSessionError("Cannot compile: no 'tree' artifact has been submitted.")

        tree_path = str(sdir / tree_files[-1])
        layout_files = state.artifacts.get("layout") or []
        layout_payload: Any = (
            [str(sdir / rel) for rel in layout_files] if layout_files else None
        )

        # Combine subtrees + visual_props into one list of supplementary payloads for vector_tree
        extra_payloads: list[Any] = []
        for kind in ("subtree", "visual_props"):
            for rel in state.artifacts.get(kind) or []:
                loaded = self._load_artifact_json(state.session_id, rel)
                if isinstance(loaded, list):
                    extra_payloads.extend(loaded)
                else:
                    extra_payloads.append(loaded)

        dev_css_files = state.artifacts.get("dev_css") or []
        dev_css_payload: Any = None
        if dev_css_files:
            css_items: list[Any] = []
            for rel in dev_css_files:
                loaded = self._load_artifact_json(state.session_id, rel)
                if isinstance(loaded, list):
                    css_items.extend(loaded)
                else:
                    css_items.append(loaded)
            dev_css_payload = css_items[0] if len(css_items) == 1 else css_items

        styles_files = state.artifacts.get("styles") or []
        styles_payload: Any = str(sdir / styles_files[-1]) if styles_files else None

        opts = ImportOptions(
            source=state.source,
            target_width=state.canvas_width,
            target_height=state.canvas_height,
            fit_mode=(fit_mode or state.fit_mode or "strict").strip().lower(),
            theme=(theme or state.theme or "industrial_light_blue").strip(),
            project_name=(project_name if project_name is not None else state.project_name),
            target_version=state.target_version,
            stop_after="apply_to_itp" if auto_apply else "validate_dsl",
            auto_apply=auto_apply,
            apply_mode=apply_mode,
            capture_screenshot=capture_screenshot,
            layout_payload=layout_payload,
            extra_props_payload=extra_payloads or None,
            dev_css_payload=dev_css_payload,
            styles_payload=styles_payload,
            type_decisions=dict(state.type_decisions),
        )

        wf_res = run_import_workflow(
            tree_path,
            options=opts,
            profile_registry=controller.registry if controller is not None else None,
            controller=controller,
        )
        wf_dict = wf_res.to_dict()

        # Strict fidelity gate on extract_ir summary
        extract_stage = next(
            (st for st in wf_res.stages if st.get("stage") == "extract_ir"), None
        )
        fidelity = (extract_stage or {}).get("summary", {}).get("fidelity") or {}
        if strict_fidelity and wf_res.ok:
            visible_n = int(fidelity.get("visible_nodes") or 0)
            missing_box = int(fidelity.get("nodes_missing_box") or 0)
            if visible_n == 0:
                return {
                    "ok": False,
                    "error_code": "FIDELITY_GATE_FAILED",
                    "error": "Imported design produced 0 visible nodes; check node_id or submitted tree.",
                    "session_id": state.session_id,
                    "fidelity": fidelity,
                    "workflow": wf_dict,
                }
            if missing_box > 0:
                return {
                    "ok": False,
                    "error_code": "FIDELITY_GATE_FAILED",
                    "error": (
                        f"Fidelity gate rejected compile: {missing_box}/{visible_n} visible node(s) "
                        "lack valid geometry bounds. Re-submit complete `capture_layout(problemsOnly=false)`."
                    ),
                    "session_id": state.session_id,
                    "fidelity": fidelity,
                    "workflow": wf_dict,
                }

        gate = self._classification_gate(state, wf_res, accept_defaults=accept_defaults)
        if gate is not None:
            return gate

        spec_path_str: str | None = None
        if wf_res.ok and wf_res.spec_dict is not None:
            target_spec = (
                Path(out_spec_path)
                if out_spec_path is not None
                else (sdir / "output" / "spec.json")
            )
            target_spec.parent.mkdir(parents=True, exist_ok=True)
            target_spec.write_text(
                json.dumps(wf_res.spec_dict, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            spec_path_str = str(target_spec)
            state.compiled_spec_path = spec_path_str
            self._save(state)

        return {
            "ok": wf_res.ok,
            "session_id": state.session_id,
            "source": state.source,
            "kind": wf_res.kind,
            "spec_path": spec_path_str,
            "fidelity": fidelity,
            "validation": wf_res.validation,
            "report": wf_res.report,
            "apply_result": wf_res.apply_result,
            "stages": wf_res.stages,
            "error": wf_res.error,
            "spec_dict": wf_res.spec_dict,
        }


__all__ = [
    "ARDOT_VISUAL_PROPERTIES",
    "ArdotSessionAdapter",
    "ImageSessionAdapter",
    "ImportSessionAdapter",
    "ImportSessionError",
    "ImportSessionManager",
    "SessionState",
    "VALID_ARTIFACT_KINDS",
    "get_session_adapter",
]
