"""Interactive-call priority over pipeline workers (REQ-048).

* :func:`mark_interactive_call` — brackets one interactive MCP call so the
  workers' :func:`yield_to_interactive` can back off while it is in flight.
* :func:`yield_to_interactive` — bounded sleep while interactive calls are
  in flight; holds nothing.

The worker permit itself (one permit per unit of work, COM-379/COM-380)
lives in :mod:`src.task_data.worker_permit`; callers use
``acquire_permit_start``/``release_permit_end`` from there directly.



"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from src.tracing import implements_module

implements_module("REQ-048", "COM-376")


_LOCK = threading.Lock()
_IN_FLIGHT = 0

_POLL_SECONDS = 0.02
_MAX_WAIT_SECONDS = 0.3


@contextmanager
def mark_interactive_call() -> Iterator[None]:
    """Bracket one interactive MCP call: workers back off while it runs."""
    global _IN_FLIGHT
    with _LOCK:
        _IN_FLIGHT += 1
    try:
        yield
    finally:
        with _LOCK:
            _IN_FLIGHT -= 1


def interactive_calls_in_flight() -> int:
    """How many interactive MCP calls are in flight right now."""
    with _LOCK:
        return _IN_FLIGHT


def yield_to_interactive(
    max_wait_seconds: float = _MAX_WAIT_SECONDS,
    poll_seconds: float = _POLL_SECONDS,
) -> None:
    """Sleep in short slices while an interactive call is in flight, bounded
    by ``max_wait_seconds`` so a worker under steady interactive traffic still
    gets to run. Holds no slot — see ``src.task_data.worker_permit.acquire_permit_start``."""
    deadline = time.monotonic() + max_wait_seconds
    while interactive_calls_in_flight() > 0 and time.monotonic() < deadline:
        time.sleep(poll_seconds)
