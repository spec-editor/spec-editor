"""COM-1056 / COM-999: permit pool sizing across roles and the back-off."""

from __future__ import annotations

import threading

import pytest

from src.task_data.worker_permit import (
    BACKOFF_STEPS_SECONDS,
    PermitBackoff,
    PermitPoolUndersizedError,
    WorkerPermitConfig,
    WorkerPermitPool,
    resize_permit_pool,
    size_permit_pool,
)
from src.tracing import implements_module

implements_module("COM-1056", "COM-999", "COM-1437")


def test_per_role_default_pool_is_workers_plus_one():
    assert size_permit_pool(WorkerPermitConfig(), 3) == 4
    assert size_permit_pool(WorkerPermitConfig(), 0) == 2
    assert size_permit_pool(WorkerPermitConfig(max_concurrent=7), 3) == 7


def test_per_role_long_unit_does_not_block_other_role(monkeypatch):
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit", lambda *a, **k: None
    )
    pool = WorkerPermitPool(size_permit_pool(WorkerPermitConfig(), 2))
    release = threading.Event()
    held = threading.Event()

    def long_unit():
        with pool.acquire(role="coding", unit_id="a", max_wait_seconds=1) as o:
            assert o.held
            held.set()
            release.wait(5)

    t = threading.Thread(target=long_unit)
    t.start()
    assert held.wait(2)
    with pool.acquire(role="review", unit_id="b", max_wait_seconds=0.3) as o:
        assert o.held
    release.set()
    t.join()


def test_grow_to_adds_permits():
    pool = WorkerPermitPool(1)
    pool.grow_to(3)
    assert pool.free_permits() == 3


def test_backoff_steps_gate_and_throttled_journal(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append(payload),
    )
    now = [0.0]
    b = PermitBackoff("coding", clock=lambda: now[0])
    assert not b.blocked()
    steps = [b.on_timeout("t") for _ in range(3)]
    assert steps == [*BACKOFF_STEPS_SECONDS, BACKOFF_STEPS_SECONDS[-1]]
    assert b.blocked()  # no claims during back-off
    now[0] = 30.1
    assert not b.blocked()
    assert len(events) == 1  # once per minute, not per attempt
    now[0] = 61.0
    b.on_timeout("t")
    assert len(events) == 2 and events[1]["suppressed"] == 2
    b.reset()
    assert not b.blocked()
    assert b.on_timeout("t") == 0.3


def test_resize_aimd_journals_each_change(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, **k: events.append((kind, k)),
    )
    pool = WorkerPermitPool(8)
    assert resize_permit_pool(pool, 0.05) == 9
    assert resize_permit_pool(pool, 0.9) == 4
    assert pool.free_permits() == 4
    assert resize_permit_pool(pool, 0.9, floor=4) == 4
    assert [k for k, _ in events] == ["worker/permit-resized"] * 2
    assert events[1][1]["payload"]["from"] == 9


def test_thirteen_workers_default_pool_14_no_timeout(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    size = size_permit_pool(WorkerPermitConfig(), 13)
    assert size == 14
    pool = WorkerPermitPool(size)
    held = []
    for i in range(13):
        cm = pool.acquire(role=f"r{i % 3}", unit_id=f"u{i}", max_wait_seconds=0.2)
        assert cm.__enter__().held
        held.append(cm)
    for cm in held:
        cm.__exit__(None, None, None)
    assert not [k for k, _ in events if k == "worker/permit-timeout"]


def test_explicit_below_worker_count_refused_with_one_event(monkeypatch):
    events = []
    monkeypatch.setattr(
        "src.task_data.worker_permit.journal_emit",
        lambda kind, payload=None, **kw: events.append((kind, payload)),
    )
    monkeypatch.setattr("src.task_data.worker_permit._undersized_journalled", False)
    cfg = WorkerPermitConfig(max_concurrent=8)
    for _ in range(2):
        with pytest.raises(PermitPoolUndersizedError):
            size_permit_pool(cfg, 13)
    assert events == [
        ("worker/permit-undersized", {"workers": 13, "max_concurrent": 8})
    ]
