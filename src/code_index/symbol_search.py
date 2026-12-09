"""Core symbol search: CLASS/FUNCTION/METHOD definitions by name via the
language parsers in :mod:`src.code_index.parsers` (python, typescript, go,
java, kotlin, rust). The one copy — the cycle plugin's MCP handler and the
reengineer worker both call :func:`search_symbol_tool` from here.

"""

from __future__ import annotations

import asyncio
import os
import threading
import time as _time_module
from collections.abc import Callable
from pathlib import Path

from src.agents.evidence.ignored_paths import is_ignored_dir_name
from src.code_index.folder_guard import may_read
from src.config import get_logger
from src.tracing import implements, implements_module

implements_module("COM-2825")

logger = get_logger(__name__)

# {abs_file_path: (mtime_float, [symbol_dict, ...])}
_symbol_cache: dict[str, tuple[float, list[dict]]] = {}
# Resolved code_dir string — cleared when code_dir changes
_cache_code_dir: str = ""
# Cached parser mapping (lazy loaded once)
_cache_parsers: dict[str, tuple[str, Callable]] = {}
# Timestamp of last full rescan (for finding new files)
_last_full_scan: float = 0.0
# Seconds between periodic full rescans
_FULL_SCAN_INTERVAL: float = 30.0
# Thread safety for concurrent MCP requests
_cache_lock: threading.Lock = threading.Lock()

_MAX_RESULTS = 50


def _clear_symbol_cache() -> None:
    """Clear all cached symbol data. Exposed for testing."""
    global _cache_code_dir, _last_full_scan
    _symbol_cache.clear()
    _cache_code_dir = ""
    _cache_parsers.clear()
    _last_full_scan = 0.0


def _load_parsers() -> None:
    """Lazy-load the language parsers into ``_cache_parsers``."""
    if _cache_parsers:
        return
    from src.code_index.parsers.python import parse_python

    _cache_parsers[".py"] = ("python", parse_python)
    try:
        from src.code_index.parsers.go import parse_go
        from src.code_index.parsers.java import parse_java
        from src.code_index.parsers.kotlin import parse_kotlin
        from src.code_index.parsers.rust import parse_rust
        from src.code_index.parsers.typescript import parse_typescript
    except ImportError as exc:  # tree-sitter stack missing: python only
        logger.warning("search_symbol: tree-sitter parsers unavailable", error=str(exc))
        return
    for ext in (".ts", ".tsx", ".js", ".jsx"):
        _cache_parsers[ext] = ("typescript", parse_typescript)
    _cache_parsers[".go"] = ("go", parse_go)
    _cache_parsers[".java"] = ("java", parse_java)
    _cache_parsers[".kt"] = ("kotlin", parse_kotlin)
    _cache_parsers[".kts"] = ("kotlin", parse_kotlin)
    _cache_parsers[".rs"] = ("rust", parse_rust)


def _symbols_to_dicts(
    symbols: list, file_path: Path, root: Path, language: str
) -> list[dict]:
    """Convert CodeSymbol objects to the dicts returned by search_symbol_tool."""
    return [
        {
            "name": sym.name,
            "kind": sym.kind,
            "file": str(file_path.relative_to(root)),
            "line": sym.line,
            "language": language,
            "decorators": getattr(sym, "decorators", [])[:5],
            "docstring": (getattr(sym, "docstring", "") or "")[:200],
        }
        for sym in symbols
    ]


def _cache_cleanup() -> None:
    """Remove cache entries for files that no longer exist."""
    for abs_path in list(_symbol_cache.keys()):
        if not os.path.isfile(abs_path):
            _symbol_cache.pop(abs_path, None)


async def _parse_file_safe(
    file_path: Path, parse_fn: Callable, root: Path, lang_name: str
) -> tuple[str, list[dict]] | None:
    """Parse one file in a worker thread; ``None`` when it cannot be parsed."""
    abs_path = str(file_path)

    def _parse():
        _, symbols = parse_fn(file_path)
        return _symbols_to_dicts(symbols, file_path, root, lang_name)

    try:
        return abs_path, await asyncio.to_thread(_parse)
    except Exception as exc:
        logger.warning(
            "search_symbol: cannot parse file, skipping", path=abs_path, error=str(exc)
        )
        return None


async def _parse_into_cache(
    to_parse: list[tuple[Path, Callable, str]], root: Path
) -> int:
    """Parse ``to_parse`` concurrently and store the results. Returns the count."""
    if not to_parse:
        return 0
    results = await asyncio.gather(
        *(_parse_file_safe(fp, pfn, root, ln) for fp, pfn, ln in to_parse)
    )
    stored = 0
    with _cache_lock:
        for result in results:
            if result is None:
                continue
            abs_path, symbol_dicts = result
            try:
                current_mtime = os.stat(abs_path).st_mtime
            except OSError:
                _symbol_cache.pop(abs_path, None)
                continue
            _symbol_cache[abs_path] = (current_mtime, symbol_dicts)
            stored += 1
    return stored


def _files_to_parse_full(root: Path) -> list[tuple[Path, Callable, str]]:
    """Walk ``root`` and list the files that are new or changed since cached."""
    to_parse: list[tuple[Path, Callable, str]] = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = [dn for dn in dirnames if not is_ignored_dir_name(dn)]
        for fn in filenames:
            suffix = os.path.splitext(fn)[1]
            if suffix not in _cache_parsers:
                continue
            file_path = Path(dirpath) / fn
            # Outside the folder or a secret: never opened (COM-2826).
            if not may_read(root, file_path.relative_to(root)):
                continue
            abs_path = str(file_path)
            try:
                current_mtime = file_path.stat().st_mtime
            except OSError as exc:
                logger.warning(
                    "search_symbol: cannot stat file, skipping",
                    path=abs_path,
                    error=str(exc),
                )
                continue
            cached = _symbol_cache.get(abs_path)
            if cached is not None and cached[0] == current_mtime:
                continue
            lang_name, parse_fn = _cache_parsers[suffix]
            to_parse.append((file_path, parse_fn, lang_name))
    _cache_cleanup()
    return to_parse


def _files_to_parse_incremental() -> list[tuple[Path, Callable, str]]:
    """Cached files whose mtime changed; vanished files leave the cache."""
    changed: list[tuple[Path, Callable, str]] = []
    for abs_path in list(_symbol_cache.keys()):
        try:
            current_mtime = os.stat(abs_path).st_mtime
        except OSError as exc:
            logger.warning(
                "search_symbol: cached file inaccessible, removing from cache",
                path=abs_path,
                error=str(exc),
            )
            _symbol_cache.pop(abs_path, None)
            continue
        if current_mtime != _symbol_cache[abs_path][0]:
            file_path = Path(abs_path)
            if file_path.suffix in _cache_parsers:
                lang_name, parse_fn = _cache_parsers[file_path.suffix]
                changed.append((file_path, parse_fn, lang_name))
    return changed


@implements("COM-2825")
async def search_symbol_tool(code_dir: str, query: str) -> dict:
    """Find CLASS/FUNCTION/METHOD DEFINITIONS by name using AST parsers.

    Uses language-specific parsers (Python AST; TypeScript, Go, Java,
    Kotlin and Rust through tree-sitter) — NOT grep. Returns per symbol:
    name, kind (class/function/method), file path, line number, language,
    decorators and docstring (first 200 chars).

    Lazy mtime-based caching: the first call parses every file; later calls
    re-parse only files whose mtime changed, and a periodic full rescan
    (every 30s) picks up newly created files. Files are parsed in parallel
    via ``asyncio.to_thread()``.

    """
    global _cache_code_dir, _last_full_scan

    d = Path(code_dir).resolve()
    if not d.is_dir():
        return {"error": f"Directory not found: {code_dir}", "symbols": []}

    code_dir_str = str(d)
    with _cache_lock:
        if _cache_code_dir != code_dir_str:
            _clear_symbol_cache()
            _cache_code_dir = code_dir_str
        _load_parsers()

        now = _time_module.time()
        if (now - _last_full_scan) > _FULL_SCAN_INTERVAL:
            _last_full_scan = now
            to_parse = _files_to_parse_full(d)
        else:
            to_parse = _files_to_parse_incremental()

    files_reparsed = await _parse_into_cache(to_parse, d)

    with _cache_lock:
        results: list[dict] = []
        q_lower = query.lower()
        for _mtime, symbol_dicts in _symbol_cache.values():
            for sym in symbol_dicts:
                if q_lower in sym["name"].lower():
                    results.append(sym)
                    if len(results) >= _MAX_RESULTS:
                        break
            if len(results) >= _MAX_RESULTS:
                break

        return {
            "query": query,
            "found": len(results),
            "files_scanned": len(_symbol_cache),
            "files_reparsed": files_reparsed,
            "symbols": sorted(results, key=lambda s: s["name"]),
        }
