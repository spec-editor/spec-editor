"""Services of a project behind ``agents start --services`` and ``agents stop --services``.

Start registers the detected agent clients (the one registration of COM-1321), installs the
spec-editor skill, starts the MCP server and web UI, starts the execution loop when the
commercial plugin is present, and prints both addresses. Start keeps its processes in the
project's registry record, so a second start starts nothing. Stop ends the loop through the
stop of COM-774 and then every web UI and MCP server process of this project, recorded or
not; other projects are untouched.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import click

from src.tracing import implements, implements_module

implements_module("COM-2129", "COM-2130", "COM-2271")


SKILL_TEXT = """\
---
name: spec-editor
description: Work with the spec-editor project model through its MCP server (specEditor).
---

# spec-editor

Read and change the project's requirements model only through the `specEditor` MCP tools
(`search_elements`, `read_element`, `find_related`, `write_element`, ...). Search before you
create, and keep element ids in the code that implements them.
"""
_SKILL_PATH = Path(".claude") / "skills" / "spec-editor" / "SKILL.md"


def _key(project: Path) -> str:
    from src.config.project_identity import load_project_identity

    return load_project_identity(project, store_id=False).key


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _processes(project: Path) -> dict[str, int]:
    from src.config.project_registry import _load, registry_home

    rec = _load(registry_home()).get(_key(project)) or {}
    return dict(rec.get("processes") or {})


@implements("COM-2789", note="retain the affected key in registry-write refusals.")
def _record_process(project: Path, kind: str, pid: int | None) -> None:
    from src.config.project_registry import _load, _save, registry_home

    root = registry_home()
    projects = _load(root)
    procs = projects.setdefault(_key(project), {}).setdefault("processes", {})
    if pid is None:
        procs.pop(kind, None)
    else:
        procs[kind] = pid
    _save(root, projects, key=_key(project))


def _addresses(project: Path) -> dict[str, str]:
    from src.config.project_registry import project_ports

    ports = project_ports(project)
    return {
        "mcp": f"http://127.0.0.1:{ports['mcp']}/mcp",
        "web": f"http://127.0.0.1:{ports['ui']}",
    }


def _install_skill(project: Path, dry_run: bool) -> str:
    target = project / _SKILL_PATH
    if target.is_file() and target.read_text(encoding="utf-8") == SKILL_TEXT:
        return "unchanged"
    if dry_run:
        return "would write"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(SKILL_TEXT, encoding="utf-8")
    return "written"


@implements("COM-2881")
def _spawn(project: Path, args: list[str]) -> int:
    env = {**os.environ, "SPEC_EDITOR_PROJECT": str(project)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.main", *args],
        env=env,
        cwd=str(project),
        start_new_session=True,
        stdin=subprocess.DEVNULL,
    )
    wait = getattr(proc, "wait", None)
    if callable(wait):
        threading.Thread(target=wait, daemon=True).start()
    return proc.pid


def _service_commands(project: Path) -> dict[str, list[str]]:
    from src.config.project_registry import project_ports

    ports = project_ports(project)
    p = str(project)
    return {
        "mcp": ["mcp", "-p", p, "--transport", "http", "--port", str(ports["mcp"])],
        "ui": ["ui", "-p", p, "--port", str(ports["ui"]), "--no-open"],
    }


def _licensed() -> bool:
    from src.cli.commands_agents import commercial_plugin_present

    return commercial_plugin_present()


def _recorded_ports(project: Path) -> dict[str, int] | None:
    from src.config.project_registry import _load, registry_home

    try:
        rec = _load(registry_home()).get(_key(project)) or {}
    except (OSError, ValueError):
        return None
    ports = rec.get("ports")
    if isinstance(ports, dict) and "mcp" in ports and "ui" in ports:
        return {"mcp": int(ports["mcp"]), "ui": int(ports["ui"])}
    return None


@implements("COM-600")
def start_services(project: Path, dry_run: bool) -> dict[str, Any]:
    """Register agent clients, install the skill, start the services and print their addresses."""
    from src.cli.mcp_clients import CLIENTS
    from src.cli.mcp_install import install

    report: dict[str, Any] = {"dry_run": dry_run}
    names = [n for n, c in CLIENTS.items() if c.detected()]
    report["clients"] = {
        name: status for name, _f, status in install(project, names, dry_run=dry_run)
    }
    report["skill"] = _install_skill(project, dry_run)
    procs = _processes(project)
    services: dict[str, str] = {}
    if dry_run:
        kinds = ["mcp", "ui"]
        if _licensed():
            kinds.append("loop")
        for kind in kinds:
            if _alive(procs.get(kind)):
                services[kind] = f"running (pid {procs[kind]})"
            else:
                services[kind] = "would start"
        ports = _recorded_ports(project)
        report["addresses"] = (
            {
                "mcp": f"http://127.0.0.1:{ports['mcp']}/mcp",
                "web": f"http://127.0.0.1:{ports['ui']}",
            }
            if ports is not None
            else {
                "mcp": "http://127.0.0.1:<auto>/mcp",
                "web": "http://127.0.0.1:<auto>",
            }
        )
    else:
        commands = _service_commands(project)
        if _licensed():
            commands["loop"] = ["agents", "start", "-p", str(project)]
        for kind, args in commands.items():
            if _alive(procs.get(kind)):
                services[kind] = f"running (pid {procs[kind]})"
            else:
                pid = _spawn(project, args)
                _record_process(project, kind, pid)
                services[kind] = f"started (pid {pid})"
        report["addresses"] = _addresses(project)
    report["services"] = services
    for name, status in report["clients"].items():
        click.echo(f"client {name}: {status}")
    click.echo(f"skill: {report['skill']}")
    for kind, state in services.items():
        click.echo(f"{kind}: {state}")
    click.echo(f"MCP: {report['addresses']['mcp']}")
    click.echo(f"Web UI: {report['addresses']['web']}")
    return report


_STOP_TIMEOUT_S = 10.0


def _service_args(cmdline: list[str]) -> tuple[str, list[str]] | None:
    """``(kind, arguments)`` when ``cmdline`` runs a web UI or MCP server, else None."""
    if not cmdline:
        return None
    python = Path(cmdline[0]).name.lower().startswith("python")
    i = 0
    while python and i + 1 < len(cmdline):
        i += 1
        if cmdline[i] in ("-W", "-X"):  # the option's value is the next word
            i = min(i + 1, len(cmdline) - 1)
        elif cmdline[i] == "-m" or not cmdline[i].startswith("-"):
            break
    entry = Path(cmdline[i])
    args = cmdline[i + 1 :]
    if python and cmdline[i] == "-m" and args:
        module, args = args[0], args[1:]
        if module == "src.mcp.server":
            return "mcp", args
        if module not in ("src", "src.main"):
            return None
    elif entry.parts[-3:] == ("src", "mcp", "server.py"):
        return "mcp", args
    elif entry.name != "spec-editor" and entry.parts[-2:] != ("src", "main.py"):
        return None
    words = [j for j, a in enumerate(args) if not a.startswith("-")]
    if not words or args[words[0]] not in ("ui", "mcp"):
        return None
    kind, rest = args[words[0]], args[words[0] + 1 :]
    if kind == "mcp" and rest[:1] == ["install"]:
        return None
    return kind, rest


def _served_project(kind: str, args: list[str], proc: Any) -> Path:
    """The project a service process serves: ``-p``, else its environment or folder."""
    from src.config.engine import resolve_project_path

    given = None
    for i, arg in enumerate(args):
        if arg in ("-p", "--path"):
            given = "".join(args[i + 1 : i + 2])
        elif arg.startswith("--path="):
            given = arg.partition("=")[2]
        elif arg.startswith("-p") and not arg.startswith("--"):
            given = arg[2:]
    if not given and kind == "mcp":
        environ = proc.environ()
        given = environ.get("SPEC_EDITOR_PROJECT") or environ.get("E2E_PROJECT_DIR")
    path = Path(given or ".")
    if not path.is_absolute():
        path = Path(proc.cwd()) / path
    return (resolve_project_path(path.resolve()) or path).resolve()


@implements("COM-2130")
def _discover(project: Path) -> list[tuple[str, Any, bool]]:
    """``(kind, process, supervisor)`` of every live UI and MCP server of ``project``.

    Found by command line, with or without a registry record. A process whose
    project cannot be read is left alone.

    """
    import psutil

    from src.config.engine import resolve_project_path

    wanted = (resolve_project_path(project.resolve()) or project).resolve()
    found = []
    try:
        for proc in psutil.process_iter():
            if proc.pid == os.getpid():
                continue
            try:
                cmdline = proc.cmdline()
                service = _service_args(cmdline)
                if service and _served_project(*service, proc) == wanted:
                    found.append((service[0], proc, "--supervised" in cmdline))
            except (psutil.Error, OSError):
                continue
    except (psutil.Error, OSError) as exc:
        raise click.ClickException(f"cannot list processes: {exc}") from exc
    return found


def _terminate(processes: list[Any]) -> None:
    """SIGTERM, then SIGKILL what is still alive after the timeout."""
    import psutil

    alive = processes
    for send in ("terminate", "kill"):
        for proc in alive:
            try:
                getattr(proc, send)()  # psutil refuses a reused pid
            except psutil.NoSuchProcess:
                pass
        _gone, alive = psutil.wait_procs(alive, timeout=_STOP_TIMEOUT_S)
        if not alive:
            return
    pids = ", ".join(str(p.pid) for p in alive)
    raise click.ClickException(f"still running after SIGKILL: pid {pids}")


@implements("COM-2130")
def stop_services(project: Path, cut: bool, dry_run: bool) -> None:
    """Stop the loop, then every web UI and MCP server process of this project.

    The loop stops by the stop of COM-774 (graceful, ``--cut`` interrupts runs).

    """
    from src.cli.commands_agents import _call

    procs = _processes(project)
    if _licensed():
        result = _call("worker_stop", str(project), cut=cut, dry_run=dry_run)
        click.echo(f"loop: {result.get('status', 'ok')}")
        procs.pop("loop", None)
        if not dry_run:
            _record_process(project, "loop", None)
    found = _discover(project)
    targets = {(kind, int(pid)) for kind, pid in procs.items() if _alive(pid)}
    targets |= {(kind, proc.pid) for kind, proc, _ in found}
    if not dry_run:
        # A supervisor goes first, so it cannot bring a stopped server up again.
        _terminate([proc for _, proc, supervisor in found if supervisor])
        for kind, pid in procs.items():
            if _alive(pid):
                # What start_services started leads its own group; others may not.
                send = os.killpg if kind in ("ui", "mcp") else os.kill
                try:
                    send(int(pid), signal.SIGTERM)
                except OSError:
                    pass
            _record_process(project, kind, None)
        # Scan again: a supervisor may have started a child after the first scan.
        late = _discover(project)
        targets |= {(kind, proc.pid) for kind, proc, _ in late}
        _terminate([proc for _, proc, _ in late])
    verb = "would stop" if dry_run else "stopped"
    for kind, pid in sorted(targets):
        click.echo(f"{kind}: {verb} (pid {pid})")
    for kind in ("ui", "mcp"):
        if not any(k == kind for k, _ in targets):
            click.echo(f"{kind}: not running")
