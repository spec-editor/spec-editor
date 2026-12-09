"""Incremental projection of ``kpi/sample`` events by KPI id."""

from __future__ import annotations

from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements, implements_module

implements_module("COM-1744")


@implements("COM-1744")
class KpiSamplesProjection:
    """Materialized ``kpi/sample`` observations indexed by KPI id."""

    key = "kpi_samples"

    def initial(self) -> dict[str, Any]:
        return {
            "version": 1,
            "last_seq": 0,
            "samples": {},
        }

    def fold(self, state: dict[str, Any], event: JournalEvent) -> dict[str, Any]:
        state["last_seq"] = event.seq
        if event.kind != "kpi/sample":
            return state
        data = event.payload or {}
        kpi_id = data.get("kpi")
        val = data.get("value")
        if (
            isinstance(kpi_id, str)
            and kpi_id
            and isinstance(val, (int, float))
            and not isinstance(val, bool)
        ):
            state["samples"].setdefault(kpi_id, []).append(
                {"ts": str(event.ts), "value": float(val)}
            )
        return state
