"""Dispatcher release: the installation build store, project release and roll-out.


``~/.spec-editor/builds/<project-key>/revisions/<hash>`` and its ``current`` link.


@implements rollout_release -- :func:`rollout_release`, :func:`coalesce_promotions`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from src.config.project_registry import project_show
from src.dispatcher import PROMOTION_COALESCE_MINUTES, Dispatcher
from src.release_in_flight import pid_alive as _pid_alive
from src.release_in_flight import recorded_revisions
from src.tracing import implements, implements_module

implements_module(
    "COM-1360",
    "COM-1363",
    "COM-1980",
    "REQ-218",
    note="func:`store_build` is the only writer of; func:`release_project` runs the prod host's deploy_command.; func:`export_frontend` re-exports the frontend served on 3080 from the promoted revision and skips rebuild when inputs are unchanged.",
)


# mtime gap between two promotions in a row; wide enough to survive float st_mtime
_PROMOTION_STEP_NS = 1_000_000


def build_dir(home_dir: str | Path, project_key: str) -> Path:
    return Path(home_dir) / "builds" / project_key


@implements("COM-1360", "COM-1584")
def store_build(
    d: Dispatcher,
    home_dir: str | Path,
    project_key: str,
    revision: str,
    source: str | Path,
) -> Path:
    """Copy ``source`` to ``revisions/<revision>``, repoint ``current``, journal ``build/stored``.

    The stored directory's mtime is set to the time of this call, and strictly after every
    other stored revision's: :func:`prune_pinned_revisions` reads it as the promotion order,
    so promotions inside one tick of the filesystem clock must not tie.

    """
    root = build_dir(home_dir, project_key)
    target = root / "revisions" / revision
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
    # copytree carries the source's mtime over; the promotion time replaces it
    newest = max(
        (p.stat().st_mtime_ns for p in target.parent.iterdir() if p.is_dir()),
        default=0,
    )
    stamp = max(time.time_ns(), newest + _PROMOTION_STEP_NS)
    os.utime(target, ns=(stamp, stamp))
    link = root / "current"
    tmp = root / "current.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, link)
    d.emit("build/stored", {"project": project_key, "revision": revision})
    return target


_FRONTEND_INPUT_PATHS = (
    "packages/frontend",
    "package-lock.json",
    "config/ui-presentation.json",
)
_FRONTEND_EXCLUDED_NAMES = frozenset(
    {
        "node_modules",
        ".git",
        ".next",
        ".next-deploy",
        "test-results",
        "playwright-report",
        "coverage",
        ".DS_Store",
        "tsconfig.tsbuildinfo",
        "next-env.d.ts",
    }
)
_FRONTEND_INPUT_HASH_FILE = ".input-hash"
_HASH_CHUNK_SIZE = 1 << 20


def _frontend_input_hash(project_path: str | Path) -> str | None:
    """Deterministic sha256 over frontend export inputs, or ``None`` if no input files exist."""
    root = Path(project_path).resolve()
    excluded_out = root / "packages" / "frontend" / "out"
    files: list[Path] = []
    for rel in _FRONTEND_INPUT_PATHS:
        base = root / rel
        if base.is_file():
            files.append(base)
        elif base.is_dir():
            for dirpath, dirnames, filenames in os.walk(base):
                directory = Path(dirpath)
                dirnames[:] = [
                    name
                    for name in dirnames
                    if name not in _FRONTEND_EXCLUDED_NAMES
                    and directory / name != excluded_out
                ]
                for name in filenames:
                    path = directory / name
                    if name in _FRONTEND_EXCLUDED_NAMES or path == excluded_out:
                        continue
                    if path.is_file():
                        files.append(path)
    if not files:
        return None
    digest = hashlib.sha256()
    for path in sorted(set(files)):
        try:
            with open(path, "rb") as handle:
                digest.update(path.relative_to(root).as_posix().encode())
                digest.update(b"\0")
                while chunk := handle.read(_HASH_CHUNK_SIZE):
                    digest.update(chunk)
                digest.update(b"\0")
        except FileNotFoundError:
            continue
    return digest.hexdigest()


def _frontend_output_valid(out: Path) -> bool:
    """Whether ``out`` holds a usable static frontend export."""
    index_html = out / "index.html"
    try:
        return out.is_dir() and index_html.is_file() and index_html.stat().st_size > 0
    except OSError:
        return False


def _read_recorded_input_hash(hash_file: Path) -> str | None:
    try:
        value = hash_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


@implements("COM-1980", "REQ-218")
def frontend_export_reusable(project_path: str | Path) -> str | None:
    """Return the matching frontend input hash when ``out`` can be reused, else ``None``."""
    out = Path(project_path) / "packages" / "frontend" / "out"
    input_hash = _frontend_input_hash(project_path)
    if (
        input_hash is not None
        and _frontend_output_valid(out)
        and _read_recorded_input_hash(out / _FRONTEND_INPUT_HASH_FILE) == input_hash
    ):
        return input_hash
    return None


@implements("REQ-218", "COM-1980")
def export_frontend(
    project_path: str | Path,
    revision: str,
    *,
    run: Callable[..., Any] = subprocess.run,
) -> Path:
    """Rebuild ``packages/frontend/out`` for ``revision`` and write ``out/revision.txt``.

    The build id and ``NEXT_PUBLIC_BUILD_REVISION`` are pinned to ``revision``, so the UI on
    3080 serves (and shows) the promoted revision. When frontend inputs are unchanged since
    the last valid export, the static rebuild is skipped while ``out/revision.txt`` is
    updated. Every export or skip is journaled, including its cause on failure.
    """
    from src.tracing import emit_op_event

    frontend = Path(project_path) / "packages" / "frontend"
    out = frontend / "out"
    input_hash = _frontend_input_hash(project_path)
    payload: dict[str, Any] = {"revision": revision, "frontend": str(frontend)}
    if input_hash is not None:
        payload["input_hash"] = input_hash
    hash_file = out / _FRONTEND_INPUT_HASH_FILE
    if (
        input_hash is not None
        and _frontend_output_valid(out)
        and _read_recorded_input_hash(hash_file) == input_hash
    ):
        try:
            (out / "revision.txt").write_text(revision, encoding="utf-8")
        except OSError as exc:
            emit_op_event(
                "frontend/export_failed",
                "error",
                "Frontend export failed",
                {**payload, "cause": str(exc)},
                project_path=str(project_path),
                element_id="REQ-218",
                operation="export_frontend",
                delivery=True,
                outcome="error",
            )
            raise
        emit_op_event(
            "frontend/export_skipped",
            "info",
            "Frontend export skipped; inputs unchanged",
            {**payload, "reused": True},
            project_path=str(project_path),
            element_id="REQ-218",
            operation="export_frontend",
            delivery=True,
            outcome="ok",
        )
        return out
    try:
        run(
            ["npm", "run", "export"],
            cwd=frontend,
            check=True,
            env={**os.environ, "SPEC_NEXT_BUILD_ID": revision},
        )
        (out / "revision.txt").write_text(revision, encoding="utf-8")
        if input_hash is not None and _frontend_output_valid(out):
            hash_file.write_text(input_hash, encoding="utf-8")
    except (OSError, subprocess.SubprocessError) as exc:
        emit_op_event(
            "frontend/export_failed",
            "error",
            "Frontend export failed",
            {**payload, "cause": str(exc)},
            project_path=str(project_path),
            element_id="REQ-218",
            operation="export_frontend",
            delivery=True,
            outcome="error",
        )
        raise
    emit_op_event(
        "frontend/exported",
        "info",
        "Frontend export completed",
        {**payload, "reused": False},
        project_path=str(project_path),
        element_id="REQ-218",
        operation="export_frontend",
        delivery=True,
        outcome="ok",
    )
    return out


def _tree_bytes(path: Path) -> int:
    return sum(
        f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink()
    )


PARTIAL_SUFFIX = ".partial"
PARTIAL_MAX_AGE_S = 3600.0
WRITER_FILE = ".writer"
PRESSURE_FLOOR_REVISIONS = 3


def _trim_index(index: Path, gone: set[str]) -> None:
    data = json.loads(index.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("revisions"), list):
        data["revisions"] = [
            r
            for r in data["revisions"]
            if (r.get("revision") if isinstance(r, dict) else r) not in gone
        ]
    elif isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in gone}
    elif isinstance(data, list):
        data = [
            r
            for r in data
            if (r.get("revision") if isinstance(r, dict) else r) not in gone
        ]
    tmp = index.with_name("index.json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, index)


def _live_process_revisions(root: Path, pid_alive: Callable[[int], bool]) -> set[str]:
    """Revisions of live ``.processes.json`` records; records of dead pids are dropped from the file."""
    path = root / ".processes.json"
    if not path.is_file():
        return set()
    records = json.loads(path.read_text(encoding="utf-8"))
    live = [r for r in records if pid_alive(int(r["pid"]))]
    if len(live) != len(records):
        tmp = path.with_name(".processes.json.tmp")
        tmp.write_text(json.dumps(live, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    return {str(r["revision"]) for r in live}


@implements("COM-1584", "COM-1669", "COM-2017", "COM-2761")
def prune_pinned_revisions(
    d: Dispatcher,
    home_dir: str | Path,
    project_key: str,
    *,
    keep_revisions: int = 3,
    in_use: Callable[[], set[str]] | None = None,
    pid_alive: Callable[[int], bool] = _pid_alive,
    disk_low: Callable[[], bool] | None = None,
) -> list[str]:
    """One pass after a promotion: keep ``current``, the ``keep_revisions`` previous ones,
    every revision a live process runs from and every release in flight
    (:mod:`src.release_in_flight`); delete all others, trim ``index.json``,
    journal ``build/revision-pruned {revision, freed_bytes}`` per removal and drop records of dead
    pids from ``.processes.json``. Returns the removed names. A release in flight takes no place
    among the previous ones.

    Under disk pressure (``disk_low()`` is true, the COM-1009 guard paused dispatch) the pass also
    removes revisions below ``keep_revisions``, oldest first, until ``disk_low()`` turns false or
    only :data:`PRESSURE_FLOOR_REVISIONS` previous builds remain besides ``current``; ``current``,
    in-use revisions and releases in flight are never removed.
    """
    root = build_dir(home_dir, project_key)
    revisions = root / "revisions"
    if not revisions.is_dir():
        return []
    used = _live_process_revisions(root, pid_alive) | (in_use() if in_use else set())
    link = root / "current"
    current = link.resolve().name if link.is_symlink() else None
    dirs = sorted(
        (
            p
            for p in revisions.iterdir()
            # hidden directories are staging stores, not revisions
            if p.is_dir()
            and not p.name.startswith(".")
            and not p.name.endswith(PARTIAL_SUFFIX)
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    # Read after the listing: a release is recorded before its directory appears.
    with recorded_revisions(revisions, alive=pid_alive) as in_flight:
        ended = [p.name for p in dirs if p.name != current and p.name not in in_flight]
    previous = ended[: max(keep_revisions, 0)]
    keep = set(previous) | used | ({current} if current else set())
    pressure = disk_low is not None and disk_low()
    if pressure:
        # newest first: the floor keeps the newest previous builds, the rest go oldest first
        floor = ended[:PRESSURE_FLOOR_REVISIONS]
        keep = set(floor) | used | ({current} if current else set())
        dirs.reverse()
    removed = []
    for p in dirs:
        if p.name in keep:
            continue
        if pressure and p.name in previous and disk_low is not None and not disk_low():
            continue
        with recorded_revisions(revisions, alive=pid_alive) as in_flight:
            # checked again under the record's lock: a release may have started since
            if p.name in in_flight:
                continue
            freed = _tree_bytes(p)
            shutil.rmtree(p)
        removed.append(p.name)
        d.emit(
            "build/revision-pruned",
            {"project": project_key, "revision": p.name, "freed_bytes": freed},
        )
    index = root / "index.json"
    if removed and index.is_file():
        _trim_index(index, set(removed))
    return removed


@implements("COM-1814", "COM-2761")
def remove_stale_partial_snapshots(
    d: Dispatcher,
    home_dir: str | Path,
    project_key: str,
    *,
    now: Callable[[], float] = time.time,
    pid_alive: Callable[[int], bool] = _pid_alive,
) -> list[str]:
    """Delete ``revisions/*.partial`` dirs older than one hour with no live writer
    (the pid in the dir's ``.writer`` file) and no release in flight on their revision.
    Run together with the promotion prune.
    """
    revisions = build_dir(home_dir, project_key) / "revisions"
    if not revisions.is_dir():
        return []
    removed: list[str] = []
    for p in sorted(revisions.glob(f"*{PARTIAL_SUFFIX}")):
        if not p.is_dir() or now() - p.stat().st_mtime <= PARTIAL_MAX_AGE_S:
            continue
        writer = p / WRITER_FILE
        if writer.is_file() and pid_alive(
            int(writer.read_text(encoding="utf-8").strip())
        ):
            continue
        # a staging directory is ``<revision>.partial``, hidden or not
        revision = p.name.removeprefix(".").removesuffix(PARTIAL_SUFFIX)
        with recorded_revisions(revisions, alive=pid_alive) as in_flight:
            if revision in in_flight:
                continue
            shutil.rmtree(p)
        removed.append(p.name)
    return removed


@implements("COM-1363")
def release_project(
    d: Dispatcher,
    home_dir: str | Path,
    project_key: str,
    revision: str,
    *,
    run: Callable[..., Any] = subprocess.run,
) -> str:
    """Run the deploy_command of the project's eligible prod host for ``revision``.

    Never calls blue/green promotion or a control-loop restart. Returns the host id.

    """
    from src.config.methodology import host_attr
    from src.extensions.symbols import plugin_symbol
    from src.storage.filesystem import shared_storage

    find_hosts = plugin_symbol("deploy.hosts", "find_hosts")
    host_ineligible_reason = plugin_symbol("deploy.hosts", "host_ineligible_reason")
    record = project_show(Path(home_dir), project_key)
    if record is None:
        raise KeyError(f"project {project_key} is not registered")
    path = Path(record["path"])
    host = next(
        (
            h
            for h in find_hosts(shared_storage(path), "prod")
            if host_ineligible_reason(h) is None
        ),
        None,
    )
    if host is None:
        raise LookupError(f"{project_key} has no eligible prod host")
    command = str(
        (host.attributes or {}).get(host_attr("deploy_command")) or ""
    ).strip()
    if not command:
        raise LookupError(f"{host.id} has no deploy_command")
    export_frontend(
        path, revision, run=run
    )  # REQ-218: 3080 serves the promoted revision
    run(
        command,
        shell=True,
        cwd=path,
        check=True,
        env={**os.environ, "SPEC_EDITOR_REVISION": revision},
    )
    d.emit(
        "release/deployed",
        {"project": project_key, "revision": revision, "host": host.id},
    )
    return host.id


def coalesce_promotions(
    promotions: Sequence[tuple[float, str]], now: float
) -> tuple[str | None, int]:
    """``(newest revision, count)`` of promotions inside the coalesce window: one restart.

    @implements rollout_release
    """
    window = PROMOTION_COALESCE_MINUTES * 60
    recent = [(t, r) for t, r in promotions if now - t <= window]
    return (max(recent)[1], len(recent)) if recent else (None, 0)


def rollout_release(
    d: Dispatcher,
    home_dir: str | Path,
    projects: Sequence[str],
    revision: str,
    *,
    is_idle: Callable[[str], bool],
    start: Callable[[str, str], bool],
    rollback: Callable[[str, str | None], None],
) -> list[str]:
    """Roll ``revision`` out one project at a time; returns the projects rolled out.

    Waits for each project's idle point (never cuts a coder run), keeps the previous
    revision until the roll-out of that project finishes, and on a failed start
    (start-up check or first deploy-test) rolls back, journals ``rollout/rolled_back``
    and stops, leaving later projects untouched.

    @implements rollout_release
    """
    done: list[str] = []
    for key in projects:
        while not is_idle(key):
            d.sleep(1.0)
        link = build_dir(home_dir, key) / "current"
        previous = os.path.basename(os.readlink(link)) if link.is_symlink() else None
        d.emit(
            "rollout/started",
            {"project": key, "revision": revision, "previous": previous},
        )
        if not start(key, revision):
            rollback(key, previous)
            d.emit(
                "rollout/rolled_back",
                {"project": key, "revision": revision, "previous": previous},
            )
            return done
        d.emit("rollout/finished", {"project": key, "revision": revision})
        done.append(key)
    return done
