"""purge_empty_criteria: remove acceptance criteria that check nothing.

Removes every acceptance criterion of a live element that has no command, no
judge prompt and no expected text (the criteria migrated from the old system
among them). Idempotent: a second run finds nothing and writes nothing.


"""

from __future__ import annotations

from typing import Any

from src.mcp.validator import is_empty_criterion
from src.storage.adapter import StorageAdapter
from src.storage.models import ElementStatus
from src.storage.queries import load_all_elements
from src.tracing import implements_module

implements_module("COM-2060")


def purge_empty_criteria(storage: StorageAdapter) -> dict[str, Any]:
    """Drop every empty criterion; return ``{"status", "removed": [ids]}``."""
    removed: list[str] = []
    for element in load_all_elements(storage):
        if element.status == ElementStatus.DEPRECATED:
            continue
        raw = (element.attributes or {}).get("acceptance")
        criteria = [raw] if isinstance(raw, dict) else raw
        if not isinstance(criteria, list):
            continue
        kept = [c for c in criteria if not is_empty_criterion(c)]
        if len(kept) == len(criteria):
            continue
        for index, criterion in enumerate(criteria):
            if is_empty_criterion(criterion):
                label = str(criterion.get("id") or "").strip() or f"#{index + 1}"
                removed.append(f"{element.id}#{label}")
        element.attributes["acceptance"] = kept
        storage.write_element(element)
    return {"status": "ok", "removed": removed}
