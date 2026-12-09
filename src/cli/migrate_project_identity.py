"""One-off journalled migration of the running project onto its key (COM-1240).

A step of ``spec-editor migrate``: writes ``project.yaml`` (key ``se``
unless the owner names another), registers the project as home in the
installation registry, renames the path-hash task streams and the builds
folder to the key, rewrites the path-keyed loop registries to the key and
removes the streams of older schemes. Journalled once as
``project/identity_migrated`` — REQ-010's migration exception.



"""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import yaml

from src.storage.atomic_write import atomic_write_text
from src.storage.registry_path import guard_live_registry_write, resolve_registry_path
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-1240", "MOD-002.migrate_project_identity")


DEFAULT_KEY = "se"
LOOP_REGISTRIES = ("control-loop.json", "execution-loops.json")
LEGACY_STREAM_PREFIXES = ("spec-editor:tasks:", "tasks:")
EmitFn = Callable[[str, str], None]


def _path_hash_prefix(project_path: Path) -> str:
    """The retired path-hash queue prefix this migration renames away from."""
    return hashlib.sha1(str(project_path.resolve()).encode("utf-8")).hexdigest()[:12]


class StreamStore(Protocol):
    def keys(self, pattern: str) -> list[str]: ...
    def rename(self, old: str, new: str) -> None: ...
    def delete(self, key: str) -> None: ...


@implements(
    "MOD-002.migrate_project_identity",
    "COM-2066",
    "COM-2065",
    "COM-2789",
    note="the; keep engine_url, ports, port_slot of an existing record; refuse before changing any file, stream or directory.",
)
def migrate_project_identity(
    project_path: Path,
    store: StreamStore,
    *,
    key: str = DEFAULT_KEY,
    home_dir: Path,
    dry_run: bool = False,
    emit: EmitFn,
) -> bool:
    """

    ``home_dir`` is the installation home in effect (
    registry is written only under it). Returns True when anything changed.
    """
    project_path = Path(project_path).resolve()
    manifest = project_path / "project.yaml"
    registry = resolve_registry_path(home_dir)
    old = _path_hash_prefix(project_path)
    if manifest.exists() and yaml.safe_load(manifest.read_text() or "{}").get("key"):
        key = yaml.safe_load(manifest.read_text())["key"]

    streams = {k: f"{key}:{k[len(old) + 1 :]}" for k in store.keys(f"{old}:tasks:*")}
    legacy = [k for p in LEGACY_STREAM_PREFIXES for k in store.keys(f"{p}*")]
    # Before identity keys were introduced, builds were stored under the
    # project folder name. Rename that exact directory to the manifest key.
    builds_old, builds_new = (
        home_dir / "builds" / project_path.name,
        home_dir / "builds" / key,
    )
    rename_builds = builds_old.is_dir() and not builds_new.exists()
    rewrites = []
    for name in LOOP_REGISTRIES:
        f = home_dir / name
        if f.is_file() and str(project_path) in json.loads(f.read_text() or "{}"):
            rewrites.append(f)
    record = (
        json.loads(registry.read_text() or "{}").get(key)
        if registry.is_file()
        else None
    )
    registered = (
        record is not None
        and record.get("path") == str(project_path)
        and record.get("home") is True
    )
    todo = (
        not manifest.exists()
        or not registered
        or streams
        or legacy
        or rename_builds
        or rewrites
    )
    if not todo:
        emit("SKIP", "project identity — already migrated")
        return False
    if dry_run:
        action = "keep" if manifest.exists() else "write"
        emit(
            "WOULD",
            f"project identity — {action} {manifest} with key {key!r}, migrate to key {key!r}",
        )
        return True

    guard_live_registry_write(registry, key)
    if not manifest.exists():
        atomic_write_text(manifest, yaml.safe_dump({"key": key}))
    projects = json.loads(registry.read_text()) if registry.is_file() else {}

    projects[key] = {**projects.get(key, {}), "path": str(project_path), "home": True}
    home_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(registry, json.dumps(projects, indent=2))
    for src, dst in streams.items():
        store.rename(src, dst)
    for k in legacy:
        store.delete(k)
    if rename_builds:
        builds_old.rename(builds_new)
    for f in rewrites:
        data = json.loads(f.read_text())
        data[key] = data.pop(str(project_path))
        atomic_write_text(f, json.dumps(data, indent=2))

    emit_op_event(
        "project/identity_migrated",
        "info",
        "project/identity_migrated",
        {
            "key": key,
            "streams": streams,
            "legacy_removed": legacy,
            "builds_renamed": rename_builds,
            "registries": [f.name for f in rewrites],
        },
        project_path=str(project_path),
        element_id="COM-1240",
        operation="project/identity_migrated",
        outcome="ok",
    )
    emit("OK", f"project identity — migrated to key {key!r}")
    return True
