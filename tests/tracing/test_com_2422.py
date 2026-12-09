import time
from pathlib import Path

import pytest

from src.tracing import implements, implements_module, verifies


@verifies("COM-2422.finish_operation_event", note="an empty result is journaled")
def test_op_event_outcome_duration_level(op_events, _in_model):
    """
    with outcome empty and its reason; a success is never at level error; every
    outcome carries duration."""
    import time

    from src import tracing

    def finish(outcome, **kw):
        tracing.finish_operation_event(
            "op/finished", outcome, "m", element_id="COM-9995", operation="op", **kw
        )

    finish("empty", reason="empty rule set", started=time.monotonic())
    finish("ok", duration_ms=3.0, level="error")
    finish("refused", reason="gate closed", duration_ms=1.0)
    finish("error", duration_ms=2.0)
    recs = [rec for _, rec in op_events]
    assert [(r["outcome"], r["level"]) for r in recs] == [
        ("empty", "info"),
        ("ok", "info"),
        ("refused", "warn"),
        ("error", "error"),
    ]
    assert recs[0]["payload"]["reason"] == "empty rule set"
    assert all(isinstance(r["duration_ms"], float) for r in recs)
    with pytest.raises(ValueError):
        finish("empty", duration_ms=1.0)  # an empty outcome needs its reason


@verifies("COM-2422.finish_operation_event", note="rows of runtime/op_events.db")
def test_live_op_events_outcome_duration():
    """
    written after the shipping promotion carry a non-empty outcome and duration_ms.

    Post-promotion: runs in the live project root. A row stamped with an origin
    (COM-2423, shipped with COM-2422) was written by the promoted code; rows a
    test run wrote into the store are not the installation's own events.
    """
    import sqlite3

    from src.journal import store

    path = store.op_db_path(Path(__file__).resolve().parents[2])
    if not path.is_file():
        pytest.skip(f"no live operation store at {path}: run in the live project root")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT event, element_id, operation, COUNT(*) FROM op_events "
            "WHERE origin IS NOT NULL AND origin != 'test_run' "
            "AND (outcome IS NULL OR outcome = '' OR duration_ms IS NULL) "
            "GROUP BY event, element_id, operation ORDER BY COUNT(*) DESC"
        ).fetchall()
        written = conn.execute(
            "SELECT COUNT(*) FROM op_events WHERE origin IS NOT NULL AND origin != 'test_run'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert written, f"{path} holds no row written after the promotion"
    missing = sum(r[3] for r in rows)
    assert not rows, (
        f"{missing} of {written} rows lack outcome or duration_ms; "
        f"{len(rows)} call sites, first: {rows[:20]}"
    )


@verifies(
    "COM-2422.finish_operation_event", note="live events read back from the store"
)
def test_live_op_events_journal_reader():
    """
    operation events written on the live host after promotion, read through the
    journal store, carry a non-empty outcome and duration.

    Post-promotion: only rows with origin live count; skips without a live store.
    """
    import sqlite3

    from src.journal import store

    path = store.op_db_path(Path(__file__).resolve().parents[2])
    if not path.is_file():
        pytest.skip(f"no live operation store at {path}: run in the live project root")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        written = conn.execute(
            "SELECT COUNT(*) FROM op_events WHERE origin = 'live'"
        ).fetchone()[0]
        bad = conn.execute(
            "SELECT COUNT(*) FROM op_events WHERE origin = 'live' "
            "AND (outcome IS NULL OR outcome = '' OR duration_ms IS NULL)"
        ).fetchone()[0]
    finally:
        conn.close()
    assert written, f"{path} holds no live row written after the promotion"
    assert not bad, f"{bad} of {written} live rows lack outcome or duration_ms"


@verifies("COM-2422.finish_operation_event", note="a success and an empty result")
def test_op_event_level_matches_outcome(op_events, _in_model):
    """
    are never stored at error, and a revise verdict is not stored as error."""
    from src import tracing

    def finish(outcome, payload=None, **kw):
        tracing.finish_operation_event(
            "op/finished",
            outcome,
            "m",
            payload,
            element_id="COM-9995",
            operation="op",
            duration_ms=1.0,
            **kw,
        )

    finish("ok", {"verdict": "revise"}, level="error")  # a normal result line
    finish("ok", level="warn")
    finish("empty", reason="empty rule set", level="error")
    finish("refused", reason="gate closed", level="info")  # not logged as success
    finish("error", level="info")
    recs = [rec for _, rec in op_events]
    assert [(r["outcome"], r["level"]) for r in recs] == [
        ("ok", "info"),
        ("ok", "info"),
        ("empty", "info"),
        ("refused", "warn"),
        ("error", "error"),
    ]
    assert recs[0]["payload"]["verdict"] == "revise"
    assert not [
        r for r in recs if r["outcome"] in ("ok", "empty") and r["level"] == "error"
    ]


@verifies("COM-2422.finish_operation_event", note="a refused result is warn")
def test_op_event_refused_level_and_missing_outcome(op_events, _in_model):
    """@implements pytest -q tests/test_tracing.py -k op_event_refused_level_and_missing_outcome

    A refused outcome is stored at warn whatever level is passed, with its reason
    and duration; a missing or unknown outcome is rejected and nothing is stored."""
    from src import tracing

    def finish(outcome, **kw):
        tracing.finish_operation_event(
            "op/finished", outcome, "m", element_id="COM-9995", operation="op", **kw
        )

    finish("refused", reason="gate closed", duration_ms=4.0, level="error")
    finish("refused", reason="gate closed", duration_ms=4.0, level="info")
    recs = [rec for _, rec in op_events]
    assert [(r["outcome"], r["level"]) for r in recs] == [
        ("refused", "warn"),
        ("refused", "warn"),
    ]
    assert all(r["payload"]["reason"] == "gate closed" for r in recs)
    assert all(r["duration_ms"] == 4.0 for r in recs)

    for bad in (None, "", "revise"):
        with pytest.raises(ValueError):
            finish(bad, duration_ms=1.0)
    with pytest.raises(ValueError):
        finish("refused", duration_ms=1.0)  # a refused outcome needs its reason
    assert len(op_events) == 2


@verifies("COM-2422.finish_operation_event", note="ok, empty and revise are not error")
def test_op_event_success_and_revise_not_error(op_events, _in_model):
    """@implements pytest -q tests/test_tracing.py -k op_event_success_and_revise_not_error

    An ok result, an empty result and a revise verdict (a normal result line,
    finished as outcome ok) are never stored at level error, even when the
    caller passes error."""
    from src import tracing

    def finish(outcome, **kw):
        tracing.finish_operation_event(
            "op/finished", outcome, "m", element_id="COM-9995", operation="op", **kw
        )

    for level in (None, "warn", "error"):
        finish("ok", duration_ms=1.0, level=level)
        finish("empty", reason="empty rule set", duration_ms=1.0, level=level)
        finish("ok", payload={"verdict": "revise"}, duration_ms=1.0, level=level)
    recs = [rec for _, rec in op_events]
    assert len(recs) == 9
    assert [r["level"] for r in recs] == ["info"] * 9
    assert [r["outcome"] for r in recs] == ["ok", "empty", "ok"] * 3
    assert [(r["payload"] or {}).get("verdict") for r in recs[2::3]] == ["revise"] * 3
    assert all(r["duration_ms"] == 1.0 for r in recs)


@verifies("COM-2422.finish_operation_event", note="a refused outcome is warn with")
def test_op_event_refused_warn_with_reason(op_events, _in_model):
    """@implements pytest -q tests/test_tracing.py -k op_event_refused_warn_with_reason

    its reason: whatever level the caller passes, a refused outcome is stored at
    warn with the fact that explains it, never as success; without that fact it
    is rejected and nothing is stored."""
    from src import tracing

    def finish(**kw):
        tracing.finish_operation_event(
            "op/finished", "refused", "m", element_id="COM-9995", operation="op", **kw
        )

    for level in (None, "debug", "info", "error"):
        finish(reason="empty rule set", duration_ms=2.0, level=level)
    recs = [rec for _, rec in op_events]
    assert [(r["outcome"], r["level"]) for r in recs] == [("refused", "warn")] * 4
    assert all(r["payload"]["reason"] == "empty rule set" for r in recs)
    assert all(r["duration_ms"] == 2.0 for r in recs)
    with pytest.raises(ValueError):
        finish(duration_ms=2.0)
    assert len(op_events) == 4
