"""The code-reading tools the core gives an agent run: get_file_tree,
search_code, read_file and search_symbol over the run's code folder.

Inputs and results follow the reengineer worker's tools. Handlers that a
plugin supplies through ``build_reengineer_tools`` (``src/hooks.py``) take
precedence over these.

"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from src.agents.evidence.ignored_paths import is_ignored
from src.code_index.folder_guard import (
    CodeReadRefusedError,
    guard_code_folder_read,
    may_read,
)
from src.code_index.symbol_search import search_symbol_tool
from src.tracing import implements, implements_module

implements_module("COM-2825")


_TREE_LIMIT = 500
_SEARCH_PAGE = 100
_SEARCH_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".yaml", ".json", ".md")
_SEARCH_NAMES = ("Makefile", "Dockerfile")
_READ_MAX_KB_ENV = "SPEC_EDITOR_READ_FILE_MAX_KB"


def _file_tree(code_dir: Path, subdir: str) -> dict:
    project = code_dir.resolve()
    root = (project / subdir).resolve()
    if not root.is_relative_to(project):
        return {"error": "Directory is outside the code directory", "files": []}
    if not root.exists():
        return {"error": f"Directory not found: {subdir}", "files": []}
    files: list[str] = []
    if not is_ignored(root.relative_to(project)):
        for dirpath, dirnames, filenames in os.walk(root):
            relative = Path(dirpath).relative_to(project)
            dirnames[:] = [n for n in dirnames if not is_ignored(relative / n)]
            files.extend(
                str(relative / name)
                for name in filenames
                if not name.startswith(".") or name == ".env"
            )
    return {
        "root": str(root),
        "count": len(files),
        "files": sorted(files)[:_TREE_LIMIT],
    }


def _search_lines(code_dir: Path, root: Path, regex: re.Pattern[str]) -> list[str]:
    hits: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        relative = Path(dirpath).relative_to(code_dir)
        dirnames[:] = sorted(n for n in dirnames if not is_ignored(relative / n))
        for name in sorted(filenames):
            if not (name.endswith(_SEARCH_SUFFIXES) or name in _SEARCH_NAMES):
                continue
            # A secret or a link out of the folder is never opened (COM-2826).
            if not may_read(code_dir, relative / name):
                continue
            file = Path(dirpath) / name
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{file}:{number}:{line}")
    return hits


def _read_excerpt(
    code_dir: Path,
    file_path: str,
    offset: int,
    limit: int | None,
    start_line: int | None,
    end_line: int | None,
) -> dict:
    try:
        full_path = guard_code_folder_read(code_dir, file_path)
    except CodeReadRefusedError as exc:
        return {"error": str(exc), "content": ""}
    if not full_path.exists():
        return {"error": f"File not found: {file_path}", "content": ""}
    try:
        max_bytes = int(float(os.environ.get(_READ_MAX_KB_ENV, "32")) * 1024)
        content = full_path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": str(exc), "file": file_path, "content": ""}
    lines = content.split("\n")
    total_lines = len(lines)
    if start_line is not None or end_line is not None:
        first = max(1, start_line or 1) - 1
        last = min(total_lines, end_line or total_lines)
    elif offset or limit:
        first = max(0, offset)
        last = min(total_lines, first + limit) if limit else total_lines
    else:
        first, last = 0, total_lines
    excerpt = "\n".join(lines[first:last])
    truncated = False
    if len(excerpt.encode("utf-8")) > max_bytes:
        kept: list[str] = []
        used = 0
        for ln in lines[first:last]:
            used += len(ln.encode("utf-8")) + 1
            if used > max_bytes:
                break
            kept.append(ln)
        last = first + len(kept)
        excerpt = "\n".join(kept)
        truncated = True
    return {
        "file": file_path,
        "size": len(content),
        "total_lines": total_lines,
        "start_line": first + 1,
        "end_line": last,
        "truncated": truncated or last < total_lines or first > 0,
        "content": excerpt,
    }


@implements("COM-2825")
def core_code_reading_tools(code_dir: str | Path) -> dict[str, Callable[..., Any]]:
    """The core's own handlers, bound to ``code_dir``."""
    root = Path(code_dir).resolve()

    async def get_file_tree(subdir: str = "") -> dict:
        return await asyncio.to_thread(_file_tree, root, subdir)

    async def search_code(pattern: str, path: str = "", offset: int = 0) -> dict:
        target = root
        if path:
            target = (root / path).resolve()
            if not target.is_relative_to(root):
                return {"error": "Directory is outside the code directory", "lines": []}
        try:
            regex = re.compile(pattern)
            all_lines = await asyncio.to_thread(_search_lines, root, target, regex)
        except Exception as exc:
            return {"pattern": pattern, "error": str(exc), "lines": []}
        start = max(int(offset or 0), 0)
        lines = all_lines[start : start + _SEARCH_PAGE]
        answer = {
            "pattern": pattern,
            "matches": len(lines),
            "total_matches": len(all_lines),
            "offset": start,
            "lines": lines,
            "truncated": start + len(lines) < len(all_lines),
        }
        if answer["truncated"]:
            answer["next_offset"] = start + len(lines)
        return answer

    async def read_file(
        file_path: str,
        offset: int = 0,
        limit: int | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict:
        return await asyncio.to_thread(
            _read_excerpt, root, file_path, offset, limit, start_line, end_line
        )

    async def search_symbol(query: str) -> dict:
        return await search_symbol_tool(str(root), query)

    return {
        "get_file_tree": get_file_tree,
        "search_code": search_code,
        "read_file": read_file,
        "search_symbol": search_symbol,
    }


@implements("COM-2825.supply_code_reading_tools", "COM-2825", read_only=True)
def supply_code_reading_tools(
    project_path: str,
    code_dir: str | Path,
    plugins: Iterable[Any] | None = None,
) -> dict[str, Callable[..., Any]]:
    """Tool name -> handler for an agent run over ``code_dir``.

    With the core alone the run has get_file_tree, search_code, read_file
    and search_symbol. A handler a plugin returns from
    ``build_reengineer_tools`` replaces the core's one of the same name.

    """
    if plugins is None:
        from src.hooks import get_plugins

        plugins = get_plugins()
    tools = core_code_reading_tools(code_dir)
    for plugin in plugins:
        supplied = plugin.build_reengineer_tools(project_path, str(code_dir))
        if supplied:
            tools.update(supplied)
    return tools
