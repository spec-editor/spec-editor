""""""

from datetime import UTC, datetime

from src.agents.duty_runtime import check_learning_dormancy, detect_duty_findings
from src.agents.duty_service import run_resident_duty_pass
from src.agents.questions import QuestionList
from src.journal.reader import JournalReader
from src.tracing import emit_op_event, implements_module, verifies

implements_module("COM-1678")


def test_detect_duty_findings_journals_each_detection():
    events = []
    proj = {
        "loop": {"alive": False},
        "plans": [{"id": "PLAN-1", "ready": 2, "queued": 0}],
        "disk_below_guard": {"free_gb": 1},
        "default_provider_roles": ["analyst"],
    }
    out = detect_duty_findings(proj, lambda n, p: events.append((n, p)))
    assert {f["check"] for f in out} == {
        "loop-down",
        "zero-dispatch",
        "disk-below-guard",
        "default-provider-fallback",
    }
    assert all(
        n == "duty/finding" and {"check", "subject", "evidence"} <= p.keys()
        for n, p in events
    )
    assert detect_duty_findings({"loop": {"alive": True}}, lambda n, p: None) == []


def _emit_test_event(project_path, kind: str, agent: str, ts_epoch: float) -> None:
    emit_op_event(
        kind,
        "info",
        kind,
        {"status": "ok"},
        element_id="COM-3167",
        operation="delivery",
        delivery=True,
        project_path=project_path,
        agent=agent,
        ts=datetime.fromtimestamp(ts_epoch, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        outcome="ok",
    )


@verifies("COM-3167")
def test_learning_dormancy(tmp_path, monkeypatch):
    events = []

    def emit(name, payload):
        events.append((name, payload))

    assert (
        check_learning_dormancy(
            {
                "learning": {
                    "enabled": False,
                    "completed_coding_tester_tasks_24h": 25,
                    "rule_injections_24h": 0,
                }
            },
            emit,
        )
        is None
    )
    assert (
        check_learning_dormancy(
            {
                "learning": {
                    "enabled": True,
                    "completed_coding_tester_tasks_24h": 19,
                    "rule_injections_24h": 0,
                }
            },
            emit,
        )
        is None
    )
    assert (
        check_learning_dormancy(
            {
                "learning": {
                    "enabled": True,
                    "completed_coding_tester_tasks_24h": 20,
                    "rule_injections_24h": 1,
                }
            },
            emit,
        )
        is None
    )
    assert events == []

    dormant_proj = {
        "loop": {"alive": True},
        "learning": {
            "enabled": True,
            "completed_coding_tester_tasks_24h": 20,
            "rule_injections_24h": 0,
        },
    }
    found = detect_duty_findings(dormant_proj, emit)
    assert len(found) == 1
    assert found[0]["check"] == "learning-dormancy"
    assert found[0]["subject"] == "learning"
    assert found[0]["evidence"]["completed_coding_tester_tasks_24h"] == 20
    assert found[0]["evidence"]["rule_injections_24h"] == 0
    assert len(events) == 1
    assert events[0][0] == "duty/finding"

    class Delivery:
        def duty_snapshot(self, _project):
            return {
                "queues": {"coding": {"in_work": 0, "waiting": 0}},
                "rows": [],
                "findings": [],
                "remedies": [],
            }

    now = 1_800_000_000.0
    (tmp_path / "project.yaml").write_text("key: duty-dormancy-test\n")
    (tmp_path / "local.yaml").write_text("learning:\n  enabled: true\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: Delivery())

    for i in range(12):
        _emit_test_event(tmp_path, "run/end", "coding", now - 600 - i)
    for i in range(8):
        _emit_test_event(tmp_path, "run/end", "tester", now - 1200 - i)
    _emit_test_event(tmp_path, "run/end", "coding", now - 90000)

    run_resident_duty_pass(tmp_path, now=now)
    open_qs = QuestionList(tmp_path).list_open()
    assert len(open_qs) == 1
    q = open_qs[0]
    assert q.audience == "team"
    assert q.category == "technical"
    assert q.source == "duty"
    assert q.context["kind"] == "learning_dormancy"
    assert q.context["tier"] == 2
    assert q.context["completed_coding_tester_tasks_24h"] == 20
    assert q.context["rule_injections_24h"] == 0
    findings = [
        e
        for e in JournalReader(tmp_path).iter_events(kinds=["duty/finding"])
        if e.payload.get("check") == "learning-dormancy"
    ]
    assert len(findings) == 1

    run_resident_duty_pass(tmp_path, now=now + 60)
    assert len(QuestionList(tmp_path).list_open()) == 1

    _emit_test_event(tmp_path, "learning/rule-injected", "coding", now + 90)
    run_resident_duty_pass(tmp_path, now=now + 120)
    resolved = [
        e
        for e in JournalReader(tmp_path).iter_events(kinds=["duty/fault-resolved"])
        if e.payload.get("check") == "learning-dormancy"
    ]
    assert len(resolved) == 1


@verifies("COM-3167")
def test_learning_dormancy_no_alert_when_disabled_or_insufficient_tasks(
    tmp_path, monkeypatch
):
    class Delivery:
        def duty_snapshot(self, _project):
            return {
                "queues": {"coding": {"in_work": 0, "waiting": 0}},
                "rows": [],
                "findings": [],
                "remedies": [],
            }

    now = 1_800_000_000.0
    (tmp_path / "project.yaml").write_text("key: duty-dormancy-off\n")
    (tmp_path / "local.yaml").write_text("learning:\n  enabled: false\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: Delivery())

    for i in range(20):
        _emit_test_event(tmp_path, "run/end", "coding", now - 600 - i)

    run_resident_duty_pass(tmp_path, now=now)
    assert QuestionList(tmp_path).list_open() == []

    (tmp_path / "local.yaml").write_text("learning:\n  enabled: true\n")
    _emit_test_event(tmp_path, "learning/rule-injected", "coding", now - 10)
    run_resident_duty_pass(tmp_path, now=now + 60)
    assert QuestionList(tmp_path).list_open() == []
