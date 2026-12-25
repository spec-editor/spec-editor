"""Read-only MCP tools for the agent/team registry (``src/agents/registry.py``).

Mirrors ``src/mcp/journal_tools.py``/``src/mcp/gate_tools.py``'s wiring
pattern: plain functions here are wired into ``src/mcp/server.py``'s
handler dict (``_inject_project_tools``) and schema list
(``_build_schemas``).

Adds two tools, both read-only (``_READ_TOOLS`` in ``src/mcp/server.py``):

  - ``registry_get``   — teams, agents, llm_profiles, and the delegation
                          graph, straight from ``AgentRegistry.load()``.
  - ``agent_health``   — per-agent budget/usage ratios, cache hit ratio,
                          task/delegation outcomes, staleness, suspended
                          LLM-profile routes, and an overall health level,
                          folded from the journal (``agent_stats``
                          projection + ``llm/profile-decision`` events).

Neither tool writes to storage or to the journal.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
import weakref
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src import modules as _modules_mod
from src.agents.registry import AgentRegistry
from src.agents.teams import composed_provenance
from src.journal import native_streams as _native_streams
from src.journal import seq_cache as _seq_cache
from src.journal.models import now_ts
from src.journal.native_streams import answer_snapshot as _native_answer_snapshot
from src.journal.native_streams import events as _native_journal_events
from src.journal.native_streams import selected_read as _native_policy_read
from src.journal.native_streams import source_policy as _native_source_policy
from src.journal.projections import load_projection

# must surface instead of silently reporting empty pause metadata.
from src.mcp.system_tools import get_pause_reasons, get_pause_since, get_pause_state
from src.providers import model_registry, model_registry_service
from src.providers.role_llm import RoleLLMConfigError
from src.tracing import implements, implements_module

_logger = logging.getLogger(__name__)

_ORIG_AGENT_REGISTRY_LOAD = getattr(AgentRegistry.load, "__func__", AgentRegistry.load)
_ORIG_LOAD_PROJECTION = load_projection
_ORIG_NATIVE_JOURNAL_EVENTS = _native_journal_events
_ORIG_NATIVE_POLICY_READ = _native_policy_read
_ORIG_SEQ_CACHED_EVENTS = _seq_cache.cached_events
_ORIG_MODULES_TABLE = _modules_mod.modules_table
_ORIG_RESOLVE_MODULE_CHOICE = _modules_mod.resolve_module_choice
_ORIG_FS_LIST_ALL: Any = None
_ORIG_COUNT_OP_EVENTS_SINCE: Any = None

_FOLD_LOCK = threading.Lock()


def _resolved_project(project_path: str | Path) -> str:
    return _seq_cache._resolved(project_path)


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


_AGENT_HEALTH_KINDS = (
    "llm/profile-decision",
    "agent/heartbeat",
    "ops/git-objects",
    "evaluation/run",
    "plan/applied",
    "host/deployed",
    "deploy/failed",
    "verify/criterion-started",
    "verify/criterion-finished",
    "worker/permit-timeout",
    "delivery/workers-slots-started",
    "delivery/workers-slots-capped",
    "delivery/blue-promotion-failed",
    "delivery/blue-revision-promoted",
)


def _use_seq_cache_fast_path() -> bool:
    return (
        _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
        and _native_policy_read is _ORIG_NATIVE_POLICY_READ
        and _seq_cache.cached_events is _ORIG_SEQ_CACHED_EVENTS
        and _native_streams._port() is None
    )


@implements("REQ-409", silent=True)
def _new_tail(events: Any, seen: int) -> Any:
    """Events past ``seen``, walking backwards in pages on native sequences."""
    if seen <= 0:
        return events
    tail: list[Any] = []
    for ev in reversed(events):
        if ev.seq <= seen:
            break
        tail.append(ev)
    tail.reverse()
    return tail


implements_module(
    "COM-516", note="/ REQ-010: the pause API is required. Import failures"
)


_PROJECT_PATH_PROPERTY = {
    "type": "string",
    "description": "Path to spec-editor project (directory with methodology.yaml)",
}

# Decisions that mean a route is currently unavailable (see
# src/providers/profiles.py's module docstring for the full decision
# vocabulary: used / skipped_suspended / failed / timeout /
# recovery_attempt / resumed / suspended / all_suspended).
_SUSPENDED_DECISIONS = frozenset({"suspended", "skipped_suspended", "all_suspended"})

_STALE_THRESHOLD_MINUTES = 30


# ======================================================================
# registry_get
# ======================================================================


@implements("COM-221")
def _resolved_llm(
    registry: AgentRegistry, agent_key: str
) -> tuple[dict[str, Any] | None, str | None]:
    """The model/effort ``agent_key``'s calls actually route to, or why not.

    :meth:`~src.agents.registry.AgentRegistry.resolve_agent_llm` is COM-059's
    routing table plus the registry's default-provider fallback (COM-221's
    "routing by role" rung) — the resolution a composed agent (whose
    ``llm``/``llm_profile`` fields a runtime-assembled role never carries)
    still goes through. A role neither rung names a model for is not routed
    at all, which is what SRC-BUG-102 observed as ``Active model: —``; that
    refusal is reported here as a reason instead of an exception, so the
    inspector shows *why* rather than nothing.


    """
    ModelNotRoutableError = model_registry_service.ModelNotRoutableError
    ModelRegistryNotFoundError = model_registry.ModelRegistryNotFoundError
    try:
        resolved = registry.resolve_agent_llm(agent_key)
    except (
        RoleLLMConfigError,
        ModelNotRoutableError,
        ModelRegistryNotFoundError,
    ) as exc:
        return None, str(exc)
    return (
        {
            "model": resolved.model,
            "effort": str(resolved.effort),
            "provider": resolved.provider,
            "source": str(resolved.source),
            "fallback": resolved.fallback,
        },
        None,
    )


@implements(
    "WID-035",
    "COM-082",
    "COM-915",
    "REQ-214",
    "WID-140",
    "WID-112",
    note="timeline metadata avoids routing, health scans and host probes.; expose registry display names to the shared formatter.",
)
def registry_get(project_path: str | Path, *, fields: str = "full") -> dict[str, Any]:
    """Return the full agent/team registry for a project.

    Straight projection of :meth:`~src.agents.registry.AgentRegistry.load`'s
    :class:`~src.agents.registry.RegistryConfig` into plain dicts, plus a
    ``delegation_edges`` list that expands every agent's
    ``delegation.may_delegate_to`` glob patterns against every agent key
    (via :meth:`~src.agents.registry.AgentRegistry.can_delegate`, which
    already applies ``fnmatch`` and excludes self-delegation), and
    ``roles`` — the union of role sources (methodology/plugins/
    ``agents.yaml: roles:`` overrides), each tagged with its ``source``.

    Every agent also carries its composed-agent provenance
    (``composed``/``source_role``/``task``, see
    :func:`~src.agents.teams.composed_provenance`) — the registry merges
    ``agents.composed.yaml`` into its agent map on load, so composed
    agents come back here alongside the methodology's own and the Agents
    screen can list, badge and explain them.





    """
    if fields not in ("full", "timeline"):
        return {"error": "fields must be full or timeline"}
    # The timeline only displays agents and model names; a routing
    # misconfiguration must not withhold the registry's display names.
    registry = AgentRegistry.load(project_path, routing=fields == "full")
    config = registry.config
    if fields == "timeline":
        from src.modules import resolve_module_choice

        try:
            models = (
                model_registry_service.registry_service(project_path).snapshot().models
            )
        except (model_registry.ModelRegistryError, OSError):
            models = ()

        # The header needs identity, grouping and configured model only.
        # Resolving live provider routes and probing every host belongs to
        # the health screen, not the first paint of the timeline.
        return {
            "models": [
                {
                    "id": model.id,
                    "display_name": model.display_name,
                    "aliases": [name for name in model.names if name != model.id],
                }
                for model in models
            ],
            "agents": [
                {
                    "key": key,
                    "role": spec.role or key,
                    "team": spec.team,
                    "model": config.role_llm.profiles[spec.role].model
                    if spec.role in config.role_llm.profiles
                    else spec.llm.model
                    if spec.llm
                    else None,
                    "composed": prov["composed"],
                    "source_role": prov["source_role"],
                }
                for key, spec in config.agents.items()
                for prov in (composed_provenance(spec),)
            ],
            "memory_backend": resolve_module_choice("memory", project_path),
        }

    teams = [
        {
            "key": team.key,
            "name": team.name,
            "description": team.description,
            "agents": list(team.agents),
        }
        for team in config.teams
    ]

    agent_keys = list(config.agents.keys())

    agents: list[dict[str, Any]] = []
    for key, spec in config.agents.items():
        llm = None
        if spec.llm is not None:
            llm = {
                "provider": spec.llm.provider,
                "model": spec.llm.model,
                "temperature": spec.llm.temperature,
                "max_tokens": spec.llm.max_tokens,
            }
        resolved_llm, resolved_llm_reason = _resolved_llm(registry, key)
        agents.append(
            {
                "key": key,
                "name": spec.name,
                "role": spec.role,
                "role_ref": spec.role_ref,
                "team": spec.team,
                "skills": list(spec.skills),
                "aspects": list(spec.aspects),
                "llm_profile": spec.llm_profile,
                "llm": llm,
                # COM-221/COM-059: the model+effort the role's calls actually
                # route to (``roles.<role>.llm``, the registry's default
                # provider fallback, or -- for a composed agent none of
                # those name -- none at all), so a composed agent's
                # inspector shows a concrete model instead of only the
                # legacy per-agent ``llm``/``llm_profile`` fields, which a
                # runtime-assembled role never carries.
                "resolved_llm": resolved_llm,
                "resolved_llm_unknown_reason": resolved_llm_reason,
                "budget": spec.budget.model_dump(),
                "memory": spec.memory.model_dump(),
                "delegation": spec.delegation.model_dump(),
                "gates": list(spec.gates),
                "paused": spec.paused,
                "source": spec.source,
                # Composed-agent provenance (WID-035): the Agents screen
                # lists agents.composed.yaml's agents alongside the
                # methodology's own, badges them, and shows the role they
                # were instantiated from plus the task they were
                # assembled for.
                **composed_provenance(spec),
            }
        )

    roles: list[dict[str, Any]] = [
        {
            "name": role.name,
            "title": role.title,
            "description": role.description,
            "skills": list(role.skills),
            "aspects": list(role.aspects),
            "llm_profile": role.llm_profile,
            "analysis": role.analysis,
            "tools": list(role.tools),
            "source": role.source,
        }
        for role in config.roles.values()
    ]

    llm_profiles: dict[str, Any] = {}
    for name, profile in config.llm_profiles.items():
        llm_profiles[name] = {
            "chain": [
                {"provider": route.provider, "model": route.model}
                for route in profile.chain
            ],
            "suspension": profile.suspension.model_dump(),
        }

    delegation_edges = [
        {"from": from_key, "to": to_key}
        for from_key in agent_keys
        for to_key in agent_keys
        if registry.can_delegate(from_key, to_key)
    ]

    return {
        "source": config.source,
        "teams": teams,
        "agents": agents,
        "llm_profiles": llm_profiles,
        "roles": roles,
        "delegation_edges": delegation_edges,
    }


def registry_get_schema() -> dict[str, Any]:
    return {
        "name": "registry_get",
        "description": (
            "[Registry] Get the agent/team registry: teams, agents (skills, "
            "aspects, resolved llm route, budget, memory, delegation, gates, "
            "paused, source, role_ref, and the composed-agent provenance "
            "composed/source_role/task), llm_profiles (fallback chain + "
            "suspension policy), roles (name, title, skills, aspects, "
            "analysis, source — union of methodology/plugin/agents.yaml "
            "role sources), and delegation_edges (every agent's "
            "may_delegate_to glob patterns expanded against all agent "
            "keys). Read-only; falls back to the hardcoded defaults when "
            "the project has no agents.yaml."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
                "fields": {
                    "type": "string",
                    "enum": ["full", "timeline"],
                    "description": "timeline reads only compact header and team metadata.",
                },
            },
            "required": ["project_path"],
        },
    }


# ======================================================================
# agent_health
# ======================================================================


def _is_stale(last_seen_ts: Any, now: datetime) -> bool:
    """True if ``last_seen_ts`` is missing or older than 30 minutes."""
    if not last_seen_ts:
        return True
    try:
        seen = datetime.fromisoformat(str(last_seen_ts).replace("Z", "+00:00"))
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    return (now - seen) > timedelta(minutes=_STALE_THRESHOLD_MINUTES)


def _is_stale_with_liveness(
    project_path: str | Path, role: str, last_seen_ts: Any, now: datetime
) -> bool:
    """Plain 30-minute staleness (:func:`_is_stale`).

    A fuller liveness formula this used to apply (NOT stale if either
    the plain 30-minute check passes, OR the role has a fresh
    ``agent/heartbeat``, OR a plugin process is actively running for
    it) is plugin-owned. Core has no generic hook back into a
    plugin's own liveness state for this one field, so a project
    running without that plugin only ever sees the plain 30-minute
    rule (the ``role``/``project_path`` parameters are unused now but
    kept for call-site/signature compatibility). Documented here
    rather than adding a new hook for it.
    """
    del project_path, role  # unused without that plugin — see docstring
    return _is_stale(last_seen_ts, now)


#: Folded ``llm/profile-decision`` state per resolved project path:
#: ``(last seen seq, last_by_route, last_by_profile)``.
_PROFILE_FOLDS: dict[
    str,
    tuple[int, dict[tuple[Any, Any], dict[str, Any]], dict[str, dict[str, Any]]],
] = {}


@implements("REQ-037", "COM-915", "REQ-409", silent=True)
def _fold_profile_decisions(
    project_path: str | Path,
) -> tuple[dict[tuple[Any, Any], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fold ``llm/profile-decision`` events into per-route and per-profile state.

    Returns ``(last_by_route, last_by_profile)`` where ``last_by_route`` is
    keyed by ``(profile, route_index)`` and ``last_by_profile`` by
    ``profile`` alone — each holding the chronologically LAST matching
    event's payload (plus its ``ts``).

    Events come through the shared incremental cache
    (:func:`~src.journal.seq_cache.cached_events`, which reads only the tail
    past its own last seq). The folded state is kept per project together
    with the last seq folded, so a call folds only the events past it and a
    call without new events folds nothing.



    """
    key = _resolved_project(project_path)
    with _FOLD_LOCK:
        seen, last_by_route, last_by_profile = _PROFILE_FOLDS.get(key, (0, {}, {}))
    if _use_seq_cache_fast_path():
        max_seq, tail = _seq_cache.cached_events_tail(
            project_path, ("llm/profile-decision",), seen
        )
        if max_seq == 0:
            if seen:
                with _FOLD_LOCK:
                    _PROFILE_FOLDS.pop(key, None)
            return {}, {}
        if max_seq == seen:
            return last_by_route, last_by_profile
        if max_seq < seen:
            seen, last_by_route, last_by_profile = 0, {}, {}
            max_seq, tail = _seq_cache.cached_events_tail(
                project_path, ("llm/profile-decision",), 0
            )
    else:
        events = _native_journal_events(project_path, ("llm/profile-decision",))
        if not events:
            if seen:
                with _FOLD_LOCK:
                    _PROFILE_FOLDS.pop(key, None)
            return {}, {}
        if events[-1].seq == seen:
            return last_by_route, last_by_profile
        if events[-1].seq < seen:
            seen, last_by_route, last_by_profile = 0, {}, {}
        tail = _new_tail(events, seen)
    last_by_route, last_by_profile = dict(last_by_route), dict(last_by_profile)
    for event in tail:
        if event.seq <= seen:
            continue
        payload = event.payload or {}
        profile = payload.get("profile")
        seen = event.seq
        if profile is None:
            continue
        route_index = payload.get("route_index")
        entry = {
            "profile": profile,
            "route_index": route_index,
            "provider": payload.get("provider"),
            "model": payload.get("model"),
            "decision": payload.get("decision"),
            "failures_in_window": payload.get("failures_in_window"),
            "attempt": payload.get("attempt"),
            "ts": event.ts,
        }
        last_by_route[(profile, route_index)] = entry
        last_by_profile[profile] = entry
    with _FOLD_LOCK:
        _PROFILE_FOLDS[key] = (seen, last_by_route, last_by_profile)
    return last_by_route, last_by_profile


def _top_process() -> dict[str, Any] | None:
    """The process using the most CPU right now (``ps``), or None."""
    try:
        out = subprocess.run(
            ["ps", "-A", "-o", "pid=,pcpu=,comm=", "-r"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
        rows = []
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                rows.append((float(parts[1]), int(parts[0]), parts[2]))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not rows:
        return None
    cpu, pid, command = max(rows)
    return {"pid": pid, "cpu_percent": cpu, "command": command}


#: Held top-process reading older than this is refreshed in the background.
TOP_PROCESS_REFRESH_S = 30.0
#: ``(time.monotonic(), probe_callable, result)`` for the last ``ps`` reading.
_held_top_proc: tuple[float, Any, dict[str, Any] | None] | None = None
_top_proc_refreshing = False
_top_proc_lock = threading.Lock()
_top_proc_first_lock = threading.Lock()


def _measure_top_process(probe: Any) -> dict[str, Any] | None:
    """Run ``probe`` (``_top_process``) and hold its result."""
    global _held_top_proc
    value = probe()
    with _top_proc_lock:
        _held_top_proc = (time.monotonic(), probe, value)
    return value


def _refresh_top_process(probe: Any) -> None:
    global _top_proc_refreshing
    try:
        _measure_top_process(probe)
    finally:
        with _top_proc_lock:
            _top_proc_refreshing = False


@implements("REQ-099", "COM-949")
def _held_top_process() -> dict[str, Any] | None:
    """The top CPU process from the reading this process holds.

    Only a call that finds nothing held (or sees a swapped probe callable in
    tests) runs ``ps`` synchronously. Once the held reading is
    :data:`TOP_PROCESS_REFRESH_S` old, a call still answers it immediately and
    starts one background thread to refresh it.
    """
    global _top_proc_refreshing
    probe = _top_process
    with _top_proc_lock:
        held = _held_top_proc
        if held is not None and held[1] is not probe:
            held = None
        if (
            held is not None
            and time.monotonic() - held[0] >= TOP_PROCESS_REFRESH_S
            and not _top_proc_refreshing
        ):
            threading.Thread(
                target=_refresh_top_process,
                args=(probe,),
                name="top-process-refresh",
                daemon=True,
            ).start()
            _top_proc_refreshing = True
    if held is not None:
        value = held[2]
    else:
        with _top_proc_first_lock:
            with _top_proc_lock:
                held = _held_top_proc
                if held is not None and held[1] is not probe:
                    held = None
            value = held[2] if held is not None else _measure_top_process(probe)
    return dict(value) if value is not None else None


@implements("COM-949", "REQ-099")
def _host_load() -> dict[str, Any] | None:
    """Host CPU and the top process, only when load average > core count."""
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        return None
    cores = os.cpu_count() or 1
    if load1 <= cores:
        return None
    return {
        "load_average": load1,
        "cores": cores,
        "cpu_percent": round(100.0 * load1 / cores, 1),
        "top_process": _held_top_process(),
    }


#: Incremental fold state for deterministic_failure_share per resolved project path:
#: ``(eval_seen_seq, total, failed_det, pattern_mismatch, plan_seen_seq, plan_revs, fix_rounds)``.
_FAILURE_SHARE_FOLDS: dict[
    str,
    tuple[int, int, int, int, int, dict[str, int], dict[str, int]],
] = {}


@implements("COM-1246", "REQ-409", silent=True)
def _journal_write_refused_ops_report(project_path: str | Path) -> list[str]:
    """Read only the first refusal incident line without scanning ``runtime/supervisor.log``."""
    path = Path(project_path) / "runtime" / "incidents" / "journal-write-refused.jsonl"
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    entry = json.loads(line)
                    return [f"{entry['kind']} since {entry['ts']}"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return []


@implements("COM-1085", "COM-1030", "COM-1246", "REQ-099", "REQ-409", silent=True)
def _fold_deterministic_failure_share(
    project_path: str | Path,
) -> dict[str, Any] | None:
    """Incremental deterministic-failure share and per-plan FIX rounds.

    Folds only new ``evaluation/run`` and ``plan/applied`` events past the
    last seen seq instead of scanning the full journal and re-folding every
    plan on each ``agent_health`` call. Returns ``None`` when the delivery
    plugin is not installed.
    """
    try:
        from src.extensions.symbols import plugin_symbol

        target_share = float(
            plugin_symbol("delivery.deterministic_failure_share", "TARGET_SHARE")
        )
    except Exception:
        return None

    key = _resolved_project(project_path)
    with _FOLD_LOCK:
        (
            eval_seen,
            total,
            failed_det,
            pattern_mismatch,
            plan_seen,
            plan_revs,
            fix_rounds,
        ) = _FAILURE_SHARE_FOLDS.get(key, (0, 0, 0, 0, 0, {}, {}))

    if _use_seq_cache_fast_path():
        eval_max, eval_tail = _seq_cache.cached_events_tail(
            project_path, ("evaluation/run",), eval_seen
        )
        if eval_max == 0:
            eval_seen, total, failed_det, pattern_mismatch = 0, 0, 0, 0
            eval_tail = []
        elif eval_max < eval_seen:
            eval_seen, total, failed_det, pattern_mismatch = 0, 0, 0, 0
            eval_max, eval_tail = _seq_cache.cached_events_tail(
                project_path, ("evaluation/run",), 0
            )
    else:
        eval_events = _native_journal_events(project_path, ("evaluation/run",))
        if not eval_events or eval_events[-1].seq < eval_seen:
            eval_seen, total, failed_det, pattern_mismatch = 0, 0, 0, 0
        eval_tail = (
            _new_tail(eval_events, eval_seen)
            if eval_events and eval_events[-1].seq > eval_seen
            else []
        )
    for event in eval_tail:
        if event.seq <= eval_seen:
            continue
        eval_seen = event.seq
        payload = event.payload or {}
        passed = payload.get("quality") == "pass"
        results = payload.get("acceptance_results") or []
        mismatch = any(
            r.get("reason_class") == "criterion_pattern_mismatch" for r in results
        )
        total += 1
        if mismatch:
            pattern_mismatch += 1
        elif not passed and any(
            r.get("kind") == "deterministic"
            for r in results
            if r.get("status") not in ("pass", "skipped")
        ):
            failed_det += 1

    if _use_seq_cache_fast_path():
        plan_max, plan_tail = _seq_cache.cached_events_tail(
            project_path, ("plan/applied",), plan_seen
        )
        if plan_max == 0:
            plan_seen, plan_revs, fix_rounds = 0, {}, {}
            plan_tail = []
        elif plan_max < plan_seen:
            plan_seen, plan_revs, fix_rounds = 0, {}, {}
            plan_max, plan_tail = _seq_cache.cached_events_tail(
                project_path, ("plan/applied",), 0
            )
    else:
        plan_events = _native_journal_events(project_path, ("plan/applied",))
        if not plan_events or plan_events[-1].seq < plan_seen:
            plan_seen, plan_revs, fix_rounds = 0, {}, {}
        plan_tail = (
            _new_tail(plan_events, plan_seen)
            if plan_events and plan_events[-1].seq > plan_seen
            else []
        )
    if plan_tail:
        plan_revs = dict(plan_revs)
        fix_rounds = dict(fix_rounds)
        for event in plan_tail:
            if event.seq <= plan_seen:
                continue
            plan_seen = event.seq
            payload = event.payload or {}
            plan_id = payload.get("plan_id")
            if not plan_id:
                continue
            plan_id = str(plan_id)
            new_rev = int(payload.get("revision") or 0)
            existing_rev = plan_revs.get(plan_id)
            if existing_rev is not None and new_rev < existing_rev:
                continue
            plan_revs[plan_id] = new_rev
            fix_rounds[plan_id] = max(
                int(payload.get("fix_rounds") or 0), fix_rounds.get(plan_id, 0)
            )

    with _FOLD_LOCK:
        _FAILURE_SHARE_FOLDS[key] = (
            eval_seen,
            total,
            failed_det,
            pattern_mismatch,
            plan_seen,
            plan_revs,
            fix_rounds,
        )
    share = failed_det / total if total else None
    return {
        "verifications": total,
        "failed_deterministic": failed_det,
        "criterion_pattern_mismatch": pattern_mismatch,
        "share": share,
        "target": target_share,
        "within_target": None if share is None else share < target_share,
        "fix_rounds_per_plan": dict(fix_rounds),
        "incidents": _journal_write_refused_ops_report(project_path),
    }


@implements("COM-955")
def dropped_log_kinds_by_process(
    project_path: str | Path, now: datetime
) -> dict[str, list[str]]:
    """Kinds dropped in the last hour per pid, from the same heartbeats (COM-955)."""
    from src.journal.store import dropped_kinds_last_hour

    cutoff = (now - timedelta(hours=1)).isoformat()
    by_pid: dict[str, list[str]] = {}
    for ev in _native_policy_read(
        dropped_log_kinds_by_process,
        _selected_read_dropped_log_kinds_by_process,
        "events",
        project_path,
        ("agent/heartbeat",),
        context=locals(),
    ):
        if ev.ts >= cutoff and "dropped_kinds_last_hour" in ev.payload:
            by_pid[str(ev.payload.get("pid"))] = list(
                ev.payload["dropped_kinds_last_hour"] or []
            )
    by_pid[str(os.getpid())] = dropped_kinds_last_hour()
    return by_pid


#: Incremental fold for dropped_log_records_last_hour per resolved project path:
#: ``(seen_seq, {pid: (ts, dropped_count)})``.
_DROPPED_LOG_FOLDS: dict[str, tuple[int, dict[str, tuple[str, int]]]] = {}


@implements("COM-955", "REQ-409", silent=True)
def _dropped_log_records_by_process(
    project_path: str | Path, now: datetime
) -> dict[str, int]:
    """Dropped log records in the last hour per pid, 0 when none.

    Each process publishes its own counter in its ``agent/heartbeat``; the
    newest heartbeat of a pid within the last hour gives that pid's value.
    This process reports its live counter.


    """
    from src.journal.store import dropped_events_last_hour

    cutoff = (now - timedelta(hours=1)).isoformat()
    by_pid: dict[str, int] = {}
    if _use_seq_cache_fast_path():
        key = _resolved_project(project_path)
        with _FOLD_LOCK:
            seen, latest_by_pid = _DROPPED_LOG_FOLDS.get(key, (0, {}))
        max_seq, tail = _seq_cache.cached_events_tail(
            project_path, ("agent/heartbeat",), seen
        )
        if max_seq == 0:
            if seen:
                with _FOLD_LOCK:
                    _DROPPED_LOG_FOLDS.pop(key, None)
            latest_by_pid = {}
        else:
            if max_seq < seen:
                seen, latest_by_pid = 0, {}
                max_seq, tail = _seq_cache.cached_events_tail(
                    project_path, ("agent/heartbeat",), 0
                )
            if tail:
                latest_by_pid = dict(latest_by_pid)
                for ev in tail:
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    if "dropped_log_records_last_hour" in ev.payload:
                        pid = str(ev.payload.get("pid"))
                        prev = latest_by_pid.get(pid)
                        if prev is None or ev.ts >= prev[0]:
                            latest_by_pid[pid] = (
                                ev.ts,
                                int(ev.payload["dropped_log_records_last_hour"] or 0),
                            )
                with _FOLD_LOCK:
                    _DROPPED_LOG_FOLDS[key] = (seen, latest_by_pid)
        by_pid = {
            pid: count for pid, (ts, count) in latest_by_pid.items() if ts >= cutoff
        }
    else:
        events = _native_policy_read(
            _dropped_log_records_by_process,
            _selected_read__dropped_log_records_by_process,
            "events",
            project_path,
            ("agent/heartbeat",),
            context=locals(),
        )
        if (
            _native_policy_read is _ORIG_NATIVE_POLICY_READ
            and len(events) > 32
            and getattr(events[-1], "seq", None) is not None
        ):
            key = _resolved_project(project_path)
            with _FOLD_LOCK:
                seen, latest_by_pid = _DROPPED_LOG_FOLDS.get(key, (0, {}))
            if events[-1].seq < seen:
                seen, latest_by_pid = 0, {}
            if events[-1].seq > seen:
                latest_by_pid = dict(latest_by_pid)
                for ev in _new_tail(events, seen):
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    if "dropped_log_records_last_hour" in ev.payload:
                        pid = str(ev.payload.get("pid"))
                        prev = latest_by_pid.get(pid)
                        if prev is None or ev.ts >= prev[0]:
                            latest_by_pid[pid] = (
                                ev.ts,
                                int(ev.payload["dropped_log_records_last_hour"] or 0),
                            )
                with _FOLD_LOCK:
                    _DROPPED_LOG_FOLDS[key] = (seen, latest_by_pid)
            by_pid = {
                pid: count for pid, (ts, count) in latest_by_pid.items() if ts >= cutoff
            }
        else:
            for ev in events:
                if ev.ts >= cutoff and "dropped_log_records_last_hour" in ev.payload:
                    by_pid[str(ev.payload.get("pid"))] = int(
                        ev.payload["dropped_log_records_last_hour"] or 0
                    )
    by_pid[str(os.getpid())] = dropped_events_last_hour()
    return by_pid


#: Stamp-cached AgentRegistry per resolved project path: ``(stamp, registry)``.
_REGISTRY_CACHE: dict[str, tuple[Any, AgentRegistry]] = {}
_registry_cache_lock = threading.Lock()


@implements("REQ-099", "REQ-409", silent=True)
def _load_registry_cached(project_path: str | Path) -> AgentRegistry:
    """Load the project registry, reusing it while config files are unchanged."""
    if (
        getattr(AgentRegistry.load, "__func__", AgentRegistry.load)
        is not _ORIG_AGENT_REGISTRY_LOAD
    ):
        return AgentRegistry.load(project_path)
    from src.hooks import get_plugins

    resolved = _resolved_project(project_path)
    root = Path(resolved)
    stamp = (
        _file_stamp(root / "agents.yaml"),
        _file_stamp(root / "agents.composed.yaml"),
        _file_stamp(root / "methodology.yaml"),
        _file_stamp(root / "local.yaml"),
        _file_stamp(root / model_registry.REGISTRY_FILE),
        _file_stamp(root / "skills"),
        tuple(id(p) for p in get_plugins()),
    )
    with _registry_cache_lock:
        cached = _REGISTRY_CACHE.get(resolved)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    registry = AgentRegistry.load(project_path)
    with _registry_cache_lock:
        _REGISTRY_CACHE[resolved] = (stamp, registry)
    return registry


#: Stamp-cached ``(modules_table, memory_backend)`` per resolved project path.
_MODULES_CACHE: dict[str, tuple[Any, list[dict[str, Any]], str | None]] = {}
_modules_cache_lock = threading.Lock()


@implements("COM-1025", "REQ-099", "REQ-409", silent=True)
def _modules_and_memory_backend(
    project_path: str | Path,
) -> tuple[list[dict[str, Any]], str | None]:
    """Read modules table and memory backend, cached while local.yaml and plugins stay unchanged."""
    if (
        _modules_mod.modules_table is not _ORIG_MODULES_TABLE
        or _modules_mod.resolve_module_choice is not _ORIG_RESOLVE_MODULE_CHOICE
    ):
        return (
            _modules_mod.modules_table(project_path),
            _modules_mod.resolve_module_choice("memory", project_path),
        )
    from src.hooks import get_plugins

    resolved = _resolved_project(project_path)
    stamp = (
        _file_stamp(Path(resolved) / "local.yaml"),
        tuple(id(p) for p in get_plugins()),
    )
    with _modules_cache_lock:
        cached = _MODULES_CACHE.get(resolved)
        if cached is not None and cached[0] == stamp:
            return [dict(row) for row in cached[1]], cached[2]
    rows = _modules_mod.modules_table(project_path)
    backend = _modules_mod.resolve_module_choice("memory", project_path)
    with _modules_cache_lock:
        _MODULES_CACHE[resolved] = (stamp, [dict(row) for row in rows], backend)
    return rows, backend


#: Held ``agent_stats`` projection older than this is refreshed in the background.
AGENT_STATS_REFRESH_S = 5.0
_held_agent_stats_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_agent_stats_refreshing: set[str] = set()
_agent_stats_lock = threading.Lock()
_agent_stats_first_lock = threading.Lock()


def _read_agent_stats_direct(project_path: str | Path) -> dict[str, Any]:
    try:
        state = load_projection(project_path, "agent_stats")
    except KeyError:
        state = {}
    return state if isinstance(state, dict) else {}


def _measure_agent_stats(project_path: str | Path, key: str) -> dict[str, Any]:
    state = _read_agent_stats_direct(project_path)
    with _agent_stats_lock:
        _held_agent_stats_cache[key] = (time.monotonic(), state)
    return state


def _refresh_agent_stats(project_path: str | Path, key: str) -> None:
    try:
        _measure_agent_stats(project_path, key)
    except Exception:
        _logger.debug(
            "agent_stats background refresh failed for %s", key, exc_info=True
        )
    finally:
        with _agent_stats_lock:
            _agent_stats_refreshing.discard(key)


@implements("COM-378", "REQ-099", "REQ-409", silent=True)
def _held_agent_stats(project_path: str | Path) -> dict[str, Any]:
    """Read ``agent_stats`` without blocking warm ``agent_health`` calls on folds or locks."""
    if (
        math.isinf(_seq_cache.SLOW_BUILD_S)
        or load_projection is not _ORIG_LOAD_PROJECTION
    ):
        return _read_agent_stats_direct(project_path)
    key = _resolved_project(project_path)
    with _agent_stats_lock:
        held = _held_agent_stats_cache.get(key)
        if (
            held is not None
            and time.monotonic() - held[0] >= AGENT_STATS_REFRESH_S
            and key not in _agent_stats_refreshing
        ):
            threading.Thread(
                target=_refresh_agent_stats,
                args=(project_path, key),
                name="agent-stats-refresh",
                daemon=True,
            ).start()
            _agent_stats_refreshing.add(key)
    if held is not None:
        return held[1]
    with _agent_stats_first_lock:
        with _agent_stats_lock:
            held = _held_agent_stats_cache.get(key)
        if held is not None:
            return held[1]
        return _measure_agent_stats(project_path, key)


@implements(
    "COM-955",
    "COM-976",
    "COM-1005",
    "COM-915",
    "COM-954",
    "COM-1072",
    "COM-378",
    "COM-1010",
    "REQ-099",
    "REQ-409",
    "REQ-409.hold_screen_load_budget",
    note=").; projections come from the shared loaded copy; .",
    silent=True,
)
def agent_health(project_path: str | Path) -> dict[str, Any]:
    """Per-agent health snapshot: usage vs. budget, cache hits, and status.

    ``dropped_log_records_last_hour`` maps each process (pid) to its count of
    dropped log records over the last hour, from the counter its heartbeat
    publishes, 0 when none (

    - Counters (``calls``, ``cost_usd``, tokens, ``tasks_done``/``failed``,
      ``delegations_ok``/``failed``, ``last_seen_ts``) come from the
      ``agent_stats`` journal projection.
    - ``suspended_routes`` for an agent's ``llm_profile``: routes whose
      chronologically last ``llm/profile-decision`` event is
      ``suspended``/``skipped_suspended``/``all_suspended`` (a later
      ``resumed``/``used`` event would itself be the last event, clearing
      it) — see :func:`_fold_profile_decisions`.
    - ``paused`` comes from the queue's pause-toggle state
      (``src/mcp/system_tools.py::get_pause_state``), not the registry's
      static ``paused`` field (that one is exposed by ``registry_get``).
    - ``health`` is ``"error"`` if the agent's profile has any suspended
      route or ``cost_ratio >= 1``; ``"warn"`` if ``cost_ratio >= 0.8`` or
      ``calls_ratio >= 0.8`` or ``tasks_failed > tasks_done``; else ``"ok"``.
    - ``stale`` (task 10.1): NOT stale if EITHER ``last_seen_ts`` is within
      the last 30 minutes (the original rule) OR the agent's role has an
      ``agent/heartbeat`` younger than 2 minutes OR a plugin process is
      actively running for that role — see
      :func:`_is_stale_with_liveness`.

    ``gc`` holds the server's per-generation collection counts and time in
    GC (

    ``disk_free_bytes`` is read live. ``largest_log_roots`` (the three largest
    entries under ``logs/``) comes from the measurement the process holds — see
    :func:`_held_largest_log_roots`.

    ``git_objects`` is the latest hourly Ops signal of the ``.git/objects``
    size and ``garbage`` count, ``None`` before the first (
    Free disk, ``.git/objects`` size and the largest log roots:





    (:func:`~src.journal.projections.load_projection`).
    """
    now = datetime.now(UTC)
    storage_health = _storage_health(project_path, now)
    registry = _load_registry_cached(project_path)
    head_ctx = (
        _seq_cache.pin_journal_head(project_path, _AGENT_HEALTH_KINDS)
        if _use_seq_cache_fast_path()
        else contextlib.nullcontext()
    )
    with head_ctx:
        return _agent_health_body(project_path, registry, now, storage_health)


def _agent_health_body(
    project_path: str | Path,
    registry: AgentRegistry,
    now: datetime,
    storage_health: dict[str, Any],
) -> dict[str, Any]:
    config = registry.config

    # ``agent_stats`` is plugin-owned (register_projections()) —
    # without that plugin installed, the key is simply unknown; every
    # agent's counters degrade to zero/None rather than this tool
    # raising. Read through the shared loaded copy (COM-378) and keep
    # warm calls non-blocking (REQ-409).
    stats_state = _held_agent_stats(project_path)
    all_stats = stats_state.get("agents", {}) if isinstance(stats_state, dict) else {}

    last_by_route, last_by_profile = _fold_profile_decisions(project_path)

    suspended_by_profile: dict[str, list[dict[str, Any]]] = {}
    for (profile, route_index), entry in last_by_route.items():
        if entry.get("decision") not in _SUSPENDED_DECISIONS:
            continue
        suspended_by_profile.setdefault(profile, []).append(
            {
                "profile": profile,
                "route_index": route_index,
                "provider": entry.get("provider"),
                "model": entry.get("model"),
                "since_ts": entry.get("ts"),
            }
        )
    for routes in suspended_by_profile.values():
        routes.sort(key=lambda r: (r["route_index"] is None, r["route_index"]))

    pause_state = get_pause_state(str(project_path))
    pause_since = get_pause_since(str(project_path))
    pause_reasons = get_pause_reasons(str(project_path))

    agents: dict[str, Any] = {}
    for key, spec in config.agents.items():
        stats = all_stats.get(key) or {}
        calls = int(stats.get("calls", 0) or 0)
        cost_usd = float(stats.get("cost_usd", 0.0) or 0.0)
        prompt_tokens = int(stats.get("prompt_tokens", 0) or 0)
        cache_read_tokens = int(stats.get("cache_read_tokens", 0) or 0)
        tasks_done = int(stats.get("tasks_done", 0) or 0)
        tasks_failed = int(stats.get("tasks_failed", 0) or 0)
        delegations_ok = int(stats.get("delegations_ok", 0) or 0)
        delegations_failed = int(stats.get("delegations_failed", 0) or 0)
        last_seen_ts = stats.get("last_seen_ts")

        budget_calls = spec.budget.calls
        budget_cost_usd = spec.budget.cost_usd
        calls_ratio = (calls / budget_calls) if budget_calls else None
        cost_ratio = (cost_usd / budget_cost_usd) if budget_cost_usd else None
        cache_hit_ratio = (cache_read_tokens / prompt_tokens) if prompt_tokens else None

        profile = spec.llm_profile
        suspended_routes = suspended_by_profile.get(profile, []) if profile else []
        last_profile_decision = last_by_profile.get(profile) if profile else None

        role = spec.role or key
        paused = bool(
            pause_state.get(f"agent:{role}", False) or pause_state.get("agent:*", False)
        )

        if suspended_routes or (cost_ratio is not None and cost_ratio >= 1):
            health = "error"
        elif (
            (cost_ratio is not None and cost_ratio >= 0.8)
            or (calls_ratio is not None and calls_ratio >= 0.8)
            or (tasks_failed > tasks_done)
        ):
            health = "warn"
        else:
            health = "ok"

        agents[key] = {
            "calls": calls,
            "cost_usd": cost_usd,
            "budget_calls": budget_calls,
            "budget_cost_usd": budget_cost_usd,
            "calls_ratio": calls_ratio,
            "cost_ratio": cost_ratio,
            "cache_hit_ratio": cache_hit_ratio,
            "tasks_done": tasks_done,
            "tasks_failed": tasks_failed,
            "delegations_ok": delegations_ok,
            "delegations_failed": delegations_failed,
            "last_seen_ts": last_seen_ts,
            "paused": paused,
            "paused_since": (pause_since.get(role) or pause_since.get("*"))
            if paused
            else None,
            "paused_reason": (pause_reasons.get(role) or pause_reasons.get("*"))
            if paused
            else None,
            "stale": _is_stale_with_liveness(
                project_path, spec.role, last_seen_ts, now
            ),
            "suspended_routes": suspended_routes,
            "last_profile_decision": last_profile_decision,
            "health": health,
        }

    result: dict[str, Any] = {
        "agents": agents,
        "generated_at": now_ts(),
        "dropped_log_records_last_hour": _dropped_log_records_by_process(
            project_path, now
        ),
    }
    from src.mcp.gc_maintain import gc_stats

    result["gc"] = gc_stats()
    # COM-1005: the latest hourly Ops signal of .git/objects size and garbage.
    if _use_seq_cache_fast_path():
        latest_git_objects = _seq_cache.cached_events_latest(
            project_path, ("ops/git-objects",)
        )
    else:
        git_objects = _native_journal_events(project_path, ("ops/git-objects",))
        latest_git_objects = git_objects[-1] if git_objects else None
    result["git_objects"] = (
        {**latest_git_objects.payload, "ts": latest_git_objects.ts}
        if latest_git_objects is not None
        else None
    )
    # COM-1072: the release retry state, next to the last promotion failure.
    from src.mcp.journal_tools import _release_retry_state

    result["release_retry_state"] = _release_retry_state(project_path)
    # COM-1085: the deterministic-failure share with its target and FIX rounds per plan.
    result["deterministic_failure_share"] = _fold_deterministic_failure_share(
        project_path
    )
    result["disk_free_bytes"] = _disk_free_bytes(project_path)
    result["largest_log_roots"] = _held_largest_log_roots(project_path)
    result["storage"] = storage_health
    result["hosts"] = _hosts_health(project_path)
    result["worker_permits"] = _worker_permits_view(project_path, now)
    result["role_slots"] = _role_slots_view(project_path, now)
    # COM-1025: read-only Modules table and the memory backend in use.
    result["modules"], result["memory_backend"] = _modules_and_memory_backend(
        project_path
    )
    host_load = _host_load()
    if host_load is not None:
        result["host_load"] = host_load
    result["blue_revision"] = _blue_revision_age(project_path, now)
    if (result["blue_revision"].get("age_hours") or 0) > _BLUE_AGE_WARN_HOURS:
        result["warnings"] = [
            f"blue revision is {result['blue_revision']['age_hours']} h old "
            f"(> {_BLUE_AGE_WARN_HOURS} h)"
        ]
    return result


_BLUE_AGE_WARN_HOURS = 12

#: A WAL above this size or a journal write stalled longer raises an incident.
WAL_INCIDENT_BYTES = 256 * 1024 * 1024
JOURNAL_STALL_INCIDENT_S = 60.0

#: Held ``op_events_per_minute`` older than this is refreshed in the background.
OP_EVENTS_RATE_REFRESH_S = 5.0
_held_op_events_rate_cache: dict[str, tuple[float, int]] = {}
_op_events_rate_refreshing: set[str] = set()
_op_events_rate_lock = threading.Lock()
_op_events_rate_first_lock = threading.Lock()


def _read_op_events_per_minute_direct(project_path: str | Path, now: datetime) -> int:
    import sqlite3

    from src.journal.store import count_op_events_since
    from src.runtime_stores import StoreVersionError

    try:
        return count_op_events_since(
            project_path, (now - timedelta(minutes=1)).isoformat()
        )
    except (sqlite3.Error, StoreVersionError):
        return 0


def _measure_op_events_per_minute(
    project_path: str | Path, key: str, now: datetime
) -> int:
    count = _read_op_events_per_minute_direct(project_path, now)
    with _op_events_rate_lock:
        _held_op_events_rate_cache[key] = (time.monotonic(), count)
    return count


def _refresh_op_events_per_minute(project_path: str | Path, key: str) -> None:
    try:
        _measure_op_events_per_minute(project_path, key, datetime.now(UTC))
    except Exception:
        _logger.debug(
            "op_events_per_minute background refresh failed for %s", key, exc_info=True
        )
    finally:
        with _op_events_rate_lock:
            _op_events_rate_refreshing.discard(key)


@implements(
    "COM-1058", "REQ-099", "REQ-409", "REQ-409.hold_screen_load_budget", silent=True
)
def _held_op_events_per_minute(project_path: str | Path, now: datetime) -> int:
    """Read ``op_events_per_minute`` without blocking warm ``agent_health`` calls on WAL contention."""
    global _ORIG_COUNT_OP_EVENTS_SINCE
    from src.journal import store as _store_mod

    if _ORIG_COUNT_OP_EVENTS_SINCE is None:
        _ORIG_COUNT_OP_EVENTS_SINCE = _store_mod.count_op_events_since
    if (
        math.isinf(_seq_cache.SLOW_BUILD_S)
        or _store_mod.count_op_events_since is not _ORIG_COUNT_OP_EVENTS_SINCE
    ):
        return _read_op_events_per_minute_direct(project_path, now)
    key = _resolved_project(project_path)
    with _op_events_rate_lock:
        held = _held_op_events_rate_cache.get(key)
        if (
            held is not None
            and time.monotonic() - held[0] >= OP_EVENTS_RATE_REFRESH_S
            and key not in _op_events_rate_refreshing
        ):
            threading.Thread(
                target=_refresh_op_events_per_minute,
                args=(project_path, key),
                name="op-events-rate-refresh",
                daemon=True,
            ).start()
            _op_events_rate_refreshing.add(key)
    if held is not None:
        return held[1]
    with _op_events_rate_first_lock:
        with _op_events_rate_lock:
            held = _held_op_events_rate_cache.get(key)
        if held is not None:
            return held[1]
        return _measure_op_events_per_minute(project_path, key, now)


@implements("COM-1058", "COM-1063", "REQ-409", silent=True)
def _storage_health(project_path: str | Path, now: datetime) -> dict[str, Any]:
    """Op-event rate, WAL sizes, journal write latency and the last hour's journal
    lock waits, spilled and dropped events; incidents for a WAL above 256 MB
    and a journal write stall above 60 s.



    """
    from src.journal.store import (
        db_path,
        journal_pressure_last_hour,
        journal_write_latency,
        op_db_path,
    )

    def wal_bytes(path: Path) -> int:
        try:
            return path.with_name(path.name + "-wal").stat().st_size
        except OSError:
            return 0

    op_path = op_db_path(project_path)
    # Measured first: the rate read may add the time index and reset the WAL.
    wal = {
        "journal": wal_bytes(db_path(project_path)),
        "op_events": wal_bytes(op_path),
    }
    per_minute = _held_op_events_per_minute(project_path, now)
    latency = journal_write_latency()
    stall_s = max(latency["in_flight_s"], latency["max_s"])
    incidents = []
    if max(wal.values()) > WAL_INCIDENT_BYTES:
        incidents.append("wal-size")
    if stall_s > JOURNAL_STALL_INCIDENT_S:
        incidents.append("journal-write-stall")
    if incidents:
        from src.tracing import emit_op_event

        for cause in incidents:
            emit_op_event(
                "ops/incident",
                "info",
                "ops/incident",
                payload={
                    "cause_key": cause,
                    "wal_bytes": wal,
                    "journal_write_stall_s": round(stall_s, 3),
                },
                project_path=project_path,
                element_id="COM-1058",
                operation="storage_health",
                delivery=True,
                outcome="ok",
            )
    return {
        "op_events_per_minute": per_minute,
        "wal_bytes": wal,
        "journal_write_latency_s": latency,
        "journal_last_hour": journal_pressure_last_hour(),
        "incidents": incidents,
    }


#: More permit timeouts per minute than this raise an incident.
PERMIT_TIMEOUT_INCIDENT_PER_MINUTE = 20

#: Incremental fold for non-held worker/permit-timeout timestamps per resolved project:
#: ``(seen_seq, sorted_timestamps)``.
_PERMIT_TIMEOUT_FOLDS: dict[str, tuple[int, list[str]]] = {}


@implements("COM-1057", "REQ-409", silent=True)
def _worker_permits_view(project_path: str | Path, now: datetime) -> dict[str, Any]:
    """Permit holders (role, unit, held since) and the permit timeout rate
    over the last minute; above 20 per minute an incident is journalled.


    """
    from src.task_data.worker_permit import current_permit_holders

    cutoff = (now - timedelta(minutes=1)).isoformat()
    if _use_seq_cache_fast_path():
        key = _resolved_project(project_path)
        with _FOLD_LOCK:
            seen, sorted_ts = _PERMIT_TIMEOUT_FOLDS.get(key, (0, []))
        max_seq, tail = _seq_cache.cached_events_tail(
            project_path, ("worker/permit-timeout",), seen
        )
        if max_seq == 0:
            if seen:
                with _FOLD_LOCK:
                    _PERMIT_TIMEOUT_FOLDS.pop(key, None)
            sorted_ts = []
        else:
            if max_seq < seen:
                seen, sorted_ts = 0, []
                max_seq, tail = _seq_cache.cached_events_tail(
                    project_path, ("worker/permit-timeout",), 0
                )
            if tail:
                sorted_ts = list(sorted_ts)
                for ev in tail:
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    if not (ev.payload or {}).get("held"):
                        bisect.insort(sorted_ts, ev.ts)
                with _FOLD_LOCK:
                    _PERMIT_TIMEOUT_FOLDS[key] = (seen, sorted_ts)
        rate = len(sorted_ts) - bisect.bisect_left(sorted_ts, cutoff)
    else:
        events = _native_policy_read(
            _worker_permits_view,
            _selected_read__worker_permits_view,
            "events",
            project_path,
            ("worker/permit-timeout",),
            context=locals(),
        )
        if (
            _native_policy_read is _ORIG_NATIVE_POLICY_READ
            and len(events) > 32
            and getattr(events[-1], "seq", None) is not None
        ):
            key = _resolved_project(project_path)
            with _FOLD_LOCK:
                seen, sorted_ts = _PERMIT_TIMEOUT_FOLDS.get(key, (0, []))
            if events[-1].seq < seen:
                seen, sorted_ts = 0, []
            if events[-1].seq > seen:
                sorted_ts = list(sorted_ts)
                for ev in _new_tail(events, seen):
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    if not (ev.payload or {}).get("held"):
                        bisect.insort(sorted_ts, ev.ts)
                with _FOLD_LOCK:
                    _PERMIT_TIMEOUT_FOLDS[key] = (seen, sorted_ts)
            rate = len(sorted_ts) - bisect.bisect_left(sorted_ts, cutoff)
        else:
            rate = sum(
                1
                for ev in events
                if ev.ts >= cutoff and not (ev.payload or {}).get("held")
            )
    incident = rate > PERMIT_TIMEOUT_INCIDENT_PER_MINUTE
    if incident:
        from src.tracing import emit_op_event

        emit_op_event(
            "ops/incident",
            "info",
            "ops/incident",
            payload={
                "cause_key": "worker-permit-timeout-rate",
                "timeouts_per_minute": rate,
                "threshold": PERMIT_TIMEOUT_INCIDENT_PER_MINUTE,
            },
            project_path=project_path,
            element_id="COM-1057",
            operation="worker_permits_view",
            delivery=True,
            outcome="ok",
        )
    return {
        "holders": current_permit_holders(),
        "timeouts_per_minute": rate,
        "incident": incident,
    }


#: A role queue above this many tasks for ``ROLE_QUEUE_INCIDENT_MINUTES``
#: while another role idles raises one incident.
ROLE_QUEUE_INCIDENT_TASKS = 10
ROLE_QUEUE_INCIDENT_MINUTES = 15

#: ``(project, role)`` -> when its queue first went above the threshold, and
#: the pairs whose incident was already journalled for the current overrun.
_QUEUE_OVER_SINCE: dict[tuple[str, str], datetime] = {}
_QUEUE_INCIDENT_RAISED: set[tuple[str, str]] = set()

#: Incremental fold for role slot events per resolved project:
#: ``(seen_seq, {role: {"configured": ..., "effective": ...}})``.
_ROLE_SLOTS_FOLDS: dict[str, tuple[int, dict[str, dict[str, Any]]]] = {}


def _role_queue_entries(
    project_path: str | Path, roles: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """``{role: queue entries}`` from the delivery extension, ``{}`` when unavailable."""
    if not roles:
        return {}
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from src.extensions.registry import get_extension

    try:
        found = get_extension("delivery").role_queue_entries(project_path, roles)
        if asyncio.iscoroutine(found):
            with ThreadPoolExecutor(max_workers=1) as pool:
                found = pool.submit(asyncio.run, found).result(timeout=10)
    except Exception:
        return {}
    return found if isinstance(found, dict) else {}


_ORIG_ROLE_QUEUE_ENTRIES = _role_queue_entries

#: Held role queue snapshot older than this is refreshed in the background.
ROLE_QUEUE_REFRESH_S = 5.0
_held_role_queue_cache: dict[
    tuple[str, tuple[str, ...]], tuple[float, dict[str, list[dict[str, Any]]]]
] = {}
_role_queue_refreshing: set[tuple[str, tuple[str, ...]]] = set()
_role_queue_lock = threading.Lock()
_role_queue_first_lock = threading.Lock()


def _measure_role_queue(
    project_path: str | Path,
    key: tuple[str, tuple[str, ...]],
    roles: list[str],
) -> dict[str, list[dict[str, Any]]]:
    entries = _role_queue_entries(project_path, roles)
    with _role_queue_lock:
        _held_role_queue_cache[key] = (time.monotonic(), entries)
    return entries


def _refresh_role_queue(
    project_path: str | Path,
    key: tuple[str, tuple[str, ...]],
    roles: list[str],
) -> None:
    try:
        _measure_role_queue(project_path, key, roles)
    except Exception:
        _logger.debug("role_queue background refresh failed for %s", key, exc_info=True)
    finally:
        with _role_queue_lock:
            _role_queue_refreshing.discard(key)


@implements("COM-595", "COM-1131", "REQ-099", "REQ-409", silent=True)
def _held_role_queue_entries(
    project_path: str | Path, roles: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """Role queue entries from the held snapshot, refreshing expired ones off-thread."""
    if not roles:
        return {}
    if _role_queue_entries is not _ORIG_ROLE_QUEUE_ENTRIES:
        return _role_queue_entries(project_path, roles)
    key = (_resolved_project(project_path), tuple(roles))
    with _role_queue_lock:
        held = _held_role_queue_cache.get(key)
        if (
            held is not None
            and time.monotonic() - held[0] >= ROLE_QUEUE_REFRESH_S
            and key not in _role_queue_refreshing
        ):
            threading.Thread(
                target=_refresh_role_queue,
                args=(project_path, key, list(roles)),
                name="role-queue-refresh",
                daemon=True,
            ).start()
            _role_queue_refreshing.add(key)
    if held is not None:
        return held[1]
    with _role_queue_first_lock:
        with _role_queue_lock:
            held = _held_role_queue_cache.get(key)
        if held is not None:
            return held[1]
        return _measure_role_queue(project_path, key, roles)


@implements("COM-595", "COM-1131", "REQ-409", silent=True)
def _role_slots_view(project_path: str | Path, now: datetime) -> dict[str, Any]:
    """Per role: slots ``configured``/``effective``/``busy`` and ``queue_depth``.

    ``configured`` and ``effective`` are the newest ``delivery/workers-slots-
    started`` / ``-capped`` journal values, ``busy`` the claimed and
    ``queue_depth`` the undelivered queue entries. One ``ops/incident``
    (``role-queue-backlog``) is journalled when a role's queue stays above 10
    tasks for 15 minutes while another role has a free slot and an empty queue.



    """
    project = _resolved_project(project_path)
    slot_kinds = ("delivery/workers-slots-started", "delivery/workers-slots-capped")
    if _use_seq_cache_fast_path():
        with _FOLD_LOCK:
            seen, base_roles = _ROLE_SLOTS_FOLDS.get(project, (0, {}))
        max_seq, tail = _seq_cache.cached_events_tail(project_path, slot_kinds, seen)
        if max_seq == 0:
            if seen:
                with _FOLD_LOCK:
                    _ROLE_SLOTS_FOLDS.pop(project, None)
            roles: dict[str, dict[str, Any]] = {}
        else:
            if max_seq < seen:
                seen, base_roles = 0, {}
                max_seq, tail = _seq_cache.cached_events_tail(
                    project_path, slot_kinds, 0
                )
            if tail:
                base_roles = {r: dict(row) for r, row in base_roles.items()}
                for ev in tail:
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    payload = ev.payload or {}
                    role = payload.get("role")
                    if not role:
                        continue
                    row = base_roles.setdefault(str(role), {})
                    configured = payload.get("configured_slots")
                    row["configured"] = configured
                    capped = ev.kind.endswith("capped")
                    row["effective"] = (
                        payload.get("effective_slots") if capped else configured
                    )
                with _FOLD_LOCK:
                    _ROLE_SLOTS_FOLDS[project] = (seen, base_roles)
            roles = {r: dict(row) for r, row in base_roles.items()}
    else:
        slot_events = _native_journal_events(project_path, slot_kinds)
        if (
            _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            and slot_events
            and getattr(slot_events[-1], "seq", None) is not None
        ):
            with _FOLD_LOCK:
                seen, base_roles = _ROLE_SLOTS_FOLDS.get(project, (0, {}))
            if slot_events[-1].seq < seen:
                seen, base_roles = 0, {}
            if slot_events[-1].seq > seen:
                base_roles = {r: dict(row) for r, row in base_roles.items()}
                for ev in _new_tail(slot_events, seen):
                    if ev.seq <= seen:
                        continue
                    seen = ev.seq
                    payload = ev.payload or {}
                    role = payload.get("role")
                    if not role:
                        continue
                    row = base_roles.setdefault(str(role), {})
                    configured = payload.get("configured_slots")
                    row["configured"] = configured
                    capped = ev.kind.endswith("capped")
                    row["effective"] = (
                        payload.get("effective_slots") if capped else configured
                    )
                with _FOLD_LOCK:
                    _ROLE_SLOTS_FOLDS[project] = (seen, base_roles)
            roles = {r: dict(row) for r, row in base_roles.items()}
        else:
            if (
                not slot_events
                and _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            ):
                with _FOLD_LOCK:
                    _ROLE_SLOTS_FOLDS.pop(project, None)
            roles = {}
            for ev in slot_events:
                payload = ev.payload or {}
                role = payload.get("role")
                if not role:
                    continue
                row = roles.setdefault(str(role), {})
                configured = payload.get("configured_slots")
                row["configured"] = configured
                capped = ev.kind.endswith("capped")
                row["effective"] = (
                    payload.get("effective_slots") if capped else configured
                )
    entries = _held_role_queue_entries(project_path, sorted(roles))
    for role, row in roles.items():
        rows = entries.get(role) or []
        row["busy"] = sum(1 for e in rows if e.get("status") == "claimed")
        row["queue_depth"] = sum(1 for e in rows if e.get("status") != "claimed")

    def idle(row: dict[str, Any]) -> bool:
        return row["queue_depth"] == 0 and row["busy"] < (row.get("effective") or 0)

    incidents: list[str] = []
    for role, row in roles.items():
        key = (project, role)
        if row["queue_depth"] <= ROLE_QUEUE_INCIDENT_TASKS:
            _QUEUE_OVER_SINCE.pop(key, None)
            _QUEUE_INCIDENT_RAISED.discard(key)
            continue
        since = _QUEUE_OVER_SINCE.setdefault(key, now)
        if (
            now - since >= timedelta(minutes=ROLE_QUEUE_INCIDENT_MINUTES)
            and key not in _QUEUE_INCIDENT_RAISED
            and any(idle(o) for r, o in roles.items() if r != role)
        ):
            from src.tracing import emit_op_event

            _QUEUE_INCIDENT_RAISED.add(key)
            incidents.append(role)
            emit_op_event(
                "ops/incident",
                "info",
                "ops/incident",
                payload={
                    "cause_key": "role-queue-backlog",
                    "incident": "SRC-128",
                    "role": role,
                    "queue_depth": row["queue_depth"],
                    "threshold": ROLE_QUEUE_INCIDENT_TASKS,
                    "minutes": ROLE_QUEUE_INCIDENT_MINUTES,
                },
                project_path=project_path,
                element_id="COM-595",
                operation="role_slots_view",
                delivery=True,
                outcome="ok",
            )
    return {"roles": roles, "incidents": incidents}


@implements("COM-1021", "COM-1037", "REQ-409", silent=True)
def _blue_revision_age(project_path: str | Path, now: datetime) -> dict[str, Any]:
    """The blue revision and its age in hours since its last promotion.

    The promotion time is the ``at`` of the newest
    ``delivery/blue-revision-promoted`` entry; ``None`` values when the blue
    copy was never promoted. ``agent_health`` warns above 12 h.



    """
    last_failure = _last_promotion_failure(project_path)
    if _use_seq_cache_fast_path():
        latest = _seq_cache.cached_events_latest(
            project_path, ("delivery/blue-revision-promoted",)
        )
    else:
        events = _native_journal_events(
            project_path, ("delivery/blue-revision-promoted",)
        )
        latest = events[-1] if events else None
    if latest is None:
        return {
            "revision": None,
            "promoted_at": None,
            "age_hours": None,
            "last_failure": last_failure,
        }
    payload = latest.payload or {}
    promoted_at = payload.get("at") or latest.ts
    age_hours = None
    try:
        ts = datetime.fromisoformat(str(promoted_at).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        age_hours = round((now - ts).total_seconds() / 3600, 2)
    except ValueError:
        pass
    return {
        "revision": payload.get("to_revision") or payload.get("revision"),
        "promoted_at": promoted_at,
        "age_hours": age_hours,
        "last_failure": last_failure,
    }


@implements("COM-1037", "REQ-409", silent=True)
def _last_promotion_failure(project_path: str | Path) -> dict[str, Any] | None:
    """The newest ``delivery/blue-promotion-failed`` event, or ``None``."""
    if _use_seq_cache_fast_path():
        latest = _seq_cache.cached_events_latest(
            project_path, ("delivery/blue-promotion-failed",)
        )
    else:
        events = _native_journal_events(
            project_path, ("delivery/blue-promotion-failed",)
        )
        latest = events[-1] if events else None
    if latest is None:
        return None
    payload = latest.payload or {}
    return {
        "at": latest.ts,
        "reason": payload.get("reason"),
        "revision": payload.get("revision"),
        "detail": payload.get("detail"),
    }


def _probe_url(url: Any) -> dict[str, Any]:
    """One HTTP GET probe of ``url``: ``{"url", "ok", "status", "error"}``."""
    import urllib.error
    import urllib.request

    if not url:
        return {"url": None, "ok": False, "status": None, "error": "no url declared"}
    try:
        with urllib.request.urlopen(str(url), timeout=3) as resp:  # noqa: S310
            status = int(resp.status)
        return {"url": url, "ok": status < 400, "status": status, "error": None}
    except urllib.error.HTTPError as exc:
        return {"url": url, "ok": exc.code < 400, "status": exc.code, "error": str(exc)}
    except (OSError, ValueError) as exc:
        return {"url": url, "ok": False, "status": None, "error": str(exc)}


def _probe_address(address: Any) -> dict[str, Any]:
    """One ssh reachability probe of a remote stand ``address`` (user@host)."""
    if not address:
        return {"address": None, "ok": True, "error": None}
    try:
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=3",
                str(address),
                "true",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"address": address, "ok": False, "error": str(exc)}
    err = proc.stderr.strip() or None
    return {
        "address": address,
        "ok": proc.returncode == 0,
        "error": None if proc.returncode == 0 else err,
    }


_VERSIONS_COMMAND = "node --version 2>/dev/null; python3 --version 2>/dev/null; true"
_LOCAL_VERSIONS: dict[str, str | None] | None = None


@implements("REQ-124")
def _host_versions(address: Any) -> dict[str, str | None]:
    """node/python versions on the host: over ssh for a remote stand
    ``address``, on this machine otherwise (read once per process).


    """
    global _LOCAL_VERSIONS
    if not address and _LOCAL_VERSIONS is not None:
        return _LOCAL_VERSIONS
    argv = (
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=3",
            str(address),
            _VERSIONS_COMMAND,
        ]
        if address
        else ["sh", "-c", _VERSIONS_COMMAND]
    )
    try:
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    versions: dict[str, str | None] = {"node": None, "python": None}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("v"):
            versions["node"] = line[1:]
        elif line.startswith("Python "):
            versions["python"] = line.split(" ", 1)[1]
    if not address:
        _LOCAL_VERSIONS = versions
    return versions


#: Held host probes older than this are refreshed in the background.
HOST_PROBES_REFRESH_S = 60.0
#: ``(project, host_id, base_url, mcp_url, address)`` ->
#: ``(time.monotonic(), probe_callables, (base, mcp, remote, versions))``.
_held_host_probes_cache: dict[
    tuple[Path, str, Any, Any, Any],
    tuple[
        float,
        tuple[Any, Any, Any],
        tuple[
            dict[str, Any],
            dict[str, Any],
            dict[str, Any],
            dict[str, str | None],
        ],
    ],
] = {}
_host_probes_refreshing: set[tuple[Path, str, Any, Any, Any]] = set()
_host_probes_lock = threading.Lock()
_host_probes_first_lock = threading.Lock()


def _measure_host_probes(
    key: tuple[Path, str, Any, Any, Any],
    base_url: Any,
    mcp_url: Any,
    address: Any,
    probes: tuple[Any, Any, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str | None]]:
    """Run HTTP/SSH host probes and hold their result."""
    url_fn, addr_fn, ver_fn = probes
    result = (
        url_fn(base_url),
        url_fn(mcp_url),
        addr_fn(address),
        ver_fn(address),
    )
    with _host_probes_lock:
        _held_host_probes_cache[key] = (time.monotonic(), probes, result)
    return result


def _refresh_host_probes(
    key: tuple[Path, str, Any, Any, Any],
    base_url: Any,
    mcp_url: Any,
    address: Any,
    probes: tuple[Any, Any, Any],
) -> None:
    try:
        _measure_host_probes(key, base_url, mcp_url, address, probes)
    finally:
        with _host_probes_lock:
            _host_probes_refreshing.discard(key)


@implements("REQ-099", "REQ-113", "REQ-124")
def _held_host_probes(
    project_path: str | Path,
    host_id: str,
    base_url: Any,
    mcp_url: Any,
    address: Any,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str | None]]:
    """Host liveness and version probes from the measurements this process holds.

    Only a call that finds nothing held (or sees swapped probe callables in
    tests) runs HTTP/SSH probes synchronously. Once the held probes are
    :data:`HOST_PROBES_REFRESH_S` old, a call still answers them immediately
    and starts one background thread to probe again.
    """
    key = (Path(_resolved_project(project_path)), host_id, base_url, mcp_url, address)
    probes = (_probe_url, _probe_address, _host_versions)
    with _host_probes_lock:
        held = _held_host_probes_cache.get(key)
        if held is not None and held[1] != probes:
            held = None
        if (
            held is not None
            and time.monotonic() - held[0] >= HOST_PROBES_REFRESH_S
            and key not in _host_probes_refreshing
        ):
            threading.Thread(
                target=_refresh_host_probes,
                args=(key, base_url, mcp_url, address, probes),
                name="host-probes-refresh",
                daemon=True,
            ).start()
            _host_probes_refreshing.add(key)
    if held is not None:
        base, mcp, remote, versions = held[2]
    else:
        with _host_probes_first_lock:
            with _host_probes_lock:
                held = _held_host_probes_cache.get(key)
                if held is not None and held[1] != probes:
                    held = None
            base, mcp, remote, versions = (
                held[2]
                if held is not None
                else _measure_host_probes(key, base_url, mcp_url, address, probes)
            )
    return dict(base), dict(mcp), dict(remote), dict(versions)


#: Incremental folds for ``_hosts_health`` per resolved project path.
_DEPLOY_FOLDS: dict[str, tuple[int, dict[str, Any], dict[str, int]]] = {}
_CRITERION_FOLDS: dict[str, tuple[int, dict[str, list[str]]]] = {}
#: Resolved project -> (weakref(storage), summary_generation, host summaries).
_HOST_SUMMARIES_CACHE: dict[str, tuple[Any, tuple[int, int, int, int], list[Any]]] = {}
_host_summaries_lock = threading.Lock()


@implements("REQ-099", "REQ-409", "REQ-409.hold_screen_load_budget", silent=True)
def _cached_host_summaries(project: str, storage: Any) -> list[Any]:
    """Host element summaries, reused O(1) while FilesystemStorage's held index is unchanged."""
    global _ORIG_FS_LIST_ALL
    from src.storage.filesystem import FilesystemStorage

    if _ORIG_FS_LIST_ALL is None:
        _ORIG_FS_LIST_ALL = FilesystemStorage.list_all
    if (
        isinstance(storage, FilesystemStorage)
        and "list_all" not in storage.__dict__
        and FilesystemStorage.list_all is _ORIG_FS_LIST_ALL
    ):
        gen = storage.summary_generation()
        with _host_summaries_lock:
            cached = _HOST_SUMMARIES_CACHE.get(project)
            if cached is not None and cached[0]() is storage and cached[1] == gen:
                return cached[2]
        found = [s for s in storage.list_all() if s.element_type == "host"]
        with _host_summaries_lock:
            _HOST_SUMMARIES_CACHE[project] = (weakref.ref(storage), gen, found)
        return found
    return [s for s in storage.list_all() if s.element_type == "host"]


@implements(
    "REQ-112",
    "REQ-113",
    "REQ-124",
    "REQ-099",
    "COM-2877",
    "REQ-409",
    note="consecutive failed deploys per host; a success resets.; criteria started on a host and not finished yet.",
    silent=True,
)
def _hosts_health(project_path: str | Path) -> list[dict[str, Any]]:
    """Every HOST-* with its ports, current revision and separate probes.

    A failed probe marks the host not live and ``failing_urls`` names it.

    Per host: reachable, tool versions, last deploy and the criteria
    running on it.




    """
    from src.config.methodology import host_attr
    from src.storage.filesystem import shared_storage

    storage = shared_storage(Path(project_path), refresh=False)
    storage.refresh_in_background()
    hosts: list[dict[str, Any]] = []
    project = _resolved_project(project_path)

    deploy_kinds = ("host/deployed", "deploy/failed")
    if _use_seq_cache_fast_path():
        with _FOLD_LOCK:
            d_seen, last_deploy, failed_deploys = _DEPLOY_FOLDS.get(
                project, (0, {}, {})
            )
        d_max, d_tail = _seq_cache.cached_events_tail(
            project_path, deploy_kinds, d_seen
        )
        if d_max == 0:
            if d_seen:
                with _FOLD_LOCK:
                    _DEPLOY_FOLDS.pop(project, None)
            last_deploy, failed_deploys = {}, {}
        else:
            if d_max < d_seen:
                d_seen, last_deploy, failed_deploys = 0, {}, {}
                d_max, d_tail = _seq_cache.cached_events_tail(
                    project_path, deploy_kinds, 0
                )
            if d_tail:
                last_deploy = dict(last_deploy)
                failed_deploys = dict(failed_deploys)
                for ev in d_tail:
                    if ev.seq <= d_seen:
                        continue
                    d_seen = ev.seq
                    payload = ev.payload or {}
                    host_id = str(payload.get("host"))
                    if ev.kind == "deploy/failed":
                        failed_deploys[host_id] = failed_deploys.get(host_id, 0) + 1
                        continue
                    failed_deploys[host_id] = 0
                    last_deploy[host_id] = {
                        "commit": payload.get("commit"),
                        "deployed_at": payload.get("deployed_at") or ev.ts,
                    }
                with _FOLD_LOCK:
                    _DEPLOY_FOLDS[project] = (d_seen, last_deploy, failed_deploys)
    else:
        deploy_events = _native_journal_events(project_path, deploy_kinds)
        if (
            _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            and deploy_events
            and getattr(deploy_events[-1], "seq", None) is not None
        ):
            with _FOLD_LOCK:
                d_seen, last_deploy, failed_deploys = _DEPLOY_FOLDS.get(
                    project, (0, {}, {})
                )
            if deploy_events[-1].seq < d_seen:
                d_seen, last_deploy, failed_deploys = 0, {}, {}
            if deploy_events[-1].seq > d_seen:
                last_deploy = dict(last_deploy)
                failed_deploys = dict(failed_deploys)
                for ev in _new_tail(deploy_events, d_seen):
                    if ev.seq <= d_seen:
                        continue
                    d_seen = ev.seq
                    payload = ev.payload or {}
                    host_id = str(payload.get("host"))
                    if ev.kind == "deploy/failed":
                        failed_deploys[host_id] = failed_deploys.get(host_id, 0) + 1
                        continue
                    failed_deploys[host_id] = 0
                    last_deploy[host_id] = {
                        "commit": payload.get("commit"),
                        "deployed_at": payload.get("deployed_at") or ev.ts,
                    }
                with _FOLD_LOCK:
                    _DEPLOY_FOLDS[project] = (d_seen, last_deploy, failed_deploys)
        else:
            if (
                not deploy_events
                and _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            ):
                with _FOLD_LOCK:
                    _DEPLOY_FOLDS.pop(project, None)
            last_deploy = {}
            failed_deploys = {}
            for ev in deploy_events:
                payload = ev.payload or {}
                host_id = str(payload.get("host"))
                if ev.kind == "deploy/failed":
                    failed_deploys[host_id] = failed_deploys.get(host_id, 0) + 1
                    continue
                failed_deploys[host_id] = 0
                last_deploy[host_id] = {
                    "commit": payload.get("commit"),
                    "deployed_at": payload.get("deployed_at") or ev.ts,
                }

    crit_kinds = ("verify/criterion-started", "verify/criterion-finished")
    if _use_seq_cache_fast_path():
        with _FOLD_LOCK:
            c_seen, running = _CRITERION_FOLDS.get(project, (0, {}))
        c_max, c_tail = _seq_cache.cached_events_tail(project_path, crit_kinds, c_seen)
        if c_max == 0:
            if c_seen:
                with _FOLD_LOCK:
                    _CRITERION_FOLDS.pop(project, None)
            running = {}
        else:
            if c_max < c_seen:
                c_seen, running = 0, {}
                c_max, c_tail = _seq_cache.cached_events_tail(
                    project_path, crit_kinds, 0
                )
            if c_tail:
                running = dict(running)
                copied_hosts: set[str] = set()
                for ev in c_tail:
                    if ev.seq <= c_seen:
                        continue
                    c_seen = ev.seq
                    payload = ev.payload or {}
                    host_id = str(payload.get("host"))
                    if host_id not in copied_hosts:
                        running[host_id] = list(running.get(host_id, ()))
                        copied_hosts.add(host_id)
                    refs = running[host_id]
                    ref = str(payload.get("ref"))
                    if ev.kind == "verify/criterion-started":
                        refs.append(ref)
                    elif ref in refs:
                        refs.remove(ref)
                with _FOLD_LOCK:
                    _CRITERION_FOLDS[project] = (c_seen, running)
    else:
        crit_events = _native_journal_events(project_path, crit_kinds)
        if (
            _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            and crit_events
            and getattr(crit_events[-1], "seq", None) is not None
        ):
            with _FOLD_LOCK:
                c_seen, running = _CRITERION_FOLDS.get(project, (0, {}))
            if crit_events[-1].seq < c_seen:
                c_seen, running = 0, {}
            if crit_events[-1].seq > c_seen:
                running = dict(running)
                copied_hosts = set()
                for ev in _new_tail(crit_events, c_seen):
                    if ev.seq <= c_seen:
                        continue
                    c_seen = ev.seq
                    payload = ev.payload or {}
                    host_id = str(payload.get("host"))
                    if host_id not in copied_hosts:
                        running[host_id] = list(running.get(host_id, ()))
                        copied_hosts.add(host_id)
                    refs = running[host_id]
                    ref = str(payload.get("ref"))
                    if ev.kind == "verify/criterion-started":
                        refs.append(ref)
                    elif ref in refs:
                        refs.remove(ref)
                with _FOLD_LOCK:
                    _CRITERION_FOLDS[project] = (c_seen, running)
        else:
            if (
                not crit_events
                and _native_journal_events is _ORIG_NATIVE_JOURNAL_EVENTS
            ):
                with _FOLD_LOCK:
                    _CRITERION_FOLDS.pop(project, None)
            running = {}
            for ev in crit_events:
                payload = ev.payload or {}
                refs = running.setdefault(str(payload.get("host")), [])
                ref = str(payload.get("ref"))
                if ev.kind == "verify/criterion-started":
                    refs.append(ref)
                elif ref in refs:
                    refs.remove(ref)
    for summary in _cached_host_summaries(project, storage):
        attrs = summary.attributes or {}
        base, mcp, remote, versions = _held_host_probes(
            project_path,
            summary.id,
            attrs.get(host_attr("base_url")),
            attrs.get(host_attr("mcp_url")),
            attrs.get(host_attr("address")),
        )
        hosts.append(
            {
                "id": summary.id,
                "reachable": remote["ok"] and base["ok"] and mcp["ok"],
                "address_probe": remote,
                "versions": versions,
                "last_deploy": last_deploy.get(summary.id),
                "running_criteria": list(running.get(summary.id, ())),
                "ui_port": attrs.get(host_attr("ui_port")),
                "mcp_port": attrs.get(host_attr("mcp_port")),
                "current_revision": attrs.get(host_attr("current_revision")),
                "deploy_failed": failed_deploys.get(summary.id, 0) > 0,
                "consecutive_failed_deploys": failed_deploys.get(summary.id, 0),
                "base_url_probe": base,
                "mcp_url_probe": mcp,
                "live": base["ok"] and mcp["ok"] and remote["ok"],
                "failing_urls": [p["url"] or "" for p in (base, mcp) if not p["ok"]],
            }
        )
    return hosts


def _disk_free_bytes(project_path: str | Path) -> int | None:
    """Free bytes on the volume holding the project, or None if unreadable."""
    try:
        return shutil.disk_usage(project_path).free
    except OSError:
        return None


def _tree_size(root: Path) -> int:
    """Total size in bytes of the regular files under ``root``."""
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total


def _largest_log_roots(
    project_path: str | Path, limit: int = 3
) -> list[dict[str, Any]]:
    """The ``limit`` largest entries directly under ``<project>/logs``.

    Each is ``{"path": "logs/<name>", "size_bytes": n}``, largest first.
    """
    logs = Path(project_path) / "logs"
    try:
        children = list(logs.iterdir())
    except OSError:
        return []
    sized: list[dict[str, Any]] = [
        {
            "path": f"logs/{child.name}",
            "size_bytes": _tree_size(child)
            if child.is_dir()
            else child.lstat().st_size,
        }
        for child in children
    ]
    sized.sort(key=lambda r: r["size_bytes"], reverse=True)
    return sized[:limit]


#: Held log root sizes older than this are measured again in the background.
LOG_ROOTS_REFRESH_S = 300.0
#: Project -> (``time.monotonic()`` of the measurement, its largest log roots).
_held_log_roots: dict[Path, tuple[float, list[dict[str, Any]]]] = {}
_log_roots_refreshing: set[Path] = set()
_log_roots_lock = threading.Lock()
#: Serialises first measurements, so concurrent first calls walk once.
_log_roots_first_lock = threading.Lock()


def _measure_log_roots(project: Path) -> list[dict[str, Any]]:
    """Walk the project's log tree and hold the result."""
    roots = _largest_log_roots(project)
    with _log_roots_lock:
        _held_log_roots[project] = (time.monotonic(), roots)
    return roots


def _refresh_log_roots(project: Path) -> None:
    try:
        _measure_log_roots(project)
    finally:
        with _log_roots_lock:
            _log_roots_refreshing.discard(project)


@implements(
    "COM-1010", note="held log root sizes; no caller waits to re-measure.", silent=True
)
def _held_largest_log_roots(project_path: str | Path) -> list[dict[str, Any]]:
    """The largest log roots from the measurement this process holds.

    Only a call that finds nothing held walks the log tree itself. Once the
    held sizes are :data:`LOG_ROOTS_REFRESH_S` old, a call still answers them
    and starts one background thread that measures again.
    """
    project = Path(_resolved_project(project_path))
    with _log_roots_lock:
        held = _held_log_roots.get(project)
        if (
            held is not None
            and time.monotonic() - held[0] >= LOG_ROOTS_REFRESH_S
            and project not in _log_roots_refreshing
        ):
            threading.Thread(
                target=_refresh_log_roots,
                args=(project,),
                name="log-roots-refresh",
                daemon=True,
            ).start()
            _log_roots_refreshing.add(project)
    if held is not None:
        roots = held[1]
    else:
        with _log_roots_first_lock:
            held = _held_log_roots.get(project)
            roots = held[1] if held else _measure_log_roots(project)
    return [dict(root) for root in roots]


def _optional_projection(project_path: str | Path, key: str) -> dict[str, Any]:
    """A plugin-owned projection's state, or ``{}`` when no plugin registers it."""
    try:
        state = load_projection(project_path, key)
    except KeyError:
        return {}
    return state if isinstance(state, dict) else {}


_HEARTBEAT_SILENCE_SECONDS = 600
_AGENT_HEARTBEAT_FRESH_SECONDS = 120
_ENGINE_HEARTBEAT_FRESH_SECONDS = 300


@implements("REQ-190", note="the chip's since time comes from the current run.")
def _engine_run_times(project_path: str | Path) -> dict[str, str | None]:
    """When the current engine run started and when it last beat.

    The run is the newest series of ``engine/heartbeat`` events whose
    ``cycle`` keeps growing; a cycle that does not grow marks a restart, so
    sweeps of an earlier run never count toward the current one. Beats are
    taken in time order, each spilled beat once: a drained spill can store an
    older beat (or a second copy of one) after newer ones (COM-1146).


    """
    by_id: dict[object, tuple[datetime, Any]] = {}
    for ev in _native_journal_events(project_path, ("engine/heartbeat",)):
        try:
            beat = datetime.fromisoformat(str(ev.ts).replace("Z", "+00:00"))
        except ValueError:
            continue
        beat = beat if beat.tzinfo else beat.replace(tzinfo=UTC)
        by_id.setdefault((ev.payload or {}).get("spill_id") or ev.seq, (beat, ev))
    beats = [ev for _, ev in sorted(by_id.values(), key=lambda item: item[0])]
    if not beats:
        return {"engine_since": None, "engine_last_heartbeat": None}
    since = beats[-1]
    for ev in reversed(beats[:-1]):
        later = (since.payload or {}).get("cycle")
        cycle = (ev.payload or {}).get("cycle")
        if not isinstance(later, int) or not isinstance(cycle, int) or cycle >= later:
            break
        since = ev
    return {"engine_since": str(since.ts), "engine_last_heartbeat": str(beats[-1].ts)}


@implements(
    "WID-102",
    "WID-091",
    "COM-941",
    "COM-1113",
    "COM-1383",
    "COM-1854",
    "COM-1855",
    "COM-2266",
    "REQ-190",
    "COM-921",
    "COM-2621",
    note="preserve the cause instead of presenting a pause as a stop.; the newest beat by time, not the last one stored.; a task failed at the provider and not re-queued; .",
)
def pipeline_status(project_path: str | Path) -> dict[str, Any]:
    """Light pipeline status for the header indicator.

    One small answer with every fact the indicator's states use: whether the
    engine runs, per-role ``working``/``stopped``, whether a pool account is
    parked, which roles have no usable account and whether the stand is stale.
    Reads only the shared loaded projections (:func:`load_projection`) and the
    registry config — it never calls ``agent_health``, ``pool_records_get`` or
    ``economy_get`` and folds no journal events itself.

    ``last_restart`` is set when the newest server start followed a failed
    health probe (reason, probe, failures) —




    ``roles_without_heartbeat`` lists running roles silent for 10 minutes or
    more, each with ``age_seconds`` of its last heartbeat (COM-1383).






    """
    registry = AgentRegistry.load(project_path)
    stats = _optional_projection(project_path, "agent_stats").get("agents", {})
    pause_state = get_pause_state(str(project_path))
    now = datetime.now(UTC)

    # Worker events are keyed by the role (e.g. tester), while registry
    # agents may have unrelated IDs (e.g. qa). A live idle worker also has
    # heartbeats without any recent model call or completed task.
    last_beat: dict[str, datetime] = {}
    for ev in _native_policy_read(
        pipeline_status,
        _selected_read_pipeline_status,
        "events",
        project_path,
        ("agent/heartbeat",),
        context=locals(),
    ):
        role = (ev.payload or {}).get("role")
        if not role:
            continue
        try:
            beat = datetime.fromisoformat(str(ev.ts).replace("Z", "+00:00"))
        except ValueError:
            continue
        beat = beat if beat.tzinfo else beat.replace(tzinfo=UTC)
        if beat > last_beat.get(str(role), datetime.min.replace(tzinfo=UTC)):
            last_beat[str(role)] = beat

    roles: dict[str, str] = {}

    pause_since = get_pause_since(str(project_path))
    pause_reasons = get_pause_reasons(str(project_path))
    paused_names = {
        key.removeprefix("agent:")
        for key, paused in pause_state.items()
        if key.startswith("agent:") and key != "agent:*" and paused
    }
    if pause_state.get("agent:*", False):
        paused_names.update(
            str(spec.role or key) for key, spec in registry.config.agents.items()
        )
    paused_roles: dict[str, str] = {}
    for role in sorted(paused_names):
        since = pause_since.get(role) or pause_since.get("*")
        reason = pause_reasons.get(role) or pause_reasons.get("*")
        base = reason or "the agent pause toggle is on"
        paused_roles[role] = base + (f" since {since}" if since else "")
    no_account: dict[str, str] = {}
    for key, spec in registry.config.agents.items():
        role = str(getattr(spec, "role", None) or key)
        last_seen = (stats.get(role) or stats.get(key) or {}).get("last_seen_ts")
        role_beat = last_beat.get(role)
        alive = (
            role_beat is not None
            and (now - role_beat).total_seconds() < _AGENT_HEARTBEAT_FRESH_SECONDS
        )
        paused = role in paused_roles
        roles[key] = (
            "working"
            if not paused and (alive or not _is_stale(last_seen, now))
            else "stopped"
        )

    pool = _optional_projection(project_path, "pool_records")
    records = pool.get("records", [])
    records = list(records.values()) if isinstance(records, dict) else records
    parked = False
    states: dict[str, dict[str, str]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        state = "free"
        if rec.get("enabled") is False or rec.get("status") == "disabled":
            state = "disabled"
        until = rec.get("disabled_until")
        if until:
            try:
                end = datetime.fromisoformat(str(until).replace("Z", "+00:00"))
            except ValueError:
                end = None
            if end is not None:
                if end.tzinfo is None:
                    end = end.replace(tzinfo=UTC)
                if end > now:
                    parked = True
                    if state == "free":
                        state = f"parked until {until}"
        account = str(rec.get("account_id") or rec.get("id") or "?")
        states.setdefault(str(rec.get("provider") or ""), {})[account] = state

    # COM-1113: a role is listed only when its model cannot be resolved or
    # every pool account of its provider is parked/disabled.
    role_llm = getattr(registry.config, "role_llm", None)
    configured_roles = set(getattr(role_llm, "profiles", None) or ())
    for key, spec in registry.config.agents.items():
        role = getattr(spec, "role", None) or key
        # Skip inactive built-in default template agents (e.g. analytic-1,
        # analytic-2, vscode-copilot) that are neither running nor configured
        # in local.yaml/agents.yaml.
        if (
            getattr(spec, "source", None) == "default"
            and roles.get(key) != "working"
            and role not in configured_roles
        ):
            continue
        try:
            provider = registry.resolve_role_llm(role).provider
        except Exception as exc:  # resolve fails / allowed_roles excludes the role
            no_account[key] = f"model not resolvable: {exc}"
            continue
        accounts = states.get(provider, {})
        if accounts and all(v != "free" for v in accounts.values()):
            detail = ", ".join(f"{a}: {v}" for a, v in accounts.items())
            no_account[key] = f"pool parked for provider {provider}: {detail}"

    # Running roles whose newest agent/heartbeat is 10 min or more old.
    without_heartbeat: list[dict[str, Any]] = []
    for key, state in roles.items():
        role_beat = last_beat.get(
            str(getattr(registry.config.agents[key], "role", None) or key)
        )
        if state != "working" or role_beat is None:
            continue
        age = (now - role_beat).total_seconds()
        if age >= _HEARTBEAT_SILENCE_SECONDS:
            without_heartbeat.append({"role": key, "age_seconds": int(age)})

    stand = _optional_projection(project_path, "stand")
    last_restart: dict[str, Any] | None = None
    try:
        from src.mcp.restart import LAST_RESTART_PATH

        raw = json.loads(
            (Path(project_path) / LAST_RESTART_PATH).read_text(encoding="utf-8")
        )
        if isinstance(raw, dict) and raw.get("reason") == "health_probe_failed":
            last_restart = {
                k: raw.get(k) for k in ("reason", "probe", "failures", "started_at")
            }
    except Exception:
        last_restart = None
    from src.mcp.restart import report_pipeline_lifecycle

    lifecycle = report_pipeline_lifecycle(project_path)
    starting_since: int | None = None
    if lifecycle.get("state") != "running":
        try:
            from src.mcp.restart import STARTING_PATH

            raw = json.loads(
                (Path(project_path) / STARTING_PATH).read_text(encoding="utf-8")
            )
            if isinstance(raw, dict) and isinstance(raw.get("since_seconds"), int):
                starting_since = raw["since_seconds"]
        except Exception:
            starting_since = None
    # COM-941: the control server marks the execution loop down after 2
    # missed heartbeats; the indicator then reads stopped.
    loop_down_path = Path(project_path) / ".spec-editor" / "loop_down.json"
    loop_down: dict[str, Any] | None = None
    try:
        raw = json.loads(loop_down_path.read_text(encoding="utf-8"))
        loop_down = raw if isinstance(raw, dict) else None
    except Exception:
        loop_down = None
    # Engine liveness is its own fact. Recent role work is neither required
    # (the engine may be idle) nor sufficient (the engine may have exited).

    engine_run = _engine_run_times(project_path)
    engine_running = False
    if engine_run["engine_last_heartbeat"]:
        beat = datetime.fromisoformat(
            engine_run["engine_last_heartbeat"].replace("Z", "+00:00")
        )
        beat = beat if beat.tzinfo else beat.replace(tzinfo=UTC)
        engine_running = (now - beat).total_seconds() < _ENGINE_HEARTBEAT_FRESH_SECONDS
    if loop_down is not None and engine_running:
        marker_ts = str(loop_down.get("ts") or loop_down.get("last_heartbeat") or "")
        engine_since = str(engine_run.get("engine_since") or "")
        if marker_ts and engine_since and engine_since > marker_ts:
            old_pid = loop_down.get("pid")
            loop_down = None
            pid_alive = False
            if isinstance(old_pid, int) and old_pid > 0:
                try:
                    import os

                    os.kill(old_pid, 0)
                    pid_alive = True
                except OSError:
                    pid_alive = False
            if not pid_alive:
                try:
                    loop_down_path.unlink(missing_ok=True)
                except OSError:
                    pass
    # COM-1383: silent roles put the indicator in attention and name them.
    attention_line = (
        "No heartbeat: "
        + ", ".join(
            f"{r['role']} ({r['age_seconds'] // 60} min)" for r in without_heartbeat
        )
        if without_heartbeat
        else ""
    )

    # holds an open question; the indicator needs attention, never idle.
    from src.agents.questions import QuestionList

    provider_failures = [
        {
            "task_id": q.source,
            "role": q.context.get("role"),
            "failure_class": q.context.get("failure_class"),
            "question_id": q.id,
        }
        for q in QuestionList(Path(project_path)).open_questions()
        if q.context.get("incident") == "provider_failure"
    ]
    if provider_failures:
        line = "Provider failure: " + ", ".join(
            str(f["task_id"]) for f in provider_failures
        )
        attention_line = f"{attention_line}; {line}" if attention_line else line
    return {
        "attention": bool(without_heartbeat or provider_failures),
        "attention_line": attention_line,
        "provider_failures": provider_failures,
        "last_restart": last_restart,
        "starting_since": starting_since,
        # COM-2621: lifecycle state and the running warm-up step.
        "lifecycle": report_pipeline_lifecycle(project_path),
        "execution_loop_down": loop_down,
        "engine_running": loop_down is None and engine_running,
        **engine_run,
        "roles": roles,
        "paused_roles": paused_roles,
        "pool_parked": parked,
        "roles_without_account": list(no_account),
        "roles_without_account_reasons": no_account,
        # COM-2568: roles whose readiness probe failed get no tasks.
        "roles_not_ready": _roles_not_ready(project_path),
        "roles_without_heartbeat": without_heartbeat,
        "stand_stale": stand.get("stale") is True,
        "generated_at": now_ts(),
    }


@implements("COM-2568")
def _roles_not_ready(project_path: str | Path) -> dict[str, str]:
    from src.providers.role_readiness import roles_not_ready

    return roles_not_ready(Path(project_path))


def pipeline_status_schema() -> dict[str, Any]:
    return {
        "name": "pipeline_status",
        "description": (
            "[Registry] Light pipeline status for the header indicator: "
            "engine_running, per-role working/stopped, paused_roles with reasons, pool_parked, "
            "roles_without_account, stand_stale. Read-only; answers from the "
            "shared projections, none of agent_health/pool_records_get/economy_get."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"project_path": _PROJECT_PATH_PROPERTY},
            "required": ["project_path"],
        },
    }


def agent_health_schema() -> dict[str, Any]:
    return {
        "name": "agent_health",
        "description": (
            "[Registry] Per-agent health snapshot: LLM call/cost counters vs. "
            "budget (calls_ratio, cost_ratio), cache_hit_ratio, task/delegation "
            "outcomes, staleness (last_seen_ts > 30min AND no recent heartbeat "
            "AND no in-server worker running), suspended LLM-profile routes, "
            "and an overall ok/warn/error health level. "
            "Read-only; folded from the agent_stats journal projection and "
            "llm/profile-decision events."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": _PROJECT_PATH_PROPERTY,
            },
            "required": ["project_path"],
        },
    }


def _invalidate_health_caches(resolved_project: str | None, key: str | None) -> None:
    """Drop agent_health incremental folds and held caches on seq_cache.invalidate()."""
    if key is None:
        with _FOLD_LOCK:
            for fold_map in (
                _PROFILE_FOLDS,
                _FAILURE_SHARE_FOLDS,
                _DROPPED_LOG_FOLDS,
                _PERMIT_TIMEOUT_FOLDS,
                _DEPLOY_FOLDS,
                _CRITERION_FOLDS,
                _ROLE_SLOTS_FOLDS,
            ):
                if resolved_project is None:
                    fold_map.clear()
                else:
                    fold_map.pop(resolved_project, None)
        with _registry_cache_lock:
            if resolved_project is None:
                _REGISTRY_CACHE.clear()
            else:
                _REGISTRY_CACHE.pop(resolved_project, None)
        with _modules_cache_lock:
            if resolved_project is None:
                _MODULES_CACHE.clear()
            else:
                _MODULES_CACHE.pop(resolved_project, None)
        with _role_queue_lock:
            if resolved_project is None:
                _held_role_queue_cache.clear()
            else:
                for rk in [
                    k for k in _held_role_queue_cache if k[0] == resolved_project
                ]:
                    del _held_role_queue_cache[rk]
        with _host_summaries_lock:
            if resolved_project is None:
                _HOST_SUMMARIES_CACHE.clear()
            else:
                _HOST_SUMMARIES_CACHE.pop(resolved_project, None)
        with _op_events_rate_lock:
            if resolved_project is None:
                _held_op_events_rate_cache.clear()
            else:
                _held_op_events_rate_cache.pop(resolved_project, None)
    if key is None or key == "projection:agent_stats":
        with _agent_stats_lock:
            if resolved_project is None:
                _held_agent_stats_cache.clear()
            else:
                _held_agent_stats_cache.pop(resolved_project, None)


_seq_cache.register_invalidation_listener(_invalidate_health_caches)


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _fold_profile_decisions,
    "2beabcaf7ad003e40048fcb0aa0fbb8570d1f11a6d307e75f90fe8ebd6f74044",
    "f21c523f1adadf00d2cec1c83b14dfbd33e12a105d915ac0a0bd6db812720b36",
)
_native_source_policy(
    dropped_log_kinds_by_process,
    "e68198993882ac905d54956c054045280eaadddd6ed3d4fc6e9bd6143392e48f",
    "0c603eae20ee77d46d567d185bec928cf65891c910e5e6fa0624d28a09428b7e",
)
_native_source_policy(
    _dropped_log_records_by_process,
    "8bf51c49ddb81b61526d9484f2729b887107aa996e37b63322348a257808485d",
    "f8e584184df7df7de80ba47ea8e0be7cadab6f23913afcfe9164feaf2ff77e0d",
)
_native_source_policy(
    agent_health,
    "46ad64977979f12aa83b510cb0122a879f80a4d3130201a0489871f81300900f",
    "5159ea67d196de9db6c0291f6264e2e79e1106ecc1e7430929591fca61dabf04",
)
_native_source_policy(
    _role_slots_view,
    "e0caba919e14dc801ad25595738aa508bd1a85ee70988da505af0f13179e630d",
    "1eaca2f6027f917866a4982e6db0a7b4cce460ad12e381d468ad1944ad0d8aa6",
)
_native_source_policy(
    _blue_revision_age,
    "35108f218c3a5812df2b2481a4ea023bd4b9f5e7fac4d6b11527e2eea75345b8",
    "af70d4ac743655cda289fb507f6308578b34949d98d7aaad2fd8f6dd61da9342",
)
_native_source_policy(
    _last_promotion_failure,
    "72a4878eb7bece2531f3034d361917bdc426daa873ca0df9195a15e854db5bea",
    "cd7cd7218ede80927c9bb7a4a5adff63371539364008154be4808c1f6cdbe103",
)
_native_source_policy(
    _hosts_health,
    "170feb1a4da3a11d49565a4e23507bc7a900485e5dca8d1070cc6819ace6f8ac",
    "e033966996a2dc53a027512abea9ebefa9f986410b873a4f45a64aec77ac4ab2",
)
_native_source_policy(
    pipeline_status,
    "66eb51a95ef1f8ad63dd70d60fc7c7344172e2297a92dbeb669e641957864123",
    "6980cf6eb628e7ba0ff2e6078c1b5b8dca81ea29b94769eb576f1a0c36cd84fb",
)
_native_source_policy(
    _worker_permits_view,
    "2e9d16acc96c898c49b644a09483bd29eeccf891c1c1208994aba20fe18c0c14",
    "f67b2d0cc67f55a3b0930d8085fa429f1e237d6b2d8a3d698ec7cc9caf87d717",
)


# Source-owned selected reads; the public reference body above remains authoritative.
def _selected_read_dropped_log_kinds_by_process(root, kinds, *, context):

    field = f = lambda path: {"field": path}
    either = lambda *values: {"or": list(values)}
    text = t = lambda path: {"str": either(field(path), "")}
    equals = eq = lambda left, right: {"eq": [left, right]}
    TASK_ID = text("payload.task_id")
    view = _native_answer_snapshot(root, kinds)
    rows = view.answer(
        op="latest",
        keys=[f("payload.pid")],
        filter={
            "and": [
                {"ge": [f("ts"), context["cutoff"]]},
                {"has": [f("payload"), "dropped_kinds_last_hour"]},
            ]
        },
    )
    return view.events(rows)


def _selected_read__dropped_log_records_by_process(root, kinds, *, context):

    field = f = lambda path: {"field": path}
    either = lambda *values: {"or": list(values)}
    text = t = lambda path: {"str": either(field(path), "")}
    equals = eq = lambda left, right: {"eq": [left, right]}
    TASK_ID = text("payload.task_id")
    view = _native_answer_snapshot(root, kinds)
    rows = view.answer(
        op="latest",
        keys=[f("payload.pid")],
        filter={
            "and": [
                {"ge": [f("ts"), context["cutoff"]]},
                {"has": [f("payload"), "dropped_log_records_last_hour"]},
            ]
        },
    )
    return view.events(rows)


def _selected_read_pipeline_status(root, kinds, *, context):

    field = f = lambda path: {"field": path}
    either = lambda *values: {"or": list(values)}
    text = t = lambda path: {"str": either(field(path), "")}
    equals = eq = lambda left, right: {"eq": [left, right]}
    TASK_ID = text("payload.task_id")
    view = _native_answer_snapshot(root, kinds)
    time = {"timestamp": f("ts")}
    valid = {"not": {"eq": [time, None]}}
    recipe = dict(op="latest", filter=valid)
    if tuple(kinds) == ("agent/heartbeat",):
        recipe.update(
            op="max",
            keys=[f("payload.role")],
            filter={"and": [f("payload.role"), valid]},
            order=time,
        )
    return view.events(view.answer(**recipe))


def _selected_read__worker_permits_view(root, kinds, *, context):

    field = f = lambda path: {"field": path}
    either = lambda *values: {"or": list(values)}
    text = t = lambda path: {"str": either(field(path), "")}
    equals = eq = lambda left, right: {"eq": [left, right]}
    TASK_ID = text("payload.task_id")
    view = _native_answer_snapshot(root, kinds)
    return view.events(
        view.answer(
            filter={
                "and": [
                    {"ge": [f("ts"), context["cutoff"]]},
                    {"not": f("payload.held")},
                ]
            }
        )
    )
