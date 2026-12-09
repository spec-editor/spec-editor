"""COM-526: structured events go only through ``emit_op_event``; the old facade is gone."""

import inspect

import src.tracing as tracing
from src.tracing import implements_module

implements_module("COM-526")


def test_structured_log_emitter_removed() -> None:
    assert not inspect.isclass(getattr(tracing, "StructuredLogEmitter", None))
    assert not hasattr(tracing, "_enabled_scenarios")
    assert not hasattr(tracing, "_force_scenario")
    assert callable(tracing.emit_op_event)
