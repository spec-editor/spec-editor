"""Archive of processed source elements, kept outside the active model.



Deprecated elements of the ``sources`` aspect whose transition to
``deprecated`` is older than N days are *moved* (file untouched, so the id and
content stay byte-identical) from ``aspects/`` to
``<project>/.spec-editor/archive/sources/<YYYY-MM>/<id>.md``. The archive is not under
``aspects/``, so it is never indexed, validated or counted in metrics.
Journal events and ``derived_from`` links keep referencing the same id;
``read_archived`` resolves an exact id through the archive.
"""

from __future__ import annotations

import shutil
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.storage.models import Element, ElementStatus
from src.storage.parser import parse_md_file
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-120")


ARCHIVE_DIR = Path(".spec-editor") / "archive" / "sources"
LEGACY_ARCHIVE_DIR = Path("archive") / "sources"
SOURCES_ASPECT = "sources"
DEFAULT_ARCHIVE_DAYS = 7
_COUNT_CACHE_TTL_SECONDS = 60.0
_COUNT_CACHE_LOCK = threading.Lock()
# Maps resolved project path -> (cached_at_monotonic, revision, list of deprecated_at datetimes)
_COUNT_CACHE: dict[str, tuple[float, str | None, list[datetime]]] = {}


def _storage_revision(storage) -> str | None:
    if storage is None:
        return None
    for attr in ("current_revision", "model_revision"):
        fn = getattr(storage, attr, None)
        if callable(fn):
            try:
                return str(fn())
            except Exception:
                return None
    return None


def _clear_archivable_cache(project_path: Path | None = None) -> None:
    with _COUNT_CACHE_LOCK:
        if project_path is None:
            _COUNT_CACHE.clear()
        else:
            _COUNT_CACHE.pop(str(Path(project_path).resolve()), None)


def _scan_deprecated_sources(
    project_path: Path, storage=None, schema=None
) -> list[datetime]:
    """Collect ``_deprecated_at`` timestamps for archivable deprecated sources."""
    src_dir = project_path / "aspects" / SOURCES_ASPECT
    if not src_dir.is_dir():
        return []
    timestamps: list[datetime] = []
    if storage is not None and callable(getattr(storage, "list_aspect", None)):
        summaries = storage.list_aspect(SOURCES_ASPECT)
        rglob_map: dict[str, Path] | None = None
        for summary in summaries:
            if (
                summary.aspect != SOURCES_ASPECT
                or summary.status != ElementStatus.DEPRECATED
            ):
                continue
            path = src_dir / f"{summary.id}.md"
            if not path.is_file():
                if rglob_map is None:
                    rglob_map = {p.stem: p for p in sorted(src_dir.rglob("*.md"))}
                found = rglob_map.get(summary.id)
                if found is None:
                    continue
                path = found
            since = _deprecated_at(project_path, summary.id, path)
            dest = (
                archive_root(project_path)
                / since.strftime("%Y-%m")
                / f"{summary.id}.md"
            )
            if not dest.exists():
                timestamps.append(since)
        return timestamps

    for path in sorted(src_dir.rglob("*.md")):
        try:
            element = parse_md_file(path, schema=schema)
        except Exception:
            continue
        if (
            element.aspect != SOURCES_ASPECT
            or element.status != ElementStatus.DEPRECATED
        ):
            continue
        since = _deprecated_at(project_path, element.id, path)
        dest = archive_root(project_path) / since.strftime("%Y-%m") / f"{element.id}.md"
        if not dest.exists():
            timestamps.append(since)
    return timestamps


@implements("COM-120.count_archivable_sources")
def count_archivable_sources(
    project_path: Path,
    days: int = DEFAULT_ARCHIVE_DAYS,
    *,
    now: datetime | None = None,
    storage=None,
) -> int:
    """Return the cached count of deprecated sources older than ``days`` days.

    Strictly read-only: matches ``archive_sources(..., dry_run=True)``
    semantics without emitting events or modifying files. Repeat calls reuse
    cached deprecation timestamps while the storage revision (if given) and
    TTL remain valid.
    """
    project_path = Path(project_path)
    cache_key = str(project_path.resolve())
    rev = _storage_revision(storage)
    monotonic_now = time.monotonic()

    with _COUNT_CACHE_LOCK:
        cached = _COUNT_CACHE.get(cache_key)
        if (
            cached is not None
            and cached[1] == rev
            and (monotonic_now - cached[0]) < _COUNT_CACHE_TTL_SECONDS
        ):
            timestamps = cached[2]
        else:
            timestamps = None

    if timestamps is None:
        timestamps = _scan_deprecated_sources(project_path, storage=storage)
        with _COUNT_CACHE_LOCK:
            _COUNT_CACHE[cache_key] = (monotonic_now, rev, timestamps)

    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    return sum(1 for since in timestamps if since <= cutoff)


def archive_root(project_path: Path) -> Path:
    return Path(project_path) / ARCHIVE_DIR


def find_archived_path(project_path: Path, element_id: str) -> Path | None:
    """Exact-id lookup of an archived element file (None if not archived)."""
    if "/" in element_id or "\\" in element_id:
        return None
    for root in (
        archive_root(project_path),
        Path(project_path) / LEGACY_ARCHIVE_DIR,
    ):
        if not root.is_dir():
            continue
        for path in sorted(root.glob(f"*/{element_id}.md")):
            return path
    return None


def read_archived(project_path: Path, element_id: str, schema=None) -> Element:
    """Read the full element from the archive. Raises KeyError if absent."""
    path = find_archived_path(project_path, element_id)
    if path is None:
        raise KeyError(f"Element not found: {element_id}")
    return parse_md_file(path, schema=schema)


def _deprecated_at(project_path: Path, element_id: str, fallback: Path) -> datetime:
    """Time of the last transition to deprecated (journal), else file mtime."""
    latest: datetime | None = None
    try:
        from src.journal.reader import JournalReader

        for ev in _native_journal_iter(
            JournalReader(project_path), kinds=["status/transition"], element=element_id
        ):
            if (ev.payload or {}).get("new_status") != "deprecated":
                continue
            ts = datetime.fromisoformat(str(ev.ts).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            latest = ts
    except Exception:
        latest = None
    if latest is None:
        latest = datetime.fromtimestamp(fallback.stat().st_mtime, tz=UTC)
    return latest


@implements("COM-120")
def _emit_event(kind: str, payload: dict | None = None, **fields):
    """Write an archive event through emit_op_event."""
    return emit_op_event(
        kind,
        "info",
        kind,
        payload,
        element_id="COM-120",
        delivery=True,
        **fields,
        operation=kind,
    )


def _emit(project_path: Path, element: Element, action: str, path: Path) -> None:
    _emit_event(
        "element/changed",
        {
            "element_id": element.id,
            "action": action,
            "aspect": element.aspect,
            "element_type": element.element_type,
            "status": element.status.value,
            "before_hash": None,
            "after_hash": None,
            "path": str(path),
        },
        elements=[element.id],
        project_path=str(project_path),
    )


# Manual CLI-only migration: a plain COM-120 marker, not an operation address,
# so check_observable("COM-120") reports only the live operation
# COM-120.count_archivable_sources (COM-120.operation_list).
@implements("COM-120")
def archive_sources(
    project_path: Path,
    days: int = DEFAULT_ARCHIVE_DAYS,
    *,
    now: datetime | None = None,
    schema=None,
    dry_run: bool = False,
) -> list[str]:
    """Move sources deprecated for more than ``days`` days into the archive.

    Only the ``sources`` aspect is ever touched. Returns the archived ids;
    with ``dry_run`` the ids that would be archived, moving nothing.
    """
    project_path = Path(project_path)
    aspects = project_path / "aspects"
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    moved: list[str] = []
    src_dir = aspects / SOURCES_ASPECT
    if not src_dir.is_dir():
        return moved
    for path in sorted(src_dir.rglob("*.md")):
        try:
            element = parse_md_file(path, schema=schema)
        except Exception:
            continue
        if (
            element.aspect != SOURCES_ASPECT
            or element.status != ElementStatus.DEPRECATED
        ):
            continue
        since = _deprecated_at(project_path, element.id, path)
        if since > cutoff:
            continue
        dest = archive_root(project_path) / since.strftime("%Y-%m") / f"{element.id}.md"
        if dest.exists():
            continue
        if dry_run:
            moved.append(element.id)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))
        _emit(project_path, element, "archived", dest)
        moved.append(element.id)
    if moved and not dry_run:
        _clear_archivable_cache(project_path)
    return moved


# Manual CLI-only restore: a plain COM-120 marker, not an operation address.
@implements("COM-120")
def unarchive(
    project_path: Path, element_id: str, schema=None, *, dry_run: bool = False
) -> Path:
    """Return an archived element to ``aspects/sources``; journals the move.

    Raises KeyError if the id is not archived, FileExistsError if an active
    element file with that name already exists.
    """
    project_path = Path(project_path)
    path = find_archived_path(project_path, element_id)
    if path is None:
        raise KeyError(f"Element not archived: {element_id}")
    element = parse_md_file(path, schema=schema)
    dest = project_path / "aspects" / SOURCES_ASPECT / f"{element_id}.md"
    if dest.exists():
        raise FileExistsError(str(dest))
    if dry_run:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(dest))
    _emit(project_path, element, "unarchived", dest)
    _clear_archivable_cache(project_path)
    return dest


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _deprecated_at,
    "5b0b1b459a264b2b566561b2df918ea2ef0b18d0e74952a8036b28b8284bbdba",
    "3b285401adb33bcc7b4fe45d640da0db9138371e0a218501fa27a895769f3538",
)
