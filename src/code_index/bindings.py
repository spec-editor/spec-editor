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

implements_module("COM-1033", "MOD-005.code_bindings", "COM-3101", "COM-3100")


_LANGUAGES = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".cs": "csharp",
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
#: project key -> (native generation, built Binding index)
_NATIVE_HELD: dict[str, tuple[int, dict[str, list[Binding]]]] = {}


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


@implements("COM-2587", "COM-2565", "COM-3158", "COM-3161", "COM-3164")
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
        if marker.form in ("module", "decorator", "jsx", "comment")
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

#: project key -> (changed, deleted) paths drained from the watcher but not
#: yet applied; a read serves the held index untouched and the next read
#: applies them, so the request path never re-parses mid-call (COM-2590)
_PENDING: dict[str, tuple[list[str], list[str]]] = {}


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
#: project key -> (ProjectWatcher, [(resolved_code_root, resolved_base), ...], file_types)
_WATCHERS: dict[str, tuple[Any, list[tuple[Path, Path]], set[str]]] = {}


@implements("COM-3101", "COM-3101.watch_project_changes_native")
def watch_project_changes_native(project_path: str | Path) -> Any:
    """Start or return the native notify-crate watcher for a project's code roots."""
    root = Path(project_path).resolve()
    key = str(root)
    with _REFRESH_LOCK:
        existing = _WATCHERS.get(key)
        if existing is not None and existing[0].is_active():
            return existing[0]
    try:
        import spec_editor_core
    except ImportError:
        return None
    factory = getattr(spec_editor_core, "watch_project_changes_native", None)
    if factory is None:
        return None
    code_roots = [r.resolve() for r in resolve_code_roots(root)]
    root_bases = [(cr, root if cr.is_relative_to(root) else cr) for cr in code_roots]
    types = set(code_file_types(root))
    existing_roots = [str(cr) for cr in code_roots if cr.exists()]
    if not existing_roots:
        return None
    try:
        watcher = factory(existing_roots)
    except Exception:
        return None
    with _REFRESH_LOCK:
        existing = _WATCHERS.get(key)
        if existing is not None and existing[0].is_active():
            try:
                watcher.close()
            except Exception:
                pass
            return existing[0]
        _WATCHERS[key] = (watcher, root_bases, types)
    return watcher


@implements("COM-3101")
def stop_project_watcher(project_path: str | Path) -> None:
    """Stop and discard the native watcher for ``project_path`` if active."""
    key = str(Path(project_path).resolve())
    with _REFRESH_LOCK:
        entry = _WATCHERS.pop(key, None)
        _PENDING.pop(key, None)
    if entry is not None:
        try:
            entry[0].close()
        except Exception:
            pass


def _resolve_watched_base(
    path: Path, root_bases: list[tuple[Path, Path]]
) -> Path | None:
    for code_root, base in root_bases:
        if path.is_relative_to(code_root):
            return base
    return None


@implements("COM-3101")
def _apply_watched_changes(
    key: str,
    changed: list[str],
    deleted: list[str],
    root_bases: list[tuple[Path, Path]],
    types: set[str],
) -> dict[str, list[Binding]]:
    """Incrementally re-parse only files reported by the native watcher."""
    from src.agents.evidence.ignored_paths import is_ignored

    root = Path(key)
    dirty = False

    for raw in deleted:
        spath = str(Path(raw).resolve())
        if _HELD_FILES.pop((key, spath), None) is not None:
            dirty = True

    for raw in changed:
        path = Path(raw).resolve()
        if path.suffix not in types:
            continue
        base = _resolve_watched_base(path, root_bases)
        if base is None:
            continue
        scope = root if path.is_relative_to(root) else base
        rel_parts = path.relative_to(scope)
        if any(
            is_ignored(Path(*rel_parts.parts[: i + 1]))
            for i in range(len(rel_parts.parts))
        ):
            continue
        spath = str(path)
        try:
            st = path.stat()
        except OSError:
            if _HELD_FILES.pop((key, spath), None) is not None:
                dirty = True
            continue
        if not path.is_file():
            continue
        sig = (st.st_mtime_ns, st.st_size)
        cached = _HELD_FILES.get((key, spath))
        if cached and cached[0] == sig:
            continue
        rows = _file_bindings(path, base)
        _HELD_FILES[(key, spath)] = (sig, rows)
        dirty = True

    held = _HELD.get(key)
    if not dirty and held is not None:
        return held[1]

    index: dict[str, list[Binding]] = {}
    sigs = []
    for (proj_key, spath), ((mtime, size), rows) in sorted(_HELD_FILES.items()):
        if proj_key != key:
            continue
        sigs.append((spath, mtime, size))
        for b in rows:
            index.setdefault(b.element_id, []).append(b)
    _HELD[key] = (tuple(sigs), index)
    return index


def _watched_change_is_real(key: str, raw: str) -> bool:
    """False when a reported file's stat still matches the indexed one.

    Notify backends (FSEvents especially) can replay events emitted around
    watcher startup; a file whose ``(mtime_ns, size)`` equals the indexed
    signature has not changed since the index was built, so the event carries
    no work. Costs a stat only on a call the watcher already flagged.
    """
    spath = str(Path(raw).resolve())
    try:
        st = Path(spath).stat()
    except OSError:
        return True  # gone or unreadable: the apply drops or re-checks it
    cached = _HELD_FILES.get((key, spath))
    return cached is None or cached[0] != (st.st_mtime_ns, st.st_size)


def _background_refresh(key: str) -> None:
    try:
        refresh_held_index(key)
    finally:
        with _REFRESH_LOCK:
            _REFRESHING.discard(key)


def _schedule_background_refresh(key: str) -> None:
    with _REFRESH_LOCK:
        start = key not in _REFRESHING
        _REFRESHING.add(key)
    if start:
        threading.Thread(target=_background_refresh, args=(key,), daemon=True).start()


@implements("COM-2590", "COM-3101")
def held_index(project_path: str | Path) -> dict[str, list[Binding]]:
    """Element id -> bindings served from the held index, on every path.

    No settings load and no code-file stat on the caller's path: the index is
    built on the first call, then kept current from the native notify watcher
    (COM-3101) or by ``refresh_held_index``, the change notification. Drained
    watcher events are only *recorded* on a read; the following read applies
    them, so a read never re-parses a file mid-call and always hands back the
    index object held when the call began.
    """
    key = str(Path(project_path).resolve())
    if key in _SWEEP:
        return _SWEEP[key]
    held = _HELD.get(key)
    if held is None:
        return refresh_held_index(project_path)
    watcher_entry = _WATCHERS.get(key)
    if watcher_entry is not None and watcher_entry[0].is_active():
        watcher, root_bases, types = watcher_entry
        with _REFRESH_LOCK:
            pending = _PENDING.pop(key, None)
        if pending is not None:
            changed, deleted = pending
            return _apply_watched_changes(key, changed, deleted, root_bases, types)
        events = watcher.drain()
        if events.get("overflow"):
            _schedule_background_refresh(key)
            return held[1]
        changed = [
            raw
            for raw in (events.get("changed") or [])
            if _watched_change_is_real(key, raw)
        ]
        deleted = events.get("deleted") or []
        if changed or deleted:
            with _REFRESH_LOCK:
                prev_changed, prev_deleted = _PENDING.get(key, ([], []))
                _PENDING[key] = (prev_changed + changed, prev_deleted + deleted)
        return held[1]
    if time.monotonic() - _REFRESHED_AT.get(key, 0.0) >= _REFRESH_MIN_S:
        _schedule_background_refresh(key)
    return held[1]


@implements("COM-2590", "COM-3101")
def refresh_held_index(project_path: str | Path) -> dict[str, list[Binding]]:
    """Re-walk the project; only files whose mtime or size changed are parsed again."""
    key = str(Path(project_path).resolve())
    _REFRESHED_AT[key] = time.monotonic()
    with _REFRESH_LOCK:
        _PENDING.pop(key, None)
    watch_project_changes_native(project_path)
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


def _native_code_index_config(
    project_path: str | Path,
) -> tuple[str, list[tuple[str, str]], list[str], list[str], list[str]]:
    from src.agents.evidence.ignored_paths import (
        IGNORED_DIRECTORIES,
        IGNORED_DIRECTORY_SUFFIXES,
    )

    root = Path(project_path).resolve()
    code_roots = [r.resolve() for r in resolve_code_roots(root)]
    root_bases = [
        (str(cr), str(root if cr.is_relative_to(root) else cr)) for cr in code_roots
    ]
    types = sorted(code_file_types(root))
    ignored_dirs = sorted(IGNORED_DIRECTORIES)
    ignored_suffixes = sorted(IGNORED_DIRECTORY_SUFFIXES)
    return str(root), root_bases, types, ignored_dirs, ignored_suffixes


def _rows_to_bindings(
    raw: Mapping[str, list[tuple[str, str, int, str, tuple[str, ...], str]]],
) -> dict[str, list[Binding]]:
    return {
        eid: [
            Binding(
                row[0],
                row[1],
                row[2],
                row[3],
                inputs=tuple(row[4]),
                output=row[5],
            )
            for row in rows
        ]
        for eid, rows in raw.items()
    }


@implements("COM-3100", "COM-3100.build_code_index_native")
def build_code_index_native(project_path: str | Path) -> dict[str, list[Binding]]:
    """Build the project's code binding index via the Rust native parser outside the GIL."""
    import spec_editor_core

    key, root_bases, types, ignored_dirs, ignored_suffixes = _native_code_index_config(
        project_path
    )
    gen, raw = spec_editor_core.build_code_index_native(
        key, root_bases, types, ignored_dirs, ignored_suffixes
    )
    index = _rows_to_bindings(raw)
    _NATIVE_HELD[key] = (gen, index)
    return index


@implements("COM-3100", "COM-3100.held_index_native")
def held_index_native(project_path: str | Path) -> dict[str, list[Binding]]:
    """Return the held code binding index backed by the Rust native code index."""
    key = str(Path(project_path).resolve())
    if key in _SWEEP:
        return _SWEEP[key]
    import spec_editor_core

    cached = _NATIVE_HELD.get(key)
    if cached is not None:
        gen, raw = spec_editor_core.held_index_native(key, known_generation=cached[0])
        if raw is None:
            return cached[1]
        index = _rows_to_bindings(raw)
        _NATIVE_HELD[key] = (gen, index)
        return index

    _, root_bases, types, ignored_dirs, ignored_suffixes = _native_code_index_config(
        project_path
    )
    gen, raw = spec_editor_core.held_index_native(
        key, root_bases, types, ignored_dirs, ignored_suffixes, None
    )
    index = _rows_to_bindings(raw or {})
    _NATIVE_HELD[key] = (gen, index)
    return index


@implements("COM-3100")
def clear_native_code_index(project_path: str | Path | None = None) -> None:
    """Stop the native code-index watcher and clear cached native state."""
    if project_path is None:
        _NATIVE_HELD.clear()
        key = None
    else:
        key = str(Path(project_path).resolve())
        _NATIVE_HELD.pop(key, None)
    try:
        import spec_editor_core
    except ImportError:
        return
    cleaner = getattr(spec_editor_core, "clear_code_index_native", None)
    if cleaner is not None:
        cleaner(key)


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
