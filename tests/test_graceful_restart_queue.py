"""A graceful restart under load loses no task and runs none twice — REQ-025.


:class:`src.mcp.restart.RestartController` and
:class:`data.restart_drain.RestartDrainCoordinator`: the run in flight is
waited out to its safe point, a run that outlives its role's maximum is cut
and handed back, nothing new is claimed while draining, and the process
leaves with ``EXIT_RESTART``. The queue is a stream-shaped stand-in with a
pending-entries list (PEL): a claimed item stays pending until acked, so the
next process re-reads it from the PEL on start and every task is processed
exactly once.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from data.restart_drain import (
    RestartDrainCoordinator,
    module_hashes,
    register_drain_coordinator,
)
from data.restart_drain import unregister_drain_coordinator as _unregister_coordinator
from src.mcp.restart import (
    CONTROL_LOOP_RELEASE,
    ENV_SUPERVISED,
    EXIT_RESTART,
    RestartConfig,
    RestartController,
)
from src.mcp.restart import unregister_restart_controller as _unregister_controller
from src.tracing import implements_module

implements_module("REQ-025", note="the restart is driven end to end through the real")


RELEASE = f"{CONTROL_LOOP_RELEASE}:rev-abc123def456"
CODING_RUN_MAXIMUM_SECONDS = 1800.0
TESTER_RUN_MAXIMUM_SECONDS = 120.0


@pytest.fixture(autouse=True)
def _supervised(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(ENV_SUPERVISED, "1")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.on_sleep: Any = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self.now)


class _StreamQueue:
    """Consumer-group semantics: ``claim`` moves an item into the PEL with
    its attempt number, ``ack`` removes it, and a new consumer reads the PEL
    before any new item."""

    def __init__(self, task_ids: list[str]) -> None:
        self.new: list[str] = list(task_ids)
        self.pel: dict[str, int] = {}
        self.acked: list[str] = []

    def claim(self) -> tuple[str, int] | None:
        if not self.new:
            return None
        task_id = self.new.pop(0)
        self.pel[task_id] = 1
        return task_id, 1

    def ack(self, task_id: str) -> None:
        self.pel.pop(task_id)
        self.acked.append(task_id)

    def requeue(self, task_id: str, attempt: int) -> None:
        # Left unacked under the same attempt — a restart spends no retry.
        self.pel[task_id] = attempt

    def pending(self) -> list[tuple[str, int]]:
        return list(self.pel.items())


def _coordinator(project: Path, clock: _Clock) -> RestartDrainCoordinator:
    # A process-start fingerprint with one loaded src/ module edited since,
    # so the restart is not skipped as "same code".
    baseline = dict(module_hashes())
    edited = next(name for name in sorted(baseline) if name.startswith("src."))
    baseline[edited] = "hash-from-before-the-deploy"
    return RestartDrainCoordinator(
        project,
        run_maximums={
            "coding": CODING_RUN_MAXIMUM_SECONDS,
            "tester": TESTER_RUN_MAXIMUM_SECONDS,
        },
        baseline_hashes=baseline,
        emit=lambda *a, **k: None,
        clock=clock,
        sleep=clock.sleep,
        poll_interval=10.0,
    )


def _start(
    coordinator: RestartDrainCoordinator,
    queue: _StreamQueue,
    task_id: str,
    role: str,
    attempt: int,
) -> None:
    coordinator.begin_run(
        task_id,
        task_id,
        role,
        attempt=attempt,
        requeue=lambda run: queue.requeue(run.task_id, run.attempt),
    )


def test_restart_under_load_keeps_unfinished_tasks_and_processes_each_once(
    tmp_path: Path,
) -> None:
    queue = _StreamQueue(["T1", "T2", "T3", "T4"])
    clock = _Clock()
    coordinator = _coordinator(tmp_path, clock)
    register_drain_coordinator(coordinator)
    exits: list[int] = []
    try:
        # Two runs in flight: T1 reaches its safe point during the drain,
        # T2 outlives its role's maximum and has to be cut.
        t1, a1 = queue.claim()  # type: ignore[misc]
        _start(coordinator, queue, t1, "coding", a1)
        t2, a2 = queue.claim()  # type: ignore[misc]
        _start(coordinator, queue, t2, "tester", a2)

        def _t1_finishes(now: float) -> None:
            if now >= 300 and coordinator.end_run(t1) is not None:
                queue.ack(t1)

        clock.on_sleep = _t1_finishes
        controller = RestartController(
            tmp_path, exit_fn=exits.append, config=RestartConfig()
        )

        result = controller.request_restart(RELEASE, background=False)

        assert result["accepted"] is True
        assert exits == [EXIT_RESTART]
        # Draining claimed nothing new: T3 and T4 were never touched.
        assert not coordinator.claims_allowed("coding")
        assert queue.new == ["T3", "T4"]
        # T1 was waited out, T2 stays pending under the same attempt.
        assert queue.acked == ["T1"]
        assert queue.pending() == [("T2", 1)]
        assert coordinator.active_runs() == ()
    finally:
        _unregister_coordinator(tmp_path)
        _unregister_controller(tmp_path)

    # The next process: PEL first, then new items; each acked exactly once.
    processed: list[tuple[str, int]] = []
    for task_id, attempt in queue.pending():
        processed.append((task_id, attempt))
        queue.ack(task_id)
    while (item := queue.claim()) is not None:
        processed.append(item)
        queue.ack(item[0])

    assert processed == [("T2", 1), ("T3", 1), ("T4", 1)]
    assert sorted(queue.acked) == ["T1", "T2", "T3", "T4"]
    assert len(queue.acked) == len(set(queue.acked))
    assert queue.pending() == [] and queue.new == []
