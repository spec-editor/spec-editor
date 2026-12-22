"""run_metrics projection — the class × arm cost table, live-readable (COM-217).

:mod:`src.task_data.run_metrics` and :func:`~src.journal.projections.task_records.run_metrics_table`
already compute this table from the stored :class:`~src.task_data.task_record.TaskRecord`
history; what was missing was a way to read it the same live way
``task_records`` and ``task_attribution`` are read — through
``projection_get`` (:mod:`src.mcp.journal_tools`) — without a caller having
to import the cost-layer modules and assemble a :class:`~src.task_data.task_record.TaskRecordStore`
itself. This projection folds the journal into the same per-attempt records
:class:`~src.journal.projections.task_records.TaskRecordsProjection` does
(:func:`~src.task_data.task_collector.record_from_event`, merged by
:func:`~src.task_data.task_record.merge_records`) and republishes
:func:`~src.task_data.run_metrics.run_metrics`'s dump of them under the key
``run_metrics``, including :attr:`~src.task_data.run_metrics.RunMetricsTable.attribution_categories`
(COM-217) — the category a completed attempt's ``task/attributed`` event
folded onto it, aggregated per category.

State shape::

    {
      "task_records": {task_id: {"attempts": {attempt (as str): <record>}}},
      "table": <RunMetricsTable, dumped>,
      "last_seq": int,
    }


"""

from __future__ import annotations

from typing import Any

from src.journal.models import JournalEvent
from src.task_data.run_metrics import run_metrics
from src.task_data.task_collector import record_from_event
from src.task_data.task_record import TaskRecord, merge_records
from src.tracing import implements, implements_module

implements_module("COM-217")


__all__ = ["RunMetricsProjection"]

_STATE_VERSION = 2  # REQ-167: rebuild with canonical role names.


class RunMetricsProjection:
    """Folds the same attempt records ``task_records`` does, plus their table."""

    key = "run_metrics"

    def initial(self) -> dict[str, Any]:
        return {
            "version": _STATE_VERSION,
            "task_records": {},
            "table": {},
            "last_seq": 0,
        }

    @implements("COM-378", note="economy_get: an event that changes no attempt")
    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        """
        record leaves the table as is, so catching up the journal tail costs
        time proportional to the tail, not tail × accumulated records."""
        state["last_seq"] = event.seq
        record = record_from_event(event)
        if record is None:
            if not state["table"]:
                state["table"] = run_metrics([]).model_dump(mode="json")
            return state
        attempts = state["task_records"].setdefault(record.task_id, {"attempts": {}})[
            "attempts"
        ]
        attempt_key = str(record.attempt)
        stored = attempts.get(attempt_key)
        if stored is not None:
            record = merge_records(TaskRecord.model_validate(stored), record)
        attempts[attempt_key] = record.model_dump(by_alias=True, mode="json")
        state["table_stale"] = True
        return state

    @implements("COM-1553", note="build the table once per folded batch.")
    def finalize(self, state: dict[str, Any]) -> dict[str, Any]:
        """"""
        if state.pop("table_stale", False):
            # Read only: dict.values takes no copy of a read view (COM-2870).
            records = [
                TaskRecord.model_validate(entry)
                for task in dict.values(state["task_records"])
                for entry in task["attempts"].values()
            ]
            state["table"] = run_metrics(records).model_dump(mode="json")
        return state
