"""Installation dispatcher core: supervises the engine and execution loop of the home project.


loop from the current build, restarts a dead one, adopts running ones and records
a death as ``project/engine-died`` and every restart as ``project/restarted``, per
registered project (one :class:`Dispatcher` each, so one project's restart never touches another).

when :attr:`ProcessOps.alive` reports nothing running.

Quiet-point restart (:func:`restart_engine_at_quiet_point`), promotion
(:func:`apply_promotion`) and installation policies (:func:`run_installation_policies`)
live here too. Everything touching the OS goes through :class:`ProcessOps`, so the
logic runs without a real engine.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from src.tracing import implements, implements_module

implements_module(
    "COM-1273",
    "COM-342",
    "COM-3109",
    note="func:`supervise_project_processes` starts a missing engine or; never a second engine of the same project: a start is made only",
)


RESTART_WITHIN_SECONDS = 30.0
PROMOTION_COALESCE_MINUTES = 10.0
ENGINE_DIED = "project/engine-died"
LOOP_DIED = "project/loop-died"
RESTARTED = "project/restarted"
STARTED = "project/started"
STOPPED = "project/stopped"
DIED_KINDS = {"engine": ENGINE_DIED, "loop": LOOP_DIED}
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MAX_SECONDS = 300.0
POLICY_FIRED = "policy/fired"
RELEASE_COALESCED = "dispatcher/release-coalesced"
RELEASE_DEFERRED = "dispatcher/release-deferred"
LOOP_DRAINED = "delivery/control-loop-drained"
CLAIM_HANDOVER = "delivery/promotion-claim-handover"
STAND_DEPLOYED = "project/stand-deployed"
WINDOW_STOP_PCT = 97.0


@dataclass
class ProcessOps:
    """The OS-facing side: ``alive(kind)`` -> pid|None, ``start(kind)`` -> pid, ``stop(kind)``."""

    alive: Callable[[str], int | None]
    start: Callable[[str], int]
    stop: Callable[[str], None] = lambda kind: None


def journal_emit(home_project: str | Path) -> Callable[[str, dict[str, Any]], None]:
    """``emit`` that writes to the installation journal — the dispatcher is its only writer."""
    from src.dispatcher_journal import InstallationJournal

    return InstallationJournal(home_project).append


@dataclass
class Dispatcher:
    ops: ProcessOps
    emit: Callable[[str, dict[str, Any]], None]
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Any] = time.sleep
    adopted: dict[str, int] = field(default_factory=dict)
    project: str = ""
    failures: dict[str, int] = field(default_factory=dict)
    retry_at: dict[str, float] = field(default_factory=dict)
    dispatch_paused: bool = False


@implements("COM-2058.resolve_engine_url")
def resolve_engine_url(project_path: str | Path, record: dict[str, Any]) -> str:
    """The engine address of a project's loop agents: the engine port its record
    holds, else the project's recorded MCP port — never a literal port, so a loop
    agent never reaches another project's server.


    """
    from src.mcp.control_contour import control_port

    return f"http://127.0.0.1:{record.get('port') or control_port(project_path)}"


@implements("COM-2250")
def project_env(
    key: str,
    engine_url: str,
    project_path: str | Path,
    base: dict[str, str] | None = None,
) -> dict[str, str]:
    """Explicit environment of one project's processes: only its own key, address and paths.

    ``SPEC_EDITOR_HOME`` is passed on unchanged from the starting command, so a child never
    falls back to ``~/.spec-editor``.
    """
    from src.config.project_registry import registry_home

    root = registry_home()
    env = {
        k: v
        for k, v in (base or {}).items()
        if k
        in (
            "PATH",
            "HOME",
            "LANG",
            "PYTHONPATH",
            "SPEC_EDITOR_HOME",
            "SPEC_EDITOR_LOOP_STATE_DIR",
        )
    }
    env.update(
        SPEC_EDITOR_PROJECT=str(project_path),
        SPEC_EDITOR_PROJECT_KEY=key,
        SPEC_EDITOR_ENGINE_URL=engine_url,
        SPEC_EDITOR_BUILDS=str(root / "builds" / key),
        SPEC_EDITOR_STATE_DIR=str(root / "state" / key),
    )
    return env


def _supervise_kind(d: Dispatcher, kind: str, *, reason: str = "missing") -> bool:
    """Supervise one process ``kind``: adopt if alive, restart with back-off if dead."""
    pid = d.ops.alive(kind)
    if pid is not None:
        d.adopted[kind] = pid
        d.failures.pop(kind, None)
        d.retry_at.pop(kind, None)
        return False
    why = reason
    if kind in d.adopted:
        why = "died"
        d.emit(DIED_KINDS[kind], {"key": d.project, "pid": d.adopted.pop(kind)})
    now = d.clock()
    if now < d.retry_at.get(kind, 0.0):
        return False
    failures = d.failures.get(kind, 0)
    d.retry_at[kind] = (
        now + min(BACKOFF_BASE_SECONDS * 2**failures, BACKOFF_MAX_SECONDS)
        if failures
        else now
    )
    d.failures[kind] = failures + 1
    pid = d.ops.start(kind)
    d.adopted[kind] = pid
    d.emit(RESTARTED, {"key": d.project, "kind": kind, "reason": why, "pid": pid})
    return True


@implements("COM-3109", "COM-3109.supervise_engine_process")
def supervise_engine_process(d: Dispatcher, *, reason: str = "missing") -> bool:
    """Supervise a project's separate engine process independently of the MCP request server.

    Adopts a running engine process, records ``project/engine-died`` if a previously
    tracked engine exited, and restarts it with back-off (``project/restarted``)
    without touching the MCP server or execution loop. Returns ``True`` when started.
    """
    return _supervise_kind(d, "engine", reason=reason)


@implements("COM-1273", "COM-3109")
def supervise_project_processes(d: Dispatcher, *, reason: str = "missing") -> list[str]:
    """One supervision pass: adopt what runs, start what does not. Returns restarted kinds.

    Called at least every ``RESTART_WITHIN_SECONDS`` / 2 by the dispatcher loop, so a dead
    process is started again within 30 s.
    """
    started: list[str] = []
    if supervise_engine_process(d, reason=reason):
        started.append("engine")
    if _supervise_kind(d, "loop", reason=reason):
        started.append("loop")
    return started


def supervise_registered_projects(
    dispatchers: dict[str, Dispatcher],
) -> dict[str, list[str]]:
    """One pass over every registered project's own dispatcher; a failure stays with its project."""
    return {key: supervise_project_processes(d) for key, d in dispatchers.items()}


@implements("COM-1390")
def project_lifecycle_command(
    action: str,
    dispatchers: dict[str, Dispatcher],
    records: dict[str, dict[str, Any]],
    home_project: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """``project start|stop|status`` over exactly the given projects (one, or all of the registry).

    Only the named projects' own :class:`Dispatcher` is touched, so no other project's
    process is signalled. Start/stop are journalled as ``project/started`` / ``project/stopped``
    with the project key; status returns engine pid/port/revision, loop pid/slots,
    last journal seq and health per project.
    """
    if action not in ("start", "stop", "status"):
        raise ValueError(f"unknown project action: {action}")
    result: dict[str, dict[str, Any]] = {}
    last_seq: dict[str, int] = {}
    if action == "status" and home_project is not None:
        from src.dispatcher_journal import read_events

        for e in read_events(home_project):
            key = e["payload"].get("key")
            if key:
                last_seq[key] = e["seq"]
    for key, d in dispatchers.items():
        rec = records.get(key, {})
        if action == "start":
            result[key] = {"started": supervise_project_processes(d, reason="operator")}
            d.emit(STARTED, {"key": key})
        elif action == "stop":
            for kind in ("loop", "engine"):
                if d.ops.alive(kind) is not None:
                    d.ops.stop(kind)
                d.adopted.pop(kind, None)
            d.emit(STOPPED, {"key": key})
            result[key] = {"stopped": True}
        else:
            engine, loop = d.ops.alive("engine"), d.ops.alive("loop")
            result[key] = {
                "engine_pid": engine,
                "engine_port": rec.get("port"),
                "revision": rec.get("revision"),
                "loop_pid": loop,
                "slots": rec.get("slots"),
                "last_seq": last_seq.get(key),
                "health": "ok" if engine is not None and loop is not None else "down",
            }
    return result


@implements("COM-1390")
def installation_ops_report(
    home_project: str | Path,
    records: dict[str, dict[str, Any]],
    ops_for: Callable[[str, dict[str, Any]], ProcessOps],
) -> dict[str, dict[str, Any]]:
    """Ops report of the home project: the ``project status`` figures of every registry project.

    ``records`` is the whole installation registry, so the report lists every project,
    not only the home one.
    """
    dispatchers = {
        k: Dispatcher(ops_for(k, r), lambda t, p: None, project=k)
        for k, r in records.items()
    }
    return project_lifecycle_command("status", dispatchers, records, home_project)


@implements("COM-1273", note="(restart_engine_at_quiet_point)")
def restart_engine_at_quiet_point(
    d: Dispatcher,
    *,
    reason: str,
    is_quiet: Callable[[], bool],
    drain_deadline_seconds: float = 60.0,
) -> bool:
    """Drain until a quiet point or the deadline, then restart the engine with run/end records.

    Honours a restart request and a resource_guard request alike. ``True`` when restarted.

    """
    t0 = d.clock()
    d.emit("run/start", {"kind": "engine-restart", "reason": reason})
    while not is_quiet() and d.clock() - t0 < drain_deadline_seconds:
        d.sleep(1.0)
    forced = not is_quiet()
    d.ops.stop("engine")
    pid = d.ops.start("engine")
    d.adopted["engine"] = pid
    d.emit(
        RESTARTED,
        {
            "key": d.project,
            "kind": "engine",
            "reason": reason,
            "pid": pid,
            "forced": forced,
        },
    )
    d.emit("run/end", {"kind": "engine-restart", "reason": reason, "forced": forced})
    return True


@dataclass
class PromotionState:
    pending_since: float | None = None
    coalesced: int = 0


@dataclass(frozen=True)
class PromotionDrainResult:
    """Outcome of :func:`handover_or_drain_for_promotion`."""

    mode: str
    runs_finished: int
    handed_over: tuple[str, ...]
    cut: tuple[str, ...]
    waited_s: float


@implements(
    "COM-1275",
    "COM-1584",
    "COM-1273",
    "COM-2947",
    "REQ-218",
    "COM-2512.decide_runtime_origin",
    note="(prunes pinned revisions after a successful promotion); (apply_promotion); (``export_frontend`` re-exports the served frontend within the promotion); with ``project_path`` the project's",
    silent=True,
)
def apply_promotion(
    d: Dispatcher,
    state: PromotionState,
    *,
    released: bool,
    loop_idle: bool,
    live_runs: Callable[[], list[str]] | None = None,
    hard_stop: Callable[[list[str]], None] | None = None,
    drain_file: Path | None = None,
    coding_timeout_seconds: float = 3600.0,
    run_bound: Callable[[str], float] | None = None,
    handover_claims: Callable[[list[str]], list[str]] | None = None,
    prefer_handover: bool = False,
    home_dir: str | Path | None = None,
    keep_revisions: int = 3,
    revisions_in_use: Callable[[], set[str]] | None = None,
    export_frontend: Callable[[], None] | None = None,
    project_path: str | Path | None = None,
    registry_dir: Path | None = None,
    release_to_stands: Callable[[], None] | None = None,
    restart_server: Callable[[], None] | None = None,
) -> bool:
    """Drain the loop, then re-exec it once; releases arriving meanwhile make one restart.

    recorded runtime origin is read; an ``installed-code`` project only has its build
    deployed to its stands (``release_to_stands``), journalled ``project/stand-deployed``,
    and neither the control server nor the loop is restarted from the build. An
    ``own-build`` project restarts the server (``restart_server``) and the loop.

    With ``live_runs`` the loop is drained first through ``drain.json``: it claims no new
    task and the live coder/tester runs finish, each bounded by ``run_bound(run_id)``
    seconds (the coding timeout without it). A run still
    live at its bound is hard-stopped and journalled ``run/end {status: cancelled, reason:
    restart}``. Without it the loop re-execs only when idle, so no live run is cancelled.





    """
    if home_dir is not None and released:
        from src.agents.migrate_config import migrate_agents_config
        from src.agents.registry import AgentRegistry

        migrate_agents_config(
            home_dir
        )  # COM-1737: a v1 agents.yaml is converted or retired first
        AgentRegistry.load(
            home_dir
        )  # an unloadable agents.yaml is reported once and re-raised
    now = d.clock()
    if released:
        if state.pending_since is None:
            state.pending_since = now
        else:
            state.coalesced += 1
    if state.pending_since is None:
        return False
    if project_path is not None and _installed_code_origin(
        d, project_path, registry_dir
    ):
        if release_to_stands is not None:
            release_to_stands()
        d.emit(
            STAND_DEPLOYED,
            {"key": d.project, "reason": "promotion", "coalesced": state.coalesced + 1},
        )
        state.pending_since, state.coalesced = None, 0
        return True
    if live_runs is None:
        if not loop_idle:
            return False
    else:
        handover_or_drain_for_promotion(
            d,
            live_runs,
            hard_stop=hard_stop,
            drain_file=drain_file,
            run_bound=run_bound,
            coding_timeout_seconds=coding_timeout_seconds,
            handover_claims=handover_claims,
            prefer_handover=prefer_handover,
        )
    if export_frontend is not None:
        export_frontend()
    if restart_server is not None:
        restart_server()
    d.ops.stop("loop")
    d.adopted["loop"] = d.ops.start("loop")
    d.emit(
        RESTARTED,
        {
            "key": d.project,
            "kind": "loop",
            "reason": "promotion",
            "coalesced": state.coalesced + 1,
        },
    )
    if state.coalesced:
        d.emit(RELEASE_COALESCED, {"key": d.project, "releases": state.coalesced + 1})
    state.pending_since, state.coalesced = None, 0
    if drain_file is not None:
        drain_file.unlink(missing_ok=True)
    if home_dir is not None:
        from src.dispatcher_release import (
            prune_pinned_revisions,
            remove_stale_partial_snapshots,
        )

        prune_pinned_revisions(
            d,
            home_dir,
            d.project,
            keep_revisions=keep_revisions,
            in_use=revisions_in_use,
        )
        remove_stale_partial_snapshots(d, home_dir, d.project)
    return True


@implements("COM-2512.decide_runtime_origin")
def _installed_code_origin(
    d: Dispatcher, project_path: str | Path, registry_dir: Path | None
) -> bool:
    from src.config.project_registry import (
        INSTALLED_CODE,
        decide_runtime_origin,
        registry_home,
    )

    origin = decide_runtime_origin(
        registry_dir or registry_home(), d.project, project_path
    )
    return origin == INSTALLED_CODE


@implements("COM-2947.handover_or_drain_for_promotion", "COM-1275")
def handover_or_drain_for_promotion(
    d: Dispatcher,
    live_runs: Callable[[], list[str]],
    *,
    hard_stop: Callable[[list[str]], None] | None = None,
    drain_file: Path | None = None,
    run_bound: Callable[[str], float] | None = None,
    coding_timeout_seconds: float = 3600.0,
    handover_claims: Callable[[list[str]], list[str]] | None = None,
    prefer_handover: bool = False,
) -> PromotionDrainResult:
    """Coordinate claim handover or task-boundary drain within the drain bound.

    Work in flight at a promotion is not cut: either ``handover_claims`` hands
    running tasks' claims over so the new execution loop takes them over via
    startup claim recovery, or the loop drains to a task boundary within each
    run's drain bound. Only a run still live past its bound that could not be
    handed over is interrupted with ``status: cancelled, reason: restart``.
    """
    if drain_file is not None:
        drain_file.parent.mkdir(parents=True, exist_ok=True)
        drain_file.write_text(json.dumps({"reason": "promotion"}), encoding="utf-8")
    t0 = d.clock()
    bound_fn = run_bound or (lambda _run_id: coding_timeout_seconds)
    initial_runs = list(live_runs())
    initial = len(initial_runs)
    handed_over: list[str] = []
    handover_tried: set[str] = set()
    cut: list[str] = []

    def _try_handover(candidates: list[str]) -> list[str]:
        if handover_claims is None:
            return []
        eligible = [
            r for r in candidates if r not in handover_tried and r not in handed_over
        ]
        if not eligible:
            return []
        handover_tried.update(eligible)
        eligible_set = set(eligible)
        taken = list(
            dict.fromkeys(r for r in handover_claims(eligible) if r in eligible_set)
        )
        if taken:
            handed_over.extend(taken)
            d.emit(CLAIM_HANDOVER, {"run_ids": taken, "mode": "claim_handover"})
        return taken

    if prefer_handover and initial_runs:
        _try_handover(initial_runs)

    while pending := [r for r in live_runs() if r not in cut and r not in handed_over]:
        waited = d.clock() - t0
        overdue = [r for r in pending if waited >= bound_fn(r)]
        if not overdue:
            d.sleep(1.0)
            continue
        _try_handover(overdue)
        remaining_overdue = [r for r in overdue if r not in handed_over]
        if not remaining_overdue:
            continue
        if hard_stop is not None:
            hard_stop(remaining_overdue)
        for run_id in remaining_overdue:
            d.emit(
                "run/end",
                {"run_id": run_id, "status": "cancelled", "reason": "restart"},
            )
        cut += remaining_overdue

    runs_finished = max(initial - len(cut) - len(handed_over), 0)
    waited_s = round(d.clock() - t0, 3)
    drained_payload: dict[str, Any] = {
        "runs_finished": runs_finished,
        "waited_s": waited_s,
    }
    if handed_over:
        drained_payload["runs_handed_over"] = len(handed_over)
    d.emit(LOOP_DRAINED, drained_payload)
    if handed_over and not cut:
        mode = "claim_handover"
    elif not cut:
        mode = "task_boundary"
    else:
        mode = "bound_interrupted"
    return PromotionDrainResult(
        mode=mode,
        runs_finished=runs_finished,
        handed_over=tuple(handed_over),
        cut=tuple(cut),
        waited_s=waited_s,
    )


@implements("COM-1275", "COM-1472")
def allow_release(
    d: Dispatcher,
    *,
    last_release_at: float | None,
    coder_started_at: list[float],
    cooldown_seconds: float,
    max_in_flight_minutes: float = PROMOTION_COALESCE_MINUTES,
) -> bool:
    """Start a control-loop release only after the cooldown and with no coder in flight too long."""
    now = d.clock()
    if last_release_at is not None and now - last_release_at < cooldown_seconds:
        return False
    return not any(now - t > max_in_flight_minutes * 60 for t in coder_started_at)


@implements("COM-1472", "COM-2551")
def release_under_promotion_lock(
    d: Dispatcher,
    *,
    last_release_at: float | None,
    cooldown_seconds: float,
) -> dict[str, Any]:
    """Re-check the cooldown once the promotion lock is held.

    A release that waited behind another promotion and no longer passes the
    cooldown is deferred with reason ``cooldown`` and promotes nothing.



    """
    if last_release_at is not None and d.clock() - last_release_at < cooldown_seconds:
        return {"promote": False, "deferred": True, "reason": "cooldown"}
    return {"promote": True, "deferred": False, "reason": None}


@implements("COM-1472")
def promote_under_lock(
    d: Dispatcher,
    lock: Any,
    *,
    last_release_at: Callable[[], float | None],
    cooldown_seconds: float,
    promote: Callable[[], Any],
) -> bool:
    """Promote under the promotion lock after checking the cooldown again.

    A release that waited behind another promotion and no longer passes the cooldown is
    deferred with reason ``cooldown`` and promotes nothing.


    """
    with lock:
        last = last_release_at()
        if last is not None and d.clock() - last < cooldown_seconds:
            d.emit(RELEASE_DEFERRED, {"key": d.project, "reason": "cooldown"})
            return False
        promote()
        return True


@implements("COM-1275")
def requeue_cancelled_run(task: dict[str, Any]) -> dict[str, Any]:
    """Re-queue a run cancelled by a restart with its attempt unchanged: it cost no attempt."""
    return {**task, "status": "queued"}


def load_installation_policies(home_project: str | Path) -> list[dict[str, Any]]:
    """Read policy elements straight from ``aspects/**/*.yaml`` — no engine needed."""
    policies = []
    for f in sorted(Path(home_project).glob("aspects/**/*.y*ml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        items = doc if isinstance(doc, list) else [doc]
        policies += [
            i
            for i in items
            if isinstance(i, dict) and i.get("type") == "installation_policy"
        ]
    return policies


@implements("COM-1273", "COM-1277", note="(run_installation_policies)")
def run_installation_policies(
    d: Dispatcher,
    policies: list[dict[str, Any]],
    metrics: dict[str, Any],
    *,
    act: Callable[[dict[str, Any]], None],
    dry_run_first: bool = True,
) -> list[dict[str, Any]]:
    """Evaluate policies (``metric``, ``limit``, optional ``role``); fire those over limit.

    A dry run through the same evaluator comes first; a role cap acts on the offending
    role only. Each fired policy is recorded as ``policy/fired``. A ``window_stop`` policy
    (metric ``window_used_pct``, limit 97) pauses dispatch (``d.dispatch_paused``) with no
    operator and releases it on the first pass where the window has cleared.


    """

    def evaluate() -> list[dict[str, Any]]:
        out = []
        for p in policies:
            role = p.get("role")
            value = (
                metrics.get(f"{role}:{p['metric']}")
                if role
                else metrics.get(p["metric"])
            )
            if value is not None and value >= p["limit"]:
                out.append(
                    {
                        "policy": p.get("id"),
                        "action": p.get("action"),
                        "role": role,
                        "value": value,
                    }
                )
        return out

    fired = evaluate()
    if dry_run_first:
        d.emit(POLICY_FIRED, {"dry_run": True, "would_fire": len(fired)})
    for f in fired:
        if f["action"] == "window_stop":
            d.dispatch_paused = True
        act(f)
        d.emit(POLICY_FIRED, {**f, "dry_run": False})
    if d.dispatch_paused and not any(f["action"] == "window_stop" for f in fired):
        d.dispatch_paused = False
        d.emit("dispatcher/dispatch-resumed", {"reason": "window-cleared"})
    return fired


@implements("COM-186")
def poll_installation_usage(
    d: Dispatcher,
    entries: list[Any],
    *,
    http_get: Callable[..., Any] | None = None,
) -> int:
    """One usage round for the whole installation: the only caller of ``poll_pool``.

    Calls the usage endpoint once per account and publishes both windows to the
    installation journal; projects' engines read them from there.

    """
    from src.extensions.symbols import plugin_symbol

    poll_pool = plugin_symbol("provider_pipeline.usage_poll", "poll_pool")

    return len(poll_pool(entries, emit=d.emit, http_get=http_get))


@implements("COM-186")
def poll_installation_usage_if_due(
    d: Dispatcher,
    home_project: str | Path,
    last_polled_at: datetime | None,
    *,
    now: datetime | None = None,
    http_get: Callable[..., Any] | None = None,
) -> datetime | None:
    """Run :func:`poll_installation_usage` once per ``usage_poll_minutes``.

    Returns the time of the round that ran, else ``last_polled_at`` unchanged.
    The accounts are those of the home project's ``llm.models`` registry.

    """
    from src.extensions.symbols import plugin_symbol

    now = now or datetime.now(UTC)
    interval = plugin_symbol(
        "provider_pipeline.usage_poll", "load_usage_poll_interval"
    )(home_project)
    if last_polled_at is not None and now - last_polled_at < interval:
        return last_polled_at
    load_registry = plugin_symbol(
        "provider_pipeline.model_registry", "load_model_registry"
    )
    poll_installation_usage(d, load_registry(home_project), http_get=http_get)
    return now
