"""Declared code locations (element attribute ``code_locations``): stale report, sync repair, write check."""

import os
from pathlib import Path

from src.storage.models import Element
from src.tracing import implements, implements_module

implements_module("COM-1803")


ATTRIBUTE = "code_locations"


class StaleCodeLocationError(ValueError):
    """A write declared a code location to a file that does not exist."""


def _path(entry) -> str:
    return str(entry.get("path", "") if isinstance(entry, dict) else entry)


@implements("COM-1803")
def missing_paths(element: Element, project_path: Path) -> list[str]:
    """Declared paths of the element that name no file in the tree."""
    entries = (element.attributes or {}).get(ATTRIBUTE) or []
    return [p for p in map(_path, entries) if not (Path(project_path) / p).is_file()]


@implements("COM-1803")
def check_write(element: Element, project_path: Path) -> None:
    """Refuse a write declaring a code location to a nonexistent file."""
    missing = missing_paths(element, project_path)
    if missing:
        raise StaleCodeLocationError(
            f"{element.id}: code location to nonexistent file: {', '.join(missing)}"
        )


@implements("COM-1803")
def stale_report(storage, project_path: Path) -> dict:
    """Count of elements with stale declared code locations."""
    stale = {}
    for summary in storage.list_all():
        element = storage.read_element(summary.id)
        missing = missing_paths(element, project_path)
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
def sync_code_locations(storage, project_path: Path) -> dict:
    """Re-point each stale location to the moved file, or drop it; the report count afterwards is 0."""
    project_path = Path(project_path)
    repointed: dict[str, dict[str, str]] = {}
    removed: dict[str, list[str]] = {}
    for element_id in stale_report(storage, project_path)["elements"]:
        element = storage.read_element(element_id)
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
            else:
                removed.setdefault(element_id, []).append(path)
        element.attributes[ATTRIBUTE] = kept
        storage.write_element(element, intent="update")
    return {
        "repointed": repointed,
        "removed": removed,
        "count": stale_report(storage, project_path)["count"],
    }
