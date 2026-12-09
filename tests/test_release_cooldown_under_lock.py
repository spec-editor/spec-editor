""""""

import threading

from src.dispatcher import (
    RELEASE_DEFERRED,
    Dispatcher,
    ProcessOps,
    promote_under_lock,
)
from src.tracing import implements_module

implements_module("COM-1472")


def _d(events, now=100.0):
    return Dispatcher(
        ops=ProcessOps(alive=lambda k: None, start=lambda k: 1),
        emit=lambda kind, data: events.append((kind, data)),
        clock=lambda: now,
        project="p",
    )


def test_release_failing_cooldown_under_lock_is_deferred():
    events, promoted = [], []
    ok = promote_under_lock(
        _d(events),
        threading.Lock(),
        last_release_at=lambda: 95.0,
        cooldown_seconds=30.0,
        promote=lambda: promoted.append(1),
    )
    assert ok is False and promoted == []
    assert events == [(RELEASE_DEFERRED, {"key": "p", "reason": "cooldown"})]


def test_release_passing_cooldown_under_lock_promotes():
    events, promoted = [], []
    ok = promote_under_lock(
        _d(events),
        threading.Lock(),
        last_release_at=lambda: 10.0,
        cooldown_seconds=30.0,
        promote=lambda: promoted.append(1),
    )
    assert ok is True and promoted == [1] and events == []
