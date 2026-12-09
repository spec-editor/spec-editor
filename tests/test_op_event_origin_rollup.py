"""COM-2423 origin stamping, COM-2424 daily rollup, COM-2425 element-ran-since query."""

from src.journal import store
from src.tracing import stamp_event_origin


def _insert(conn, ts, element_id, outcome, origin):
    conn.execute(
        "INSERT INTO op_events (ts, element_id, operation, event, level, message, "
        "outcome, duration_ms, host, origin) VALUES (?, ?, 'run', 'op/finished', "
        "'info', 'm', ?, 5.0, 'h', ?)",
        (ts, element_id, outcome, origin),
    )


def test_origin_stamp_order(monkeypatch):
    monkeypatch.delenv("SPEC_EDITOR_EVENT_ORIGIN", raising=False)
    assert stamp_event_origin("run", {}) == "test_run"  # pytest is running
    assert stamp_event_origin("run", {"origin": "live"}) == "live"
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "verification_copy")
    assert stamp_event_origin("write_element", {}) == "verification_copy"


def test_rollup_counts_only_live_and_query_answers(tmp_path):
    conn = store.connect_op_store(tmp_path)
    _insert(conn, "2026-11-10T01:00:00", "COM-1", "ok", "live")
    _insert(conn, "2026-11-10T02:00:00", "COM-1", "error", "live")
    _insert(conn, "2026-11-11T02:00:00", "COM-2", "ok", "model_edit")
    conn.commit()
    assert store.rollup_op_events(conn) == 1
    assert conn.execute(
        "SELECT runs, ok, error, last_outcome FROM op_daily_rollup"
    ).fetchall() == [(2, 1, 1, "error")]
    conn.close()
    ran = store.element_ran_since(tmp_path, "COM-1", "2026-11-01")
    assert ran["ran"] and ran["outcome"] == "error"
    assert not store.element_ran_since(tmp_path, "COM-2", "2026-11-01")["ran"]


def test_finish_operation_event_outcome_level_and_reason(monkeypatch):
    """COM-2422: outcome, duration, a matching level and a reason for empty/refused."""
    import pytest

    from src import tracing

    seen = []
    monkeypatch.setattr(
        tracing,
        "emit_op_event",
        lambda event, level, message, payload=None, **f: seen.append(
            (level, payload, f)
        ),
    )
    tracing.finish_operation_event(
        "op/finished", "ok", "m", duration_ms=3.0, level="error"
    )
    tracing.finish_operation_event("op/finished", "empty", "m", reason="empty rule set")
    tracing.finish_operation_event("op/finished", "refused", "m", reason="gate closed")
    tracing.finish_operation_event("op/failed", "error", "m")
    assert [s[0] for s in seen] == ["info", "info", "warn", "error"]
    assert seen[0][2]["outcome"] == "ok" and seen[0][2]["duration_ms"] == 3.0
    assert seen[1][1] == {"reason": "empty rule set"}
    with pytest.raises(ValueError):
        tracing.finish_operation_event("op/finished", "refused", "m")
