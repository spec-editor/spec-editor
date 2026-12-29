"""Proposed Source module src/legacy_db.py; independent of src.journal imports.

The normalized file is a conservative cut-over marker, including an incomplete
migration. A broken native install must never make obsolete databases readable.
"""

import os
import sys
import threading
from datetime import UTC
from pathlib import Path
from urllib.parse import unquote, urlsplit

from src.config.project_runtime_paths import DOT_SPEC_EDITOR_DIR, project_runtime_dir
from src.tracing import implements, implements_module

implements_module("COM-3153")

_NAMES = frozenset(
    {"events.db", "op_events.db", "journal_archive.db", "events_archive.db"}
)
_LOCAL = threading.local()
_INSTALLED = False


class LegacyDatabaseReadError(RuntimeError):
    """An obsolete database was accessed after native migration started."""


@implements("COM-3153")
def migrated(project):
    return (project_runtime_dir(project) / "tracestorage" / "events.sqlite").exists()


def _module():
    frame = sys._getframe(2)
    while frame:
        name = frame.f_globals.get("__name__", "")
        if (
            name
            and name != __name__
            and name.partition(".")[0] not in sys.stdlib_module_names
        ):
            return name
        frame = frame.f_back
    return "<external>"


def check(value, module=None):
    if isinstance(value, int) or value is None:
        return
    try:
        value = os.fsdecode(value)
        if value.startswith("file:"):
            value = unquote(urlsplit(value).path)
        path = Path(value)
    except (TypeError, ValueError):
        return
    if (
        path.name.removesuffix("-wal").removesuffix("-shm") not in _NAMES
        and not path.is_symlink()
    ):
        return
    path = path.resolve()
    if (
        path.name.removesuffix("-wal").removesuffix("-shm") not in _NAMES
        or path.parent.name != "runtime"
    ):
        return
    root = (
        path.parent.parent.parent
        if path.parent.parent.name == DOT_SPEC_EDITOR_DIR
        else path.parent.parent
    )
    if not migrated(root):
        return
    module = module or _module()
    error = LegacyDatabaseReadError(
        f"{module}: legacy database access after migration: {path}"
    )
    if not getattr(_LOCAL, "reporting", False):
        _LOCAL.reporting = True
        try:
            import uuid
            from datetime import datetime

            from src.native_refusals import enqueue

            request = dict(
                owner=None,
                request_id=uuid.uuid4().hex,
                event=dict(
                    seq=0,
                    ts=datetime.now(UTC)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
                    kind="tracestorage/legacy-db-read",
                    payload=dict(module=module, path=str(path)),
                    elements=[],
                ),
            )
            # Persist before attempting publication: an uncertain ACK or a
            # missing wheel cannot lose the diagnostic. Only the owner drains.
            enqueue(root, request)
            from spec_editor_core_bridge import receiver

            receiver.exchange(root, request=request)
        except Exception as exc:
            error.add_note(
                f"Refusal remains in the durable outbox or enqueue failed: {exc}"
            )
        finally:
            _LOCAL.reporting = False
    raise error


def _audit(event, args):
    if event in {"sqlite3.connect", "open"}:
        check(args[0])
    elif event == "shutil.copyfile":
        check(args[0])
        check(args[1])


def install():
    global _INSTALLED
    if not _INSTALLED:
        sys.addaudithook(_audit)
        _INSTALLED = True


def _has_op_objects(source_db: Path) -> bool:
    """Whether ``source_db`` still contains legacy ``op_events`` objects (read-only check)."""
    import sqlite3
    from contextlib import closing

    source_uri = source_db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as conn:
        return bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name IN ('op_events', 'op_events_run', 'op_events_element') LIMIT 1"
            ).fetchone()
        )


@implements("COM-2602", note="the stand copy holds no operation events.")
def _strip_op_objects(target):
    """

    Drops the dead ``op_events`` table and its indexes from the copied store and
    compacts it; ``op_events.db`` is never copied.
    """
    import sqlite3

    conn = sqlite3.connect(target, isolation_level=None)
    try:
        found = conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('op_events', 'op_events_run', 'op_events_element')"
        ).fetchall()
        if not found:
            return
        for name in ("op_events_run", "op_events_element"):
            conn.execute(f'DROP INDEX IF EXISTS "{name}"')
        had = any(row[0] == "op_events" for row in found)
        conn.execute('DROP TABLE IF EXISTS "op_events"')
        if had:
            conn.execute("VACUUM")
    finally:
        conn.close()


def _cow_clone_file(src: Path, dest: Path) -> bool:
    """Clone ``src`` to ``dest`` copy-on-write on APFS, Btrfs, or XFS reflink."""
    import shutil
    import subprocess

    if shutil.which("cp") is None:
        return False
    dest.unlink(missing_ok=True)
    flags = ["-c"] if sys.platform == "darwin" else ["--reflink=always", "-p"]
    done = subprocess.run(
        ["cp", *flags, str(src), str(dest)], capture_output=True, check=False
    )
    if done.returncode == 0:
        return True
    dest.unlink(missing_ok=True)
    return False


def _cow_clone_dir(src: Path, dest: Path) -> bool:
    """Clone directory ``src`` to ``dest`` copy-on-write where supported."""
    import shutil
    import subprocess

    if shutil.which("cp") is None:
        return False
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    flags = ["-c", "-R"] if sys.platform == "darwin" else ["--reflink=always", "-a"]
    done = subprocess.run(
        ["cp", *flags, str(src), str(dest)], capture_output=True, check=False
    )
    if done.returncode == 0:
        return True
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    return False


@implements(
    "COM-2904",
    note="removes any stale op_events.db in dest and backs up events.db consistently.",
)
@implements(
    "COM-2913",
    note="copy-on-write clones the live journal database and blobs on clone-capable file systems.",
)
def copy_store(project, dest):
    """Consistent stand copy; never copies discovery, capabilities or locks.

    Holds no operation events and no ``op_events.db`` (COM-2602).

    On copy-on-write file systems (APFS, Btrfs, XFS reflink), clones the live
    journal database and blobs copy-on-write (COM-2913); falls back to SQLite
    backup and tree copy otherwise.
    The destination has its own generated project identity from the caller.
    Both connections are closed on return: no file of a stand stays open (COM-2764).
    """
    import shutil
    import sqlite3
    from contextlib import closing

    project, dest = Path(project), Path(dest)
    src_runtime = project_runtime_dir(project)
    dest_runtime = project_runtime_dir(dest)
    for suffix in ("", "-wal", "-shm"):
        (dest_runtime / f"op_events.db{suffix}").unlink(missing_ok=True)
        (dest / "runtime" / f"op_events.db{suffix}").unlink(missing_ok=True)
    is_migrated = migrated(project)
    if is_migrated:
        relative = Path("tracestorage/events.sqlite")
    else:
        relative = Path("events.db")
    live, target = src_runtime / relative, dest_runtime / relative
    if live.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            Path(f"{target}{suffix}").unlink(missing_ok=True)
        cloned = _cow_clone_file(live, target)
        if cloned:
            live_wal = Path(f"{live}-wal")
            if live_wal.is_file() and not _cow_clone_file(
                live_wal, Path(f"{target}-wal")
            ):
                target.unlink(missing_ok=True)
                Path(f"{target}-wal").unlink(missing_ok=True)
                cloned = False
        if not cloned:
            source_uri = live.resolve().as_uri() + "?mode=ro"
            # ``with connection`` alone ends the transaction and leaves the file open.
            with closing(sqlite3.connect(source_uri, uri=True)) as source:
                with closing(sqlite3.connect(target)) as destination:
                    source.backup(destination)
        if not is_migrated and _has_op_objects(live):
            _strip_op_objects(target)
    if is_migrated:
        for relative in (Path("tracestorage/blobs"),):
            source = src_runtime / relative
            if source.is_dir():
                dest_blobs = dest_runtime / relative
                dest_blobs.parent.mkdir(parents=True, exist_ok=True)
                if not _cow_clone_dir(source, dest_blobs):
                    shutil.copytree(source, dest_blobs, dirs_exist_ok=True)
        proj_cache = src_runtime / "projections_cache.db"
        if proj_cache.is_file():
            dest_cache = dest_runtime / "projections_cache.db"
            dest_cache.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-wal", "-shm"):
                Path(f"{dest_cache}{suffix}").unlink(missing_ok=True)
            with closing(
                sqlite3.connect(proj_cache.resolve().as_uri() + "?mode=ro", uri=True)
            ) as source:
                with closing(sqlite3.connect(dest_cache)) as destination:
                    source.backup(destination)
    return target
