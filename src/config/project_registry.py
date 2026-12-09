"""Installation project registry (COM-597).

Maps a project key to its record: ``path``, optional ``home`` mark and the
``processes`` (pids by role, plus ``server``) that ``shutdown`` and
``agents start|stop|drain|status`` act on — never found by command-line match.


"""

import json
import os
import socket
import tempfile
from pathlib import Path
from typing import Any

from src.storage.atomic_write import atomic_write_text
from src.storage.registry_path import guard_live_registry_write, resolve_registry_path
from src.tracing import implements, implements_module

implements_module("COM-597")


PORT_RANGE_KEY = "_port_range"
DEFAULT_PORT_RANGE = (4000, 4999)


def registry_home() -> Path:
    """The installation directory ``~/.spec-editor`` (``SPEC_EDITOR_HOME`` overrides)."""
    return Path(os.environ.get("SPEC_EDITOR_HOME") or Path.home() / ".spec-editor")


def scope_records(path: str, all_projects: bool) -> dict[str, dict[str, Any]]:
    """Records for ``-p`` (matched by path) or, with ``--all``, every project."""
    home = registry_home()
    if all_projects:
        return select_projects(home, key=None, all_projects=True)
    resolved = str(Path(path).resolve())
    return {k: r for k, r in _projects(home).items() if r.get("path") == resolved}


def _file(home_dir: Path) -> Path:
    return resolve_registry_path(home_dir)


def _load(home_dir: Path) -> dict[str, dict[str, Any]]:
    f = _file(home_dir)
    return json.loads(f.read_text() or "{}") if f.is_file() else {}


@implements("COM-2789", note="guard every shared registry write before mutation.")
def _save(home_dir: Path, projects: dict[str, dict[str, Any]], *, key: str) -> None:
    """"""
    registry = _file(home_dir)
    guard_live_registry_write(registry, key)
    Path(home_dir).mkdir(parents=True, exist_ok=True)
    atomic_write_text(registry, json.dumps(projects, indent=2))


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _suspicious(path: Path, home_dir: Path) -> bool:
    """A path outside the installation home's tree or inside a temporary directory."""
    tmp = Path(tempfile.gettempdir()).resolve()
    return not _is_within(path, Path(home_dir).resolve()) or _is_within(path, tmp)


@implements("COM-1710", "COM-2057", "COM-2057.register_project")
def register_project(
    home_dir: Path, key: str, path: Path, *, home: bool = False
) -> dict[str, Any]:
    """Register ``key``; keeps an existing record's processes.

    A project outside the installation home's tree or inside a temporary
    directory is journalled as ``installation/project-registered``.


    """
    projects = _load(home_dir)
    record = projects.get(key, {})
    resolved = Path(path).resolve()
    record.update({"path": str(resolved)})
    if home:
        record["home"] = True
        record.setdefault("serves_external", False)
    projects[key] = record
    _save(home_dir, projects, key=key)
    if _suspicious(resolved, home_dir):
        from src.journal.models import JournalEvent, now_ts
        from src.journal.store import append_event

        append_event(
            home_dir,
            JournalEvent(
                seq=1,  # placeholder: append_event assigns the real seq
                ts=now_ts(),
                kind="installation/project-registered",
                payload={"key": key, "path": str(resolved)},
            ),
        )
    return record


@implements("REQ-010", "REQ-144")
def serves_external(home_dir: Path | None = None) -> bool:
    """Whether the installation serves a foreign project or external client.

    The single source of REQ-010 applicability: backward compatibility is
    required only when the home project's ``serves_external`` flag is true
    (default false); a ``HOST-*`` element does not change it (REQ-144).



    """
    records = _load(home_dir or registry_home())
    return any(
        r.get("home") and bool(r.get("serves_external")) for r in records.values()
    )


def _projects(home_dir: Path) -> dict[str, dict[str, Any]]:
    return {k: r for k, r in _load(home_dir).items() if not k.startswith("_")}


@implements("COM-2791.count_strict_projects")
def count_strict_projects(home_dir: Path) -> int:
    """Records that count toward strict mode: those with a non-empty project path."""
    return sum(1 for r in _projects(home_dir).values() if r.get("path"))


def port_range(home_dir: Path) -> tuple[int, int]:
    """The installation port range ``(first, last)`` recorded in the registry."""
    record = _load(home_dir).get(PORT_RANGE_KEY) or {}
    return int(record.get("first", DEFAULT_PORT_RANGE[0])), int(
        record.get("last", DEFAULT_PORT_RANGE[1])
    )


def set_port_range(home_dir: Path, first: int, last: int) -> None:
    projects = _load(home_dir)
    projects[PORT_RANGE_KEY] = {"first": first, "last": last}
    _save(home_dir, projects, key=PORT_RANGE_KEY)


def assign_port_slot(home_dir: Path, key: str) -> int:
    """The project's stable port slot; a new project gets the lowest slot nobody holds."""
    projects = _load(home_dir)
    record = projects.setdefault(key, {})
    if "port_slot" not in record:
        taken = {r["port_slot"] for r in projects.values() if "port_slot" in r}
        record["port_slot"] = next(i for i in range(len(taken) + 1) if i not in taken)
        _save(home_dir, projects, key=key)
    return int(record["port_slot"])


def _held_ports(projects: dict[str, dict[str, Any]], skip: str) -> set[int]:
    held: set[int] = set()
    for other, rec in projects.items():
        if other == skip or other.startswith("_"):
            continue
        held.update(int(p) for p in (rec.get("ports") or {}).values())
        for s in rec.get("stands", {}).values():
            held.update((int(s["ui_port"]), int(s["mcp_port"])))
    return held


def _port_free(port: int) -> bool:
    """Nothing on this machine listens on ``port`` (another installation's server included)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


@implements("COM-2056")
def allocate_project_ports(home_dir: Path, key: str) -> dict[str, int]:
    """The project's MCP and web UI ports, written once into its own record.

    Ports come from the installation range (top down, so they stay clear of the
    stand blocks that ``assign_port_slot`` hands out from the bottom); a port held
    by another project, or bound on this machine at allocation time, is never
    handed out. A later call returns the recorded ports.


    @implements allocate_project_ports
    """
    projects = _load(home_dir)
    record = projects.setdefault(key, {})
    if record.get("ports"):
        return {k: int(v) for k, v in record["ports"].items()}
    first, last = port_range(home_dir)
    held = _held_ports(projects, key)
    free = (p for p in range(last, first - 1, -1) if p not in held and _port_free(p))
    try:
        ports = {"mcp": next(free), "ui": next(free)}
    except StopIteration:
        raise ValueError(
            f"installation port range {first}-{last} is exhausted for {key}"
        ) from None
    record["ports"] = ports
    _save(home_dir, projects, key=key)
    assign_port_slot(home_dir, key)
    return ports


@implements("COM-2056")
def record_project_port(home_dir: Path, key: str, kind: str, port: int) -> None:
    """Record ``port`` as the project's ``kind`` ("mcp" or "ui") port: the record
    always equals what the server listens on.


    """
    ports = allocate_project_ports(home_dir, key)
    if ports.get(kind) == port:
        return
    projects = _load(home_dir)
    if port in _held_ports(projects, key):
        raise ValueError(f"port {port} is already recorded for another project")
    projects[key]["ports"] = {**ports, kind: port}
    _save(home_dir, projects, key=key)


@implements("COM-2246.register_engine_url")
def register_engine_url(home_dir: Path, key: str, url: str | None) -> bool:
    """Write ``url`` as the engine address of project ``key``'s record; ``None`` removes it.

    Only that record is touched and only its ``engine_url`` field changes; an
    unregistered key is left alone (returns False).


    """
    projects = _load(home_dir)
    record = projects.get(key)
    if record is None:
        return False
    if url is None:
        if "engine_url" not in record:
            return True
        del record["engine_url"]
    elif record.get("engine_url") == url:
        return True
    else:
        record["engine_url"] = url
    _save(home_dir, projects, key=key)
    return True


@implements("COM-2056")
def project_ports(
    project_path: str | Path, home_dir: Path | None = None
) -> dict[str, int]:
    """The ports a process of ``project_path`` reads from its project's record."""
    from src.config.project_identity import load_project_identity

    return allocate_project_ports(
        home_dir or registry_home(), load_project_identity(project_path).key
    )


def record_stand_ports(
    home_dir: Path, key: str, stands: dict[str, dict[str, Any]]
) -> None:
    """Record ``stands`` in the project's record; a port held by another project is refused.

    The registry is left unchanged on refusal.
    """
    projects = _load(home_dir)
    mine = {p for s in stands.values() for p in (s["ui_port"], s["mcp_port"])}
    held = _held_ports(projects, key)
    if mine & held:
        raise ValueError(
            f"ports {sorted(mine & held)} are already held by another project"
        )
    projects.setdefault(key, {})["stands"] = stands
    _save(home_dir, projects, key=key)


OWN_BUILD = "own-build"
INSTALLED_CODE = "installed-code"


@implements("COM-2512.decide_runtime_origin")
def decide_runtime_origin(home_dir: Path, key: str, project_path: str | Path) -> str:
    """The project's recorded runtime origin, decided once on first call.

    ``own-build`` when the project tree contains the spec-editor packages
    (``src/journal``), else ``installed-code``. Once recorded on the project
    it is read, never decided again.
    """
    projects = _load(home_dir)
    record = projects.setdefault(key, {})
    if record.get("runtime_origin"):
        return record["runtime_origin"]
    own = (Path(project_path) / "src" / "journal").is_dir()
    record["runtime_origin"] = OWN_BUILD if own else INSTALLED_CODE
    _save(home_dir, projects, key=key)
    return record["runtime_origin"]


def project_list(home_dir: Path) -> dict[str, dict[str, Any]]:
    return _projects(home_dir)


def project_show(home_dir: Path, key: str) -> dict[str, Any] | None:
    return _load(home_dir).get(key)


def project_remove(home_dir: Path, key: str) -> bool:
    projects = _load(home_dir)
    if key not in projects:
        return False
    del projects[key]
    _save(home_dir, projects, key=key)
    return True


def select_projects(
    home_dir: Path, *, key: str | None, all_projects: bool
) -> dict[str, dict[str, Any]]:
    """The records an action covers: one project, or every registered one."""
    projects = _projects(home_dir)
    if all_projects:
        return projects
    return {key: projects[key]} if key in projects else {}
