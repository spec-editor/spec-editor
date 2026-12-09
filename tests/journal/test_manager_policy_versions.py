"""manager_policy_versions operations (COM-412: create_candidate / read_version / get_active / diff_versions)."""

import pytest

from src.journal.manager_policy_simulation import get_run, simulate_day
from src.journal.manager_policy_versions import (
    PolicyVersionError,
    create_candidate,
    diff_versions,
    get_active,
    read_version,
)
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter

R1 = {"id": "R1", "when": {"state": "blocked"}, "decision": "split"}
R2 = {"id": "R2", "when": {"state": "odd"}, "decision": "wait"}


def test_manager_policy_versions_operations(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
    v1 = create_candidate(tmp_path, [R1], "operator")
    assert get_active(tmp_path) == v1
    v2 = create_candidate(tmp_path, [{**R1, "decision": "escalate"}, R2], "reflection")
    assert v2 > v1 and get_active(tmp_path) == v1
    assert create_candidate(tmp_path, [R2], "operator") > v2
    got = read_version(tmp_path, v2)
    assert got["rules"] == [{**R1, "decision": "escalate"}, R2]
    assert (got["number"], got["origin"], got["status"]) == (
        v2,
        "reflection",
        "candidate",
    )
    assert read_version(tmp_path, v1)["status"] == "active"
    assert diff_versions(tmp_path, v1, v2) == {
        "added": ["R2"],
        "removed": [],
        "changed": ["R1"],
    }
    assert diff_versions(tmp_path, v2, 3) == {
        "added": [],
        "removed": ["R1"],
        "changed": [],
    }


def test_manager_policy_versions_errors_and_simulation_input(tmp_path):
    with pytest.raises(PolicyVersionError):
        create_candidate(tmp_path, [R1], "model")
    with pytest.raises(PolicyVersionError):
        read_version(tmp_path, 7)
    v1 = create_candidate(tmp_path, [R1], "operator")
    with JournalWriter(tmp_path) as writer:
        writer.append(
            "manager/decision_point",
            {"inputs": {"state": "blocked"}},
            ts="2026-10-03T01:00:00.000Z",
        )
    run = get_run(tmp_path, simulate_day(tmp_path, "2026-10-03", v1))
    assert run["decisions"][0]["decision"] == "split" and run["model_calls"] == 0
    assert not list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))
