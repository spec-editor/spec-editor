"""Graceful self-restart of the MCP server process.


server-side code uses to ask for a restart (:func:`request_restart` /
:meth:`RestartController.request_restart`), the dedicated exit code that
tells an external supervisor "restart me" (:data:`EXIT_RESTART`), the
drain-then-stop sequence that runs before the process leaves, and the
``server/restarted`` event the next process publishes exactly once before
it accepts any new work. The out-of-process half — the supervisor that
reacts to the exit code — lives in :mod:`src.mcp.supervisor`.

Exit codes are the whole protocol between the two halves:

- ``0`` (:data:`EXIT_OK`) — an ordinary stop; the supervisor must NOT
  start the server again.
- ``87`` (:data:`EXIT_RESTART`) — "restart me"; the supervisor starts the
  server again unconditionally, with the same arguments and environment.
  A new process re-imports every module from disk, which is what makes an
  edit under ``src/`` take effect without a human.
- any other non-zero code — a crash; the supervisor retries with
  exponential backoff and a rate limit.


accepted at all: the release of the control loop itself, carried out as a
switch of the active copy (:data:`CONTROL_LOOP_RELEASE`,
the delivery extension's release restart). An
execution-loop event — a coder edit, a stand build, a stand deploy or
restart, a failed coder/tester/devops run — is refused here rather than
drained and exited on, so a run of the control loop is never interrupted
and never charged an attempt by something the execution loop did.

Restart is a one-way door: the first accepted request wins, every later
one is reported as already-requested rather than starting a second
shutdown. The shutdown itself runs on its own thread (the caller is
typically a request handler or a worker, and must be able to return),
and goes through three steps:

1. **Drain** — wait for the runs in flight. In a server that runs workers
   the wait belongs to the restart-drain coordinator
   (:mod:`data.restart_drain`, COM-254): no slot claims anything new, each
   run is waited out to the maximum run duration of *its role*, and a run
   that still had to be cut gets a ``run/end`` of its own. Without a
   coordinator (a core-only server, no workers) this controller polls its
   registered drain hooks until none reports itself busy or
   ``server.restart.drain_timeout_seconds`` expires (``local.yaml``,
   default 60s); reaching that timeout is logged and does not block the
   exit, because a hook that will never go quiet must not be able to pin
   the process forever.
2. **Stop** — run every registered stop hook (workers, background
   services), so nothing is left behind that ``os._exit`` would skip.
   Unfinished tasks are NOT dropped: they stay unacked on the queue and
   the next process re-reads them from the pending-entries list, so every
   task is still processed exactly once.
3. **Exit** — leave with :data:`EXIT_RESTART` via ``os._exit``, the only
   exit that works from a non-main thread and that no ``except``/
   auto-restart wrapper can swallow.

The reason and bundle hash of the request survive the process in a small
handoff file under ``<project>/.spec-editor/``; the next process consumes
it in :func:`publish_server_started` to build the ``server/restarted``
payload, so the event says *why* the server came back, not just *that* it
did.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from src.config import get_logger
from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.journal.models import JournalEvent

implements_module(
    "COM-128",
    "COM-343",
    note="the in-process half: the single entry point any; and there is exactly one basis on which a restart is",
)


logger = get_logger(__name__)

# ── The exit-code protocol (see module docstring) ──────────────────────

EXIT_OK = 0
EXIT_RESTART = 87

# Set by the supervisor on every child it spawns, so the server can tell
# "I am supervised" from "somebody started me by hand" — and, from the
# second child on, what the previous process exited with.
ENV_SUPERVISED = "SPEC_EDITOR_SUPERVISED"
ENV_PREVIOUS_EXIT_CODE = "SPEC_EDITOR_PREVIOUS_EXIT_CODE"

# Where a requested restart's reason/bundle hash waits for the next
# process (relative to the project root).
HANDOFF_PATH = Path(".spec-editor") / "restart.json"
#: The newest ``server/restarted`` payload, kept for the pipeline indicator.
LAST_RESTART_PATH = Path(".spec-editor") / "last_restart.json"
#: «starting since N s» left by the supervisor's health probe while the server has not bound (COM-921).
STARTING_PATH = Path(".spec-editor") / "starting.json"
#: The pipeline lifecycle state and running warm-up step, for status readers in other processes (COM-2621).
LIFECYCLE_PATH = Path(".spec-editor") / "pipeline_lifecycle.json"

#: ``server.restart.drain_timeout_seconds`` default — a coding run needs
#: real time to reach a safe point, so this is never shorter than a
#: minute unless the operator says so explicitly.
DEFAULT_DRAIN_TIMEOUT_SECONDS = 60.0
STOP_HOOK_TIMEOUT_SECONDS = 50.0

#: Reason recorded when a process started without a pending restart
#: request (a plain first start, not a restart).
COLD_START = "cold_start"

#: COM-343: the one basis a control-loop process restarts on — the release
#: of the control loop itself, carried out as a switch of the active copy
#: (the delivery extension's release restart). The
#: revision the release moves to rides in the reason after a colon, so the
#: ``server/restarted`` event of the next process names it.
CONTROL_LOOP_RELEASE = "control_loop_release"

#: COM-1155: the reason the Ops tick's resource guard asks for a controlled
#: restart with when the server's RSS or answer time stays over its limit.
RESOURCE_GUARD = "resource_guard"

#: COM-1405: how long a resource-guard drain waits for in-server analyses.
RESOURCE_GUARD_DRAIN_TIMEOUT_SECONDS = 20 * 60.0

#: The human-readable basis COM-343 asks every control-loop restart to be
#: journalled with.
CONTROL_LOOP_RELEASE_BASIS = "control loop release"

#: COM-1485: the reason of the operator's ``restart_engine`` command — not a
#: release, so its process exits with :data:`EXIT_RESTART`.
OPERATOR_RESTART = "operator"

#: A restart request refused because its basis was not the control loop's
#: own release (COM-343).
RESTART_REFUSED_KIND = "server/restart_refused"

#: A restart request refused because the process has no supervisor to
#: bring it back after :data:`EXIT_RESTART` (COM-171).
RESTART_WITHOUT_SUPERVISOR = "restart_without_supervisor"


@implements("COM-343")
def control_loop_release_reason(revision: str | None = None) -> str:
    """The restart reason of a control-loop release, naming ``revision``."""
    return f"{CONTROL_LOOP_RELEASE}:{revision}" if revision else CONTROL_LOOP_RELEASE


@implements("COM-1434")
def _running_revision() -> str:
    """The revision this process runs from: the marker of the build override
    directory, else the marker next to this module's own code, else ``""``.


    """
    here = Path(__file__).resolve()
    roots = (
        [Path(os.environ["SPEC_EDITOR_BLUE_ROOT"])]
        if os.environ.get("SPEC_EDITOR_BLUE_ROOT")
        else []
    )
    for root in (*roots, *here.parents):
        try:
            payload = json.loads((root / ".blue-revision.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("revision"):
            return str(payload["revision"])
    return ""


#: The environment a supervised blue needs, declared once (COM-1435).
BLUE_ENVIRONMENT = (
    "SPEC_EDITOR_BLUE_ROOT",
    "PYTHONPATH",
    "SPEC_EDITOR_PLUGINS_PATH",
    "SPEC_EDITOR_PROJECT_KEY",
)


@implements("COM-1435")
def check_supervisor_environment(environ: Any = None) -> list[str]:
    """Log one warning per missing :data:`BLUE_ENVIRONMENT` variable and
    return the missing names; never stops the start.


    """
    env = os.environ if environ is None else environ
    missing = [name for name in BLUE_ENVIRONMENT if not env.get(name)]
    for name in missing:
        logger.warning("supervisor_environment_missing", variable=name)
    return missing


@implements("COM-171")
def is_supervised() -> bool:
    """``True`` iff this process was started by
    :func:`src.mcp.supervisor.run_supervisor` — the only case in which
    exiting with :data:`EXIT_RESTART` gets the process restarted.

    Defined here (rather than imported from :mod:`src.mcp.supervisor`,
    which imports this module) purely to avoid a circular import; it reads
    the exact same marker that module's own ``is_supervised`` does.


    """
    return os.environ.get(ENV_SUPERVISED) == "1"


@implements("COM-343", "COM-1155")
def is_control_loop_release(reason: str | None) -> bool:
    """``True`` iff ``reason`` is the control loop's own release or the
    resource guard's (COM-1155) — the only bases on which its processes
    restart.

    Everything else is an execution-loop event (a coder edit, a stand build,
    a stand deploy or restart, a failed coder/tester/devops run) and never
    schedules a restart of the control loop.


    """
    text = str(reason or "")
    return text in (CONTROL_LOOP_RELEASE, RESOURCE_GUARD) or text.startswith(
        f"{CONTROL_LOOP_RELEASE}:"
    )


@dataclass(frozen=True)
class RestartConfig:
    """``local.yaml: server: restart:`` — everything both halves of the
    restart protocol are tuned by. Read with the never-raise contract the
    rest of this codebase's config loaders use: a missing file, a missing
    key, a parse error or an unusable value all mean "default"."""

    drain_timeout_seconds: float = DEFAULT_DRAIN_TIMEOUT_SECONDS
    # Crash (non-zero, non-RESTART) backoff, applied by the supervisor.
    backoff_initial_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    backoff_max_seconds: float = 60.0
    # Rate limit: more than ``max_crashes`` crashes inside
    # ``crash_window_seconds`` means a crash loop — the supervisor gives
    # up instead of restarting forever.
    max_crashes: int = 5
    crash_window_seconds: float = 300.0
    # Health probing by the supervisor (COM-921). ``probe_url`` empty means
    # the heartbeat journal event is the probe; the window never goes below
    # the once-a-minute heartbeat cadence (COM-715).
    probe_interval_seconds: float = 60.0
    probe_max_failures: int = 3
    probe_url: str = ""


def _positive(value: Any, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else fallback


def load_restart_config(project_path: str | Path | None) -> RestartConfig:
    """``<project_path>/local.yaml``'s ``server: restart:`` block, or the
    defaults for anything missing/unusable. Never raises."""
    defaults = RestartConfig()
    if project_path is None:
        return defaults
    local_yaml = Path(project_path) / "local.yaml"
    raw: dict[str, Any] = {}
    try:
        if local_yaml.is_file():
            from src.config.layered_settings import read_project_settings

            data = read_project_settings(local_yaml.parent)
            server = data.get("server") if isinstance(data, dict) else None
            block = server.get("restart") if isinstance(server, dict) else None
            if isinstance(block, dict):
                raw = block
    except Exception:
        logger.debug("restart_config_unreadable", path=str(local_yaml), exc_info=True)
        return defaults

    max_crashes = raw.get("max_crashes", defaults.max_crashes)
    try:
        max_crashes = int(max_crashes)
    except (TypeError, ValueError):
        max_crashes = defaults.max_crashes
    probe_max_failures = raw.get("probe_max_failures", defaults.probe_max_failures)
    try:
        probe_max_failures = int(probe_max_failures)
    except (TypeError, ValueError):
        probe_max_failures = defaults.probe_max_failures
    return RestartConfig(
        drain_timeout_seconds=_positive(
            raw.get("drain_timeout_seconds"), defaults.drain_timeout_seconds
        ),
        backoff_initial_seconds=_positive(
            raw.get("backoff_initial_seconds"), defaults.backoff_initial_seconds
        ),
        backoff_multiplier=_positive(
            raw.get("backoff_multiplier"), defaults.backoff_multiplier
        ),
        backoff_max_seconds=_positive(
            raw.get("backoff_max_seconds"), defaults.backoff_max_seconds
        ),
        max_crashes=max_crashes if max_crashes > 0 else defaults.max_crashes,
        crash_window_seconds=_positive(
            raw.get("crash_window_seconds"), defaults.crash_window_seconds
        ),
        probe_interval_seconds=_positive(
            raw.get("probe_interval_seconds"), defaults.probe_interval_seconds
        ),
        probe_max_failures=probe_max_failures
        if probe_max_failures > 0
        else defaults.probe_max_failures,
        probe_url=str(raw.get("probe_url") or defaults.probe_url),
    )


@dataclass(frozen=True)
class RestartRequest:
    """One accepted restart request — what the next process reports as the
    reason it came back."""

    reason: str
    bundle_hash: str | None = None
    built_at: str | None = None
    requested_at: str = ""
    pid: int = 0
    probe: str | None = None
    failures: int | None = None

    def as_payload(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "bundle_hash": self.bundle_hash,
            "built_at": self.built_at,
            "requested_at": self.requested_at,
            "pid": self.pid,
        }


def _now_iso() -> str:
    from datetime import UTC, datetime

    dt = datetime.now(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


@dataclass
class _Hook:
    name: str
    fn: Callable[[], Any]


class RestartController:
    """The one place a restart is asked for, for one project.

    Construction is cheap and side-effect free; :meth:`request_restart` is
    what arms the shutdown. ``exit_fn``/``sleep``/``clock`` are injectable
    so the whole sequence can be exercised in a test without taking the
    interpreter down with it.
    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        config: RestartConfig | None = None,
        exit_fn: Callable[[int], Any] = os._exit,
        sleep: Callable[[float], Any] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_interval: float = 0.2,
    ) -> None:
        self.project_path = str(Path(project_path).resolve())
        self.config = config or load_restart_config(self.project_path)
        self._exit_fn = exit_fn
        self._sleep = sleep
        self._clock = clock
        self._poll_interval = poll_interval
        self._lock = threading.Lock()
        self._request: RestartRequest | None = None
        self._drain_hooks: list[_Hook] = []
        self._stop_hooks: list[_Hook] = []
        self._thread: threading.Thread | None = None

    # ── hook registration ────────────────────────────────────────────

    def register_drain(self, name: str, is_busy: Callable[[], bool]) -> None:
        """Register a "is a run still in flight?" predicate, replacing any
        hook previously registered under ``name`` (so a service restarted
        inside one process never stacks up duplicates)."""
        with self._lock:
            self._drain_hooks = [h for h in self._drain_hooks if h.name != name]
            self._drain_hooks.append(_Hook(name, is_busy))

    def register_stop(self, name: str, stop: Callable[[], Any]) -> None:
        """Register a "stop your background work" callback — run after the
        drain, right before the process exits. Same replace-by-name rule as
        :meth:`register_drain`."""
        with self._lock:
            self._stop_hooks = [h for h in self._stop_hooks if h.name != name]
            self._stop_hooks.append(_Hook(name, stop))

    # ── the single entry point ───────────────────────────────────────

    @property
    def requested(self) -> RestartRequest | None:
        """The accepted request, or ``None`` while none has been made."""
        with self._lock:
            return self._request

    @implements("COM-343")
    def request_restart(
        self,
        reason: str,
        bundle_hash: str | None = None,
        *,
        built_at: str | None = None,
        background: bool = True,
    ) -> dict[str, Any]:
        """Ask this process to restart — the single entry point COM-128
        requires, instead of an external ``kill``.

        Records the request (so the next process can say why it came back),
        then drains, stops and exits with :data:`EXIT_RESTART`. Returns
        immediately with ``{"accepted": True, "exit_code": 87, ...}``; the
        shutdown runs on its own thread unless ``background=False`` (tests,
        and any caller that has nothing left to return to).

        A second request while one is already in flight changes nothing and
        returns ``{"accepted": False, "already_requested": True, ...}``.

        Only the control loop's own release is a basis for a restart
        (COM-343): a ``reason`` that is not
        :func:`control_loop_release_reason` — a coder edit, a stand build, a
        stand deploy or restart, a failed execution-loop role — is refused
        outright with ``{"accepted": False, "refused": True, "refusal_reason":
        "restart_without_control_loop_release"}``. Nothing drains, no worker
        is stopped and no run loses an attempt; the refusal is journalled
        under :data:`RESTART_REFUSED_KIND` so the owner sees which event asked
        for a restart it did not get.

        When the project has a restart-drain coordinator
        (:mod:`data.restart_drain`, registered by the in-server worker
        manager), it puts the drain into ``draining`` first, so no slot claims
        anything new, and a request arriving while a drain is under way is
        coalesced into the pending one rather than starting a second
        shutdown. COM-255's "no loaded module changed, skip it" check is not
        asked here: what a release changes is the tree behind the active copy,
        not this process's imports, so the swap is never a no-op restart.


        """
        if not is_control_loop_release(reason):
            return self._refuse(reason, bundle_hash)

        if not is_supervised():
            return self._refuse_unsupervised(reason, bundle_hash)

        skipped = self._skip_same_revision(reason, bundle_hash)
        if skipped is not None:
            return skipped

        return self._arm(reason, bundle_hash, built_at, background)

    @implements("COM-1485")
    def request_operator_restart(self, *, background: bool = True) -> dict[str, Any]:
        """The operator's supported engine restart: drain the in-server
        workers, then exit with :data:`EXIT_RESTART` so the supervisor
        starts a new process.

        A path besides :meth:`request_restart`, whose refusal of every reason
        but the control loop's release (COM-343) stays; the unsupervised
        refusal (COM-171) applies here too.


        """
        if not is_supervised():
            return self._refuse_unsupervised(OPERATOR_RESTART, None)
        return self._arm(OPERATOR_RESTART, None, None, background)

    def _arm(
        self,
        reason: str,
        bundle_hash: str | None,
        built_at: str | None,
        background: bool,
    ) -> dict[str, Any]:
        """Record an accepted request, enter draining and run the shutdown."""
        coordinator = self._drain_coordinator()
        if coordinator is not None:
            verdict = coordinator.request_restart(
                reason, bundle_hash=bundle_hash, skip_unchanged=False
            )
            if verdict.coalesced:
                with self._lock:
                    pending = self._request
                return {
                    "accepted": False,
                    "already_requested": True,
                    "exit_code": EXIT_RESTART,
                    **(
                        pending.as_payload()
                        if pending is not None
                        else {"reason": verdict.reason, "bundle_hash": bundle_hash}
                    ),
                }

        with self._lock:
            if self._request is not None:
                return {
                    "accepted": False,
                    "already_requested": True,
                    "exit_code": EXIT_RESTART,
                    **self._request.as_payload(),
                }
            request = RestartRequest(
                reason=str(reason or "unspecified"),
                bundle_hash=str(bundle_hash) if bundle_hash else None,
                built_at=str(built_at) if built_at else None,
                requested_at=_now_iso(),
                pid=os.getpid(),
            )
            self._request = request

        self._write_handoff(request)
        lifecycle = get_pipeline_lifecycle(self.project_path)
        if lifecycle.state in (PIPELINE_STARTING, PIPELINE_RUNNING):
            lifecycle.transition_pipeline_state(PIPELINE_DRAINING)
        logger.info(
            "server_restart_requested",
            project=self.project_path,
            reason=request.reason,
            bundle_hash=request.bundle_hash,
            drain_timeout_seconds=self.config.drain_timeout_seconds,
        )

        if background:
            thread = threading.Thread(
                target=self._shutdown,
                name=f"restart-{Path(self.project_path).name}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        else:
            self._shutdown()

        return {"accepted": True, "exit_code": EXIT_RESTART, **request.as_payload()}

    @implements("COM-1434")
    def _skip_same_revision(
        self, reason: str, bundle_hash: str | None
    ) -> dict[str, Any] | None:
        """Refuse a release restart onto the revision already running:
        journals ``server/restart-skipped``, drains nothing, exits never.


        """
        text = str(reason or "")
        prefix = f"{CONTROL_LOOP_RELEASE}:"
        if not text.startswith(prefix):
            return None
        target = text[len(prefix) :]
        running = _running_revision()
        if not target or target != running:
            return None
        payload = {"reason": "same_revision", "revision": target}
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                "server/restart-skipped",
                "warn",
                "server/restart-skipped",
                payload,
                project_path=self.project_path,
                element_id="COM-1434",
                delivery=True,
                operation="server/restart-skipped",
                outcome="refused",
            )
        except Exception:
            logger.debug("server_restart_skipped_journal_failed", exc_info=True)
        logger.info(
            "server_restart_skipped", project=self.project_path, revision=target
        )
        return {"accepted": False, "skipped": True, **payload}

    @implements("COM-171")
    def _refuse_unsupervised(
        self, reason: str, bundle_hash: str | None
    ) -> dict[str, Any]:
        """Answer a restart request made while nothing external will bring
        the process back: exiting with :data:`EXIT_RESTART` here would just
        leave the project down until a human notices.

        Nothing drains and no hook runs; the process keeps serving. The
        refusal is journalled under :data:`RESTART_REFUSED_KIND` so a
        deploy can tell its restart never happened.


        """
        text = str(reason or "unspecified")
        payload = {
            "reason": text,
            "bundle_hash": str(bundle_hash) if bundle_hash else None,
            "refusal_reason": RESTART_WITHOUT_SUPERVISOR,
            "detail": (
                f"{ENV_SUPERVISED} is not set: exiting with {EXIT_RESTART} would "
                "leave the process down with nothing to bring it back"
            ),
        }
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                RESTART_REFUSED_KIND,
                "info",
                RESTART_REFUSED_KIND,
                payload,
                project_path=self.project_path,
                element_id="COM-171",
                delivery=True,
                operation=RESTART_REFUSED_KIND,
                outcome="ok",
            )
        except Exception:
            logger.debug(
                "server_restart_refused_unsupervised_journal_failed", exc_info=True
            )
        logger.info(
            "server_restart_refused_unsupervised",
            project=self.project_path,
            reason=text,
        )
        return {"accepted": False, "refused": True, "unsupervised": True, **payload}

    @implements("COM-343")
    def _refuse(self, reason: str, bundle_hash: str | None) -> dict[str, Any]:
        """Answer a restart request whose basis is not the control loop's own
        release — journalled, logged, and with nothing else done.


        """
        from src.extensions.registry import get_extension

        # The failure vocabulary is the delivery plugin's; these are the
        # same values when it is not installed.
        vocabulary = get_extension("delivery").restart_refusal_fields() or {
            "refusal_reason": "restart_without_control_loop_release",
            "reason_description": "",
            "failure_class": "infrastructure",
        }
        refusal_reason = vocabulary["refusal_reason"]
        text = str(reason or "unspecified")
        detail = (
            f"{text!r} is an execution-loop event; the control loop restarts "
            f"only on its own release ({CONTROL_LOOP_RELEASE})"
        )
        payload = {
            "reason": text,
            "bundle_hash": str(bundle_hash) if bundle_hash else None,
            "refusal_reason": refusal_reason,
            "reason_description": vocabulary["reason_description"],
            "failure_class": vocabulary["failure_class"],
            "detail": detail,
        }
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                RESTART_REFUSED_KIND,
                "info",
                RESTART_REFUSED_KIND,
                payload,
                project_path=self.project_path,
                element_id="COM-343",
                delivery=True,
                operation=RESTART_REFUSED_KIND,
                outcome="ok",
            )
        except Exception:
            logger.debug("server_restart_refused_journal_failed", exc_info=True)
        logger.info(
            "server_restart_refused",
            project=self.project_path,
            reason=text,
            refusal_reason=refusal_reason,
        )
        return {"accepted": False, "refused": True, **payload}

    # ── the shutdown sequence ────────────────────────────────────────

    def drain(self, timeout: float | None = None) -> bool:
        """Wait until no drain hook reports itself busy, or ``timeout``
        seconds pass. ``True`` iff everything drained in time.

        A hook that raises is treated as not busy: a broken liveness probe
        must not be able to hold the process for the whole timeout.
        """
        deadline = self._clock() + (
            self.config.drain_timeout_seconds if timeout is None else timeout
        )
        while True:
            busy = self._busy_hooks()
            if not busy:
                return True
            if self._clock() >= deadline:
                logger.warning(
                    "server_restart_drain_timeout",
                    project=self.project_path,
                    busy=busy,
                )
                return False
            self._sleep(self._poll_interval)

    @implements("COM-1405")
    def drain_for_resource_guard(self, timeout: float | None = None) -> dict[str, Any]:
        """Drain for a resource-guard restart: wait, bounded, for the
        in-server analyses (busy drain hooks) and never cancel one.

        Journals ``server/drain_done`` with ``waited_for`` (every hook that
        was busy at some point) and an empty ``cancelled``. A hook still busy
        at the deadline is reported under ``still_running`` and left alone.


        """
        limit = RESOURCE_GUARD_DRAIN_TIMEOUT_SECONDS if timeout is None else timeout
        started = self._clock()
        deadline = started + limit
        waited: list[str] = []
        busy = self._busy_hooks()
        while busy:
            waited.extend(name for name in busy if name not in waited)
            if self._clock() >= deadline:
                break
            self._sleep(self._poll_interval)
            busy = self._busy_hooks()
        payload = {
            "reason": RESOURCE_GUARD,
            "waited_for": waited,
            "cancelled": [],
            "still_running": busy,
            "duration_seconds": round(self._clock() - started, 3),
        }
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                "server/drain_done",
                "info",
                "server/drain_done",
                payload,
                project_path=self.project_path,
                element_id="COM-1405",
                delivery=True,
                operation="server/drain_done",
                outcome="ok",
            )
        except Exception:
            logger.debug("server_resource_guard_drain_journal_failed", exc_info=True)
        return payload

    def _busy_hooks(self) -> list[str]:
        with self._lock:
            hooks = list(self._drain_hooks)
        busy = []
        for hook in hooks:
            try:
                if hook.fn():
                    busy.append(hook.name)
            except Exception:
                logger.debug(
                    "server_restart_drain_hook_failed", hook=hook.name, exc_info=True
                )
        return busy

    def _run_stop_hooks(self) -> None:
        with self._lock:
            hooks = list(self._stop_hooks)
        for hook in hooks:
            try:
                hook.fn()
            except Exception:
                logger.warning(
                    "server_restart_stop_hook_failed", hook=hook.name, exc_info=True
                )

    def _drain_coordinator(self) -> Any:
        """This project's restart-drain coordinator, or ``None``.

        Present only in a server that runs workers (the in-server worker
        manager registers it as it starts). Without one this controller keeps
        its own hook-and-timeout drain below — a core-only server has no run
        to wait for in the first place.
        """
        try:
            from src.extensions.symbols import plugin_symbol

            get_drain_coordinator = plugin_symbol(
                "pipeline_data.restart_drain", "get_drain_coordinator"
            )
            return get_drain_coordinator(self.project_path)
        except Exception:
            logger.debug("drain_coordinator_unavailable", exc_info=True)
            return None

    def _shutdown(self) -> None:
        coordinator = self._drain_coordinator()
        request = self.requested
        if request is not None and request.reason == RESOURCE_GUARD:
            self.drain_for_resource_guard()
            drained = not self._busy_hooks()
        elif coordinator is not None:
            # COM-254: the deadline of the wait is the run maximum of the
            # role that is running, not ``drain_timeout_seconds`` — a coder
            # run of 5-30 minutes is waited out, and a run that had to be
            # cut is closed with ``run/end`` cancelled by the coordinator.
            drained = coordinator.drain().complete
        else:
            drained = self.drain()
        # A stuck worker shutdown must not extend drain past COM-254's
        # one-minute exit bound. Polling takes at most a second; leave
        # headroom for the journal and flushing after the stop hooks.
        stopping = threading.Thread(
            target=self._run_stop_hooks, name="restart-stop-hooks", daemon=True
        )
        stopping.start()
        stopping.join(timeout=STOP_HOOK_TIMEOUT_SECONDS)
        logger.info(
            "server_restart_exiting",
            project=self.project_path,
            drained=drained,
            exit_code=EXIT_RESTART,
        )
        # COM-2617: a finished stop enters stopped.
        lifecycle = get_pipeline_lifecycle(self.project_path)
        if lifecycle.state == PIPELINE_DRAINING:
            lifecycle.transition_pipeline_state(PIPELINE_STOPPED)
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(Exception):
                stream.flush()
        self._exit_fn(EXIT_RESTART)

    # ── handoff file ─────────────────────────────────────────────────

    def _handoff_file(self) -> Path:
        return Path(self.project_path) / HANDOFF_PATH

    def _write_handoff(self, request: RestartRequest) -> None:
        path = self._handoff_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(request.as_payload(), ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            logger.warning(
                "server_restart_handoff_write_failed", path=str(path), exc_info=True
            )


# ======================================================================
# Process-global registry (same pattern as the other per-project
# singletons in this codebase: resolved path as key, get-or-create under
# one lock).
# ======================================================================

_CONTROLLERS: dict[str, RestartController] = {}
_CONTROLLERS_LOCK = threading.Lock()


def get_restart_controller(project_path: str | Path) -> RestartController:
    """The (lazily created) :class:`RestartController` for ``project_path``."""
    key = str(Path(project_path).resolve())
    with _CONTROLLERS_LOCK:
        controller = _CONTROLLERS.get(key)
        if controller is None:
            controller = RestartController(key)
            _CONTROLLERS[key] = controller
        return controller


def set_restart_controller(controller: RestartController) -> None:
    """Test hook: register an already-constructed controller."""
    with _CONTROLLERS_LOCK:
        _CONTROLLERS[controller.project_path] = controller


def unregister_restart_controller(project_path: str | Path) -> None:
    with _CONTROLLERS_LOCK:
        _CONTROLLERS.pop(str(Path(project_path).resolve()), None)


@implements("COM-128")
def request_restart(
    project_path: str | Path,
    reason: str,
    bundle_hash: str | None = None,
    *,
    built_at: str | None = None,
) -> dict[str, Any]:
    """Module-level shortcut for
    ``get_restart_controller(project_path).request_restart(...)`` — the
    single entry point for callers that hold a project path and nothing
    else.


    """
    return get_restart_controller(project_path).request_restart(
        reason, bundle_hash, built_at=built_at
    )


# ======================================================================
# Startup announcement
# ======================================================================

_ANNOUNCED: set[str] = set()
_ANNOUNCED_LOCK = threading.Lock()

SERVER_RESTARTED_KIND = "server/restarted"
SERVER_RESTARTED_CHANNEL = "server:restarted"


def read_handoff(
    project_path: str | Path, *, consume: bool = True
) -> RestartRequest | None:
    """The restart request the previous process left behind, or ``None``.

    Consuming it (the default) deletes the file, so the *next* start after
    an ordinary one is not mislabelled as a restart. Never raises.
    """
    path = Path(project_path) / HANDOFF_PATH
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.debug("server_restart_handoff_unreadable", path=str(path), exc_info=True)
        data = None
    if consume:
        with contextlib.suppress(Exception):
            path.unlink(missing_ok=True)
    if not isinstance(data, dict):
        return None
    return RestartRequest(
        reason=str(data.get("reason") or COLD_START),
        bundle_hash=data.get("bundle_hash") or None,
        built_at=data.get("built_at") or None,
        requested_at=str(data.get("requested_at") or ""),
        pid=int(data.get("pid") or 0),
        probe=data.get("probe") or None,
        failures=data.get("failures")
        if isinstance(data.get("failures"), int)
        else None,
    )


def _previous_exit_code() -> int | None:
    raw = os.environ.get(ENV_PREVIOUS_EXIT_CODE, "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@implements("COM-128")
def publish_server_started(
    project_path: str | Path,
    *,
    previous_exit_code: int | None = None,
    started_at: str | None = None,
) -> dict[str, Any] | None:
    """Publish ``server/restarted`` for this process — exactly once, before
    any new task is accepted.

    The payload is ``{reason, bundle_hash, built_at, pid, started_at,
    previous_exit_code}``: ``reason``/``bundle_hash``/``built_at`` come
    from the handoff the previous process left (``bundle_hash``/
    ``built_at`` are ``None`` when it did not know them, and ``reason`` is
    :data:`COLD_START` when there was no handoff at all);
    ``previous_exit_code`` is what the supervisor reported the last process
    exited with, or ``None`` on a first start.

    Goes onto both the journal (kind :data:`SERVER_RESTARTED_KIND`, the
    durable log every projection and the SSE bridge read) and the event bus
    (channel :data:`SERVER_RESTARTED_CHANNEL`, for anything listening live).
    A second call in the same process for the same project is a no-op and
    returns ``None``; bus failures are swallowed — a server must still come
    up when the bus is down.


    """
    key = str(Path(project_path).resolve())
    with _ANNOUNCED_LOCK:
        if key in _ANNOUNCED:
            return None
        _ANNOUNCED.add(key)

    request = read_handoff(key)
    payload = {
        "reason": request.reason if request is not None else COLD_START,
        "bundle_hash": request.bundle_hash if request is not None else None,
        "built_at": request.built_at if request is not None else None,
        "pid": os.getpid(),
        "started_at": started_at or _now_iso(),
        "previous_exit_code": (
            previous_exit_code
            if previous_exit_code is not None
            else _previous_exit_code()
        ),
    }
    if request is not None and is_control_loop_release(request.reason):
        # COM-933: the pid the post-promotion restart replaced.
        payload["previous_pid"] = request.pid
    if request is not None and request.probe:
        payload["probe"] = request.probe
        payload["failures"] = request.failures

    with contextlib.suppress(Exception):
        # Durable copy the light pipeline_status read serves (WID-091, COM-921).
        (Path(key) / LAST_RESTART_PATH).write_text(
            json.dumps(payload), encoding="utf-8"
        )

    try:
        from src.tracing import emit_op_event

        emit_op_event(
            SERVER_RESTARTED_KIND,
            "info",
            SERVER_RESTARTED_KIND,
            payload,
            project_path=key,
            element_id="COM-128",
            delivery=True,
            operation=SERVER_RESTARTED_KIND,
            outcome="ok",
        )
    except Exception:
        logger.debug("server_restarted_journal_failed", exc_info=True)

    try:
        from src.agents.events import get_event_bus

        get_event_bus(key).publish(SERVER_RESTARTED_CHANNEL, dict(payload))
    except Exception:
        logger.debug("server_restarted_bus_publish_failed", exc_info=True)

    logger.info("server_restarted", project=key, **payload)
    return payload


def reset_announced_for_tests() -> None:
    """Forget which projects this process has already announced."""
    with _ANNOUNCED_LOCK:
        _ANNOUNCED.clear()


# ── Pipeline lifecycle (COM-2617, COM-2618, COM-2620) ────────────────────

PIPELINE_STOPPED = "stopped"
PIPELINE_STARTING = "starting"
PIPELINE_RUNNING = "running"
PIPELINE_DRAINING = "draining"
PIPELINE_STATES = (
    PIPELINE_STOPPED,
    PIPELINE_STARTING,
    PIPELINE_RUNNING,
    PIPELINE_DRAINING,
)
_PIPELINE_TRANSITIONS: dict[str, frozenset[str]] = {
    PIPELINE_STOPPED: frozenset({PIPELINE_STARTING}),
    PIPELINE_STARTING: frozenset(
        {PIPELINE_RUNNING, PIPELINE_DRAINING, PIPELINE_STOPPED}
    ),
    PIPELINE_RUNNING: frozenset({PIPELINE_DRAINING}),
    PIPELINE_DRAINING: frozenset({PIPELINE_STOPPED}),
}
PIPELINE_STATE_CHANGED_KIND = "pipeline/state-changed"
WARMUP_STEP_DONE_KIND = "pipeline/warmup-step-done"
WARMUP_SUPERSEDED_KIND = "pipeline/warmup-superseded"
INCIDENT_KIND = "delivery/incident"

#: COM-2618: the warm-up steps, in the order they run.
WARMUP_RESTORE_PROJECTIONS = "restore_projections"
WARMUP_CATCH_UP_JOURNAL = "catch_up_journal_tail"
WARMUP_BUILD_INDEXES = "build_indexes"
WARMUP_FIRST_SWEEP = "first_engine_sweep"
WARMUP_STEPS = (
    WARMUP_RESTORE_PROJECTIONS,
    WARMUP_CATCH_UP_JOURNAL,
    WARMUP_BUILD_INDEXES,
    WARMUP_FIRST_SWEEP,
)

#: COM-2620: the starting bound is this many times the build's measured
#: start-up, never below the floor.
STARTING_BOUND_FACTOR = 3.0
STARTING_BOUND_FLOOR_SECONDS = 60.0
#: COM-2620: how often the starting phase checks itself against the bound.
STARTING_OVERRUN_CHECK_SECONDS = 5.0


@implements("COM-2620")
def starting_overrun_bound(measured_startup_seconds: float | None) -> float:
    """The longest a starting phase may last for a build whose measured
    start-up is ``measured_startup_seconds`` (the floor when unmeasured)."""
    if not measured_startup_seconds or measured_startup_seconds <= 0:
        return STARTING_BOUND_FLOOR_SECONDS
    return max(
        STARTING_BOUND_FLOOR_SECONDS,
        STARTING_BOUND_FACTOR * float(measured_startup_seconds),
    )


@implements("COM-2617")
class PipelineLifecycle:
    """The pipeline's one lifecycle state for a project: stopped, starting,
    running or draining. Every transition is journaled; running is entered
    only by :meth:`run_warmup_steps` once every warm-up step reported done.

    ``starting.json`` (:data:`STARTING_PATH`, COM-921) still covers the time
    before the port is bound; this state covers the whole process life.

    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        emit: Callable[[str, dict[str, Any], str], None] | None = None,
    ) -> None:
        self.project_path = str(project_path)
        self._clock = clock
        self._emit_fn = emit
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._state = PIPELINE_STOPPED
        self._starting_since: float | None = None
        self._current_step: str | None = None
        self._step_started_at: float | None = None
        self._warmup_done = False
        self._overrun_reported = False
        self._warmup_failed = False

    @property
    def state(self) -> str:
        return self._state

    @property
    def current_step(self) -> str | None:
        return self._current_step

    def _emit(self, kind: str, payload: dict[str, Any], element_id: str) -> None:
        if self._emit_fn is not None:
            self._emit_fn(kind, payload, element_id)
            return
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                kind,
                "warn" if kind == INCIDENT_KIND else "info",
                kind,
                payload,
                project_path=self.project_path,
                element_id=element_id,
                delivery=True,
                operation=kind,
                outcome="ok",
            )
        except Exception:
            logger.debug("pipeline_lifecycle_journal_failed", kind=kind, exc_info=True)

    def _write_status(self) -> None:
        """Persist the state and running step to :data:`LIFECYCLE_PATH` so
        the CLI, MCP and UI status readers see them (COM-2621)."""
        record = {
            "state": self._state,
            "step": self._current_step,
            "step_started_at": self._step_started_at,
            "updated_at": time.time(),
        }
        try:
            path = Path(self.project_path) / LIFECYCLE_PATH
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            logger.debug("pipeline_lifecycle_status_write_failed", exc_info=True)

    @implements(
        "COM-2617",
        "COM-2602.measure_live_data_candidate",
        note="the starting duration the release check reads.",
        silent=True,
    )
    def transition_pipeline_state(self, new_state: str) -> dict[str, Any]:
        """Move to ``new_state`` and journal ``pipeline/state-changed
        {previous_state, state, at}``, with ``starting_s`` (seconds spent
        starting) on entering running. Raises ``ValueError`` on an unknown
        state, a transition the lifecycle does not allow, or running before
        every warm-up step reported done."""
        if new_state not in PIPELINE_STATES:
            raise ValueError(f"unknown pipeline state: {new_state!r}")
        with self._lock:
            previous = self._state
            if new_state not in _PIPELINE_TRANSITIONS[previous]:
                raise ValueError(f"pipeline cannot go from {previous} to {new_state}")
            if new_state == PIPELINE_RUNNING and not self._warmup_done:
                raise ValueError("pipeline enters running only after warm-up")
            starting_s = (
                round(self._clock() - self._starting_since, 3)
                if new_state == PIPELINE_RUNNING and self._starting_since is not None
                else None
            )
            self._state = new_state
            if new_state == PIPELINE_STARTING:
                self._starting_since = self._clock()
                self._warmup_done = False
                self._warmup_failed = False
                self._overrun_reported = False
                self._current_step = None
                self._step_started_at = None
            else:
                self._starting_since = None
            self._write_status()
            self._changed.notify_all()
        payload: dict[str, Any] = {
            "previous_state": previous,
            "state": new_state,
            "at": _now_iso(),
        }
        if starting_s is not None:
            payload["starting_s"] = starting_s
        self._emit(PIPELINE_STATE_CHANGED_KIND, payload, "COM-2617")
        logger.info("pipeline_state_changed", project=self.project_path, **payload)
        return payload

    @implements("COM-2618")
    def run_warmup_steps(
        self, steps: dict[str, Callable[[], Any]]
    ) -> list[dict[str, Any]]:
        """Run the warm-up ``steps`` (one callable per name in
        :data:`WARMUP_STEPS`) one after another in that order while
        starting, each journaled as ``pipeline/warmup-step-done {step,
        duration_s}`` when it returns; then enter running. A step that
        raises is journaled as a ``delivery/incident`` naming the step and
        the exception, stops the warm-up and is re-raised; the state stays
        starting."""
        if self._state != PIPELINE_STARTING:
            raise ValueError(f"warm-up runs only while starting, not {self._state}")
        missing = [name for name in WARMUP_STEPS if name not in steps]
        if missing:
            raise ValueError(f"warm-up steps missing: {missing}")
        done: list[dict[str, Any]] = []
        for name in WARMUP_STEPS:
            step = steps[name]
            self._current_step = name
            self._step_started_at = time.time()
            self._write_status()
            began = self._clock()
            try:
                step()
            except Exception as exc:
                self._emit(
                    INCIDENT_KIND,
                    {
                        "source": "COM-2618",
                        "summary": (
                            f"warm-up step {name} raised {type(exc).__name__}: {exc}"
                        ),
                        "step": name,
                        "exception": f"{type(exc).__name__}: {exc}",
                    },
                    "COM-2618",
                )
                with self._lock:
                    self._warmup_failed = True
                    self._changed.notify_all()
                raise
            payload = {"step": name, "duration_s": round(self._clock() - began, 3)}
            self._emit(WARMUP_STEP_DONE_KIND, payload, "COM-2618")
            done.append(payload)
        self._current_step = None
        self._step_started_at = None
        with self._lock:
            if self._state != PIPELINE_STARTING:
                superseded = True
            else:
                superseded = False
                self._warmup_done = True
        if not superseded:
            try:
                self.transition_pipeline_state(PIPELINE_RUNNING)
            except ValueError:
                if self._state == PIPELINE_STARTING:
                    raise
                superseded = True
        if superseded:
            # The pipeline left starting (a drain or stop) while the steps ran:
            # the newer state stays, the finished steps are journaled as superseded.
            self._emit(
                WARMUP_SUPERSEDED_KIND,
                {"state": self._state, "steps": [d["step"] for d in done]},
                "COM-2618",
            )
        return done

    @implements("COM-309.promote_revision", silent=True)
    def wait_until_start_settled(self, timeout: float | None = None) -> bool:
        """Block while the state is starting and no warm-up step has failed;
        ``True`` once the start settled (running, left starting, or the
        warm-up failed), ``False`` when ``timeout`` ran out first.

        """
        with self._changed:
            return self._changed.wait_for(
                lambda: self._state != PIPELINE_STARTING or self._warmup_failed,
                timeout,
            )

    @implements("COM-2619")
    def hold_until_running(self, timeout: float | None = None) -> bool:
        """Block the caller — an agent about to claim, the execution loop's
        dispatch, a maintenance thread — while the state is starting; return
        ``True`` once it is not (running, or a stop/drain ended the start),
        ``False`` when ``timeout`` ran out first. Nothing already claimed is
        touched: the hold only delays what has not started yet."""
        with self._changed:
            return self._changed.wait_for(
                lambda: self._state != PIPELINE_STARTING, timeout
            )

    @implements("COM-2620")
    def raise_starting_overrun_incident(
        self, measured_startup_seconds: float | None
    ) -> dict[str, Any] | None:
        """Raise one ``delivery/incident`` naming the running warm-up step
        when the starting phase has outlasted the bound derived from the
        build's measured start-up; ``None`` within the bound or once raised."""
        with self._lock:
            if self._state != PIPELINE_STARTING or self._starting_since is None:
                return None
            if self._overrun_reported:
                return None
            elapsed = self._clock() - self._starting_since
            bound = starting_overrun_bound(measured_startup_seconds)
            if elapsed <= bound:
                return None
            self._overrun_reported = True
            step = self._current_step
        payload = {
            "source": "COM-2620",
            "summary": (
                f"pipeline starting for {int(elapsed)} s, over the {int(bound)} s "
                f"bound; running step: {step or 'none'}"
            ),
            "step": step,
            "elapsed_s": round(elapsed, 3),
            "bound_s": round(bound, 3),
        }
        self._emit(INCIDENT_KIND, payload, "COM-2620")
        return payload


_LIFECYCLES: dict[str, PipelineLifecycle] = {}
_LIFECYCLES_LOCK = threading.Lock()


def get_pipeline_lifecycle(project_path: str | Path) -> PipelineLifecycle:
    """The process-wide lifecycle for ``project_path``, created stopped."""
    key = str(Path(project_path).resolve())
    with _LIFECYCLES_LOCK:
        lifecycle = _LIFECYCLES.get(key)
        if lifecycle is None:
            lifecycle = PipelineLifecycle(key)
            _LIFECYCLES[key] = lifecycle
        return lifecycle


@implements("COM-2617")
def start_pipeline_lifecycle(project_path: str | Path) -> PipelineLifecycle:
    """A server start: a fresh lifecycle for ``project_path`` replaces the
    process-wide one and enters starting (stopped -> starting, journaled)."""
    key = str(Path(project_path).resolve())
    lifecycle = PipelineLifecycle(key)
    with _LIFECYCLES_LOCK:
        _LIFECYCLES[key] = lifecycle
    lifecycle.transition_pipeline_state(PIPELINE_STARTING)
    return lifecycle


@implements("COM-2620")
def measured_startup_seconds(project_path: str | Path) -> float | None:
    """The build's measured start-up: ``starting_s`` of the latest journaled
    ``pipeline/state-changed`` into running; ``None`` when none is journaled."""
    try:
        from src.journal import store

        events = store.load_events(
            project_path, kinds={PIPELINE_STATE_CHANGED_KIND}, tail=50
        )
    except Exception:
        return None
    for event in reversed(cast("list[JournalEvent]", events)):
        payload = event.payload or {}
        starting_s = payload.get("starting_s")
        if payload.get("state") == PIPELINE_RUNNING and isinstance(
            starting_s, int | float
        ):
            return float(starting_s)
    return None


@implements("COM-2620")
def watch_starting_overrun(
    lifecycle: PipelineLifecycle,
    measured_startup_s: float | None,
    *,
    interval: float | None = None,
) -> threading.Thread:
    """A daemon thread calling :meth:`PipelineLifecycle.raise_starting_overrun_incident`
    every ``interval`` seconds while ``lifecycle`` is starting; it ends once
    the state is not starting (SRC-BUG-1752)."""
    every = STARTING_OVERRUN_CHECK_SECONDS if interval is None else interval

    def watch() -> None:
        while lifecycle.state == PIPELINE_STARTING:
            try:
                lifecycle.raise_starting_overrun_incident(measured_startup_s)
            except Exception:
                logger.debug("starting_overrun_check_failed", exc_info=True)
            if lifecycle.hold_until_running(timeout=every):
                return

    thread = threading.Thread(target=watch, name="starting-overrun", daemon=True)
    thread.start()
    return thread


@implements("COM-2619")
def hold_until_running(
    project_path: str | Path, target: Callable[..., Any]
) -> Callable[..., Any]:
    """``target`` wrapped to wait first until this process's pipeline for
    ``project_path`` is no longer starting — a maintenance thread body
    started at server start runs only once the pipeline is running."""

    def held(*args: Any, **kwargs: Any) -> Any:
        get_pipeline_lifecycle(project_path).hold_until_running()
        return target(*args, **kwargs)

    return held


_RECOVERY_PENDING: set[str] = set()
_RECOVERY_CV = threading.Condition()
#: Longest a background walker waits for the engine's start-up recovery.
STARTUP_RECOVERY_HOLD_SECONDS = 120.0


#: Longest one start-up recovery step runs before it is journaled as over budget.
STARTUP_STEP_BUDGET_SECONDS = 60.0


def _model_walk_wait(project_path: str | Path) -> str:
    """What a start-up step may be waiting on: the model walk lock and its holder."""
    try:
        from src.storage.filesystem import shared_storage

        storage = shared_storage(str(project_path), refresh=False)
        if getattr(storage, "_walking", False):
            holder = getattr(storage, "_walk_holder", None) or "unknown thread"
            return f"model walk lock held by {holder}"
    except Exception:
        logger.debug("startup_step_wait_probe_failed", exc_info=True)
    return "no model walk lock holder"


@contextlib.contextmanager
@implements("COM-2694")
def startup_step_budget(
    project_path: str | Path,
    step: str,
    budget_s: float | None = None,
    waiting_on: Callable[[], str] | None = None,
):
    """Journal ``engine/startup-step-over-budget`` once, with the step name and
    what it waited on, when the wrapped start-up recovery step runs longer
    than ``budget_s`` (default :data:`STARTUP_STEP_BUDGET_SECONDS`)."""
    bound = STARTUP_STEP_BUDGET_SECONDS if budget_s is None else budget_s
    probe = waiting_on or (lambda: _model_walk_wait(project_path))
    started = time.monotonic()

    def over_budget() -> None:
        try:
            from src.tracing import emit_op_event

            waited = probe()
            emit_op_event(
                "engine/startup-step-over-budget",
                "warn",
                f"start-up step {step} over budget",
                {
                    "step": step,
                    "waiting_on": waited,
                    "budget_s": bound,
                    "elapsed_s": round(time.monotonic() - started, 3),
                },
                project_path=str(project_path),
                element_id="COM-2694",
                delivery=True,
                operation="engine/startup-step-over-budget",
            )
        except Exception:
            logger.debug("startup_step_over_budget_journal_failed", exc_info=True)

    timer = threading.Timer(bound, over_budget)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


@implements("COM-2695.order_startup_recovery_first")
def begin_startup_recovery(project_path: str | Path) -> None:
    """The engine thread starts its start-up recovery: background walkers of
    the model (continuous validation, the status refresher) wait for it."""
    with _RECOVERY_CV:
        _RECOVERY_PENDING.add(str(Path(project_path).resolve()))


@implements("COM-2695.order_startup_recovery_first")
def finish_startup_recovery(project_path: str | Path) -> None:
    """The start-up recovery ended (done or failed): release the walkers."""
    with _RECOVERY_CV:
        _RECOVERY_PENDING.discard(str(Path(project_path).resolve()))
        _RECOVERY_CV.notify_all()


@implements("COM-2695.order_startup_recovery_first")
def hold_until_startup_recovery(
    project_path: str | Path, timeout: float | None = None
) -> bool:
    """Block while the engine's start-up recovery for ``project_path`` runs;
    True once it is not running, False when ``timeout`` (default
    :data:`STARTUP_RECOVERY_HOLD_SECONDS`) ran out first."""
    key = str(Path(project_path).resolve())
    bound = STARTUP_RECOVERY_HOLD_SECONDS if timeout is None else timeout
    with _RECOVERY_CV:
        return _RECOVERY_CV.wait_for(lambda: key not in _RECOVERY_PENDING, bound)


@implements("COM-2621")
def report_pipeline_lifecycle(
    project_path: str | Path, *, now: float | None = None
) -> dict[str, Any]:
    """The lifecycle state and the running warm-up step with its elapsed
    seconds, as the server last wrote them to :data:`LIFECYCLE_PATH`:
    ``{state, step, step_started_at, step_elapsed_s}``; stopped with no step
    when no server has written it. ``step_started_at`` is the stable epoch
    the elapsed seconds count from, for readers that drop the ticking value. Read by the CLI status command, the MCP pipeline status
    and the UI pipeline indicator."""
    try:
        raw = json.loads(
            (Path(project_path) / LIFECYCLE_PATH).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, dict) or raw.get("state") not in PIPELINE_STATES:
        return {
            "state": PIPELINE_STOPPED,
            "step": None,
            "step_started_at": None,
            "step_elapsed_s": None,
        }
    step = raw.get("step") if isinstance(raw.get("step"), str) else None
    began = raw.get("step_started_at")
    elapsed: int | None = None
    if not (step and isinstance(began, (int, float))):
        began = None
    else:
        elapsed = max(0, int((time.time() if now is None else now) - began))
    return {
        "state": raw["state"],
        "step": step,
        "step_started_at": began,
        "step_elapsed_s": elapsed,
    }


@implements("COM-2691", "COM-2691.pause_dispatch_while_starting")
def dispatch_paused_while_starting(project_path: str | Path) -> bool:
    """True while the pipeline state of ``project_path`` is starting: the
    execution loop dispatches no new agent run then and resumes dispatching
    once the state is running, so agents' tool calls do not compete with
    the warm-up (COM-2618)."""
    return report_pipeline_lifecycle(project_path)["state"] == PIPELINE_STARTING


def format_pipeline_lifecycle(report: dict[str, Any]) -> str:
    """One status line: ``Pipeline: starting — restore_projections (12 s)``."""
    line = f"Pipeline: {report['state']}"
    if report.get("step"):
        line += f" — {report['step']}"
        if report.get("step_elapsed_s") is not None:
            line += f" ({report['step_elapsed_s']} s)"
    return line
