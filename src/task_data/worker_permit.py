"""COM-379: the worker permit, held per unit of work — never per thread.

A mechanism limiting concurrent worker activity (so interactive calls get
priority) must attach the *hold* of its permit to one unit of work — one
task a worker handles, one engine sweep — not to the thread that runs it.
A unit of work may run on an arbitrary pool thread (in particular through
``asyncio.to_thread``), so the thread that acquires a permit can differ
from the thread that releases it; :class:`threading.local` cannot express
that. A :class:`contextvars.ContextVar` can: it is copied into whichever
thread/task actually executes the unit of work, and :func:`acquire_permit`
guarantees the release happens on *that* copy's exit — including when the
unit of work raises.

``acquire_permit`` never blocks indefinitely: it waits at most
``max_wait_seconds``; on timeout the outcome is not ``held`` and the caller
must not start the unit of work (it retries after a back-off). Each wait is
journalled once, when it ends (acquired / timed out), with the role, the
unit's id, the total waited_s and the retries.

"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from src.journal.models import now_ts
from src.tracing import emit_op_event, implements, implements_module


def journal_emit(
    kind: str,
    payload: dict[str, object] | None = None,
    *,
    project_path: str | Path | None = None,
) -> None:
    """Emit a worker-permit journal event via the unified ``emit_op_event`` facade."""
    emit_op_event(
        kind,
        "info",
        kind,
        payload=payload or {},
        element_id="COM-379",
        operation=kind,
        delivery=True,
        project_path=project_path,
    )

implements_module('COM-379')


#: The section and the key of ``local.yaml`` the pool size is read from.
CONFIG_SECTION = "delivery"
WORKER_PERMIT_CONFIG_KEY = "worker_permit"

#: Journal event kinds for the acquire wait and its outcome (COM-379).
WORKER_PERMIT_ACQUIRED_KIND = "worker/permit-acquired"
WORKER_PERMIT_TIMEOUT_KIND = "worker/permit-timeout"

#: Back-off after a permit timeout (COM-999) and the journal throttle for
#: the re-queue / back-off record.
WORKER_PERMIT_BACKOFF_KIND = "worker/permit-backoff"
WORKER_PERMIT_UNDERSIZED_KIND = "worker/permit-undersized"
WORKER_PERMIT_RESIZED_KIND = "worker/permit-resized"
BACKOFF_STEPS_SECONDS = (0.3, 5.0)
BACKOFF_JOURNAL_INTERVAL_SECONDS = 60.0

__all__ = [
    "CONFIG_SECTION",
    "WORKER_PERMIT_ACQUIRED_KIND",
    "WORKER_PERMIT_CONFIG_KEY",
    "WORKER_PERMIT_TIMEOUT_KIND",
    "BACKOFF_STEPS_SECONDS",
    "WORKER_PERMIT_BACKOFF_KIND",
    "WORKER_PERMIT_UNDERSIZED_KIND",
    "PermitBackoff",
    "PermitPoolUndersizedError",
    "size_permit_pool",
    "resize_permit_pool",
    "WORKER_PERMIT_RESIZED_KIND",
    "PermitOutcome",
    "WorkerPermitConfig",
    "WorkerPermitPool",
    "acquire_permit",
    "acquire_permit_start",
    "current_permit_unit_id",
    "load_worker_permit_config",
    "release_permit_end",
]


@implements('COM-379')
class WorkerPermitConfig(BaseModel):
    """How many units of work may hold a permit at once.

    Read from ``delivery.worker_permit`` of the project's ``local.yaml`` by
    :func:`load_worker_permit_config`.

    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    #: ``None`` -- the default -- sizes the pool as the number of
    #: in-process workers + 1, so one permit never serves a whole process
    #: and a role never waits for a permit held by another role (COM-1056).
    max_concurrent: int | None = Field(default=None, ge=1)


@implements('COM-379')
def load_worker_permit_config(
    project_path: str | Path | None = None,
) -> WorkerPermitConfig:
    """``delivery.worker_permit`` of ``local.yaml``, or the defaults.

    An absent, unreadable or invalid section leaves the defaults — a broken
    config must never stop a worker from starting its unit of work.

    """
    path = Path(project_path or Path.cwd()) / "local.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        delivery = raw.get(CONFIG_SECTION) if isinstance(raw, dict) else None
        section = (
            delivery.get(WORKER_PERMIT_CONFIG_KEY)
            if isinstance(delivery, dict)
            else None
        )
        if not isinstance(section, dict):
            return WorkerPermitConfig()
        return WorkerPermitConfig(**section)
    except Exception:
        return WorkerPermitConfig()


@dataclass(frozen=True, slots=True)
class PermitOutcome:
    """Whether one wait for a permit ended in a hold, and how long it took."""

    held: bool
    wait_seconds: float
    unit_id: str = ""


#: The unit of work the *current* execution context holds a permit for, if
#: any — a ContextVar rather than thread-local so it follows the unit of
#: work across whichever pool thread runs it (COM-379).
_current_permit_unit: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "spec_editor_worker_permit_unit", default=None
)


def current_permit_unit_id() -> str | None:
    """The unit-of-work id the current execution context holds a permit
    for, or ``None`` when it holds none."""
    return _current_permit_unit.get()


@implements('COM-379')
class WorkerPermitPool:
    """A pool of worker permits, held per unit of work.

    Backed by a :class:`threading.Semaphore` — the count of free permits,
    not the identity of the holder, is what's shared across threads; *who*
    currently holds one is tracked per unit of work through a ContextVar,
    never through the thread.

    """

    def __init__(self, max_permits: int = 1) -> None:
        self.max_permits = max_permits
        self._semaphore = threading.Semaphore(max_permits)
        self._holders: dict[str, dict[str, str]] = {}
        self._holders_lock = threading.Lock()

    def holders(self) -> list[dict[str, str]]:
        """Current permit holders: role, unit and the ISO time held since."""
        with self._holders_lock:
            return [dict(h) for h in self._holders.values()]

    def grow_to(self, max_permits: int) -> None:
        """Raise the pool size to ``max_permits`` (never shrinks)."""
        while self.max_permits < max_permits:
            self.max_permits += 1
            self._semaphore.release()

    def free_permits(self) -> int:
        """How many permits are free right now — for tests and status."""
        # BoundedSemaphore isn't used because the count of interest is the
        # internal counter, which threading.Semaphore exposes only via a
        # private attribute; this pool owns that counter exclusively.
        return self._semaphore._value  # noqa: SLF001

    @implements('COM-380')
    def acquire_start(
        self,
        *,
        role: str,
        unit_id: str,
        max_wait_seconds: float,
        project_path: str | Path | None = None,
        retries: int = 0,
        waited_before: float = 0.0,
        give_up: bool = True,
    ) -> PermitOutcome:
        """Wait at most ``max_wait_seconds`` for one permit — the acquire
        half of :meth:`acquire`, exposed on its own for callers that must
        acquire and release from two separate ``asyncio.to_thread`` calls
        around an ``await`` (an ``@contextmanager`` generator can't span
        those), such as ``handle_task``/``sweep_once`` loops. Never blocks
        longer than ``max_wait_seconds``, at any state of the permit count.

        A wait is journalled once, when it ends (COM-380): on a received
        permit, or on a failed attempt with ``give_up=True``, with the total
        ``waited_s`` (``waited_before`` + this attempt) and ``retries``. A
        retrying caller passes ``give_up=False`` for the attempts it will
        repeat after a back-off, which write no record. A unit of work whose
        outcome is not ``held`` must NOT start.

        """
        start = time.monotonic()
        held = self._semaphore.acquire(timeout=max_wait_seconds)
        wait_seconds = time.monotonic() - start
        total_wait = waited_before + wait_seconds
        if held or give_up:
            journal_emit(
                WORKER_PERMIT_ACQUIRED_KIND if held else WORKER_PERMIT_TIMEOUT_KIND,
                payload={
                    "role": role,
                    "unit_id": unit_id,
                    "wait_seconds": round(total_wait, 6),
                    "max_wait_seconds": max_wait_seconds,
                    "held": held,
                    "waited_s": round(total_wait, 6),
                    "retries": retries,
                },
                project_path=project_path,
            )
        if held:
            with self._holders_lock:
                self._holders[unit_id] = {
                    "role": role,
                    "unit_id": unit_id,
                    "held_since": now_ts(),
                }
        return PermitOutcome(held=held, wait_seconds=wait_seconds, unit_id=unit_id)

    @implements('COM-380')
    def release_end(self, outcome: PermitOutcome) -> None:
        """Release a permit taken by :meth:`acquire_start`, if it was held.

        """
        if outcome.held:
            with self._holders_lock:
                self._holders.pop(outcome.unit_id, None)
            self._semaphore.release()

    @contextmanager
    @implements('COM-379')
    def acquire(
        self,
        *,
        role: str,
        unit_id: str,
        max_wait_seconds: float,
        project_path: str | Path | None = None,
    ) -> Iterator[PermitOutcome]:
        """Acquire one permit for one unit of work, or give up after
        ``max_wait_seconds`` and let the unit start without one.

        The permit — when held — is released on exit of this context
        manager under any outcome, exception included, and never by any
        other unit of work: the release is tied to this ``with`` block, not
        to the thread it runs on.

        """
        outcome = self.acquire_start(
            role=role,
            unit_id=unit_id,
            max_wait_seconds=max_wait_seconds,
            project_path=project_path,
        )
        token = _current_permit_unit.set(unit_id) if outcome.held else None
        try:
            yield outcome
        finally:
            self.release_end(outcome)
            if outcome.held:
                _current_permit_unit.reset(token)  # type: ignore[arg-type]


#: The pool the running process shares across every worker/engine unit of
#: work — sized once, from :func:`load_worker_permit_config`, on first use.
_default_pool: WorkerPermitPool | None = None
_default_pool_lock = threading.Lock()


_in_process_workers = 0
_configured_size: int | None = None


@implements('COM-1056')
def register_in_process_worker(project_path: str | Path | None = None) -> None:
    """Count one more in-process worker; with no explicit
    ``max_concurrent`` the default pool grows to workers + 1 (COM-1056).

    """
    global _in_process_workers
    with _default_pool_lock:
        _in_process_workers += 1
        if _default_pool is not None and _configured_size is None:
            _default_pool.grow_to(_in_process_workers + 1)


def unregister_in_process_worker() -> None:
    """Forget one in-process worker (the pool keeps its size)."""
    global _in_process_workers
    with _default_pool_lock:
        _in_process_workers = max(0, _in_process_workers - 1)


class PermitPoolUndersizedError(RuntimeError):
    """``delivery.worker_permit.max_concurrent`` is below the worker count."""


_undersized_journalled = False


@implements('COM-1056')
def size_permit_pool(
    config: WorkerPermitConfig,
    in_process_workers: int,
    project_path: str | Path | None = None,
) -> int:
    """Permits a process with ``in_process_workers`` workers starts with:
    the configured ``max_concurrent`` when it is not below the worker
    count, else workers + 1. A smaller ``max_concurrent`` is refused with
    :class:`PermitPoolUndersizedError`, journalled once as
    ``worker/permit-undersized {workers, max_concurrent}``. Used alike by
    the control server and the execution loop.

    """
    global _undersized_journalled
    workers = max(1, in_process_workers)
    if config.max_concurrent is None:
        return workers + 1
    if config.max_concurrent < workers:
        if not _undersized_journalled:
            _undersized_journalled = True
            journal_emit(
                WORKER_PERMIT_UNDERSIZED_KIND,
                payload={
                    "workers": workers,
                    "max_concurrent": config.max_concurrent,
                },
                project_path=project_path,
            )
        raise PermitPoolUndersizedError(
            f"delivery.worker_permit.max_concurrent={config.max_concurrent} "
            f"is below the worker count {workers}"
        )
    return config.max_concurrent


@implements('COM-1437')
def resize_permit_pool(
    pool: WorkerPermitPool,
    cpu_wait_ratio: float,
    *,
    floor: int = 1,
    ceiling: int = 64,
    threshold: float = 0.2,
    project_path: str | Path | None = None,
) -> int:
    """AIMD resize of a running pool on the process's CPU/GIL wait ratio:
    +1 permit while the ratio is under ``threshold``, halved (not below
    ``floor``) on contention. Shrinking only takes free permits, so a held
    permit is never revoked. One ``worker/permit-resized {from, to,
    cpu_wait_ratio}`` is journalled per size change; returns the new size.

    """
    old = pool.max_permits
    if cpu_wait_ratio < threshold:
        pool.grow_to(min(ceiling, old + 1))
    else:
        target = max(floor, old // 2)
        while pool.max_permits > target and pool._semaphore.acquire(blocking=False):  # noqa: SLF001
            pool.max_permits -= 1
    new = pool.max_permits
    if new != old:
        journal_emit(
            WORKER_PERMIT_RESIZED_KIND,
            payload={"from": old, "to": new, "cpu_wait_ratio": cpu_wait_ratio},
            project_path=project_path,
        )
    return new


@implements('COM-1057')
def current_permit_holders() -> list[dict[str, str]]:
    """Holders of the process-wide pool (empty before its first use).

    """
    return _default_pool.holders() if _default_pool is not None else []


def _pool(project_path: str | Path | None = None) -> WorkerPermitPool:
    global _default_pool, _configured_size
    if _default_pool is None:
        with _default_pool_lock:
            if _default_pool is None:
                config = load_worker_permit_config(project_path)
                _configured_size = config.max_concurrent
                _default_pool = WorkerPermitPool(
                    size_permit_pool(config, _in_process_workers, project_path)
                )
    return _default_pool


DETERMINISTIC_ACTIONS = frozenset(
    {
        "plan_needs_deploy",
        "plan_approved",
        "dispatch_ready",
        "task_done",
        "accepted",
        "intake",
        "resume_blocked",
    }
)
PERMIT_WAIT_DEADLINE_SECONDS = 300.0
_det_sem: threading.Semaphore | None = None
_det_sem_lock = threading.Lock()


@implements('COM-1356')
def deterministic_semaphore(
    project_path: str | Path | None = None,
) -> threading.Semaphore:
    """Small process-wide semaphore bounding deterministic actions; size
    from ``delivery.deterministic_max_concurrent`` (default 4). Never
    shared with the LLM permit pool.

    """
    global _det_sem
    with _det_sem_lock:
        if _det_sem is None:
            size = 4
            try:
                path = Path(project_path or Path.cwd()) / "local.yaml"
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                size = max(
                    1,
                    int(
                        (raw.get(CONFIG_SECTION) or {}).get(
                            "deterministic_max_concurrent", 4
                        )
                    ),
                )
            except Exception:
                pass
            _det_sem = threading.Semaphore(size)
        return _det_sem


@implements('COM-999')
class PermitBackoff:
    """Exponential back-off of one worker after permit timeouts (COM-999).

    0.3 s growing to 5 s; :meth:`blocked` is the claim gate (no claims
    while it is ``True``) and a successful permit :meth:`reset` s it. The
    re-queue and back-off are journalled at most once per
    ``journal_interval`` seconds, not per attempt.

    """

    def __init__(
        self,
        role: str,
        *,
        clock=time.monotonic,
        journal_interval: float = BACKOFF_JOURNAL_INTERVAL_SECONDS,
    ) -> None:
        self.role = role
        self._clock = clock
        self._interval = journal_interval
        self._failures = 0
        self._until = 0.0
        self._last_journal: float | None = None
        self._suppressed = 0

    @property
    def failures(self) -> int:
        return self._failures

    def blocked(self) -> bool:
        return self._clock() < self._until

    def remaining(self) -> float:
        return max(0.0, self._until - self._clock())

    def reset(self) -> None:
        self._failures = 0
        self._until = 0.0

    def on_timeout(self, unit_id: str, project_path: str | Path | None = None) -> float:
        """Start the next back-off step; returns its length in seconds."""
        step = BACKOFF_STEPS_SECONDS[
            min(self._failures, len(BACKOFF_STEPS_SECONDS) - 1)
        ]
        self._failures += 1
        now = self._clock()
        self._until = now + step
        if self._last_journal is None or now - self._last_journal >= self._interval:
            journal_emit(
                WORKER_PERMIT_BACKOFF_KIND,
                payload={
                    "role": self.role,
                    "unit_id": unit_id,
                    "requeued": False,
                    "backoff_seconds": step,
                    "attempts": self._failures,
                    "suppressed": self._suppressed,
                },
                project_path=project_path,
            )
            self._last_journal = now
            self._suppressed = 0
        else:
            self._suppressed += 1
        return step


@contextmanager
@implements('COM-379')
def acquire_permit(
    *,
    role: str,
    unit_id: str,
    max_wait_seconds: float,
    project_path: str | Path | None = None,
    pool: WorkerPermitPool | None = None,
) -> Iterator[PermitOutcome]:
    """Acquire a worker permit for one unit of work off the process-wide
    pool (or ``pool``, for tests), wrapping ``handle_task``/``sweep_once``.

    """
    with (pool or _pool(project_path)).acquire(
        role=role,
        unit_id=unit_id,
        max_wait_seconds=max_wait_seconds,
        project_path=project_path,
    ) as outcome:
        yield outcome


@implements('COM-380')
def acquire_permit_start(
    *,
    role: str,
    unit_id: str,
    max_wait_seconds: float,
    project_path: str | Path | None = None,
    pool: WorkerPermitPool | None = None,
    retries: int = 0,
    waited_before: float = 0.0,
    give_up: bool = True,
) -> PermitOutcome:
    """The acquire half of :func:`acquire_permit`, for callers that must
    acquire and release from two separate ``asyncio.to_thread`` calls
    around an awaited unit of work — pair with :func:`release_permit_end`.

    """
    return (pool or _pool(project_path)).acquire_start(
        role=role,
        unit_id=unit_id,
        max_wait_seconds=max_wait_seconds,
        project_path=project_path,
        retries=retries,
        waited_before=waited_before,
        give_up=give_up,
    )


@implements('COM-380')
def release_permit_end(
    outcome: PermitOutcome,
    *,
    project_path: str | Path | None = None,
    pool: WorkerPermitPool | None = None,
) -> None:
    """Release a permit taken by :func:`acquire_permit_start`, if held.

    """
    (pool or _pool(project_path)).release_end(outcome)
