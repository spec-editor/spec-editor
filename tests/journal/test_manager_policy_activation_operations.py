"""manager_policy_activation operations (COM-413: activate / reject / rollback)."""

import pytest

from src.journal import reset_journal_cache
from src.journal.manager_policy_activation import (
    ActivationError,
    activate,
    reject,
    rollback,
)
from src.journal.manager_policy_simulation import simulate_day
from src.journal.manager_policy_versions import (
    create_candidate,
    get_active,
    read_version,
)
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter

DAY = "2026-10-03"


@pytest.fixture
def project(tmp_path):
    reset_journal_cache()
    ev = [
        {
            "seq": 1,
            "ts": f"{DAY}T01:00:00.000Z",
            "kind": "manager/decision_point",
            "payload": {"inputs": {"state": "blocked"}, "operator_decision": "split"},
        },
        {
            "seq": 2,
            "ts": f"{DAY}T02:00:00.000Z",
            "kind": "manager/decision_point",
            "payload": {"inputs": {"state": "odd"}, "operator_decision": "wait"},
        },
    ]
    with JournalWriter(tmp_path) as writer:
        for event in ev:
            writer.append(event["kind"], event["payload"], ts=event["ts"])
    create_candidate(
        tmp_path,
        [{"id": "R1", "when": {"state": "blocked"}, "decision": "hold"}],
        "operator",
    )
    yield tmp_path
    reset_journal_cache()


def test_manager_policy_activation_operations(project):
    base = simulate_day(project, DAY, 1)
    better = create_candidate(
        project,
        [{"id": "R1", "when": {"state": "blocked"}, "decision": "split"}],
        "reflection",
    )
    worse = create_candidate(project, [], "reflection")
    better_run = simulate_day(project, DAY, better)
    worse_run = simulate_day(project, DAY, worse)

    with pytest.raises(ActivationError):  # no paired run of the active version
        activate(project, better, [better_run])
    with pytest.raises(ActivationError):  # turns a decided point into requires_model
        activate(project, worse, [worse_run, base])
    assert get_active(project) == 1

    reject(project, worse, [worse_run, base])
    assert read_version(project, worse)["status"] == "rejected"
    assert activate(project, better, [better_run, base]) == better
    assert get_active(project) == better
    assert rollback(project) == 1 and get_active(project) == 1
    with pytest.raises(ActivationError):
        rollback(project)

    events = [
        e
        for e in JournalReader(project).iter_events()
        if e.kind.startswith("manager_policy/")
    ]
    assert [e.kind for e in events] == [
        "manager_policy/rejected",
        "manager_policy/activated",
        "manager_policy/rolled_back",
    ]
    assert (
        events[1].payload.items()
        >= {"version_before": 1, "version_after": better}.items()
    )
    assert events[1].payload["run_ids"] == [better_run, base]
    assert events[2].payload["version_before"] == better
    assert events[2].payload["version_after"] == 1
    assert not list(JournalReader(project).iter_events(kinds=["llm/call-finished"]))
