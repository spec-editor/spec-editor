"""Live spec-editor MCP server processes, grouped by project path.


view) need to show every live spec-editor server process for a project
path, not just "this" process, so an operator can see the orphan-server
situation SRC-BUG-177 describes (several e2e-spawned servers left running
against the same project) before load average tells them the hard way.

A process counts as a spec-editor MCP server when its command line runs
this module (``src.mcp.server``/``src/mcp/server.py``) or ``src.main mcp``.
Its project path is, in order: the ``E2E_PROJECT_DIR`` environment variable
fixture servers are started with (COM-528), then the process's own working
directory — the same default :func:`src.mcp.server.mcp_server` resolves
``path`` against when none is given on the command line.

Best-effort throughout: a process that disappears mid-scan, or one whose
environ/cwd cannot be read (permissions, already exited), is skipped rather
than raising — this is a status readout, not something anything else here
depends on succeeding.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-531", note="``worker_status``/``delivery_status`` (and the Ops")


_CMDLINE_MARKERS = ("src.mcp.server", "src/mcp/server.py", "src.main")


def _looks_like_server(cmdline: list[str]) -> bool:
    joined = " ".join(cmdline)
    if not any(marker in joined for marker in _CMDLINE_MARKERS):
        return False
    return "mcp" in joined


def _project_path_of(proc: Any) -> str | None:
    try:
        environ = proc.environ()
    except Exception:
        environ = {}
    e2e_dir = environ.get("E2E_PROJECT_DIR")
    if e2e_dir:
        return str(Path(e2e_dir).resolve())
    try:
        return str(Path(proc.cwd()).resolve())
    except Exception:
        return None


def _parent_alive(proc: Any) -> bool:
    try:
        parent = proc.parent()
    except Exception:
        return False
    if parent is None:
        return False
    try:
        return parent.is_running() and parent.pid != 0
    except Exception:
        return False


@implements("COM-531")
def list_server_processes() -> list[dict[str, Any]]:
    """Every live spec-editor MCP server process on this host: ``{pid,
    project_path, age_seconds, parent_alive}`` per process. Never raises —
    an unavailable ``psutil`` (or a scan error) yields an empty list.


    """
    try:
        import psutil
    except Exception:
        return []

    now = time.time()
    servers: list[dict[str, Any]] = []
    try:
        processes = list(psutil.process_iter(["pid", "cmdline"]))
    except (OSError, psutil.Error):
        # Enumeration itself can be denied (macOS sysctl in a sandbox),
        # before a process reaches the per-process checks below.
        return []
    for proc in processes:
        try:
            info = proc.info
            cmdline = info.get("cmdline") or []
            if not _looks_like_server(cmdline):
                continue
            project_path = _project_path_of(proc)
            if project_path is None:
                continue
            create_time = proc.create_time()  # only for server processes, not every pid
            servers.append(
                {
                    "pid": proc.pid,
                    "project_path": project_path,
                    "age_seconds": max(0.0, now - create_time),
                    "parent_alive": _parent_alive(proc),
                    "command": " ".join(cmdline),
                    "ppid": proc.ppid(),
                }
            )
        except Exception:
            continue
    return servers


@implements("COM-531")
def servers_for_project_path(project_path: str) -> dict[str, Any]:
    """``{"servers": [...], "warning": str | None}`` for ``project_path``:
    every live server process on that path, each ``{pid, age_seconds,
    parent_alive}``, oldest first. ``warning`` names the extra processes
    (with their age) when more than one server runs on the same path, and
    is ``None`` for zero or one.


    """
    resolved = str(Path(project_path).resolve())
    on_path = [
        {
            "pid": s["pid"],
            "age_seconds": s["age_seconds"],
            "parent_alive": s["parent_alive"],
            "command": s["command"],
            "ppid": s["ppid"],
        }
        for s in list_server_processes()
        if s["project_path"] == resolved
    ]
    on_path.sort(key=lambda s: -s["age_seconds"])

    warning: str | None = None
    if len(on_path) > 1:
        extra = on_path[1:]
        names = ", ".join(
            f"pid {s['pid']} (age {int(s['age_seconds'])}s)" for s in extra
        )
        warning = (
            f"{len(on_path)} spec-editor server processes running for this "
            f"project path — extra: {names}"
        )
    return {"servers": on_path, "warning": warning}


_INCIDENT_SOURCE = "extra-server-processes"
_INCIDENT_TEXT = (
    "Environment incident: more than one spec-editor server process runs "
    "for this project path. Stop the extra processes listed in the context."
)


@implements("COM-531", "COM-902")
def report_leaked_servers(project_path: str) -> dict[str, Any]:
    """Journal each new extra (leaked) server process once and keep exactly
    one open environment incident in the inbox while any extra exists.

    The extras are every server on the path but the oldest. Each is journaled
    as ``environment/extra-server-process`` (pid, command, age, parent pid)
    the first time it is seen; the pids already journaled live in the open
    incident's context, so a repeated scan adds nothing. The incident is
    closed as obsolete once no extra is left.



    """
    from src.agents.questions import QuestionList
    from src.tracing import emit_op_event

    extras = servers_for_project_path(project_path)["servers"][1:]
    questions = QuestionList(Path(project_path))
    open_incident = next(
        (q for q in questions.list_open() if q.source == _INCIDENT_SOURCE), None
    )
    if not extras:
        if open_incident is not None:
            questions.close_obsolete(
                open_incident.id, "no extra spec-editor server processes remain"
            )
        return {"extras": [], "new": []}

    journaled = (
        set(open_incident.context.get("journaled_pids", [])) if open_incident else set()
    )
    new = [s for s in extras if s["pid"] not in journaled]
    for s in new:
        emit_op_event(
            "environment/extra-server-process",
            "info",
            "environment/extra-server-process",
            {
                "pid": s["pid"],
                "command": s["command"],
                "age_seconds": int(s["age_seconds"]),
                "ppid": s["ppid"],
            },
            element_id="COM-531",
            delivery=True,
            project_path=project_path,
            operation="environment/extra-server-process",
            outcome="ok",
        )
    questions.ask(
        "engine",
        _INCIDENT_TEXT,
        ["stop the extra processes", "leave them running"],
        context={
            "journaled_pids": sorted(journaled | {s["pid"] for s in extras}),
            "extras": extras,
        },
        category="technical",
        source=_INCIDENT_SOURCE,
        audience="team",
    )
    return {"extras": extras, "new": new}
