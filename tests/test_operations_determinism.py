"""Deterministic edge-case tests: registry/import check, op events, span tree, trace inheritance."""

import asyncio

import pytest
import structlog

from src import tracing
from src.tracing import (
    _operation_registry,
    implements,
    implements_module,
    operation_registry,
    resolve_trace_level,
    verifies,
)

implements_module("COM-546", "COM-547", "COM-549", "COM-548")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    saved_logging = structlog.get_config()
    saved_registry = dict(_operation_registry)
    _operation_registry.clear()
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    # COM-1061 caps operation events per process. Earlier files in the serial
    # run may exhaust that budget; these span checks need a fresh test process's
    # quota, just as they get when this file runs on its own (REQ-216).
    monkeypatch.setattr(tracing, "_rate_window", [0.0, 0, False])
    # COM-758: info events are recorded only at effective level info or finer.
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "info")
    yield
    _operation_registry.clear()
    _operation_registry.update(saved_registry)
    structlog.configure(**saved_logging)


@pytest.fixture
@verifies("COM-758")
def events(monkeypatch):
    """Records handed to the event-store writer (COM-842), in emit order."""
    captured = []

    class _Queue:
        unfinished_tasks = 0  # Captured records are consumed synchronously.

        def put(self, item):
            captured.append(item[1])

    monkeypatch.setattr(tracing, "_op_event_queue", _Queue())
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    return captured


def test_known_address_registers_in_strict_mode(monkeypatch):
    monkeypatch.setattr(tracing, "_model_has_operation", lambda *a, **k: True)

    @implements("COM-546.known_op")
    def known_op():
        return 1

    assert "COM-546.known_op" in operation_registry()
    assert known_op.__implements__ == "COM-546.known_op"


def test_unresolvable_model_skips_check(monkeypatch):
    monkeypatch.setattr(tracing, "_model_has_operation", lambda *a, **k: None)

    @implements("COM-546.anything")
    def anything(): ...

    assert "COM-546.anything" in operation_registry()


def test_rejected_address_is_not_registered(monkeypatch):
    monkeypatch.setattr(tracing, "_model_has_operation", lambda *a, **k: False)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: False)
    with pytest.raises(ValueError):

        @implements("COM-546.ghost")
        def ghost(): ...

    assert operation_registry() == {}


def test_failed_inner_span_parent_and_run_id_reset(monkeypatch, events):
    monkeypatch.setattr(tracing, "_model_has_operation", lambda *a, **k: True)

    @implements("COM-549.bad_inner")
    def bad_inner():
        raise RuntimeError("x")

    @implements("COM-549.safe_outer")
    def safe_outer():
        with pytest.raises(RuntimeError):
            bad_inner()

    safe_outer()
    outer = events[0]
    failed = next(e for e in events if e["event"] == "op/failed")
    assert failed["parent_span_id"] == outer["span_id"]
    assert {e["run_id"] for e in events} == {outer["run_id"]}
    assert tracing._run_id.get() is None and tracing._span_id.get() is None

    events.clear()
    safe_outer()
    assert events[0]["run_id"] != outer["run_id"]


def test_async_span_tree(monkeypatch, events):
    monkeypatch.setattr(tracing, "_model_has_operation", lambda *a, **k: True)

    @implements("COM-549.a_inner")
    async def a_inner():
        return 1

    @implements("COM-549.a_outer")
    async def a_outer():
        return await a_inner()

    assert asyncio.run(a_outer()) == 1
    assert [e["event"] for e in events] == [
        "op/started",
        "op/started",
        "op/finished",
        "op/finished",
    ]
    assert events[1]["parent_span_id"] == events[0]["span_id"]
    assert len({e["run_id"] for e in events}) == 1
    assert "duration_ms" in events[2]


def test_trace_inheritance_three_levels_and_cycle(tmp_path, monkeypatch):
    d = tmp_path / "aspects" / "modules"
    d.mkdir(parents=True)

    def w(i, parent=None, trace=None):
        lines = ["---", f"id: {i}", "aspect: modules"]
        if parent:
            lines.append(f"parent: {parent}")
        if trace:
            lines.append(f"trace: {trace}")
        (d / f"{i}.md").write_text("\n".join(lines + ["---", ""]))

    w("MOD-1", trace="full")
    w("COM-1", parent="MOD-1")
    w("COM-2", parent="COM-1")
    w("COM-3", parent="COM-2")
    w("COM-8", parent="COM-9")
    w("COM-9", parent="COM-8")
    monkeypatch.chdir(tmp_path)

    assert resolve_trace_level("COM-3") == "full"
    assert resolve_trace_level("COM-8") is None
    assert resolve_trace_level("COM-404") is None


@pytest.fixture(autouse=True)
def _log_begin_end(monkeypatch):
    """Begin/end events are an opt-in logger option (COM-549)."""
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
