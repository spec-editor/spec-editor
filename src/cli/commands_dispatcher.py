"""Installation dispatcher behind ``agents start|stop|status --installation``, the generated service units and ``account show``.

The dispatcher supervises the engine and execution loop of the home project
(:mod:`src.dispatcher`). ``agents start --installation`` runs the supervision loop in the foreground
(the launchd / systemd unit does exactly that); ``--unit`` prints or writes the
generated unit instead of any hand-written script.


"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import click
from rich.console import Console

from src.cli.commands_chatgpt import account_group
from src.cli.options import json_output_option
from src.tracing import implements, implements_module

implements_module("COM-1273", "COM-3109")


console = Console()
LABEL = "com.spec-editor.dispatcher"
PID_FILE = "dispatcher.pid"
SUPERVISE_INTERVAL_SECONDS = 10.0


def _pid_path(home: Path) -> Path:
    return home / "runtime" / PID_FILE


def running_pid(home: Path) -> int | None:
    """Pid of a live dispatcher of ``home``, else ``None``."""
    try:
        pid = int(_pid_path(home).read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    return pid


def launchd_unit(home: Path, python: str = sys.executable) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>{python}</string><string>-m</string><string>src.main</string>
    <string>agents</string><string>start</string><string>--installation</string><string>--path</string><string>{home}</string>
  </array>
  <key>WorkingDirectory</key><string>{home}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
"""


def systemd_unit(home: Path, python: str = sys.executable) -> str:
    return f"""[Unit]
Description=Spec Editor installation dispatcher

[Service]
WorkingDirectory={home}
ExecStart={python} -m src.main agents start --installation --path {home}
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


@implements("COM-3109")
def _process_ops(home: Path):
    from src.dispatcher import ProcessOps
    from src.mcp.control_contour import (
        control_port,
        engine_process_pid,
        ensure_control_contour,
        served_project,
        start_engine_process,
        stop_control_contour,
        stop_engine_process,
        supervisor_pid,
    )

    def alive(kind: str) -> int | None:
        from src.cli.commands_agents import _call

        if kind == "engine":
            return engine_process_pid(home)
        if kind == "mcp":
            serving = served_project(control_port(home)) == str(home.resolve())
            return supervisor_pid(home) or (1 if serving else None)
        status = _call("delivery_status", str(home))
        return (
            1
            if (status.get("loops") or status.get("contours"))
            and status.get("status") != "error"
            else None
        )

    def start(kind: str) -> int:
        from src.cli.commands_agents import _call

        if kind == "engine":
            result = start_engine_process(home)
            pid = result.get("pid")
            return int(pid) if isinstance(pid, int) else (engine_process_pid(home) or 0)
        if kind == "mcp":
            ensure_control_contour(home)
            return supervisor_pid(home) or 0
        _call("worker_start", str(home))
        return 1

    def stop(kind: str) -> None:
        from src.cli.commands_agents import _call

        if kind == "engine":
            stop_engine_process(home)
            return
        if kind == "mcp":
            stop_control_contour(home)
            return
        if kind == "loop":
            _call("worker_stop", str(home))

    return ProcessOps(alive=alive, start=start, stop=stop)


@implements("COM-3109")
def _registered_ops(key: str, record: dict):
    """Own-process-group, explicit-environment ops for one registered project (never signals others)."""
    import signal
    import subprocess

    from src.config.project_registry import _load, _save, registry_home
    from src.dispatcher import ProcessOps, project_env, resolve_engine_url
    from src.mcp.control_contour import (
        control_port,
        engine_process_pid,
        register_engine_process,
        unregister_engine_process,
    )

    root, path = registry_home(), record["path"]
    cmds = {
        "engine": ["-m", "src.mcp.engine_process", "-p", path, "--key", key],
        "loop": ["-m", "src.main", "agents", "start", "-p", path],
    }

    def pids() -> dict:
        return (_load(root).get(key) or {}).get("processes") or {}

    def alive(kind: str) -> int | None:
        pid = pids().get(kind)
        if pid is not None:
            try:
                os.kill(int(pid), 0)
            except (OSError, TypeError, ValueError):
                pid = None
            else:
                return int(pid)
        if kind == "engine":
            return engine_process_pid(path)
        return None

    @implements("COM-2789", note="retain the affected key in registry-write refusals.")
    def start(kind: str) -> int:
        if kind == "loop":
            from src.cli.commands_agents import (
                PLUGIN_MISSING_NOTICE,
                commercial_plugin_present,
            )

            if not commercial_plugin_present():  # agents step skipped, server/UI go on
                console.print(PLUGIN_MISSING_NOTICE)
                return 0
        argv = (
            [
                "-m",
                "src.main",
                "mcp",
                "-p",
                path,
                "--transport",
                "http",
                "--port",
                str(record.get("port") or control_port(path)),
                "--key",
                key,
                "--supervised",
            ]
            if kind == "mcp"
            else cmds[kind]
        )
        env = project_env(key, resolve_engine_url(path, record), path, dict(os.environ))
        proc = subprocess.Popen(
            [sys.executable, *argv], env=env, cwd=path, start_new_session=True
        )
        wait = getattr(proc, "wait", None)
        if callable(wait):
            threading.Thread(target=wait, daemon=True).start()
        if kind == "engine":
            register_engine_process(path, proc.pid)
        projects = _load(root)
        projects[key].setdefault("processes", {})[kind] = proc.pid
        _save(root, projects, key=key)
        return proc.pid

    def stop(kind: str) -> None:
        pid = alive(kind)
        if pid:
            try:
                os.killpg(
                    os.getpgid(pid), signal.SIGTERM
                )  # the project's own group only
            except OSError:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            if kind == "engine":
                unregister_engine_process(path, pid)

    return ProcessOps(alive=alive, start=start, stop=stop)


@implements("COM-600")
def run_dispatcher(
    home: Path, unit: str | None, *, dry_run: bool = False
) -> dict[str, object] | None:
    """Run the supervision loop (adopts a running engine and loop); ``unit`` prints a service unit."""
    if unit:
        click.echo(launchd_unit(home) if unit == "launchd" else systemd_unit(home))
        return None
    if dry_run:
        from src.config.project_registry import project_list, registry_home

        pid = running_pid(home)
        if pid:
            console.print(f"dispatcher: already running (pid {pid})", soft_wrap=True)
        else:
            console.print(f"dispatcher: would start (home: {home})", soft_wrap=True)
        projects = project_list(registry_home())
        for key, rec in sorted(projects.items()):
            console.print(
                f"  project {key}: would supervise engine and loop ({rec.get('path', '')})",
                soft_wrap=True,
            )
        console.print("[dim]Dry run — no processes were started.[/dim]")
        return {
            "dry_run": True,
            "mode": "installation",
            "home": str(home),
            "dispatcher": f"running (pid {pid})" if pid else "would start",
            "projects": sorted(projects),
        }
    if running_pid(home):
        console.print(f"dispatcher already running (pid {running_pid(home)})")
        return None
    from src.config.project_registry import project_list, registry_home
    from src.dispatcher import (
        Dispatcher,
        ProcessOps,
        journal_emit,
        poll_installation_usage_if_due,
        supervise_registered_projects,
    )
    from src.extensions.symbols import PluginUnavailableError

    _pid_path(home).parent.mkdir(parents=True, exist_ok=True)
    _pid_path(home).write_text(str(os.getpid()))
    emit = journal_emit(home)
    dispatchers: dict[str, Dispatcher] = {}
    last_polled_at = None
    try:
        while True:
            for key, rec in project_list(registry_home()).items():
                dispatchers.setdefault(
                    key, Dispatcher(_registered_ops(key, rec), emit, project=key)
                )
            supervise_registered_projects(dispatchers)
            try:
                last_polled_at = poll_installation_usage_if_due(
                    Dispatcher(
                        ProcessOps(lambda k: None, lambda k: 0),
                        emit,
                        project="installation",
                    ),
                    home,
                    last_polled_at,
                )
            except PluginUnavailableError:
                pass  # no cycle plugin: nothing to poll
            time.sleep(SUPERVISE_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        pass
    finally:
        _pid_path(home).unlink(missing_ok=True)
    return None


def stop_dispatcher(home: Path, reason: str) -> None:
    """Stop the dispatcher; the engine and loop keep running (journalled with a reason)."""
    import signal

    from src.dispatcher_journal import InstallationJournal

    pid = running_pid(home)
    InstallationJournal(home).record_intervention("dispatcher-stop", reason=reason)
    if pid:
        os.kill(pid, signal.SIGTERM)
    console.print(
        f"dispatcher stopped (pid {pid})" if pid else "dispatcher not running"
    )


@implements("COM-1390", "COM-2271")
def show_project_figures(home: Path, as_json: bool) -> None:
    """``agents status --installation --all``: the status figures of every registry project."""
    from src.config.project_registry import registry_home, select_projects
    from src.dispatcher import installation_ops_report

    records = select_projects(registry_home(), key=None, all_projects=True)
    report = installation_ops_report(home, records, _registered_ops)
    if as_json:
        click.echo(json.dumps(report))
        return
    for key, figures in report.items():
        click.echo(f"{key}: " + " ".join(f"{n}={v}" for n, v in figures.items()))


def show_dispatcher(home: Path) -> None:
    """Show whether the dispatcher runs and its last journal events."""
    from src.dispatcher_journal import read_events

    pid = running_pid(home)
    console.print(f"dispatcher: {f'running (pid {pid})' if pid else 'stopped'}")
    for e in read_events(home, "dispatcher/")[-5:]:
        console.print(f"{e['kind']} {e['payload']}")


@account_group.command(name="show", hidden=True)
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Home project"
)
@click.option("--limit", default=100.0, help="Common window limit, percent")
@click.option("--minimum", default=0.0, help="Guaranteed minimum share per project")
@click.option(
    "--registered",
    "projects",
    multiple=True,
    help="Registered project, in the owner's order",
)
@json_output_option
@implements("COM-1358", "COM-600")
def resources_show(
    path: str, limit: float, minimum: float, projects: tuple[str, ...]
) -> None:
    """Print accounts by alias, their windows, and each project's share."""
    from src.config.layered_settings import load_accounts, read_project_settings
    from src.providers.provider_setup import exclude_tool_roles
    from src.resources import compute_project_shares

    accounts = load_accounts()
    if accounts:
        excluded = exclude_tool_roles(accounts)
        for alias, rec in accounts.items():
            note = (
                f" excluded from tool roles: {excluded[alias]}"
                if alias in excluded
                else ""
            )
            probe = (rec.get("mcp_probe") or {}).get("status", "unknown")
            console.print(
                f"{alias}: {rec.get('provider')} tariff={rec.get('tariff')} resets={rec.get('weekly_reset')} mcp_probe={probe}{note}",
                soft_wrap=True,
            )
    else:
        settings = read_project_settings(Path(path).resolve())
        raw_llm = settings.get("llm")
        llm = raw_llm if isinstance(raw_llm, dict) else {}
        default_provider = llm.get("provider")
        raw_models = llm.get("models")
        models = (
            [m for m in raw_models if isinstance(m, dict)]
            if isinstance(raw_models, list)
            else []
        )
        if models:
            for rec in models:
                aid = rec.get("account_id") or rec.get("id") or "default"
                prov = rec.get("provider") or default_provider or "unknown"
                model = rec.get("model") or "-"
                suffix = (
                    f" disabled_until={rec['disabled_until']}"
                    if rec.get("disabled_until")
                    else ""
                )
                console.print(
                    f"{aid}: provider={prov} model={model}{suffix}",
                    markup=False,
                    soft_wrap=True,
                )
            console.print("[dim]Run 'spec-editor account status' for live quota.[/dim]")
        elif default_provider:
            console.print(
                f"Active provider: {default_provider} (no per-account records in local.yaml). "
                "Run 'spec-editor account status' for live quota.",
                markup=False,
                soft_wrap=True,
            )
        else:
            console.print(
                "No accounts configured. Run 'spec-editor account login' to connect one.",
                markup=False,
            )
    for name, share in compute_project_shares(
        list(projects), limit, minimum=minimum
    ).items():
        console.print(f"  {name}: share {share:.1f}%")
