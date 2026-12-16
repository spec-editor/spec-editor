"""Shared impact report helper for changed files between a git ref and working tree.

Maps changed files to model elements via ``@implements`` markers, symbol anchors
(COM-2967, COM-2968), declared ``code_locations``, and ``provenance.source``
entries, and reports whether each affected element's spec file also changed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from src.code_index.bindings import refresh_held_index
from src.storage.code_locations import (
    ATTRIBUTE as CODE_LOCATIONS_ATTRIBUTE,
)
from src.storage.code_locations import (
    _path as _code_location_path,
)
from src.storage.code_locations import (
    _provenance_paths,
    _provenance_symbol_anchors,
    _split_provenance_source,
    resolve_code_location_anchor,
)
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module

implements_module(
    "COM-2973",
    "COM-2974",
    note="Shared impact_report helper used by CLI and MCP impact_report_tool.",
)


def _normalize_rel_path(raw: str) -> str:
    """Normalize a relative path to clean POSIX form without leading ``./``."""
    cleaned = str(raw or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _extract_code_location_path(entry: Any) -> str:
    """Extract a normalized file path from a ``code_locations`` entry."""
    raw = _code_location_path(entry)
    split = _split_provenance_source(raw)
    if split is not None:
        return _normalize_rel_path(split[0])
    return _normalize_rel_path(raw)


def _run_git(cwd: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _changed_files_since(root: Path, since: str) -> tuple[set[str] | None, str | None]:
    """Return ``(changed_rel_paths, error_message)`` between ``since`` and working tree."""
    top = _run_git(root, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        msg = (top.stderr or top.stdout or "not a git repository").strip()
        return None, f"git repository not found: {msg}"
    git_root = Path(top.stdout.strip()).resolve()

    verify = _run_git(
        git_root, ["rev-parse", "--verify", "--quiet", f"{since}^{{commit}}"]
    )
    if verify.returncode != 0:
        return None, f"unknown git revision: {since}"

    diff = _run_git(git_root, ["diff", "--name-only", "--no-renames", since])
    if diff.returncode != 0:
        msg = (diff.stderr or diff.stdout or "git diff failed").strip()
        return None, f"git diff failed: {msg}"

    untracked = _run_git(git_root, ["ls-files", "--others", "--exclude-standard"])
    raw_paths: list[str] = [
        line.strip() for line in diff.stdout.splitlines() if line.strip()
    ]
    if untracked.returncode == 0:
        raw_paths.extend(
            line.strip() for line in untracked.stdout.splitlines() if line.strip()
        )

    changed: set[str] = set()
    for rel in raw_paths:
        abs_path = git_root / rel
        try:
            proj_rel = abs_path.relative_to(root).as_posix()
        except ValueError:
            continue
        norm = _normalize_rel_path(proj_rel)
        if norm:
            changed.add(norm)
    return changed, None


def _element_rel_path(storage: Any, element_id: str, root: Path) -> str:
    """Return the element spec file path relative to ``root`` (POSIX), or ``""``."""
    loc = (
        storage.element_location(element_id)
        if hasattr(storage, "element_location")
        else None
    )
    if not loc:
        return ""
    try:
        return _normalize_rel_path(Path(loc).resolve().relative_to(root).as_posix())
    except ValueError:
        return _normalize_rel_path(str(loc))


@implements("COM-2973", "COM-2973.impact_report", "COM-2974")
def impact_report(
    project_path: str | Path,
    since: str = "HEAD",
    *,
    storage: Any = None,
) -> dict[str, Any]:
    """Report model elements touched by files changed between ``since`` and the working tree.

    Resolves changed files against:
    - ``@implements`` markers (``src/code_index/bindings.py``),
    - symbol anchors in ``provenance.symbol`` / ``provenance.symbols`` (COM-2967, COM-2968),
    - declared ``code_locations`` and ``provenance.source`` / ``provenance.sources``.

    For each affected element, checks whether its own spec file also changed in the
    same diff, classifying it as ``"updated"`` or ``"unchanged"`` (warning).
    """
    ref = (since or "HEAD").strip() or "HEAD"
    root = Path(project_path).resolve()
    if not root.is_dir():
        return {"error": f"Project directory not found: {project_path}"}

    changed_set, git_error = _changed_files_since(root, ref)
    if git_error is not None or changed_set is None:
        return {"error": git_error or "Failed to compute git diff"}

    store = storage if storage is not None else shared_storage(root)

    elements_by_id: dict[str, Any] = {}
    for summary in store.list_all():
        element = store.read_element(summary.id)
        if element is not None:
            elements_by_id[element.id] = element

    matches: dict[str, dict[str, set[str]]] = {}

    def _record(element_id: str, rel_path: str, source: str) -> None:
        bucket = matches.setdefault(element_id, {"files": set(), "sources": set()})
        bucket["files"].add(rel_path)
        bucket["sources"].add(source)

    # 1. @implements markers
    marker_index = refresh_held_index(root)
    for key, bindings in marker_index.items():
        base_id = key.split(".", 1)[0]
        if base_id not in elements_by_id:
            continue
        for binding in bindings:
            rel = _normalize_rel_path(binding.rel_path)
            if rel in changed_set:
                _record(base_id, rel, "marker")

    # 2. Symbol anchors, code_locations, and provenance.source(s)
    for element_id, element in elements_by_id.items():
        if _provenance_symbol_anchors(element):
            resolution = resolve_code_location_anchor(
                element, root, include_markers=False
            )
            for entry in (
                *resolution.get("resolved", ()),
                *resolution.get("stale", ()),
            ):
                rel = _normalize_rel_path(entry.get("path", ""))
                if rel and rel in changed_set:
                    _record(element_id, rel, "symbol")

        declared_locs = (element.attributes or {}).get(CODE_LOCATIONS_ATTRIBUTE) or []
        for entry in declared_locs:
            rel = _extract_code_location_path(entry)
            if rel and rel in changed_set:
                _record(element_id, rel, "code_location")

        for _raw, path_part, _suffix in _provenance_paths(element):
            rel = _normalize_rel_path(path_part)
            if rel and rel in changed_set:
                _record(element_id, rel, "provenance")

    affected_rows: list[dict[str, Any]] = []
    unchanged_ids: list[str] = []
    updated_ids: list[str] = []

    for element_id in sorted(matches):
        element = elements_by_id[element_id]
        spec_path = _element_rel_path(store, element_id, root)
        element_changed = bool(spec_path and spec_path in changed_set)
        status = "updated" if element_changed else "unchanged"
        if element_changed:
            updated_ids.append(element_id)
        else:
            unchanged_ids.append(element_id)
        affected_rows.append(
            {
                "id": element_id,
                "title": element.title,
                "aspect": element.aspect,
                "element_type": element.element_type,
                "status": status,
                "element_changed": element_changed,
                "element_path": spec_path,
                "matched_files": sorted(matches[element_id]["files"]),
                "matched_by": sorted(matches[element_id]["sources"]),
            }
        )

    return {
        "since": ref,
        "changed_files": sorted(changed_set),
        "elements": affected_rows,
        "unchanged": unchanged_ids,
        "updated": updated_ids,
        "summary": {
            "changed_files": len(changed_set),
            "affected": len(affected_rows),
            "unchanged": len(unchanged_ids),
            "updated": len(updated_ids),
        },
    }
