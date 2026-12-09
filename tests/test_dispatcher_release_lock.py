"""COM-1472: release cadence bounded by the cooldown and by coders in flight."""

import threading
from unittest.mock import MagicMock

from src.dispatcher import Dispatcher, allow_release, release_under_promotion_lock
from src.tracing import implements_module, verifies

implements_module("COM-1472")


COOLDOWN = 600.0


def _dispatcher(now: list[float]) -> tuple[Dispatcher, list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    d = Dispatcher(
        ops=MagicMock(),
        emit=lambda kind, payload: events.append((kind, payload)),
        clock=lambda: now[0],
        project="p",
    )
    return d, events


@verifies(
    "COM-1472",
    note="two releases that both passed the cooldown yield one promotion, one deferral.",
)
def test_two_releases_one_promotion():
    """"""
    now = [10_000.0]
    d, _ = _dispatcher(now)
    state = {"last_release_at": 1_000.0}
    lock = threading.Lock()
    promotions: list[int] = []
    outcomes: list[dict] = []

    # Both releases pass the cooldown check before either takes the lock.
    assert allow_release(
        d,
        last_release_at=state["last_release_at"],
        coder_started_at=[],
        cooldown_seconds=COOLDOWN,
    )

    def release(n: int) -> None:
        with lock:
            res = release_under_promotion_lock(
                d, last_release_at=state["last_release_at"], cooldown_seconds=COOLDOWN
            )
            outcomes.append(res)
            if res["promote"]:
                promotions.append(n)
                state["last_release_at"] = d.clock()

    threads = [threading.Thread(target=release, args=(n,)) for n in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(promotions) == 1
    promoted = [o for o in outcomes if o["promote"]]
    deferred = [o for o in outcomes if o["deferred"]]
    assert len(promoted) == 1 and promoted[0]["reason"] is None
    assert len(deferred) == 1
    assert deferred[0] == {"promote": False, "deferred": True, "reason": "cooldown"}


def test_allow_release_waits_for_cooldown():
    now = [1_000.0]
    d, _ = _dispatcher(now)
    assert not allow_release(
        d, last_release_at=900.0, coder_started_at=[], cooldown_seconds=COOLDOWN
    )
    assert allow_release(
        d, last_release_at=None, coder_started_at=[], cooldown_seconds=COOLDOWN
    )
    assert allow_release(
        d, last_release_at=400.0, coder_started_at=[], cooldown_seconds=COOLDOWN
    )


def test_allow_release_waits_for_coder_in_flight():
    now = [10_000.0]
    d, _ = _dispatcher(now)
    kw = {
        "last_release_at": None,
        "cooldown_seconds": COOLDOWN,
        "max_in_flight_minutes": 5.0,
    }
    # Coder running 6 minutes: longer than N=5 minutes, release waits.
    assert not allow_release(d, coder_started_at=[now[0] - 360], **kw)
    # One long-running coder among fresh ones still blocks.
    assert not allow_release(d, coder_started_at=[now[0] - 10, now[0] - 360], **kw)
    # Coders in flight for less than N minutes do not block.
    assert allow_release(d, coder_started_at=[now[0] - 10, now[0] - 299], **kw)
    # Once the long coder is gone the release proceeds.
    assert allow_release(d, coder_started_at=[], **kw)
