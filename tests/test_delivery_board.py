"""delivery_board(window): run-time lanes in one call (COM-516 AC-4, WID-084)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.agents.questions import QuestionList
from src.mcp import journal_tools
from src.mcp.journal_tools import DELIVERY_BOARD_LANES, delivery_board
from src.tracing import implements_module, verifies

implements_module("COM-516", "WID-084")


_ROW_FIELDS = {
    "element",
    "title",
    "source",
    "plan",
    "status",
    "where_now",
    "last_plan_event",
    "next_step",
    "question_id",
    "usage",
}

NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    from src.agents import questions

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(journal_tools, "datetime", Clock)
    monkeypatch.setattr(questions, "datetime", Clock)


def _ts(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def _el(**fields):
    base = {
        "phase": "incoming",
        "kind": "requirement",
        "status": "draft",
        "plan_id": None,
        "escalation": "none",
        "question_id": None,
        "blocked_reason": None,
        "last_event_ts": _ts(5),
        "gates": {},
    }
    return {**base, **fields}


def _plan(**fields):
    base = {"status": "in_progress", "last_event_ts": _ts(30), "deploy": None}
    return {**base, **fields}


@pytest.fixture
def board_state(monkeypatch):
    state = {
        "elements": {
            "SRC-1": _el(kind="source", phase="analysis", requirement_ids=["REQ-1"]),
            "REQ-1": _el(phase="in_progress", plan_id="P-run"),
            "REQ-2": _el(phase="in_progress", plan_id="P-wait"),
            "REQ-3": _el(phase="testing", plan_id="P-test"),
            "REQ-4": _el(phase="in_progress", plan_id="P-deploy"),
            "REQ-5": _el(phase="blocked", escalation="human", question_id="Q-9"),
            "REQ-6": _el(phase="in_progress", plan_id="P-done"),
            "REQ-7": _el(phase="planned", plan_id="P-idle"),
            "REQ-OLD": _el(plan_id="P-old", last_event_ts=_ts(60 * 24 * 10)),
            "REQ-DONE": _el(status="confirmed", phase="confirmed"),
        },
        "plans": {
            "P-run": _plan(),
            "P-wait": _plan(),
            "P-test": _plan(),
            "P-deploy": _plan(deploy={"state": "awaiting"}),
            "P-done": _plan(status="done"),
            "P-idle": _plan(status="planned"),
            "P-old": _plan(last_event_ts=_ts(60 * 24 * 10)),
        },
        "last_seq": 42,
    }
    monkeypatch.setattr(
        journal_tools,
        "projection_get",
        lambda project_path, *, key: {"key": key, "state": state, "last_seq": 42},
    )
    monkeypatch.setattr(
        journal_tools,
        "_plan_last_work_ts",
        lambda project_path, plan_id, activity=None: state["plans"][plan_id][
            "last_event_ts"
        ],
    )
    return state


def _queues():
    return {
        "coding": [
            {
                "task_id": "P-run::T1",
                "role": "coding",
                "status": "claimed",
                "position": 1,
                "element": "REQ-1",
                "source": "SRC-1",
                "claim": {"worker": "w1"},
            },
            {
                "task_id": "P-wait::T1",
                "role": "coding",
                "status": "undelivered",
                "position": 2,
                "element": None,
                "source": None,
                "claim": None,
            },
        ],
        "tester": [
            {
                "task_id": "P-test::T2",
                "role": "tester",
                "status": "claimed",
                "position": 1,
                "element": "REQ-3",
                "source": None,
                "claim": {"worker": "t1"},
            }
        ],
    }


def _rows(result):
    return {
        row["element"]: (lane["lane"], row)
        for lane in result["lanes"]
        for row in lane["rows"]
    }


def test_delivery_board_lanes_every_lane_and_row_field(tmp_path, board_state):
    QuestionList(tmp_path).ask(
        "operator", "Which stand?", ["yes", "no"], source="REQ-8", audience="team"
    )
    blocked_q = QuestionList(tmp_path).ask(
        "operator", "Unblock?", ["yes", "no"], source="REQ-5", audience="owner"
    )
    result = delivery_board(tmp_path, window="24h", queue_entries=_queues())

    assert result["available"] is True
    assert [lane["lane"] for lane in result["lanes"]] == list(DELIVERY_BOARD_LANES)
    rows = _rows(result)
    for _, row in rows.values():
        assert _ROW_FIELDS <= set(row) <= _ROW_FIELDS | {"waiting", "flow_budget"}

    assert rows["SRC-1"][0] == "analysis"
    assert rows["REQ-1"][0] == "coding"
    assert rows["REQ-1"][1]["where_now"]["state"] == "running"
    assert rows["REQ-1"][1]["source"] == "SRC-1"
    assert rows["REQ-2"][0] == "coding"
    assert rows["REQ-2"][1]["where_now"] == {
        "state": "waiting",
        "task_id": "P-wait::T1",
        "position": 2,
    }
    assert rows["REQ-3"][0] == "testing"
    assert rows["REQ-4"][0] == "devops"
    assert rows["REQ-5"][0] == "owner"
    assert rows["REQ-5"][1]["question_id"] == blocked_q.id
    assert rows["REQ-6"][0] == "closed_unconfirmed"
    assert rows["REQ-7"][0] == "manager"
    assert rows["REQ-7"][1]["where_now"]["state"] == "between_steps"
    assert rows["REQ-7"][1]["where_now"]["minutes"] == 30
    # An open question without a tracked element still reaches the board.
    assert rows["REQ-8"][0] == "owner"
    assert rows["REQ-8"][1]["question_id"]
    # Outside the window, or settled: no row.
    assert "REQ-OLD" not in rows
    assert "REQ-DONE" not in rows


def test_delivery_board_lanes_window_scopes_rows(tmp_path, board_state):
    wide = _rows(delivery_board(tmp_path, window="4w"))
    assert "REQ-OLD" in wide
    narrow = _rows(delivery_board(tmp_path, window="1h"))
    assert "REQ-OLD" not in narrow


def test_delivery_board_lanes_unavailable_without_projection(tmp_path, monkeypatch):
    monkeypatch.setattr(
        journal_tools,
        "projection_get",
        lambda project_path, *, key: {"error": "Unknown projection key", "key": key},
    )
    result = delivery_board(tmp_path, window="24h")
    assert result["available"] is False
    assert "delivery_state" in result["reason"]


@verifies("WID-090")
def test_delivery_board_analysis_lane_skips_delivered_source(tmp_path, board_state):
    """"""
    board_state["elements"]["SRC-D"] = _el(
        kind="source", phase="reviewed", requirement_ids=["REQ-DONE"]
    )
    board_state["elements"]["SRC-O"] = _el(
        kind="source", phase="reviewed", requirement_ids=["REQ-DONE", "REQ-2"]
    )
    rows = {
        row["element"]: (lane["lane"], row)
        for lane in delivery_board(tmp_path)["lanes"]
        for row in lane["rows"]
    }
    assert "SRC-D" not in rows
    assert rows["SRC-O"][0] == "analysis" and rows["SRC-O"][1]["next_step"] == "plan"


class _Tree:
    """Minimal storage: ``read_element`` answers ``.children`` per id."""

    def __init__(self, children):
        self._children = children

    def list_aspect(self, *args, **kwargs):
        return []

    def read_element(self, element_id):
        from types import SimpleNamespace

        return SimpleNamespace(children=self._children.get(element_id, []))


def test_delivery_board_element_id_narrows_to_subtree(tmp_path, board_state):
    storage = _Tree({"SRC-1": ["REQ-1"], "REQ-1": ["REQ-2"]})
    rows = _rows(
        delivery_board(
            tmp_path, element_id="SRC-1", storage=storage, queue_entries=_queues()
        )
    )
    assert set(rows) == {"SRC-1", "REQ-1", "REQ-2"}


@pytest.mark.parametrize("window,hours", [("1h", 1), ("24h", 24)])
@verifies("COM-516", note="include the exact cutoff, exclude one microsecond before.")
def test_delivery_board_window_boundary_uses_element_or_plan_activity(
    tmp_path, board_state, window, hours
):
    """"""
    cutoff = NOW - timedelta(hours=hours)
    before = (cutoff - timedelta(microseconds=1)).isoformat()
    board_state["elements"] = {
        "SRC-BOUNDARY": _el(kind="source", last_event_ts=cutoff.isoformat()),
        "SRC-OFFSET": _el(
            kind="source",
            last_event_ts=cutoff.astimezone(timezone(timedelta(hours=3))).isoformat(),
        ),
        "SRC-OLD": _el(kind="source", last_event_ts=before),
        "REQ-PLAN": _el(plan_id="P-recent", last_event_ts=before),
        "REQ-ELEMENT": _el(plan_id="P-old", last_event_ts=cutoff.isoformat()),
        "REQ-OLD": _el(plan_id="P-old", last_event_ts=before),
    }
    board_state["plans"] = {
        "P-recent": _plan(last_event_ts=cutoff.isoformat()),
        "P-old": _plan(last_event_ts=before),
    }

    result = delivery_board(tmp_path, window=window)

    assert result["window"] == window
    assert result["last_seq"] == 42
    assert set(_rows(result)) == {
        "SRC-BOUNDARY",
        "SRC-OFFSET",
        "REQ-PLAN",
        "REQ-ELEMENT",
    }
    assert sum(lane["count"] for lane in result["lanes"]) == 4
    assert _rows(result)["REQ-PLAN"][1]["last_plan_event"] == cutoff.isoformat()


@verifies("COM-516", note="one row per element, with only open questions in Owner.")
def test_delivery_board_question_overrides_queue_then_answer_restores_queue(
    tmp_path, board_state, bound_project
):
    """"""
    ql = QuestionList(tmp_path)
    question = ql.ask(
        "coding", "Which format?", ["yes", "no"], source="REQ-1", audience="owner"
    )
    board_state["elements"]["REQ-1"]["question_id"] = question.id

    waiting = delivery_board(tmp_path, queue_entries=_queues())
    lane, row = _rows(waiting)["REQ-1"]
    assert lane == "owner"
    assert row["where_now"] == {"state": "question", "question_id": question.id}
    assert row["question_id"] == question.id
    assert row["next_step"] == "answer_question"
    assert (
        sum(r["element"] == "REQ-1" for lane in waiting["lanes"] for r in lane["rows"])
        == 1
    )

    ql.answer(question.id, "yes")
    resumed = delivery_board(tmp_path, queue_entries=_queues())
    lane, row = _rows(resumed)["REQ-1"]
    assert lane == "coding"
    assert row["where_now"]["state"] == "running"
    assert row["question_id"] is None
    assert row["next_step"] == "finish_task"
    feed = journal_tools.inbox(tmp_path, for_role="coding", answered_since=_ts(1))
    assert feed["open_count"] == 0
    assert [q["id"] for q in feed["questions"]] == [question.id]


def test_delivery_board_owner_gate_precedes_claimed_work(tmp_path, board_state):
    board_state["elements"]["REQ-1"]["gates"] = {
        "approval": {"state": "pending", "expected_subject": "owner"}
    }
    lane, row = _rows(delivery_board(tmp_path, queue_entries=_queues()))["REQ-1"]
    assert lane == "owner"
    assert row["where_now"] == {"state": "gate", "gate": "approval"}
    assert row["next_step"] == "decide_gate"
    assert row["question_id"] is None


@verifies("COM-516", note="subtree filtering applies to every row source.")
def test_delivery_board_scope_filters_queue_only_and_question_only_rows(
    tmp_path, board_state
):
    """"""
    storage = _Tree(
        {"SRC-1": ["REQ-1", "REQ-QUEUE", "REQ-QUESTION"], "REQ-1": ["REQ-2"]}
    )
    ql = QuestionList(tmp_path)
    inside = ql.ask(
        "operator",
        "Leaf scope?",
        ["yes", "no"],
        source="REQ-QUESTION",
        audience="owner",
    )
    ql.ask(
        "operator",
        "Outside scope?",
        ["yes", "no"],
        source="REQ-OUTSIDE",
        audience="owner",
    )
    queues = _queues()
    queues["coding"].extend(
        [
            {
                "task_id": "P-leaf::T1",
                "element": "REQ-QUEUE",
                "status": "undelivered",
                "position": 3,
            },
            {
                "task_id": "P-other::T1",
                "element": "REQ-OTHER",
                "status": "claimed",
                "claim": {"worker": "w2"},
            },
        ]
    )

    scoped = delivery_board(
        tmp_path, element_id="SRC-1", storage=storage, queue_entries=queues
    )
    rows = _rows(scoped)
    assert set(rows) == {"SRC-1", "REQ-1", "REQ-2", "REQ-QUEUE", "REQ-QUESTION"}
    assert rows["REQ-QUEUE"][0] == "coding"
    assert rows["REQ-QUESTION"][1]["question_id"] == inside.id
    for lane in scoped["lanes"]:
        assert lane["count"] == len(lane["rows"])
    unscoped = _rows(delivery_board(tmp_path, storage=storage, queue_entries=queues))
    assert {"REQ-OTHER", "REQ-OUTSIDE"} <= set(unscoped)


def test_delivery_board_empty_window_explains_unavailability(tmp_path, board_state):
    board_state["elements"] = {"SRC-OLD": _el(kind="source", last_event_ts=_ts(61))}
    result = delivery_board(tmp_path, window="1h")
    assert result["available"] is False
    assert result["reason"]
    assert result["window"] == "1h"
    assert [lane["lane"] for lane in result["lanes"]] == list(DELIVERY_BOARD_LANES)
    assert all(lane["rows"] == [] and lane["count"] == 0 for lane in result["lanes"])


def test_delivery_board_without_plugin_has_core_lanes_only(tmp_path, board_state):
    result = delivery_board(tmp_path, plugin=False)
    lanes = [lane["lane"] for lane in result["lanes"]]
    assert {"analysis", "manager", "owner"} <= set(lanes)
    assert not {"coding", "testing", "devops"} & set(lanes)
    assert "REQ-4" not in _rows(result) or _rows(result)["REQ-4"][0] != "devops"


def test_delivery_board_with_plugin_adds_execution_lanes(tmp_path, board_state):
    lanes = [lane["lane"] for lane in delivery_board(tmp_path)["lanes"]]
    assert {"coding", "testing", "devops"} <= set(lanes)


@pytest.mark.asyncio
async def test_delivery_board_async_runs_off_event_loop(tmp_path, board_state):
    import threading

    from src.mcp import server

    seen = []
    real = journal_tools.delivery_board

    def spy(*a, **kw):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*a, **kw)

    journal_tools.delivery_board = spy
    try:
        result = await server._delivery_board_async(str(tmp_path), window="24h")
    finally:
        journal_tools.delivery_board = real
    assert seen == [False]
    assert "lanes" in result


@pytest.mark.asyncio
@verifies("COM-516", note="event-loop progress uses signals, not timing assertions.")
async def test_delivery_board_blocked_read_does_not_block_inbox(
    tmp_path, board_state, monkeypatch
):
    """

    Hold the board's projection read until the inbox has answered. Timeouts
    only guard against deadlock when board work moves onto the event loop.
    """
    import asyncio
    import threading

    from src.mcp import server

    question = QuestionList(tmp_path).ask(
        "coding", "Proceed?", ["yes", "no"], source="REQ-1", audience="owner"
    )
    entered = threading.Event()
    release = threading.Event()

    def blocked_projection(project_path, *, key):
        assert key == "delivery_state"
        entered.set()
        assert release.wait(timeout=5), "inbox did not release the board read"
        return {"key": key, "state": board_state, "last_seq": 42}

    monkeypatch.setattr(journal_tools, "projection_get", blocked_projection)
    board_task = asyncio.create_task(
        server._delivery_board_async(str(tmp_path), window="24h")
    )
    try:
        assert await asyncio.to_thread(entered.wait, 3), (
            "board never reached the projection"
        )
        feed = server._inbox_sync(str(tmp_path), for_role="coding")
        assert feed["open_count"] == 1
        assert [q["id"] for q in feed["questions"]] == [question.id]
        assert not board_task.done(), "the board should still be waiting for release"
    finally:
        release.set()
        board = await asyncio.wait_for(board_task, timeout=5)
    assert board["available"] is True
    assert _rows(board)["REQ-1"][1]["question_id"] == question.id


def _write_pause(project_path, *, resume_at):
    """A ``coding`` pause on disk that holds the push of ``P-idle::T1``."""
    import json

    from data.role_pause import PAUSE_STATE_FILE

    path = project_path / PAUSE_STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "coding": {
                    "role": "coding",
                    "provider": "claude-code",
                    "model": "opus",
                    "reason": "provider_limited",
                    "reset_at": (resume_at - timedelta(seconds=60)).isoformat(),
                    "resume_at": resume_at.isoformat(),
                    "deferred": [
                        {
                            "task_id": "P-idle::T1",
                            "payload": {
                                "task_id": "P-idle::T1",
                                "element_ids": ["REQ-7"],
                            },
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )


@verifies("COM-1469")
def test_delivery_board_held_marker_in_the_role_lane(tmp_path, board_state):
    """A push a role pause holds sits in the role's lane, marked as held."""
    resume_at = NOW + timedelta(hours=2)
    _write_pause(tmp_path, resume_at=resume_at)

    lane, row = _rows(delivery_board(tmp_path, window="24h"))["REQ-7"]

    assert lane == "coding"
    assert row["where_now"]["state"] == "held"
    assert row["where_now"]["task_id"] == "P-idle::T1"
    assert row["where_now"]["reason"] == "provider_pause"
    assert row["where_now"]["marker"].startswith("held: provider pause until ")
    assert datetime.fromisoformat(row["where_now"]["resume_at"]) == resume_at


@verifies("COM-1469")
def test_delivery_board_held_marker_gone_once_the_pause_lifts(tmp_path, board_state):
    """"""
    _write_pause(tmp_path, resume_at=NOW - timedelta(minutes=1))

    lane, row = _rows(delivery_board(tmp_path, window="24h"))["REQ-7"]

    assert lane == "manager"
    assert row["where_now"]["state"] == "between_steps"


@verifies("COM-2890")
def test_delivery_board_verified_plan_shows_promotion_and_live_confirmation_wait(
    tmp_path, board_state
):
    from src.journal.context import emit as journal_emit

    board_state["elements"]["REQ-7"] = _el(
        status="tested", phase="confirmed", plan_id="P-idle"
    )
    board_state["plans"]["P-idle"] = _plan(
        status="in_progress",
        revision=0,
        applied_ts=_ts(60),
        wbs={"T1": []},
        task_status={"T1": "done", "verify": "done"},
    )

    lane, row = _rows(delivery_board(tmp_path, window="24h"))["REQ-7"]
    assert lane == "devops"
    assert row["where_now"]["state"] == "waiting_for_promotion"
    assert row["where_now"]["waiting_for"] == "promotion"
    assert row["next_step"] == "promote"

    lane_no_plugin, _ = _rows(delivery_board(tmp_path, window="24h", plugin=False))[
        "REQ-7"
    ]
    assert lane_no_plugin == "closed_unconfirmed"

    journal_emit(
        "delivery/blue-promoted",
        {"revision": "rev-1", "plan_ids": ["P-idle"], "element_ids": ["REQ-7"]},
        project_path=tmp_path,
        elements=["REQ-7"],
    )

    lane, row = _rows(delivery_board(tmp_path, window="24h"))["REQ-7"]
    assert lane == "closed_unconfirmed"
    assert row["where_now"]["state"] == "waiting_for_live_confirmation"
    assert row["where_now"]["waiting_for"] == "live_confirmation"
    assert row["next_step"] == "confirm_live"
