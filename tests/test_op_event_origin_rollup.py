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
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    day = (today - timedelta(days=1)).isoformat()
    since = (today - timedelta(days=5)).isoformat()
    conn = store.connect_op_store(tmp_path)
    _insert(conn, f"{day}T01:00:00", "COM-1", "ok", "live")
    _insert(conn, f"{day}T02:00:00", "COM-1", "error", "live")
    _insert(conn, f"{today.isoformat()}T02:00:00", "COM-2", "ok", "model_edit")
    conn.commit()
    assert store.rollup_op_events(conn) == 1
    assert conn.execute(
        "SELECT runs, ok, error, last_outcome FROM op_daily_rollup"
    ).fetchall() == [(2, 1, 1, "error")]
    conn.close()
    ran = store.element_ran_since(tmp_path, "COM-1", since)
    assert ran["ran"] and ran["outcome"] == "error"
    assert not store.element_ran_since(tmp_path, "COM-2", since)["ran"]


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


def test_rollup_migrates_legacy_11_column_table(tmp_path):
    """Legacy op_daily_rollup tables without first_ts migrate in place with explicit columns."""
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date()
    old_day = (today - timedelta(days=10)).isoformat()
    new_day = (today - timedelta(days=1)).isoformat()
    conn = store.connect_op_store(tmp_path)
    conn.execute(
        "CREATE TABLE op_daily_rollup ("
        "day TEXT NOT NULL, element_id TEXT NOT NULL, operation TEXT NOT NULL, "
        "runs INTEGER NOT NULL, ok INTEGER NOT NULL, empty INTEGER NOT NULL, "
        "refused INTEGER NOT NULL, error INTEGER NOT NULL, duration_ms REAL NOT NULL, "
        "last_ts TEXT NOT NULL, last_outcome TEXT, "
        "PRIMARY KEY (day, element_id, operation))"
    )
    conn.execute(
        "INSERT INTO op_daily_rollup VALUES "
        "(?, 'COM-OLD', 'op', 1, 1, 0, 0, 0, 2.0, ?, 'ok')",
        (old_day, f"{old_day}T05:00:00"),
    )
    _insert(conn, f"{new_day}T01:00:00", "COM-NEW", "ok", "live")
    _insert(conn, f"{new_day}T02:00:00", "COM-NEW", "error", "live")
    conn.commit()

    assert store.rollup_op_events(conn) == 1
    rows = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT element_id, first_ts, last_ts, last_outcome FROM op_daily_rollup"
        ).fetchall()
    }
    assert rows["COM-OLD"] == (f"{old_day}T05:00:00", f"{old_day}T05:00:00", "ok")
    assert rows["COM-NEW"] == (f"{new_day}T01:00:00", f"{new_day}T02:00:00", "error")
    conn.close()


def test_archive_hot_events_detaches_arch_on_error(tmp_path, monkeypatch):
    """If rollup raises mid-archive, arch is detached so the next run does not fail with 'database arch is already in use'."""
    import pytest

    conn = store.connect_op_store(tmp_path)
    _insert(conn, "2025-01-01T00:00:00+00:00", "COM-1", "ok", "live")
    conn.commit()
    conn.close()

    real_rollup = store.rollup_op_events
    calls = {"n": 0}

    def flaky_rollup(c):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom during rollup")
        return real_rollup(c)

    monkeypatch.setattr(store, "rollup_op_events", flaky_rollup)
    with pytest.raises(RuntimeError, match="boom during rollup"):
        store.archive_hot_events(tmp_path)

    # Next run reuses the pooled connection cleanly without 'database arch is already in use'.
    moved = store.archive_hot_events(tmp_path)
    assert moved == 1
