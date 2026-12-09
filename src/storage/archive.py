"""Archive of processed source elements, kept outside the active model.



Deprecated elements of the ``sources`` aspect whose transition to
``deprecated`` is older than N days are *moved* (file untouched, so the id and
content stay byte-identical) from ``aspects/`` to
``<project>/archive/sources/<YYYY-MM>/<id>.md``. The archive is not under
``aspects/``, so it is never indexed, validated or counted in metrics.
Journal events and ``derived_from`` links keep referencing the same id;
``read_archived`` resolves an exact id through the archive.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.storage.models import Element, ElementStatus
from src.storage.parser import parse_md_file
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-120")


ARCHIVE_DIR = Path("archive") / "sources"
SOURCES_ASPECT = "sources"
DEFAULT_ARCHIVE_DAYS = 7


def archive_root(project_path: Path) -> Path:
    return Path(project_path) / ARCHIVE_DIR


def find_archived_path(project_path: Path, element_id: str) -> Path | None:
    """Exact-id lookup of an archived element file (None if not archived)."""
    root = archive_root(project_path)
    if not root.is_dir() or "/" in element_id or "\\" in element_id:
        return None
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
    return moved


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
    return dest


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _deprecated_at,
    "5b0b1b459a264b2b566561b2df918ea2ef0b18d0e74952a8036b28b8284bbdba",
    "3b285401adb33bcc7b4fe45d640da0db9138371e0a218501fa27a895769f3538",
)
