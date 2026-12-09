"""manager_policy_simulation operations (COM-351.simulate_day / get_run)."""

import json

import pytest

from src.journal.manager_policy_simulation import SimulationError, get_run, simulate_day
from src.journal.writer import JournalWriter


def _project(tmp_path):
    ev = [
        {
            "seq": 1,
            "ts": "2026-10-03T01:00:00.000Z",
            "kind": "manager/decision_point",
            "payload": {"inputs": {"state": "blocked"}},
        },
        {
            "seq": 2,
            "ts": "2026-10-03T02:00:00.000Z",
            "kind": "manager/decision_point",
            "payload": {"inputs": {"state": "odd"}},
        },
    ]
    with JournalWriter(tmp_path) as writer:
        for event in ev:
            writer.append(event["kind"], event["payload"], ts=event["ts"])
    v = tmp_path / "manager_policy" / "versions"
    v.mkdir(parents=True)
    (v / "1.json").write_text(
        json.dumps(
            {"rules": [{"id": "R1", "when": {"state": "blocked"}, "decision": "split"}]}
        )
    )
    return tmp_path


def test_manager_policy_simulation_operations(tmp_path):
    p = _project(tmp_path)
    rid = simulate_day(p, "2026-10-03", 1)
    run = get_run(p, rid)
    assert run["model_calls"] == 0 and run["policy_version"] == 1
    assert run["date"] == "2026-10-03"
    assert [d["status"] for d in run["decisions"]] == ["decided", "requires_model"]
    assert run["decisions"][1]["decision"] is None
    run2 = get_run(p, simulate_day(p, "2026-10-03", 1))
    assert run2["decisions"] == run["decisions"]


def test_manager_policy_simulation_operations_errors(tmp_path):
    p = _project(tmp_path)
    with pytest.raises(SimulationError):
        simulate_day(p, "2026-10-03", 9)
    with pytest.raises(SimulationError):
        simulate_day(p, "2026-01-01", 1)
    assert not (p / "manager_policy" / "runs").exists()
