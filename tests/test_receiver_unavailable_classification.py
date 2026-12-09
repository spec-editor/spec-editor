"""tracestorage/receiver-unavailable classification ("""

from src import tracing
from src.journal.models import KNOWN_KINDS
from src.tracing import implements_module

implements_module("COM-1646", note=").")


def test_receiver_unavailable_classification(monkeypatch):
    calls = []
    monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(tracing, "_process_project", None)
    tracing.emit_receiver_unavailable("receiver down", {"mode": "direct-fifo"})
    ((args, kwargs),) = calls
    assert args[0] == "tracestorage/receiver-unavailable"
    assert args[1] == "warning"
    assert kwargs["element_id"] == "COM-1646"  # no bound project, no host element
    assert kwargs["operation"] == "tracestorage/receiver"
    assert kwargs["delivery"] is True
    assert "tracestorage/receiver-unavailable" in KNOWN_KINDS
