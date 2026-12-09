"""Registry of source files that have no journal creation record (COM-1627).

The Ops tick writes the ids it journalled as ``source/orphan``; ``list_aspect``
leaves them out of the sources backlog.


"""

from __future__ import annotations

import json
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-1627")


REGISTRY_REL = Path("runtime") / "orphan_sources.json"


def load_orphan_sources(project_path: str | Path) -> dict[str, str]:
    """Map of orphan source id to the file's birth time (ISO)."""
    try:
        data = json.loads(
            (Path(project_path) / REGISTRY_REL).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_orphan_sources(project_path: str | Path, orphans: dict[str, str]) -> None:
    path = Path(project_path) / REGISTRY_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(orphans, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


KNOWN_REL = Path("runtime") / "source_records_ok.json"


def load_known_sources(project_path: str | Path) -> dict[str, str]:
    """Sources with a creation record, ``id -> "ok:<ts>"``; never read again."""
    try:
        data = json.loads((Path(project_path) / KNOWN_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_known_sources(project_path: str | Path, known: dict[str, str]) -> None:
    path = Path(project_path) / KNOWN_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(known, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
