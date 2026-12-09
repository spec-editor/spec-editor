""""""

from data.restart_drain import RestartDrainCoordinator
from src.tracing import implements_module

implements_module("COM-593", note="per-role drain / stop.")


def _coord(now):
    return RestartDrainCoordinator(
        "/tmp/agents_drain_proj",
        baseline_hashes={},
        emit=lambda *a, **k: None,
        clock=lambda: now[0],
    )


def test_agents_drain_worker_finishes_current_then_stopped():
    now = [0.0]
    c = _coord(now)
    c.begin_run("r1", "T1", "coding")
    assert c.drain_role("coding") == "draining"
    assert c.claims_allowed("coding") is False
    assert c.claims_allowed("tester") is True
    c.end_run("r1")
    assert c.role_state("coding") == "stopped"
    assert c.start_role("coding") == "running"


def test_agents_drain_worker_timeout_requeues_same_attempt():
    now = [0.0]
    c = _coord(now)
    got = []
    c.begin_run(
        "r1",
        "T1",
        "coding",
        attempt=2,
        requeue=lambda r: got.append((r.task_id, r.attempt)),
    )
    c.drain_role("coding", timeout=10)
    now[0] = 11
    c.poll_roles()
    assert got == [("T1", 2)]
    assert c.role_state("coding") == "stopped"


def test_agents_drain_worker_stop_is_immediate():
    now = [0.0]
    c = _coord(now)
    got = []
    c.begin_run("r1", "T1", "devops", requeue=lambda r: got.append(r.task_id))
    assert c.stop_role("devops") == ("r1",)
    assert got == ["T1"] and c.role_state("devops") == "stopped"
