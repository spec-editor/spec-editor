"""Services of a project behind ``agents start --services`` and ``agents stop --services``.

Start registers the detected agent clients (the one registration of COM-1321), installs the
spec-editor skill, starts the MCP server and web UI, starts the execution loop when the
commercial plugin is present, and prints both addresses. Start keeps its processes in the
project's registry record, so a second start starts nothing. Stop ends the loop through the
stop of COM-774 and then every web UI and MCP server process of this project, recorded or
not; other projects are untouched.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import click

from src.tracing import implements, implements_module

implements_module("COM-2129", "COM-2130", "COM-2271", "COM-3098")


SKILLS_DIR = Path(".agents") / "skills"
_LEGACY_SKILL_DIR = Path(".claude") / "skills" / "spec-editor"
_MANAGED_HASH_RE = re.compile(
    r"^<!-- spec-editor-managed: sha256=([0-9a-f]{64}) -->\n",
    re.MULTILINE,
)

WORKFLOW_SKILLS: dict[str, tuple[str, str]] = {
    "spec-editor-read-context": (
        "Read the requirements, components, and acceptance criteria for a file or task before changing code.",
        """\
# Read Requirements and Criteria Before Changing Code

Before editing any file or starting a task, inspect the governing specification elements through the `specEditor` MCP server:

1. Call `search_elements` with keywords from the task or file path, and `code_bindings` to find elements already bound to the files you plan to touch.
2. Call `read_element` with `deep=true` on each matching element and `element_attributes` to read its `acceptance` criteria and `code_contract`.
3. Call `find_related` and `impact_report` to see dependent requirements, constraints, and downstream elements affected by the change.
4. Keep every implemented element ID marked in code (`@implements("<ID>")`, `implements_module("<ID>")`, `data-spec-id="<ID>"`, or `// @implements <ID>`).
""",
    ),
    "spec-editor-write-source": (
        "File a SRC-* source element for a new need, change request, or bug report in the spec-editor project model.",
        """\
# File a Source for a New Need or Bug

Record a new requirement, feature request, or bug report in the project model through the `specEditor` MCP server:

1. Search first with `search_elements` and `list_aspect` (`aspect_name="sources"`) to avoid duplicating an existing source.
2. Create the source element with `write_element` in the `sources` aspect, preserving the original request wording and adding a concise title.
3. Read the created element back with `read_element` and link it to affected components or requirements using `add_relationship` (or `find_related` to inspect existing links).
4. If the request is ambiguous, call `request_clarification` with concrete options.
""",
    ),
    "spec-editor-check-change": (
        "Check a code change against the acceptance criteria and traceability of every touched spec element.",
        """\
# Check a Change Against Touched Elements' Criteria

After modifying code, verify that the change satisfies every touched element's criteria and traceability rules:

1. Run `impact_report` (or inspect changed `@implements` markers with `code_bindings`) to list all elements touched by your change.
2. Read each touched element's criteria with `read_element` and `element_attributes`, and run the acceptance commands declared on those elements.
3. Call `verify_implements`, `verify_traceability`, and `run_validate` (or run `spec-editor validate`) to confirm markers, links, and model integrity.
4. Report any failing criterion or unresolved traceability finding with its element ID and command output.
""",
    ),
    "spec-editor-show-unproved": (
        "Show what acceptance criteria, code bindings, or verification checks are still unproved for an element.",
        """\
# Show What Is Still Unproved for an Element

Inspect an element to identify missing proof, unverified acceptance criteria, or broken bindings:

1. Call `read_element` with `deep=true` and `element_attributes` for the target element ID to list its acceptance criteria, status, and tags.
2. Call `code_bindings` and `coverage_divergence` to check whether the element has resolvable implementation and test bindings.
3. Call `prerequisites_get`, `verify_implements`, `verify_traceability`, and `run_validate` to find open dependencies, missing markers, or validation findings.
4. Summarize every criterion, prerequisite, or binding that still lacks passing verification.
""",
    ),
}


def _render_workflow_skill(name: str, description: str, body: str) -> str:
    """Render a managed workflow SKILL.md with YAML frontmatter and a content digest."""
    frontmatter = f"---\nname: {name}\ndescription: {description}\n---\n"
    canonical = frontmatter + "\n" + body
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{frontmatter}<!-- spec-editor-managed: sha256={digest} -->\n\n{body}"


def _is_user_edited_skill(text: str) -> bool:
    """True when an existing SKILL.md was edited by the user rather than written by spec-editor."""
    match = _MANAGED_HASH_RE.search(text)
    if match is None:
        return True
    stripped = _MANAGED_HASH_RE.sub("", text, count=1)
    digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()
    return digest != match.group(1)


def _remove_empty_dirs(path: Path, stop_at: Path) -> None:
    """Remove empty directories walking upward from ``path`` without crossing ``stop_at``."""
    cur = path
    stop = stop_at.resolve()
    while cur.resolve() != stop and cur.exists():
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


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


@implements("COM-2129")
def _install_skills(
    project: Path, dry_run: bool, clients: list[str] | None = None
) -> dict[str, Any]:
    """Install workflow skills in ``.agents/skills/`` and link detected assistants."""
    from src.cli.mcp_clients import CLIENTS

    detected = (
        [n for n, c in CLIENTS.items() if c.detected()]
        if clients is None
        else list(clients)
    )
    skills_root = project / SKILLS_DIR
    skills_status: dict[str, str] = {}
    kept_edited: list[str] = []

    for name, (description, body) in WORKFLOW_SKILLS.items():
        target = skills_root / name / "SKILL.md"
        rendered = _render_workflow_skill(name, description, body)
        if target.is_file():
            current = target.read_text(encoding="utf-8")
            if current == rendered:
                skills_status[name] = "unchanged"
            elif _is_user_edited_skill(current):
                skills_status[name] = "kept (edited)"
                kept_edited.append(str(target.relative_to(project)))
            else:
                if dry_run:
                    skills_status[name] = "would refresh"
                else:
                    target.write_text(rendered, encoding="utf-8")
                    skills_status[name] = "refreshed"
        else:
            if dry_run:
                skills_status[name] = "would write"
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(rendered, encoding="utf-8")
                skills_status[name] = "written"

    legacy_status: str | None = None
    legacy_dir = project / _LEGACY_SKILL_DIR
    legacy_file = legacy_dir / "SKILL.md"
    if legacy_file.is_file():
        if dry_run:
            legacy_status = "would remove"
        else:
            legacy_file.unlink()
            _remove_empty_dirs(legacy_dir, project)
            legacy_status = "removed"

    links_status: dict[str, str] = {}
    seen_dirs: set[Path] = set()
    for client_name in detected:
        client = CLIENTS.get(client_name)
        if client is None:
            continue
        link_dir = client.skills_path(project)
        if link_dir is None or link_dir in seen_dirs:
            continue
        seen_dirs.add(link_dir)
        for name in WORKFLOW_SKILLS:
            link_path = link_dir / name
            rel_link = str(link_path.relative_to(project))
            target_dir = skills_root / name
            rel_target = Path(os.path.relpath(target_dir, link_dir))
            if link_path.is_symlink():
                if Path(os.readlink(link_path)) == rel_target:
                    links_status[rel_link] = "unchanged"
                elif dry_run:
                    links_status[rel_link] = "would link"
                else:
                    link_path.unlink()
                    link_path.symlink_to(rel_target)
                    links_status[rel_link] = "linked"
            elif link_path.exists():
                links_status[rel_link] = "kept (existing)"
            elif dry_run:
                links_status[rel_link] = "would link"
            else:
                link_dir.mkdir(parents=True, exist_ok=True)
                link_path.symlink_to(rel_target)
                links_status[rel_link] = "linked"

    return {
        "skills": skills_status,
        "links": links_status,
        "kept_edited": kept_edited,
        "legacy_removed": legacy_status,
    }


@implements("COM-2881")
def _spawn(project: Path, args: list[str]) -> int:
    env = {**os.environ, "SPEC_EDITOR_PROJECT": str(project)}
    name = args[0] if args else "service"
    log_path = project / "logs" / f"{name}.log"
    log_fh = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8")
    except OSError:
        log_fh = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "src.main", *args],
            env=env,
            cwd=str(project),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
    finally:
        if log_fh is not None:
            log_fh.close()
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


@implements("COM-2129")
def _native_receiver_dry_run_state(project: Path, procs: dict[str, int]) -> str | None:
    """Return dry-run status for a migrated project's native receiver, or None if inactive."""
    try:
        from spec_editor_core_bridge import receiver as native_receiver
    except ImportError:
        return None
    resolved = str(project.resolve())
    if not native_receiver.enabled(resolved):
        return None
    from src.mcp.control_contour import _native_receiver_ready

    if _native_receiver_ready(native_receiver, resolved):
        pid = procs.get("receiver")
        if _alive(pid):
            return f"running (pid {pid})"
        try:
            status = native_receiver.receiver_status(resolved)
        except Exception:
            status = {}
        status_pid = status.get("pid") if isinstance(status, dict) else None
        if isinstance(status_pid, int):
            return f"running (pid {status_pid})"
        return "running"
    return "would start"


@implements("COM-2129")
def _ensure_start_native_receiver(project: Path, procs: dict[str, int]) -> str | None:
    """Ensure the native receiver is running for a migrated project and record its PID."""
    try:
        from spec_editor_core_bridge import receiver as native_receiver
    except ImportError:
        return None
    resolved = str(project.resolve())
    if not native_receiver.enabled(resolved):
        return None
    from src.mcp.control_contour import _native_receiver_ready, ensure_native_receiver

    recorded_pid = procs.get("receiver")
    if _native_receiver_ready(native_receiver, resolved):
        if _alive(recorded_pid):
            return f"running (pid {recorded_pid})"
        try:
            status = native_receiver.receiver_status(resolved)
        except Exception:
            status = {}
        status_pid = status.get("pid") if isinstance(status, dict) else None
        if isinstance(status_pid, int):
            return f"running (pid {status_pid})"
        return "running"

    result = ensure_native_receiver(resolved)
    status_kind = result.get("status")
    if status_kind in ("unavailable", "inactive"):
        return None
    if status_kind == "already_ready":
        if _alive(recorded_pid):
            return f"running (pid {recorded_pid})"
        return "running"
    pid = result.get("pid")
    if result.get("backend") == "ensure_receiver" or not isinstance(pid, int):
        try:
            status = native_receiver.receiver_status(resolved)
            status_pid = status.get("pid") if isinstance(status, dict) else None
            if isinstance(status_pid, int):
                pid = status_pid
        except Exception:
            pass
    if isinstance(pid, int):
        _record_process(project, "receiver", pid)
        return f"started (pid {pid})"
    return "started"


@implements("COM-600", "COM-2129")
def start_services(project: Path, dry_run: bool) -> dict[str, Any]:
    """Register agent clients, install workflow skills, start services and print addresses."""
    from src.cli.mcp_clients import CLIENTS
    from src.cli.mcp_install import install

    report: dict[str, Any] = {"dry_run": dry_run}
    names = [n for n, c in CLIENTS.items() if c.detected()]
    report["clients"] = {
        name: status for name, _f, status in install(project, names, dry_run=dry_run)
    }
    report["skills"] = _install_skills(project, dry_run, clients=names)
    procs = _processes(project)
    services: dict[str, str] = {}
    if dry_run:
        kinds = ["ui", "loop"] if _licensed() else ["mcp", "ui"]
        for kind in kinds:
            if _alive(procs.get(kind)):
                services[kind] = f"running (pid {procs[kind]})"
            else:
                services[kind] = "would start"
        receiver_state = _native_receiver_dry_run_state(project, procs)
        if receiver_state is not None:
            services["receiver"] = receiver_state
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
            commands.pop("mcp", None)
            commands["loop"] = ["agents", "start", "-p", str(project)]
        for kind, args in commands.items():
            if _alive(procs.get(kind)):
                services[kind] = f"running (pid {procs[kind]})"
            else:
                pid = _spawn(project, args)
                _record_process(project, kind, pid)
                services[kind] = f"started (pid {pid})"
        receiver_state = _ensure_start_native_receiver(project, procs)
        if receiver_state is not None:
            services["receiver"] = receiver_state
        report["addresses"] = _addresses(project)
    report["services"] = services
    for name, status in report["clients"].items():
        click.echo(f"client {name}: {status}")
    skill_report = report["skills"]
    changed_skills = {
        k: v for k, v in skill_report["skills"].items() if v != "unchanged"
    }
    changed_links = {k: v for k, v in skill_report["links"].items() if v != "unchanged"}
    if (
        not changed_skills
        and not changed_links
        and not skill_report["kept_edited"]
        and not skill_report["legacy_removed"]
    ):
        click.echo("skills: unchanged")
    else:
        for name, status in changed_skills.items():
            if status != "kept (edited)":
                click.echo(f"skill {name}: {status}")
        for rel_path in skill_report["kept_edited"]:
            click.echo(f"skill {rel_path}: kept (edited)")
        if skill_report["legacy_removed"]:
            click.echo(
                f"skill {_LEGACY_SKILL_DIR / 'SKILL.md'}: {skill_report['legacy_removed']}"
            )
        for rel_link, status in changed_links.items():
            click.echo(f"skill link {rel_link}: {status}")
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


@implements("COM-3098")
def remove_workflow_skills(project: Path, dry_run: bool) -> dict[str, Any]:
    """Remove only installed spec-editor workflow skills and assistant links."""
    from src.cli.mcp_clients import CLIENTS

    skills_root = project / SKILLS_DIR
    removed_links: dict[str, str] = {}
    removed_skills: dict[str, str] = {}
    action = "would remove" if dry_run else "removed"

    seen_dirs: set[Path] = set()
    for client in CLIENTS.values():
        link_dir = client.skills_path(project)
        if link_dir is None or link_dir in seen_dirs:
            continue
        seen_dirs.add(link_dir)
        for name in WORKFLOW_SKILLS:
            link_path = link_dir / name
            if not link_path.is_symlink():
                continue
            expected_target = (skills_root / name).resolve()
            actual_target = (link_path.parent / os.readlink(link_path)).resolve()
            if actual_target != expected_target:
                continue
            rel_link = str(link_path.relative_to(project))
            if not dry_run:
                link_path.unlink()
            removed_links[rel_link] = action
        if not dry_run and link_dir.is_dir():
            _remove_empty_dirs(link_dir, project)

    for name in WORKFLOW_SKILLS:
        skill_dir = skills_root / name
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            continue
        if not dry_run:
            shutil.rmtree(skill_dir)
        removed_skills[name] = action

    if not dry_run and skills_root.is_dir():
        _remove_empty_dirs(skills_root, project)

    return {"skills": removed_skills, "links": removed_links}


@implements("COM-2130", "COM-3098")
def stop_services(project: Path, cut: bool, dry_run: bool) -> None:
    """Stop the loop, then every web UI and MCP server process of this project.

    The loop stops by the stop of COM-774 (graceful, ``--cut`` interrupts runs).
    Also removes installed spec-editor workflow skills and assistant links (COM-3098).

    """
    from src.cli.commands_agents import _call

    procs = _processes(project)
    receiver_pid = procs.pop("receiver", None)
    if _licensed():
        result = _call("worker_stop", str(project), cut=cut, dry_run=dry_run)
        click.echo(f"loop: {result.get('status', 'ok')}")
        procs.pop("loop", None)
        if not dry_run:
            _record_process(project, "loop", None)
    found = _discover(project)
    targets = {(kind, int(pid)) for kind, pid in procs.items() if _alive(pid)}
    targets |= {(kind, proc.pid) for kind, proc, _ in found}
    if receiver_pid is not None and _alive(receiver_pid):
        targets.add(("receiver", int(receiver_pid)))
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
        if receiver_pid is not None:
            if _alive(receiver_pid) and int(receiver_pid) != os.getpid():
                import psutil

                try:
                    _terminate([psutil.Process(int(receiver_pid))])
                except psutil.NoSuchProcess:
                    pass
            _record_process(project, "receiver", None)
    removed = remove_workflow_skills(project, dry_run)
    for name, status in removed["skills"].items():
        click.echo(f"skill {name}: {status}")
    for rel_link, status in removed["links"].items():
        click.echo(f"skill link {rel_link}: {status}")
    verb = "would stop" if dry_run else "stopped"
    for kind, pid in sorted(targets):
        click.echo(f"{kind}: {verb} (pid {pid})")
    for kind in ("ui", "mcp"):
        if not any(k == kind for k, _ in targets):
            click.echo(f"{kind}: not running")
