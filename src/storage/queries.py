"""Shared storage queries used across the codebase.

Eliminates duplicated loops over list_all() + read_element()
and other repetitive storage access patterns.
"""

import shutil
from pathlib import Path
from typing import Any

import yaml

from src.journal.context import status_provenance
from src.storage.adapter import StorageAdapter
from src.storage.models import Element, ElementStatus
from src.tracing import implements


def get_orphan_ids(storage: StorageAdapter) -> list[str]:
    """Return IDs of elements with no parent, children, or relationships."""
    ids = []
    for summary in storage.list_all():
        if summary.id.startswith("SRC-"):
            continue
        if not summary.parent and not summary.children and not summary.relationships:
            ids.append(summary.id)
    return ids


@implements("WID-061")
def compute_link_flags(
    storage: StorageAdapter, summaries: list | None = None
) -> dict[str, tuple[bool, bool]]:
    """Compute (has_incoming, has_outgoing) relationship flags for every element.



    An outgoing edge is recorded from an element to each id in its own
    ``parent``, ``children``, ``relationships`` targets, and ``derived_from``.
    Incoming edges are derived by inverting those edges, so a typed
    relationship recorded only on the source (unlike ``parent``/``children``,
    which are expected to mirror each other) still marks the target element
    as linked.
    """
    if summaries is None:
        summaries = storage.list_all()
    outgoing: dict[str, bool] = {}
    incoming: dict[str, bool] = {s.id: False for s in summaries}

    for summary in summaries:
        targets: set[str] = set()
        if summary.parent:
            targets.add(summary.parent)
        targets.update(summary.children)
        for entries in summary.relationships.values():
            for entry in entries:
                targets.add(entry.target)
        targets.update(summary.derived_from)

        outgoing[summary.id] = bool(targets)
        for target_id in targets:
            if target_id in incoming:
                incoming[target_id] = True

    return {eid: (incoming[eid], outgoing.get(eid, False)) for eid in incoming}


@implements("WID-061")
def get_unlinked_ids(
    storage: StorageAdapter, summaries: list | None = None
) -> list[str]:
    """Return IDs of elements with neither incoming nor outgoing relationships."""
    flags = compute_link_flags(storage, summaries)
    return [
        eid
        for eid, (has_incoming, has_outgoing) in flags.items()
        if not has_incoming and not has_outgoing
    ]


@implements("WID-063")
def get_suspect_ids(
    storage: StorageAdapter, summaries: list | None = None
) -> list[str]:
    """Return IDs of elements with at least one suspect relationship.

    The project-wide "suspect count" for WID-063. Computed entirely from
    the summary cache behind ``storage.list_all()`` (relationships +
    content_hash), so — like FIE-027's other suspect-link checks — it costs
    no per-element content reads.


    """
    from src.storage.relationships import (
        annotate_relationships,
        element_has_suspect_relationships,
    )

    if summaries is None:
        summaries = storage.list_all()
    version_map = {summary.id: summary.content_hash for summary in summaries}
    ids = []
    for summary in summaries:
        if not summary.relationships:
            continue
        annotated = annotate_relationships(summary, version_map=version_map)
        if element_has_suspect_relationships(annotated):
            ids.append(summary.id)
    return ids


def load_all_elements(storage: StorageAdapter) -> list[Element]:
    """Load all elements from storage, skipping unreadable ones."""
    elements = []
    for summary in storage.list_all():
        try:
            elements.append(storage.read_element(summary.id))
        except Exception:
            pass  # skip corrupted/unreadable elements
    return elements


@implements("COM-702", "COM-1595", note="the element/changed append goes through")
def promote_drafts_to_reviewed(storage: StorageAdapter) -> int:
    """Promote all DRAFT elements to REVIEWED (except SRC).

    Returns the count of promoted elements.


    """
    count = 0
    for summary in storage.list_all():
        if summary.id.startswith("SRC-"):
            continue
        try:
            element = storage.read_element(summary.id)
            if element.status == ElementStatus.DRAFT:
                element.status = ElementStatus.REVIEWED
                prov = status_provenance(default_actor="human:cli")
                prov["run_id"] = prov["run_id"] or "rule:promote_drafts_to_reviewed"

                # journal writer -> append_event -> guard_journal_owner (owner-only).
                storage.write_element(element, **prov)
                count += 1
        except Exception:
            pass
    return count


def iter_aspect_frontmatters(
    project_path: str | Path, aspect_name: str
) -> list[dict[str, Any]]:
    """Read YAML frontmatter dicts from one aspect's top-level ``*.md`` files.

    Lightweight and lock-free so callers inside tracing/startup can inspect
    model metadata without constructing a full storage index.
    """
    folder = Path(project_path) / "aspects" / aspect_name
    try:
        files = sorted(folder.glob("*.md"))
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        if not text.startswith("---"):
            continue
        parts = text.split("---", 2)
        if len(parts) < 3:
            continue
        try:
            meta = yaml.safe_load(parts[1]) or {}
        except yaml.YAMLError:
            continue
        if isinstance(meta, dict):
            out.append(meta)
    return out


@implements("REQ-140")
def find_decision_record_ids(project_path: str | Path) -> list[str]:
    """Ids of decision records under ``aspects/`` (excluding ``_deleted``)."""
    aspects = Path(project_path) / "aspects"
    if not aspects.is_dir():
        return []
    ids: list[str] = []
    for path in sorted(aspects.rglob("*.md")):
        rel = path.relative_to(aspects)
        if rel.parts[0] == "_deleted":
            continue
        text = path.read_text(encoding="utf-8")
        head = text.split("---", 2) if text.startswith("---") else []
        try:
            front = yaml.safe_load(head[1]) if len(head) == 3 else None
        except yaml.YAMLError:
            front = None
        if not isinstance(front, dict):
            front = {}
        element_type = str(front.get("element_type") or "")
        if (
            "decisions" in rel.parts[:-1]
            or front.get("aspect") == "decisions"
            or element_type.rsplit(".", 1)[-1] == "decision"
        ):
            ids.append(str(front.get("id") or path.stem))
    return ids


@implements("REQ-140")
def aspect_dir_exists(project_path: str | Path, aspect_name: str) -> bool:
    """Whether ``aspects/<aspect_name>`` exists on disk."""
    return (Path(project_path) / "aspects" / aspect_name).exists()


@implements("REQ-140")
def remove_empty_aspect_dir(project_path: str | Path, aspect_name: str) -> bool:
    """Remove ``aspects/<aspect_name>`` when it contains no ``*.md`` files."""
    folder = Path(project_path) / "aspects" / aspect_name
    if folder.exists() and not any(folder.rglob("*.md")):
        shutil.rmtree(folder)
        return True
    return False


@implements("REQ-140")
def element_in_folder(
    storage: StorageAdapter, element_id: str, folder_name: str
) -> bool:
    """Whether ``element_id`` is stored inside a folder named ``folder_name``."""
    path = storage.get_element_path(element_id)
    return bool(path and folder_name in Path(path).parts[:-1])


def copy_element_file(
    source_project: str | Path,
    target_project: str | Path,
    storage: StorageAdapter,
    element_id: str,
) -> bool:
    """Copy one element's markdown file into ``target_project`` preserving layout."""
    src_root = Path(source_project) / "aspects"
    rel = storage.get_element_path(element_id)
    if not rel:
        return False
    source = Path(rel) if Path(rel).is_absolute() else src_root / rel
    if not source.is_file():
        return False
    target = Path(target_project) / "aspects" / source.relative_to(src_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return True


def link_model_dir(source_project: str | Path, target_project: str | Path) -> bool:
    """Symlink the model directory from ``source_project`` into ``target_project`` if absent."""
    src_dir = Path(source_project) / "aspects"
    dst_dir = Path(target_project) / "aspects"
    if src_dir.is_dir() and not dst_dir.exists():
        dst_dir.symlink_to(src_dir.resolve())
        return True
    return False
