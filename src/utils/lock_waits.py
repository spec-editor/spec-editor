""""""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

from src.tracing import implements, implements_module

implements_module(
    "COM-436", note="which lock a thread waits for, and which thread holds it."
)


#: Who a wait belongs to. An engine sets it on its sweep thread, and the context
#: copy of ``asyncio.to_thread`` carries it into the threads its rules run in.
WAIT_OWNER: ContextVar[object | None] = ContextVar("lock_wait_owner", default=None)
# thread ident -> its nested waits: (lock name, holder reader, owner, holder ident reader)
_Wait = tuple[
    str, Callable[[], str | None], object | None, Callable[[], int | None] | None
]
_WAITS: dict[int, list[_Wait]] = {}
_WAITS_LOCK = threading.Lock()


@contextlib.contextmanager
def awaiting_lock(
    name: str,
    holder: Callable[[], str | None],
    holder_ident: Callable[[], int | None] | None = None,
) -> Iterator[None]:
    """Record that this thread waits for lock ``name`` while the block runs.

    ``holder_ident`` reads the holding thread's ident, so that a chain of waits
    can be followed (:func:`waits_for_thread`)."""
    ident = threading.get_ident()
    with _WAITS_LOCK:
        _WAITS.setdefault(ident, []).append(
            (name, holder, WAIT_OWNER.get(), holder_ident)
        )
    try:
        yield
    finally:
        with _WAITS_LOCK:
            _WAITS[ident].pop()
            if not _WAITS[ident]:
                del _WAITS[ident]


def awaited_lock(thread_ident: int | None, owner: object) -> dict[str, Any]:
    """``{awaited_lock, holder}`` of the wait of thread ``thread_ident``, else of a
    thread working for ``owner``; empty when neither waits for a lock."""
    with _WAITS_LOCK:
        waits = _WAITS.get(thread_ident) if thread_ident is not None else None
        if not waits:
            waits = next((w for w in _WAITS.values() if w[-1][2] is owner), None)
        if not waits:
            return {}
        name, holder, _, _ = waits[-1]
    # Read outside _WAITS_LOCK: a holder reader may take the awaited lock's own guard.
    return {"awaited_lock": name, "holder": holder()}


@implements("COM-2756", note="whether thread ``thread_ident``, or a thread working for")
def waits_for_thread(
    thread_ident: int | None, owner: object | None, target: int
) -> bool:
    """
    ``owner``, waits for thread ``target``: for a lock that ``target`` holds, or through
    a chain of locks whose holders wait for it."""
    with _WAITS_LOCK:
        innermost = {ident: waits[-1] for ident, waits in _WAITS.items() if waits}
    pending = [
        ident
        for ident, wait in innermost.items()
        if ident == thread_ident or (owner is not None and wait[2] is owner)
    ]
    seen: set[int] = set()
    while pending:
        ident = pending.pop()
        if ident in seen or ident not in innermost:
            continue
        seen.add(ident)
        read_holder = innermost[ident][3]
        # Read outside _WAITS_LOCK, as in awaited_lock.
        holder = read_holder() if read_holder is not None else None
        if holder == target:
            return True
        if holder is not None:
            pending.append(holder)
    return False


class NamedLock:
    """A lock that knows its name and holder, so a wait for it can be reported."""

    def __init__(self, name: str, lock: Any = None) -> None:
        self.name = name
        self._lock = lock if lock is not None else threading.Lock()
        self._holds: list[str] = []  # one entry per (re-entrant) acquisition
        self._idents: list[int] = []  # the holding thread's ident, per acquisition

    def holder(self) -> str | None:
        """The holding thread and the place it first took the lock at."""
        holds = self._holds[:1]
        return holds[0] if holds else None

    def holder_ident(self) -> int | None:
        """The ident of the holding thread; None while the lock is free."""
        idents = self._idents[:1]
        return idents[0] if idents else None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._lock.acquire(False):
            if not blocking:
                return False
            with awaiting_lock(self.name, self.holder, self.holder_ident):
                if not self._lock.acquire(True, timeout):
                    return False
        frame = sys._getframe(1)
        while frame.f_back is not None and frame.f_code.co_filename in (
            __file__,
            contextlib.__file__,
        ):
            frame = frame.f_back
        self._holds.append(
            f"{threading.current_thread().name} at "
            f"{frame.f_code.co_filename}:{frame.f_lineno}"
        )
        self._idents.append(threading.get_ident())
        return True

    def release(self) -> None:
        self._holds.pop()
        self._idents.pop()
        self._lock.release()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()
