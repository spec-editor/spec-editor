"""Bounded remedies, forbidden matters and resident reports through real stores."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from src.agents.duty_runtime import (
    ACTION_CLASSES,
    STALL_REMEDY_CLASSES,
    apply_duty_action,
    apply_stall_remedy,
    class_apply_enabled,
    escalate_duty_forbidden,
    has_task_or_plan_effect,
    publish_duty_report,
)
from src.agents.duty_service import review_duty_action, run_resident_duty_pass
from src.agents.questions import QuestionList
from src.journal.duty_query import query_duty_summary
from src.journal.models import JournalEvent
from src.journal.projections import load_projection
from src.journal.projections.base import apply
from src.journal.projections.duty import DutyProjection, duty_kpis
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module(
    "COM-1679", "COM-1680", "COM-1681", "COM-2353", "COM-2354", "COM-2882"
)


BOUNDS = {
    "re-dispatch": {"ready": 1, "queued": 0, "terminal": False},
    "terminate-plan": {"duplicate": True, "terminal": False},
    "human-answer-retry": {
        "environmental": True,
        "out_of_attempts": True,
        "category": "technical",
        "audience": "team",
        "status": "open",
    },
    "restart-loop": {
        "alive": False,
        "current_build": "build-1",
        "stale_drain_file": True,
    },
    "kill-orphans": {
        "pid": 42,
        "age_seconds": 1801,
        "fixture_or_test": True,
        "project_owned": True,
        "has_task_ancestor": False,
    },
    "consume-closed-source-answers": {"answered_closed": ["Q-1"]},
    "gate-advisory": {"gate": "acceptance", "mode": "blocking"},
    "hold-promotions": {"consecutive_refused": 2},
    "stop-stale-stand-loops": {
        "mode": "full_system",
        "path": ".release-check/stand",
        "parent_alive": False,
        "age_seconds": 601,
    },
    "disk-reclaim": {"reclaimers": ["stale-verify-copies", "retained-revisions"]},
    "accept_minor_at_round_limit": {
        "status": "open",
        "minor_only": True,
        "at_round_limit": True,
    },
    "acknowledge_notice": {
        "status": "open",
        "category": "technical",
        "audience": "team",
        "decision": "acknowledge",
    },
    "acceptance_failure": {
        "status": "open",
        "category": "technical",
        "audience": "team",
        "decision": "retry",
    },
    "failed_plan_no_remedy": {
        "status": "open",
        "category": "technical",
        "audience": "team",
        "decision": "replan",
        "prior_replans": 0,
    },
    "promotion_remedy": {
        "status": "open",
        "audience": "team",
        "decision": "apply remedy",
    },
    "idle_plan_resumed": {
        "status": "open",
        "audience": "team",
        "decision": "replan",
    },
    "duty_limit_pause": {
        "status": "open",
        "audience": "team",
        "decision": "replan",
    },
    "canary_hold": {
        "status": "open",
        "audience": "team",
        "decision": "retry",
    },
    "composed_agent_exhausted": {
        "status": "open",
        "audience": "team",
        "decision": "refine",
    },
    "plan_liveness_recovery": {
        "status": "open",
        "audience": "team",
        "decision": "retry",
    },
    "replan-superseded-element": {
        "element_id": "COM-101",
        "superseded_plan": True,
        "has_live_plan": False,
        "unfinished_work": ["AC-1"],
    },
    "requeue-orphaned-task": {
        "task_id": "TASK-201",
        "after_restart": True,
        "has_heartbeat": False,
        "claimed": False,
        "ended": False,
    },
    "requeue-promotion-cut-verify": {
        "task_id": "VERIFY-301",
        "verification": True,
        "cut_by_promotion": True,
        "requeued": False,
        "failure_count": 0,
        "counted_as_failure": False,
    },
    "dispatch-unstarted-plan": {
        "plan_id": "PLAN-401",
        "intake_complete": True,
        "task_count": 0,
        "terminal": False,
    },
    "plan-unplanned-prerequisite": {
        "element_id": "COM-501",
        "is_prerequisite": True,
        "has_plan": False,
    },
    "restore-dead-role": {
        "running": False,
        "operator_stopped": False,
        "provider_pause": False,
        "pool_usable": True,
        "open_dead_role_question": True,
    },
}


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    (tmp_path / "project.yaml").write_text("key: duty-test\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)


@pytest.mark.parametrize("cls", sorted(ACTION_CLASSES))
def test_dry_run_then_apply_records_immutable_before_and_after(cls):
    events, questions, effects = [], [], []
    state = deepcopy(BOUNDS[cls])

    def do():
        effects.append(cls)
        state["changed"] = True

    args = dict(
        kind=cls,
        before=lambda: state,
        do=do,
        after=lambda: state,
        emit=lambda k, p: events.append((k, p)),
        ask=questions.append,
    )
    assert apply_duty_action(cls, "subject", **args) == "proposed"
    assert not effects and not questions
    assert events[-1][0] == "duty/action-proposed"
    assert apply_duty_action(cls, "subject", owner_enabled=True, **args) == "applied"
    name, payload = events[-1]
    assert (
        name == "duty/action"
        and payload["class"] == cls
        and payload["subject"] == "subject"
    )
    assert "changed" not in payload["before"] and payload["after"]["changed"]


@pytest.mark.parametrize(
    "owner, decisions, expected",
    [
        (False, [], False),
        (False, [True] * 19, False),
        (False, [True] * 18 + [False] * 2, True),
        (False, [True] * 17 + [False] * 3, False),
        (True, [], True),
    ],
)
def test_class_enable_boundaries(owner, decisions, expected):
    assert class_apply_enabled(owner, decisions) is expected


@pytest.mark.parametrize(
    "cls, change",
    [
        ("re-dispatch", {"queued": 1}),
        ("terminate-plan", {"duplicate": False}),
        ("human-answer-retry", {"environmental": False}),
        ("restart-loop", {"stale_drain_file": False}),
        ("restart-loop", {"alive": True}),
        ("kill-orphans", {"age_seconds": 1800}),
        ("kill-orphans", {"has_task_ancestor": True}),
        ("kill-orphans", {"project_owned": False}),
        ("disk-reclaim", {"reclaimers": ["delete-arbitrary-build"]}),
    ],
)
def test_owner_enable_cannot_expand_remedy_bounds(cls, change):
    state = {**BOUNDS[cls], **change}
    effects, events = [], []
    assert (
        apply_duty_action(
            cls,
            "S",
            kind=cls,
            owner_enabled=True,
            before=lambda: state,
            do=lambda: effects.append(1),
            after=lambda: state,
            emit=lambda *e: events.append(e),
            ask=lambda _: pytest.fail("unexpected ask"),
        )
        == "skipped"
    )
    assert not effects and events[-1][0] == "duty/action-skipped"


@pytest.mark.parametrize(
    "kind,cost",
    [
        (k, 0)
        for k in [
            "product-question",
            "owner-question",
            "close-element",
            "deprecate-element",
            "config-edit",
            "promote",
            "rollback",
            "delete-outside-retention",
            "git",
        ]
    ]
    + [
        ("re-dispatch", 0.5001),
        ("re-dispatch", float("nan")),
        ("re-dispatch", float("inf")),
    ],
)
def test_forbidden_asks_once_and_touches_nothing(kind, cost):
    questions = []

    def forbidden():
        pytest.fail("forbidden matter touched an effect or state reader")

    assert (
        apply_duty_action(
            "re-dispatch",
            "PLAN-1",
            kind=kind,
            cost_usd=cost,
            owner_enabled=True,
            before=forbidden,
            do=forbidden,
            after=forbidden,
            emit=lambda *_: forbidden(),
            ask=questions.append,
        )
        == "escalated"
    )
    assert (
        len(questions) == 1
        and questions[0].count("?") == 1
        and "PLAN-1" in questions[0]
    )


def test_cost_limit_itself_is_allowed():
    assert not escalate_duty_forbidden("re-dispatch", 0.50, lambda _: pytest.fail())


def test_action_failure_is_not_reported_as_applied():
    events = []

    def fail():
        raise OSError("dispatch unavailable")

    with pytest.raises(OSError):
        apply_duty_action(
            "re-dispatch",
            "P",
            kind="re-dispatch",
            owner_enabled=True,
            before=lambda: BOUNDS["re-dispatch"],
            do=fail,
            after=lambda: {},
            emit=lambda *e: events.append(e),
            ask=lambda _: None,
        )
    assert [e[0] for e in events] == ["duty/action-failed"]


def test_report_cadence_escaping_and_publish_failure():
    events = []
    args = (
        {"coding": {"in_work": 2, "waiting": 3}},
        [
            {
                "number": 1,
                "priority": 2,
                "source": "SRC-1",
                "subtask": "T1",
                "summary": "a|b\nc",
            }
        ],
        [],
        [],
        {},
        lambda *e: events.append(e),
    )
    assert not publish_duty_report(1799, 0, *args)
    assert publish_duty_report(1800, 0, *args)
    assert [e[0] for e in events] == ["duty/kpi", "duty/report"]
    body = events[1][1]["body"]
    assert "coding: in work 2, waiting 3" in body and "a\\|b c" in body


class FixtureDelivery:
    def __init__(self):
        self.state = deepcopy(BOUNDS["re-dispatch"])
        self.applied = 0

    def duty_snapshot(self, project):
        return {
            "queues": {"coding": {"in_work": 1, "waiting": 2}},
            "rows": [
                {
                    "number": 1,
                    "priority": 3,
                    "source": "SRC-1",
                    "subtask": "T1",
                    "summary": "fixture",
                }
            ],
            "findings": [
                {
                    "check": "zero-dispatch",
                    "subject": "PLAN-1",
                    "evidence": {},
                    "fault_at": NOW - 7,
                }
            ],
            "remedies": [{"class": "re-dispatch", "subject": "PLAN-1"}],
        }

    def duty_subject_state(self, *args):
        return self.state

    def execute_duty_remedy(self, *args):
        self.applied += 1
        self.state["queued"] = 1


NOW = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()


@verifies("COM-2690", "REQ-476", note="snapshot, remedies and reporting never save.")
def test_entire_duty_pass_forbids_projection_saves(tmp_path, monkeypatch):
    """"""
    from src.agents import duty_service
    from src.journal.projections import save_projection
    from src.journal.projections.cache import projection_saves_allowed

    phases = []

    def check(phase):
        phases.append(phase)
        assert not projection_saves_allowed()
        with pytest.raises(RuntimeError, match="projection writer"):
            save_projection(tmp_path, "duty")

    class GuardedDelivery(FixtureDelivery):
        def duty_snapshot(self, project):
            check("snapshot")
            return super().duty_snapshot(project)

        def execute_duty_remedy(self, *args):
            check("remedy")
            super().execute_duty_remedy(*args)

    real_report = duty_service.publish_duty_report

    def report(*args, **kwargs):
        check("report")
        return real_report(*args, **kwargs)

    delivery = GuardedDelivery()
    monkeypatch.setattr(duty_service, "get_extension", lambda _: delivery)
    monkeypatch.setattr(duty_service, "publish_duty_report", report)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  apply_classes:\n    re-dispatch: true\n"
    )
    run_resident_duty_pass(tmp_path, now=NOW)
    assert phases == ["snapshot", "remedy", "report"]
    assert delivery.applied == 1
    assert projection_saves_allowed()
    assert load_projection(tmp_path, "duty")["last_report_at"] == NOW


@verifies("COM-1829", note="the report is a log record, not a question")
def test_resident_end_to_end_real_inbox_journal_ops_and_restart(tmp_path, monkeypatch):
    delivery = FixtureDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    run_resident_duty_pass(tmp_path, now=NOW)
    assert delivery.applied == 0

    assert QuestionList(tmp_path).list_open() == []
    state = load_projection(tmp_path, "duty")
    assert state["last_report_at"] == NOW
    assert state["findings"] == [] and state["actions"] == []
    events = list(JournalReader(tmp_path).iter_events())
    kpi = next(e for e in events if e.kind == "duty/kpi")
    assert kpi.payload["fault_to_detection_s"] == 7
    # A fresh service pass reloads cadence from disk/projection, not a timer.
    (tmp_path / "local.yaml").write_text(
        "duty:\n  apply_classes:\n    re-dispatch: true\n"
    )
    run_resident_duty_pass(tmp_path, now=NOW + 120)
    assert delivery.applied == 1 and QuestionList(tmp_path).list_open() == []
    run_resident_duty_pass(tmp_path, now=NOW + 1800)
    assert QuestionList(tmp_path).list_open() == []
    reports = list(JournalReader(tmp_path).iter_events(kinds=["duty/report"]))
    assert len(reports) == 2 and "(action)" in reports[-1].payload["body"]
    assert "zero-dispatch PLAN-1" not in reports[-1].payload["body"]
    summary = query_duty_summary(
        tmp_path,
        since=datetime.fromtimestamp(NOW - 43200, UTC).isoformat(),
        until=datetime.fromtimestamp(NOW + 43200, UTC).isoformat(),
    )
    ops = next(s for s in summary["sections"] if s["id"] == "interventions")
    assert any(
        r["kind"] == "duty/action"
        and r["origin"] == "operator"
        and r["target"] == "PLAN-1"
        for r in ops["rows"]
    )


def test_journal_reviews_are_unique_and_scoped_to_class(tmp_path, monkeypatch):
    writer = JournalWriter(tmp_path)
    for i in range(20):
        writer.append(
            "duty/action-proposed",
            {"action_id": str(i), "class": "re-dispatch", "subject": str(i)},
        )
        review_duty_action(tmp_path, str(i), i < 18, actor="operator")
    with pytest.raises(ValueError, match="already reviewed"):
        review_duty_action(tmp_path, "0", True, actor="operator")
    with pytest.raises(ValueError, match="human decision"):
        review_duty_action(tmp_path, "0", True, actor="agent:operator-on-duty")
    delivery = FixtureDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    run_resident_duty_pass(tmp_path, now=NOW)
    assert delivery.applied == 1
    decisions = load_projection(tmp_path, "duty")["decisions"]
    assert len(decisions) == 20 and {d["class"] for d in decisions.values()} == {
        "re-dispatch"
    }


def test_report_cursor_preserves_events_arriving_during_publication():
    events = [
        JournalEvent(
            seq=1,
            ts=datetime.fromtimestamp(NOW, UTC).isoformat(),
            kind="duty/finding",
            payload={"check": "a", "subject": "s"},
        ),
        JournalEvent(
            seq=2,
            ts=datetime.fromtimestamp(NOW + 1, UTC).isoformat(),
            kind="duty/finding",
            payload={"check": "b", "subject": "s"},
        ),
        JournalEvent(
            seq=3,
            ts=datetime.fromtimestamp(NOW + 2, UTC).isoformat(),
            kind="duty/report",
            payload={"at": NOW, "through_seq": 1},
        ),
    ]
    state = apply(DutyProjection(), events)
    assert [f["check"] for f in state["findings"]] == ["b"]


def test_daily_kpis_count_only_applied_actions_and_human_reviews():
    def event(seq, kind, payload):
        return JournalEvent(
            seq=seq,
            ts=datetime.fromtimestamp(NOW, UTC).isoformat(),
            kind=kind,
            payload=payload,
        )

    events = [
        event(
            1, "duty/action", {"action_id": "a", "class": "re-dispatch", "subject": "P"}
        ),
        event(
            2,
            "duty/action-proposed",
            {"action_id": "b", "class": "restart-loop", "subject": "loop"},
        ),
        event(
            3,
            "duty/action-reviewed",
            {
                "action_id": "a",
                "class": "re-dispatch",
                "agreed": False,
                "actor": "agent:operator-on-duty",
            },
        ),
        event(
            4,
            "duty/action-reviewed",
            {
                "action_id": "a",
                "class": "re-dispatch",
                "agreed": False,
                "actor": "human",
            },
        ),
        event(
            5,
            "duty/action-reviewed",
            {
                "action_id": "a",
                "class": "re-dispatch",
                "agreed": False,
                "actor": "human",
            },
        ),
        event(
            6,
            "duty/escalated",
            {"question_id": "Q1", "question": "What should be done?"},
        ),
        event(
            7,
            "duty/finding",
            {"check": "loop-down", "subject": "loop", "fault_at": NOW - 5},
        ),
    ]
    state = apply(DutyProjection(), events)
    assert duty_kpis(state, NOW) == {
        "actions_per_day": 1,
        "false_actions": 1,
        "escalations_per_day": 1,
        "fault_to_detection_s": 5,
        "unappliable_share": 0.0,
        "operator_compensating_actions": 0,
    }
    tomorrow = duty_kpis(state, NOW + 86400)
    assert (
        tomorrow["actions_per_day"]
        == tomorrow["false_actions"]
        == tomorrow["escalations_per_day"]
        == tomorrow["operator_compensating_actions"]
        == 0
    )
    assert tomorrow["unappliable_share"] is None


def test_resident_forbidden_matter_asks_once_across_passes(tmp_path, monkeypatch):
    delivery = FixtureDelivery()
    snapshot = delivery.duty_snapshot(tmp_path)
    snapshot["remedies"][0]["kind"] = "promote"
    monkeypatch.setattr(delivery, "duty_snapshot", lambda _: snapshot)
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    run_resident_duty_pass(tmp_path, now=NOW)
    run_resident_duty_pass(tmp_path, now=NOW + 120)
    questions = [
        q
        for q in QuestionList(tmp_path).list_open()
        if q.context["kind"] == "duty_forbidden"
    ]
    # COM-1862: a technical duty question is stored with audience team.
    assert len(questions) == 1 and questions[0].audience == "team"
    assert not delivery.applied
    state = load_projection(tmp_path, "duty")
    assert duty_kpis(state, NOW)["escalations_per_day"] == 1


def test_invalid_owner_policy_reports_incident_and_remains_dry_run(
    tmp_path, monkeypatch
):
    delivery = FixtureDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  apply_classes:\n    re-dispatch: 'true'\n"
    )
    run_resident_duty_pass(tmp_path, now=NOW)
    assert delivery.applied == 0
    assert QuestionList(tmp_path).list_open() == []
    assert any(
        "invalid duty policy" in e.payload.get("summary", "")
        for e in JournalReader(tmp_path).iter_events(kinds=["delivery/incident"])
    )


def test_approval_for_one_class_does_not_enable_another(tmp_path, monkeypatch):
    writer = JournalWriter(tmp_path)
    for i in range(20):
        writer.append(
            "duty/action-proposed",
            {"action_id": str(i), "class": "restart-loop", "subject": "loop"},
        )
        review_duty_action(tmp_path, str(i), True, actor="owner")
    delivery = FixtureDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    run_resident_duty_pass(tmp_path, now=NOW)
    assert delivery.applied == 0


@verifies("COM-1942")
def test_load_duty_projection_rebuilds_by_fold_when_stored_state_fails(monkeypatch):
    """"""
    from src.agents import duty_service
    from src.journal.projections import ProjectionGetError

    project = __import__("src.tracing", fromlist=["x"])._process_project
    from src.tracing import emit_op_event

    emit_op_event(
        "duty/heartbeat",
        "info",
        "hb",
        {"at": 123.0},
        project_path=project,
        element_id="COM-1942",
        operation="delivery",
        delivery=True,
    )

    def broken(path, key):
        raise ProjectionGetError(key, RuntimeError("corrupt"))

    monkeypatch.setattr(duty_service, "get_projection", broken)
    state = duty_service.load_duty_projection(project)
    assert state["last_cycle_at"] == 123.0 and state["last_seq"] > 0


def _apply(subject, state, events, asked, **kw):
    return apply_duty_action(
        "re-dispatch",
        subject,
        kind="re-dispatch",
        owner_enabled=True,
        agreements=[True],
        before=lambda: deepcopy(state),
        do=lambda: None,
        after=lambda: deepcopy(state),
        emit=lambda t, p: events.append((t, p)),
        ask=asked.append,
        **kw,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"element_statuses": ["confirmed", "deprecated"]},
        {"superseded": True},
    ],
)
def test_redispatch_bound_excludes_dead_plans(change):
    events, asked = [], []
    state = {**BOUNDS["re-dispatch"], **change}
    assert _apply("PLAN-1", state, events, asked) == "skipped"
    assert [t for t, _ in events] == ["duty/action-skipped"]
    live = {**BOUNDS["re-dispatch"], "element_statuses": ["confirmed", "draft"]}
    assert _apply("PLAN-2", live, [], []) == "applied"


def test_no_effect_action_is_not_repeated_and_finding_is_single():
    events, asked, no_effect = [], [], {}
    state = dict(BOUNDS["re-dispatch"])
    kw = {"no_effect": no_effect}
    assert _apply("PLAN-1", state, events, asked, **kw) == "applied"
    assert _apply("PLAN-1", state, events, asked, **kw) == "no-effect"
    assert _apply("PLAN-1", state, events, asked, **kw) == "no-effect"
    findings = [p for t, p in events if t == "duty/finding"]
    assert len(findings) == 1 and findings[0]["subject"] == "PLAN-1"


def test_hourly_ceiling_stops_class_and_asks_once():
    events, asked, counts, hit = [], [], {"re-dispatch": 2}, set()
    kw = {"applied_counts": counts, "ceiling": 2, "ceiling_hit": hit}
    state = dict(BOUNDS["re-dispatch"])
    assert _apply("PLAN-1", state, events, asked, **kw) == "ceiling"
    assert _apply("PLAN-2", state, events, asked, **kw) == "ceiling"
    assert [t for t, _ in events] == ["duty/finding"]
    assert len(asked) == 1


@verifies("COM-1946")
def test_duty_kpis_unappliable_and_compensating(tmp_path):
    def event(seq, kind, payload, ts=NOW):
        return JournalEvent(
            seq=seq,
            ts=datetime.fromtimestamp(ts, UTC).isoformat(),
            kind=kind,
            payload=payload,
        )

    # Mixed actions, decisions, unappliable decisions, and operator compensating actions
    events = [
        event(
            1,
            "duty/action",
            {"action_id": "a1", "class": "re-dispatch", "subject": "PLAN-1"},
        ),
        event(
            2,
            "duty/action",
            {"action_id": "a2", "class": "terminate-plan", "subject": "PLAN-2"},
        ),
        event(
            3,
            "duty/decision",
            {"question_id": "Q-1", "class": "other", "answer": "replan"},
        ),
        event(
            4,
            "duty/unappliable",
            {
                "question_id": "Q-1",
                "class": "other",
                "reason": "class-off",
                "answer": "replan",
            },
        ),
        event(
            5,
            "duty/decision",
            {"question_id": "Q-2", "class": "3a", "answer": "retry"},
        ),
        event(
            6,
            "duty/missed-case",
            {
                "subject": "PLAN-3",
                "fault": "stalled",
                "action": "replan",
                "kind": "manager_action",
            },
        ),
        event(
            7,
            "duty/missed-case",
            {
                "subject": "PLAN-4",
                "fault": "unpushed",
                "action": "plan_approved",
                "kind": "manager_action",
            },
        ),
        event(
            8,
            "operator/intervention",
            {"action": "re-push", "subject": "PLAN-5"},
        ),
    ]
    state = apply(DutyProjection(), events)
    kpis = duty_kpis(state, NOW)
    # 2 applied actions + 2 duty/decisions (1 of which was unappliable) => 1 / 4
    assert kpis["unappliable_share"] == pytest.approx(0.25)
    assert kpis["operator_compensating_actions"] == 3

    # Day with no events reports None share and 0 compensating actions
    tomorrow = duty_kpis(state, NOW + 86400)
    assert tomorrow["unappliable_share"] is None
    assert tomorrow["operator_compensating_actions"] == 0

    # When duty/unappliable occurs without a preceding duty/decision (e.g. agent error)
    err_state = apply(
        DutyProjection(),
        [
            event(
                1,
                "duty/action",
                {"action_id": "a1", "class": "re-dispatch", "subject": "PLAN-1"},
            ),
            event(
                2,
                "duty/unappliable",
                {"question_id": "Q-9", "class": "other", "reason": "duty agent failed"},
            ),
        ],
    )
    assert duty_kpis(err_state, NOW)["unappliable_share"] == pytest.approx(0.5)

    # End-to-end through JournalWriter -> load_projection -> duty_kpis -> publish_duty_report
    writer = JournalWriter(tmp_path)
    writer.append(
        "duty/decision",
        {"question_id": "Q-10", "class": "other", "answer": "replan"},
    )
    writer.append(
        "duty/unappliable",
        {"question_id": "Q-10", "class": "other", "reason": "class-off"},
    )
    writer.append(
        "duty/decision",
        {"question_id": "Q-11", "class": "3a", "answer": "retry"},
    )
    writer.append(
        "duty/missed-case",
        {
            "subject": "PLAN-10",
            "fault": "stalled",
            "action": "replan",
            "kind": "manager_action",
        },
    )
    loaded = load_projection(tmp_path, "duty")
    today_now = datetime.now(UTC).timestamp()
    loaded_kpis = duty_kpis(loaded, today_now)
    assert loaded_kpis["unappliable_share"] == pytest.approx(0.5)
    assert loaded_kpis["operator_compensating_actions"] == 1

    emitted: list[tuple[str, dict]] = []
    publish_duty_report(
        today_now,
        None,
        {},
        [],
        [],
        [],
        loaded_kpis,
        lambda k, p: emitted.append((k, p)),
    )
    kpi_payload = next(p for k, p in emitted if k == "duty/kpi")
    assert kpi_payload["unappliable_share"] == pytest.approx(0.5)
    assert kpi_payload["operator_compensating_actions"] == 1


@verifies("COM-1679")
def test_duty_per_element_limit_one_question(tmp_path, monkeypatch):
    # 1. Effect check: fails when neither a task nor a plan exists afterwards.
    events, asked, effects = [], [], []
    before_state = dict(BOUNDS["re-dispatch"])
    no_task_after = {**before_state, "ready": 2}
    res = apply_duty_action(
        "re-dispatch",
        "PLAN-NO-EFFECT",
        kind="re-dispatch",
        owner_enabled=True,
        before=lambda: deepcopy(before_state),
        do=lambda: effects.append("no-effect"),
        after=lambda: deepcopy(no_task_after),
        emit=lambda t, p: events.append((t, p)),
        ask=asked.append,
        effect_check=has_task_or_plan_effect,
    )
    assert res == "no-effect"
    assert any(t == "duty/action" and p.get("effect") is False for t, p in events)
    assert any(
        t == "duty/finding"
        and p["check"] == "no-effect-action"
        and p["evidence"]["reason"] == "no-task-or-plan-after-action"
        for t, p in events
    )
    assert not asked

    # Effect check succeeds when a task or a plan exists afterwards.
    assert has_task_or_plan_effect({"queued": 1})
    assert has_task_or_plan_effect({"task_id": "T-1"})
    assert has_task_or_plan_effect({"plan_id": "PLAN-2"})
    assert not has_task_or_plan_effect({"queued": 0, "ready": 1})

    # 2. Per-element limit stops a repeating action and asks once naming the cause.
    events, asked, calls = [], [], []
    element_counts: dict[str, int] = {}
    element_limit_hit: set[str] = set()

    def run_for(elem: str) -> str:
        return apply_duty_action(
            "re-dispatch",
            f"PLAN-{elem}",
            kind="re-dispatch",
            owner_enabled=True,
            before=lambda: deepcopy(BOUNDS["re-dispatch"]),
            do=lambda: calls.append(elem),
            after=lambda: {**BOUNDS["re-dispatch"], "queued": 1},
            emit=lambda t, p: events.append((t, p)),
            ask=asked.append,
            element_id=elem,
            element_counts=element_counts,
            element_limit=2,
            element_limit_hit=element_limit_hit,
            effect_check=has_task_or_plan_effect,
            cause="zero-dispatch",
        )

    assert run_for("COM-42") == "applied"
    assert run_for("COM-42") == "applied"
    assert run_for("COM-42") == "element-limit"
    assert run_for("COM-42") == "element-limit"
    assert calls == ["COM-42", "COM-42"]
    limit_findings = [
        p
        for t, p in events
        if t == "duty/finding" and p["check"] == "element-action-limit"
    ]
    assert len(limit_findings) == 1
    assert limit_findings[0]["subject"] == "COM-42"
    assert limit_findings[0]["evidence"]["cause"] == "zero-dispatch"
    assert len(asked) == 1
    assert (
        "COM-42" in asked[0]
        and "zero-dispatch" in asked[0]
        and asked[0].count("?") == 1
    )

    # Another element is not blocked by COM-42's limit.
    assert run_for("COM-99") == "applied"
    assert calls == ["COM-42", "COM-42", "COM-99"]

    # 3. Resident duty pass enforces duty.action_limit_per_element and opens one question.
    class RepeatingDelivery(FixtureDelivery):
        def execute_duty_remedy(self, *args):
            self.applied += 1
            self.state["queued"] = 1

        def reset_for_next_pass(self):
            self.state = deepcopy(BOUNDS["re-dispatch"])

    delivery = RepeatingDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    # Screen-cache slow-fold window must not make consecutive duty passes read stale state.
    monkeypatch.setattr("src.journal.seq_cache.SLOW_BUILD_S", 0.0)
    load_projection(tmp_path, "duty")
    (tmp_path / "local.yaml").write_text(
        "duty:\n"
        "  action_limit_per_element: 2\n"
        "  apply_classes:\n"
        "    re-dispatch: true\n"
    )
    run_resident_duty_pass(tmp_path, now=NOW)
    delivery.reset_for_next_pass()
    run_resident_duty_pass(tmp_path, now=NOW + 120)
    delivery.reset_for_next_pass()
    run_resident_duty_pass(tmp_path, now=NOW + 240)
    delivery.reset_for_next_pass()
    run_resident_duty_pass(tmp_path, now=NOW + 360)

    assert delivery.applied == 2
    open_qs = [q for q in QuestionList(tmp_path).list_open() if q.source == "duty"]
    assert len(open_qs) == 1
    assert "PLAN-1" in open_qs[0].question and "zero-dispatch" in open_qs[0].question


@verifies("COM-1744", "COM-1745")
def test_duty_pass_preserves_kpi_values_when_ops_extension_active(
    tmp_path, monkeypatch
):
    """Resident duty pass leaves runtime/kpi_values.json untouched when the ops extension owns KPI evaluation."""
    import json

    from src.extensions import register_extension, registry

    class StubOps:
        def record_event(self, project_root, event):
            return None

    kpi_path = tmp_path / "runtime" / "kpi_values.json"
    kpi_path.parent.mkdir(parents=True, exist_ok=True)
    seeded = {
        "computed_at": "2026-12-05T15:00:00+00:00",
        "kpis": {
            "KPI-010": {
                "title": "Sample KPI",
                "value": 0.1304,
                "samples": 23,
                "window": "24h",
                "target": 0.05,
                "direction": "min",
                "deviation": True,
                "breach_open": True,
                "owner_role": "devops",
            }
        },
    }
    kpi_path.write_text(json.dumps(seeded, indent=2), encoding="utf-8")
    before_text = kpi_path.read_text(encoding="utf-8")

    monkeypatch.setattr(registry, "_registered", dict(registry._registered))
    monkeypatch.setattr(registry, "_refused", dict(registry._refused))
    monkeypatch.setattr(registry, "_discovery_attempted", True)
    register_extension("ops", StubOps())

    delivery = FixtureDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)

    run_resident_duty_pass(tmp_path, now=NOW)
    run_resident_duty_pass(tmp_path, now=NOW + 60)

    assert kpi_path.read_text(encoding="utf-8") == before_text
    stored = json.loads(kpi_path.read_text(encoding="utf-8"))["kpis"]["KPI-010"]
    assert stored["value"] == 0.1304 and stored["samples"] == 23
    assert stored["deviation"] is True and stored["breach_open"] is True
    assert not [
        q
        for q in QuestionList(tmp_path).list_open()
        if (q.context or {}).get("kind") == "kpi_breach"
    ]


@verifies("COM-2882")
def test_duty_stall_remedy_classes(tmp_path, monkeypatch):
    expected_classes = {
        "replan-superseded-element",
        "requeue-orphaned-task",
        "requeue-promotion-cut-verify",
        "dispatch-unstarted-plan",
        "plan-unplanned-prerequisite",
    }
    assert expected_classes == STALL_REMEDY_CLASSES
    assert expected_classes <= ACTION_CLASSES

    fixtures = [
        (
            "replan-superseded-element",
            "COM-101",
            {
                "element_id": "COM-101",
                "superseded_plan": True,
                "has_live_plan": False,
                "unfinished_work": ["AC-1", "AC-2"],
            },
            lambda s: s.update(
                {
                    "has_live_plan": True,
                    "plan_id": "PLAN-NEW-101",
                    "planned_work": list(s["unfinished_work"]),
                }
            ),
            {"has_live_plan": True},
        ),
        (
            "requeue-orphaned-task",
            "TASK-201",
            {
                "after_restart": True,
                "has_heartbeat": False,
                "claimed": False,
                "ended": False,
                "queued": 0,
            },
            lambda s: s.update({"queued": 1, "task_id": "TASK-201-RETRY"}),
            {"claimed": True},
        ),
        (
            "requeue-promotion-cut-verify",
            "VERIFY-301",
            {
                "verification": True,
                "cut_by_promotion": True,
                "requeued": False,
                "failure_count": 0,
                "counted_as_failure": False,
                "queued": 0,
            },
            lambda s: s.update(
                {
                    "requeued": True,
                    "queued": 1,
                    "task_id": "VERIFY-301-RETRY",
                    "counted_as_failure": False,
                }
            ),
            {"cut_by_promotion": False},
        ),
        (
            "dispatch-unstarted-plan",
            "PLAN-401",
            {
                "intake_complete": True,
                "task_count": 0,
                "terminal": False,
                "queued": 0,
            },
            lambda s: s.update({"task_count": 1, "queued": 1, "task_id": "TASK-401"}),
            {"task_count": 1},
        ),
        (
            "plan-unplanned-prerequisite",
            "COM-501",
            {
                "element_id": "COM-501",
                "is_prerequisite": True,
                "has_plan": False,
            },
            lambda s: s.update({"has_plan": True, "plan_id": "PLAN-501"}),
            {"has_plan": True},
        ),
    ]

    for cls, subject, initial_state, mutate, out_of_bounds_patch in fixtures:
        # 1. Dry-run proposes without executing side effects.
        state = deepcopy(initial_state)
        events: list[tuple[str, dict]] = []
        asked: list[str] = []
        called: list[str] = []

        def _do(s=state, m=mutate, c=called, name=cls):
            c.append(name)
            m(s)

        assert (
            apply_stall_remedy(
                cls,
                subject,
                owner_enabled=False,
                before=lambda s=state: deepcopy(s),
                do=_do,
                after=lambda s=state: deepcopy(s),
                emit=lambda k, p, ev=events: ev.append((k, p)),
                ask=asked.append,
            )
            == "proposed"
        )
        assert not called and not asked
        assert events[-1][0] == "duty/action-proposed"
        assert events[-1][1]["class"] == cls

        # 2. Enabled applies on the stall fixture and verifies post-action effect.
        assert (
            apply_stall_remedy(
                cls,
                subject,
                owner_enabled=True,
                before=lambda s=state: deepcopy(s),
                do=_do,
                after=lambda s=state: deepcopy(s),
                emit=lambda k, p, ev=events: ev.append((k, p)),
                ask=asked.append,
            )
            == "applied"
        )
        assert called == [cls] and not asked
        action_kind, action_payload = events[-1]
        assert action_kind == "duty/action"
        assert action_payload["class"] == cls
        assert action_payload["subject"] == subject
        assert action_payload["effect"] is True
        if cls == "replan-superseded-element":
            assert action_payload["after"]["planned_work"] == ["AC-1", "AC-2"]
        if cls == "requeue-promotion-cut-verify":
            assert action_payload["after"]["failure_count"] == 0
            assert action_payload["after"]["counted_as_failure"] is False

        # 3. Out-of-bounds state is skipped even when owner-enabled.
        bad_state = {**initial_state, **out_of_bounds_patch}
        skip_events: list[tuple[str, dict]] = []
        assert (
            apply_stall_remedy(
                cls,
                subject,
                owner_enabled=True,
                before=lambda s=bad_state: deepcopy(s),
                do=lambda: pytest.fail(f"should not execute out-of-bounds {cls}"),
                after=lambda s=bad_state: deepcopy(s),
                emit=lambda k, p, ev=skip_events: ev.append((k, p)),
                ask=lambda _: pytest.fail("unexpected ask"),
            )
            == "skipped"
        )
        assert skip_events[-1][0] == "duty/action-skipped"

    # Promotion-cut verification counted as a failure does not pass the effect check.
    bad_verify = deepcopy(BOUNDS["requeue-promotion-cut-verify"])
    bad_verify_events: list[tuple[str, dict]] = []
    assert (
        apply_stall_remedy(
            "requeue-promotion-cut-verify",
            "VERIFY-BAD",
            owner_enabled=True,
            before=lambda: deepcopy(bad_verify),
            do=lambda: bad_verify.update(
                {"queued": 1, "requeued": True, "counted_as_failure": True}
            ),
            after=lambda: deepcopy(bad_verify),
            emit=lambda k, p: bad_verify_events.append((k, p)),
            ask=lambda _: pytest.fail("unexpected ask"),
        )
        == "no-effect"
    )
    assert any(
        k == "duty/finding" and p["check"] == "no-effect-action"
        for k, p in bad_verify_events
    )

    # Non-stall classes are rejected by apply_stall_remedy.
    with pytest.raises(ValueError, match="unknown stall remedy class"):
        apply_stall_remedy(
            "restart-loop",
            "loop",
            before=lambda: {},
            do=lambda: None,
            after=lambda: {},
            emit=lambda *_: None,
            ask=lambda _: None,
        )

    # End-to-end through duty.apply_classes in local.yaml and run_resident_duty_pass.
    class StallDelivery:
        def __init__(self):
            self.states = {
                (cls, subject): deepcopy(st) for cls, subject, st, _, _ in fixtures
            }
            self.mutators = {
                (cls, subject): mutate for cls, subject, _, mutate, _ in fixtures
            }
            self.applied: list[tuple[str, str]] = []

        def duty_snapshot(self, project):
            return {
                "queues": {},
                "rows": [],
                "findings": [],
                "remedies": [
                    {"class": cls, "subject": subject}
                    for cls, subject, _, _, _ in fixtures
                ],
            }

        def duty_subject_state(self, project, cls, subject):
            return self.states[(cls, subject)]

        def execute_duty_remedy(self, project, cls, subject):
            self.applied.append((cls, subject))
            self.mutators[(cls, subject)](self.states[(cls, subject)])

    delivery = StallDelivery()
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: delivery)
    yaml_classes = "\n".join(f"    {cls}: true" for cls in sorted(expected_classes))
    (tmp_path / "local.yaml").write_text(f"duty:\n  apply_classes:\n{yaml_classes}\n")

    run_resident_duty_pass(tmp_path, now=NOW)

    assert {cls for cls, _ in delivery.applied} == expected_classes
    incidents = list(JournalReader(tmp_path).iter_events(kinds=["delivery/incident"]))
    assert not incidents
    applied_events = list(JournalReader(tmp_path).iter_events(kinds=["duty/action"]))
    assert {e.payload["class"] for e in applied_events} == expected_classes
    assert all(e.payload.get("effect") is True for e in applied_events)
