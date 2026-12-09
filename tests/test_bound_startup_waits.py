"""COM-1542: start-up waits are bounded and logged."""

import threading

import pytest

from src.mcp import gc_maintain
from src.mcp.startup_waits import bounded_join, bounded_lock


def test_bound_startup_waits_lock_times_out_naming_target():
    lock = threading.Lock()
    lock.acquire()
    with pytest.raises(TimeoutError, match="held-elsewhere"):
        with bounded_lock(lock, "held-elsewhere", 0.05):
            pass


def test_bound_startup_waits_join_returns_false_on_hang():
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, daemon=True)
    t.start()
    assert bounded_join(t, "hung-thread", 0.05) is False
    stop.set()


def test_bound_startup_waits_gc_install_is_bounded(monkeypatch):
    monkeypatch.setattr("src.mcp.startup_waits.STARTUP_WAIT_TIMEOUT_S", 0.05)
    gc_maintain._LOCK.acquire()
    try:
        with pytest.raises(TimeoutError, match="gc_maintain"):
            gc_maintain.install()
    finally:
        gc_maintain._LOCK.release()


def test_bound_startup_waits_lock_named_under_load():
    """Under contention every blocked waiter times out naming the lock it waited on."""
    lock = threading.Lock()
    lock.acquire()
    errors: list[str] = []

    def waiter(i: int) -> None:
        try:
            with bounded_lock(lock, f"startup-lock-{i}", 0.1):
                pass
        except TimeoutError as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=waiter, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    lock.release()
    assert len(errors) == 8
    for i in range(8):
        assert any(f"startup-lock-{i}" in e for e in errors)
