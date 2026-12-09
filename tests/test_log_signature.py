"""Tests for src/utils/log_signature.py and its use on op events (COM-956)."""

from __future__ import annotations

from src.utils.log_signature import log_signature, normalise_message, stamp_signature


def test_log_signature_normalises_ids_paths_numbers_hashes():
    template = normalise_message(
        "task 42 of COM-956 failed at /tmp/run/a.json, hash deadbeef12 "
        "id 123e4567-e89b-12d3-a456-426614174000"
    )
    assert template == "task <n> of <id> failed at <path>, hash <hash> id <id>"


def test_log_signature_one_template_one_signature():
    a = log_signature(
        "journal", "journal_emit_failed", "failed 12 /tmp/a/b.json abcdef1234", "error"
    )
    b = log_signature(
        "journal", "journal_emit_failed", "failed 99 /var/x/y.json 1234abcdef", "error"
    )
    assert a == b == "journal|journal_emit_failed|failed <n> <path> <hash>"
    assert log_signature("journal", "other_event", "failed 12", "error") != a


def test_log_signature_none_for_debug_info():
    assert log_signature("j", "e", "m", "debug") is None
    assert log_signature("j", "e", "m", "info") is None
    assert log_signature("j", "e", "m", "warning") == "j|e|m"


def test_log_signature_stored_on_structlog_record():
    record = stamp_signature(
        None, "error", {"event": "code_tracker_snapshot_failed", "logger": "x"}
    )
    assert (
        record["signature"]
        == "x|code_tracker_snapshot_failed|code_tracker_snapshot_failed"
    )
    assert "signature" not in stamp_signature(None, "info", {"event": "started"})


def test_log_signature_stored_on_op_event(monkeypatch):
    from src import tracing

    queued: list = []
    monkeypatch.setattr(tracing._op_event_queue, "put", queued.append)
    monkeypatch.setattr(tracing, "_ensure_op_event_writer", lambda: None)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *args, **kwargs: True)

    tracing.emit_op_event(
        "journal/emit-failed",
        "error",
        "failed 3 events",
        element_id="COM-956",
        operation="log_signature",
        trace_level="debug",
    )
    tracing.emit_op_event(
        "journal/emit-ok",
        "info",
        "wrote 3 events",
        element_id="COM-956",
        operation="log_signature",
        trace_level="debug",
    )
    (_, error_record), (_, info_record) = queued
    assert error_record["signature"] == "COM-956|journal/emit-failed|failed <n> events"
    assert "signature" not in info_record
