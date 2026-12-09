"""Tests for the operations execution layer (COM-546, COM-547)."""

import warnings

import pytest

from src.tracing import (
    _operation_registry,
    extract_signature,
    implements,
    operation_registry,
    verifies,
)


@pytest.fixture(autouse=True)
def _clear_registry():
    saved = dict(_operation_registry)
    _operation_registry.clear()
    yield
    _operation_registry.clear()
    _operation_registry.update(saved)


def _captured(monkeypatch) -> list[dict]:
    """Records handed to the event-store writer (COM-842), in emit order."""
    events: list[dict] = []

    class _Queue:
        unfinished_tasks = 0  # Captured records are consumed synchronously.

        def put(self, item):
            events.append(item[1])

    monkeypatch.setattr("src.tracing._op_event_queue", _Queue())
    monkeypatch.setattr("src.tracing._ensure_op_event_writer", lambda: None)
    return events


@pytest.fixture
def unknown_model(monkeypatch):
    """Force the model lookup to report 'address not found'."""
    monkeypatch.setattr("src.tracing._model_has_operation", lambda *a, **k: False)
    # COM-758: info events are recorded only at effective level info or finer;
    # the level is looked up for the recording host (and project), if any.
    monkeypatch.setattr("src.tracing.get_trace", lambda element_id, *a, **k: "info")
    yield


def test_implements_registry(unknown_model, monkeypatch):
    """@implements("<element>.<operation>") registers the function (COM-546)."""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    @implements("COM-546.do_thing")
    def do_thing():
        return "ok"

    assert "COM-546.do_thing" in operation_registry()
    assert do_thing() == "ok"


def test_implements_registry_strict_mode_raises(unknown_model, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    monkeypatch.setattr("src.tracing._model_has_element", lambda *a, **k: False)
    with pytest.raises(ValueError):

        @implements("COM-546.missing_operation")
        def do_thing(): ...


def test_implements_registry_soft_mode_warns(unknown_model, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        @implements("COM-546.missing_operation")
        def do_thing(): ...

        assert any("COM-546.missing_operation" in str(w.message) for w in caught)


def test_implements_plain_id_wraps_and_supplies_element_id(unknown_model, monkeypatch):
    """A plain element id leaves the function unwrapped with no registry entry (COM-546, COM-838)."""
    from src.tracing import emit_op_event

    events = _captured(monkeypatch)

    @implements("MOD-001")
    def work():
        with pytest.raises(ValueError):
            emit_op_event("test/custom", "error", "no id", operation="op")
        emit_op_event(
            "test/custom", "error", "hi", element_id="MOD-001", operation="op"
        )
        return 1

    assert work.__implements__ == "MOD-001"
    assert work.__emits_op_events__ is False
    assert work() == 1
    assert [e["event"] for e in events] == ["test/custom"]
    assert operation_registry() == {}
    with pytest.raises(ValueError):
        emit_op_event("test/custom", "error", "no id", operation="op")


def test_op_event_by_element_path(unknown_model, monkeypatch):
    """Calling a registered function emits op/started + op/finished|op/failed (COM-547)."""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    events = _captured(monkeypatch)

    @implements("COM-547.do_thing")
    def do_thing(x):
        return x * 2

    @implements("COM-547.fail_thing")
    def fail_thing():
        raise RuntimeError("boom")

    assert do_thing(21) == 42
    with pytest.raises(RuntimeError):
        fail_thing()

    kinds = [e["event"] for e in events]
    assert kinds == ["op/started", "op/finished", "op/started", "op/failed"]

    started, finished = events[0], events[1]
    assert (started["element_id"], started["operation"]) == ("COM-547", "do_thing")
    assert (finished["element_id"], finished["operation"]) == ("COM-547", "do_thing")
    assert finished["run_id"] == started["run_id"]
    assert finished["duration_ms"] is not None

    failed = events[3]
    assert failed["operation"] == "fail_thing"
    assert failed["outcome"] == "error"
    assert "boom" in failed["message"]


def test_op_events_share_run_id_across_nested_calls(unknown_model, monkeypatch):
    """Nested operation calls share one run_id, forming a span tree (COM-547)."""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    events = _captured(monkeypatch)

    @implements("COM-547.inner_op")
    def inner():
        return "inner"

    @implements("COM-547.outer_op")
    def outer():
        return inner()

    outer()

    run_ids = {e["run_id"] for e in events}
    assert len(run_ids) == 1
    assert [e["event"] for e in events] == [
        "op/started",
        "op/started",
        "op/finished",
        "op/finished",
    ]


def test_op_span_tree(unknown_model, monkeypatch):
    """Nested calls form a span tree: the inner span's parent_span_id is the
    outer span's span_id, and all spans of one run share one run_id (COM-549).
    """
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    events = _captured(monkeypatch)

    @implements("COM-549.inner_op")
    def inner():
        return "inner"

    @implements("COM-549.outer_op")
    def outer():
        return inner()

    outer()

    outer_started = next(
        e for e in events if e["operation"] == "outer_op" and e["event"] == "op/started"
    )
    inner_started = next(
        e for e in events if e["operation"] == "inner_op" and e["event"] == "op/started"
    )

    run_ids = {e["run_id"] for e in events}
    assert len(run_ids) == 1

    assert outer_started["parent_span_id"] is None
    assert inner_started["parent_span_id"] == outer_started["span_id"]
    assert inner_started["span_id"] != outer_started["span_id"]

    for e in events:
        assert e["run_id"] == outer_started["run_id"]


def test_extract_signature_reads_actual_code_signature(unknown_model, monkeypatch):
    """extract_signature reports params, return type, errors, file and symbol (COM-574)."""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")

    @implements("COM-574.do_thing")
    def do_thing(name: str, count: int = 1) -> bool:
        """Do the thing.

        Raises:
            ValueError: when name is empty.
        """
        if not name:
            raise ValueError("empty name")
        return count > 0

    result = extract_signature("COM-574.do_thing")

    assert result["address"] == "COM-574.do_thing"
    assert result["symbol"].endswith("do_thing")
    assert result["file_path"].endswith("test_operations.py")
    assert result["parameters"] == [
        {"name": "name", "type": "str"},
        {"name": "count", "type": "int"},
    ]
    assert result["return_type"] == "bool"
    assert result["errors"] == ["ValueError"]


def test_extract_signature_empty_for_unregistered_address(unknown_model):
    """An address without a registered implementation yields an empty signature, not an error (COM-574)."""
    result = extract_signature("COM-574.no_such_operation")

    assert result == {
        "address": "COM-574.no_such_operation",
        "file_path": None,
        "symbol": None,
        "parameters": [],
        "return_type": None,
        "errors": [],
    }


@pytest.fixture(autouse=True)
def _log_begin_end(monkeypatch):
    """Begin/end events are an opt-in logger option (COM-549)."""
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")


@pytest.mark.parametrize("option", [None, "0", "off"])
@verifies(
    "COM-838", note="finish events are always logged; the option only adds op/started."
)
def test_end_events_recorded_with_begin_end_option_off(
    unknown_model, monkeypatch, option
):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    if option is None:
        monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    else:
        monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", option)
    events = _captured(monkeypatch)

    @implements("COM-838.fine")
    def fine():
        return 1

    @implements("COM-838.broken")
    def broken():
        raise KeyError("k")

    assert fine() == 1
    with pytest.raises(KeyError):
        broken()

    assert [e["event"] for e in events] == ["op/finished", "op/failed"]
    assert events[0]["outcome"] == "ok"
    assert events[1]["outcome"] == "error"
    assert all(e["duration_ms"] is not None and e["duration_ms"] >= 0 for e in events)


@verifies("COM-838", note="end events ignore the element's effective level.")
def test_end_events_recorded_at_restrictive_trace_level(unknown_model, monkeypatch):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.delenv("SPEC_EDITOR_LOG_BEGIN_END", raising=False)
    monkeypatch.setattr("src.tracing.get_trace", lambda element_id: "error")
    events = _captured(monkeypatch)

    @implements("COM-838.quiet")
    def quiet():
        return None

    quiet()
    assert [e["event"] for e in events] == ["op/finished"]
    assert events[0]["outcome"] == "ok"
