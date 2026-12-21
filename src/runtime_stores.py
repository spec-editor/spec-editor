"""Schema version of the runtime stores and the stand's own copy of them."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from src.tracing import emit_op_event, implements, implements_module

implements_module(
    "COM-2040", "COM-2582.copy_runtime_stores", "COM-2591.check_release_stores"
)


VALIDATION_STORE_VERSION = 1
OP_STORE_VERSION = 1

_VALIDATION_REL = Path(".spec-editor") / "validation-requests.sqlite3"
_OP_REL = Path("runtime") / "op_events.db"
_JOURNAL_REL = Path("runtime") / "events.db"

STORE_ADOPTED_KIND = "journal/store-adopted"

_verified: set[tuple[int, str, int]] = set()


class StoreVersionError(RuntimeError):
    """A runtime store records a schema version this process refuses to open."""


def _recorded(path: Path) -> tuple[int, bool]:
    """(user_version, has_tables) of an existing store; the file is not written."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        version = con.execute("PRAGMA user_version").fetchone()[0]
        tables = con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    finally:
        con.close()
    return version, bool(tables)


def _create_empty(path: Path, version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    try:
        con.execute(f"PRAGMA user_version = {int(version)}")
    finally:
        con.close()


@implements("COM-2040.recreate_validation_store", silent=True)
def ensure_store_version(path: str | Path, version: int) -> None:
    """Create a missing store with ``version`` recorded; adopt version 0; refuse another.


    A store recorded at version 0 that holds tables predates versioning: ``version``
    is recorded on that same store, no row is deleted or recreated, and one
    ``journal/store-adopted`` record names the store and the process. Any other
    recorded version that differs is refused with :class:`StoreVersionError` naming
    the store, both versions and the process; the store is not written. A store
    with the current version is left unchanged.
    """
    path = Path(path)
    key = (os.getpid(), str(path), version)
    if key in _verified:
        return
    from src.legacy_db import _NAMES as _LEGACY_DB_NAMES
    from src.legacy_db import migrated

    if (
        path.name in _LEGACY_DB_NAMES
        and path.parent.name == "runtime"
        and migrated(path.parent.parent)
    ):
        _verified.add(key)
        return
    if not path.exists():
        _create_empty(path, version)
    else:
        recorded, has_tables = _recorded(path)
        if recorded == 0 and not has_tables:
            _create_empty(path, version)
        elif recorded == 0:
            _create_empty(path, version)
            emit_op_event(
                STORE_ADOPTED_KIND,
                "info",
                "validation store adopted",
                {
                    "operation": "recreate_validation_store",
                    "store": str(path),
                    "recorded_version": 0,
                    "process_version": version,
                    "process": f"pid {os.getpid()}",
                },
                element_id="COM-2040",
                operation="recreate_validation_store",
                delivery=True,
                project_path=path.parent.parent,
            )
        elif recorded != version:
            reason = (
                f"store {path} records version {recorded}, process version {version} "
                f"(pid {os.getpid()})"
            )
            report_store_refused(path.parent.parent, path, reason)
            raise StoreVersionError(reason)
    _verified.add(key)


@implements("COM-2588.report_store_refused", silent=True)
def report_store_refused(
    project_path: str | Path, store: str | Path, reason: str
) -> bool:
    """Raise one ``delivery/incident`` naming the refused store; the Ops tick reports it.


    The signature is ``store-refused:<store file name>``. While an incident with that
    signature is already in the journal, or this process already raised it, no second
    one is raised. Returns True when
    raised. Written to the journal, never to the operation-event store, which may be
    the refused one.
    """
    signature = f"store-refused:{Path(store).name}"
    try:
        # A raised incident may not be readable back yet (spilled or deferred write):
        # the process also remembers what it raised, and raises it at most once.
        key = (_resolved_key(project_path), signature)
        with _reported_lock:
            if key in _reported:
                return False
            _reported.add(key)
        from src.journal.reader import JournalReader

        reader = JournalReader(Path(project_path))
        for event in reader.iter_events(kinds=["delivery/incident"]):
            if (event.payload or {}).get("signature") == signature:
                return False
        emit_op_event(
            "delivery/incident",
            "info",  # journal only: never a row in the store that may be refused
            "runtime store refused",
            {
                "source": "COM-2588",
                "signature": signature,
                "summary": f"{signature}: {reason}"[:500],
            },
            element_id="COM-2588",
            operation="report_store_refused",
            delivery=True,
            project_path=Path(project_path),
        )
    except Exception:  # the report must never fail the store caller
        return False
    return True


_reported: set[tuple[str, str]] = set()
_reported_lock = threading.Lock()


def _copy_db(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


_stand_roots: dict[str, Path] = {}


_resolved_projects: dict[str, str] = {}


def _resolved_key(project_path: str | Path) -> str:
    """`str(Path(project_path).resolve())`, resolved once per spelling (COM-2589)."""
    raw = str(project_path)
    key = _resolved_projects.get(raw)
    if key is None:
        key = _resolved_projects[raw] = str(Path(project_path).resolve())
    return key


@implements("COM-2589.resolve_op_event_context", silent=True)
def store_root(project_path: str | Path) -> Path:
    """The directory whose stores this process opens: the stand's copy, else the project."""
    return _stand_roots.get(_resolved_key(project_path), Path(project_path))


@implements("COM-2582.copy_runtime_stores", silent=True)
def _deployed_revision(project_path: Path) -> str:
    """Revision of the last ``release/deployed`` event, else an empty string.


    The live journal is opened read-only: the stand build never runs its schema
    statements on the live installation's journal.
    """
    from src.legacy_db import migrated

    if migrated(project_path):
        return ""
    path = project_path / _JOURNAL_REL
    if not path.is_file():
        return ""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT json_extract(data, '$.payload.revision') FROM journal_events "
                "WHERE json_extract(data, '$.kind') = 'release/deployed' "
                "ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    return str(row[0] or "").strip() if row else ""


@implements("COM-2582.copy_runtime_stores", silent=True)
def check_journal_version(path: str | Path) -> None:
    """Refuse a journal copy whose recorded schema version differs from this build.


    The recorded version is ``journal_meta.schema_version`` (absent means 0). A
    different one raises :class:`StoreVersionError` naming the store, both versions
    and the process; the copy is not written.
    """
    from src.journal.store import SCHEMA_VERSION

    path = Path(path)
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT value FROM journal_meta WHERE key = 'schema_version'"
            ).fetchone()
        finally:
            con.close()
    except sqlite3.OperationalError:
        row = None  # no journal_meta yet: nothing recorded
    recorded = int(row[0]) if row else 0
    if recorded != SCHEMA_VERSION:
        raise StoreVersionError(
            f"store {path} records version {recorded}, process version "
            f"{SCHEMA_VERSION} (pid {os.getpid()})"
        )


@implements("COM-2582.copy_runtime_stores", silent=True)
def start_stand_stores(project_path: str | Path, build_revision: str) -> Path:
    """At stand start copy the live stores and redirect this process to the copy.


    The released revision is ``SPEC_EDITOR_RELEASED_REVISION``, else the revision of
    the last ``release/deployed`` journal event. Without one, or when it equals the
    build revision, the process keeps the live stores.
    """
    live = Path(project_path)
    released = os.environ.get("SPEC_EDITOR_RELEASED_REVISION", "").strip() or (
        _deployed_revision(live)
    )
    if str(live.resolve()) in _stand_roots:
        return _stand_roots[str(live.resolve())]
    if not released or released == build_revision:
        return live
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in build_revision)
    root = copy_runtime_stores(
        live, live / "runtime" / "stands" / safe, build_revision, released
    )
    if (root / _JOURNAL_REL).is_file():
        check_journal_version(root / _JOURNAL_REL)
    _stand_roots[str(live.resolve())] = root
    return root


def copy_runtime_stores(
    live_project: str | Path,
    stand_dir: str | Path,
    build_revision: str,
    released_revision: str,
) -> Path:
    """Copy the journal, operation events and validation store into ``stand_dir``.

    Returns the directory the stand opens (``stand_dir`` when its build differs from
    the released one, else ``live_project``). The live stores are only read. Every
    store is copied with its rows and recorded version; none is skipped or replaced
    by an empty one. A copy of another schema version is refused when opened
    (:func:`ensure_store_version`) and stays unchanged.
    """
    from src.legacy_db import migrated

    live = Path(live_project)
    if build_revision == released_revision:
        return live
    stand = Path(stand_dir)
    rels = (
        (_VALIDATION_REL,)
        if migrated(live)
        else (_JOURNAL_REL, _OP_REL, _VALIDATION_REL)
    )
    for rel in rels:
        if (live / rel).is_file():
            _copy_db(live / rel, stand / rel)
    return stand


def _open_refusal(path: Path, version: int | None) -> str | None:
    """Reason the candidate build refuses the store at ``path``, else None; nothing is written."""
    try:
        recorded, has_tables = _recorded(path)
    except sqlite3.Error as exc:
        return f"cannot be opened: {exc}"
    if (
        version is not None
        and not (recorded == 0 and not has_tables)
        and recorded != version
    ):
        return f"recorded version {recorded}, candidate version {version}"
    return None


@implements("COM-2591.check_release_stores", silent=True)
def check_release_stores(
    live_project: str | Path,
    opener: Callable[[Path, int | None], str | None] = _open_refusal,
) -> list[str]:
    """Open copies of the live journal, operation events and validation store.


    Each copy keeps the recorded schema version of its live store (the live stores are
    only read). ``opener(copy, expected_version)`` is the candidate build's open and
    returns the refusal reason or None. Returns one failure per refused store, naming
    the store; an empty list means the candidate passes.
    """
    from src.legacy_db import migrated

    live = Path(live_project)
    failures: list[str] = []
    stores = (
        ((_VALIDATION_REL, VALIDATION_STORE_VERSION),)
        if migrated(live)
        else (
            (_JOURNAL_REL, None),
            (_OP_REL, OP_STORE_VERSION),
            (_VALIDATION_REL, VALIDATION_STORE_VERSION),
        )
    )
    with tempfile.TemporaryDirectory(prefix="release-stores-") as tmp:
        for rel, version in stores:
            if not (live / rel).is_file():
                continue
            copy = Path(tmp) / rel
            _copy_db(live / rel, copy)
            reason = opener(copy, version)
            if reason:
                failures.append(f"store {rel.name} refused: {reason}")
    return failures
