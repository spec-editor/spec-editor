"""Bounded, logged waits for server start-up (COM-1542).

Before the listener serves /capabilities no start-up step may wait on a lock,
condition or thread join without a timeout; each wait logs what it waits for.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator

from src.config import get_logger
from src.tracing import implements

logger = get_logger(__name__)

#: Longest a start-up step waits for one lock, condition or join.
STARTUP_WAIT_TIMEOUT_S = 30.0


@contextlib.contextmanager
@implements("COM-1542")
def bounded_lock(
    lock: threading.Lock | threading.RLock, target: str, timeout_s: float | None = None
) -> Iterator[None]:
    """Hold ``lock`` for the block; ``TimeoutError`` naming ``target`` when it
    is not free within ``timeout_s``.


    """
    limit = STARTUP_WAIT_TIMEOUT_S if timeout_s is None else timeout_s
    logger.info("startup_wait target=%s timeout_s=%.1f", target, limit)
    started = time.monotonic()
    if not lock.acquire(timeout=limit):
        logger.error("startup_wait_timeout target=%s timeout_s=%.1f", target, limit)
        raise TimeoutError(
            f"start-up wait on {target} not satisfied within {limit:.1f} s"
        )
    logger.info(
        "startup_wait_done target=%s waited_s=%.3f", target, time.monotonic() - started
    )
    try:
        yield
    finally:
        lock.release()


@implements("COM-1542")
def bounded_join(
    thread: threading.Thread, target: str, timeout_s: float | None = None
) -> bool:
    """Join ``thread`` for at most ``timeout_s``; ``True`` when it finished."""
    limit = STARTUP_WAIT_TIMEOUT_S if timeout_s is None else timeout_s
    logger.info("startup_wait target=%s timeout_s=%.1f", target, limit)
    thread.join(limit)
    if thread.is_alive():
        logger.error("startup_wait_timeout target=%s timeout_s=%.1f", target, limit)
        return False
    return True
