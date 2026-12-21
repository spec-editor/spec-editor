"""COM-2628.record_observation_marks: one consumer records each observation as a mark per
level and refreshes armed bytes from live marks only."""

import pytest

from src import tracing
from src.journal import store
from src.services.observation_marks import (
    read_observation_marks,
    record_observation_marks,
)


@pytest.fixture
def point(monkeypatch, tmp_path):
    """A decorated operation and an empty operation event store under `tmp_path`."""
    monkeypatch.setattr(store, "_native_receiver", None)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    fn = tracing.implements("COM-9993.marked", silent=True)(lambda: 1)
    tracing.refresh_armed_state({"COM-9993.marked:ok": 1})
    yield fn.__armed_index__, tracing._code_index[fn.__armed_index__ // 4]
    tracing._operation_registry.pop("COM-9993.marked", None)


def _observe(project, origin, fingerprint, trace_id, ts):
    store.append_op_events(
        project,
        [
            {
                "ts": ts,
                "element_id": "COM-9993",
                "operation": "marked",
                "event": "op/finished",
                "level": "info",
                "message": "COM-9993.marked observed",
                "outcome": "ok",
                "payload": {"code_fingerprint": fingerprint},
                "host": "HOST-test",
                "run_id": trace_id,
                "origin": origin,
            }
        ],
    )


def _marks(project, level=None):
    return [
        m
        for m in read_observation_marks(project, level)
        if m["element_id"] == "COM-9993"
    ]


def test_observation_marks_stand_then_live(point, tmp_path):
    """A verification_copy observation followed by a live one records both marks, each with
    its level; the armed byte refreshes from the live mark only."""
    base, fingerprint = point
    _observe(
        tmp_path,
        "verification_copy",
        fingerprint,
        "trace-stand",
        "2026-11-21T10:00:00+00:00",
    )
    record_observation_marks(tmp_path)
    assert [(m["level"], m["trace_id"]) for m in _marks(tmp_path)] == [
        ("verification_copy", "trace-stand")
    ]
    assert tracing._armed_state[base + tracing._OK] == 1  # a stand mark never disarms

    _observe(tmp_path, "live", fingerprint, "trace-live", "2026-11-21T10:05:00+00:00")
    _observe(tmp_path, "live", fingerprint, "trace-again", "2026-11-21T10:06:00+00:00")
    result = record_observation_marks(tmp_path)
    marks = _marks(tmp_path)
    assert [(m["level"], m["trace_id"], m["first_seen"]) for m in marks] == [
        ("verification_copy", "trace-stand", "2026-11-21T10:00:00+00:00"),
        (
            "live",
            "trace-live",
            "2026-11-21T10:05:00+00:00",
        ),  # one mark per level, first seen
    ]
    assert {(m["outcome"], m["code_fingerprint"]) for m in marks} == {
        ("ok", fingerprint)
    }
    assert result["refreshed"] == {"COM-9993.marked:ok": 0}
    assert tracing._armed_state[base + tracing._OK] == 0
    # The cursor moved past every event: a second run reads nothing new.
    assert record_observation_marks(tmp_path)["read"] == 0


def test_live_mark_of_old_fingerprint_keeps_point_armed(point, tmp_path):
    """A live mark of another code fingerprint is recorded but leaves the point armed."""
    base, _ = point
    _observe(tmp_path, "live", "old-code", "trace-old", "2026-11-21T10:00:00+00:00")
    result = record_observation_marks(tmp_path)
    assert [m["code_fingerprint"] for m in _marks(tmp_path, "live")] == ["old-code"]
    assert result["refreshed"] == {}
    assert tracing._armed_state[base + tracing._OK] == 1


def test_record_observation_marks_max_events_advances_incrementally(point, tmp_path):
    """Chunked max_events drains op_events incrementally without losing or duplicating marks."""
    base, fingerprint = point
    _observe(
        tmp_path,
        "verification_copy",
        fingerprint,
        "trace-1",
        "2026-11-21T10:00:00+00:00",
    )
    _observe(tmp_path, "live", fingerprint, "trace-2", "2026-11-21T10:05:00+00:00")

    first = record_observation_marks(tmp_path, max_events=1)
    assert first["read"] == 1
    assert [m["level"] for m in _marks(tmp_path)] == ["verification_copy"]
    assert tracing._armed_state[base + tracing._OK] == 1

    second = record_observation_marks(tmp_path, max_events=1)
    assert second["read"] == 1
    assert {m["level"] for m in _marks(tmp_path)} == {"verification_copy", "live"}
    assert tracing._armed_state[base + tracing._OK] == 0

    third = record_observation_marks(tmp_path, max_events=1)
    assert third["read"] == 0


def test_flush_observation_marks_end_to_end(monkeypatch, tmp_path):
    """Calling an armed operation then flush_observation_marks writes op_events, marks, and disarms."""
    from src.services.observation_marks import flush_observation_marks

    monkeypatch.setattr(store, "_native_receiver", None)
    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
    tracing.bind_from_args_or_env(str(tmp_path))

    @tracing.implements("COM-9992.flushed_live")
    def _sample() -> int:
        return 42

    base = _sample.__armed_index__
    tracing.refresh_armed_state({"COM-9992.flushed_live:ok": 1})
    tracing.run_observation_writer(None)
    try:
        assert _sample() == 42
        result = flush_observation_marks(tmp_path)
        assert result["flushed"] >= 1
        assert result["recorded"] >= 1
        live = [
            m
            for m in read_observation_marks(tmp_path, "live")
            if m["element_id"] == "COM-9992" and m["operation"] == "flushed_live"
        ]
        assert len(live) == 1
        assert live[0]["code_fingerprint"] == tracing.current_code_fingerprint(
            "COM-9992.flushed_live"
        )
        assert tracing._armed_state[base + tracing._OK] == 0
    finally:
        tracing._operation_registry.pop("COM-9992.flushed_live", None)


def test_record_observation_marks_uses_unified_store_when_migrated(
    point, monkeypatch, tmp_path
):
    """Unified store migration reads operation events via query_unified_op_events, not op_events.db."""
    from src.services import observation_marks as obs

    base, fingerprint = point
    (tmp_path / "runtime" / "tracestorage").mkdir(parents=True, exist_ok=True)
    (tmp_path / "runtime" / "tracestorage" / "events.sqlite").write_bytes(b"")

    def _forbid_legacy(*args, **kwargs):
        raise AssertionError("connect_op_store must not be called on unified store")

    monkeypatch.setattr(obs, "connect_op_store", _forbid_legacy)

    pages = {
        None: {
            "events": [
                {
                    "seq": 2,
                    "ts": "2026-12-18T10:05:00Z",
                    "element_id": "COM-9993",
                    "operation": "marked",
                    "outcome": "ok",
                    "payload": {"code_fingerprint": fingerprint},
                    "run_id": "trace-live",
                    "origin": "live",
                }
            ],
            "next_cursor": 2,
        },
        2: {
            "events": [
                {
                    "seq": 1,
                    "ts": "2026-12-18T10:00:00Z",
                    "element_id": "COM-9993",
                    "operation": "marked",
                    "outcome": "ok",
                    "payload": {"code_fingerprint": fingerprint},
                    "run_id": "trace-stand",
                    "origin": "verification_copy",
                }
            ],
            "next_cursor": None,
        },
    }
    monkeypatch.setattr(
        obs,
        "query_unified_op_events",
        lambda project_path, limit=2000, cursor=None: pages.get(
            cursor, {"events": [], "next_cursor": None}
        ),
    )

    result = record_observation_marks(tmp_path)
    assert result["read"] == 2
    assert result["cursor"] == 2
    assert result["refreshed"] == {"COM-9993.marked:ok": 0}
    assert tracing._armed_state[base + tracing._OK] == 0
    assert [(m["level"], m["trace_id"]) for m in _marks(tmp_path)] == [
        ("verification_copy", "trace-stand"),
        ("live", "trace-live"),
    ]
