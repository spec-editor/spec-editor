"""task_attribution projection — run-history index over ``task/attributed``.

COM-095 requires that every ``task/attributed`` event (see
``attribution.events``) be durably visible in run history, indexed by
``task_id``/``attempt``/``category``, and queryable as aggregated
per-category failure statistics. The journal is already the run-history
store (see the ``attribution.events`` module docstring); this
projection is the indexed read-model over it, following the same
``Projection``/``ProjectionCache`` convention as ``element_versions``
(:mod:`src.journal.projections.element_versions`).

Projection state is kept in ``runtime/events.db:journal_projections``;
a missing row folds fresh from the journal through ProjectionCache.

State shape::

    {
      "tasks": {task_id: {"attempts": {attempt (as str): <record>}}},
      "by_category": {category: count},
      "last_seq": int,
    }

where ``<record>`` carries every ``task/attributed`` payload field
(``category``, ``evidence``, ``recommended_action``, ``model``, ``stage``,
``matched_signal``, ``attempt_counted``, ``action``, ``timestamp``) plus
the event's ``seq``/``ts``/``run_id``/``agent``. Exposed read-only via the
``projection_get`` MCP tool (:mod:`src.mcp.journal_tools`) with
``key="task_attribution"`` — no new endpoint needed, that tool already
serves any registered projection by key.


"""

from __future__ import annotations

from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements_module

implements_module("COM-095")


_KIND = "task/attributed"


class TaskAttributionProjection:
    """Rebuilds a task_id/attempt/category index from ``task/attributed``."""

    key = "task_attribution"

    def initial(self) -> dict[str, Any]:
        return {"version": 1, "tasks": {}, "by_category": {}, "last_seq": 0}

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        if event.kind != _KIND:
            state["last_seq"] = event.seq
            return state

        payload = event.payload
        task_id = payload.get("task_id")
        attempt = payload.get("attempt")
        category = payload.get("category")
        if not task_id or attempt is None or not category:
            state["last_seq"] = event.seq
            return state

        attempt_key = str(attempt)
        task_entry = state["tasks"].setdefault(task_id, {"attempts": {}})

        previous = task_entry["attempts"].get(attempt_key)
        if previous is not None:
            prev_category = previous.get("category")
            if prev_category:
                by_category = state["by_category"]
                by_category[prev_category] = max(
                    0, by_category.get(prev_category, 0) - 1
                )

        task_entry["attempts"][attempt_key] = {
            "seq": event.seq,
            "ts": event.ts,
            "run_id": event.run_id,
            "agent": event.agent,
            "task_id": task_id,
            "attempt": attempt,
            # Which run of the attempt this record is: an attempt can fail more
            # than once, since an infrastructure failure spends none of it
            # (COM-094), and the index keeps the last of those runs.
            "attempt_run": payload.get("attempt_run", 1),
            "category": category,
            "evidence": payload.get("evidence", []),
            "recommended_action": payload.get("recommended_action"),
            "model": payload.get("model"),
            "stage": payload.get("stage"),
            "matched_signal": payload.get("matched_signal"),
            "attempt_counted": payload.get("attempt_counted"),
            "action": payload.get("action"),
            "timestamp": payload.get("timestamp"),
        }

        state["by_category"][category] = state["by_category"].get(category, 0) + 1
        state["last_seq"] = event.seq
        return state
