"""element_versions projection — per-element version history from element/changed.

Phase 6.1c (``Product/v1-design-and-plan.md`` lines ~520-593): folds
``element/changed`` events (see ``src/storage/filesystem.py``, which now
stamps ``before_hash``/``after_hash``/``path`` — Phase 6.1b) into:

  - ``elements[element_id]``: an ordered ``versions`` list (one entry per
    ``element/changed`` event touching that element, oldest first) plus
    ``current_hash`` — the most recently known ``after_hash``.
  - ``runs[run_id]``: for each run that touched at least one element, the
    set of elements it touched, each with the *first* ``before_hash`` and
    the *most recent* ``after_hash`` seen for that element within that run
    (i.e. already collapsed to "what did this run start/end this element
    at"), plus the ordered list of actions.

An ``element/changed`` event written before Phase 6.1b carries no
``before_hash``/``after_hash`` keys at all (they're optional, for backward
compatibility — see the module docstring in ``src/storage/filesystem.py``).
Such an event still produces a version entry, with ``before_hash``/
``after_hash`` both ``None`` and ``unknown: True`` set, so old history
remains visible rather than silently disappearing.
"""

from __future__ import annotations

from typing import Any

from src.journal.models import JournalEvent


class ElementVersionsProjection:
    """Rebuilds per-element and per-run version history from ``element/changed``."""

    key = "element_versions"

    def initial(self) -> dict[str, Any]:
        return {"elements": {}, "runs": {}, "last_seq": 0}

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        if event.kind != "element/changed":
            state["last_seq"] = event.seq
            return state

        element_id = event.payload.get("element_id")
        if not element_id:
            state["last_seq"] = event.seq
            return state

        action = event.payload.get("action") or "unknown"
        has_hashes = (
            "before_hash" in event.payload or "after_hash" in event.payload
        )
        before_hash = event.payload.get("before_hash")
        after_hash = event.payload.get("after_hash")

        version: dict[str, Any] = {
            "seq": event.seq,
            "ts": event.ts,
            "run_id": event.run_id,
            "agent": event.agent,
            "action": action,
            "before_hash": before_hash,
            "after_hash": after_hash,
        }
        if not has_hashes:
            version["unknown"] = True

        element_entry = state["elements"].setdefault(
            element_id, {"versions": [], "current_hash": None}
        )
        element_entry["versions"].append(version)
        if has_hashes:
            element_entry["current_hash"] = after_hash

        if event.run_id:
            run_entry = state["runs"].setdefault(event.run_id, {"elements": {}})
            run_element = run_entry["elements"].setdefault(
                element_id,
                {
                    "first_before_hash": before_hash,
                    "last_after_hash": after_hash,
                    "actions": [],
                },
            )
            run_element["last_after_hash"] = after_hash
            run_element["actions"].append(action)

        state["last_seq"] = event.seq
        return state
