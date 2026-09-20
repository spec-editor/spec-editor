"""Filesystem storage implementation (.md + YAML frontmatter)."""

import concurrent.futures
import functools
import os
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from src.agents.events import get_event_bus
from src.config import get_logger
from src.config.methodology import load_methodology
from src.storage.adapter import StorageAdapter
from src.storage.blobs import BlobStore
from src.storage.models import (
    Element,
    ElementStatus,
    ElementSummary,
    RelationshipEntry,
    element_to_summary,
)
from src.storage.parser import (
    _FRONTMATTER_FIELDS,
    ParseSchema,
    _is_attribute_key,
    find_attribute_collisions,
    parse_md_file,
    write_md_file,
)
from src.tracing import implements

if TYPE_CHECKING:
    from src.agents.events import EventBus

logger = get_logger(__name__)

# Maximum worker threads for parallel index rebuild
_REBUILD_MAX_WORKERS = 8

# Class-level cache: project_path -> EventBus
# Avoids recreating Redis connections and reparsing YAML on every write.
_event_bus_cache: dict[str, "EventBus"] = {}


def _fast_parse_file(
    md_file: Path,
    schema: "ParseSchema | None" = None,
) -> tuple[str, Path, str, str, ElementSummary, str] | None:
    """Fast file parsing for index rebuild.

    Uses direct YAML parsing instead of the heavier frontmatter library,
    and constructs ElementSummary directly without Pydantic validation.
    Returns (element_id, rel_path, aspect, title, summary, search_text) or None.
    """
    try:
        text = md_file.read_text(encoding="utf-8")
    except Exception:
        return None

    content = ""
    fm: dict = {}
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            try:
                fm = yaml.safe_load(parts[1]) or {}
            except Exception:
                pass
            content = (parts[2] or "").strip()
    elif text.startswith("+++"):
        parts = text.split("+++", 2)
        if len(parts) >= 3:
            try:
                fm = yaml.safe_load(parts[1]) or {}
            except Exception:
                pass
            content = (parts[2] or "").strip()

    element_id = fm.get("id", "")
    if not element_id:
        return None

    aspect = fm.get("aspect", "")
    title = fm.get("title", "")
    element_type = fm.get("element_type", "")
    status_raw = fm.get("status", "draft")
    parent = fm.get("parent")
    children = fm.get("children", [])
    tags = fm.get("tags", [])

    # Type-specific attributes: any top-level frontmatter key not otherwise
    # recognized (core field or canonical `relationships` dict) that
    # classifies as an attribute rather than a relationship shorthand — see
    # src.storage.parser._is_attribute_key for the shared classification
    # rules this mirrors.
    attributes: dict = {}
    for key, value in fm.items():
        if key in _FRONTMATTER_FIELDS:
            continue
        if _is_attribute_key(key, value, aspect, element_type, schema):
            attributes[key] = value

    relationships_raw = fm.get("relationships", {})
    relationships: dict[str, list[RelationshipEntry]] = {}
    if relationships_raw:
        for rel_type, entries in relationships_raw.items():
            if isinstance(entries, list):
                rel_list = []
                for entry in entries:
                    if isinstance(entry, dict):
                        rel_list.append(
                            RelationshipEntry.model_construct(
                                role=entry.get("role", rel_type),
                                target=entry.get("target", ""),
                            )
                        )
                    elif isinstance(entry, str):
                        rel_list.append(
                            RelationshipEntry.model_construct(
                                role=rel_type, target=entry
                            )
                        )
                if rel_list:
                    relationships[rel_type] = rel_list

    try:
        status = ElementStatus(status_raw)
    except ValueError:
        status = ElementStatus.DRAFT

    summary = ElementSummary.model_construct(
        aspect=aspect,
        element_type=element_type,
        id=element_id,
        title=title,
        status=status,
        parent=parent,
        children=children if isinstance(children, list) else [],
        relationships=relationships,
        tags=tags if isinstance(tags, list) else [],
        attributes=attributes,
    )

    search_text = " ".join([element_id, title or "", content]).lower()
    rel_path = md_file.relative_to(md_file.parent.parent)
    return (element_id, rel_path, aspect, title, summary, search_text)


def _fast_parse_file_with_base(
    args: tuple[Path, Path],
    schema: "ParseSchema | None" = None,
) -> tuple[str, Path, str, str, ElementSummary, str] | None:
    """Wrapper: parses file with explicit base path for relative path calculation."""
    md_file, base_path = args
    result = _fast_parse_file(md_file, schema=schema)
    if result is None:
        return None
    element_id, _, aspect, title, summary, search_text = result
    # Correctly compute path relative to aspects base
    rel_path = md_file.relative_to(base_path)
    return (element_id, rel_path, aspect, title, summary, search_text)


def _get_cached_event_bus(project_path: str) -> "EventBus | None":
    """Get or create a cached EventBus for the given project path."""
    cached = _event_bus_cache.get(project_path)
    if cached is not None:
        return cached
    try:
        bus = get_event_bus(project_path)
        _event_bus_cache[project_path] = bus
        return bus
    except Exception:
        return None


def _journal_append(
    project_path: str,
    kind: str,
    payload: dict,
    elements: list[str] | None = None,
) -> None:
    """Best-effort append to the project's journal.

    Mirrors the fire-and-forget ``_get_cached_event_bus`` + ``bus.publish``
    pattern above: a journal failure must never break storage. Uses
    ``get_journal`` directly (storage already knows its own project path)
    but still stamps ids from the ambient journal run-context.
    """
    try:
        from src.journal import get_journal
        from src.journal.context import get_run_context

        writer = get_journal(project_path)
        if writer is None:
            return
        ctx = get_run_context()
        writer.append(
            kind,
            payload,
            run_id=ctx.get("run_id"),
            parent_run_id=ctx.get("parent_run_id"),
            agent=ctx.get("agent"),
            elements=elements or [],
            env=ctx.get("env"),
        )
    except Exception as exc:
        logger.debug("journal_emit_failed", kind=kind, error=str(exc))


def _journal_actor() -> str:
    """Best-effort: the current agent id from the journal run-context, or 'unknown'."""
    try:
        from src.journal.context import get_run_context

        return get_run_context().get("agent") or "unknown"
    except Exception:
        return "unknown"


@implements("CA-002")
class FilesystemStorage(StorageAdapter):
    """Element storage as .md files in the aspects/ folder.

    Structure:
        <project_root>/aspects/
        ├── modules/
        │   ├── MOD-001.md
        │   └── components/
        │       └── MOD-001-C1.md
        ├── user_scenarios/
        └── ...
    """

    def __init__(self, project_path: Path) -> None:
        self._project_path = Path(project_path)
        self._aspects_path = self._project_path / "aspects"

        # Cache: element id -> relative path to .md file
        self._index: dict[str, Path] = {}
        # Cache: element id -> ElementSummary (avoids re-parsing files for lists)
        self._summary_cache: dict[str, ElementSummary] = {}
        # Cache: element id -> full searchable text (id + title + content)
        self._search_cache: dict[str, str] = {}
        # Cache: aspect -> {lowercase_title: element_id} for O(1) dedup lookup
        self._title_cache: dict[str, dict[str, str]] = {}
        # Cache: aspect -> set of element_ids for O(1) aspect queries
        self._aspect_index: dict[str, set[str]] = {}
        # Guards the whole of _rebuild_index (so two concurrent rebuilds
        # can't interleave) and the in-place cache mutations performed by
        # writers (write_element / delete_element / parent-sync helpers) —
        # see _rebuild_index for why this makes concurrent readers safe
        # without themselves taking the lock.
        self._rebuild_lock = threading.RLock()
        # (file_count, max_mtime_ns) fingerprint of the aspects tree as of
        # the last successful _rebuild_index — see refresh_if_changed().
        self._last_fingerprint: tuple[int, int] = (-1, -1)
        # Methodology-derived schema used to classify frontmatter keys as
        # core fields / declared attributes / relationships (None when the
        # project has no methodology.yaml — e.g. bare tmp_path in tests).
        self._schema: ParseSchema | None = None
        self.reload_schema()
        # Content-addressed store for element/changed before/after version
        # text (Phase 6.1a) — honors the same SPEC_EDITOR_JOURNAL=0 kill
        # switch as the journal itself.
        self._blobs = BlobStore(self._project_path)
        self._rebuild_index()

    def reload_schema(self) -> None:
        """(Re)load the parse schema from ``<project>/methodology.yaml``.

        Best-effort: a missing or unparsable methodology.yaml falls back to
        ``schema=None`` (legacy frontmatter classification only) rather than
        raising, since many callers build a FilesystemStorage on a bare
        directory with no methodology.yaml at all.
        """
        methodology_path = self._project_path / "methodology.yaml"
        if not methodology_path.is_file():
            self._schema = None
            return
        try:
            methodology = load_methodology(methodology_path)
            self._schema = ParseSchema.from_methodology(methodology)
        except Exception as exc:
            logger.debug("schema_load_failed", error=str(exc))
            self._schema = None

    @property
    def schema(self) -> ParseSchema | None:
        """The methodology-derived :class:`ParseSchema` this storage parses with.

        ``None`` when the project has no (loadable) ``methodology.yaml``.
        Exposed so ``src.diff`` can parse a version's blob text with the
        exact same attribute/relationship classification the storage
        itself uses (see ``src/storage/parser.py``: ``parse_md_text``).
        """
        return self._schema

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    @implements("REQ-003")
    def read_element(self, element_id: str) -> Element:
        """Read a full element by ID.

        Raises:
            KeyError: element not found
        """
        path = self._resolve_path(element_id)
        return parse_md_file(path, schema=self._schema)

    @implements("REQ-003")
    def write_element(
        self,
        element: Element,
        strict_refs: bool = False,
        dedupe_by_title: bool = True,
    ) -> None:
        """Create or update an element.

        When updating an existing element (same ID), only the fields explicitly
        set in the incoming element are updated — existing relationships,
        children, etc. are preserved. This prevents accidental data loss
        when agents update just the status field.

        ``dedupe_by_title`` (default True) controls the same-aspect title-
        collision merge below for NEW elements (no existing id match) —
        set it False for system-created elements with their own unique,
        caller-assigned ids (e.g. plugin-owned element kinds), where
        merging away a same-titled sibling would silently drop data that
        was never actually written to disk.
        """
        old_path = self._index.get(element.id)
        old_parent: str | None = None
        old_status: ElementStatus | None = None

        # Raw on-disk text of the element being updated, captured before any
        # merge/write touches it — this is the "before" version for the
        # element/changed hashes below (Phase 6.1b). None for a brand-new
        # element (nothing to capture).
        before_text: str | None = None
        if old_path is not None:
            try:
                before_text = (self._aspects_path / old_path).read_text(
                    encoding="utf-8"
                )
            except OSError:
                before_text = None

        # Merge with existing element if updating
        if old_path is not None:
            try:
                existing = parse_md_file(
                    self._aspects_path / old_path, schema=self._schema
                )
                old_parent = existing.parent
                old_status = existing.status
                # Incoming explicitly set relationships (even if empty — agent
                # cleared them via remove_relationship). Only preserve existing
                # when relationships field is genuinely absent (None).
                if element.relationships is not None:
                    pass  # use incoming as-is
                elif existing.relationships:
                    element.relationships = existing.relationships
                # Preserve children if incoming has none (None); overwrite if provided
                if element.children is not None:
                    pass  # use incoming as-is (even if empty [])
                elif existing.children:
                    element.children = existing.children
                # Preserve parent if incoming has none, but respect explicit parent=null
                if not element.parent and existing.parent:
                    element.parent = existing.parent
                # Preserve content if incoming is empty, else prefer longer
                if not element.content and existing.content:
                    element.content = existing.content
                elif (
                    element.content
                    and existing.content
                    and len(existing.content) > len(element.content)
                ):
                    element.content = existing.content
                # Preserve title if incoming is empty
                if not element.title and existing.title:
                    element.title = existing.title
                # Merge attributes: incoming keys win, existing keys not
                # touched by the incoming write are preserved. A caller
                # clears an attribute explicitly by setting it to None.
                element.attributes = {**existing.attributes, **element.attributes}
            except Exception:
                pass  # If we can't read existing, write the new one as-is

        # Drop explicit-clear (None) attribute values now that the merge is
        # resolved — they must not leak into caches/summaries as "cleared".
        if element.attributes:
            element.attributes = {
                k: v for k, v in element.attributes.items() if v is not None
            }

        # Attribute names must not collide with a core field or (when the
        # methodology schema is known) a declared relationship type — such
        # a collision would silently corrupt that other key on write.
        collisions = find_attribute_collisions(element.attributes, self._schema)
        if collisions:
            raise ValueError(
                f"Element '{element.id}': attribute name(s) {collisions} collide "
                f"with a core field or relationship type and cannot be stored "
                f"as attributes."
            )

        # Check: cannot create an element with an ID that is already taken by another file
        if old_path is None and self.exists(element.id):
            raise ValueError(
                f"Element with ID '{element.id}' already exists. "
                f"Use a different ID or delete the existing one."
            )

        # Deduplication: if creating a new element (no old_path), check for existing
        # element with same title in same aspect (case-insensitive). If found, merge.
        if old_path is None and dedupe_by_title:
            existing_id = self._find_by_title(element.aspect, element.title)
            if existing_id and existing_id != element.id:
                try:
                    dup_old_path = self._aspects_path / self._index[existing_id]
                    try:
                        dup_before_text: str | None = dup_old_path.read_text(
                            encoding="utf-8"
                        )
                    except OSError:
                        dup_before_text = None
                    dup = parse_md_file(dup_old_path, schema=self._schema)
                    # Merge: content (longer wins), relationships (union),
                    # children (union), derived_from (union)
                    if element.content and len(element.content) > len(
                        dup.content or ""
                    ):
                        dup.content = element.content
                    if element.relationships:
                        for rel_type, targets in element.relationships.items():
                            existing_targets = {
                                e.target for e in dup.relationships.get(rel_type, [])
                            }
                            new_targets = {
                                e.target if hasattr(e, "target") else str(e)
                                for e in (
                                    targets if isinstance(targets, list) else [targets]
                                )
                            }
                            merged = sorted(existing_targets | new_targets)
                            dup.relationships[rel_type] = [
                                RelationshipEntry(role=rel_type, target=t)
                                for t in merged
                            ]
                    if element.children:
                        dup.children = sorted(
                            set(dup.children or []) | set(element.children)
                        )
                    if element.derived_from:
                        dup.derived_from = sorted(
                            set(dup.derived_from or []) | set(element.derived_from)
                        )
                    with self._rebuild_lock:
                        self._index.pop(dup.id, None)
                    path = self._aspects_path / self._index.get(
                        dup.id, self._make_path(dup)
                    )
                    # Use atomic write for the merged element
                    path.parent.mkdir(parents=True, exist_ok=True)
                    fd, tmp_path = tempfile.mkstemp(
                        suffix=".md", prefix="spec-", dir=str(path.parent)
                    )
                    try:
                        write_md_file(Path(tmp_path), dup, schema=self._schema)
                    finally:
                        os.close(fd)
                    # Blob written before os.replace (Phase 6.1b): a crash
                    # between the two never leaves an element/changed event
                    # without a durable version to point at.
                    dup_after_text = Path(tmp_path).read_text(encoding="utf-8")
                    dup_after_hash = self._blobs.put(dup_after_text)
                    os.replace(tmp_path, path)
                    dup_before_hash = (
                        self._blobs.put(dup_before_text)
                        if dup_before_text is not None
                        else None
                    )
                    # Update caches after dedup merge — locked so a
                    # concurrent _rebuild_index swap can't clobber this
                    # in-flight write (see _rebuild_index docstring).
                    with self._rebuild_lock:
                        self._index[dup.id] = self._make_path(dup).relative_to(
                            self._aspects_path
                        )
                        self._summary_cache[dup.id] = element_to_summary(dup)
                        self._aspect_index.setdefault(dup.aspect, set()).add(dup.id)
                        self._search_cache[dup.id] = " ".join(
                            [
                                dup.id or "",
                                dup.title or "",
                                dup.content or "",
                            ]
                        ).lower()
                        self._update_title_cache(dup.id, dup.aspect, dup.title)
                    # Visible by default (not just debug) — a same-titled
                    # write silently disappearing into an existing element
                    # is exactly the kind of data loss this needs to
                    # surface, even though it's the intended behavior for
                    # LLM-agent-authored elements (see dedupe_by_title).
                    logger.warning(
                        "dedup_merged",
                        attempted_id=element.id,
                        new_title=element.title,
                        into=dup.id,
                        aspect=element.aspect,
                    )
                    _journal_append(
                        str(self._project_path),
                        "element/changed",
                        {
                            "element_id": dup.id,
                            "action": "merged",
                            "aspect": dup.aspect,
                            "element_type": dup.element_type,
                            "status": dup.status.value,
                            "attempted_id": element.id,
                            "attempted_title": element.title,
                            "before_hash": dup_before_hash,
                            "after_hash": dup_after_hash,
                            "path": str(path.relative_to(self._aspects_path)),
                        },
                        elements=[dup.id],
                    )
                    # Fire-and-forget event publish
                    try:
                        bus = _get_cached_event_bus(str(self._project_path))
                        if bus:
                            bus.publish(
                                "elements:changed",
                                {
                                    "action": "write",
                                    "elementId": dup.id,
                                    "aspect": dup.aspect,
                                },
                            )
                    except Exception:
                        pass
                    return  # Merged — don't create duplicate
                except Exception as exc:
                    logger.warning("dedup_merge_error", error=str(exc))
                    # Fall through to create new element

        with self._rebuild_lock:
            self._index.pop(element.id, None)

        # Reference validation
        self._validate_references(element, strict=strict_refs)

        # Cycle detection: walk parent chain instead of loading all elements
        if element.parent:
            cycle_msg = self._check_parent_cycle(element.id, element.parent)
            if cycle_msg:
                raise ValueError(cycle_msg)

        if old_path:
            path = self._aspects_path / old_path
        else:
            # _make_path returns relative path from _aspects_path
            path = self._make_path(element)

        # Atomic write: temp file + rename
        path.parent.mkdir(parents=True, exist_ok=True)
        after_hash: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                suffix=".md",
                prefix="spec-",
                dir=str(path.parent),
            )
            try:
                write_md_file(Path(tmp_path), element, schema=self._schema)
            finally:
                os.close(fd)
            # Blob written before os.replace (Phase 6.1b): a crash between
            # the two never leaves an element/changed event without a
            # durable version to point at.
            after_text = Path(tmp_path).read_text(encoding="utf-8")
            after_hash = self._blobs.put(after_text)
            os.replace(tmp_path, path)
        except Exception:
            # On error, delete temp file
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

        before_hash = self._blobs.put(before_text) if before_text is not None else None

        # Update the index + caches — locked so a concurrent _rebuild_index
        # swap can't clobber this in-flight write (see _rebuild_index
        # docstring); the section is kept to pure in-memory mutations, no
        # file I/O, so it stays short.
        with self._rebuild_lock:
            self._index[element.id] = path.relative_to(self._aspects_path)
            self._summary_cache[element.id] = element_to_summary(element)
            self._aspect_index.setdefault(element.aspect, set()).add(element.id)
            self._search_cache[element.id] = " ".join(
                [
                    element.id or "",
                    element.title or "",
                    element.content or "",
                ]
            ).lower()
            self._update_title_cache(element.id, element.aspect, element.title)

        # Sync parent: remove from old parent if parent changed, add to new parent
        # Note: old_parent was captured during merge phase (before file write)
        if element.parent and element.parent != old_parent:
            self._sync_parent_children(element.id, element.parent)
        if old_parent and old_parent != element.parent:
            self._remove_from_parent_children(element.id, old_parent)

        # Fire-and-forget journal events: status transition (if any) + write
        if old_status is not None and old_status != element.status:
            _journal_append(
                str(self._project_path),
                "status/transition",
                {
                    "element_id": element.id,
                    "old_status": old_status.value,
                    "new_status": element.status.value,
                    "by": _journal_actor(),
                },
                elements=[element.id],
            )
        _journal_append(
            str(self._project_path),
            "element/changed",
            {
                "element_id": element.id,
                "action": "created" if old_path is None else "updated",
                "aspect": element.aspect,
                "element_type": element.element_type,
                "status": element.status.value,
                "before_hash": before_hash,
                "after_hash": after_hash,
                "path": str(path.relative_to(self._aspects_path)),
            },
            elements=[element.id],
        )

        # Fire-and-forget event publish
        try:
            bus = _get_cached_event_bus(str(self._project_path))
            if bus:
                bus.publish(
                    "elements:changed",
                    {
                        "action": "write",
                        "elementId": element.id,
                        "aspect": element.aspect,
                    },
                )
        except Exception:
            pass

        logger.debug("write_element", element_id=element.id, path=str(path))

    def delete_element(self, element_id: str) -> None:
        """Delete an element by ID."""
        path = self._resolve_path(element_id)

        # Remove from parent's children
        element = None
        try:
            element = parse_md_file(self._aspects_path / path, schema=self._schema)
            if element.parent:
                self._remove_from_parent_children(element.id, element.parent)
        except Exception:
            pass  # parent may have already been deleted

        # Raw on-disk text captured before unlinking — the "before" version
        # for the element/changed hashes below (Phase 6.1b); after_hash is
        # always None for a delete.
        try:
            before_text: str | None = path.read_text(encoding="utf-8")
        except OSError:
            before_text = None
        before_hash = self._blobs.put(before_text) if before_text is not None else None

        # Delete the file
        path.unlink(missing_ok=True)
        # Cache cleanup — locked so a concurrent _rebuild_index swap can't
        # clobber this in-flight delete (see _rebuild_index docstring).
        with self._rebuild_lock:
            self._index.pop(element_id, None)
            self._summary_cache.pop(element_id, None)
            self._search_cache.pop(element_id, None)
            if element:
                self._remove_title_cache(element.id, element.aspect, element.title)
                aspect_set = self._aspect_index.get(element.aspect)
                if aspect_set:
                    aspect_set.discard(element_id)

        # Remove empty parent directories
        self._cleanup_empty_dirs(path.parent)

        # Remove dangling references from other elements
        # (derived_from, relationships, children that point to the deleted element)
        if element:
            removed_count = self._cleanup_dangling_references(element_id)
            if removed_count > 0:
                logger.debug(
                    "delete_element_cleanup",
                    element_id=element_id,
                    dangling_refs_removed=removed_count,
                )

        # Fire-and-forget journal event
        _journal_append(
            str(self._project_path),
            "element/changed",
            {
                "element_id": element_id,
                "action": "deleted",
                "aspect": element.aspect if element else "",
                "element_type": element.element_type if element else "",
                "status": element.status.value if element else None,
                "before_hash": before_hash,
                "after_hash": None,
                "path": str(path.relative_to(self._aspects_path)),
            },
            elements=[element_id],
        )

        # Fire-and-forget event publish
        try:
            bus = _get_cached_event_bus(str(self._project_path))
            if bus:
                bus.publish(
                    "elements:changed",
                    {
                        "action": "delete",
                        "elementId": element_id,
                        "aspect": element.aspect if element else "",
                        "danglingRefsRemoved": removed_count if element else 0,
                    },
                )
        except Exception:
            pass

        logger.debug("delete_element", element_id=element_id)

    @implements("REQ-003")
    def count_aspect(self, aspect_name: str) -> int:
        """Get element count for a specific aspect in O(1)."""
        return len(self._aspect_index.get(aspect_name, set()))

    @implements("REQ-003")
    def list_aspect(
        self, aspect_name: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        """List all elements in an aspect (summary form)."""
        aspect_ids = self._aspect_index.get(aspect_name)
        if aspect_ids is None:
            return []
        result = [
            self._summary_cache[eid] for eid in aspect_ids if eid in self._summary_cache
        ]
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    @implements("REQ-003")
    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        """List all project elements (summary form)."""
        result = list(self._summary_cache.values())
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    def find_related(self, element_id: str) -> list[ElementSummary]:
        """Find all elements related to this one."""
        try:
            element = self.read_element(element_id)
        except KeyError:
            return []

        related_ids: set[str] = set()

        # Parent
        if element.parent:
            related_ids.add(element.parent)

        # Children
        related_ids.update(element.children)

        # Typed relationships
        for entries in element.relationships.values():
            for entry in entries:
                related_ids.add(entry.target)

        # derived_from / covered_by
        related_ids.update(element.derived_from)
        related_ids.update(element.covered_by)

        result: list[ElementSummary] = []
        for rid in related_ids:
            summary = self._summary_cache.get(rid)
            if summary is not None:
                result.append(summary)
            else:
                try:
                    result.append(element_to_summary(self.read_element(rid)))
                except KeyError:
                    pass  # broken link — skip

        return result

    @implements("REQ-003")
    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        """Full-text search across ID, title and content."""
        if not query:
            return []

        query_lower = query.lower()
        result: list[ElementSummary] = []

        for element_id, searchable_text in self._search_cache.items():
            if query_lower in searchable_text:
                summary = self._summary_cache.get(element_id)
                if summary is not None:
                    result.append(summary)

        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    def get_element_path(self, element_id: str) -> str | None:
        """Get the file path of an element."""
        path = self._index.get(element_id)
        return str(path) if path else None

    @implements("REQ-003")
    def count_all(self) -> int:
        """Get total element count without loading summaries (scalability)."""
        return len(self._summary_cache)

    @implements("REQ-003")
    def exists(self, element_id: str) -> bool:
        """Check if an element exists."""
        return element_id in self._index

    # ------------------------------------------------------------------
    # Internal methods
    # ------------------------------------------------------------------

    def _validate_references(self, element: Element, strict: bool = False) -> None:
        """Validate element references against existing target elements.

        When strict=True, raises ValueError on broken references.
         When strict=False, logs a warning instead.
        """
        refs_to_check: list[tuple[str, str]] = []

        if element.parent:
            refs_to_check.append(("parent", element.parent))

        for child_id in element.children:
            refs_to_check.append(("children", child_id))

        for rel_type, entries in element.relationships.items():
            for entry in entries:
                refs_to_check.append((f"relationships.{rel_type}", entry.target))

        for derived_id in element.derived_from:
            refs_to_check.append(("derived_from", derived_id))

        for covered_id in element.covered_by:
            refs_to_check.append(("covered_by", covered_id))

        for field, target_id in refs_to_check:
            if not self.exists(target_id):
                msg = f" '{element.id}':  '{field}' agent limit reached  '{target_id}'"
                if strict:
                    raise ValueError(msg)
                else:
                    logger.warning(
                        "dangling_reference",
                        **{
                            "element_id": element.id,
                            "field": field,
                            "target_id": target_id,
                        },
                    )

    def _resolve_path(self, element_id: str) -> Path:
        """Get the absolute path to the element's .md file.

        Raises:
            KeyError: element not found in
        """
        rel_path = self._index.get(element_id)
        if rel_path is None:
            # Possibly the index is stale — rebuild
            self._rebuild_index()
            rel_path = self._index.get(element_id)
            if rel_path is None:
                raise KeyError(
                    f"Element not found: {element_id}. "
                    f"Check the folder {self._aspects_path}"
                )
        return self._aspects_path / rel_path

    def _make_path(self, element: Element) -> Path:
        """Determine the absolute path for a new element based on aspect and parent.

        When the element has a parent in the index, derives the aspect directory
        from the parent's path — this prevents LLM agents from accidentally using
        a parent ID as the aspect directory (e.g. aspect="SCR-001" → aspect="scenarios").
        """
        if element.parent and element.parent in self._index:
            # Place inside parent's subfolder, deriving aspect from parent's location
            parent_rel = self._index[element.parent]
            # parent_rel is like "scenarios/SCR-001.md" → parent dir = "scenarios"
            aspect_dir = parent_rel.parent  # "scenarios"
            if parent_rel.stem == element.parent:
                base = self._aspects_path / aspect_dir / element.parent
            else:
                base = self._aspects_path / aspect_dir
        else:
            base = self._aspects_path / element.aspect

        return base / f"{element.id}.md"

    def _find_by_title(self, aspect: str, title: str) -> str | None:
        """Find element ID by title within an aspect. Case-insensitive.

        Uses the title cache for O(1) lookup.
        Returns the ID of the first matching element, or None if not found.
        Used for deduplication when two agents create elements with the same title.
        """
        if not title:
            return None
        title_lower = title.strip().lower()
        aspect_cache = self._title_cache.get(aspect)
        if aspect_cache is not None:
            return aspect_cache.get(title_lower)
        # Fallback: scan (should not happen if caches are maintained)
        for summary in self.list_aspect(aspect):
            if summary.title.strip().lower() == title_lower:
                return summary.id
        return None

    def _update_title_cache(self, element_id: str, aspect: str, title: str) -> None:
        """Update the title cache for a given element."""
        if not title:
            return
        title_lower = title.strip().lower()
        if aspect not in self._title_cache:
            self._title_cache[aspect] = {}
        self._title_cache[aspect][title_lower] = element_id

    def _remove_title_cache(self, element_id: str, aspect: str, title: str) -> None:
        """Remove an entry from the title cache."""
        if not title:
            return
        title_lower = title.strip().lower()
        aspect_cache = self._title_cache.get(aspect)
        if aspect_cache and aspect_cache.get(title_lower) == element_id:
            del aspect_cache[title_lower]

    def _fingerprint_aspects(self) -> tuple[int, int]:
        """Cheap fingerprint of the aspects tree: (md_file_count, max_mtime_ns).

        Uses ``os.scandir`` recursion (an explicit stack, not ``rglob``) so
        it stays fast — well under 20ms — for 1000+ files. Used by
        ``refresh_if_changed`` to decide whether a real rebuild is needed.
        """
        count = 0
        max_mtime_ns = 0
        if not self._aspects_path.is_dir():
            return (0, 0)

        stack = [str(self._aspects_path)]
        while stack:
            current = stack.pop()
            try:
                entries = os.scandir(current)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.name.endswith(".md"):
                            count += 1
                            mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                            if mtime_ns > max_mtime_ns:
                                max_mtime_ns = mtime_ns
                    except OSError:
                        continue
        return (count, max_mtime_ns)

    def refresh_if_changed(self) -> bool:
        """Rebuild the index only if the on-disk aspects tree actually changed.

        Compares a cheap fingerprint (file count + max mtime) against the
        one recorded by the last successful rebuild. Callers such as
        ``list_all_elements`` that want to "pick up disk changes from
        external tools" on every call should use this instead of an
        unconditional ``_rebuild_index()`` — it's idempotent and cheap when
        nothing changed.

        Returns:
            True if a rebuild was performed, False if the fingerprint was
            unchanged (index left as-is).
        """
        fingerprint = self._fingerprint_aspects()
        if fingerprint == self._last_fingerprint:
            logger.debug("index_refresh_skipped", count=len(self._index))
            return False
        self._rebuild_index()
        return True

    @implements("REQ-003")
    def _rebuild_index(self) -> None:
        """Rebuild the id -> relative path index and caches.

        Uses parallel fast-path YAML parsing (avoids frontmatter library overhead)
        and model_construct (skips Pydantic validation) for 1000+ files (REQ-003).

        Builds into local dicts/sets first and swaps them into the instance
        attributes atomically (one rebinding assignment per attribute) only
        at the very end, under ``_rebuild_lock``. A concurrent reader (which
        does not take the lock) therefore always sees either the complete
        old index or the complete new one — never a cleared/partial one.
        """
        with self._rebuild_lock:
            if not self._aspects_path.is_dir():
                self._index = {}
                self._summary_cache = {}
                self._search_cache = {}
                self._title_cache = {}
                self._aspect_index = {}
                self._last_fingerprint = (0, 0)
                return

            md_files = list(self._aspects_path.rglob("*.md"))
            # Pass (file, base_path) tuples so relative paths are computed correctly
            args = [(f, self._aspects_path) for f in md_files]
            parse_with_schema = functools.partial(
                _fast_parse_file_with_base, schema=self._schema
            )
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=_REBUILD_MAX_WORKERS
            ) as executor:
                results = list(executor.map(parse_with_schema, args))

            new_index: dict[str, Path] = {}
            new_summary_cache: dict[str, ElementSummary] = {}
            new_search_cache: dict[str, str] = {}
            new_title_cache: dict[str, dict[str, str]] = {}
            new_aspect_index: dict[str, set[str]] = {}

            for result in results:
                if result is None:
                    continue
                element_id, rel_path, aspect, title, summary, search_text = result
                new_index[element_id] = rel_path
                new_summary_cache[element_id] = summary
                new_search_cache[element_id] = search_text
                if title:
                    title_lower = title.strip().lower()
                    new_title_cache.setdefault(aspect, {})[title_lower] = element_id
                if aspect:
                    new_aspect_index.setdefault(aspect, set()).add(element_id)

            # Atomic swap: each attribute is rebound in a single assignment
            # (dict/set object replaced wholesale, not mutated in place), so
            # readers see either the pre-rebuild or post-rebuild snapshot.
            self._index = new_index
            self._summary_cache = new_summary_cache
            self._search_cache = new_search_cache
            self._title_cache = new_title_cache
            self._aspect_index = new_aspect_index
            self._last_fingerprint = self._fingerprint_aspects()

            logger.debug("index_rebuilt", count=len(self._index))

    def _check_parent_cycle(self, element_id: str, parent_id: str | None) -> str | None:
        """Check if setting element_id.parent = parent_id would create a cycle.

        Walks upward from parent_id through parents using the summary cache.
        Returns error message if cycle is detected, else None.
        """
        if not parent_id:
            return None
        if parent_id == element_id:
            return f"Cannot set parent to self: '{element_id}' → '{parent_id}'"

        visited = {element_id}
        current = parent_id
        while current:
            if current in visited:
                chain = " → ".join(visited | {current})
                return f"Parent cycle detected: {chain}"
            visited.add(current)
            summary = self._summary_cache.get(current)
            if summary is None:
                break
            current = summary.parent
        return None

    def _sync_parent_children(self, child_id: str, parent_id: str) -> None:
        """Add child_id to parent's children (if not already there)."""
        # Check summary cache first to avoid unnecessary file I/O
        parent_summary = self._summary_cache.get(parent_id)
        if parent_summary and child_id in parent_summary.children:
            return

        try:
            parent = self.read_element(parent_id)
        except KeyError:
            return  # parent not yet created — ok

        if child_id not in parent.children:
            parent.children.append(child_id)
            # Atomic write
            parent_path = self._resolve_path(parent_id)
            parent_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                suffix=".md", prefix="spec-", dir=str(parent_path.parent)
            )
            try:
                write_md_file(Path(tmp_path), parent, schema=self._schema)
            finally:
                os.close(fd)
            os.replace(tmp_path, parent_path)
            # Update cache (locked — see _rebuild_index docstring)
            with self._rebuild_lock:
                self._summary_cache[parent_id] = element_to_summary(parent)

    def _remove_from_parent_children(self, child_id: str, parent_id: str) -> None:
        """Remove child_id from parent's children."""
        # Check summary cache first to avoid unnecessary file I/O
        parent_summary = self._summary_cache.get(parent_id)
        if parent_summary and child_id not in parent_summary.children:
            return

        try:
            parent = self.read_element(parent_id)
        except KeyError:
            return

        if child_id in parent.children:
            parent.children.remove(child_id)
            parent_path = self._resolve_path(parent_id)
            parent_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                suffix=".md", prefix="spec-", dir=str(parent_path.parent)
            )
            try:
                write_md_file(Path(tmp_path), parent, schema=self._schema)
            finally:
                os.close(fd)
            os.replace(tmp_path, parent_path)
            # Update cache (locked — see _rebuild_index docstring)
            with self._rebuild_lock:
                self._summary_cache[parent_id] = element_to_summary(parent)

    def _cleanup_dangling_references(self, deleted_id: str) -> int:
        """Remove all references to *deleted_id* from other elements.

        Scans the summary cache (already loaded) for:
        - derived_from entries pointing to deleted_id
        - relationship targets pointing to deleted_id
        - children lists containing deleted_id

        Returns the number of elements that were updated.
        """
        updated_count = 0

        # Scan all cached elements for references to the deleted element
        for eid, summary in list(self._summary_cache.items()):
            needs_update = False
            element = None  # lazy load

            # Check derived_from
            if summary.derived_from and deleted_id in summary.derived_from:
                if element is None:
                    try:
                        element = self.read_element(eid)
                    except KeyError:
                        continue
                element.derived_from = [
                    d for d in element.derived_from if d != deleted_id
                ]
                needs_update = True

            # Check relationships (all types)
            if summary.relationships:
                for rel_type, entries in list(summary.relationships.items()):
                    new_entries = [
                        e for e in entries if e.target != deleted_id
                    ]
                    if len(new_entries) != len(entries):
                        if element is None:
                            try:
                                element = self.read_element(eid)
                            except KeyError:
                                continue
                        element.relationships[rel_type] = new_entries
                        needs_update = True

            # Check children (parent → child)
            if summary.children and deleted_id in summary.children:
                if element is None:
                    try:
                        element = self.read_element(eid)
                    except KeyError:
                        continue
                element.children = [
                    c for c in element.children if c != deleted_id
                ]
                needs_update = True

            if needs_update and element is not None:
                parent_path = self._resolve_path(eid)
                parent_path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(
                    suffix=".md", prefix="spec-", dir=str(parent_path.parent)
                )
                try:
                    write_md_file(Path(tmp_path), element, schema=self._schema)
                finally:
                    os.close(fd)
                os.replace(tmp_path, parent_path)
                # Update caches (locked — see _rebuild_index docstring)
                with self._rebuild_lock:
                    self._summary_cache[eid] = element_to_summary(element)
                    self._search_cache[eid] = " ".join(
                        [
                            element.id or "",
                            element.title or "",
                            element.content or "",
                        ]
                    ).lower()
                updated_count += 1

        return updated_count

    @staticmethod
    def _cleanup_empty_dirs(directory: Path) -> None:
        """Remove empty parent directories (up to aspects/)."""
        for _ in range(10):  # guard against infinite loop
            if not directory.is_dir():
                break
            try:
                if any(directory.iterdir()):
                    break
                directory.rmdir()
                directory = directory.parent
            except OSError:
                break
