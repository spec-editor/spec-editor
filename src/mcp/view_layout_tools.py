"""MCP tools ``get_view_layout`` / ``set_view_layout``.

A graph view layout (node positions) is persisted per profile and scope in
``<project>/visual/layouts/<profile>/<scope>.json``.


"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from src.tracing import implements_module

implements_module("COM-1107")


_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _layout_path(project_path: str | Path, profile: str, scope: str) -> Path | dict:
    for label, value in (("profile", profile), ("scope", scope)):
        if not isinstance(value, str) or not _NAME_RE.match(value) or ".." in value:
            return {"error": f"invalid {label}: {value!r}"}
    return Path(project_path) / "visual" / "layouts" / profile / f"{scope}.json"


def get_view_layout(
    project_path: str | Path, *, profile: str, scope: str, **_: Any
) -> dict[str, Any]:
    """Return the saved layout of ``profile``/``scope`` (``layout`` is None if unsaved)."""
    path = _layout_path(project_path, profile, scope)
    if isinstance(path, dict):
        return path
    if not path.is_file():
        return {"profile": profile, "scope": scope, "layout": None}
    try:
        layout = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"error": f"cannot read layout: {exc}"}
    return {"profile": profile, "scope": scope, "layout": layout}


def set_view_layout(
    project_path: str | Path, *, profile: str, scope: str, layout: Any, **_: Any
) -> dict[str, Any]:
    """Persist ``layout`` (a JSON object) for ``profile``/``scope``."""
    path = _layout_path(project_path, profile, scope)
    if isinstance(path, dict):
        return path
    if not isinstance(layout, dict):
        return {"error": "layout must be an object"}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(layout, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return {"profile": profile, "scope": scope, "saved": True}


def _schema(name: str, description: str, extra: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "profile": {"type": "string", "description": "Graph profile name."},
                "scope": {"type": "string", "description": "Layout scope."},
                **extra,
            },
            "required": ["project_path", "profile", "scope", *required],
        },
    }


def get_view_layout_schema() -> dict[str, Any]:
    return _schema(
        "get_view_layout",
        "[Visual] Read the saved layout of a profile and scope "
        "(visual/layouts/<profile>/<scope>.json).",
        {},
        [],
    )


def set_view_layout_schema() -> dict[str, Any]:
    return _schema(
        "set_view_layout",
        "[Visual] Save the layout of a profile and scope to "
        "visual/layouts/<profile>/<scope>.json.",
        {"layout": {"type": "object", "description": "Layout JSON object."}},
        ["layout"],
    )
