"""Declared code locations (element attribute ``code_locations``) and provenance.source: stale report, sync repair, write check."""

import ast
import contextvars
import os
import re
from pathlib import Path
from typing import Any

from src.storage.models import Element, Provenance
from src.tracing import implements, implements_module

implements_module("COM-1803")


ATTRIBUTE = "code_locations"
_LINE_SUFFIX_RE = re.compile(r"^(.*?)(:\d+(?:[-:]\d+)?)$")
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
_SYNC_ALLOWED_MISSING: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "_SYNC_ALLOWED_MISSING", default=frozenset()
)


class StaleCodeLocationError(ValueError):
    """A write declared a code location to a file that does not exist."""


def _path(entry) -> str:
    return str(entry.get("path", "") if isinstance(entry, dict) else entry)


def _split_provenance_source(raw: str) -> tuple[str, str] | None:
    """Return ``(rel_path, line_suffix)`` if ``raw`` names a file path, else None."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return None
    match = _LINE_SUFFIX_RE.match(cleaned)
    if match:
        path_part, suffix = match.group(1), match.group(2)
    else:
        path_part, suffix = cleaned, ""
    if not path_part or "://" in path_part or ":" in path_part:
        return None
    path_part = path_part.replace("\\", "/")
    while path_part.startswith("./"):
        path_part = path_part[2:]
    if "/" not in path_part and not Path(path_part).suffix:
        return None
    return path_part, suffix


def _provenance_paths(element: Element) -> list[tuple[str, str, str]]:
    """Return ``(raw, path_part, suffix)`` for file-like provenance entries."""
    prov = element.provenance
    if prov is None:
        return []
    raw_entries: list[str] = []
    if prov.source:
        raw_entries.append(prov.source)
    for item in prov.sources or ():
        if item and item not in raw_entries:
            raw_entries.append(item)
    result: list[tuple[str, str, str]] = []
    for raw in raw_entries:
        split = _split_provenance_source(raw)
        if split is not None:
            result.append((raw, split[0], split[1]))
    return result


def _provenance_symbol_anchors(element: Element) -> list[str]:
    """Return deduplicated stable symbol anchors from ``element.provenance``."""
    prov = element.provenance
    if prov is None:
        return []
    anchors: list[str] = []
    if prov.symbol:
        anchors.append(prov.symbol)
    for item in prov.symbols or ():
        if item and item not in anchors:
            anchors.append(item)
    return anchors


def _normalize_anchor_path(raw_path: str, project_path: Path) -> str:
    """Normalize a file or dotted module path from a symbol anchor."""
    path_part = str(raw_path or "").strip().replace("\\", "/")
    while path_part.startswith("./"):
        path_part = path_part[2:]
    if path_part and "/" not in path_part and not Path(path_part).suffix:
        py_candidate = path_part.replace(".", "/") + ".py"
        if (project_path / py_candidate).is_file():
            return py_candidate
        pkg_candidate = path_part.replace(".", "/") + "/__init__.py"
        if (project_path / pkg_candidate).is_file():
            return pkg_candidate
    return path_part


def _parse_symbol_anchor(
    raw: str, element: Element, project_path: Path
) -> tuple[str, str]:
    """Split a symbol anchor into ``(rel_path, symbol_name)``."""
    cleaned = str(raw or "").strip()
    if "::" in cleaned:
        path_part, symbol_name = cleaned.split("::", 1)
        return _normalize_anchor_path(path_part, project_path), symbol_name.strip()
    prov_paths = _provenance_paths(element)
    rel_path = prov_paths[0][1] if prov_paths else ""
    return rel_path, cleaned


def _extract_route_anchors(node: ast.AST) -> list[str]:
    """Return HTTP route strings (e.g. ``POST /invoices``) from function decorators."""
    routes: list[str] = []
    for dec in getattr(node, "decorator_list", ()):
        if not isinstance(dec, ast.Call):
            continue
        func = dec.func
        attr = func.attr.lower() if isinstance(func, ast.Attribute) else ""
        if not dec.args or not isinstance(dec.args[0], ast.Constant):
            continue
        route_path = dec.args[0].value
        if not isinstance(route_path, str):
            continue
        if attr in _HTTP_METHODS:
            routes.append(f"{attr.upper()} {route_path}")
        elif attr == "route":
            methods: list[str] = []
            for kw in dec.keywords:
                if kw.arg == "methods" and isinstance(
                    kw.value, (ast.List, ast.Tuple, ast.Set)
                ):
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            methods.append(elt.value.upper())
            for method in methods or ["GET"]:
                routes.append(f"{method} {route_path}")
    return routes


def _find_symbol_in_python_file(file_path: Path, symbol_name: str) -> int | None:
    """Return 1-based line number of ``symbol_name`` in a Python file, else None."""
    try:
        text = file_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(text)
    except (OSError, SyntaxError):
        return None

    exact_match: int | None = None
    unqualified_match: int | None = None

    def _visit(body: list[ast.stmt], scope: list[str]) -> None:
        nonlocal exact_match, unqualified_match
        for node in body:
            if isinstance(node, ast.ClassDef):
                qual = ".".join([*scope, node.name])
                if symbol_name == qual:
                    exact_match = node.lineno
                elif "." not in symbol_name and symbol_name == node.name:
                    if unqualified_match is None:
                        unqualified_match = node.lineno
                _visit(node.body, [*scope, node.name])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = ".".join([*scope, node.name])
                if symbol_name == qual:
                    exact_match = node.lineno
                elif "." not in symbol_name and symbol_name == node.name:
                    if unqualified_match is None:
                        unqualified_match = node.lineno
                for route in _extract_route_anchors(node):
                    if symbol_name == route:
                        exact_match = node.lineno

    _visit(tree.body, [])
    return exact_match if exact_match is not None else unqualified_match


def _find_symbol_in_file(file_path: Path, symbol_name: str) -> int | None:
    """Return 1-based line number of ``symbol_name`` in ``file_path``, else None."""
    if not file_path.is_file() or not symbol_name:
        return None
    if file_path.suffix == ".py":
        return _find_symbol_in_python_file(file_path, symbol_name)
    from src.code_index import symbol_search

    symbol_search._load_parsers()
    parser_entry = symbol_search._cache_parsers.get(file_path.suffix)
    if parser_entry is None:
        return None
    _lang, parse_fn = parser_entry
    try:
        _, symbols = parse_fn(file_path)
    except Exception:
        return None
    short_name = symbol_name.split(".")[-1]
    for sym in symbols:
        if sym.name == symbol_name:
            return int(sym.line)
    if short_name != symbol_name:
        for sym in symbols:
            if sym.name == short_name:
                return int(sym.line)
    return None


@implements("COM-2968", "COM-2968.resolve_code_location_anchor", "COM-2565")
def resolve_code_location_anchor(
    element: Element,
    project_path: Path,
    *,
    include_markers: bool = True,
    marker_index: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    """Resolve an element's symbol and ``@implements`` anchors against the current tree.

    Resolved anchors carry their live file path and line number so edits above
    a modelled function keep pointing at that function. An anchored symbol that
    was renamed or moved out of its anchor is reported in ``stale`` naming the
    old symbol and is never silently pointed at another line.
    """
    root = Path(project_path)
    resolved: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    prefix = f"{element.id}."
    element_markers: list[tuple[str, Any]] | None = None

    def _get_element_markers(index: dict[str, list[Any]]) -> list[tuple[str, Any]]:
        items: list[tuple[str, Any]] = []
        for key, bindings in index.items():
            if key == element.id or key.startswith(prefix):
                for b in bindings:
                    items.append((key, b))
        return items

    for raw_anchor in _provenance_symbol_anchors(element):
        rel_path, symbol_name = _parse_symbol_anchor(raw_anchor, element, root)
        if not symbol_name:
            continue
        if rel_path:
            target = root / rel_path
            if not target.is_file():
                stale.append(
                    {
                        "anchor": raw_anchor,
                        "kind": "symbol",
                        "path": rel_path,
                        "symbol": symbol_name,
                        "reason": "file_not_found",
                    }
                )
                continue
            line = _find_symbol_in_file(target, symbol_name)
            if line is None:
                stale.append(
                    {
                        "anchor": raw_anchor,
                        "kind": "symbol",
                        "path": rel_path,
                        "symbol": symbol_name,
                        "reason": "symbol_not_found",
                    }
                )
            else:
                resolved.append(
                    {
                        "anchor": raw_anchor,
                        "kind": "symbol",
                        "path": rel_path,
                        "symbol": symbol_name,
                        "line": line,
                        "location": f"{rel_path}:{line}",
                    }
                )
        else:
            # Bare symbol anchor without a file path: search only files already
            # associated with this element (declared code_locations and held
            # markers) rather than walking the entire repository tree.
            candidate_paths: list[str] = []
            for entry in (element.attributes or {}).get(ATTRIBUTE) or ():
                cand = _path(entry)
                if cand and cand not in candidate_paths:
                    candidate_paths.append(cand)
            if marker_index is not None:
                if element_markers is None:
                    element_markers = _get_element_markers(marker_index)
                for _key, binding in element_markers:
                    cand = getattr(binding, "rel_path", "")
                    if cand and cand not in candidate_paths:
                        candidate_paths.append(cand)
            matches: list[tuple[str, int]] = []
            for cand in candidate_paths:
                fp = root / cand
                if not fp.is_file():
                    continue
                line = _find_symbol_in_file(fp, symbol_name)
                if line is not None:
                    matches.append((cand, line))
            if len(matches) == 1:
                found_path, found_line = matches[0]
                resolved.append(
                    {
                        "anchor": raw_anchor,
                        "kind": "symbol",
                        "path": found_path,
                        "symbol": symbol_name,
                        "line": found_line,
                        "location": f"{found_path}:{found_line}",
                    }
                )
            else:
                stale.append(
                    {
                        "anchor": raw_anchor,
                        "kind": "symbol",
                        "path": "",
                        "symbol": symbol_name,
                        "reason": "symbol_not_found"
                        if not matches
                        else "ambiguous_symbol",
                    }
                )

    if include_markers and root.is_dir():
        if marker_index is None:
            from src.code_index.bindings import refresh_held_index

            marker_index = refresh_held_index(root)
        if element_markers is None:
            element_markers = _get_element_markers(marker_index)
        for key, b in element_markers:
            resolved.append(
                {
                    "anchor": f"@implements {key}",
                    "kind": "marker",
                    "path": b.rel_path,
                    "symbol": b.symbol,
                    "line": b.line,
                    "location": f"{b.rel_path}:{b.line}",
                }
            )

    return {
        "element_id": element.id,
        "resolved": resolved,
        "stale": stale,
        "is_stale": bool(stale),
    }


@implements("COM-2968")
def stale_symbol_anchors(element: Element, project_path: Path) -> list[str]:
    """Symbol anchors of ``element`` that no longer resolve in ``project_path``."""
    if not _provenance_symbol_anchors(element):
        return []
    resolution = resolve_code_location_anchor(
        element, Path(project_path), include_markers=False
    )
    return [entry["anchor"] for entry in resolution["stale"]]


@implements("COM-1803")
def missing_paths(element: Element, project_path: Path) -> list[str]:
    """Declared paths of the element that name no file in the tree."""
    entries = (element.attributes or {}).get(ATTRIBUTE) or []
    return [p for p in map(_path, entries) if not (Path(project_path) / p).is_file()]


@implements("COM-1803", "COM-2968")
def missing_all_paths(element: Element, project_path: Path) -> list[str]:
    """Missing paths across declared ``code_locations``, ``provenance.source``, and stale symbol anchors."""
    root = Path(project_path)
    missing: list[str] = []
    for p in missing_paths(element, root):
        if p not in missing:
            missing.append(p)
    for _raw, path_part, _suffix in _provenance_paths(element):
        if not (root / path_part).is_file() and path_part not in missing:
            missing.append(path_part)
    for anchor in stale_symbol_anchors(element, root):
        if anchor not in missing:
            missing.append(anchor)
    return missing


@implements("COM-1803")
def check_write(element: Element, project_path: Path) -> None:
    """Refuse a write declaring a code location to a nonexistent file."""
    allowed = _SYNC_ALLOWED_MISSING.get()
    missing = [p for p in missing_paths(element, project_path) if p not in allowed]
    if missing:
        raise StaleCodeLocationError(
            f"{element.id}: code location to nonexistent file: {', '.join(missing)}"
        )


@implements("COM-1803", "COM-2968")
def stale_report(storage, project_path: Path, *, elements=None) -> dict:
    """Count of elements with stale code locations, provenance.source, or symbol anchors."""
    stale = {}
    items = (
        (storage.read_element(summary.id) for summary in storage.list_all())
        if elements is None
        else elements
    )
    for element in items:
        missing = missing_all_paths(element, project_path)
        if missing:
            stale[element.id] = missing
    return {"count": len(stale), "elements": stale}


def _find_moved(project_path: Path, missing: str) -> str | None:
    """The single file in the tree sharing the missing file's name, else None."""
    name = Path(missing).name
    found = []
    for root, dirs, files in os.walk(project_path):
        dirs[:] = [
            d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}
        ]
        if name in files:
            found.append(str((Path(root) / name).relative_to(project_path)))
    return found[0] if len(found) == 1 else None


@implements("COM-1803")
def sync_code_locations(
    storage, project_path: Path, *, drop_missing: bool = True
) -> dict:
    """Re-point moved ``code_locations`` and ``provenance.source`` paths.

    When ``drop_missing=True`` (default), unfound ``code_locations`` entries are
    dropped. When ``drop_missing=False``, unfound entries are kept so deleted or
    ambiguous files remain reported.
    """
    project_path = Path(project_path)
    repointed: dict[str, dict[str, str]] = {}
    removed: dict[str, list[str]] = {}
    for element_id in stale_report(storage, project_path)["elements"]:
        element = storage.read_element(element_id)
        locs_changed = False
        prov_changed = False
        kept_missing_locs: list[str] = []

        if ATTRIBUTE in (element.attributes or {}) and element.attributes[ATTRIBUTE]:
            kept = []
            for entry in element.attributes[ATTRIBUTE]:
                path = _path(entry)
                if (project_path / path).is_file():
                    kept.append(entry)
                    continue
                moved = _find_moved(project_path, path)
                if moved:
                    kept.append(
                        {**entry, "path": moved} if isinstance(entry, dict) else moved
                    )
                    repointed.setdefault(element_id, {})[path] = moved
                    locs_changed = True
                elif drop_missing:
                    removed.setdefault(element_id, []).append(path)
                    locs_changed = True
                else:
                    kept.append(entry)
                    kept_missing_locs.append(path)
            if locs_changed:
                element.attributes[ATTRIBUTE] = kept

        if element.provenance is not None:
            old_source = element.provenance.source
            old_sources = list(element.provenance.sources)

            def _repair_prov_entry(raw: str) -> str:
                nonlocal prov_changed
                split = _split_provenance_source(raw)
                if split is None:
                    return raw
                path_part, suffix = split
                if (project_path / path_part).is_file():
                    return raw
                moved = _find_moved(project_path, path_part)
                if moved:
                    repointed.setdefault(element_id, {})[path_part] = moved
                    prov_changed = True
                    return f"{moved}{suffix}"
                return raw

            new_source = _repair_prov_entry(old_source) if old_source else ""
            new_sources = [_repair_prov_entry(s) for s in old_sources]
            if prov_changed:
                element.provenance = Provenance(
                    source=new_source,
                    sources=new_sources,
                    symbol=element.provenance.symbol,
                    symbols=list(element.provenance.symbols),
                    origin_project=element.provenance.origin_project,
                    origin_event=element.provenance.origin_event,
                    confidence=element.provenance.confidence,
                )

        if locs_changed or prov_changed:
            token = _SYNC_ALLOWED_MISSING.set(frozenset(kept_missing_locs))
            try:
                if prov_changed:
                    try:
                        storage.write_element(
                            element, intent="update", replace_provenance=True
                        )
                    except TypeError:
                        storage.write_element(element, intent="update")
                else:
                    storage.write_element(element, intent="update")
            finally:
                _SYNC_ALLOWED_MISSING.reset(token)

    after = stale_report(storage, project_path)
    result = {
        "repointed": repointed,
        "removed": removed,
        "count": after["count"],
    }
    if not drop_missing:
        result["elements"] = after["elements"]
    return result
