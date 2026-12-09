"""COM-2596: operation events below error are written only while the element is not confirmed."""

import time
from pathlib import Path

import pytest

from src import tracing


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_status_snapshots", {})
    monkeypatch.setattr(tracing, "_status_snapshots_roots", {str(tmp_path)})
    return tmp_path


def _set(root: Path, confirmed=(), overrides=None):
    tracing._status_snapshots[str(root)] = (frozenset(confirmed), overrides or {})


def test_confirmed_element_is_gated_and_others_are_not(root):
    _set(root, {"COM-1"})
    assert tracing.gate_op_events_by_status("COM-1", root) is True
    assert tracing.gate_op_events_by_status("COM-2", root) is False


def test_no_snapshot_yet_gates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_status_snapshots", {})
    monkeypatch.setattr(tracing, "_status_snapshots_roots", {str(tmp_path)})
    assert tracing.gate_op_events_by_status("COM-1", tmp_path) is False


def test_ttl_override_turns_logging_on_until_it_ends(root):
    now_ms = time.time() * 1000
    _set(root, {"COM-1"}, {"COM-1": [("default", now_ms + 60_000)]})
    assert tracing.gate_op_events_by_status("COM-1", root) is False
    _set(root, {"COM-1"}, {"COM-1": [("default", now_ms - 1)]})
    assert tracing.gate_op_events_by_status("COM-1", root) is True


def test_leaving_confirmed_logs_again_after_refresh(root):
    _set(root, {"COM-1"})
    assert tracing.gate_op_events_by_status("COM-1", root) is True
    _set(root, set())
    assert tracing.gate_op_events_by_status("COM-1", root) is False


def test_gated_call_does_no_lookup_and_emits_no_started_or_finished(root, monkeypatch):
    _set(root, {"COM-1"})
    monkeypatch.setattr(tracing, "_process_project", root)
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    events = []
    monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: events.append(a))
    monkeypatch.setattr(
        tracing, "finish_operation_event", lambda *a, **k: events.append(a)
    )

    def boom(*a, **k):
        raise AssertionError("call-time lookup")

    monkeypatch.setattr(tracing, "_model_operation_read_only", boom)
    monkeypatch.setattr(tracing, "get_trace", boom)
    with tracing.start_span("COM-1.op"):
        pass
    assert events == []


def test_gated_call_still_writes_error_event(root, monkeypatch):
    _set(root, {"COM-1"})
    monkeypatch.setattr(tracing, "_process_project", root)
    events = []
    monkeypatch.setattr(
        tracing, "finish_operation_event", lambda *a, **k: events.append(a)
    )
    with pytest.raises(ValueError):
        with tracing.start_span("COM-1.op", silent=False):
            raise ValueError("x")
    assert [e[0] for e in events] == ["op/failed"]
