import sys as _sys
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _observe_marked


@verifies("COM-2423.stamp_event_origin", note="an edit of an element does not")
def test_op_event_origin_not_a_run(monkeypatch):
    """
    count as its run; model edit, test run and verification copy events are not
    live evidence."""
    import tempfile

    from src import tracing
    from src.journal import store

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_EVENT_ORIGIN", raising=False)
    assert tracing.stamp_event_origin("write_element", {}) == "model_edit"
    assert tracing.stamp_event_origin("run", {}) == "live"
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "verification_copy")
    assert tracing.stamp_event_origin("run", {}) == "verification_copy"
    monkeypatch.delenv("SPEC_EDITOR_EVENT_ORIGIN")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "t")
    assert tracing.stamp_event_origin("run", {}) == "test_run"

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        for operation, origin in (
            ("write_element", "model_edit"),
            ("run", "test_run"),
            ("run", "verification_copy"),
        ):
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, "
                "message, outcome, duration_ms, host, origin) VALUES "
                "('2026-11-10T01:00:00', 'COM-1', ?, 'op/finished', 'info', 'm', "
                "'ok', 5.0, 'h', ?)",
                (operation, origin),
            )
        conn.commit()
        assert store.rollup_op_events(conn) == 0
        conn.close()
        assert not store.element_ran_since(tmp, "COM-1", "2026-11-01")["ran"]


@verifies("COM-2423.stamp_event_origin", note="an event without origin and an")
def test_op_event_missing_origin_not_live():
    """
    event with origin model edit are excluded from live evidence and rollups."""
    import tempfile

    from src.journal import store

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        for element, origin in (
            ("COM-1", None),
            ("COM-1", "unknown"),
            ("COM-1", "model_edit"),
            ("COM-2", "live"),
        ):
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, "
                "message, outcome, duration_ms, host, origin) VALUES "
                "('2026-11-10T01:00:00', ?, 'run', 'op/finished', 'info', 'm', "
                "'ok', 5.0, 'h', ?)",
                (element, origin),
            )
        conn.commit()
        assert store.rollup_op_events(conn) == 1
        assert conn.execute(
            "SELECT DISTINCT element_id FROM op_daily_rollup"
        ).fetchall() == [("COM-2",)]
        conn.close()
        assert not store.element_ran_since(tmp, "COM-1", "2026-11-01")["ran"]
        assert store.element_ran_since(tmp, "COM-2", "2026-11-01")["ran"]


@verifies(
    "COM-2423.stamp_event_origin",
    note="an origin outside the closed set is not live.; the origin is one of EVENT_ORIGINS; an explicit",
)
def test_op_event_origin_closed_set():
    """
    origin wins, a write_element edit is model_edit, a value outside the set is stored as
    not live and excluded from live evidence."""
    import tempfile

    from src import tracing
    from src.journal import store

    assert tracing.EVENT_ORIGINS == (
        "live",
        "model_edit",
        "test_run",
        "verification_copy",
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("PYTEST_CURRENT_TEST", raising=False)
        mp.delenv("SPEC_EDITOR_EVENT_ORIGIN", raising=False)
        assert tracing.stamp_event_origin("write_element", {}) == "model_edit"
        assert tracing.stamp_event_origin("run", {}) == "live"
        for origin in tracing.EVENT_ORIGINS:
            assert (
                tracing.stamp_event_origin("write_element", {"origin": origin})
                == origin
            )
        stored = []
        for invalid in (None, "", "bogus"):
            stored.append(tracing.stamp_event_origin("run", {"origin": invalid}))
        for invalid in ("", "bogus"):
            mp.setenv("SPEC_EDITOR_EVENT_ORIGIN", invalid)
            stored.append(tracing.stamp_event_origin("run", {}))
        assert len(stored) == 5
        assert all(o in tracing.EVENT_ORIGINS and o != "live" for o in stored)

    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect_op_store(tmp)
        for origin in stored:
            conn.execute(
                "INSERT INTO op_events (ts, element_id, operation, event, level, "
                "message, outcome, duration_ms, host, origin) VALUES "
                "('2026-11-10T01:00:00', 'COM-1', 'run', 'op/finished', 'info', 'm', "
                "'ok', 5.0, 'h', ?)",
                (origin,),
            )
        conn.commit()
        assert store.rollup_op_events(conn) == 0
        conn.close()
        assert not store.element_ran_since(tmp, "COM-1", "2026-11-01")["ran"]


@verifies(
    "COM-2423.stamp_event_origin", note="the mark store keeps marks of every origin."
)
def test_op_event_origin_marks_all_levels(marked_point, tmp_path):
    """COM-2423.stamp_event_origin: marks keep the origin as level; the mark store holds marks
    of every origin; only confirmation (the live reader that disarms points) reads live."""
    from src import tracing
    from src.services.observation_marks import (
        read_observation_marks,
        record_observation_marks,
    )

    base, fingerprint = marked_point
    for minute, origin in enumerate(tracing.EVENT_ORIGINS):
        _observe_marked(
            tmp_path, origin, fingerprint, f"t-{origin}", f"2026-11-21T10:0{minute}:00Z"
        )
    _observe_marked(tmp_path, None, fingerprint, "t-none", "2026-11-21T10:09:00Z")
    _observe_marked(tmp_path, "rumour", fingerprint, "t-rumour", "2026-11-21T10:09:30Z")
    tracing.refresh_armed_state({"COM-9993.marked:ok": 1})

    result = record_observation_marks(tmp_path)
    marks = [
        m for m in read_observation_marks(tmp_path) if m["element_id"] == "COM-9993"
    ]
    # Every origin of the closed set is a level; no origin or one outside it records nothing.
    assert sorted(m["level"] for m in marks) == sorted(tracing.EVENT_ORIGINS)
    assert all(m["trace_id"] == f"t-{m['level']}" for m in marks)
    live = [
        m
        for m in read_observation_marks(tmp_path, "live")
        if m["element_id"] == "COM-9993"
    ]
    assert [m["trace_id"] for m in live] == ["t-live"]
    # Only the live mark disarms the point.
    assert result["refreshed"] == {"COM-9993.marked:ok": 0}
    assert tracing._armed_state[base + tracing._OK] == 0


@verifies(
    "COM-2423.stamp_event_origin", note="write_element stores an edit, not a run."
)
def test_op_event_origin_write_element(tmp_path, monkeypatch, _in_model):
    from src import tracing
    from src.journal import store
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_EVENT_ORIGIN", raising=False)
    monkeypatch.setattr(store, "_native_receiver", None)
    monkeypatch.setattr(tracing, "_recording_host", lambda *a: "HOST-test")
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-9996", aspect="modules", element_type="component", title="Edit"
        ),
        actor="agent",
        intent="create",
    )
    tracing.drain_op_events()
    conn = store.connect_op_store(tmp_path)
    try:
        assert conn.execute(
            "SELECT origin FROM op_events WHERE element_id = 'COM-9996' "
            "AND operation = 'write_element'"
        ).fetchall() == [("model_edit",)]
    finally:
        conn.close()
    assert not store.element_ran_since(tmp_path, "COM-9996", "2026-01-01")["ran"]


@verifies(
    "COM-2423.stamp_event_origin",
    note="buffered observations keep the emitting origin.",
)
@pytest.mark.parametrize("outcome", ["ok", "error"])
def test_op_event_origin_buffered_at_emission(
    observations, op_events, tmp_path, monkeypatch, outcome
):
    from src.journal import store
    from src.services.observation_marks import (
        read_observation_marks,
        record_observation_marks,
    )

    tracing = observations
    monkeypatch.setattr(store, "_native_receiver", None)

    def operation():
        if outcome == "error":
            raise ValueError("failed observation")
        return 1

    address = "COM-9995.origin_buffered"
    fn = tracing.implements(address)(operation)
    origins = ("model_edit", "test_run", "verification_copy", "live")
    try:
        for origin in origins:
            monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", origin)
            tracing.refresh_armed_state({f"{address}:ok": 1, f"{address}:error": 0})
            if outcome == "error":
                with pytest.raises(ValueError, match="failed observation"):
                    fn()
            else:
                assert fn() == 1
        # The writer's context must not replace any caller's context.
        monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "test_run")
        tracing.refresh_armed_state({f"{address}:ok": 1})
        batch = tracing.run_observation_writer(tmp_path)
        assert [r["origin"] for r in batch["records"]] == list(origins)
        record_observation_marks(tmp_path)
        marks = [
            m
            for m in read_observation_marks(tmp_path)
            if m["operation"] == "origin_buffered"
        ]
        assert {m["level"] for m in marks} == set(origins)
        assert {m["outcome"] for m in marks} == {outcome}
        if outcome == "ok":
            assert tracing._armed_state[fn.__armed_index__ + tracing._OK] == 0
    finally:
        tracing._operation_registry.pop(address, None)


@verifies(
    "COM-2423.stamp_event_origin",
    note="only live journal events count as runs.; journal evidence needs a live origin.",
)
@pytest.mark.parametrize(
    "origin",
    ["live", "model_edit", "test_run", "verification_copy", None, "", "unknown"],
)
def test_op_event_origin_journal_only_live(tmp_path, origin):
    """"""
    from src.journal import store
    from src.journal.writer import JournalWriter

    payload = {"operation": "run"}
    if origin is not None:
        payload["origin"] = origin
    JournalWriter(tmp_path).append(
        "op/finished",
        payload,
        elements=["COM-9996"],
        env="live",
        ts="2026-11-10T12:01:00+00:00",
    )
    result = store.element_ran_since(tmp_path, "COM-9996", "2026-11-10")
    assert result["ran"] is (origin == "live")
    assert result["source"] == ("journal" if origin == "live" else None)


@verifies(
    "COM-2423.stamp_event_origin",
    note="only a stamped live event confirms or fails.; confirmation requires live marks.",
)
@pytest.mark.parametrize("kind", ["op/finished", "op/failed"])
def test_op_event_origin_confirmation_only_live(marked_point, kind):
    """"""
    from src import tracing
    from src.storage.models import Element

    _, fingerprint = marked_point
    element = Element(
        id="COM-9993", aspect="modules", element_type="component", title="Run"
    )
    promotion = {
        "ts": "2026-11-10T12:00:00+00:00",
        "payload": {"element_ids": [element.id], "revision": "shipped"},
    }
    event = {
        "ts": "2026-11-10T12:01:00+00:00",
        "kind": kind,
        "elements": [element.id],
        "env": "live",
        "payload": {"operation": "marked", "build_revision": "shipped"},
    }
    assert (
        tracing.derive_live_evidence(element, promotion, [event])["verdict"]
        == "waiting"
    )
    for origin in (*tracing.EVENT_ORIGINS, None, "", "unknown"):
        marks = [
            {
                "element_id": element.id,
                "operation": "marked",
                "outcome": "ok",
                "code_fingerprint": fingerprint,
                "level": origin,
            }
        ]
        observation = {**event, "payload": {**event["payload"], "origin": origin}}
        expected = (
            ("finding" if kind == "op/failed" else "confirmed")
            if origin == "live"
            else "waiting"
        )
        assert (
            tracing.derive_live_evidence(
                element, promotion, [observation], marks=marks
            )["verdict"]
            == expected
        )
        # The stored event's origin is authoritative over payload text.
        observation = {
            **observation,
            "origin": origin,
            "payload": {**event["payload"], "origin": "live"},
        }
        assert (
            tracing.derive_live_evidence(
                element, promotion, [observation], marks=marks
            )["verdict"]
            == expected
        )
