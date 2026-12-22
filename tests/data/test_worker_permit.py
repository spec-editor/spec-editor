"""COM-379: the worker permit is held per unit of work, not per thread.

What this file pins:

* two units of work run back to back, each on its own pool thread (as
  ``asyncio.to_thread`` would dispatch them), never block each other and
  the pool's free-permit count returns to its starting value afterwards —
  including when a unit of work raises;
* when the one permit is already held, a second acquire gives up after its
  ``max_wait_seconds`` and journals the timeout instead of blocking.



"""

from __future__ import annotations

import concurrent.futures
import threading

import pytest

from src.task_data.worker_permit import (
    WORKER_PERMIT_ACQUIRED_KIND,
    WORKER_PERMIT_TIMEOUT_KIND,
    WorkerPermitPool,
    current_permit_unit_id,
)
from src.tracing import implements_module

implements_module("COM-379", "COM-380")


def test_sequential_units_on_different_threads_do_not_block(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    pool = WorkerPermitPool(max_permits=1)
    seen_unit_ids = []

    def run_unit(unit_id: str) -> None:
        with pool.acquire(
            role="worker", unit_id=unit_id, max_wait_seconds=1.0
        ) as outcome:
            assert outcome.held
            seen_unit_ids.append(current_permit_unit_id())

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(run_unit, "task-1").result(timeout=5)
        executor.submit(run_unit, "task-2").result(timeout=5)

    assert seen_unit_ids == ["task-1", "task-2"]
    assert pool.free_permits() == 1
    assert current_permit_unit_id() is None
    assert [kind for kind, _ in events] == [
        WORKER_PERMIT_ACQUIRED_KIND,
        WORKER_PERMIT_ACQUIRED_KIND,
    ]


def test_permit_released_after_exception(monkeypatch):
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit", lambda *a, **kw: None
    )
    pool = WorkerPermitPool(max_permits=1)

    def run_unit() -> None:
        with pool.acquire(role="worker", unit_id="task-err", max_wait_seconds=1.0):
            raise RuntimeError("boom")

    with (
        concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor,
        pytest.raises(RuntimeError),
    ):
        executor.submit(run_unit).result(timeout=5)

    assert pool.free_permits() == 1
    assert current_permit_unit_id() is None


def test_acquire_times_out_when_permit_unavailable(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    pool = WorkerPermitPool(max_permits=1)
    holder_ready = threading.Event()
    release_holder = threading.Event()

    def hold_the_only_permit() -> None:
        with pool.acquire(role="worker", unit_id="holder", max_wait_seconds=1.0):
            holder_ready.set()
            release_holder.wait(timeout=5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        holder_future = executor.submit(hold_the_only_permit)
        holder_ready.wait(timeout=5)

        with pool.acquire(
            role="worker", unit_id="waiter", max_wait_seconds=0.05
        ) as outcome:
            assert not outcome.held

        release_holder.set()
        holder_future.result(timeout=5)

    assert pool.free_permits() == 1
    timeout_events = [p for kind, p in events if kind == WORKER_PERMIT_TIMEOUT_KIND]
    assert len(timeout_events) == 1
    assert timeout_events[0]["unit_id"] == "waiter"
    assert timeout_events[0]["held"] is False


def test_five_expired_deadlines_journal_one_record(monkeypatch):
    """COM-380: one record per wait (waited_s, retries), none per retry, and
    no unit of work runs without a permit."""
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    pool = WorkerPermitPool(max_permits=1)
    holder = pool.acquire_start(role="worker", unit_id="holder", max_wait_seconds=1.0)
    assert holder.held
    events.clear()

    ran = []
    waited = 0.0
    outcome = None
    for attempt in range(5):
        outcome = pool.acquire_start(
            role="worker",
            unit_id="waiter",
            max_wait_seconds=0.01,
            retries=attempt + 1,
            waited_before=waited,
            give_up=attempt == 4,
        )
        waited += outcome.wait_seconds
        if outcome.held:
            ran.append(attempt)  # a unit of work would start here

    assert ran == []
    assert outcome is not None and not outcome.held
    assert len(events) == 1
    kind, payload = events[0]
    assert kind == WORKER_PERMIT_TIMEOUT_KIND
    assert payload["role"] == "worker"
    assert payload["unit_id"] == "waiter"
    assert payload["retries"] == 5
    assert payload["waited_s"] >= 5 * 0.01
    assert pool.free_permits() == 0

    pool.release_end(holder)
    assert pool.free_permits() == 1
