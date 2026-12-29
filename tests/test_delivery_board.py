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
    "source_kind",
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
        lambda project_path, *, key, committed=False: {
            "key": key,
            "state": state,
            "last_seq": 42,
        },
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
        lambda project_path, *, key, committed=False: {
            "error": "Unknown projection key",
            "key": key,
        },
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

    def blocked_projection(project_path, *, key, committed=False):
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

    path = project_path / ".spec-editor" / "provider_pauses.json"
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
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol

    try:
        plugin_symbol("pipeline_data.role_pause", "held_pushes")
    except PluginUnavailableError:
        pytest.skip("provider-pause held marker requires delivery plugin")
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


@verifies("COM-3041")
def test_delivery_board_milestone_filter(tmp_path, board_state):
    from types import SimpleNamespace

    from src.mcp.journal_tools import delivery_board_schema
    from src.storage.models import ElementStatus, RelationshipEntry

    blocked_q = QuestionList(tmp_path).ask(
        "operator",
        "Unblock release item?",
        ["yes", "no"],
        source="REQ-5",
        audience="owner",
    )

    items = {
        "M-2.0": SimpleNamespace(
            id="M-2.0",
            title="Release 2.0",
            element_type="milestone",
            status=ElementStatus.REVIEWED,
            children=[],
            attributes={"kind": "release", "target": "2026-12-31"},
            tags=[],
            relationships={
                "includes": [
                    RelationshipEntry(role="includes", target="REQ-1"),
                    RelationshipEntry(role="includes", target="REQ-5"),
                    RelationshipEntry(role="includes", target="REQ-DONE"),
                ]
            },
        ),
        "M-DONE": SimpleNamespace(
            id="M-DONE",
            title="Already Ready",
            element_type="milestone",
            status=ElementStatus.CONFIRMED,
            children=[],
            attributes={"kind": "checkpoint", "target": "done"},
            tags=[],
            relationships={
                "includes": [RelationshipEntry(role="includes", target="REQ-DONE")]
            },
        ),
        "REQ-1": SimpleNamespace(
            id="REQ-1",
            title="First requirement",
            element_type="requirement",
            status=ElementStatus.DRAFT,
            children=[],
            attributes={},
            tags=[],
            relationships={},
        ),
        "REQ-5": SimpleNamespace(
            id="REQ-5",
            title="Blocked requirement",
            element_type="requirement",
            status=ElementStatus.DRAFT,
            children=[],
            attributes={},
            tags=[],
            relationships={},
        ),
        "REQ-DONE": SimpleNamespace(
            id="REQ-DONE",
            title="Confirmed requirement",
            element_type="requirement",
            status=ElementStatus.CONFIRMED,
            children=[],
            attributes={},
            tags=[],
            relationships={},
        ),
    }

    class _MilestoneStorage:
        def list_all(self):
            return list(items.values())

        def list_aspect(self, *args, **kwargs):
            return []

        def get_summaries(self, ids):
            return {eid: items[eid] for eid in ids if eid in items}

        def exists(self, eid):
            return eid in items

        def get_element_path(self, eid):
            return f"aspects/{items[eid].aspect}/{eid}.md"

        def read_element(self, eid):
            if eid not in items:
                raise KeyError(eid)
            return items[eid]

    storage = _MilestoneStorage()
    result = delivery_board(
        tmp_path,
        window="24h",
        milestone_id="M-2.0",
        storage=storage,
        queue_entries=_queues(),
    )

    assert result["available"] is True
    rows = _rows(result)
    assert set(rows) == {"REQ-1", "REQ-5"}
    assert [m["id"] for m in result["milestones"]] == ["M-2.0", "M-DONE"]

    ms = result["milestone"]
    assert ms["id"] == "M-2.0"
    assert ms["title"] == "Release 2.0"
    assert ms["ready"] == 1
    assert ms["total"] == 3
    assert ms["progress"] == "1 of 3 ready"
    assert ms["summary"] == "1 of 3 ready"
    assert ms["main_blocker"]["element"] == "REQ-5"
    assert blocked_q.id in ms["main_blocker"]["reason"]

    by_id = {r["element"]: r for r in ms["rows"]}
    assert by_id["REQ-DONE"]["ready"] is True
    assert by_id["REQ-DONE"]["status"] == "confirmed"
    assert by_id["REQ-DONE"]["blocker"] is None
    assert by_id["REQ-1"]["where_now"]["state"] == "running"
    assert by_id["REQ-1"]["next_step"] == "finish_task"
    assert by_id["REQ-5"]["where_now"]["state"] == "question"
    assert blocked_q.id in by_id["REQ-5"]["blocker"]
    assert by_id["REQ-5"]["next_step"] == "answer_question"

    done_result = delivery_board(
        tmp_path, window="24h", milestone_id="M-DONE", storage=storage
    )
    assert done_result["available"] is False
    assert done_result["milestone"]["progress"] == "1 of 1 ready"
    assert done_result["milestone"]["main_blocker"] is None

    assert "milestone_id" in delivery_board_schema()["inputSchema"]["properties"]


@verifies("COM-3040")
def test_milestone_readiness_in_load_card_and_element_view(tmp_path, board_state):
    from types import SimpleNamespace

    from src.mcp.journal_tools import element_view, load_card
    from src.storage.models import ElementStatus, RelationshipEntry

    blocked_q = QuestionList(tmp_path).ask(
        "operator", "Need sign-off?", ["yes", "no"], source="REQ-5", audience="owner"
    )

    milestone_attrs = {"kind": "release", "target": "2026-12-31"}
    items = {
        "M-2.0": SimpleNamespace(
            id="M-2.0",
            aspect="sources",
            title="Release 2.0",
            element_type="milestone",
            status=ElementStatus.REVIEWED,
            content="Release scope",
            parent=None,
            children=[],
            derived_from=[],
            provenance=None,
            content_hash=None,
            attributes=dict(milestone_attrs),
            tags=[],
            relationships={
                "includes": [
                    RelationshipEntry(role="includes", target="REQ-DONE"),
                    RelationshipEntry(role="includes", target="REQ-1"),
                    RelationshipEntry(role="includes", target="REQ-5"),
                ]
            },
        ),
        "REQ-DONE": SimpleNamespace(
            id="REQ-DONE",
            aspect="requirements",
            title="Confirmed item",
            element_type="requirement",
            status=ElementStatus.CONFIRMED,
            content="",
            parent=None,
            children=[],
            derived_from=[],
            provenance=None,
            content_hash=None,
            attributes={},
            tags=[],
            relationships={},
        ),
        "REQ-1": SimpleNamespace(
            id="REQ-1",
            aspect="requirements",
            title="In progress item",
            element_type="requirement",
            status=ElementStatus.DRAFT,
            content="",
            parent=None,
            children=[],
            derived_from=[],
            provenance=None,
            content_hash=None,
            attributes={},
            tags=[],
            relationships={},
        ),
        "REQ-5": SimpleNamespace(
            id="REQ-5",
            aspect="requirements",
            title="Blocked item",
            element_type="requirement",
            status=ElementStatus.DRAFT,
            content="",
            parent=None,
            children=[],
            derived_from=[],
            provenance=None,
            content_hash=None,
            attributes={},
            tags=[],
            relationships={},
        ),
    }

    class _CardStorage:
        def list_all(self):
            return list(items.values())

        def get_summaries(self, ids):
            return {eid: items[eid] for eid in ids if eid in items}

        def exists(self, eid):
            return eid in items

        def get_element_path(self, eid):
            return f"aspects/{items[eid].aspect}/{eid}.md"

        def read_element(self, eid):
            if eid not in items:
                raise KeyError(eid)
            return items[eid]

    storage = _CardStorage()

    card = load_card(tmp_path, storage, element_id="M-2.0")
    view = element_view(tmp_path, storage, element_id="M-2.0")

    for payload in (card, view):
        readiness = payload["milestone_readiness"]
        assert readiness["ready"] == 1
        assert readiness["total"] == 3
        assert readiness["summary"] == "1 of 3 ready"
        assert readiness["main_blocker"]["element"] == "REQ-5"
        assert blocked_q.id in readiness["main_blocker"]["reason"]
        rows_by_id = {r["element"]: r for r in readiness["rows"]}
        assert rows_by_id["REQ-DONE"]["status"] == "confirmed"
        assert rows_by_id["REQ-DONE"]["ready"] is True
        assert rows_by_id["REQ-DONE"]["where_now"]["state"] == "confirmed"
        assert rows_by_id["REQ-DONE"]["blocker"] is None
        assert rows_by_id["REQ-1"]["where_now"]["state"] == "in_progress"
        assert rows_by_id["REQ-1"]["next_step"] == "dispatch_next_task"
        assert rows_by_id["REQ-5"]["where_now"]["state"] == "question"
        assert blocked_q.id in rows_by_id["REQ-5"]["blocker"]
        assert rows_by_id["REQ-5"]["next_step"] == "answer_question"

    # Computed on the fly, never stored on the milestone element.
    assert items["M-2.0"].attributes == milestone_attrs

    non_milestone_card = load_card(tmp_path, storage, element_id="REQ-1")
    non_milestone_view = element_view(tmp_path, storage, element_id="REQ-1")
    assert "milestone_readiness" not in non_milestone_card
    assert "milestone_readiness" not in non_milestone_view


@verifies("CON-170")
def test_delivery_board_live_features_tab_clean(tmp_path, board_state):
    from types import SimpleNamespace

    from src.storage.models import ElementStatus

    def _summary(
        eid,
        *,
        aspect="sources",
        element_type="source",
        title=None,
        tags=None,
        attributes=None,
    ):
        return SimpleNamespace(
            id=eid,
            aspect=aspect,
            element_type=element_type,
            title=title or eid,
            status=ElementStatus.REVIEWED,
            children=[],
            tags=list(tags or []),
            attributes=dict(attributes or {}),
            relationships={},
        )

    items = {
        "SRC-100": _summary(
            "SRC-100",
            title="Owner-facing feature with explicit kind",
            attributes={"kind": "feature", "owner_approved": True},
        ),
        "REQ-100": _summary(
            "REQ-100",
            aspect="requirements",
            element_type="requirement",
            title="Requirement for SRC-100",
        ),
        "SRC-101": _summary(
            "SRC-101",
            title="Owner-facing feature without explicit kind",
            attributes={"owner_approved": True},
        ),
        "COM-101": _summary(
            "COM-101",
            aspect="modules",
            element_type="component",
            title="Component for SRC-101",
        ),
        "SRC-BUG-2038": _summary(
            "SRC-BUG-2038",
            title="criterion fails identically on consecutive plans",
            tags=["bug", "production"],
            attributes={"detected_by": "ops"},
        ),
        "COM-BUG-1": _summary(
            "COM-BUG-1",
            aspect="modules",
            element_type="component",
            title="Fix for SRC-BUG-2038",
        ),
        "SRC-200": _summary(
            "SRC-200",
            title="Bug with explicit kind attribute",
            attributes={"kind": "bug"},
        ),
        "SRC-1697": _summary(
            "SRC-1697",
            title="Confirmed source SRC-127 has open elements COM-119",
            attributes={},
        ),
        "SRC-300": _summary(
            "SRC-300",
            title="Consistency check with explicit kind",
            attributes={"kind": "check"},
        ),
        "SRC-400": _summary(
            "SRC-400",
            title="Operator technical source",
            attributes={"kind": "technical"},
        ),
        "KPI-001": _summary(
            "KPI-001",
            aspect="metrics",
            element_type="kpi",
            title="Observed share KPI",
        ),
        "REQ-ORPHAN": _summary(
            "REQ-ORPHAN",
            aspect="requirements",
            element_type="requirement",
            title="Standalone requirement without source",
        ),
    }

    class _BoardStorage:
        def list_all(self):
            return list(items.values())

        def list_aspect(self, *args, **kwargs):
            return []

        def exists(self, eid):
            return eid in items

        def read_element(self, eid):
            if eid not in items:
                raise KeyError(eid)
            return items[eid]

    board_state["elements"] = {
        "SRC-100": _el(kind="source", phase="analysis", requirement_ids=["REQ-100"]),
        "REQ-100": _el(phase="in_progress", plan_id="P-feat-1"),
        "SRC-101": _el(kind="source", phase="analysis", requirement_ids=["COM-101"]),
        "COM-101": _el(phase="testing", plan_id="P-feat-2"),
        "SRC-BUG-2038": _el(
            kind="source", phase="analysis", requirement_ids=["COM-BUG-1"]
        ),
        "COM-BUG-1": _el(phase="in_progress", plan_id="P-bug-1"),
        "SRC-200": _el(kind="source", phase="analysis"),
        "SRC-1697": _el(kind="source", phase="incoming"),
        "SRC-300": _el(kind="source", phase="incoming"),
        "SRC-400": _el(kind="source", phase="analysis"),
        "KPI-001": _el(phase="in_progress", plan_id="P-kpi"),
        "REQ-ORPHAN": _el(phase="in_progress", plan_id="P-orphan"),
    }
    board_state["plans"] = {
        "P-feat-1": _plan(),
        "P-feat-2": _plan(),
        "P-bug-1": _plan(),
        "P-kpi": _plan(),
        "P-orphan": _plan(),
    }

    ql = QuestionList(tmp_path)
    ql.ask(
        "operator",
        "Agent question?",
        ["ok"],
        source="delivery-coordinator",
        audience="owner",
    )
    ql.ask(
        "operator",
        "Breaker tripped?",
        ["reset"],
        source="breaker:PLAN-COM-2632-8b6e39de",
        audience="owner",
    )
    ql.ask("operator", "KPI threshold?", ["ok"], source="KPI-001", audience="owner")

    board = delivery_board(
        tmp_path,
        window="24h",
        storage=_BoardStorage(),
        parked_entries=[
            {
                "element_id": "COM-PARKED",
                "title": "Parked work",
                "plan_id": None,
                "reason": "hold",
                "by": "owner",
            }
        ],
    )
    rows = _rows(board)

    # Source kinds attached from source element metadata for sources and derived rows.
    assert rows["SRC-100"][1]["source_kind"] == "feature"
    assert rows["REQ-100"][1]["source"] == "SRC-100"
    assert rows["REQ-100"][1]["source_kind"] == "feature"
    assert rows["SRC-101"][1]["source_kind"] == "feature"
    assert rows["COM-101"][1]["source"] == "SRC-101"
    assert rows["COM-101"][1]["source_kind"] == "feature"

    assert rows["SRC-BUG-2038"][1]["source_kind"] == "bug"
    assert rows["COM-BUG-1"][1]["source"] == "SRC-BUG-2038"
    assert rows["COM-BUG-1"][1]["source_kind"] == "bug"
    assert rows["SRC-200"][1]["source_kind"] == "bug"

    assert rows["SRC-1697"][1]["source_kind"] == "check"
    assert rows["SRC-300"][1]["source_kind"] == "check"
    assert rows["SRC-400"][1]["source_kind"] == "technical"

    # Sourceless elements carry neither source nor source_kind.
    for sourceless in (
        "KPI-001",
        "delivery-coordinator",
        "breaker:PLAN-COM-2632-8b6e39de",
        "REQ-ORPHAN",
        "COM-PARKED",
    ):
        assert rows[sourceless][1]["source"] is None
        assert rows[sourceless][1]["source_kind"] is None

    # Feature-kind filtering keeps only feature sources and excludes bugs,
    # consistency-check rows, technical rows, and sourceless elements.
    feature_rows = [
        row
        for lane in board["lanes"]
        for row in lane["rows"]
        if row.get("source") and row.get("source_kind") == "feature"
    ]
    feature_sources = {row["source"] for row in feature_rows}
    feature_elements = {row["element"] for row in feature_rows}
    assert feature_sources == {"SRC-100", "SRC-101"}
    assert feature_elements == {"SRC-100", "REQ-100", "SRC-101", "COM-101"}
    assert not any("SRC-BUG" in str(r.get("source") or "") for r in feature_rows)
    assert not any(
        "Confirmed source" in str(r.get("title") or "")
        and "has open elements" in str(r.get("title") or "")
        for r in feature_rows
    )
    assert all(r.get("source") is not None for r in feature_rows)


@verifies("CON-170")
def test_delivery_board_source_kind_fallback_read_element(tmp_path, board_state):
    from types import SimpleNamespace

    items = {
        "SRC-T1": SimpleNamespace(
            id="SRC-T1",
            aspect="sources",
            element_type="source",
            title="Internal migration",
            tags=[],
            attributes={"kind": "technical"},
            children=[],
        ),
        "SRC-BP-1": SimpleNamespace(
            id="SRC-BP-1",
            aspect="sources",
            element_type="source",
            title="UI breakpoint capture",
            tags=[],
            attributes={"kind": "breakpoint"},
            children=[],
        ),
    }

    class _ReadOnlyStorage:
        def list_aspect(self, *args, **kwargs):
            return []

        def exists(self, eid):
            return eid in items

        def read_element(self, eid):
            return items[eid]

    board_state["elements"] = {
        "SRC-T1": _el(kind="source", phase="analysis", requirement_ids=["COM-T1"]),
        "COM-T1": _el(phase="in_progress", plan_id="P-t1"),
        "SRC-BP-1": _el(kind="source", phase="analysis"),
    }
    board_state["plans"] = {"P-t1": _plan()}

    rows = _rows(delivery_board(tmp_path, window="24h", storage=_ReadOnlyStorage()))
    assert rows["SRC-T1"][1]["source_kind"] == "technical"
    assert rows["COM-T1"][1]["source_kind"] == "technical"
    assert rows["SRC-BP-1"][1]["source_kind"] == "bug"


@verifies("COM-3063")
def test_delivery_board_exposes_convergence_burndown(tmp_path, board_state):
    from src.journal.writer import JournalWriter

    writer = JournalWriter(tmp_path)
    ts = NOW.isoformat()
    writer.append(
        "element/changed",
        {
            "element_id": "SRC-B1",
            "action": "created",
            "aspect": "sources",
            "element_type": "source",
            "status": "reviewed",
            "owner_approved": True,
        },
        elements=["SRC-B1"],
        ts=ts,
    )
    writer.append(
        "element/changed",
        {
            "element_id": "REQ-B1",
            "action": "created",
            "aspect": "requirements",
            "element_type": "requirement",
            "status": "reviewed",
        },
        elements=["REQ-B1"],
        ts=ts,
    )
    writer.append(
        "status/transition",
        {
            "element_id": "REQ-B1",
            "old_status": "reviewed",
            "new_status": "confirmed",
            "by": "agent:tester",
        },
        elements=["REQ-B1"],
        ts=ts,
    )

    result = delivery_board(tmp_path, window="24h")
    burndown = result["convergence_burndown"]
    assert len(burndown["sources"]["series"]) == 14
    assert burndown["sources"]["today"]["received"] == 1
    assert burndown["sources"]["today"]["closed"] == 0
    assert burndown["sources"]["today"]["convergence"] == -1
    assert burndown["sources"]["open_scope"] == 1
    assert burndown["elements"]["today"]["received"] == 2
    assert burndown["elements"]["today"]["closed"] == 1
    assert burndown["elements"]["today"]["convergence"] == -1
    assert burndown["elements"]["open_scope"] == 1


def test_delivery_board_skips_deleted_deprecated_and_tested_sources_keeps_drafts(
    tmp_path, board_state
):
    from types import SimpleNamespace

    from src.storage.models import ElementStatus

    board_state["elements"]["SRC-DEL"] = {
        "kind": "source",
        "status": None,
        "phase": "incoming",
        "plan_id": None,
        "escalation": "none",
        "blocked_reason": None,
        "last_event_ts": _ts(5),
        "gates": {},
    }
    board_state["elements"]["SRC-DEP"] = {
        "kind": "source",
        "status": "draft",
        "phase": "incoming",
        "plan_id": None,
        "escalation": "none",
        "blocked_reason": None,
        "last_event_ts": _ts(5),
        "gates": {},
    }
    board_state["elements"]["SRC-TESTED"] = {
        "kind": "source",
        "status": "tested",
        "phase": "confirmed",
        "plan_id": None,
        "escalation": "none",
        "blocked_reason": None,
        "last_event_ts": _ts(5),
        "gates": {},
    }
    board_state["elements"]["SRC-DRAFT"] = {
        "kind": "source",
        "status": "draft",
        "phase": "incoming",
        "plan_id": None,
        "escalation": "none",
        "blocked_reason": None,
        "last_event_ts": _ts(5),
        "gates": {},
    }

    items = {
        "SRC-DEP": SimpleNamespace(
            id="SRC-DEP",
            title="Deprecated on disk",
            element_type="source",
            aspect="sources",
            status=ElementStatus.DEPRECATED,
            attributes={},
            tags=[],
        ),
        "SRC-TESTED": SimpleNamespace(
            id="SRC-TESTED",
            title="Already tested",
            element_type="source",
            aspect="sources",
            status=ElementStatus.TESTED,
            attributes={},
            tags=[],
        ),
        "SRC-DRAFT": SimpleNamespace(
            id="SRC-DRAFT",
            title="Unapproved backlog draft",
            element_type="source",
            aspect="sources",
            status=ElementStatus.DRAFT,
            attributes={},
            tags=[],
        ),
    }

    class _FakeStorage:
        def list_all(self):
            return list(items.values())

        def list_aspect(self, _aspect):
            return []

        def read_element(self, eid):
            return items[eid]

    rows = _rows(delivery_board(tmp_path, window="24h", storage=_FakeStorage()))
    assert "SRC-DEL" not in rows
    assert "SRC-DEP" not in rows
    assert "SRC-TESTED" not in rows
    assert "SRC-DRAFT" in rows
    assert rows["SRC-DRAFT"][0] == "analysis"
