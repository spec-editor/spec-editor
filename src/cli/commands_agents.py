"""CLI: ``spec-editor agents`` — status, start, stop and slots of the roles.

Thin wrappers over the system commands ``agents_status_read`` and the worker/slot
operations (``worker_start``, ``worker_stop``,
``worker_set_slots``); the CLI counts and decides nothing itself::

    spec-editor agents status [--json]
    spec-editor agents start [--role R]
    spec-editor agents stop [--cut] [--force] [--dry-run] [--role R]
    spec-editor agents restart [--timeout S]
    spec-editor agents slots
    spec-editor agents slots set [--persist/--no-persist] R=N [R=N ...]
    spec-editor agents slots set [--persist/--no-persist] R N









"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from src.cli.commands import cli
from src.cli.mcp_wait import stop_command, wait_for_project_mcp
from src.cli.options import dry_run_option, json_output_option, yes_option
from src.cli.reengineer_scope import (
    REENGINEER_SCOPE_HELP,
    SCREEN_DIRS,
    describe_reengineer_scope,
    is_expo_project,
    is_screen_file,
)
from src.providers.factory import NoPoolAccountError
from src.tracing import implements, implements_module

implements_module(
    "COM-591",
    "COM-592",
    "COM-593",
    "COM-594",
    "COM-595",
    "COM-773",
    "COM-1749",
    "COM-2451",
    "COM-2985",
    "COM-2993",
    "COM-3115",
    "COM-3115.launch_se_server_control_contour",
    "COM-3118",
    "COM-3118.launch_se_loop_execution_contour",
)


console = Console()

_path_option = click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)


def _call(command: str, path: str, **args: Any) -> dict[str, Any]:
    """Run one system command; never raises — a failure is an error dict."""
    from src.mcp.system_tools import handle_system_command

    arguments = {
        "command": command,
        "project_path": str(Path(path).resolve()),
        **{k: v for k, v in args.items() if v is not None},
    }
    try:
        result = handle_system_command(arguments)
    except Exception as exc:
        return {"status": "error", "message": str(exc)}
    return result if isinstance(result, dict) else {"status": "ok", "result": result}


@implements("COM-2729", "COM-2730")
def check_model_pool(path: str) -> tuple[Any, Any] | None:
    """The ``llm.models`` records of the project and those the pool rejects.


    ``None`` for an installation without the pool, and for the oss profile with
    no plugin.
    """
    from src.agents.open_core_analysis import oss_without_plugin

    # The pool belongs to a plugin: the core asks for its names at call time and
    # never imports the plugin package (COM-637).
    from src.extensions.symbols import plugin_symbol

    if oss_without_plugin():
        return None
    try:
        ModelPool = plugin_symbol("provider_pipeline.model_pool", "ModelPool")
        load_model_registry = plugin_symbol(
            "provider_pipeline.model_registry", "load_model_registry"
        )
    except ImportError:
        return None
    try:
        entries = load_model_registry(Path(path).resolve())
        rejected = ModelPool(entries).unusable() if entries else ()
    except Exception as exc:
        raise click.ClickException(f"Cannot check the model pool: {exc}") from exc
    return entries, rejected


@implements("COM-2730.fail_on_pool_rejection", "COM-2875")
class NoModelAccountError(click.ClickException, NoPoolAccountError):
    """The pool preflight refused: one plain line, under any click command."""


@implements("COM-2730", "COM-2730.fail_on_pool_rejection")
@implements("COM-2875")
def require_usable_model_pool(path: str, *, core_only: bool = False) -> None:
    """End the command at once when the pool has no usable ``llm.models`` record.


    No record, or every record rejected: says in one line that no model account
    is set up, gives each rejection reason with the repair it names (e.g.
    ``login_undeclared`` and the ``login:`` line to add), names
    ``spec-editor account setup`` and exits 1. An installation without the pool is let through, as is the oss
    profile with no plugin: its sources wait for a provider (COM-2391).

    ``core_only`` (reengineer with the core alone) asks ``provider_configured``
    instead, in every profile, and prints one line when there is no account.
    """
    if core_only:
        from src.agents.open_core_analysis import provider_configured

        if provider_configured(str(Path(path).resolve())):
            return
        click.echo(
            "No model account is set up; set one up with: "
            "spec-editor account setup ALIAS --provider claude-code"
        )
        raise SystemExit(1)
    state = check_model_pool(path)
    if state is None:
        return
    entries, rejected = state
    if entries and len(rejected) < len(entries):
        return
    from src.providers.factory import configured_local_endpoints

    if configured_local_endpoints(Path(path).resolve()):
        return
    reason = (
        "the model pool rejects every record of llm.models"
        if entries
        else "llm.models holds no record"
    )
    if rejected:
        reason += f" ({'; '.join(one.message() for one in rejected)})"
    message = (
        f"No model account is set up: {reason}. No account is usable; add one "
        "with: spec-editor account setup ALIAS --provider claude-code"
    )
    raise NoModelAccountError(" ".join(message.split()))


@implements("COM-1704")
def _require_reengineer_agent(path: str) -> None:
    """Exit 1 before queueing when agents.yaml has no agent of the reengineer skill.


    A project without an agents.yaml uses the defaults and is let through.
    """
    import yaml

    agents_file = Path(path).resolve() / "agents.yaml"
    if not agents_file.is_file():
        return
    try:
        data = yaml.safe_load(agents_file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        data = {}
    if not (isinstance(data, dict) and data.get("version") == 2):
        return  # any other schema is refused by the loader at start
    agents = data.get("agents")
    for record in (agents or {}).values() if isinstance(agents, dict) else ():
        if (
            isinstance(record, dict)
            and "reengineer" in (record.get("role"), record.get("role_ref"))
            and isinstance(record.get("skills"), list)
            and "reengineer" in record["skills"]
        ):
            return
    click.echo(
        f"No agent of the reengineer skill in {agents_file.name}; "
        "repair with: spec-editor init"
    )
    raise SystemExit(1)


@implements("COM-2744.guard_reengineer_methodology", "COM-2744")
def _require_writable_methodology(path: str) -> None:
    """Exit 1 before queueing when the methodology lacks an element or relationship type of the template."""
    from src.config.methodology import refuse_reengineer_methodology

    refusal = refuse_reengineer_methodology(Path(path).resolve())
    if refusal:
        click.echo(refusal)
        raise SystemExit(1)


_POLL_SECONDS = 2.0

# Distinct from 1 (command failure) and 2 (click usage error).
PLUGIN_MISSING_EXIT = 69
PLUGIN_MISSING_NOTICE = (
    "Agent commands need the commercial plugin (spec-editor.com); it is not installed."
)
_PLUGIN_COMMANDS = (
    "worker_start",
    "worker_stop",
    "worker_restart",
    "agents_status_read",
    "enqueue_task",
)


@implements("DSC-037", "COM-2016")
def commercial_plugin_present() -> bool:
    """True when a plugin defines every system command the agents group calls."""
    from src.mcp.system_tools import _get_plugin_system_commands

    try:
        return all(c in _get_plugin_system_commands() for c in _PLUGIN_COMMANDS)
    except Exception:
        return False


@implements("COM-2815", "COM-2652")
def agent_runtime_present() -> bool:
    """True when an installed plugin registers the ``worker_start`` system command."""
    from src.mcp.system_tools import _get_plugin_system_commands

    try:
        return "worker_start" in _get_plugin_system_commands()
    except Exception:
        return False


@implements(
    "COM-2822",
    "COM-1704",
    "COM-384.classify_module_ownership",
    "COM-2815.run_reengineer_in_process",
    "COM-2967",
    note="the coverage line",
    silent=True,
)
def _reengineer_in_process(
    code_dir: str,
    phases: list[str],
    path: str,
    as_json: bool,
    deep: bool = False,
    ci_threshold: float | None = None,
    add_markers: bool = False,
    changed_files: Collection[str] | None = None,
) -> None:
    """Run reengineer with the core alone in the foreground; Ctrl-C ends it.

    Exits 0 when done, 2 when partial, 1 when failed or interrupted. What was
    written stays in the model.

    """
    import asyncio

    from src.agents.open_core_analysis import (
        provider_analyst,
        run_incremental_reengineer,
        run_open_core_reengineer,
        select_reengineer_phase_provider,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.storage.filesystem import shared_storage

    project = Path(path).resolve()
    storage = shared_storage(project)
    before = {e.id for e in storage.list_all() if e.aspect != "sources"}

    async def analyst(name: str, context: dict) -> dict:
        # built on the first call: a folder with no code needs no model
        provider = select_reengineer_phase_provider(
            str(project), str(context.get("phase") or "")
        )
        return await provider_analyst(provider)(name, context)

    try:
        with system_caller(project):
            if changed_files is not None:
                coro = run_incremental_reengineer(
                    storage,
                    load_methodology(project / "methodology.yaml"),
                    Path(code_dir).resolve(),
                    analyst,
                    str(project),
                    changed_files,
                    tuple(phases),
                    lambda line: click.echo(line, err=as_json),
                    ci_threshold=ci_threshold,
                    add_markers=add_markers,
                )
            else:
                coro = run_open_core_reengineer(
                    storage,
                    load_methodology(project / "methodology.yaml"),
                    Path(code_dir).resolve(),
                    analyst,
                    str(project),
                    tuple(phases),
                    lambda line: click.echo(line, err=as_json),
                    ci_threshold=ci_threshold,
                    add_markers=add_markers,
                )
            result = asyncio.run(coro)
    except KeyboardInterrupt:
        added = len(
            {e.id for e in storage.list_all() if e.aspect != "sources"} - before
        )
        result = {
            "status": "interrupted",
            "message": f"interrupted: {added} elements added by this run stay in "
            "the model; run `spec-editor reengineer` again to add to it.",
        }
    status = result["status"]
    if status == "partial":
        # a partial run with nothing left to count still names a next pass
        hint = reengineer_next_command(
            code_dir, path, deep, result.get("end_reason"), ci_threshold
        )
        result = {**result, "next": result.get("next") or hint}
    closes = _closes_reengineer(status, result.get("end_reason")) and (
        ci_threshold is not None
    )
    extra_quality: dict[str, Any] | None = None
    extra_quality_diff: dict[str, Any] | None = None
    if status in ("ok", "partial") and (as_json or not closes):
        from src.agents.reengineer_coverage import (
            compute_reengineer_quality,
            journal_reengineer_quality,
            record_and_diff_reengineer_quality,
        )
        from src.storage.queries import load_all_elements

        extra_quality = compute_reengineer_quality(code_dir, load_all_elements(storage))
        journal_reengineer_quality(path, extra_quality)
        extra_quality_diff = record_and_diff_reengineer_quality(path, extra_quality)[
            "diff"
        ]
        if as_json:
            result = {
                **result,
                "quality": extra_quality,
                "quality_diff": extra_quality_diff,
            }
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False))
    else:
        if result.get("message"):
            click.echo(result["message"])
        if "written" in result:
            click.echo(
                f"elements added: {len(result['written'])}, "
                f"merged: {len(result['merged'])}"
            )
            per_aspect = ", ".join(f"{k} {v}" for k, v in result["per_aspect"].items())
            click.echo(f"elements written per aspect: {per_aspect or 'none'}")
        if "coverage" in result:
            # of the plugin summary (COM-2654).
            coverage = _coverage_text(result["coverage"]) or "n/a"
            click.echo(f"coverage (modelled/found): {coverage}")
            click.echo(f"passes: {result['passes']}; end: {result['end_reason']}")
        if extra_quality is not None:
            from src.agents.reengineer_coverage import format_reengineer_quality_lines

            for line in format_reengineer_quality_lines(
                extra_quality, indent="", diff=extra_quality_diff
            ):
                click.echo(line)
        if status == "partial":
            click.echo(f"next: {result['next']}")
        if closes and ci_threshold is not None:
            print_reengineer_closing(code_dir, path, ci_threshold)
    if status == "partial":
        raise SystemExit(PARTIAL_EXIT_CODE)
    if status != "ok":
        raise SystemExit(1)


@implements("COM-2451")
def _open_core_mode() -> bool:
    """True under the oss profile with no plugin: the open-core analyst roles are served."""
    return (
        os.environ.get("SPEC_EDITOR_PROFILE", "").strip() == "oss"
        and not commercial_plugin_present()
    )


def _open_core_roles(
    path: str, enabled: bool | None, role: str | None = None
) -> dict[str, Any]:
    from src.agents.open_core_analysis import list_open_core_roles, set_open_core_roles

    project = str(Path(path).resolve())
    if enabled is None:
        return list_open_core_roles(project)
    return set_open_core_roles(project, enabled, role)


def _require_plugin() -> None:
    """One line and a distinct exit code when the commercial plugin is absent."""
    if not commercial_plugin_present():
        click.echo(PLUGIN_MISSING_NOTICE)
        raise SystemExit(PLUGIN_MISSING_EXIT)


_all_option = click.option(
    "--all", "all_projects", is_flag=True, help="Every project of the installation"
)


def _resolve_target_path(path: str) -> Path:
    """Resolve ``path``; when omitted (``"."``), walk upward to the enclosing project root."""
    if path == ".":
        from src.config.engine import find_project_root

        found = find_project_root(Path.cwd())
        if found is not None:
            return found
    return Path(path).resolve()


def _paths(path: str, all_projects: bool) -> list[str]:
    """Project paths an action covers: ``-p``, or every registered project (``--all``)."""
    if not all_projects:
        return [str(_resolve_target_path(path))]
    from src.config.project_registry import scope_records

    return [r["path"] for r in scope_records(path, True).values() if r.get("path")]


def _journal_intervention(path: str, action: str, **detail: Any) -> None:
    """Operator actions go through the dispatcher's installation journal (KPI of interventions)."""
    from src.dispatcher_journal import InstallationJournal

    InstallationJournal(Path(path).resolve()).record_intervention(action, **detail)


def _finish(result: dict[str, Any], as_json: bool = False) -> None:
    failed = result.get("status") == "error"
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False, default=str))
    elif failed:
        console.print(f"[red]{result.get('message', 'error')}[/red]")
    else:
        console.print(json.dumps(result, ensure_ascii=False, default=str))
    if failed:
        raise SystemExit(1)


def _roles_of(status: dict[str, Any]) -> dict[str, Any]:
    roles = status.get("roles") or {}
    if isinstance(roles, list):
        return {str(r.get("role", i)): r for i, r in enumerate(roles)}
    return roles


def _slot_cell(info: Any) -> str:
    if not isinstance(info, dict):
        return "-"
    slots = info.get("slots")
    if isinstance(slots, dict):
        return f"{slots.get('busy', 0)}/{slots.get('total', 0)}"
    return "-" if slots is None else str(slots)


def _origin_cell(info: Any) -> str:
    """Where a role's slot count comes from, and the downgrade when it is capped."""
    if not isinstance(info, dict) or not info.get("slots_origin"):
        return "-"
    cell = str(info["slots_origin"])
    down = info.get("slots_downgrade")
    if isinstance(down, dict):
        cell += f" (downgraded {down.get('from')} -> {down.get('to')})"
    return cell


def _permit_cell(pool: Any) -> str:
    """Worker permit pool as ``held/total`` (``-`` when the status has none)."""
    if isinstance(pool, dict):
        return f"{pool.get('held', 0)}/{pool.get('total', 0)}"
    return "-" if pool is None else str(pool)


@implements("COM-1748", "COM-591", note="delivery_status nests the role/loop report.")
def _print_status(status: dict[str, Any]) -> None:

    status = status.get("agents") or status
    process = status.get("execution_loop")
    if process:
        console.print(
            f"execution loop: pid={process['pid']} parent={process['parent_pid']} "
            f"revision={process['revision']}"
        )
        console.print(f"heartbeat age={process['heartbeat_age_seconds']}s")
    for name in ("contours", "loops"):
        for key, val in (status.get(name) or {}).items():
            if isinstance(val, list):
                val = bool(val) and all(
                    v.get("available", True) for v in val if isinstance(v, dict)
                )
            state = (
                val.get("state", val.get("available")) if isinstance(val, dict) else val
            )
            addr = (
                val.get("url") or val.get("address")
                if isinstance(val, dict) and state
                else None
            )
            log_path = (
                val.get("log_path") or val.get("log")
                if isinstance(val, dict) and not state
                else None
            )
            line = f"{key}: {state or 'unavailable'}"
            if addr:
                line = f"{line} ({addr})"
            elif log_path:
                line = f"{line} (log: {log_path})"
            console.print(line, soft_wrap=True, markup=False)
    table = Table(title="Roles")
    for col in ("role", "state", "slots", "origin", "in progress", "queued"):
        table.add_column(col)
    for role, info in _roles_of(status).items():
        info = info if isinstance(info, dict) else {}
        table.add_row(
            role,
            str(info.get("state", "unavailable")),
            _slot_cell(info),
            _origin_cell(info),
            str(info.get("in_progress", info.get("running", "-"))),
            str(info.get("queued", "-")),
        )
    console.print(table)


_installation_option = click.option(
    "--installation",
    is_flag=True,
    help="Act on the installation dispatcher instead of one project's processes",
)


@cli.group(name="agents")
def agents_group() -> None:
    """Contours, roles and slots of the delivery loop."""


@agents_group.command(name="status")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@_installation_option
@_path_option
@_all_option
@implements("COM-591")
def agents_status(
    as_json: bool, installation: bool, path: str, all_projects: bool
) -> None:
    """Show contours, roles, slots busy/total and tasks (agents_status_read, a fast read).

    ``--installation`` shows the installation dispatcher instead; with ``--all``
    it prints every registry project's engine, loop, journal and health figures.
    """
    resolved = _resolve_target_path(path)
    resolved_str = str(resolved)
    if installation:
        from src.cli.commands_dispatcher import show_dispatcher, show_project_figures

        if all_projects:
            show_project_figures(resolved, as_json)
            return
        show_dispatcher(resolved)
        return
    if _open_core_mode():
        result = _open_core_roles(resolved_str, None)
        if as_json:
            _finish(result, True)
        else:
            _print_status(result)
            if "count" in result:
                console.print(f"running roles: {result['count']}")
        return
    _require_plugin()
    if all_projects:
        results = {p: _call("agents_status_read", p) for p in _paths(path, True)}
        if as_json:
            click.echo(json.dumps(results, ensure_ascii=False, default=str))
            return
        for proj, res in results.items():
            console.print(f"[bold]{proj}[/bold]")
            _print_status(res) if res.get("status") != "error" else console.print(
                f"[red]{res.get('message', 'error')}[/red]"
            )
        return
    result = _call("agents_status_read", resolved_str)
    if as_json or result.get("status") == "error":
        _finish(result, as_json)
        return
    _print_status(result)


def _configured_roles_read_only(project: Path) -> list[str]:
    """Read role names from ``agents.yaml`` without writing or mutating state."""
    import yaml

    agents_file = project / "agents.yaml"
    if not agents_file.is_file():
        return []
    try:
        data = yaml.safe_load(agents_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, dict):
        return []
    return sorted(str(name) for name in agents)


@implements("COM-600")
def _dry_run_open_core_start(
    path: str, all_projects: bool, role: str | None
) -> dict[str, Any]:
    """Preview ``agents start --dry-run`` under the open-core profile without writing files."""
    from src.agents.open_core_analysis import OPEN_CORE_ROLES, list_open_core_roles

    if role is not None and role not in OPEN_CORE_ROLES:
        _finish({"status": "error", "message": f"unknown open-core role: {role!r}"})
    plan: list[dict[str, Any]] = []
    for proj in _paths(path, all_projects):
        resolved = Path(proj).resolve()
        if all_projects:
            console.print(f"[bold]{resolved}[/bold]", soft_wrap=True)
        current = list_open_core_roles(str(resolved)).get("roles") or {}
        targets = [role] if role is not None else list(OPEN_CORE_ROLES)
        roles_plan: dict[str, str] = {}
        for name in targets:
            state = (
                "already running"
                if (current.get(name) or {}).get("state") == "running"
                else "would start"
            )
            roles_plan[name] = state
            console.print(f"{name}: {state}")
        plan.append({"project_path": str(resolved), "roles": roles_plan})
    console.print("[dim]Dry run — no processes were started.[/dim]")
    return {"dry_run": True, "mode": "open_core", "projects": plan}


@implements("COM-600")
def _dry_run_agents_start(
    path: str, all_projects: bool, role: str | None
) -> dict[str, Any]:
    """Preview ``agents start --dry-run`` without starting processes or writing files."""
    from src.providers.role_readiness import read_readiness, roles_not_ready

    plan: list[dict[str, Any]] = []
    for proj in _paths(path, all_projects):
        project = Path(proj).resolve()
        if all_projects:
            console.print(f"[bold]{project}[/bold]", soft_wrap=True)
        readiness = read_readiness(project)
        blocked = roles_not_ready(project)
        for name, rec in sorted(readiness.items()):
            if role is None or name == role:
                console.print(
                    f"[red]{blocked[name]}[/red]"
                    if rec.get("ready") is False
                    else f"{name}: ready"
                )
        if role is not None:
            if role in blocked:
                console.print(f"role {role}: blocked (would not start)")
                plan.append(
                    {
                        "project_path": str(project),
                        "control_contour": "skipped",
                        "roles": [],
                        "blocked": [role],
                    }
                )
            else:
                console.print(f"workers: would start (role: {role})")
                plan.append(
                    {
                        "project_path": str(project),
                        "control_contour": "skipped",
                        "roles": [role],
                        "blocked": [],
                    }
                )
        elif blocked:
            configured = _configured_roles_read_only(project)
            to_start = [name for name in configured if name not in blocked]
            console.print("control contour: skipped (blocked roles present)")
            if to_start:
                console.print(f"workers: would start (roles: {', '.join(to_start)})")
            else:
                console.print("workers: none would start (all roles blocked)")
            plan.append(
                {
                    "project_path": str(project),
                    "control_contour": "skipped",
                    "roles": to_start,
                    "blocked": sorted(blocked),
                }
            )
        else:
            configured = _configured_roles_read_only(project)
            console.print("control contour: would start")
            if configured:
                console.print(f"workers: would start (roles: {', '.join(configured)})")
            else:
                console.print("workers: would start (all roles)")
            plan.append(
                {
                    "project_path": str(project),
                    "control_contour": "would start",
                    "roles": configured or ["all"],
                    "blocked": [],
                }
            )
    console.print("[dim]Dry run — no processes were started.[/dim]")
    return {"dry_run": True, "projects": plan}


@agents_group.command(name="start")
@click.option("--role", default=None, help="Only this role's workers")
@click.option(
    "--services",
    is_flag=True,
    help="Also register agent clients, install the skill, start the MCP server and web UI",
)
@_installation_option
@click.option(
    "--unit",
    type=click.Choice(["launchd", "systemd"]),
    default=None,
    help="With --installation: print the generated service unit instead of running",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would start without starting any process or writing files",
)
@_path_option
@_all_option
@click.option(
    "--backend",
    type=click.Choice(["python", "se-server", "se-loop", "rust"], case_sensitive=False),
    default=None,
    help="Contour backend (python, se-server, se-loop, or rust; overrides local.yaml)",
)
@json_output_option
@implements(
    "DSC-037",
    "COM-773",
    "COM-1371",
    "COM-2271",
    "COM-600",
    "COM-2730",
    "COM-3115",
    "COM-3115.launch_se_server_control_contour",
    "COM-3118",
    "COM-3118.launch_se_loop_execution_contour",
    note="reject before starting services or the control contour.",
)
def agents_start(
    role: str | None,
    services: bool,
    installation: bool,
    unit: str | None,
    dry_run: bool,
    path: str,
    all_projects: bool,
    backend: str | None = None,
) -> dict[str, Any] | None:
    """Idempotently start the execution contour and the workers.

    Without ``--role`` this one command raises the whole system of the
    project: the control contour (the project's MCP server with plugins,
    engine and managers) through :func:`src.mcp.control_contour.
    ensure_control_contour` -- not duplicated or restarted when it is
    already running, started again when it is gone, and supervised so an
    exit with the restart-requested marker brings it back; its engine
    starts the manager workers -- then ``worker_start``, which starts the
    execution contour with the per-role slot counts from the
    configuration. No operator script outside the repository is needed.






    ``--installation`` runs the installation dispatcher (supervises the engine
    and loop of every registered project) in the foreground.
    """
    if unit is not None and not installation:
        raise click.UsageError("--unit can only be used with --installation.")
    if installation and services:
        raise click.UsageError("--installation cannot be combined with --services.")
    if installation and role is not None:
        raise click.UsageError("--installation cannot be combined with --role.")
    if installation and all_projects:
        raise click.UsageError("--installation cannot be combined with --all.")
    if services and role is not None:
        raise click.UsageError("--services cannot be combined with --role.")
    if services and all_projects:
        raise click.UsageError("--services cannot be combined with --all.")
    if not dry_run and unit is None and not _open_core_mode():
        for proj in _paths(path, all_projects):
            require_usable_model_pool(proj)
    if installation:
        from src.cli.commands_dispatcher import run_dispatcher

        return run_dispatcher(_resolve_target_path(path), unit, dry_run=dry_run)
    if services:
        from src.cli.commands_updown import start_services

        return start_services(_resolve_target_path(path), dry_run)
    if _open_core_mode():
        if dry_run:
            return _dry_run_open_core_start(path, all_projects, role)
        for proj in _paths(path, all_projects):
            _finish(_open_core_roles(proj, True, role))
        return None
    _require_plugin()
    if dry_run:
        return _dry_run_agents_start(path, all_projects, role)
    if all_projects:
        for proj in _paths(path, True):
            agents_start.callback(  # type: ignore[misc]
                role, False, False, None, False, proj, False, backend=backend
            )
        return None
    from src.tracing import bind_from_args_or_env

    project = _resolve_target_path(path)
    proj_str = str(project)
    bind_from_args_or_env(proj_str, os.environ)  # before the first traced call
    # COM-2568: report the readiness of every role; roles that fail get no start.
    from src.providers.role_readiness import read_readiness, roles_not_ready

    for name, rec in sorted(read_readiness(project).items()):
        if role is None or name == role:
            console.print(
                f"[red]{roles_not_ready(project)[name]}[/red]"
                if rec.get("ready") is False
                else f"{name}: ready"
            )
    blocked = roles_not_ready(project)
    if role:
        if role in blocked:
            return None
        _finish(_call("worker_start", proj_str, role=role))
        return None
    control_backend = None if (backend and backend.lower() == "se-loop") else backend
    loop_backend = None if (backend and backend.lower() == "se-server") else backend
    if blocked:
        from src.agents.registry import AgentRegistry

        unblocked = [
            name
            for name in sorted(AgentRegistry.load(project).config.agents)
            if name not in blocked
        ]
        if unblocked:
            _ensure_mcp_ready(project, backend=control_backend)
        for name in unblocked:
            _finish(_call("worker_start", proj_str, role=name))
        return None
    control = _ensure_mcp_ready(project, backend=control_backend)
    worker_res = (
        _call("worker_start", proj_str)
        if loop_backend is None
        else _call("worker_start", proj_str, backend=loop_backend)
    )
    _finish({**worker_res, "control_contour": control})
    return None


@implements("COM-3115", "COM-3115.launch_se_server_control_contour")
def _ensure_mcp_ready(project: Path, *, backend: str | None = None) -> str:
    """Ensure the project's MCP control contour is up and answering /capabilities."""
    from src.mcp.control_contour import (
        control_port,
        ensure_control_contour,
        wait_for_control_contour,
    )

    try:
        control = (
            ensure_control_contour(project)
            if backend is None
            else ensure_control_contour(project, backend=backend)
        )
    except (FileNotFoundError, ValueError) as exc:
        _finish({"status": "error", "message": str(exc)})
        raise AssertionError("unreachable")  # _finish exits on error
    if control == "port_busy":
        _finish(
            {
                "status": "error",
                "message": (
                    f"MCP port {control_port(project)} is held by another project "
                    "or foreign process; cannot attach agents to MCP."
                ),
            }
        )
    if control in ("started", "restarted", "starting"):
        ok, detail = wait_for_control_contour(project)
        if not ok:
            _finish(
                {
                    "status": "error",
                    "message": f"MCP control contour failed to become ready: {detail}",
                }
            )
    return control


#: Final statuses other than ``done``: the wait returns on any of them, a
#: provider failure included, instead of polling until its own timeout.
_FAILED_FINAL_STATUSES = frozenset(
    {
        "failed",
        "blocked",
        "cancelled",
        "provider_failed",
        "provider_failure",
        "timed_out",
    }
)


@implements("COM-2289", "COM-2289.find_reengineer_task")
def _task_item(path: str, task_id: str) -> dict[str, Any] | None:
    """The ``list_tasks`` item of ``task_id``, or None while it is not listed."""
    listing = _call("list_tasks", path, role="reengineer", limit=0)
    for item in listing.get("items") or []:
        if isinstance(item, dict) and str(item.get("id")) == task_id:
            return item
    return None


def _failure_reason(item: dict[str, Any]) -> str:
    for key in ("reason", "error", "message", "failure_reason"):
        if item.get(key):
            return str(item[key])
    return "task failed without a reason"


#: Exit code of a ``partial`` reengineer result; ``failed`` exits 1.
PARTIAL_EXIT_CODE = 2


@implements("COM-2985")
def _coverage_text(coverage: Any) -> str:
    """``counter modelled/found`` pairs of a result's coverage, or an empty string."""
    from src.agents.reengineer_coverage import format_coverage_line

    return format_coverage_line(coverage)


@implements("COM-2310")
def _reengineer_outcome(task_id: str, item: dict[str, Any]) -> dict[str, Any]:
    """The ok, partial or failed outcome of an ended reengineer task."""
    status = item.get("status")
    if status == "done":
        return {"status": "ok", "task_id": task_id, "task": item}
    if status == "partial":
        details = [f"reason: {item.get('reason') or 'none given'}"]
        for key in ("passes", "written"):
            if item.get(key) is not None:
                details.append(f"{key}: {item[key]}")
        coverage = _coverage_text(item.get("coverage"))
        if coverage:
            details.append(f"coverage (modelled/found): {coverage}")
        return {
            "status": "partial",
            "task_id": task_id,
            "message": f"reengineer task {task_id} partial; " + "; ".join(details),
            "task": item,
        }
    return {
        "status": "error",
        "task_id": task_id,
        "message": f"reengineer task {task_id} {status}: {_failure_reason(item)}",
    }


@implements(
    "COM-2294",
    "COM-2821",
    note="next-step hints use only installed CLI commands and options; short in the project folder (E1).",
)
def reengineer_next_command(
    code_dir: str,
    path: str,
    deep: bool,
    end: Any = None,
    threshold: float | None = None,
) -> str:
    """

    Use top-level ``reengineer`` for the same project, with ``--deep`` if not deep.
    After a run that ended on connectivity, name ``--ci`` with its threshold instead.
    """
    if threshold is not None and _ended_on_connectivity(end):
        return _threshold_command(code_dir, path, threshold)
    flag = "" if deep else " --deep"
    if _in_project_folder(code_dir, path):
        return f"spec-editor reengineer{flag}"
    return (
        f"spec-editor reengineer{flag} {shlex.quote(code_dir)} -p {shlex.quote(path)}"
    )


def _in_project_folder(code_dir: str, path: str) -> bool:
    here = Path.cwd().resolve()
    return Path(code_dir).resolve() == here == Path(path).resolve()


def _ended_on_connectivity(end: Any) -> bool:
    return str(end or "").startswith("connectivity:")


@implements("COM-2294", "COM-2821", note="short in the project folder (E1).")
def _threshold_command(code_dir: str, path: str, threshold: float) -> str:
    """The ``--ci`` command; no directory or ``-p`` when run in the project folder."""
    if _in_project_folder(code_dir, path):
        return f"spec-editor reengineer --ci {threshold:g}"
    return (
        f"spec-editor reengineer --ci {threshold:g} "
        f"{shlex.quote(code_dir)} -p {shlex.quote(path)}"
    )


def _with_next_hint(
    outcome: dict[str, Any],
    code_dir: str,
    path: str,
    deep: bool,
    threshold: float | None = None,
) -> dict[str, Any]:
    """The partial outcome with its ``next`` command, also in the printed message."""
    end = (outcome.get("task") or {}).get("end_reason")
    command = reengineer_next_command(code_dir, path, deep, end, threshold)
    return {
        **outcome,
        "next": command,
        "message": f"{outcome.get('message')}; next: {command}",
    }


def _ui_port(path: str) -> int | None:
    """The project's web UI port, or None when the project records none."""
    env_port = os.environ.get("SPEC_EDITOR_UI_PORT", "").strip()
    if env_port:
        try:
            parsed = int(env_port)
            if 1 <= parsed <= 65535:
                return parsed
        except ValueError:
            pass
    try:
        from src.config.project_registry import project_ports

        return project_ports(Path(path).resolve())["ui"]
    except Exception:
        return None


@implements("COM-591")
def _port_listening(port: Any) -> bool:
    """True when something accepts connections on the local ``port``."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
            return True
    except (OSError, TypeError, ValueError):
        return False


def _pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


@implements("COM-2784.report_live_processes", "COM-2784")
def _process_alive(path: str, kind: str, port: Any) -> bool:
    """Whether the contour process ``kind`` of the project is alive right now.


    The MCP server and the web UI are alive while their port accepts
    connections; the execution loop while the plugin's loop registry holds a
    live process for the project.
    """
    if kind != "loop":
        return port is not None and _port_listening(port)
    from src.extensions.symbols import plugin_symbol

    try:
        loop_of = plugin_symbol("delivery.loop_topology", "execution_loop_for_project")
        loop = loop_of(Path(path).resolve())
    except Exception:
        return False
    return loop is not None and _pid_alive(loop.pid)


@implements("COM-2311", "COM-2732", "COM-2784")
def _started_processes(
    path: str, started: dict[str, Any], failed: bool
) -> dict[str, Any]:
    """Contour processes to report from a ``worker_start`` result: kind -> port.

    Those the command started and, when it ``failed``, those it found running
    too. The loop has no port. After a failed or refused start only the
    processes alive at this moment are reported (COM-2784): one that exited
    since ``worker_start`` answered is not "still running".
    """
    reported = {"started", "restarted"} | ({"running"} if failed else set())
    processes: dict[str, Any] = {}
    if started.get("control_loop") in reported:
        processes["mcp"] = started.get("control_port")
    if started.get("execution_loop") in reported:
        processes["loop"] = None
    if started.get("web_interface") in reported:
        processes["ui"] = _ui_port(path)
    if failed:
        processes = {
            kind: port
            for kind, port in processes.items()
            if _process_alive(path, kind, port)
        }
    return processes


@implements("COM-2311", "COM-2732")
def _started_notice(path: str, processes: dict[str, Any]) -> str:
    """The final-output notice of what still runs and how to stop it."""
    if not processes:
        return ""
    names = ", ".join(
        f"{kind} (port {port})" if port else str(kind)
        for kind, port in processes.items()
    )
    return f"still running: {names}; stop with: {stop_command(path)}"


@implements("COM-2823.resolve_connectivity_threshold")
def resolve_connectivity_threshold(ci: float | None, path: str) -> float:
    """The minimum connectivity index of a run: ``--ci``, else the core setting."""
    if ci is not None:
        return float(ci)
    from src.config.layered_settings import load_settings

    return float(load_settings(Path(path).resolve()).get("reengineer_ci_threshold"))


@implements("COM-2821.print_reengineer_closing", "COM-2992", "COM-2993")
def print_reengineer_closing(code_dir: str, path: str, threshold: float) -> None:
    """End a run: model measures against ``threshold``, repeated-run offer, commercial coding.

    A run started in the project folder to model it gets short closing hints and continue command.
    """
    from src.agents.reengineer_coverage import (
        _fmt_int_delta,
        compute_reengineer_quality,
        format_reengineer_quality_lines,
        journal_reengineer_quality,
        record_and_diff_reengineer_quality,
    )
    from src.mcp.metrics import compute_metrics
    from src.storage.filesystem import shared_storage
    from src.storage.queries import load_all_elements

    storage = shared_storage(Path(path).resolve())
    report = compute_metrics(storage)
    elements = load_all_elements(storage)
    quality = compute_reengineer_quality(code_dir, elements)
    journal_reengineer_quality(path, quality)
    quality_diff = record_and_diff_reengineer_quality(path, quality)["diff"]
    sfn = quality["source_files_named"]
    in_folder = _in_project_folder(code_dir, path)
    target = f"{shlex.quote(code_dir)} -p {shlex.quote(path)}"
    reached = report.connectivity_index >= threshold
    orphans = (
        quality["elements_without_any_link"]
        if quality["total_elements"] > 0
        else report.orphan_elements
    )
    if reached and not orphans:
        if in_folder:
            connectivity_offer = (
                "  raise connectivity: spec-editor reengineer --ci N "
                f"(N above {threshold:g})"
            )
        else:
            connectivity_offer = (
                f"  raise connectivity: spec-editor reengineer --ci N {target} "
                f"(N above {threshold:g})"
            )
    else:
        connectivity_offer = (
            "  continue to the threshold: "
            f"{_threshold_command(code_dir, path, threshold)}"
        )
    run_again = (
        "  run again: spec-editor reengineer"
        if in_folder
        else f"  run again: spec-editor reengineer {target}"
    )
    redo_part = (
        "  redo a weak part: spec-editor reengineer --phases api"
        if in_folder
        else f"  redo a weak part: spec-editor reengineer --phases api {target}"
    )
    unnamed_total = sfn["total"]
    unnamed_count = sfn["unnamed"]
    unnamed_pct = ((unnamed_count / unnamed_total) if unnamed_total else 0.0) * 100
    unnamed_lines = [
        f"  unnamed source files: {unnamed_count} of {unnamed_total} ({unnamed_pct:.0f}%)"
    ]
    largest_unnamed = sfn.get("largest_unnamed") or []
    if largest_unnamed:
        shown = [item["path"] for item in largest_unnamed]
        extra = unnamed_count - len(shown)
        if extra > 0:
            shown.append(f"+{extra} more")
        unnamed_lines.append(f"  largest unnamed source files: {', '.join(shown)}")
    quality_lines = format_reengineer_quality_lines(
        quality, include_orphans=False, diff=quality_diff
    )
    orphans_delta = (
        f" ({_fmt_int_delta(quality_diff['elements_without_any_link'])})"
        if quality_diff is not None
        else ""
    )
    state = "reached" if reached else "not reached"
    for line in (
        "model measures:",
        f"  elements: {report.total_elements}",
        f"  links: {report.total_relationships}",
        f"  links to other aspects: {report.cross_aspect_relationships}",
        f"  connectivity index: {report.connectivity_index:.2f} "
        f"(threshold {threshold:g}, {state})",
        f"  elements without any link: {orphans}{orphans_delta}",
        *quality_lines,
        *unnamed_lines,
        "A repeated run can improve these measures; it adds to the model:",
        connectivity_offer,
        run_again,
        f"  scan deeper: {reengineer_next_command(code_dir, path, deep=False)}",
        redo_part,
        "Commercial coding: https://spec-editor.com",
    ):
        click.echo(line)


def _closes_reengineer(status: Any, end: Any) -> bool:
    """A completed run, or one that ended short of the connectivity threshold, closes."""
    return status == "ok" or (status == "partial" and _ended_on_connectivity(end))


def _finish_reengineer(
    result: dict[str, Any],
    path: str,
    started: dict[str, Any],
    as_json: bool,
    code_dir: str | None = None,
    threshold: float | None = None,
) -> None:
    """Print the outcome, the summary and the running-process notice; exit 0, 2 (partial) or 1.

    With ``code_dir`` and ``threshold``, the text output of a completed run, or
    of one short of the connectivity threshold, ends with its closing.
    """
    status = result.get("status")
    end = (result.get("task") or {}).get("end_reason") or result.get("end_reason")
    will_close = (
        _closes_reengineer(status, end)
        and code_dir is not None
        and threshold is not None
        and not as_json
    )
    summary_task = dict(result.get("task") or {})
    if not will_close and status in ("ok", "partial") and code_dir is not None:
        from src.agents.reengineer_coverage import (
            compute_reengineer_quality,
            journal_reengineer_quality,
            record_and_diff_reengineer_quality,
        )
        from src.storage.filesystem import shared_storage
        from src.storage.queries import load_all_elements

        storage = shared_storage(Path(path).resolve())
        quality = compute_reengineer_quality(code_dir, load_all_elements(storage))
        journal_reengineer_quality(path, quality)
        quality_diff = record_and_diff_reengineer_quality(path, quality)["diff"]
        summary_task["quality"] = quality
        summary_task["quality_diff"] = quality_diff
        if as_json:
            result = {**result, "quality": quality, "quality_diff": quality_diff}
    if not as_json and status == "partial":
        console.print(f"[yellow]{result.get('message')}[/yellow]")
        for line in _summary_lines(path, summary_task):
            click.echo(line)
    elif not as_json and status == "error":
        console.print(f"[red]{result.get('message', 'error')}[/red]")
    # Checked after the lines above, right before the notice is printed (COM-2784).
    processes = _started_processes(path, started, failed=status != "ok")
    notice = _started_notice(path, processes)
    if notice:
        result = {**result, "started": processes, "notice": notice}
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False, default=str))
    elif status not in ("partial", "error"):
        console.print(json.dumps(result, ensure_ascii=False, default=str))
        if status == "ok":
            for line in _summary_lines(path, summary_task):
                click.echo(line)
    if notice and not as_json:
        click.echo(notice)
    if will_close and code_dir is not None and threshold is not None:
        print_reengineer_closing(code_dir, path, threshold)
    if status == "partial":
        raise SystemExit(PARTIAL_EXIT_CODE)
    if status == "error":
        raise SystemExit(1)


def _phase_text(item: dict[str, Any] | None) -> str:
    """The phase a running task reports, or an empty string."""
    phase = (item or {}).get("phase") or (item or {}).get("current_phase")
    return str(phase) if phase else ""


#: Seconds the contour gets to claim the queued task before the wait gives up;
#: a normal start claims within a few poll intervals.
_START_BOUND_SECONDS = 120.0
_UNCLAIMED_STATUSES = frozenset({"pending", "queued", "new", "open"})


def _start_refusal(path: str, since: str) -> str:
    """The reason and file of a ``config/start-refused`` event journalled after ``since``."""
    from src.config.release_config_check import CONFIG_REFUSED_KIND
    from src.journal.reader import JournalReader

    try:
        for event in JournalReader(path).iter_events(
            kinds=[CONFIG_REFUSED_KIND], since_ts=since
        ):
            return str((event.payload or {}).get("refusal") or "config refused")
    except Exception:
        return ""
    return ""


@implements(
    "COM-2782.abandon_refused_reengineer_task",
    "COM-2731",
    "COM-2782",
    note="abandons through the existing ``cancel_task``",
)
def _abandon_unclaimed(path: str, task_id: str, reason: str) -> dict[str, Any]:
    """Remove the queued task when it can be removed; the outcome says which.

    command; a kept task names ``spec-editor agents cancel``, which removes it.
    """
    removed = _call("cancel_task", path, task_id=task_id).get("status") != "error"
    kept = "removed from the queue" if removed else "kept in the queue"
    repair = (
        ""
        if removed
        else f"; remove with: spec-editor agents cancel {shlex.quote(task_id)}"
        f" -p {shlex.quote(path)}"
    )
    return {
        "status": "error",
        "task_id": task_id,
        "message": f"reengineer task {task_id} not started: {reason}; task {kept}{repair}",
    }


def _written_count_for_task(
    path: str, task_id: str, item: dict[str, Any] | None
) -> int:
    """Elements written so far by ``task_id`` (task payload, else journal write events)."""
    if isinstance(item, dict):
        for key in ("elements_written", "written"):
            val = item.get(key)
            if val is not None:
                try:
                    return int(val)
                except (TypeError, ValueError):
                    pass
    from src.journal.reader import JournalReader

    try:
        return sum(
            1
            for event in JournalReader(path).iter_events(
                kinds=["reengineer/write_element"], min_seq=0
            )
            if (event.payload or {}).get("task_id") == task_id
        )
    except Exception:
        return 0


@implements("COM-2981", "COM-2981.report_reengineer_phase_progress")
def _wait_for_task(path: str, task_id: str, as_json: bool) -> dict[str, Any]:
    """Poll the queue until the task reaches a final status; no fixed timeout.

    Prints progress (task claimed, phase start and end lines with written
    element counts). Only while the task is not yet claimed it gives up: on a
    journalled ``config/start-refused`` or when the contour is not up within
    the start bound.
    """
    from src.agents.open_core_analysis import report_reengineer_phase_progress
    from src.journal.models import now_ts
    from src.journal.reader import JournalReader

    def emit(line: str) -> None:
        click.echo(line, err=as_json)

    began = time.monotonic()
    since = now_ts()
    active_phase = ""
    phase_min_seq = 0
    saw_journal_phase = False
    claimed = False

    def flush_phase_events(current_item: dict[str, Any] | None) -> None:
        nonlocal active_phase, phase_min_seq, saw_journal_phase
        try:
            events = list(
                JournalReader(path).iter_events(
                    kinds=["reengineer/phase"], min_seq=phase_min_seq
                )
            )
        except Exception:
            return
        for event in events:
            if event.seq is not None:
                phase_min_seq = max(phase_min_seq, int(event.seq) + 1)
            payload = event.payload or {}
            if payload.get("task_id") != task_id:
                continue
            phase_name = str(payload.get("phase") or "").strip()
            state = str(payload.get("state") or "").strip()
            if not phase_name or state not in ("start", "started", "end", "ended"):
                continue
            raw_count = payload.get("elements_written")
            count = (
                int(raw_count)
                if raw_count is not None
                else _written_count_for_task(path, task_id, current_item)
            )
            report_reengineer_phase_progress(phase_name, state, count, emit)
            saw_journal_phase = True
            if state in ("start", "started"):
                active_phase = phase_name
            elif active_phase == phase_name:
                active_phase = ""

    while True:
        item = _task_item(path, task_id)
        status = (item or {}).get("status")
        if item is not None and (
            status in ("done", "partial") or status in _FAILED_FINAL_STATUSES
        ):
            flush_phase_events(item)
            if active_phase:
                report_reengineer_phase_progress(
                    active_phase,
                    "ended",
                    _written_count_for_task(path, task_id, item),
                    emit,
                )
                active_phase = ""
            return _reengineer_outcome(task_id, item)
        if item is not None and status not in _UNCLAIMED_STATUSES and not claimed:
            claimed = True
            emit(f"task claimed: {task_id}")
        if not claimed:
            refusal = _start_refusal(path, since)
            if refusal:
                return _abandon_unclaimed(path, task_id, f"start refused: {refusal}")
            if time.monotonic() - began > _START_BOUND_SECONDS:
                reason = f"the contour is not up within {_START_BOUND_SECONDS:.0f}s"
                unanswered = wait_for_project_mcp(path, 0)
                if unanswered:
                    reason = f"{reason}: {unanswered}"
                return _abandon_unclaimed(path, task_id, reason)
        if claimed:
            flush_phase_events(item)
            if not saw_journal_phase:
                phase = _phase_text(item)
                if phase and phase != active_phase:
                    written = _written_count_for_task(path, task_id, item)
                    if active_phase:
                        report_reengineer_phase_progress(
                            active_phase, "ended", written, emit
                        )
                    report_reengineer_phase_progress(phase, "started", written, emit)
                    active_phase = phase
        time.sleep(_POLL_SECONDS)


@implements("COM-2654")
def _written_per_aspect(path: str, task: dict[str, Any]) -> dict[str, int]:
    """Count the run's own reengineer/write_element journal events by aspect."""
    from src.journal.reader import JournalReader

    task_id = str(task.get("id") or task.get("task_id") or "")
    counts: dict[str, int] = {}
    storage = None
    for event in JournalReader(path).iter_events(kinds=["reengineer/write_element"]):
        payload = event.payload or {}
        if task_id and payload.get("task_id") != task_id:
            continue
        aspect = str(payload.get("aspect") or "").strip()
        if not aspect:
            element_id = str(payload.get("element_id") or "").strip()
            if element_id:
                try:
                    if storage is None:
                        from src.storage.filesystem import shared_storage

                        storage = shared_storage(path)
                    aspect = storage.read_element(element_id).aspect
                except Exception:
                    aspect = ""
        if aspect:
            counts[aspect] = counts.get(aspect, 0) + 1
    return counts


def _task_run_log(task: dict[str, Any], path: str | None) -> dict[str, Any]:
    """The task's run_log, falling back to the journalled task/done run_log."""
    direct = task.get("run_log")
    run_log = dict(direct) if isinstance(direct, dict) else {}
    task_id = str(task.get("id") or task.get("task_id") or "")
    if not path or not task_id:
        return run_log
    if run_log.get("total_cost_usd") or run_log.get("equivalent_cost_usd"):
        return run_log
    from src.journal.reader import JournalReader

    journal_log: dict[str, Any] = {}
    try:
        for event in JournalReader(path).iter_events(kinds=["task/done"]):
            payload = event.payload or {}
            if str(payload.get("task_id") or "") == task_id and isinstance(
                payload.get("run_log"), dict
            ):
                journal_log = dict(payload["run_log"])
    except Exception:
        return run_log
    if not journal_log:
        return run_log
    merged = {
        **journal_log,
        **{k: v for k, v in run_log.items() if v not in (None, "")},
    }
    if not merged.get("total_cost_usd") and journal_log.get("total_cost_usd"):
        merged["total_cost_usd"] = journal_log["total_cost_usd"]
    if not merged.get("equivalent_cost_usd") and journal_log.get("equivalent_cost_usd"):
        merged["equivalent_cost_usd"] = journal_log["equivalent_cost_usd"]
    return merged


def _run_log_tokens(task: dict[str, Any], run_log: dict[str, Any]) -> int:
    direct = task.get("tokens", task.get("total_tokens"))
    if direct is not None:
        return int(direct)
    raw_usage = run_log.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    inp = usage.get("input_tokens")
    if inp is None:
        inp = usage.get("prompt_tokens", run_log.get("prompt_tokens"))
    out = usage.get("output_tokens")
    if out is None:
        out = usage.get("completion_tokens", run_log.get("completion_tokens"))
    if inp is None and out is None:
        return 0
    return int(inp or 0) + int(out or 0)


def _format_usd(amount: float) -> str:
    return f"{round(float(amount), 6):g}"


@implements("COM-2654")
def _cost_text(task: dict[str, Any], path: str | None = None) -> str:
    """Money cost from the run log; subscription accounts mark equivalents or show tokens and window share."""
    from src.providers.subscriptions import is_subscription_provider

    run_log = _task_run_log(task, path)
    provider = str(run_log.get("provider") or task.get("provider") or "")
    is_sub = bool(
        task.get("subscription")
        or run_log.get("subscription")
        or (provider and is_subscription_provider(provider))
    )
    direct_cost = task.get("cost")
    if direct_cost is None:
        direct_cost = task.get("cost_usd")
    if direct_cost is None:
        direct_cost = run_log.get("total_cost_usd")
    if direct_cost is None:
        direct_cost = run_log.get("cost_usd")
    equiv_cost = run_log.get("equivalent_cost_usd")

    if direct_cost is not None and float(direct_cost) > 0:
        formatted = _format_usd(float(direct_cost))
        return f"{formatted} (subscription equivalent)" if is_sub else formatted
    if equiv_cost is not None and float(equiv_cost) > 0:
        return f"{_format_usd(float(equiv_cost))} (subscription equivalent)"

    tokens = _run_log_tokens(task, run_log)
    share = task.get("window_share")
    if share is None:
        share = run_log.get("window_share")
    if is_sub or tokens or share is not None:
        parts = [f"{tokens} tokens"]
        if share is not None:
            parts.append(f"{share}% of the window")
        return ", ".join(parts)
    return _format_usd(float(direct_cost)) if direct_cost is not None else "0"


@implements("COM-2654", "COM-591", "COM-2992", "COM-2993")
def _summary_lines(path: str, task: dict[str, Any]) -> list[str]:
    """Elements written per aspect, coverage, cost, quality metrics and the project UI address."""
    written = _written_per_aspect(path, task)
    per_aspect = ", ".join(f"{k} {v}" for k, v in written.items()) or "none"
    lines = [f"elements written per aspect: {per_aspect}"]
    lines.append(
        f"coverage (modelled/found): {_coverage_text(task.get('coverage')) or 'n/a'}"
    )
    lines.append(f"cost: {_cost_text(task, path)}")
    quality = task.get("quality") if isinstance(task, dict) else None
    if quality is None and isinstance(task, dict):
        code_dir = task.get("code_dir") or task.get("code_path")
        if code_dir:
            from src.agents.reengineer_coverage import compute_reengineer_quality
            from src.storage.filesystem import shared_storage
            from src.storage.queries import load_all_elements

            storage = shared_storage(Path(path).resolve())
            quality = compute_reengineer_quality(code_dir, load_all_elements(storage))
    if isinstance(quality, dict):
        from src.agents.reengineer_coverage import format_reengineer_quality_lines

        raw_diff = task.get("quality_diff") if isinstance(task, dict) else None
        quality_diff = raw_diff if isinstance(raw_diff, dict) else None
        lines.extend(
            format_reengineer_quality_lines(quality, indent="", diff=quality_diff)
        )
    port = _ui_port(path)
    lines.append(
        f"project UI: http://127.0.0.1:{port}"
        if port and _port_listening(port)
        else "project UI: n/a"
    )
    return lines


_FLOW_SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    ".next",
    ".expo",
    "__pycache__",
    "venv",
}
_FLOW_CODE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
_E2E_DIRS = {
    "e2e",
    "e2e-tests",
    "playwright",
    "cypress",
    "detox",
    "maestro",
    "integration",
    "acceptance",
    "specs",
}
_SERVER_ROUTE = re.compile(
    r"(?<![@\w.])(?:app|router|server)\.(get|post|put|delete|patch)\(\s*['\"`](/[^'\"`]*)"
)
_CLIENT_CALL = re.compile(
    r"\b(?:fetch|axios(?:\.\w+)?|api\.\w+|client\.\w+)\(\s*['\"`]((?:https?://[^/'\"`]+)?/[^'\"`]*)"
)
_E2E_CONTENT_RE = re.compile(
    r"\b(?:page\.goto|cy\.visit|@playwright/test|browser\.newPage|element\(by\.|by\.id\(|playwright)\b"
)
_JS_TEST_CASE_RE = re.compile(
    r"\b(?:test|it)(?:\.(?:only|skip))?\(\s*['\"`]([^'\"`]+)['\"`]"
)
_PY_TEST_CASE_RE = re.compile(
    r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(", re.MULTILINE
)
_E2E_NAV_RE = re.compile(
    r"(?:page\.goto|cy\.visit|navigate|router\.(?:push|replace))\(\s*['\"`]((?:https?://[^/'\"`]+)?/[^'\"`]*)"
)
_API_PATH_LITERAL_RE = re.compile(r"['\"`](/api/[A-Za-z0-9_/:${}\[\]-]+)['\"`]")
_TEST_IMPORT_RE = re.compile(
    r"(?:import\s+.*?\s+from|require\()\s*['\"`]([^'\"`]+)['\"`]"
)
_SMOKE_TEST_NAMES = {
    "renders",
    "mounts",
    "loads",
    "smoke",
    "works",
    "renders correctly",
    "renders without crashing",
}
_RULE_VARIANT_RE = re.compile(
    r"\b(?:when|if|unless|without|invalid|error|fail|fails|failed|block|blocks|blocked|"
    r"reject|rejects|rejected|deny|denies|denied|forbid|forbidden|unauthorized|expired|"
    r"missing|empty|exceed|exceeds|limit|over|under|above|below|discount|coupon|vip|"
    r"guest|admin|fallback|retry|duplicate|conflict|cancel|refund|warning|disclos\w*|"
    r"variant|rule|alternative|edge|locked|unverified|pending|auto\w*|redirect\w*)\b",
    re.IGNORECASE,
)
_MAIN_PATH_RE = re.compile(
    r"\b(?:main path|happy path|default flow|basic flow|standard flow)\b",
    re.IGNORECASE,
)
_AUTO_EFFECT_RE = re.compile(r"\buseEffect\s*\(")
_AUTO_TIMER_RE = re.compile(
    r"\b(?:setInterval|setTimeout|cron\.schedule|scheduleJob)\s*\("
)
_AUTO_REDIRECT_RE = re.compile(
    r"\b(?:router\.(?:replace|push)|navigate|redirect)\s*\(\s*['\"`]([^'\"`]+)['\"`]"
)
_CODE_ERROR_MSG_RE = re.compile(
    r"\b(?:setError|toast\.error|alert|Alert\.alert|throw\s+new\s+Error)\s*\(\s*['\"`]([^'\"`]{3,120})['\"`]"
)
_GATE_TOKENS = {
    "signup",
    "sign-up",
    "sign_up",
    "register",
    "registration",
    "verify",
    "verification",
    "licence",
    "license",
    "onboarding",
    "activate",
    "activation",
    "kyc",
    "otp",
    "mfa",
}
_MODE_DECL_UNION_RE = re.compile(r"\btype\s+\w*Mode\w*\s*=\s*([^\n;]+)")
_MODE_DECL_ARRAY_RE = re.compile(
    r"\b(?:PRODUCT_MODES|APP_MODES|USER_MODES|MODES)\s*=\s*\[([^\]]+)\]"
)
_MODE_CHECK_RE = re.compile(
    r"\b(?:productMode|appMode|userMode|viewMode|workspaceMode|accountMode|mode)\s*===?\s*['\"]([a-zA-Z][a-zA-Z0-9_-]{1,30})['\"]"
)
_MODE_SWITCH_RE = re.compile(
    r"switch\s*\([^)]*\b(?:productMode|appMode|userMode|viewMode|mode)\b[^)]*\)\s*\{([^}]+)\}",
    re.DOTALL,
)
_CASE_LITERAL_RE = re.compile(r"\bcase\s+['\"]([a-zA-Z][a-zA-Z0-9_-]{1,30})['\"]\s*:")
_QUOTED_MODE_RE = re.compile(r"['\"]([a-zA-Z][a-zA-Z0-9_-]{1,30})['\"]")
_IGNORED_MODE_VALUES = {
    "dark",
    "light",
    "system",
    "auto",
    "development",
    "production",
    "test",
    "staging",
    "dev",
    "prod",
    "cors",
    "no-cors",
    "same-origin",
    "navigate",
    "edit",
    "view",
    "read",
    "write",
    "create",
    "update",
    "default",
    "normal",
    "strict",
    "loose",
    "history",
    "hash",
    "memory",
    "on",
    "off",
    "true",
    "false",
    "null",
    "none",
    "all",
    "tabs",
    "auth",
    "app",
    "main",
}
_TOKEN_STOPWORDS = {
    "test",
    "tests",
    "spec",
    "specs",
    "e2e",
    "screen",
    "page",
    "index",
    "app",
    "tsx",
    "ts",
    "js",
    "jsx",
    "py",
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "user",
    "flow",
    "mode",
    "gate",
}


def _flow_path(path: str) -> str:
    """A route or call path with its parameters as ``*``, for matching the two."""
    path = re.sub(r"^https?://[^/]+", "", path).split("?")[0].rstrip("/") or "/"
    return re.sub(r"\$\{[^}]*\}|:\w+|\[[^\]]+\]", "*", path)


def _normalize_tokens(text: str) -> set[str]:
    """Lowercase alphanumeric tokens for matching tests and flows."""
    lowered = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).lower()
    raw = [t for t in re.split(r"[^a-z0-9]+", lowered) if len(t) >= 2]
    tokens = {t for t in raw if t not in _TOKEN_STOPWORDS}
    if re.search(r"sign[\s_-]*up", lowered):
        tokens.add("signup")
    return tokens


def _is_gate_text(text: str) -> bool:
    """Whether a file name, route or test title represents a registration/verification gate."""
    lowered = text.lower()
    if re.search(r"sign[\s_-]*up", lowered):
        return True
    parts = set(re.split(r"[^a-z0-9]+", lowered))
    return bool(parts & _GATE_TOKENS)


def _is_test_file(rel: Path) -> bool:
    """Whether a path is a unit, component or end-to-end test file."""
    name_l = rel.name.lower()
    parts_l = {p.lower() for p in rel.parts[:-1]}
    return (
        ".test." in name_l
        or ".spec." in name_l
        or ".e2e." in name_l
        or ".cy." in name_l
        or name_l.startswith("test_")
        or name_l.endswith("_test.py")
        or "__tests__" in rel.parts
        or bool(parts_l & _E2E_DIRS)
    )


def _is_e2e_test_file(rel: Path, text: str) -> bool:
    """Whether a test file is an end-to-end test rather than a unit/component test."""
    name_l = rel.name.lower()
    parts_l = {p.lower() for p in rel.parts[:-1]}
    if ".e2e." in name_l or ".cy." in name_l:
        return True
    if parts_l & _E2E_DIRS:
        if rel.suffix in {".yaml", ".yml"} and "maestro" in parts_l:
            return True
        if rel.suffix in _FLOW_CODE_SUFFIXES | {".py"}:
            return (
                ".spec." in name_l
                or ".test." in name_l
                or name_l.startswith("test_")
                or name_l.endswith("_test.py")
                or bool(_JS_TEST_CASE_RE.search(text))
                or bool(_PY_TEST_CASE_RE.search(text))
            )
    if (".spec." in name_l or name_l.startswith("test_")) and _E2E_CONTENT_RE.search(
        text
    ):
        return True
    return False


def _extract_test_cases(rel: Path, text: str) -> list[str]:
    """Named test cases in a JS/TS or Python test file, deduplicated in order."""
    if rel.suffix == ".py":
        raw = [
            name.removeprefix("test_").replace("_", " ").strip()
            for name in _PY_TEST_CASE_RE.findall(text)
        ]
    else:
        raw = [title.strip() for title in _JS_TEST_CASE_RE.findall(text)]
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _extract_variant_flows(rel: Path, cases: list[str]) -> list[dict[str, Any]]:
    """Extract rule variants / alternative flows from a test file's case titles."""
    non_smoke = [c for c in cases if c.strip().lower() not in _SMOKE_TEST_NAMES]
    if not non_smoke:
        return []
    if len(non_smoke) == 1:
        only = non_smoke[0]
        if _RULE_VARIANT_RE.search(only) and not _MAIN_PATH_RE.search(only):
            return [{"name": only, "kind": "rule_variant", "source": str(rel)}]
        return []
    variants: list[str] = []
    for idx, title in enumerate(non_smoke):
        if _MAIN_PATH_RE.search(title):
            continue
        if _RULE_VARIANT_RE.search(title) or idx > 0:
            variants.append(title)
    return [
        {"name": title, "kind": "rule_variant", "source": str(rel)}
        for title in variants
    ]


def _extract_automatic_behaviours(
    rel: Path, text: str, client_calls: list[str]
) -> list[dict[str, Any]]:
    """System-started actions (useEffect loads/redirects, timers) found in screen code."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(action: str, trigger: str) -> None:
        key = (action, trigger)
        if key not in seen:
            seen.add(key)
            found.append({"action": action, "trigger": trigger, "source": str(rel)})

    if _AUTO_EFFECT_RE.search(text):
        for target in _AUTO_REDIRECT_RE.findall(text):
            _add(f"auto-redirect to {target}", "useEffect")
        if client_calls:
            _add(f"auto-load {client_calls[0]}", "useEffect")
        elif not found:
            _add("automatic side effect on mount", "useEffect")
    if _AUTO_TIMER_RE.search(text):
        _add("scheduled/timed background action", "timer")
    return found


def _extract_code_rules(rel: Path, text: str) -> list[dict[str, Any]]:
    """Validation and guard error messages embedded in screen code."""
    seen: set[str] = set()
    rules: list[dict[str, Any]] = []
    for msg in _CODE_ERROR_MSG_RE.findall(text):
        cleaned = msg.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            rules.append({"name": cleaned, "kind": "code_rule", "source": str(rel)})
    return rules


def _extract_product_modes(text: str) -> list[str]:
    """Product modes declared or branched on in application code."""
    candidates: list[str] = []
    for match in _MODE_DECL_UNION_RE.findall(text):
        candidates.extend(_QUOTED_MODE_RE.findall(match))
    for match in _MODE_DECL_ARRAY_RE.findall(text):
        candidates.extend(_QUOTED_MODE_RE.findall(match))
    candidates.extend(_MODE_CHECK_RE.findall(text))
    for body in _MODE_SWITCH_RE.findall(text):
        candidates.extend(_CASE_LITERAL_RE.findall(body))
    seen: set[str] = set()
    modes: list[str] = []
    for mode in candidates:
        low = mode.lower()
        if low in _IGNORED_MODE_VALUES or low in seen:
            continue
        seen.add(low)
        modes.append(mode)
    return modes


def _route_group(rel: Path, screen_root: tuple[str, ...]) -> str | None:
    """First Expo/Next route group name ``(group)`` under the screen root, if any."""
    for part in rel.parts[len(screen_root) : -1]:
        if part.startswith("(") and part.endswith(")") and len(part) > 2:
            group = part[1:-1]
            if group.lower() not in _IGNORED_MODE_VALUES:
                return group
    return None


def _flow_name(
    rel: Path,
    screen_root: tuple[str, ...],
    *,
    mode_groups: set[str] | None = None,
) -> str:
    """The user-facing flow a screen belongs to: its first route segment or gate/mode."""
    stem = re.sub(r"Screen$", "", rel.stem)
    if _is_gate_text(stem):
        return stem.replace("-", " ").replace("_", " ").title()
    group = _route_group(rel, screen_root)
    inner = [p for p in rel.parts[len(screen_root) : -1] if not p.startswith("(")]
    name = inner[0] if inner else ("home" if stem == "index" else stem)
    if group and mode_groups and group in mode_groups:
        base = group.replace("-", " ").replace("_", " ").title()
        if name == "home" or name.lower() == group.lower():
            return f"{base} Mode"
        return f"{base} {name.replace('-', ' ').replace('_', ' ').title()}"
    return name.replace("-", " ").replace("_", " ").title()


def _clean_e2e_scenario_name(rel: Path) -> str:
    """Human-readable scenario title from an e2e spec filename."""
    stem = rel.name
    for suffix in (
        ".spec.tsx",
        ".spec.ts",
        ".spec.jsx",
        ".spec.js",
        ".e2e.ts",
        ".e2e.js",
        ".cy.ts",
        ".cy.js",
        ".test.ts",
        ".test.js",
        ".py",
        ".yaml",
        ".yml",
    ):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    stem = re.sub(r"^test_", "", stem)
    return stem.replace("-", " ").replace("_", " ").title()


@implements(
    "COM-2658.model_user_scenarios",
    "COM-2308",
    note="screens are the files the reengineer coverage counts as",
)
def model_user_scenarios(code_dir: str | Path) -> dict[str, Any]:
    """User scenarios of an app, one per user-facing flow, gate and product mode.

    A flow is the first route segment of its screens (expo-router ``app/``,
    ``screens/``, ``pages/``); each screen is a step that calls the server
    routes its fetch/axios calls reach. Extracts rule variants and automatic
    behaviours from tests and screen code, creates dedicated scenarios for
    registration/verification gates and each product mode, and uses end-to-end
    tests as evidence while reporting the covered share. ``found`` counts the
    screens and server routes of the code, ``modelled`` the ones a scenario
    uses.

    screens (``is_screen_file``), so both give the same number on one code tree.
    """
    root = Path(code_dir)
    is_expo = is_expo_project(root)
    screens: list[tuple[Path, tuple[str, ...]]] = []
    routes: dict[str, list[str]] = {}
    calls: dict[Path, list[str]] = {}
    screen_texts: dict[Path, str] = {}
    unit_tests: list[tuple[Path, str]] = []
    e2e_files: list[tuple[Path, str]] = []
    code_modes: dict[str, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in _FLOW_SKIP_DIRS and not d.startswith(".")
        ]
        for name in filenames:
            rel = Path(dirpath, name).relative_to(root)
            if _is_test_file(rel):
                if rel.suffix not in _FLOW_CODE_SUFFIXES | {".py", ".yaml", ".yml"}:
                    continue
                try:
                    text = (root / rel).read_text(errors="ignore")
                except OSError:
                    continue
                if _is_e2e_test_file(rel, text):
                    e2e_files.append((rel, text))
                else:
                    unit_tests.append((rel, text))
                continue
            is_screen = is_screen_file(rel, is_expo)
            if is_screen:
                marker = next(
                    (m for m in ("app", *SCREEN_DIRS) if m in rel.parts[:-1]), None
                )
                screen_root = (
                    rel.parts[: rel.parts.index(marker) + 1]
                    if marker
                    else rel.parts[:-1]
                )
                screens.append((rel, screen_root))
            if rel.suffix not in _FLOW_CODE_SUFFIXES:
                continue
            try:
                text = (root / rel).read_text(errors="ignore")
            except OSError:
                continue
            if is_screen:
                screen_texts[rel] = text
            for verb, path in _SERVER_ROUTE.findall(text):
                routes.setdefault(_flow_path(path), []).append(f"{verb.upper()} {path}")
            calls[rel] = [_flow_path(p) for p in _CLIENT_CALL.findall(text)]
            for mode in _extract_product_modes(text):
                code_modes.setdefault(mode, [])
                if is_screen and rel not in code_modes[mode]:
                    code_modes[mode].append(rel)

    screen_groups = {
        g
        for rel, screen_root in screens
        if (g := _route_group(rel, screen_root)) is not None
    }
    mode_groups = screen_groups if len(screen_groups) >= 2 else set()

    flows: dict[str, dict[str, Any]] = {}
    screen_to_flow: dict[Path, str] = {}
    for rel, screen_root in sorted(screens):
        fname = _flow_name(rel, screen_root, mode_groups=mode_groups)
        group = _route_group(rel, screen_root)
        kind = (
            "gate"
            if _is_gate_text(rel.stem)
            else ("mode" if group and group in mode_groups else "flow")
        )
        flow = flows.setdefault(
            fname,
            {
                "steps": [],
                "screens": [],
                "operations": [],
                "alternative_flows": [],
                "automatic_behaviours": [],
                "e2e_tests": [],
                "kind": kind,
            },
        )
        if kind == "mode" and group:
            flow["mode"] = group
        used = [op for path in calls.get(rel, []) for op in routes.get(path, [])]
        flow["steps"].append({"screen": str(rel), "operations": used})
        flow["screens"].append(str(rel))
        flow["operations"] += [op for op in used if op not in flow["operations"]]
        text = screen_texts.get(rel, "")
        for rule in _extract_code_rules(rel, text):
            if rule not in flow["alternative_flows"]:
                flow["alternative_flows"].append(rule)
        for auto in _extract_automatic_behaviours(rel, text, calls.get(rel, [])):
            if auto not in flow["automatic_behaviours"]:
                flow["automatic_behaviours"].append(auto)
        screen_to_flow[rel] = fname

    if len(code_modes) >= 2:
        for mode, mode_screens in code_modes.items():
            mode_tokens = _normalize_tokens(mode)
            already = any(
                mode_tokens and mode_tokens <= _normalize_tokens(name) for name in flows
            )
            if already:
                continue
            mname = f"{mode.replace('-', ' ').replace('_', ' ').title()} Mode"
            steps = []
            ops: list[str] = []
            for srel in sorted(mode_screens):
                used = [
                    op for path in calls.get(srel, []) for op in routes.get(path, [])
                ]
                steps.append({"screen": str(srel), "operations": used, "mode": mode})
                ops += [op for op in used if op not in ops]
            flows[mname] = {
                "steps": steps,
                "screens": [str(srel) for srel in sorted(mode_screens)],
                "operations": ops,
                "alternative_flows": [],
                "automatic_behaviours": [],
                "e2e_tests": [],
                "kind": "mode",
                "mode": mode,
            }

    def _add_variants(flow: dict[str, Any], variants: list[dict[str, Any]]) -> None:
        existing = {a["name"] for a in flow["alternative_flows"]}
        for variant in variants:
            if variant["name"] not in existing:
                existing.add(variant["name"])
                flow["alternative_flows"].append(variant)

    def _match_flows(
        rel: Path,
        text: str,
        nav_paths: list[str],
        api_paths: list[str],
        extra_hint: str = "",
    ) -> list[str]:
        matched: list[str] = []
        # 1. Relative import resolution to a known screen
        for imp in _TEST_IMPORT_RE.findall(text):
            if not imp.startswith("."):
                continue
            target = (rel.parent / imp).as_posix()
            target_norm = os.path.normpath(target)
            for srel, fname in screen_to_flow.items():
                s_no_ext = srel.with_suffix("").as_posix()
                if s_no_ext == target_norm or s_no_ext == f"{target_norm}/index":
                    if fname not in matched:
                        matched.append(fname)
        # 2. Navigated paths or API routes
        for fname, flow in flows.items():
            flow_op_paths = {
                _flow_path(op.split(" ", 1)[1])
                for op in flow["operations"]
                if " " in op
            }
            if any(p in flow_op_paths for p in api_paths):
                if fname not in matched:
                    matched.append(fname)
                continue
            flow_tokens = _normalize_tokens(fname)
            for s in flow["screens"]:
                flow_tokens |= _normalize_tokens(Path(s).stem)
            for nav in nav_paths:
                nav_tokens = _normalize_tokens(nav)
                if nav_tokens and (nav_tokens & flow_tokens):
                    if fname not in matched:
                        matched.append(fname)
                    break
        if matched:
            return matched
        # 3. Filename stem / title token match
        hint_tokens = _normalize_tokens(f"{_clean_e2e_scenario_name(rel)} {extra_hint}")
        if not hint_tokens:
            return []
        for fname, flow in flows.items():
            flow_tokens = _normalize_tokens(fname)
            for s in flow["screens"]:
                flow_tokens |= _normalize_tokens(Path(s).stem)
            if hint_tokens & flow_tokens:
                matched.append(fname)
        return matched

    for rel, text in sorted(unit_tests):
        cases = _extract_test_cases(rel, text)
        variants = _extract_variant_flows(rel, cases)
        if not variants:
            continue
        api_paths = [_flow_path(p) for p in _API_PATH_LITERAL_RE.findall(text)]
        for fname in _match_flows(rel, text, [], api_paths):
            _add_variants(flows[fname], variants)

    e2e_total = 0
    e2e_covered = 0
    e2e_covered_files: list[str] = []
    e2e_uncovered_files: list[str] = []

    for rel, text in sorted(e2e_files):
        cases = _extract_test_cases(rel, text)
        case_count = len(cases) if cases else 1
        e2e_total += case_count
        nav_paths = [_flow_path(p) for p in _E2E_NAV_RE.findall(text)]
        api_paths = [_flow_path(p) for p in _CLIENT_CALL.findall(text)] + [
            _flow_path(p) for p in _API_PATH_LITERAL_RE.findall(text)
        ]
        matched = _match_flows(
            rel, text, nav_paths, api_paths, extra_hint=" ".join(cases)
        )
        if matched:
            variants = _extract_variant_flows(rel, cases)
            for fname in matched:
                if str(rel) not in flows[fname]["e2e_tests"]:
                    flows[fname]["e2e_tests"].append(str(rel))
                _add_variants(flows[fname], variants)
            e2e_covered += case_count
            e2e_covered_files.append(str(rel))
            continue

        is_gate = (
            _is_gate_text(rel.stem)
            or any(_is_gate_text(c) for c in cases)
            or any(_is_gate_text(p) for p in nav_paths + api_paths)
        )
        is_mode_spec = "mode" in rel.stem.lower()
        if is_gate or is_mode_spec:
            sname = _clean_e2e_scenario_name(rel)
            matched_ops: list[str] = []
            for p in api_paths:
                for op in routes.get(p, []):
                    if op not in matched_ops:
                        matched_ops.append(op)
            if not matched_ops and is_gate:
                for rpath, rops in routes.items():
                    if _is_gate_text(rpath):
                        for op in rops:
                            if op not in matched_ops:
                                matched_ops.append(op)
            flows[sname] = {
                "steps": [
                    {"action": c, "operations": matched_ops, "source": str(rel)}
                    for c in (cases or [sname])
                ],
                "screens": [],
                "operations": matched_ops,
                "alternative_flows": _extract_variant_flows(rel, cases),
                "automatic_behaviours": [],
                "e2e_tests": [str(rel)],
                "kind": "gate" if is_gate else "mode",
            }
            e2e_covered += case_count
            e2e_covered_files.append(str(rel))
        else:
            e2e_uncovered_files.append(str(rel))

    scenarios = [{"name": name, **flow} for name, flow in flows.items()]
    all_routes = {op for ops in routes.values() for op in ops}
    return {
        "scenarios": scenarios,
        "found": {"screens": len(screens), "routes": len(all_routes)},
        "modelled": {
            "screens": len({s for sc in scenarios for s in sc["screens"]}),
            "routes": len({op for s in scenarios for op in s["operations"]}),
        },
        "e2e_tests": {
            "total": e2e_total,
            "covered": e2e_covered,
            "share": round(e2e_covered / e2e_total, 4) if e2e_total else 0.0,
            "covered_files": e2e_covered_files,
            "uncovered_files": e2e_uncovered_files,
        },
    }


@cli.command(name="reengineer", epilog=REENGINEER_SCOPE_HELP)
@click.argument("code_dir", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--deep", "-d", is_flag=True, help="Deep scan depth")
@click.option(
    "--phases",
    default="structure,devops,api,ui,behaviour",
    show_default=True,
    help="Comma-separated phases to run; behaviour models the user scenarios",
)
@click.option(
    "--ci",
    "--min-connectivity",
    "ci",
    type=float,
    default=None,
    help="Minimum connectivity index the run keeps passing for "
    "(default: the reengineer_ci_threshold setting, first 0.7)",
)
@click.option(
    "--add-markers",
    "add_markers",
    is_flag=True,
    default=False,
    help="Explicitly consent to adding @implements markers to source files",
)
@click.option(
    "--changed-files",
    "changed_files",
    type=str,
    default=None,
    help="Comma-separated relative paths of changed files for incremental reengineer",
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@_path_option
@dry_run_option
@implements(
    "COM-1702",
    "COM-1704",
    "COM-2310",
    "COM-2311",
    "DSC-037",
    "COM-2658",
    "COM-2781.describe_reengineer_scope",
    "COM-2730",
    note="both routes read and refuse --phases alike.; deep includes behaviour on both routes.; the core alone needs the project's own account.",
    silent=True,
)
@implements("COM-2815", "COM-2821", "COM-2823", "COM-2967", "COM-2971")
@implements("COM-600", note="--dry-run prints the scope; nothing starts or queues")
def reengineer(
    code_dir: str,
    deep: bool,
    phases: str,
    ci: float | None,
    add_markers: bool,
    changed_files: str | None,
    as_json: bool,
    path: str,
    dry_run: bool,
) -> None:
    """Model the code of CODE_DIR (default: the current folder) and wait.


    Runs every phase, user scenarios included, unless --phases narrows it.
    Shows progress by phase and waits with no fixed timeout. Exits 0 when the
    task is done; exits 2 and prints the reason, passes, written count and
    found/modelled coverage when it ended partial; exits 1 and prints the
    reason when it failed, a provider failure included. At the end it prints
    the elements written per aspect, the coverage, the cost and the project UI
    address. A completed run's text output ends with the model measures, the
    repeated-run offer and the commercial coding address (COM-2821).

    ``--ci N`` (``--min-connectivity N``) sets the minimum connectivity index:
    once coverage is met, passes go on while the index is below it or orphan
    elements exist and each pass makes progress (COM-2656). Without it the
    threshold is the ``reengineer_ci_threshold`` setting (COM-2823).

    Before it queues anything it starts the execution contour as ``agents
    start`` does; when no worker can start it prints the reason and exits 1 at
    once. It queues the task only after the project's MCP server answers
    (COM-2809); when it does not answer within the start bound it queues
    nothing and exits 1. In a folder that is not a project it prints one hint line to run
    ``spec-editor init`` first, exits 1 and creates no files.

    With no plugin providing the agent runtime it models the code in the
    foreground with the project's model account and queues nothing (COM-2822);
    Ctrl-C ends the run and keeps what it wrote. With no account it prints one
    line naming ``spec-editor account setup`` (COM-2730) and writes nothing.
    """
    ctx = click.get_current_context(silent=True)
    path_from_cli = (
        ctx is not None
        and ctx.get_parameter_source("path") == click.core.ParameterSource.COMMANDLINE
    )
    if (
        not path_from_cli
        and not (Path(path).resolve() / "methodology.yaml").exists()
        and (Path(code_dir).resolve() / "methodology.yaml").exists()
    ):
        path = code_dir
        if not dry_run:
            from src.tracing import bind_from_args_or_env

            bind_from_args_or_env(Path(path).resolve(), os.environ)
    if not (Path(path).resolve() / "methodology.yaml").exists():
        click.echo("Not a spec-editor project: run spec-editor init first.")
        raise SystemExit(1)
    from src.agents.open_core_analysis import REENGINEER_PHASES

    chosen = [p.strip() for p in phases.split(",") if p.strip()]
    unknown = [p for p in chosen if p not in REENGINEER_PHASES]
    if unknown or not chosen:
        message = (
            f"unknown phases: {', '.join(unknown) or 'none given'}; "
            f"known: {', '.join(REENGINEER_PHASES)}"
        )
        _finish({"status": "error", "message": message}, as_json)
    if deep and "behaviour" not in chosen:
        chosen.append("behaviour")
    core_only = not agent_runtime_present()
    if core_only:
        # Before anything that records events: a refused run writes nothing.
        require_usable_model_pool(path, core_only=True)
    threshold = resolve_connectivity_threshold(ci, path)
    changed_list = (
        [p.strip() for p in changed_files.split(",") if p.strip()]
        if changed_files is not None
        else None
    )
    if core_only:
        if not dry_run:
            _require_writable_methodology(path)
        click.echo(describe_reengineer_scope(code_dir), err=as_json)
        if dry_run:
            _finish({"status": "dry-run", "would_run": "reengineer"}, as_json)
            return
        _reengineer_in_process(
            code_dir,
            chosen,
            path,
            as_json,
            deep,
            threshold,
            add_markers=add_markers,
            changed_files=changed_list,
        )
        return
    if not dry_run:
        _require_writable_methodology(path)
    _require_reengineer_agent(path)
    require_usable_model_pool(path)
    click.echo(describe_reengineer_scope(code_dir), err=as_json)
    if dry_run:
        _finish({"status": "dry-run", "would_queue": "reengineer"}, as_json)
        return
    click.echo("contour starting", err=as_json)
    started = _call("worker_start", path, roles=["reengineer"])
    if started.get("status") == "error":
        _finish_reengineer(
            {
                **started,
                "message": "no worker can start: "
                + str(
                    started.get("message") or started.get("reason") or "unknown reason"
                ),
            },
            path,
            started,
            as_json,
        )
        return
    unanswered = wait_for_project_mcp(path, _START_BOUND_SECONDS)
    if unanswered:
        _finish_reengineer(
            {"status": "error", "message": unanswered}, path, started, as_json
        )
        return
    payload: dict[str, Any] = {
        "code_dir": str(Path(code_dir).resolve()),
        "deep": deep,
        "phases": chosen,
        "ci_threshold": threshold,
    }
    if add_markers:
        payload["add_markers"] = True
    if changed_list is not None:
        payload["changed_files"] = changed_list
    if "behaviour" in payload["phases"]:
        flows = model_user_scenarios(payload["code_dir"])["scenarios"]
        if flows:
            payload["user_flows"] = flows
    queued = _call("enqueue_task", path, role="reengineer", payload=payload)
    task_id = queued.get("task_id") or (queued.get("task") or {}).get("task_id")
    if queued.get("status") != "error" and not task_id:
        queued = {"status": "error", "message": "enqueue_task returned no task_id"}
    if queued.get("status") == "error":
        _finish_reengineer(queued, path, started, as_json)
        return
    outcome = _wait_for_task(path, str(task_id), as_json)
    if outcome.get("status") == "partial":
        outcome = _with_next_hint(outcome, payload["code_dir"], path, deep, threshold)
    _finish_reengineer(outcome, path, started, as_json, payload["code_dir"], threshold)


@agents_group.command(name="cancel")
@click.argument("task_id")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@_path_option
@dry_run_option
@implements(
    "COM-2731",
    "COM-2782",
    "COM-2783",
    "COM-600",
    note="the cancel command a refusal names.; a suggested command that exists and works.; dry-run names the task and removes nothing.",
)
def agents_cancel(task_id: str, as_json: bool, path: str, dry_run: bool) -> None:
    """Remove a task that could not be removed after a refused start."""
    if dry_run:
        _finish({"status": "dry-run", "would_cancel": task_id}, as_json)
        return
    _finish(_call("cancel_task", path, task_id=task_id), as_json)


@agents_group.command(name="stop")
@click.option("--role", default=None, help="Only this role")
@click.option(
    "--cut", is_flag=True, help="Interrupt runs; their tasks return to the queue"
)
@click.option("--force", is_flag=True, help="SIGKILL instead of SIGTERM")
@click.option("--dry-run", is_flag=True, help="Show what would be stopped")
@click.option("--reason", default="operator", help="Recorded for a full stop")
@click.option(
    "--services",
    is_flag=True,
    help="Stop the loop and every web UI and MCP server of the project",
)
@_installation_option
@_path_option
@_all_option
@json_output_option
@implements("COM-1273", "COM-2271", "COM-600", note="@implements COM-774")
def agents_stop(
    role: str | None,
    cut: bool,
    force: bool,
    dry_run: bool,
    reason: str,
    services: bool,
    installation: bool,
    path: str,
    all_projects: bool,
) -> None:
    """The single stop: graceful by default (runs in flight finish).

    ``--cut`` interrupts runs and requeues their tasks without counting a failed
    attempt; ``--role R`` stops only R. Processes come from the project registry.
    A full stop is journalled with its reason.


    ``--installation`` stops the installation dispatcher only; the engine and
    loop keep running. ``--services`` stops the loop and then every web UI
    and MCP server process of the project, however it was started.
    """
    if installation:
        from src.cli.commands_dispatcher import stop_dispatcher

        stop_dispatcher(_resolve_target_path(path), reason)
        return
    if services:
        from src.cli.commands_updown import stop_services

        for proj in _paths(path, all_projects):
            stop_services(Path(proj).resolve(), cut, dry_run)
        return
    if _open_core_mode():
        for proj in _paths(path, all_projects):
            _finish(
                _open_core_roles(proj, None, role)
                if dry_run
                else _open_core_roles(proj, False, role)
            )
        return
    _require_plugin()
    for proj in _paths(path, all_projects):
        if not dry_run:
            _journal_intervention(
                proj, "agents-stop", role=role, reason=reason, cut=cut
            )
        if role is None and not dry_run:
            from src.dispatcher_journal import InstallationJournal

            InstallationJournal(Path(proj).resolve()).append(
                "dispatcher/full-stop", {"reason": reason}
            )
        _finish(
            _call("worker_stop", proj, role=role, cut=cut, force=force, dry_run=dry_run)
        )


@agents_group.command(name="restart")
@click.option(
    "--timeout",
    type=click.FloatRange(min=0),
    default=600.0,
    show_default=True,
    help="Seconds to wait for the drain; timeout leaves the loop draining",
)
@click.option(
    "--cut",
    is_flag=True,
    help="Cut stop: interrupt the runs and requeue them instead of waiting for the drain",
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@_path_option
@dry_run_option
@yes_option
@implements(
    "COM-1749",
    "COM-1961",
    "MOD-011.restart_execution_loop",
    "COM-600",
    "COM-2730",
    note="reject before interrupting a running contour.",
)
def agents_restart(
    timeout: float, cut: bool, as_json: bool, path: str, dry_run: bool, yes: bool
) -> None:
    """Drain the execution loop with SIGTERM (never SIGKILL) and start it again.

    Reports the new loop pid and the worker heartbeats. When the drain times
    out the old loop keeps running and the command exits non-zero; ``--cut``
    (or confirming the offer, which ``--yes`` does without asking) interrupts
    and requeues the runs, then starts it. ``--dry-run`` names the restart and
    stops nothing.




    """
    require_usable_model_pool(path)
    _require_plugin()
    project = str(Path(path).resolve())
    if any(part.startswith(".release-check") for part in Path(project).parts):
        _finish(
            {
                "status": "error",
                "message": "agents restart excludes .release-check copies",
            },
            as_json,
        )
    if dry_run:
        _finish({"status": "dry-run", "would_restart": project, "cut": cut}, as_json)
        return
    _journal_intervention(project, "agents-restart")
    result = _call("worker_restart", project, timeout=timeout, cut=cut)
    if result.get("cut_available") and (
        yes
        or (
            not as_json
            and sys.stdin.isatty()
            and click.confirm(
                f"{result.get('message')}\nCut stop now (interrupt and requeue runs)?"
            )
        )
    ):
        _journal_intervention(project, "agents-restart-cut")
        result = _call("worker_restart", project, timeout=timeout, cut=True)
    _finish(result, as_json)


@agents_group.group(name="slots", invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@_path_option
@click.pass_context
@implements("COM-595", "COM-591")
def agents_slots(ctx: click.Context, as_json: bool, path: str) -> None:
    """Show slots busy/total per role and the worker permit pool.

    ``slots set R=N`` changes the slots. A fast read (``worker_slots_read``):
    no delivery status, engine, element index or methodology is built, no
    worker slot is created, nothing is written or dispatched.



    """
    ctx.meta["agents_path"] = path
    if ctx.invoked_subcommand is not None:
        return
    if _open_core_mode():
        result = _open_core_roles(path, None)
    else:
        result = _call("worker_slots_read", path)
    if result.get("status") == "error":
        _finish(result, as_json)
        return
    slots = {r: _slot_cell(i) for r, i in _roles_of(result).items()}
    pool = _permit_cell(result.get("permit_pool"))
    local = result.get("local_yaml") or {}
    persisted = {r: local.get(r) for r in slots}
    if as_json:
        click.echo(
            json.dumps(
                {**slots, "permit_pool": pool, "persisted": persisted},
                ensure_ascii=False,
            )
        )
        return
    for role, cell in slots.items():
        console.print(
            f"{role}: {cell} (persisted: {persisted[role] if persisted[role] is not None else '-'})"
        )
    console.print(f"permit pool: {pool}")


@agents_slots.command(name="set")
@click.argument("assignments", nargs=-1, required=True)
@click.option(
    "--persist/--no-persist",
    default=True,
    help="Write delivery.workers.<role>.count of local.yaml (default); "
    "--no-persist has no effect and is refused",
)
@click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(exists=True),
    help="Project path (default: the slots group's -p)",
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output")
@dry_run_option
@click.pass_context
@implements("COM-773", "COM-595", "COM-595.agents_slots_set", "COM-600")
def agents_slots_set(
    ctx: click.Context,
    assignments: tuple[str, ...],
    persist: bool,
    path: str | None,
    as_json: bool,
    dry_run: bool,
) -> None:
    """Set the slot count of roles: ``R=N [R=N ...]`` or ``R N``.

    Passes ``--persist`` to ``worker_set_slots`` (``_worker_set_slots_cmd``),
    which writes ``delivery.workers.<role>.count`` of local.yaml; the running
    loops apply the new counts without being restarted. An unknown role and
    a write without effect are refused and exit 1 (:func:`_finish`).




    """
    slots: dict[str, int] = {}
    if len(assignments) == 2 and "=" not in assignments[0] and assignments[1].isdigit():
        assignments = (f"{assignments[0]}={assignments[1]}",)
    for item in assignments:
        role, sep, num = item.partition("=")
        if not sep or not role or not num.isdigit():
            raise click.BadParameter(f"expected R=N or R N, got {item!r}")
        slots[role] = int(num)
    project = path or ctx.meta.get("agents_path", ".")
    if dry_run:
        _finish({"status": "dry-run", "would_set": slots, "path": project}, as_json)
        return
    _finish(_call("worker_set_slots", project, slots=slots, persist=persist), as_json)


@cli.command(name="start")
@click.option(
    "--no-ui",
    is_flag=True,
    help="Start delivery contours only (without web UI or client registration)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would start without starting any process or writing files",
)
@_path_option
@_all_option
@click.option(
    "--backend",
    type=click.Choice(["python", "se-server", "se-loop", "rust"], case_sensitive=False),
    default=None,
    help="Contour backend (python, se-server, se-loop, or rust; overrides local.yaml)",
)
@json_output_option
def cli_start(
    no_ui: bool,
    dry_run: bool,
    path: str,
    all_projects: bool,
    backend: str | None = None,
) -> dict[str, Any] | None:
    """Start the project's full stack (MCP, web UI, delivery engine, and workers)."""
    targets = _paths(path, all_projects)
    if not dry_run and not _open_core_mode():
        for proj in targets:
            require_usable_model_pool(proj)
    if no_ui:
        results: list[dict[str, Any]] = []
        for proj in targets:
            res = agents_start.callback(  # type: ignore[misc]
                None, False, False, None, dry_run, proj, False, backend=backend
            )
            if isinstance(res, dict):
                results.append(res)
        if not results:
            return None
        return (
            results[0]
            if len(results) == 1
            else {"dry_run": dry_run, "projects": results}
        )
    from src.cli.commands_updown import start_services

    reports = [start_services(Path(proj).resolve(), dry_run) for proj in targets]
    if not reports:
        return None
    return (
        reports[0] if len(reports) == 1 else {"dry_run": dry_run, "projects": reports}
    )


@cli.command(name="stop")
@click.option(
    "--cut", is_flag=True, help="Interrupt runs; their tasks return to the queue"
)
@click.option("--force", is_flag=True, help="SIGKILL instead of SIGTERM")
@click.option(
    "--no-ui",
    is_flag=True,
    help="Stop delivery contours only (leave web UI and MCP server running)",
)
@click.option("--dry-run", is_flag=True, help="Show what would be stopped")
@click.option("--reason", default="operator", help="Recorded for a full stop")
@_path_option
@_all_option
@json_output_option
def cli_stop(
    cut: bool,
    force: bool,
    no_ui: bool,
    dry_run: bool,
    reason: str,
    path: str,
    all_projects: bool,
) -> None:
    """Stop the project's full stack (workers, delivery engine, MCP, and web UI)."""
    if no_ui:
        agents_stop.callback(  # type: ignore[misc]
            None, cut, force, dry_run, reason, False, False, path, all_projects
        )
        return
    from src.cli.commands_updown import stop_services

    for proj in _paths(path, all_projects):
        stop_services(Path(proj).resolve(), cut, dry_run)
