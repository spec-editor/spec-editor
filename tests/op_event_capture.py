"""The one shared helper that captures operation events in tests.

Core tests take it through the ``capture_op_events`` fixture of
``tests/conftest.py``; plugin tests import ``capture_events`` from here. No
test replaces ``emit_op_event`` by hand.
"""

from __future__ import annotations

from typing import Any

from src.tracing import implements_module, verifies

implements_module("REQ-215")


# Span events of the operation wrapper (op/started, op/finished, op/failed, ...):
# never what a test is about.
_SPAN_PREFIX = "op/"


@verifies("REQ-215")
def capture_events(monkeypatch, kinds=None) -> list[tuple[str, Any]]:
    """Capture ``(kind, payload)`` of every emit_op_event, minus its journal.

    The spans of the operation wrapper are never captured, whatever their
    trace level, and neither is a call the real emit_op_event would drop by
    level, so adding an @implements marker to a function on a test's path
    never changes the captured events. ``kinds``, when given, keeps only
    those event kinds.
    """
    from src import tracing

    events: list[tuple[str, Any]] = []

    def _emit(event, level, message=None, payload=None, **fields):
        if event.startswith(_SPAN_PREFIX):
            return None
        if kinds is not None and event not in kinds:
            return None
        if not (fields.get("delivery") or fields.get("telemetry")):
            effective = fields.get("trace_level") or tracing._DEFAULT_TRACE_LEVEL
            if tracing._level_index(level) > tracing._level_index(effective):
                return None
        events.append((event, payload))
        return None

    monkeypatch.setattr(tracing, "emit_op_event", _emit)
    return events
