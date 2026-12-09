"""An element's ``@implements`` bindings from the open-core marker scan.




Works without the delivery plugin: the index is built with ``scan_markers``
over ``resolve_code_roots`` and held per file-stat signature, so an
unchanged repository is not re-read.
"""

from __future__ import annotations

import ast
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from src.code_index.markers import (
    code_file_types,
    parse_tree,
    resolve_code_roots,
    resolve_marker_symbol,
    scan_markers,
)
from src.tracing import implements, implements_module

implements_module("COM-1033", "MOD-005.code_bindings")


_LANGUAGES = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".mjs": "javascript",
    ".rs": "rust",
    ".astro": "astro",
    ".md": "markdown",
    ".mdx": "markdown",
    ".css": "css",
    ".html": "html",
    ".yaml": "yaml",
}


@dataclass(frozen=True)
class Binding:
    element_id: str
    rel_path: str
    line: int
    symbol: str
    repo_label: str = ""
    confirmed: bool = True
    inputs: tuple[str, ...] = ()
    output: str = ""


_HELD: dict[str, tuple[tuple, dict[str, list[Binding]]]] = {}
#: (project key, file path) -> ((mtime_ns, size), that file's bindings)
_HELD_FILES: dict[tuple[str, str], tuple[tuple[int, int], list[Binding]]] = {}


def _signature(tree: ast.Module | None, line: int) -> tuple[tuple[str, ...], str]:
    """Parameter names and return type of the function decorated at ``line``."""
    for node in ast.walk(tree) if tree is not None else ():
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            d.lineno <= line <= cast(int, d.end_lineno) for d in node.decorator_list
        ):
            args = node.args
            names = [
                a.arg
                for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)
                if a.arg not in ("self", "cls")
            ]
            names += [a.arg for a in (args.vararg, args.kwarg) if a]
            return tuple(names), ast.unparse(node.returns) if node.returns else ""
    return (), ""


@implements("COM-2587", "COM-2565")
def _file_bindings(path: Path, base: Path) -> list[Binding]:
    """Bindings of one file; the file is parsed once for all its markers."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    rel = path.relative_to(base).as_posix()
    tree = parse_tree(text) if path.suffix == ".py" else None
    return [
        Binding(
            marker.element_id,
            rel,
            marker.line,
            resolve_marker_symbol(text, marker.line, tree=tree) or "",
            inputs=_signature(tree, marker.line)[0],
            output=_signature(tree, marker.line)[1],
        )
        for marker in scan_markers(text, str(path), tree=tree)
        if marker.form in ("module", "decorator", "jsx")
    ]


def _files(project_path: str | Path) -> list[tuple[Path, Path]]:
    from src.link_drift import _walk_pruned

    root = Path(project_path).resolve()
    types = code_file_types(root)
    out: list[tuple[Path, Path]] = []
    for code_root in resolve_code_roots(root):
        base = root if code_root.is_relative_to(root) else code_root
        out.extend(
            (path, base) for path in _walk_pruned(code_root) if path.suffix in types
        )
    return out


#: project key -> the index frozen for the duration of one sweep
_SWEEP: dict[str, dict[str, list[Binding]]] = {}


@implements("COM-2590")
@contextmanager
def held_sweep(project_path: str | Path) -> Iterator[None]:
    """Within the block ``held_index`` loads no settings and stats no file again."""
    key = str(Path(project_path).resolve())
    if key in _SWEEP:
        yield
        return
    _SWEEP[key] = held_index(project_path)
    try:
        yield
    finally:
        _SWEEP.pop(key, None)


#: minimum seconds between two background walks of one project
#: (fingerprint_reuse_ms of local.yaml, 1000)
_REFRESH_MIN_S = 1.0
_REFRESHED_AT: dict[str, float] = {}
_REFRESHING: set[str] = set()
_REFRESH_LOCK = threading.Lock()


def _background_refresh(key: str) -> None:
    try:
        refresh_held_index(key)
    finally:
        with _REFRESH_LOCK:
            _REFRESHING.discard(key)


@implements("COM-2590")
def held_index(project_path: str | Path) -> dict[str, list[Binding]]:
    """Element id -> bindings served from the held index, on every path.

    No settings load and no file walk on the caller's path: the index is built
    on the first call, then refreshed by ``refresh_held_index`` (a change
    notification) or by one background walk at most once per ``_REFRESH_MIN_S``.
    """
    key = str(Path(project_path).resolve())
    if key in _SWEEP:
        return _SWEEP[key]
    held = _HELD.get(key)
    if held is None:
        return refresh_held_index(project_path)
    if time.monotonic() - _REFRESHED_AT.get(key, 0.0) >= _REFRESH_MIN_S:
        with _REFRESH_LOCK:
            start = key not in _REFRESHING
            _REFRESHING.add(key)
        if start:
            threading.Thread(
                target=_background_refresh, args=(key,), daemon=True
            ).start()
    return held[1]


@implements("COM-2590")
def refresh_held_index(project_path: str | Path) -> dict[str, list[Binding]]:
    """Re-walk the project; only files whose mtime or size changed are parsed again."""
    key = str(Path(project_path).resolve())
    _REFRESHED_AT[key] = time.monotonic()
    files = _files(project_path)
    sigs = []
    for p, _ in files:
        st = p.stat()
        sigs.append((str(p), st.st_mtime_ns, st.st_size))
    stats = tuple(sigs)
    held = _HELD.get(key)
    if held and held[0] == stats:
        return held[1]
    index: dict[str, list[Binding]] = {}
    live = set()
    for (path, base), (spath, mtime, size) in zip(files, stats):
        live.add((key, spath))
        cached = _HELD_FILES.get((key, spath))
        if cached and cached[0] == (mtime, size):
            rows = cached[1]
        else:
            rows = _file_bindings(path, base)
            _HELD_FILES[(key, spath)] = ((mtime, size), rows)
        for b in rows:
            index.setdefault(b.element_id, []).append(b)
    for stale in [k for k in _HELD_FILES if k[0] == key and k not in live]:
        del _HELD_FILES[stale]
    _HELD[key] = (stats, index)
    return index


def element_bindings(
    element_id: str,
    index: Mapping[str, list[Any]],
    known: set[str],
    children: list[str] | None = None,
) -> dict[str, Any]:
    """The bindings of ``element_id`` (a MOD-* element aggregates its children).

    A marker naming an id absent from the model is flagged ``drift: "dangling"``.
    """
    ids = [element_id, *(children or [])]
    if children is not None:
        ids += sorted(
            k for k in index if k.startswith(element_id + ".") and k not in ids
        )
    rows = [
        {
            "element_id": eid,
            "path": a.rel_path,
            "line": a.line,
            "symbol": a.symbol,
            "language": _LANGUAGES.get(Path(a.rel_path).suffix, ""),
            "drift": "marker_present" if eid.split(".")[0] in known else "dangling",
        }
        for eid in ids
        for a in index.get(eid, [])
    ]
    out: dict[str, Any] = {"element_id": element_id, "bindings": rows}
    if children:
        out["counts"] = {eid: sum(r["element_id"] == eid for r in rows) for eid in ids}
    return out
