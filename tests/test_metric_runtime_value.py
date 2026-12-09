"""COM-573 AC-1: compute_metrics gives a metric's run-time value as an
aggregate of operation events over the window, via the `measures` link.



"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from src.journal.store import append_op_event
from src.mcp.metrics import compute_metrics
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import implements_module, verifies

implements_module("COM-573")


def _project(tmp_path, events):
    store = FilesystemStorage(tmp_path)
    store.write_element(
        Element(
            id="GAU-900",
            aspect="metrics",
            element_type="gauge",
            title="g",
            status=ElementStatus.REVIEWED,
            relationships={
                "measures": [RelationshipEntry(role="measures", target="MOD-900")]
            },
        )
    )
    # Operation events live in the one op_events schema (COM-842); the
    # metric reads them through query_runtime, so write them the same way.
    for element_id, time_unix_ms in events:
        append_op_event(
            tmp_path,
            {
                "ts": datetime.fromtimestamp(time_unix_ms / 1000, UTC).isoformat(),
                "element_id": element_id,
                "operation": "op",
                "event": "op/done",
                "level": "info",
                "message": "op",
                "run_id": "r",
                "outcome": "ok",
                "host": "default",
                "origin": "live",
            },
        )
    return store


def test_metric_runtime_value_counts_window(tmp_path):
    store = _project(
        tmp_path,
        [
            ("MOD-900.run", 9_000),
            ("MOD-900", 9_500),
            ("MOD-900.run", 100),
            ("X", 9_000),
        ],
    )
    m = compute_metrics(store, window_ms=2_000, now_ms=10_000)
    assert m.runtime_values["GAU-900"] == 2


def test_metric_runtime_value_empty_without_events(tmp_path):
    store = _project(tmp_path, [])
    m = compute_metrics(store, window_ms=2_000, now_ms=10_000)
    assert m.runtime_values["GAU-900"] is None


def test_metric_runtime_value_unavailable_storage(tmp_path, monkeypatch):
    store = _project(tmp_path, [("MOD-900", 9_500)])

    def boom(*a, **k):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr("src.mcp.runtime_tools.query_runtime", boom)
    m = compute_metrics(store, window_ms=2_000, now_ms=10_000)
    assert "GAU-900" not in m.runtime_values
    assert m.runtime_unavailable == ["GAU-900"]
    assert m.alerts_firing == {}


@verifies("COM-2423.stamp_event_origin", note="metric values count only live events.")
def test_metric_runtime_value_only_live_origins(tmp_path):
    """"""
    store = _project(tmp_path, [("MOD-900", 9_500)])
    for origin in (None, "", "unknown", "model_edit", "test_run", "verification_copy"):
        append_op_event(
            tmp_path,
            {
                "ts": datetime.fromtimestamp(9.5, UTC).isoformat(),
                "element_id": "MOD-900",
                "operation": "op",
                "event": "op/done",
                "level": "error",
                "message": "non-live",
                "outcome": "error",
                "host": "default",
                "origin": origin,
            },
        )
    metrics = compute_metrics(store, window_ms=2_000, now_ms=10_000)
    assert metrics.runtime_values["GAU-900"] == 1
