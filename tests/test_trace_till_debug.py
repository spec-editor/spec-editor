"""COM-572: trace_till_debug raises debug with ttl and returns run evidence."""

from __future__ import annotations

from pathlib import Path

from src.journal.store import append_op_event
from src.storage import trace_config as tc
from src.storage.trace_till_debug import trace_till_debug


def _seed(tmp_path: Path) -> None:
    """One failed operation of run t1 in the project op-event store (COM-571)."""
    append_op_event(
        tmp_path,
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "element_id": "COM-1",
            "operation": "run",
            "event": "run/done",
            "level": "error",
            "message": "m",
            "run_id": "t1",
            "outcome": "error",
            "payload": {"inputs": {"a": 1}, "outputs": {"b": 2}},
        },
    )


def test_trace_till_debug_raises_level_and_returns_evidence(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=60, trace_id="t1"
    )
    assert result["operations"][0]["inputs"] == {"a": 1}
    assert result["operations"][0]["outputs"] == {"b": 2}
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "debug"


def test_trace_till_debug_level_returns_after_ttl(tmp_path: Path) -> None:
    trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0.001)
    import time

    time.sleep(0.01)
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None


def test_trace_till_debug_requires_ttl(tmp_path: Path) -> None:
    result = trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0)
    assert "error" not in result
    assert "ttl" in result["evidence_missing"]


def test_trace_till_debug_unknown_trace_id_does_not_block(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=60, trace_id="nope"
    )
    assert "error" not in result
    assert "runtime_trace" in result["evidence_missing"]
    assert result["operations"] == []


def test_trace_till_debug_set_trace_refusal_still_collects(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=0, trace_id="t1"
    )
    assert "set_trace" in result["evidence_missing"]
    assert result["operations"][0]["operation"] == "run"
