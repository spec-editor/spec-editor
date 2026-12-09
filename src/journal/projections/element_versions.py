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

from collections.abc import Callable
from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements


class ElementVersionsProjection:
    """Rebuilds per-element and per-run version history from ``element/changed``."""

    key = "element_versions"

    #: The ``copy`` stamp of the owner process (``process_role()`` of the live copy).
    OWNER_COPY = "blue"
    FOREIGN_WRITE_KIND = "journal/foreign-write"

    def __init__(
        self,
        blob_exists: Callable[[str], bool] | None = None,
        on_foreign_write: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._blob_exists = blob_exists
        self._on_foreign_write = on_foreign_write
        self._store: Any = None
        self._store_project: Any = None
        self._found_blobs: set[str] = set()

    def initial(self) -> dict[str, Any]:
        return {
            "version": 1,
            "elements": {},
            "runs": {},
            "foreign_writes": {},
            "last_seq": 0,
        }

    @implements("COM-1596")
    def count_owner_versions(self, event: JournalEvent) -> str | None:
        """Return ``None`` when ``event`` counts as a version, else the foreign writer's name.

        A version is an ``element/changed`` written by the owner process whose
        ``after_hash`` has a stored blob; every other one is metadata.


        """
        payload = event.payload
        if payload.get("foreign"):
            return str(payload.get("copy") or "unknown")
        copy = payload.get("copy")
        if copy != self.OWNER_COPY:
            return str(copy or "unknown")
        after_hash = payload.get("after_hash")
        if not after_hash or not self._has_blob(after_hash):
            return str(copy)
        return None

    @implements("COM-1596")
    def finalize(self, state: dict[str, Any]) -> dict[str, Any]:
        """Journal one ``journal/foreign-write {writer, count}`` record per foreign writer."""
        reported = state.setdefault("foreign_reported", {})
        for writer, count in state["foreign_writes"].items():
            if reported.get(writer) == count:
                continue
            reported[writer] = count
            self._report(self.FOREIGN_WRITE_KIND, {"writer": writer, "count": count})
        return state

    def _report(self, kind: str, payload: dict[str, Any]) -> None:
        if self._on_foreign_write is not None:
            self._on_foreign_write(kind, payload)
            return
        from src.journal import get_journal
        from src.journal.projections.cache import folding_for_read
        from src.tracing import _bound_project

        if folding_for_read():  # COM-2690: a read writes nothing
            return

        journal = get_journal(_bound_project("element_versions"))
        if journal is not None:
            journal.append(kind, payload)

    @implements("COM-990", note="one store per projection and a memo of found")
    def _has_blob(self, sha: str) -> bool:
        """
        blobs (write-once), so a tail fold does no per-event store set-up or
        repeated lookup."""
        if self._blob_exists is not None:
            return self._blob_exists(sha)
        from src.tracing import _bound_project

        project = _bound_project("element_versions")
        if self._store_project != project:
            from src.storage.content_store import ContentStore

            self._store = ContentStore(project, subdir="blobs")
            self._store_project = project
            self._found_blobs = set()
        elif sha in self._found_blobs:
            return True
        found = self._store.exists(sha)
        if found:
            self._found_blobs.add(sha)
        return found

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        if event.kind != "element/changed":
            state["last_seq"] = event.seq
            return state

        element_id = event.payload.get("element_id")
        if not element_id:
            state["last_seq"] = event.seq
            return state

        foreign = self.count_owner_versions(event)
        if foreign is not None:
            writers = state.setdefault("foreign_writes", {})
            writers[foreign] = writers.get(foreign, 0) + 1
            state["last_seq"] = event.seq
            return state

        action = event.payload.get("action") or "unknown"
        has_hashes = "before_hash" in event.payload or "after_hash" in event.payload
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


def read_element_versions(project_path, *, element_id=None):
    """Read accepted native history when selected; legacy projection when off."""
    try:
        from spec_editor_core_bridge import history
    except ImportError:
        history = None
    if history is not None and history.enabled():
        return history.compatibility_state(project_path, element_id)
    from src.journal.projections import get_projection

    return get_projection(project_path, "element_versions")
