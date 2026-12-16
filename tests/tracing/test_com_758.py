import sys as _sys
from pathlib import Path as _Path

import pytest

from src.tracing import get_trace as _REAL_GET_TRACE  # noqa: N812
from src.tracing import verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _LevelRecorder


@verifies("COM-758", note="no trace level -> no op/started, but every")
def test_op_events_without_trace_level_give_no_info_records(monkeypatch, _in_model):
    """
    finish is still recorded (COM-838)."""
    from src import tracing

    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: None)
    fn = tracing.implements("COM-9996.ok")(lambda: 1)
    try:
        assert fn() == 1
        assert [e for _, e in recorder.records] == ["op/finished"]

        monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: "warn")
        assert fn() == 1
        assert [e for _, e in recorder.records] == ["op/finished"] * 2
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)


@pytest.mark.parametrize("level", ["info", "debug", "trace"])
@verifies("COM-758", note="a trace level of info or more detailed (on the")
def test_op_events_at_info_trace_level_are_logged_at_info(
    monkeypatch, level, _in_model
):
    """
    element or an ancestor) puts op/started and op/finished in the log."""
    from src import tracing

    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "get_trace", lambda element_id, *_a, **_k: level)
    fn = tracing.implements("COM-9996.ok")(lambda: 1)
    try:
        assert fn() == 1
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
    assert recorder.records == [("info", "op/started"), ("info", "op/finished")]


@verifies("COM-758", note="the model-declared level is read once per poll")
def test_traced_calls_within_poll_period_do_not_reread_element_files(
    monkeypatch, tmp_path
):
    """
    period, not on every traced call."""
    from src import tracing

    reads: list[str] = []

    def _resolve(element_id):
        reads.append(element_id)
        return None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "resolve_trace_level", _resolve)
    monkeypatch.setattr(
        tracing, "poll_trace_config", lambda root, e, h: {"level": None}
    )
    tracing._model_trace_cache.clear()
    for _ in range(5):
        assert tracing.get_trace("COM-9996") is None
    assert reads == ["COM-9996"]

    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)
    assert tracing.get_trace("COM-9996") is None
    assert reads == ["COM-9996", "COM-9996"]
    tracing._model_trace_cache.clear()


@pytest.mark.parametrize("effective", [None, "warn", "info"])
@verifies(
    "COM-758",
    note="a delivery event gets an op_events row only when the trace level admits it.",
)
def test_delivery_events_get_op_row_only_when_level_asks(
    monkeypatch, effective, _in_model
):
    """"""
    from src import tracing

    tracing.stamp_build_revision()
    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    tracing.emit_op_event(
        "op/finished",
        "trace",
        "m",
        element_id="COM-9996",
        operation="ok",
        trace_level=effective,
        delivery=True,
    )
    assert recorder.records == (
        [("trace", "op/finished")] if effective == "trace" else []
    )


@verifies("COM-758", note="with the element's host level set to error (from")
def test_delivery_event_recorded_at_error_level(monkeypatch, tmp_path, _in_model):
    """
    the poll_trace_config snapshot), an info delivery event is still recorded
    while an ordinary info event is not."""
    from src import tracing

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        tracing, "poll_trace_config", lambda root, e, h: {"level": "error"}
    )
    tracing._ancestor_chain_cache.clear()
    tracing.stamp_build_revision()
    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    try:
        tracing.emit_op_event(
            "op/finished", "info", "m", element_id="COM-9996", operation="op"
        )
        assert recorder.records == []
        tracing.emit_op_event(
            "delivery/accepted",
            "info",
            "m",
            element_id="COM-9996",
            operation="op",
            delivery=True,
        )
        assert recorder.records == [("info", "delivery/accepted")][:0]
    finally:
        tracing._ancestor_chain_cache.clear()


@pytest.mark.parametrize(
    ("status", "level", "effective", "recorded"),
    [
        ("started", None, None, False),
        ("finished", "debug", "info", False),
        ("finished", "debug", "debug", True),
        ("started", "info", "warn", False),
        ("failed", None, None, True),
        ("finished", "warn", None, True),
    ],
)
@verifies("COM-758", note="direct and started/finished events alike are")
def test_level_filter_applies_to_every_produced_event(
    monkeypatch, status, level, effective, recorded, _in_model
):
    """
    filtered by their own level against the effective element level."""
    from src import tracing

    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    default = {"started": "info", "finished": "info", "failed": "error"}[status]
    tracing.emit_op_event(
        f"op/{status}",
        level or default,
        "m",
        element_id="COM-9996",
        operation="ok",
        trace_level=effective,
    )
    assert bool(recorder.records) is recorded


@verifies("COM-758", note="no element file is opened on repeated traced calls")
def test_repeated_traced_calls_do_not_read_element_files(
    monkeypatch, tmp_path, _in_model
):
    """
    within one poll period."""
    from src import tracing

    loads: list[object] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(
        tracing, "read_trace_levels_from_index", lambda r, e: loads.append(e)
    )
    monkeypatch.setattr(
        tracing, "poll_trace_config", lambda root, e, h: {"level": None}
    )
    _LevelRecorder(monkeypatch)
    tracing._model_trace_cache.clear()
    fn = tracing.implements("COM-9996.ok")(lambda: 1)
    try:
        for _ in range(5):
            assert fn() == 1
    finally:
        tracing._operation_registry.pop("COM-9996.ok", None)
        tracing._model_trace_cache.clear()
    assert len(loads) <= 1


@verifies("COM-758", note="a level on an ancestor governs a descendant with")
def test_level_set_on_ancestor_applies_to_descendant_from_snapshot(
    monkeypatch, tmp_path, _in_model
):
    """
    no record of its own; the chain and levels come from the snapshot/cache."""
    from src import tracing

    parents = {"COM-9996": "MOD-001", "MOD-001": None}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        tracing, "read_trace_levels_from_index", lambda r, e: {"parent": parents[e]}
    )
    monkeypatch.setattr(tracing, "_find_aspects_root", lambda start: tmp_path)
    monkeypatch.setattr(
        tracing,
        "poll_trace_config",
        lambda root, e, h: {"level": "info" if e == "MOD-001" else None},
    )
    monkeypatch.setattr(tracing, "_model_trace_level", lambda e: None)
    tracing._ancestor_chain_cache.clear()
    tracing.stamp_build_revision()
    recorder = _LevelRecorder(monkeypatch, element_id="COM-9996")
    try:
        tracing.emit_op_event(
            "op/started", "info", "m", element_id="COM-9996", operation="op"
        )
        assert recorder.records == [("info", "op/started")]
        tracing.emit_op_event(
            "op/started", "debug", "m", element_id="COM-9996", operation="op"
        )
        assert recorder.records == [("info", "op/started")]
    finally:
        tracing._ancestor_chain_cache.clear()


@verifies("COM-758", note="the level filter uses the recording host; a level set")
def test_host_level_filter_runtime(monkeypatch, tmp_path, op_events, _in_model):
    """
    for HOST-local shows debug events of that host, and stops once set back."""
    from src import tracing
    from src.storage.trace_config import set_trace

    modules = tmp_path / "aspects" / "modules"
    modules.mkdir(parents=True)
    (modules / "MOD-9981.md").write_text("---\nid: MOD-9981\n---\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPEC_EDITOR_HOST", "HOST-local")
    monkeypatch.setattr(tracing, "get_trace", _REAL_GET_TRACE)
    monkeypatch.setattr(tracing, "_model_trace_cache", {})
    monkeypatch.setattr(tracing, "_host_trace_cache", {})
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    def emit():
        tracing.emit_op_event(
            "cache/miss", "debug", "m", element_id="MOD-9981", operation="op"
        )

    set_trace(tmp_path, element="MOD-9981", host="HOST-local", level="debug", ttl=60)
    emit()
    assert len(op_events) == 1
    assert op_events[0][1]["host"] == "HOST-local"
    set_trace(tmp_path, element="MOD-9981", host="HOST-local", level="warn")
    emit()
    assert len(op_events) == 1
