"""COM-897: delivery events are written through emit_op_event and readable at once."""

import ast
import time
from pathlib import Path

from src import tracing
from src.journal.reader import JournalReader
from src.tracing import implements_module

implements_module("COM-897")


ROOT = Path(__file__).resolve().parents[2]
SCANNED = (ROOT / "src", ROOT / "plugins" / "cycle" / "src")


def _sources():
    for base in SCANNED:
        for path in base.rglob("*.py"):
            yield path, ast.parse(path.read_text(encoding="utf-8"))


def test_delivery_emit_uses_the_journal_write_path(bound_project, monkeypatch):
    from src.journal import context

    calls = []
    monkeypatch.setattr(
        context,
        "emit",
        lambda *args, **kwargs: calls.append((args, kwargs)) or object(),
    )
    tracing.emit_op_event(
        "task/queued",
        "info",
        "queued",
        {"task_id": "T-0"},
        element_id="COM-897",
        operation="emit_op_event",
        element_in_model=True,
        delivery=True,
    )
    ((args, fields),) = calls
    revision = tracing.stamp_build_revision()  # COM-2523 stamps every record
    assert args == ("task/queued", {"task_id": "T-0", "build_revision": revision})
    assert fields["project_path"] == str(bound_project)


def test_delivery_emit_op_event_calls_carry_a_model_element_id():
    missing = []
    for path, tree in _sources():
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None))
                == "emit_op_event"
            ):
                continue
            kw = {k.arg: k.value for k in node.keywords}
            if "delivery" not in kw or not isinstance(
                kw.get("element_id"), ast.Constant
            ):
                continue
            eid = kw["element_id"].value.partition(".")[0]
            if tracing._model_has_element(eid) is False:
                missing.append(f"{path.relative_to(ROOT)}:{node.lineno} {eid}")
    assert not missing, missing


def test_delivery_event_is_readable_right_after_emit_without_sleep(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tracing, "_model_has_element", lambda e, *a, **k: True)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o, *a, **k: True)
    tracing.emit_op_event(
        "task/queued",
        "info",
        "queued",
        {"task_id": "T-1"},
        element_id="COM-897",
        operation="emit_op_event",
        delivery=True,
        project_path=str(tmp_path),
        elements=["COM-1"],
    )
    started = time.monotonic()
    events = list(JournalReader(tmp_path).iter_events(kinds=["task/queued"]))
    assert len(events) == 1
    assert events[0].payload["task_id"] == "T-1"
    assert "COM-1" in events[0].elements  # the worked-on element stays in the data
    assert time.monotonic() - started < 1.0


def test_op_event_record_carries_the_writing_codes_element_id(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_model_has_element", lambda e, *a, **k: True)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o, *a, **k: True)
    queued = []
    monkeypatch.setattr(tracing._op_event_queue, "put", queued.append)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    tracing.emit_op_event(
        "task/queued",
        "info",
        "queued",
        {"task_id": "T-2"},
        element_id="COM-897",
        operation="emit_op_event",
        trace_level="info",
        delivery=True,
        project_path=str(tmp_path),
        elements=["COM-2"],
    )
    ((_, record),) = queued
    assert record["element_id"] == "COM-897"
    assert record["payload"]["task_id"] == "T-2"
