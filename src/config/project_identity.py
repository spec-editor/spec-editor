"""Project identity: ``project.yaml`` key/id/name/logo (COM-1241)."""

import datetime
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import yaml

from src.storage.atomic_write import atomic_write_text
from src.tracing import implements, implements_module

implements_module(
    "COM-1241", "MOD-005.load_project_identity", "MOD-005.validate_project_key"
)


KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FORBIDDEN_KEYS = frozenset(
    {
        "analyze-source",
        "task",
        "tasks",
        "coder",
        "analyst",
        "manager",
        "reviewer",
        "tester",
        "architect",
        "judge",
        "verifier",
        "planner",
    }
)


@dataclass(frozen=True)
class ProjectIdentity:
    key: str
    id: str
    name: str = ""
    logo: str = ""

    @property
    def state_dir_name(self) -> str:
        return self.key

    @property
    def builds_dir_name(self) -> str:
        return f"builds/{self.key}"

    @property
    def statistics_id(self) -> str:
        return hashlib.sha256(self.id.encode("utf-8")).hexdigest()[:16]


@implements("MOD-005.validate_project_key", silent=True)  # operator 20.11
def validate_project_key(key: str) -> str:
    """

    Returns the key, raises ValueError for a malformed or forbidden one.
    """
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise ValueError(f"project key {key!r}: lowercase letters, digits, hyphen only")
    if key in FORBIDDEN_KEYS:
        raise ValueError(f"project key {key!r} is a reserved word")
    return key


@implements("MOD-005.load_project_identity", silent=True)  # operator 20.11
def load_project_identity(
    project_path: str | Path, *, store_id: bool = True
) -> ProjectIdentity:
    """

    Reads ``project.yaml``; generates and stores ``id`` once if missing.
    With ``store_id=False`` the file is only read (a missing id stays empty):
    journal stamping needs the key alone and never rewrites the owner's file.
    ``project_slug`` and the path never take part.
    """
    manifest = Path(project_path) / "project.yaml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    key = validate_project_key(str(data.get("key", "")))
    if not data.get("id") and not store_id:
        data["id"] = ""
    elif not data.get("id"):
        data["id"] = uuid.uuid4().hex
        atomic_write_text(manifest, yaml.safe_dump(data, sort_keys=False))
    return ProjectIdentity(
        key=key,
        id=str(data["id"]),
        name=str(data.get("name", "")),
        logo=str(data.get("logo", "")),
    )


@implements("COM-1626.guard_write_project")
def caller_identity(project_path: str | Path) -> dict[str, str]:
    """Write-call identity kwargs (``project_key``, ``project_path``) of a project."""
    root = Path(project_path).resolve()
    if not (root / "project.yaml").exists():
        return {}
    return {"project_key": load_project_identity(root).key, "project_path": str(root)}


DEFAULT_KEY = "se"
MIGRATION_COMMAND = "spec-editor migrate project-identity"


@implements("COM-1288")
def report_orphaned_streams(project_path: str | Path, key: str, store) -> list[dict]:
    """

    Only the main server process calls this (not agents or copies); a prefix is
    reported at most once a day while its counts are unchanged.

    Task streams of this project under a prefix other than ``key``
    (``<hash>:tasks:<role>``, ``spec-editor:tasks:<role>``, ``tasks:<role>``)
    give one ``queue/orphaned-streams {prefix, entries, pending}`` per prefix,
    naming the migration command. Nothing is renamed or deleted here --
    renaming stays with that one-off migration (COM-530, COM-604).
    """
    from src.tracing import emit_op_event

    by_prefix: dict[str, dict] = {}
    for stream in sorted(set(store.keys("*tasks:*"))):
        prefix = stream.rpartition("tasks:")[0].rstrip(":")
        if prefix == key:
            continue
        row = by_prefix.setdefault(
            prefix, {"prefix": prefix, "entries": 0, "pending": 0}
        )
        row["entries"] += int(store.length(stream)) if hasattr(store, "length") else 0
        row["pending"] += int(store.pending(stream)) if hasattr(store, "pending") else 0
    reports = [{**row, "migration": MIGRATION_COMMAND} for row in by_prefix.values()]
    state_file = Path(project_path) / "runtime" / "orphaned_streams_reported.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    today = datetime.date.today().isoformat()
    due = []
    for report in reports:
        counts = [report["entries"], report["pending"]]
        last = state.get(report["prefix"])
        if last and last.get("day") == today and last.get("counts") == counts:
            continue
        state[report["prefix"]] = {"day": today, "counts": counts}
        due.append(report)
    if due:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(state_file, json.dumps(state))
    for report in due:
        emit_op_event(
            "queue/orphaned-streams",
            "warning",
            "queue/orphaned-streams",
            report,
            project_path=str(project_path),
            element_id="COM-1288",
            operation="queue/orphaned-streams",
            outcome="refused",
            duration_ms=0.0,
        )
    return reports


def _is_copy(root: Path) -> bool:
    """A green copy or candidate smoke: under a temp/candidate dir or ``SPEC_EDITOR_PROJECT``."""
    import os
    import tempfile

    tmp = Path(tempfile.gettempdir()).resolve()
    paths = [root]
    if os.environ.get("SPEC_EDITOR_PROJECT"):
        paths.append(Path(os.environ["SPEC_EDITOR_PROJECT"]).resolve())
    return any(
        tmp in p.parents or "candidate" in p.parts or "candidates" in p.parts
        for p in paths
    )


@implements("COM-1284", "COM-1422", "COM-1423", "REQ-159")
def ensure_project_identity(
    project_path: str | Path, *, home_dir: Path | None = None, store=None
) -> bool:
    """




    Start-up step: a start without ``project.yaml`` creates it, journals
    ``project/identity_created``; the home registry entry is written whenever
    it is missing, so an existing ``project.yaml`` without an entry gets only
    the entry. A key registered with another path is never moved: the
    registry stays unchanged, ``project/identity_conflict`` is journalled and
    ValueError raised. A new identity takes a free key. On a copy (no explicit
    ``home_dir``) the registry is never written. A registry directory outside
    ``SPEC_EDITOR_HOME`` (when set) is refused with ValueError. With a queue ``store``,
    streams under other prefixes are reported
    (:func:`report_orphaned_streams`). Returns True when the identity was
    created.
    """
    from src.config.project_registry import (
        allocate_project_ports,
        project_list,
        project_show,
        register_project,
        registry_home,
    )
    from src.tracing import emit_op_event

    root = Path(project_path).resolve()
    manifest = root / "project.yaml"
    created = not manifest.exists()
    copy = home_dir is None and _is_copy(root)
    home = home_dir or registry_home()
    env_home = os.environ.get("SPEC_EDITOR_HOME")
    if env_home and not copy:
        base = Path(env_home).resolve()
        if base != Path(home).resolve() and base not in Path(home).resolve().parents:
            raise ValueError(f"registry {home} is outside SPEC_EDITOR_HOME {base}")
    if created:
        key = DEFAULT_KEY
        if not copy:
            taken = project_show(home, key)
            if taken is not None and taken.get("path") != str(root):
                key = f"{DEFAULT_KEY}-{uuid.uuid4().hex[:8]}"
        atomic_write_text(manifest, yaml.safe_dump({"key": key}))
    identity = load_project_identity(root)
    if not copy:
        record = project_show(home, identity.key)
        # A record holding only ports (allocated before the path was
        # registered) names no other project: register this path into it.
        if record is not None and record.get("path") not in (None, str(root)):
            emit_op_event(
                "project/identity_conflict",
                "error",
                "project/identity_conflict",
                {
                    "key": identity.key,
                    "registered_path": record.get("path"),
                    "root": str(root),
                },
                project_path=str(root),
                element_id="COM-1422",
                operation="project/identity_conflict",
                outcome="error",
            )
            raise ValueError(
                f"project key {identity.key!r} is registered for {record.get('path')}, not {root}"
            )
        if record is None or record.get("path") is None:
            # COM-2057: only the first project of the installation takes the home mark.
            first = not any(r.get("home") for r in project_list(home).values())
            register_project(home, identity.key, root, home=first)
            allocate_project_ports(home, identity.key)  # COM-2056
    if created:
        emit_op_event(
            "project/identity_created",
            "info",
            "project/identity_created",
            {"key": identity.key, "id": identity.id},
            project_path=str(root),
            element_id="COM-1284",
            operation="project/identity_created",
            outcome="ok",
        )
    if store is not None and not copy:
        report_orphaned_streams(root, identity.key, store)
    return created
