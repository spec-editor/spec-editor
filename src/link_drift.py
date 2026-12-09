"""Drift detection between `@implements` markers in code and the model.



Scans the codebase for `@implements("<address>")` markers and compares them
against a snapshot recorded on the previous run, flagging two kinds of
drift: a previously marked function that has disappeared from the code, and
an address whose element no longer exists in the model. In `--strict` mode
(CI) any drift makes `validate_links` return a non-zero exit code; without
it, the same cases are only listed in the report and the exit code is zero.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from src.code_index.markers import (
    DEFAULT_FILE_TYPES,
    code_file_types,
    resolve_code_roots,
    resolve_marker_symbol,
    scan_comment_markers,
    scan_markers,
)
from src.tracing import implements, implements_module

implements_module("COM-561")


_SNAPSHOT_RELATIVE_PATH = Path(".spec-editor") / "implements_snapshot.json"


@dataclass(frozen=True)
class DriftCase:
    address: str
    reason: str  # "missing_function" | "deleted_element" | "no_markers_found"
    detail: str


@dataclass(frozen=True)
class LinkDriftReport:
    cases: list[DriftCase]
    exit_code: int


@implements("COM-1055", "COM-2059.walk_model_tree")
def _walk_pruned(root: Path, project_root: Path | None = None) -> list[Path]:
    """Every file under ``root`` in sorted order; ignored directories (the
    shared COM-267 list) are pruned before descending, so an ignored
    ``node_modules`` is never listed (COM-1055). Match paths relative to
    the project so nested exclusions also apply to declared code roots.



    """
    from src.agents.evidence.ignored_paths import is_ignored

    root = root.resolve()
    scope = project_root if project_root and root.is_relative_to(project_root) else root
    if is_ignored(root.relative_to(scope)):
        return []
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(scope)
        dirnames[:] = sorted(d for d in dirnames if not is_ignored(rel_dir / d))
        found.extend(Path(dirpath) / name for name in sorted(filenames))
    return sorted(p for p in found if p.is_file())  # vanished files are skipped


@implements("COM-647")
def scan_implements_markers(
    source_roots: str | Path | list[Path],
    file_types: frozenset[str] | None = None,
    *,
    project_root: str | Path | None = None,
) -> dict[str, str]:
    """Map every `@implements` address found under the roots to its function name."""
    roots = (
        [Path(r) for r in source_roots]
        if isinstance(source_roots, list)
        else [Path(source_roots)]
    )
    project = Path(project_root).resolve() if project_root is not None else None
    types = file_types or frozenset(DEFAULT_FILE_TYPES)
    markers: dict[str, str] = {}
    for root in roots:
        for path in _walk_pruned(root, project):
            if path.suffix not in types:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except FileNotFoundError:
                continue  # removed during the walk (COM-2059)
            for marker in (*scan_comment_markers(text), *scan_markers(text, str(path))):
                if marker.form == "jsx":
                    continue
                symbol = resolve_marker_symbol(text, marker.line)
                if symbol:
                    markers[marker.element_id] = symbol
    return markers


def _element_exists(storage: object | None, element_id: str) -> bool:
    """Existence is decided by the storage index, nested element files included."""
    if storage is None:
        return True  # no model present, nothing to check against
    return storage.exists(element_id)  # type: ignore[attr-defined]


def validate_links(
    repo_root: str | Path = ".", strict: bool = False
) -> LinkDriftReport:
    """Detect code/model drift in `@implements` links and (optionally) fail on it.

    The scanned roots are the project's code roots (``resolve_code_roots``).
    """
    root = Path(repo_root).resolve()
    snapshot_path = root / _SNAPSHOT_RELATIVE_PATH
    previous: dict[str, str] = {}
    if snapshot_path.exists():
        previous = json.loads(snapshot_path.read_text(encoding="utf-8"))

    roots = resolve_code_roots(root)
    current = scan_implements_markers(roots, code_file_types(root), project_root=root)
    storage = None
    if (root / "aspects").is_dir():
        from src.storage.filesystem import shared_storage

        storage = shared_storage(root)

    cases: list[DriftCase] = []
    if not current:
        cases.append(
            DriftCase(
                address="",
                reason="no_markers_found",
                detail="no @implements markers found under: "
                + ", ".join(str(r) for r in roots),
            )
        )
    for address, function in previous.items():
        if current.get(address) != function:
            cases.append(
                DriftCase(
                    address=address,
                    reason="missing_function",
                    detail=(
                        f"function '{function}' tagged @implements('{address}') "
                        f"no longer found in the code"
                    ),
                )
            )

    for address in sorted(set(previous) | set(current)):
        element_id = address.split(".", 1)[0]
        if not _element_exists(storage, element_id):
            cases.append(
                DriftCase(
                    address=address,
                    reason="deleted_element",
                    detail=(
                        f"element '{element_id}' referenced by @implements('{address}') "
                        f"no longer exists in the model"
                    ),
                )
            )

    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(
        json.dumps(current, indent=2, sort_keys=True), encoding="utf-8"
    )

    exit_code = 1 if strict and cases else 0
    return LinkDriftReport(cases=cases, exit_code=exit_code)
