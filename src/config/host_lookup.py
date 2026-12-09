"""Find the project's own stand host from host elements and their attributes.

its kind and attributes (``shared_tree``), never by its id.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.storage.queries import iter_aspect_frontmatters
from src.tracing import implements_module

implements_module("REQ-483", note="no host id is written in code; a host is found by")


def _truthy(value: Any) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def shared_tree_host_id(project_path: str | Path) -> str | None:
    """Id of the host element whose stand is the shared working tree, or None.

    Reads the host files of the implementation aspect: the host with a truthy
    ``shared_tree`` attribute, else the first host of kind ``test``.
    """
    first_test: str | None = None
    for meta in iter_aspect_frontmatters(project_path, "implementation"):
        if meta.get("element_type") != "host" or not meta.get("id"):
            continue
        if _truthy(meta.get("shared_tree")):
            return str(meta["id"])
        if first_test is None and meta.get("kind") == "test":
            first_test = str(meta["id"])
    return first_test
