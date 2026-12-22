"""COM-379/COM-380: the worker permit acquired around ``yield_to_interactive``
is held per unit of work, not per thread, and its acquire is bounded by
``max_wait_seconds``.



"""

from __future__ import annotations

import concurrent.futures
import threading

from src.mcp.interactive_priority import yield_to_interactive
from src.task_data.worker_permit import (
    WORKER_PERMIT_TIMEOUT_KIND,
    WorkerPermitPool,
    acquire_permit_start,
    release_permit_end,
)
from src.tracing import implements_module

implements_module("COM-379", "COM-380")


def test_work_unit_slot_survives_different_pool_threads(monkeypatch):
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit", lambda *a, **kw: None
    )
    pool = WorkerPermitPool(max_permits=1)

    def run_unit(unit_id: str) -> None:
        yield_to_interactive(max_wait_seconds=0.0)
        outcome = acquire_permit_start(
            role="worker", unit_id=unit_id, max_wait_seconds=1.0, pool=pool
        )
        try:
            assert outcome.held
        finally:
            release_permit_end(outcome, pool=pool)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(run_unit, "task-1").result(timeout=5)
        executor.submit(run_unit, "task-2").result(timeout=5)

    assert pool.free_permits() == 1


def test_work_unit_slot_released_after_exception_on_another_thread(monkeypatch):
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit", lambda *a, **kw: None
    )
    pool = WorkerPermitPool(max_permits=1)

    def run_unit() -> None:
        outcome = acquire_permit_start(
            role="worker", unit_id="task-err", max_wait_seconds=1.0, pool=pool
        )
        try:
            raise RuntimeError("boom")
        finally:
            release_permit_end(outcome, pool=pool)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(run_unit)
        try:
            future.result(timeout=5)
        except RuntimeError:
            pass

    assert pool.free_permits() == 1


def test_acquire_timeout_journals_and_lets_unit_proceed(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    pool = WorkerPermitPool(max_permits=1)
    holder_ready = threading.Event()
    release_holder = threading.Event()

    def hold_the_only_permit() -> None:
        outcome = acquire_permit_start(
            role="worker", unit_id="holder", max_wait_seconds=1.0, pool=pool
        )
        holder_ready.set()
        release_holder.wait(timeout=5)
        release_permit_end(outcome, pool=pool)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        holder_future = executor.submit(hold_the_only_permit)
        holder_ready.wait(timeout=5)

        outcome = acquire_permit_start(
            role="worker", unit_id="waiter", max_wait_seconds=0.05, pool=pool
        )
        assert not outcome.held
        release_permit_end(outcome, pool=pool)

        release_holder.set()
        holder_future.result(timeout=5)

    assert pool.free_permits() == 1
    timeout_events = [p for kind, p in events if kind == WORKER_PERMIT_TIMEOUT_KIND]
    assert len(timeout_events) == 1
    assert timeout_events[0]["unit_id"] == "waiter"
    assert timeout_events[0]["held"] is False
    assert timeout_events[0]["role"] == "worker"
    assert "wait_seconds" in timeout_events[0]
