"""Draining a restart instead of cutting the runs in flight.

@implements COM-254 — a restart request puts the worker manager into
*draining*: from that moment no slot claims a new queue item (the
``coding``/``tester``/``devops`` roles above all — see
:data:`DRAINING_ROLES`), the runs already in flight are left to finish, and
the process may only leave once the last of them has ended or has used up
the **maximum run duration of its role** (:meth:`RestartDrainCoordinator.
run_maximum_seconds`). That maximum — 30 minutes for a coder run by default
— is the drain deadline; ``server.restart.drain_timeout_seconds`` (60 s) is
not, and nothing here reads it. A 60-second cap over a run that legitimately
takes five to thirty minutes is precisely what used to kill coder runs on
every deploy (SRC-BUG-079).

@implements COM-255 — two things keep a deploy storm from turning into a
restart storm:

* every request arriving while a drain is under way (or while one is already
  pending) is **coalesced** into the one pending restart —
  :attr:`RestartDrainCoordinator.pending` — so there is one drain and one
  exit, however many callers asked;
* a restart whose process would come back running *the same code* is
  **skipped**: the decision compares the hashes of the files of the imported
  ``src/`` and plugin modules with the hashes captured at process start
  (:func:`module_hashes`), never the UI bundle hash — a rebuilt frontend is
  re-served from disk and changes nothing about this process. A skipped
  restart is journalled with its reason (:data:`SERVER_RESTART_SKIPPED_KIND`)
  and stops no worker.

@implements COM-256 — a run the drain could not wait out (its role's run
maximum ran out) is closed rather than left active forever: ``run/end`` with
``status=cancelled`` and ``reason=server_restart`` goes out first, the task
is handed back to the queue with the **same attempt number** (a server
restart must not spend a task's retry budget), and only then is the slot
released.

@implements COM-593 — a single role has its own state, ``running`` /
``draining`` / ``stopped`` (:meth:`RestartDrainCoordinator.role_state`).
:meth:`~RestartDrainCoordinator.drain_role` is the soft stop (no new claims,
the run in flight finishes, optional timeout after which it is cut) and
:meth:`~RestartDrainCoordinator.stop_role` the immediate one. A run cut this
way goes back to the queue under the same attempt number, like COM-256.

@implements COM-257 — both ends of the drain are on the timeline:
:data:`SERVER_RESTART_REQUESTED_KIND` with the reason and the ids of the runs
busy at that moment, and :data:`SERVER_DRAIN_DONE_KIND` with the outcome —
which runs finished normally and which were cancelled — so a lost run can be
tied to a specific restart without reading process logs.

Pure bookkeeping plus injected effects: the clock, the sleep, the journal
``emit`` and the per-run requeue/slot-release callbacks are all parameters,
so the whole sequence (including a run longer than any test wants to wait
for) is exercised without a real process, a real queue or a real restart.
Who *performs* the restart is not this module's concern:
:class:`src.mcp.restart.RestartController` asks it whether to restart at all,
then hands it the drain before it exits with the RESTART code, and whichever
in-server worker manager runs the slots registers its runs here and reads
:meth:`RestartDrainCoordinator.claims_allowed`.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.config import get_logger

logger = get_logger(__name__)

__all__ = [
    "CANCELLED_STATUS",
    "DEFAULT_RUN_MAXIMUM_SECONDS",
    "DRAINING_ROLES",
    "NO_MODULE_CHANGED",
    "ROLE_DRAINING",
    "ROLE_RUNNING",
    "ROLE_STOPPED",
    "ROLE_STOP_REASON",
    "RUN_END_KIND",
    "RUN_MAXIMUM_EXHAUSTED",
    "SERVER_DRAIN_DONE_KIND",
    "SERVER_RESTART_REASON",
    "SERVER_RESTART_REQUESTED_KIND",
    "SERVER_RESTART_SKIPPED_KIND",
    "ActiveRun",
    "DrainResult",
    "PendingRestart",
    "RestartDrainCoordinator",
    "RestartVerdict",
    "changed_modules",
    "file_hash",
    "get_drain_coordinator",
    "module_hashes",
    "register_drain_coordinator",
    "server_module_files",
    "unregister_drain_coordinator",
]

# ── journal kinds (COM-256, COM-257) ──────────────────────────────────

#: A restart was accepted and the drain started — reason + the ids of the
#: runs in flight at that moment.
SERVER_RESTART_REQUESTED_KIND = "server/restart_requested"
#: The drain ended — which runs finished normally, which were cancelled.
SERVER_DRAIN_DONE_KIND = "server/drain_done"
#: A restart was NOT performed, and why (no loaded server module changed).
SERVER_RESTART_SKIPPED_KIND = "server/restart_skipped"
#: The event closing a run the drain had to cut short.
RUN_END_KIND = "run/end"

#: ``status``/``reason`` of the ``run/end`` of a cut run (COM-256).
CANCELLED_STATUS = "cancelled"
SERVER_RESTART_REASON = "server_restart"
#: Why a cut run was cut — its role's run maximum ran out mid-drain.
RUN_MAXIMUM_EXHAUSTED = "run_maximum_exhausted"
#: Why a run was cut by an operator's role stop / drain timeout (COM-593).
ROLE_STOP_REASON = "role_stop"
#: The state of one role's worker (COM-593).
ROLE_RUNNING = "running"
ROLE_DRAINING = "draining"
ROLE_STOPPED = "stopped"
#: Why a restart was skipped (COM-255).
NO_MODULE_CHANGED = "no_server_module_changed"

#: The roles COM-254 names: their runs are what a drain waits for, and their
#: slots are the ones that must stop claiming. ``claims_allowed`` gates every
#: role (a restart is coming for all of them), these three are the point.
#: ``testing`` is the requirement's spelling of the ``tester`` worker role.
DRAINING_ROLES = frozenset({"coding", "tester", "testing", "devops"})

#: Fallback maximum run duration of a role, in seconds — the default of
#: ``local.yaml: coding: timeout_seconds``, i.e. what a coder run is allowed
#: to take. Callers pass the configured per-role values in; this is only
#: what an unconfigured role gets, and it is a run maximum, never a drain cap.
DEFAULT_RUN_MAXIMUM_SECONDS = 1800.0

#: ``plugins/<plugin>/src/...`` — a plugin's importable code, loaded into the
#: same process as the core's (the same rule a plugin's own restart decision
#: applies when it asks whether a deploy changed any server code).
_PLUGIN_CODE_RE = re.compile(r"(^|/)plugins/[^/]+/src/")


# ======================================================================
# The fingerprint of the server code this process holds in memory
# ======================================================================


def server_module_files(modules: Mapping[str, Any] | None = None) -> dict[str, str]:
    """``{module name: file}`` of the loaded modules whose code this process
    is *running* — the core's own ``src`` package and every plugin module
    under ``plugins/<plugin>/src/``.

    Read off ``sys.modules`` (or ``modules``, for a test), so it is what was
    actually imported, not what exists on disk. Everything else — the
    standard library, site-packages, the UI bundle, the requirements model —
    is left out: it either cannot change under a running server or is
    re-read from disk when it does.
    """
    loaded = sys.modules if modules is None else modules
    out: dict[str, str] = {}
    for name, module in list(loaded.items()):
        path = getattr(module, "__file__", None)
        if not path:
            continue
        is_core = name == "src" or name.startswith("src.")
        if is_core or _PLUGIN_CODE_RE.search(Path(path).as_posix()):
            out[name] = str(path)
    return out


def file_hash(path: str | Path) -> str | None:
    """SHA-256 of ``path``'s bytes, or ``None`` when it cannot be read (a
    module imported from a zip/frozen loader, a file since deleted)."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def module_hashes(modules: Mapping[str, Any] | None = None) -> dict[str, str]:
    """``{module name: sha256 of its file}`` for every loaded server module
    (:func:`server_module_files`) whose file can be read.

    Captured once at process start and compared against a fresh reading when
    a restart is requested: equal fingerprints mean a new process would
    re-import exactly the same code, so the restart buys nothing (COM-255).
    """
    out: dict[str, str] = {}
    for name, path in server_module_files(modules).items():
        digest = file_hash(path)
        if digest is not None:
            out[name] = digest
    return out


def changed_modules(
    baseline: Mapping[str, str], current: Mapping[str, str]
) -> tuple[str, ...]:
    """The modules this process holds in memory whose *file* is no longer the
    one it was loaded from — the edited ones. Sorted, so a journal payload and
    a log line read the same way twice.

    Only the modules both readings know about are compared, because only
    those carry an answer to "would a new process run different code?":

    * a module that is only in ``current`` was imported after the baseline was
      taken — this server imports most of its modules lazily (local imports
      all over ``src/`` and the plugins), so by the time a restart is
      requested ``sys.modules`` is full of modules the baseline never saw,
      none of which means a single byte on disk changed. Counting them made
      every fingerprint differ and the COM-255 skip unreachable — the restart
      storm of SRC-BUG-079;
    * a module that is only in ``baseline`` is no longer loaded (or no longer
      readable), which says nothing about the code either.

    @implements COM-255
    """
    return tuple(
        sorted(
            name
            for name, digest in baseline.items()
            if name in current and current[name] != digest
        )
    )


# ======================================================================
# What a drain is made of
# ======================================================================


@dataclass(frozen=True)
class ActiveRun:
    """One run in flight, as the drain sees it.

    ``attempt`` is carried so a cut run's task can go back to the queue
    under the *same* attempt number (COM-256): a server restart is not the
    task's fault and must not spend its retry budget.

    ``requeue`` and ``release_slot`` are the two effects a cut run needs, in
    that order — the slot is released only after ``run/end`` has been
    published, so the next process never sees the task as claimed by a slot
    that no longer exists.
    """

    run_id: str
    task_id: str
    role: str
    attempt: int = 1
    slot: int | None = None
    started_at: float = 0.0
    requeue: Callable[[ActiveRun], Any] | None = None
    release_slot: Callable[[ActiveRun], Any] | None = None
    #: Process that executes the run; a drain waits only for its own (COM-254).
    owner_pid: int = field(default_factory=os.getpid)
    #: Liveness probe of the executing process; ``False`` drops the run.
    alive: Callable[[ActiveRun], bool] | None = None


@dataclass
class PendingRestart:
    """The one restart everything coalesces into (COM-255).

    ``coalesced_requests`` counts the requests that arrived while this one
    was pending — the number the drain reports, and the evidence that a
    deploy storm produced exactly one exit.
    """

    reason: str
    bundle_hash: str | None = None
    requested_at: float = 0.0
    busy_run_ids: tuple[str, ...] = ()
    changed_modules: tuple[str, ...] = ()
    coalesced_requests: int = 1
    reasons: list[str] = field(default_factory=list)
    #: ``False`` for a pre-swap wait that a real restart request follows
    #: moments later (COM-255.1) — its own ``server/drain_done`` stays off
    #: the timeline so the one that request puts there is not a duplicate.
    announce: bool = True


@dataclass(frozen=True)
class RestartVerdict:
    """What :meth:`RestartDrainCoordinator.request_restart` decided.

    Exactly one of ``accepted`` (this request started the drain),
    ``coalesced`` (it joined the pending one) and ``skipped`` (no loaded
    server module changed, so there is nothing to restart into) is true.
    """

    accepted: bool = False
    coalesced: bool = False
    skipped: bool = False
    reason: str = ""
    skip_reason: str | None = None
    busy_run_ids: tuple[str, ...] = ()
    changed_modules: tuple[str, ...] = ()


@dataclass(frozen=True)
class DrainResult:
    """How the drain ended (COM-257's ``server/drain_done`` payload)."""

    finished_normally: tuple[str, ...] = ()
    cancelled: tuple[str, ...] = ()
    requeued: tuple[dict[str, Any], ...] = ()
    reason: str = ""
    coalesced_requests: int = 0
    duration_seconds: float = 0.0
    dropped: tuple[str, ...] = ()
    coordinator_claims: int = 0

    @property
    def complete(self) -> bool:
        """``True`` when every run reached its own end — nothing had to be
        cut short."""
        return not self.cancelled


EmitFn = Callable[..., Any]


def _journal_emit(project_path: str) -> EmitFn:
    """The default ``emit``: the project's journal, best-effort (the journal
    never takes a restart down with it)."""

    def _emit(
        kind: str,
        payload: dict[str, Any],
        *,
        run_id: str | None = None,
        agent: str | None = None,
    ) -> None:
        try:
            from src.journal.context import emit

            emit(kind, payload, project_path=project_path, run_id=run_id, agent=agent)
        except Exception:
            logger.debug("drain_journal_emit_failed", kind=kind, exc_info=True)

    return _emit


class RestartDrainCoordinator:
    """The draining half of a restart, for one project — see module docstring.

    @implements COM-254
    @implements COM-255
    @implements COM-256
    @implements COM-257
    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        run_maximums: Mapping[str, float] | None = None,
        default_run_maximum: float = DEFAULT_RUN_MAXIMUM_SECONDS,
        baseline_hashes: Mapping[str, str] | None = None,
        emit: EmitFn | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = time.sleep,
        poll_interval: float = 1.0,
    ) -> None:
        self.project_path = str(Path(project_path).resolve())
        self._run_maximums = dict(run_maximums or {})
        self._default_run_maximum = max(float(default_run_maximum), 0.0)
        # The fingerprint "at process start" (COM-255): taken now unless the
        # caller hands one in, since a coordinator is built as the server
        # comes up, before anything can have been edited under it.
        self._baseline_hashes = dict(
            module_hashes() if baseline_hashes is None else baseline_hashes
        )
        self._emit = emit or _journal_emit(self.project_path)
        self._clock = clock
        self._sleep = sleep
        # Even a caller's long polling interval must leave room for shutdown
        # within one minute of the last completion / run maximum (COM-254).
        self._poll_interval = min(max(float(poll_interval), 0.0), 1.0)
        self._lock = threading.Lock()
        self._active: dict[str, ActiveRun] = {}
        self._pending: PendingRestart | None = None
        self._role_states: dict[str, str] = {}
        self._role_deadlines: dict[str, float] = {}
        self._finished: list[str] = []
        self._cancelled: list[str] = []
        self._requeued: list[dict[str, Any]] = []
        self._dropped: list[str] = []
        self._coordinator_claims = 0

    def note_coordinator_claim(self) -> None:
        """Count a delivery-coordinator claim made while draining (COM-257)."""
        with self._lock:
            if self._pending is not None:
                self._coordinator_claims += 1

    # ── introspection ────────────────────────────────────────────────

    @property
    def draining(self) -> bool:
        """``True`` from the moment a restart was accepted — the state in
        which no slot may claim a new queue item."""
        with self._lock:
            return self._pending is not None

    @property
    def pending(self) -> PendingRestart | None:
        """The one pending restart every request coalesced into, or ``None``."""
        with self._lock:
            return self._pending

    def claims_allowed(self, role: str | None = None) -> bool:
        """May a slot of ``role`` claim a new queue item right now?

        ``False`` for every role once a restart is pending (COM-254 names
        ``coding``/``testing``/``devops``, and a restart is coming for the
        rest too): the item is left in the queue for the next process
        instead of being started in a process that is about to leave.
        """
        if role is not None and self.role_state(role) != ROLE_RUNNING:
            return False
        return not self.draining

    # ── one role's state (COM-593) ───────────────────────────────────

    def role_state(self, role: str) -> str:
        """``running`` / ``draining`` / ``stopped`` for ``role``."""
        with self._lock:
            return self._role_states.get(role, ROLE_RUNNING)

    def start_role(self, role: str) -> str:
        """Put ``role`` back to ``running`` from ``draining``/``stopped``."""
        with self._lock:
            self._role_states.pop(role, None)
            self._role_deadlines.pop(role, None)
        return ROLE_RUNNING

    def drain_role(self, role: str, timeout: float | None = None) -> str:
        """Soft stop: ``role`` claims nothing new, its runs finish; with
        ``timeout`` seconds, the runs still going after it are cut and their
        tasks requeued (:meth:`poll_roles`). ``stopped`` once nothing runs.

        @implements COM-593
        """
        with self._lock:
            self._role_states[role] = ROLE_DRAINING
            if timeout is None:
                self._role_deadlines.pop(role, None)
            else:
                self._role_deadlines[role] = self._clock() + max(float(timeout), 0.0)
        return self._settle_role(role)

    def stop_role(self, role: str) -> tuple[str, ...]:
        """Immediate stop: every run of ``role`` is cut, its task goes back to
        the queue under the same attempt, the role is ``stopped``.

        @implements COM-593
        """
        with self._lock:
            self._role_states[role] = ROLE_STOPPED
            self._role_deadlines.pop(role, None)
            runs = [r for r in self._active.values() if r.role == role]
        now = self._clock()
        for run in runs:
            self._cut(run, now, reason=ROLE_STOP_REASON)
        return tuple(run.run_id for run in runs)

    def poll_roles(self) -> None:
        """Apply drain timeouts and settle finished draining roles."""
        now = self._clock()
        with self._lock:
            draining = [
                (role, self._role_deadlines.get(role))
                for role, state in self._role_states.items()
                if state == ROLE_DRAINING
            ]
        for role, deadline in draining:
            if deadline is not None and now >= deadline:
                self.stop_role(role)
            else:
                self._settle_role(role)

    def _settle_role(self, role: str) -> str:
        with self._lock:
            state = self._role_states.get(role, ROLE_RUNNING)
            if state == ROLE_DRAINING and not any(
                r.role == role for r in self._active.values()
            ):
                self._role_states[role] = state = ROLE_STOPPED
                self._role_deadlines.pop(role, None)
        return state

    def run_maximum_seconds(self, role: str) -> float:
        """The maximum duration of one run of ``role``, in seconds — the
        drain deadline of a run of that role (COM-254).

        Configured per role by whoever builds the coordinator
        (``local.yaml: coding: timeout_seconds`` for the coder);
        :data:`DEFAULT_RUN_MAXIMUM_SECONDS` for a role nobody configured.
        Deliberately unrelated to ``server.restart.drain_timeout_seconds``:
        that cap may not cut a run that still fits its own maximum.
        """
        value = self._run_maximums.get(role)
        if value is None:
            return self._default_run_maximum
        return max(float(value), 0.0)

    def active_runs(self) -> tuple[ActiveRun, ...]:
        with self._lock:
            return tuple(self._active.values())

    def busy_run_ids(self) -> tuple[str, ...]:
        self._drop_not_owned()
        with self._lock:
            return tuple(sorted(self._active))

    def drain_deadline(self) -> float | None:
        """When the drain may stop waiting at the latest — the last moment
        any run in flight is still inside its role's run maximum. ``None``
        when nothing is running."""
        self._drop_not_owned()
        with self._lock:
            runs = list(self._active.values())
        if not runs:
            return None
        return max(run.started_at + self.run_maximum_seconds(run.role) for run in runs)

    # ── run bookkeeping ──────────────────────────────────────────────

    def begin_run(
        self,
        run_id: str,
        task_id: str,
        role: str,
        *,
        attempt: int = 1,
        slot: int | None = None,
        requeue: Callable[[ActiveRun], Any] | None = None,
        release_slot: Callable[[ActiveRun], Any] | None = None,
        owner_pid: int | None = None,
        alive: Callable[[ActiveRun], bool] | None = None,
    ) -> ActiveRun:
        """Register a run as in flight, so a drain waits for it.

        Registration is bookkeeping, never a gate: the gate is
        :meth:`claims_allowed`, asked before the item is claimed. A run that
        still slipped past it (a claim that raced the request) is registered
        all the same — a drain that does not know about a run is exactly how
        a run gets killed without a ``run/end``.
        """
        run = ActiveRun(
            run_id=str(run_id),
            task_id=str(task_id),
            role=str(role),
            attempt=int(attempt),
            slot=slot,
            started_at=self._clock(),
            requeue=requeue,
            release_slot=release_slot,
            owner_pid=os.getpid() if owner_pid is None else int(owner_pid),
            alive=alive,
        )
        with self._lock:
            self._active[run.run_id] = run
        return run

    def end_run(self, run_id: str) -> ActiveRun | None:
        """Mark a run as finished normally (its own ``run/end`` was written
        by whoever ran it). Unknown/already-ended ids are ``None`` — the
        drain may have cut the run a moment earlier.

        The id joins the "finished normally" tally, which a starting drain
        resets, so only the runs that ended *during* the drain reach
        ``server/drain_done`` (COM-257)."""
        with self._lock:
            run = self._active.pop(str(run_id), None)
            if run is not None:
                self._finished.append(run.run_id)
        if run is not None:
            self._settle_role(run.role)
        return run

    # ── the restart request (COM-255) ────────────────────────────────

    def request_restart(
        self,
        reason: str,
        *,
        bundle_hash: str | None = None,
        skip_unchanged: bool = True,
        announce: bool = True,
    ) -> RestartVerdict:
        """Decide what one restart request means: start the drain, join the
        pending restart, or skip the restart entirely.

        ``bundle_hash`` is carried for the caller's own bookkeeping and is
        deliberately *not* part of the decision: the UI bundle is re-served
        from disk, so a new bundle is no reason to restart this process and
        an unchanged one is no reason not to (COM-255).

        ``skip_unchanged=False`` is the caller that is not restarting into
        new code of *this* process but is changing the tree the next runs
        will read — a blue-copy promotion or rollback
        (the delivery extension, COM-309/COM-310). The
        unchanged-modules skip must not apply to it: the files it is about
        to swap are identical *right now*, which is precisely why the drain
        has to happen before the swap rather than not at all.

        ``announce=False`` is that same promotion/rollback caller's *own*
        pre-swap wait: it enters draining (so no slot claims while the tree
        is about to change) but must not put its own
        ``server/restart_requested``/``server/drain_done`` pair on the
        timeline (COM-255.1 — "one drain, one exit"), because the real
        restart request that follows once the swap is done
        (:class:`~src.mcp.restart.RestartController`, via
        the delivery extension's release restart) is
        the one COM-257 wants on the timeline. Without this, one promotion
        produced two of each event for a single restart.
        """
        text = str(reason or "unspecified")
        with self._lock:
            pending = self._pending
            if pending is not None:
                # COM-255: one pending restart, one drain, one exit.
                pending.coalesced_requests += 1
                pending.reasons.append(text)
                verdict = RestartVerdict(
                    coalesced=True,
                    reason=pending.reason,
                    busy_run_ids=tuple(sorted(self._active)),
                    changed_modules=pending.changed_modules,
                )
                logger.info(
                    "server_restart_coalesced",
                    project=self.project_path,
                    reason=text,
                    pending_reason=pending.reason,
                    requests=pending.coalesced_requests,
                )
                return verdict

        changed = changed_modules(self._baseline_hashes, module_hashes())
        if not changed and skip_unchanged:
            # COM-255: nothing this process holds in memory changed, so a
            # new process would run the same code — journalled and dropped,
            # without stopping a single worker.
            self._emit(
                SERVER_RESTART_SKIPPED_KIND,
                {
                    "reason": text,
                    "skip_reason": NO_MODULE_CHANGED,
                    "bundle_hash": bundle_hash,
                    "modules_checked": len(self._baseline_hashes),
                },
            )
            logger.info(
                "server_restart_skipped",
                project=self.project_path,
                reason=text,
                skip_reason=NO_MODULE_CHANGED,
                modules_checked=len(self._baseline_hashes),
            )
            return RestartVerdict(
                skipped=True, reason=text, skip_reason=NO_MODULE_CHANGED
            )

        with self._lock:
            if self._pending is not None:  # a racing request won the slot
                self._pending.coalesced_requests += 1
                self._pending.reasons.append(text)
                return RestartVerdict(
                    coalesced=True,
                    reason=self._pending.reason,
                    busy_run_ids=tuple(sorted(self._active)),
                    changed_modules=self._pending.changed_modules,
                )
            busy = tuple(sorted(self._active))
            # COM-257: ``server/drain_done`` reports the outcome of *this*
            # drain, so its tally starts here — not with every run the
            # process happened to finish over its whole life.
            self._finished.clear()
            self._cancelled.clear()
            self._dropped.clear()
            self._coordinator_claims = 0
            self._requeued.clear()
            self._pending = PendingRestart(
                reason=text,
                bundle_hash=bundle_hash,
                requested_at=self._clock(),
                busy_run_ids=busy,
                changed_modules=changed,
                reasons=[text],
                announce=announce,
            )

        # A journal run can belong to the execution loop, or its worker may
        # already have died. Neither is an occupied run of this server.
        self._drop_not_owned()
        with self._lock:
            busy = tuple(sorted(self._active))
            self._pending.busy_run_ids = busy

        # Outside the lock: :meth:`drain_deadline` takes it itself.
        deadline = self.drain_deadline()
        if announce:
            # COM-257: the request goes on the timeline with the runs it
            # found busy, so a run lost later can be tied to this restart.
            self._emit(
                SERVER_RESTART_REQUESTED_KIND,
                {
                    "reason": text,
                    "bundle_hash": bundle_hash,
                    "busy_run_ids": list(busy),
                    "changed_modules": list(changed),
                    "drain_deadline_seconds": (
                        None if deadline is None else round(deadline - self._clock(), 3)
                    ),
                },
            )
        logger.info(
            "server_restart_requested_draining",
            project=self.project_path,
            reason=text,
            busy_run_ids=list(busy),
            changed_modules=len(changed),
            announce=announce,
        )
        return RestartVerdict(
            accepted=True, reason=text, busy_run_ids=busy, changed_modules=changed
        )

    # ── the drain (COM-254, COM-256, COM-257) ────────────────────────

    def drain(self) -> DrainResult:
        """Wait for the runs in flight, then report how the drain ended.

        Returns once every run has either ended on its own (the normal case,
        however long it takes — a coder run of 5-30 minutes included) or has
        used up its role's run maximum, in which case it is cut short the way
        COM-256 requires: ``run/end`` cancelled, task back on the queue with
        the same attempt, slot released last. Publishes
        :data:`SERVER_DRAIN_DONE_KIND` before returning, so the timeline
        carries the outcome even if the process leaves immediately after.

        Blocking, and meant to be called on the thread that is about to exit
        the process (``RestartController._shutdown``); ``sleep``/``clock``
        are injected so a test drives it without waiting.

        Publishes nothing when the pending restart was itself requested with
        ``announce=False`` (a promotion/rollback's pre-swap wait, COM-255.1):
        the real restart request that follows once the swap is done is the
        one whose own ``server/drain_done`` belongs on the timeline.
        """
        started = self._clock()
        while True:
            now = self._clock()
            self._drop_not_owned()
            for run in self._expired(now):
                self._cut(run, now)
            with self._lock:
                remaining = bool(self._active)
            if not remaining:
                break
            self._sleep(self._poll_interval)

        with self._lock:
            pending = self._pending
            result = DrainResult(
                finished_normally=tuple(self._finished),
                cancelled=tuple(self._cancelled),
                requeued=tuple(self._requeued),
                reason=pending.reason if pending is not None else "",
                coalesced_requests=(
                    pending.coalesced_requests if pending is not None else 0
                ),
                duration_seconds=round(
                    self._clock() - (pending.requested_at if pending else started), 3
                ),
                dropped=tuple(self._dropped),
                coordinator_claims=self._coordinator_claims,
            )
        if pending is None or pending.announce:
            self._emit(
                SERVER_DRAIN_DONE_KIND,
                {
                    "reason": result.reason,
                    "finished_normally": list(result.finished_normally),
                    "cancelled": list(result.cancelled),
                    "requeued": [dict(item) for item in result.requeued],
                    "coalesced_requests": result.coalesced_requests,
                    "duration_seconds": result.duration_seconds,
                    "drain_minutes": round(result.duration_seconds / 60, 3),
                    "dropped": list(result.dropped),
                    "runs": {
                        "completed": list(result.finished_normally),
                        "cancelled": list(result.cancelled),
                    },
                    "coordinator_claims": result.coordinator_claims,
                },
            )
        logger.info(
            "server_drain_done",
            project=self.project_path,
            finished_normally=len(result.finished_normally),
            cancelled=len(result.cancelled),
            duration_seconds=result.duration_seconds,
            announce=pending is None or pending.announce,
        )
        return result

    def clear_pending(self) -> PendingRestart | None:
        """Drop the pending restart, so slots claim work again.

        For the drain that is NOT followed by an exit: a blue-copy promotion
        or rollback drains the runs in flight, swaps the revision, and then
        the same process keeps serving (COM-309/COM-310). Leaving the pending
        restart behind would keep :meth:`claims_allowed` answering ``False``
        forever and quietly stop the pipeline. The restart path never calls
        this — it exits instead.
        """
        with self._lock:
            pending, self._pending = self._pending, None
        return pending

    def cancel_remaining(self) -> tuple[str, ...]:
        """Cut every run still in flight — the emergency half of COM-256
        (the process is going down now, not when the runs are done). Each
        one gets the same treatment as a run whose maximum ran out."""
        self._drop_not_owned()
        now = self._clock()
        with self._lock:
            runs = list(self._active.values())
        for run in runs:
            self._cut(run, now)
        return tuple(run.run_id for run in runs)

    def _drop_not_owned(self) -> None:
        """Stop waiting for runs of another process or of an ended one."""
        with self._lock:
            runs = list(self._active.values())
        for run in runs:
            try:
                gone = run.alive is not None and not run.alive(run)
            except Exception:
                gone = True
            if run.owner_pid != os.getpid() or gone:
                with self._lock:
                    if self._active.get(run.run_id) is run:
                        self._active.pop(run.run_id)
                        self._dropped.append(run.run_id)

    def _expired(self, now: float) -> list[ActiveRun]:
        """The runs that have used up their role's maximum run duration."""
        with self._lock:
            runs = list(self._active.values())
        return [
            run
            for run in runs
            if now - run.started_at >= self.run_maximum_seconds(run.role)
        ]

    def _cut(
        self, run: ActiveRun, now: float, *, reason: str = SERVER_RESTART_REASON
    ) -> None:
        """Close one unfinished run: ``run/end`` cancelled first, the task
        back on the queue with the same attempt, the slot released last.

        @implements COM-256
        """
        with self._lock:
            if self._active.pop(run.run_id, None) is None:
                return  # it ended on its own between the check and here
            self._cancelled.append(run.run_id)
            requeued = {
                "task_id": run.task_id,
                "role": run.role,
                "attempt": run.attempt,
            }
            self._requeued.append(requeued)

        self._emit(
            RUN_END_KIND,
            {
                "status": CANCELLED_STATUS,
                "reason": reason,
                "cut_reason": RUN_MAXIMUM_EXHAUSTED,
                "task_id": run.task_id,
                "role": run.role,
                "attempt": run.attempt,
                "slot": run.slot,
                "duration_seconds": round(now - run.started_at, 3),
            },
            run_id=run.run_id,
            agent=run.role,
        )
        logger.warning(
            "run_cancelled_by_restart",
            project=self.project_path,
            run_id=run.run_id,
            task_id=run.task_id,
            role=run.role,
            attempt=run.attempt,
        )
        # The task returns to the queue under the same attempt number — a
        # restart never spends a task's retry budget.
        if run.requeue is not None:
            try:
                run.requeue(run)
            except Exception:
                logger.warning(
                    "run_requeue_after_restart_failed",
                    run_id=run.run_id,
                    task_id=run.task_id,
                    exc_info=True,
                )
        # Only now — after the ``run/end`` above — may the slot be reused.
        if run.release_slot is not None:
            try:
                run.release_slot(run)
            except Exception:
                logger.debug(
                    "run_slot_release_after_restart_failed",
                    run_id=run.run_id,
                    exc_info=True,
                )


# ======================================================================
# Process-global registry (same pattern as src.mcp.restart's controllers:
# resolved path as key, get-or-create under one lock)
# ======================================================================

_COORDINATORS: dict[str, RestartDrainCoordinator] = {}
_COORDINATORS_LOCK = threading.Lock()


def register_drain_coordinator(
    coordinator: RestartDrainCoordinator,
) -> RestartDrainCoordinator:
    """Make ``coordinator`` the one the restart controller and the worker
    manager of its project talk to. A project that already has one keeps it
    — the fingerprint of a coordinator built later is no longer the one from
    process start."""
    with _COORDINATORS_LOCK:
        existing = _COORDINATORS.get(coordinator.project_path)
        if existing is not None:
            return existing
        _COORDINATORS[coordinator.project_path] = coordinator
        return coordinator


def get_drain_coordinator(
    project_path: str | Path, *, create: bool = False
) -> RestartDrainCoordinator | None:
    """This project's coordinator, or ``None`` when it has none.

    ``create=True`` builds (and registers) one with the defaults —
    for a caller that has no configuration to hand in. Never creates one
    implicitly, so a core-only server without workers keeps the plain
    hook-based restart path.
    """
    key = str(Path(project_path).resolve())
    with _COORDINATORS_LOCK:
        coordinator = _COORDINATORS.get(key)
        if coordinator is not None or not create:
            return coordinator
    return register_drain_coordinator(RestartDrainCoordinator(key))


def unregister_drain_coordinator(project_path: str | Path) -> None:
    with _COORDINATORS_LOCK:
        _COORDINATORS.pop(str(Path(project_path).resolve()), None)


def claims_allowed(project_path: str | Path, role: str | None = None) -> bool:
    """May a slot of ``role`` claim a new queue item in ``project_path``?

    The question a worker's queue loop asks before it starts a task it just
    received. ``True`` when the project has no coordinator at all — a server that
    never registered one is never draining.

    @implements COM-254
    """
    coordinator = get_drain_coordinator(project_path)
    if coordinator is None:
        return True
    return coordinator.claims_allowed(role)


def registered_projects() -> tuple[str, ...]:
    """Test/diagnostics hook: the projects with a coordinator right now."""
    with _COORDINATORS_LOCK:
        return tuple(sorted(_COORDINATORS))
