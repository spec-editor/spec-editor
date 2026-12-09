"""Source files under the project's declared code roots."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from src.agents.evidence.ignored_paths import is_ignored
from src.code_index.markers import code_file_types, resolve_code_roots
from src.tracing import implements_module

implements_module("COM-1055")


def iter_code_files(
    project_root: str | Path, *, file_types: frozenset[str] | None = None
) -> Iterator[Path]:
    """Yield source files once, pruning ignored directories before descent.

    Roots and default file types come from COM-1055's resolver. A caller
    that checks a particular language can restrict the file types.
    """
    project = Path(project_root).resolve()
    types = code_file_types(project) if file_types is None else file_types
    seen: set[Path] = set()
    for root in resolve_code_roots(project):
        scope = project if root.is_relative_to(project) else root
        if is_ignored(root.relative_to(scope)):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            directory = Path(dirpath)
            rel = directory.relative_to(scope)
            dirnames[:] = sorted(d for d in dirnames if not is_ignored(rel / d))
            for name in sorted(filenames):
                path = directory / name
                if path.suffix in types and path not in seen and path.is_file():
                    seen.add(path)
                    yield path
