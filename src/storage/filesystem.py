"""Filesystem storage implementation (.md + YAML frontmatter)."""

import atexit
import concurrent.futures
import contextlib
import fcntl
import functools
import hashlib
import inspect
import itertools
import os
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import yaml

from src.agents.events import get_event_bus
from src.config import get_logger
from src.storage.adapter import StorageAdapter
from src.storage.atomic_write import atomic_write
from src.storage.code_locations import check_write as check_code_locations
from src.storage.content_store import ContentStore
from src.storage.create_file import create_element_file_from_tmp
from src.storage.models import (
    ContentShrinkRefusedError,
    DependencyCycleRefusedError,
    DeprecateWithLiveChildrenError,
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementPathConflictError,
    ElementStatus,
    ElementSummary,
    NonElementIdError,
    PointsOnConfirmedSourceRefusedError,
    RelationshipEntry,
    SelfViolatesRefusedError,
    StatusChangeActorMissingError,
    WriteResult,
    coerce_iso_timestamp,
    content_fingerprint,
    element_to_summary,
    is_non_element_id,
    merge_provenance,
)
from src.storage.parser import (
    ParseSchema,
    classify_frontmatter_keys,
    find_attribute_collisions,
    parse_md_file,
    write_md_file,
)

# operator hotfix 20.10 (import cycle, Codex task 22): load_methodology is imported lazily at its use site (src.config.methodology imports src.journal, which imports this module).
from src.tracing import (
    _parent_span_id,
    _span_id,
    emit_op_event,
    implements,
    implements_module,
)

implements_module(
    "COM-631",
    "COM-1538",
    "COM-1848",
    "REQ-223",
    note='with native_core "model" the bridge replaces the index build,; the cache is bounded; a dropped index closes its database,; xdist starts separate interpreters, so each worker',
)


if TYPE_CHECKING:
    from src.agents.events import EventBus

logger = get_logger(__name__)

# Maximum worker threads for parallel index rebuild
_REBUILD_MAX_WORKERS = 8

# Operator hotfix 2026-09-28 (SRC-BUG-145/146): the C loader parses the 1089
# frontmatters in 0.17 s instead of 1.9 s (identical output) — the index
# rebuild that every element write triggers was the bulk of list_all_elements
# / delivery_status latency under load.


# fingerprint, refresh and read_element of FilesystemStorage (installed by
# spec_editor_core_bridge.install_core, see src.tracing.resolve_native_core).
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

# Class-level cache: project_path -> EventBus
# Avoids recreating Redis connections and reparsing YAML on every write.
_event_bus_cache: dict[str, "EventBus"] = {}


_BUILD_SEQ = itertools.count(1)


@implements("COM-1136")
class _SlimSearchDict(dict):
    """Empty dict facade that never retains eager full-content search strings."""

    def __setitem__(self, key: Any, value: Any) -> None:
        return None

    def setdefault(self, key: Any, default: Any = None) -> Any:  # type: ignore[override]
        return default

    def update(self, *args: Any, **kwargs: Any) -> None:
        return None


@implements("COM-1136")
class _TreeParseView(dict):
    """Zero-payload view over live FilesystemStorage instances of one aspects tree.

    Synthesizes parse hits from live storage instances whose file stamp and
    schema token match without retaining duplicate summary or search payloads.
    """

    def __init__(self, cache_key: str) -> None:
        super().__init__()
        self._cache_key = cache_key
        self._by_path: dict[int, tuple[int, dict[Path, str]]] = {}

    def _live_storages(self) -> list["FilesystemStorage"]:
        bucket = _storages_by_aspects_key.get(self._cache_key)
        if not bucket:
            return []
        found = [s for s in tuple(bucket) if getattr(s, "_native_model", None) is None]
        if not found:
            return []
        found.sort(
            key=lambda s: (
                getattr(s, "_schema_tok", None) == _schema_token(s._schema),
                getattr(s, "_build_seq", 0),
            ),
            reverse=True,
        )
        return found

    def __bool__(self) -> bool:
        return bool(self._live_storages())

    def _id_for_rel_path(
        self, storage: "FilesystemStorage", rel_path: Path
    ) -> str | None:
        key = id(storage)
        version = storage._summary_version
        cached = self._by_path.get(key)
        if cached is None or cached[0] != version:
            mapping = {p: eid for eid, p in storage._index.items()}
            self._by_path[key] = (version, mapping)
        else:
            mapping = cached[1]
        return mapping.get(rel_path)

    def get_from(
        self,
        key: Any,
        live: list["FilesystemStorage"],
        cache_root: Path | None = None,
        default: Any = None,
    ) -> Any:
        if not live:
            return default
        path = Path(key)
        if cache_root is None:
            cache_root = Path(self._cache_key)
        for s in live:
            try:
                rel_path = path.relative_to(s._aspects_path)
            except ValueError:
                try:
                    rel_path = path.resolve().relative_to(cache_root)
                except ValueError:
                    continue
            spath = str(s._aspects_path / rel_path)
            if spath in getattr(s, "_unparsed_paths", ()):
                continue
            stamp = s._stamps.get(spath)
            if stamp is None:
                continue
            eid = self._id_for_rel_path(s, rel_path)
            if eid is None or eid in s._duplicate_paths:
                continue
            summary = s._summary_cache.get(eid)
            if summary is None:
                continue
            tok = getattr(s, "_schema_tok", None)
            if tok is None:
                tok = _schema_token(s._schema)
            return (
                stamp[0],
                stamp[1],
                tok,
                (eid, rel_path, summary.aspect, summary.title, summary, ""),
            )
        return default

    def get(self, key: Any, default: Any = None) -> Any:  # type: ignore[override]
        return self.get_from(key, self._live_storages(), default=default)

    def __getitem__(self, key: Any) -> Any:
        val = self.get(key)
        if val is None:
            raise KeyError(key)
        return val

    def __setitem__(self, key: Any, value: Any) -> None:
        return None

    def pop(self, key: Any, *args: Any) -> Any:
        return args[0] if args else None


@implements("COM-1136")
class _LiveParseCache(dict):
    """Slim process-wide parse-cache registry retaining zero duplicate payloads."""

    def get(self, key: Any, default: Any = None) -> Any:  # type: ignore[override]
        stored = super().get(key)
        if stored is None:
            return default
        view = _TreeParseView(str(key))
        if not view:
            super().pop(key, None)
            return default
        return view

    def setdefault(self, key: Any, default: Any = None) -> Any:  # type: ignore[override]
        cache_key = str(key)
        if cache_key not in self:
            super().__setitem__(cache_key, _TreeParseView(cache_key))
        return _TreeParseView(cache_key)

    def __setitem__(self, key: Any, value: Any) -> None:
        cache_key = str(key)
        super().__setitem__(cache_key, _TreeParseView(cache_key))

    def update(self, *args: Any, **kwargs: Any) -> None:
        for k, v in dict(*args, **kwargs).items():
            self[k] = v


def _close_watcher_ref(watcher: Any) -> None:
    try:
        watcher.close()
    except Exception:
        pass


def _evict_parse_cache_if_unused(cache_key: str) -> None:
    try:
        bucket = _storages_by_aspects_key.get(cache_key)
        if bucket is None or not any(
            getattr(s, "_native_model", None) is None for s in tuple(bucket)
        ):
            _PARSE_CACHE.pop(cache_key, None)
            if not bucket:
                _storages_by_aspects_key.pop(cache_key, None)
        for k in list(_PARSE_CACHE.keys()):
            b = _storages_by_aspects_key.get(k)
            if b is None or not any(
                getattr(s, "_native_model", None) is None for s in tuple(b)
            ):
                _PARSE_CACHE.pop(k, None)
                if not b:
                    _storages_by_aspects_key.pop(k, None)
    except Exception:
        pass


def get_bound_native_model(storage: Any) -> Any:
    """Return the native model bound to ``storage`` for its current schema, if any."""
    native = getattr(storage, "_native_model", None)
    if native is not None and getattr(storage, "_native_schema", None) is getattr(
        storage, "_schema", None
    ):
        return native
    return None


@implements("COM-1999.select_single_element_store", "COM-1136")
def bind_native_model_store(
    storage: Any, native: Any, views: Mapping[str, Any]
) -> None:
    """Bind ``native`` and its ``StoreView`` mappings onto ``storage`` and drop Python parse caches."""
    storage._native_model = native
    storage._native_schema = storage._schema
    for attr, view in views.items():
        setattr(storage, attr, view)
    _PARSE_CACHE.pop(str(storage._aspects_path.resolve()), None)
    storage.__dict__.pop("_sweep_read_cache", None)
    storage.__dict__.pop("read_element", None)


def list_watchable_storage_roots(storage: Any) -> list[str]:
    """Return resolved directory roots to watch for external model edits on ``storage``."""
    root = storage._aspects_path
    if not root.is_dir():
        return []
    return [str(root.resolve())]


def resolve_active_element_file(storage: Any, element_id: str) -> Path:
    """Resolve ``element_id`` to its active element file path through ``storage``."""
    if is_non_element_id(element_id):
        raise NonElementIdError(element_id)
    return storage._resolve_path(element_id)


@implements("COM-1136")
def _read_element_content(md_file: Path) -> str:
    """Read only the Markdown body content of an element file on demand."""
    try:
        text = md_file.read_text(encoding="utf-8")
    except OSError:
        return ""
    if text.startswith("---"):
        parts = text.split("---", 2)
        return (parts[2] or "").strip() if len(parts) >= 3 else ""
    if text.startswith("+++"):
        parts = text.split("+++", 2)
        return (parts[2] or "").strip() if len(parts) >= 3 else ""
    return text.strip()


#: aspects dir -> slim zero-payload _TreeParseView (COM-1136, COM-631).
_PARSE_CACHE: dict[str, Any] = _LiveParseCache()


@functools.lru_cache(maxsize=1)
@implements("COM-2370")
def _kernel_attribute_schema() -> "ParseSchema | None":
    """Parse schema of a project with no methodology.yaml: the attributes the
    kernel (``data/methodologies/_kernel.yaml``) declares for its element
    types, so e.g. a kpi's string ``formula``/``window``/``owner_role`` read
    back as attributes, not relationship shorthand. No relationship types or
    common attributes — undeclared keys keep the schema-less classification.

    """
    from src.config.methodology import load_kernel

    kernel = load_kernel()
    if kernel is None:
        return None
    full = ParseSchema.from_methodology(kernel)
    return ParseSchema(
        relationship_types=frozenset(),
        attributes_by_type=full.attributes_by_type,
    )


def _schema_token(schema: "ParseSchema | None") -> str:
    """A value that changes when the parse schema's content changes: two
    instances built from the same methodology.yaml share parse results."""
    if schema is None:
        return "none"
    try:
        return repr(sorted(vars(schema).items(), key=lambda kv: kv[0]))
    except TypeError:
        return f"id:{id(schema)}"


@implements("COM-1520")
def derive_relationship_record_id(
    source: str, rel_type: str, target: str, role: str | None, n: int
) -> str:
    """The id of a relationship record -- derived, never stored.

    ``n`` is the ordinal among records with the same source, type, target and
    role, in file order, so inserting or removing a record shifts only later
    records of that same group. The single place record ids are made.


    """
    key = "\x1f".join((source, rel_type, target, role or "", str(n)))
    return "rel-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


@implements("COM-1520")
def relationship_record_ids(
    element: "Element | ElementSummary",
) -> dict[str, list[str]]:
    """``{rel_type: [record id, ...]}`` aligned with ``element.relationships``."""
    result: dict[str, list[str]] = {}
    for rel_type, entries in element.relationships.items():
        seen: dict[tuple[str, str | None], int] = {}
        ids = []
        for entry in entries:
            group = (entry.target, entry.role)
            n = seen.get(group, 0)
            seen[group] = n + 1
            ids.append(
                derive_relationship_record_id(
                    element.id, rel_type, entry.target, entry.role, n
                )
            )
        result[rel_type] = ids
    return result


@implements("FIE-027", "COM-508")
def _fast_parse_file(
    md_file: Path,
    schema: "ParseSchema | None" = None,
) -> tuple[str, Path, str, str, ElementSummary, str] | None:
    """Fast file parsing for index rebuild.

    Uses direct YAML parsing instead of the heavier frontmatter library,
    and constructs ElementSummary directly without Pydantic validation.
    Returns (element_id, rel_path, aspect, title, summary, search_text) or None.

    Carries each relationship entry's ``linked_at``/``source_version``/
    ``target_version``/``confirmed_by``/``confirmed_at`` through to the
    summary, and computes ``content_hash`` the same way
    ``element_to_summary()`` does — both are required so that a summary
    built by a freshly rebuilt index (a new process, before any
    ``write_element()`` call has warmed the cache) still supports suspect-
    link detection (FIE-027) instead of reading every relationship as
    snapshot-less.


    Frontmatter keys are classified by ``classify_frontmatter_keys`` — the
    same rules ``frontmatter_to_element`` uses — so both paths yield the same
    attributes and relationships for one file.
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
                fm = yaml.load(parts[1], Loader=_YAML_LOADER) or {}
            except Exception:
                pass
            content = (parts[2] or "").strip()
    elif text.startswith("+++"):
        parts = text.split("+++", 2)
        if len(parts) >= 3:
            try:
                fm = yaml.load(parts[1], Loader=_YAML_LOADER) or {}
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

    # Key classification (attribute / relationship / shorthand relationship)
    # comes from the parser — no key list of its own here (COM-508).
    attributes, relationships_raw = classify_frontmatter_keys(fm, schema)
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
                                linked_at=coerce_iso_timestamp(entry.get("linked_at")),
                                source_version=entry.get("source_version"),
                                target_version=entry.get("target_version"),
                                confirmed_by=entry.get("confirmed_by"),
                                confirmed_at=coerce_iso_timestamp(
                                    entry.get("confirmed_at")
                                ),
                                state=entry.get("state"),
                                resolved_at=coerce_iso_timestamp(
                                    entry.get("resolved_at")
                                ),
                                resolved_by=entry.get("resolved_by"),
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
        derived_from=fm.get("derived_from") or [],
        covered_by=fm.get("covered_by") or [],
        tags=tags if isinstance(tags, list) else [],
        attributes=attributes,
        # FIE-027: the join key suspect-link detection compares against
        # (src.storage.relationships.build_version_map) — must be computed
        # here too, not just by element_to_summary(), so a freshly rebuilt
        # index (new process, no write_element() cache warm-up yet) still
        # has it.
        content_hash=content_fingerprint(
            SimpleNamespace(
                title=title, status=status, attributes=attributes, content=content
            )
        ),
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


#: The kind of the incident a storage backend that cannot open raises (COM-2243).
BACKEND_UNAVAILABLE_INCIDENT_KIND = "incident/storage-backend-unavailable"
# (backend, project path) of each backend whose incident is open: it failed to
# open and has not opened since.
_unavailable_backends: set[tuple[str, str]] = set()
_unavailable_backends_lock = threading.Lock()


@implements("COM-2243.report_backend_unavailable")
def report_backend_unavailable(
    backend: str, exc: BaseException, project_path: str | Path
) -> bool:
    """Raise one incident naming ``backend`` and the error it failed to open with.

    Later failures add none while the backend stays unavailable; it is raised
    again only after :func:`report_backend_opened`. Returns whether it was
    raised. Never raises.


    """
    key = (backend, str(project_path))
    with _unavailable_backends_lock:
        if key in _unavailable_backends:
            return False
        _unavailable_backends.add(key)
    error = f"{type(exc).__name__}: {exc}"
    try:
        emit_op_event(
            BACKEND_UNAVAILABLE_INCIDENT_KIND,
            "error",
            f"storage backend {backend} cannot open: {error}",
            {"backend": backend, "error": error},
            element_id="COM-2243",
            operation="report_backend_unavailable",
            project_path=str(project_path),
            delivery=True,
            outcome="error",
        )
    except Exception:  # reporting never fails the call that hit the backend
        logger.warning(
            "backend_unavailable_incident_failed", backend=backend, exc_info=True
        )
    return True


def report_backend_opened(backend: str, project_path: str | Path) -> None:
    """``backend`` opened: a later failure to open raises a new incident (COM-2243)."""
    with _unavailable_backends_lock:
        _unavailable_backends.discard((backend, str(project_path)))


@implements("COM-2447")
def is_buffer_pool_exhausted(exc: BaseException) -> bool:
    """Whether `exc` is the graph backend's buffer pool exhaustion failure."""
    text = str(exc).lower()
    return (
        "buffer pool" in text
        and any(
            word in text
            for word in ("full", "exhaust", "out of memory", "unable to allocate")
        )
    ) or ("buffer manager" in text and "unable to allocate memory" in text)


# One warm FilesystemStorage per project path for the whole process: runs
# share its index instead of each rebuilding it. Writes keep it current
# (write_element / delete_element update the caches in place); changes by other processes
# are picked up by the cheap fingerprint check in refresh_if_changed().

# owns this cache and threading lock; no shared file lock or manager is used.
_storage_instances: weakref.WeakSet = weakref.WeakSet()
_storages_by_aspects_key: dict[str, weakref.WeakSet["FilesystemStorage"]] = {}
_shared_storage_cache: dict[str, "FilesystemStorage"] = {}
_shared_storage_lock = threading.Lock()


@implements("COM-2038", "COM-2038.run_continuous_validation", silent=True)
def _shared_storage_after_fork_child() -> None:
    """

    Reset child locks without acquiring the registry lock before fork: the
    thread-pool fork hook already holds its shutdown lock, while a parent
    storage rebuild may hold the registry lock and be submitting pool work.
    """
    global _shared_storage_lock
    _shared_storage_lock = threading.Lock()
    for storage in _shared_storage_cache.values():  # a parent thread may hold these
        if hasattr(storage, "_rebuild_lock"):
            storage._rebuild_lock = threading.RLock()
            storage._children_sync_lock = threading.RLock()
            storage._background_refresh = threading.Lock()


os.register_at_fork(after_in_child=_shared_storage_after_fork_child)


@implements(
    "COM-565",
    "COM-1357",
    "COM-3017",
    "COM-3017.shared_storage",
    "COM-3020",
    "COM-3020.shared_storage",
)
def shared_storage(
    project_path: Path | str, *, refresh: bool = True
) -> "FilesystemStorage":
    """Return the process-wide warm storage for ``project_path`` (no per-run
    full index rebuild; only a fingerprint check once it exists).

    This is the per-(process, project) registry: every caller gets the one
    storage of the project, keyed by its resolved path.

    ``refresh=False`` returns the held storage as it is, without the
    change-detection step (event emission, COM-1842).

    For the owning server process (``is_storage_owner``), returns immediately
    from the held index without a synchronous walk; when ``refresh=True``,
    foreign changes are checked only via ``refresh_in_background`` at most
    once per fingerprint reuse interval.
    """
    key = str(Path(project_path).resolve())
    with _shared_storage_lock:
        storage = _shared_storage_cache.get(key)
        if storage is None:
            building = _shared_storage_building.__dict__.setdefault("keys", set())
            building.add(key)
            try:
                # SRC-BUG-1792: a process that does not own the model reaches the
                # owning server's storage; only the owner (or a process with no
                # server running) holds a FilesystemStorage.
                storage = _remote_storage_for(
                    Path(project_path), key
                ) or FilesystemStorage(Path(project_path))
            finally:
                building.discard(key)
            _shared_storage_cache[key] = storage
            return storage
    if refresh:
        if key in _STORAGE_OWNER:
            storage.refresh_in_background()
        else:
            storage.refresh_if_changed()
    return storage


@implements("COM-3018")
def cached_shared_storage(project_path: Path | str) -> StorageAdapter | None:
    """Return the already-cached shared storage for ``project_path``, or None.

    Does not construct a storage, read files, or emit events.
    """
    return _shared_storage_cache.get(str(Path(project_path).resolve()))


#: Resolved project paths whose model storage this process owns (the control server).
_STORAGE_OWNER: set[str] = set()


@implements("COM-3017", "COM-3017.mark_storage_owner")
def mark_storage_owner(project_path: Path | str) -> None:
    """Declare this process the only writer of the project's model (SRC-BUG-1792).

    Called by the blue control server before it opens any store; it also
    creates the token other processes present with their storage calls.
    """
    from src.storage.remote import ensure_token

    key = str(Path(project_path).resolve())
    with _shared_storage_lock:
        _STORAGE_OWNER.add(key)
        cached = _shared_storage_cache.get(key)
        if cached is not None and not isinstance(cached, FilesystemStorage):
            _shared_storage_cache.pop(key, None)
    ensure_token(project_path)


def is_storage_owner(project_path: Path | str) -> bool:
    return str(Path(project_path).resolve()) in _STORAGE_OWNER


def _remote_storage_for(project_path: Path, key: str) -> Any:
    """A RemoteStorage for a non-owner process when the switch is on and a server runs."""
    if key in _STORAGE_OWNER:
        return None
    from src.config.layered_settings import storage_client_settings

    bound = storage_client_settings(project_path)
    if not bound.get("storage_remote_clients"):
        return None
    from src.storage.remote import connect_remote

    return connect_remote(project_path, retry_s=bound["storage_remote_retry_s"])


#: Per-thread keys whose shared storage this thread is constructing right now.
_shared_storage_building = threading.local()
#: Per-thread flag set while running inside ``refresh_in_background``.
_in_background_refresh = threading.local()


@implements("COM-410")
def relocate_summary(
    storage: "FilesystemStorage", aspect: str | None = None, dry_run: bool = False
) -> dict[str, Any]:
    """Run ``relocate_misplaced`` and describe the result (``validate --fix``).

    ``moved`` lists ``{id, from, to}``; ``skipped`` the conflicts left alone;
    ``undo`` the ``(to, from)`` renames, children first, that revert the run.


    """
    skipped: list[tuple[str, str]] = []
    moves = storage.relocate_misplaced(aspect=aspect, dry_run=dry_run, skipped=skipped)
    return {
        "status": "ok",
        "dry_run": dry_run,
        "moved": [{"id": i, "from": a, "to": b} for i, a, b in moves],
        "skipped": [{"id": i, "reason": r} for i, r in skipped],
        "undo": [{"from": b, "to": a} for _, a, b in reversed(moves)],
    }


@implements(
    "COM-1540", "COM-1106", note="e2e global setup builds the fixture project from the"
)
def shared_storage_if_ready(
    project_path: Path | str, *, refresh: bool = True
) -> "FilesystemStorage | None":
    """``shared_storage(project_path)``, or None while this very thread is
    constructing a shared storage -- of this project or any other: the lock is
    one for all projects, so a trace span opened during a methodology load
    (whose trace lookup resolves the working directory's project) would
    otherwise wait on the non-reentrant lock forever.



    repo root; the nested lookup of the repo's own project deadlocked it.
    """
    if getattr(_shared_storage_building, "keys", ()):
        return None
    return shared_storage(project_path, refresh=refresh)


@implements("COM-037")
def _default_needs_vision(element: Element) -> Element:
    """Give every acceptance criterion an explicit ``needs_vision`` (default False)."""
    acceptance = (element.attributes or {}).get("acceptance")
    if isinstance(acceptance, list):
        for criterion in acceptance:
            if isinstance(criterion, dict):
                criterion.setdefault("needs_vision", False)
    return element


@implements("COM-447")
def _caller_entry_path() -> str:
    """Best-effort ``module:function`` of the first frame outside this module.

    Used to name the entry point (agent tool, ingestion, interactive API, ...)
    that reached ``write_element`` when a create is rejected — the same
    rejection is journaled identically regardless of which caller triggered
    it.
    """
    try:
        for frame_info in inspect.stack()[1:]:
            module = frame_info.frame.f_globals.get("__name__", "")
            if module != __name__:
                return f"{module}:{frame_info.function}"
        return "unknown"
    except Exception:
        return "unknown"


# op/index_rebuilt is journalled at most once per this many seconds (COM-1715).
_INDEX_REBUILT_JOURNAL_INTERVAL_S = 60.0

_REBUILD_STATS: dict[str, float] = {"count": 0, "time_s": 0.0}
_REBUILD_STATS_LOCK = threading.Lock()
_REBUILD_DEPTH = threading.local()


@implements("COM-1715", note="engine/sweep-profile carries the rebuild count and time.")
def drain_index_rebuild_stats() -> dict[str, float]:
    """Index rebuilds since the last drain: ``{"count", "time_s"}``; resets the tally."""
    with _REBUILD_STATS_LOCK:
        stats = {
            "count": int(_REBUILD_STATS["count"]),
            "time_s": round(_REBUILD_STATS["time_s"], 3),
        }
        _REBUILD_STATS.update(count=0, time_s=0.0)
    return stats


def _counted_rebuild(fn):
    """Tally one rebuild and its time; a rebuild nested in another counts once."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if getattr(_REBUILD_DEPTH, "n", 0):
            return fn(self, *args, **kwargs)
        _REBUILD_DEPTH.n = 1
        start = time.monotonic()
        try:
            return fn(self, *args, **kwargs)
        finally:
            _REBUILD_DEPTH.n = 0
            with _REBUILD_STATS_LOCK:
                _REBUILD_STATS["count"] += 1
                _REBUILD_STATS["time_s"] += time.monotonic() - start

    return wrapper


@implements("COM-511", "COM-1595", "COM-897", "COM-1513")
def _emit_event(kind: str, payload: dict | None = None, **fields):
    """Write an element storage event through emit_op_event.

    Skip unbound writes; revision writes without a span name their subject.

    The append reaches the live journal through ``store.append_event`` and so
    through ``guard_journal_owner``: only the owner writes it, with its
    arguments unchanged (COM-1595).



    """
    from src import tracing

    if tracing._process_project is None:
        # No bound project (tests, CLI): the decorated write opened no span and
        # there is no journal to record into, so the write goes on unrecorded.
        return None
    if (
        tracing._current_element.get() is None
        and "element_id" not in fields
        and payload
        and payload.get("element_id")
    ):
        fields["element_id"] = payload["element_id"]
        fields["element_in_model"] = True
    journal_kind = (
        kind if "/" in kind else f"op/{kind}"
    )  # journal kinds are <namespace>/<name>
    return emit_op_event(
        journal_kind,
        "info",
        kind,
        payload,
        delivery=True,
        **fields,
        operation=kind,
    )


@implements("COM-1602")
def write_element_with_reason(
    storage: Any,
    element: Element,
    reason: str,
    caused_by: str | None = None,
    **kwargs: Any,
) -> Any:
    """``storage.write_element`` labelled with a side-effect ``reason`` and
    ``caused_by`` when the storage is a ``FilesystemStorage``; other adapters
    get the plain write.


    """
    if isinstance(storage, FilesystemStorage):
        return storage.write_element(
            element, reason=reason, caused_by=caused_by, **kwargs
        )
    return storage.write_element(element, **kwargs)


@implements("COM-1294")
def _actor_run(actor: str | None, run_id: str | None) -> tuple[str | None, str | None]:
    """The write's actor and run: explicit, else the ambient journal run context."""
    if actor and run_id:
        return actor, run_id
    try:
        from src.journal.context import get_run_context

        ctx = get_run_context()
    except Exception:
        return actor, run_id
    return actor or ctx.get("agent"), run_id or ctx.get("run_id")


# element/path_conflict folded per (project, run, element) — COM-1295.
_PATH_CONFLICT_FOLD_S = 60.0
_path_conflicts_lock = threading.Lock()
_path_conflicts_pending: dict[tuple[str, str | None, str], dict[str, Any]] = {}
_path_conflicts_reported: set[tuple[str, str | None, str]] = set()
_path_conflicts_timer: threading.Timer | None = None


@implements("COM-1295")
def _note_path_conflict(
    project_path: str, run_id: str | None, payload: dict[str, Any]
) -> None:
    """Fold element/path_conflict of one element within one run into one record.

    The first conflict of an element in a run opens a pending record; repeats
    in that run raise its ``count``. Pending records are journaled together
    ``_PATH_CONFLICT_FOLD_S`` after the first one, on ``flush_path_conflicts()``
    or at exit; a repeat after its run's record was journaled is not reported
    again.


    """
    global _path_conflicts_timer
    key = (project_path, run_id, payload["element_id"])
    with _path_conflicts_lock:
        if key in _path_conflicts_reported:
            return
        pending = _path_conflicts_pending.get(key)
        if pending is not None:
            pending["count"] += 1
            return
        _path_conflicts_pending[key] = {**payload, "run_id": run_id, "count": 1}
        if _path_conflicts_timer is None:
            _path_conflicts_timer = threading.Timer(
                _PATH_CONFLICT_FOLD_S, flush_path_conflicts
            )
            _path_conflicts_timer.daemon = True
            _path_conflicts_timer.start()


@implements("COM-1295")
def flush_path_conflicts() -> int:
    """Journal every pending folded element/path_conflict now; returns how many."""
    global _path_conflicts_timer
    with _path_conflicts_lock:
        due = list(_path_conflicts_pending.items())
        _path_conflicts_pending.clear()
        _path_conflicts_reported.update(key for key, _ in due)
        timer, _path_conflicts_timer = _path_conflicts_timer, None
    if timer is not None and timer is not threading.current_thread():
        timer.cancel()
    for (project_path, run_id, element_id), payload in due:
        _emit_event(
            "element/path_conflict",
            payload,
            elements=[element_id],
            project_path=project_path,
            run_id=run_id,
        )
    return len(due)


def _flush_path_conflicts_at_exit() -> None:
    from src import tracing

    if tracing._process_project is None:
        # Nothing to journal into (COM-1371 refuses unbound emits): drop, don't raise at exit.
        _path_conflicts_pending.clear()
        return
    try:
        flush_path_conflicts()
    except Exception:
        # Best effort at exit: a thread pool can no longer start (REQ-223).
        _path_conflicts_pending.clear()


atexit.register(_flush_path_conflicts_at_exit)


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
        # Monotonic counter bumped on every in-process summary cache mutation.
        self._summary_version: int = 0
        # Paths mutated in-memory via _cache_element since the last file parse.
        self._unparsed_paths: set[str] = set()
        self._build_seq: int = 0
        self._schema_tok: str = "none"
        # Slim search cache facade (retains no eager full-content strings, COM-1136).
        self._search_cache = {}
        # Cache: aspect -> {lowercase_title: element_id} for O(1) dedup lookup
        self._title_cache: dict[str, dict[str, str]] = {}
        # Cache: aspect -> set of element_ids for O(1) aspect queries
        self._aspect_index: dict[str, set[str]] = {}
        # (summary dict it was built from, {(aspect, type): ids}, {id: key}):
        # kept in step by _cache_element/_uncache_element (COM-2127).
        self._type_index: tuple[Any, dict[Any, set[str]], dict[str, Any]] | None = None
        # Cache: element id -> every relative path it was found at, for ids
        # with 2+ files on disk (see COM-410 / _rebuild_index) — populated
        # only for genuine duplicates, empty in the normal one-file-per-id case.
        self._duplicate_paths: dict[str, list[Path]] = {}
        # Guards the whole of _rebuild_index (so two concurrent rebuilds
        # can't interleave) and the in-place cache mutations performed by
        # writers (write_element / delete_element / parent-sync helpers) —
        # see _rebuild_index for why this makes concurrent readers safe
        # without themselves taking the lock.
        self._rebuild_lock = threading.RLock()
        # Serialises the parent read-modify-write of children-sync (COM-515):
        # concurrent child writes must not drop each other's entry.
        self._children_sync_lock = threading.RLock()
        self._batch = threading.local()
        # ids allocated by _allocate_id but not yet visible in _index (write
        # still in flight) — kept so two concurrent auto-id creations under
        # the same lock never compute the same "max + 1" — see
        # _allocate_id / COM-446.
        self._reserved_ids: set[str] = set()
        # (file_count, max_mtime_ns) fingerprint of the aspects tree as of
        # the last successful _rebuild_index — see refresh_if_changed().
        self._last_fingerprint: tuple[int, int] = (-1, -1)
        # (start monotonic_ns, fingerprint, stamps) of the last aspects walk,
        # shared by threads that waited behind it — see _coalesced_fingerprint.
        self._walk_cv = threading.Condition()
        self._walking = False
        self._walk_holder: str | None = None
        self._walks_done = (
            0  # walks finished; a caller that waited behind one shares it
        )
        self._last_walk: (
            tuple[int, tuple[int, int], dict[str, tuple[int, int]]] | None
        ) = None
        # Held while the one background refresh runs (refresh_in_background).
        self._background_refresh = threading.Lock()
        # Token this instance left in the lock file on its last release, and
        # whether the current holder found it still there (no other instance
        # or process held the lock since) — see _interprocess_lock (COM-1296).
        self._lock_token: str | None = None
        self._lock_unchanged = False
        # md file -> (mtime_ns, size) as of the last parse that this index
        # holds — refresh_if_changed applies only files that differ (COM-1136).
        self._stamps: dict[str, tuple[int, int]] = {}
        self._aspects_watcher: Any = None
        self._watcher_stamps: dict[str, tuple[int, int]] | None = None
        self._watcher_aspects_resolved: str = ""
        self._files_parsed = 0
        # Monotonic time of the last journalled index_rebuilt; the event is
        # written at most once per _INDEX_REBUILT_JOURNAL_INTERVAL_S (COM-1715).
        self._last_index_rebuilt_emit: float | None = None
        # Methodology-derived schema used to classify frontmatter keys as
        # core fields / declared attributes / relationships (the kernel's
        # attributes when the project has no methodology.yaml — e.g. bare
        # tmp_path in tests).
        self._schema: ParseSchema | None = None
        self.reload_schema()
        # Content-addressed store for element/changed before/after version
        # text (Phase 6.1a) — honors the same SPEC_EDITOR_JOURNAL=0 kill
        # switch as the journal itself.
        self._blobs = ContentStore(self._project_path, subdir="blobs")
        # reason/caused_by of the running write_element call (COM-1602).
        self._write_reason = threading.local()
        self._aspects_key = str(self._aspects_path.resolve())
        self._rebuild_index()
        _storage_instances.add(self)
        _storages_by_aspects_key.setdefault(self._aspects_key, weakref.WeakSet()).add(
            self
        )
        weakref.finalize(
            self,
            _evict_parse_cache_if_unused,
            self._aspects_key,
        )

    @property
    def _search_cache(self) -> Any:
        cache = self.__dict__.get("_search_cache")
        if cache is None:
            cache = _SlimSearchDict()
            self.__dict__["_search_cache"] = cache
        return cache

    @_search_cache.setter
    def _search_cache(self, value: Any) -> None:
        if isinstance(value, dict):
            self.__dict__["_search_cache"] = _SlimSearchDict()
            unparsed = self.__dict__.get("_unparsed_paths")
            index = self.__dict__.get("_index")
            if unparsed is not None and isinstance(index, dict):
                if not index or len(value) >= len(index):
                    unparsed.clear()
                else:
                    for eid in value:
                        rel = index.get(eid)
                        if rel is not None:
                            unparsed.discard(str(self._aspects_path / rel))
            if "_schema" in self.__dict__:
                self._schema_tok = _schema_token(self._schema)
                self._build_seq = next(_BUILD_SEQ)
        else:
            self.__dict__["_search_cache"] = value

    def reload_schema(self) -> None:
        """(Re)load the parse schema from ``<project>/methodology.yaml``.

        A missing methodology.yaml (a bare directory, e.g. tmp_path in tests)
        uses the kernel's declared attributes (``_kernel_attribute_schema``);
        an unparsable one yields ``schema=None`` rather than raising.
        """
        methodology_path = self._project_path / "methodology.yaml"
        if not methodology_path.is_file():
            self._schema = _kernel_attribute_schema()
            self._schema_tok = _schema_token(self._schema)
            return
        try:
            from src.config.methodology import (
                load_methodology,  # operator hotfix 20.10 (import cycle, Codex task 22)
            )

            methodology = load_methodology(methodology_path)
            self._schema = ParseSchema.from_methodology(methodology)
        except Exception as exc:
            logger.debug("schema_load_failed", error=str(exc))
            self._schema = None
        self._schema_tok = _schema_token(self._schema)

    @contextlib.contextmanager
    @implements("COM-446", "COM-447", "COM-1296")
    def _interprocess_lock(self):
        """Hold the one interprocess lock over this project's element writes.

        Two ``FilesystemStorage`` instances on the same project — one per
        analysis-manager task run, each with its own in-memory index built
        at task start — race on id issuance and creation unless they
        serialize around it: the in-process ``_rebuild_lock`` /
        ``_reserved_ids`` above only protect threads sharing one instance,
        not two separate processes (or two separate instances in the same
        process). The lock file lives at ``.spec-editor/storage.lock``
        under the project root — created on demand — and ``fcntl.flock``
        blocks the calling thread until the previous holder releases it,
        rather than failing, so a busy writer is waited for instead of
        racing it.

        Every release writes a fresh token into the lock file; a holder that
        finds its own instance's last token there sets ``_lock_unchanged``:
        nobody else wrote under the lock since, so this index already holds
        every locked write and needs no tree re-scan under the lock.




        """
        lock_dir = self._project_path / ".spec-editor"
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = lock_dir / "storage.lock"
        with open(lock_path, "a+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                handle.seek(0)
                self._lock_unchanged = handle.read() == self._lock_token
                yield
            finally:
                self._lock_unchanged = False
                self._lock_token = token = uuid.uuid4().hex
                handle.seek(0)
                handle.truncate()
                handle.write(token)
                handle.flush()
                fcntl.flock(handle, fcntl.LOCK_UN)

    @contextlib.contextmanager
    @implements("COM-923")
    def batch_write(self):
        """Hold the interprocess lock and refresh the index once for a batch.

        Every ``write_element`` made by this thread inside the block skips its
        own lock + refresh and updates the index only for the element it
        writes — no rebuild, no re-read of unchanged files.


        """
        if getattr(self._batch, "active", False):
            yield
            return
        # The long refresh runs OUTSIDE the interprocess lock; under it only
        # the cheap re-check (a no-op when nothing changed) — SRC-BUG-507:
        # a batch held the lock for minutes and blocked every other process.
        self.refresh_if_changed()
        with self._interprocess_lock():
            self.refresh_if_changed()
            self._batch.active = True
            try:
                yield
            finally:
                self._batch.active = False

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

    @implements("REQ-003", "COM-551", "COM-2685")
    @implements("MOD-004.read_element", storage_level=True)  # COM-1060
    def read_element(self, element_id: str) -> Element:
        """Read a full element by ID.

        Raises:
            NonElementIdError: the id cannot be an element id by form (COM-2685)
            KeyError: element not found


        """
        if is_non_element_id(element_id):
            raise NonElementIdError(element_id)
        try:
            path = self._resolve_path(element_id)
        except KeyError:
            # COM-120: exact-id reads resolve transparently through the archive
            from src.storage.archive import read_archived

            return _default_needs_vision(
                read_archived(self._project_path, element_id, schema=self._schema)
            )
        return _default_needs_vision(parse_md_file(path, schema=self._schema))

    @implements(
        "REQ-003",
        "COM-793",
        "COM-794",
        "COM-551",
        "COM-519",
        "COM-521",
        "COM-1014",
        "EVE-001",
        "COM-1294",
        "COM-1602",
    )
    @implements("MOD-004.write_element", silent=True)
    def write_element(  # type: ignore[override]  # adds strict_refs/refuse_shrink/reason/caused_by to the adapter signature
        self,
        element: Element,
        strict_refs: bool = False,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
        refuse_shrink: bool = False,
        reason: str | None = None,
        caused_by: str | None = None,
        replace_provenance: bool = False,
    ) -> WriteResult:
        """Create or update an element.

        An update replaces content with any non-empty incoming text; empty
        incoming keeps the stored text (reported in ``WriteResult.kept_fields``).
        With ``refuse_shrink=True`` a shorter incoming text raises
        :class:`ContentShrinkRefusedError` (both lengths) and nothing is written.
        Keep-the-longer applies only to the create-by-title merge.



        A write that changes an existing element's status must name an
        ``actor`` (``run_id`` is journaled with it); otherwise it raises
        :class:`StatusChangeActorMissingError` and writes nothing.

        ``intent`` declares which one the caller means; storage executes it
        and does not infer it from its index. ``"create"`` never becomes an
        update: a taken id raises :class:`ElementIdConflictError`.
        ``"update"`` of an id no element answers to raises
        :class:`ElementNotFoundForUpdateError` and creates nothing.
        ``id_prefix`` implies ``"create"``. A create merged by title returns
        the existing element's id with ``merged=True`` (COM-521).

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

        ``id_prefix``: when given, this is a new element whose id storage
        itself assigns (any ``element.id`` the caller passed is ignored) —
        the single point of "max + 1" id issuance for the whole model, used
        by every element-creation path (interactive writes, source ingest).
        The number is computed from the current index and reserved under
        the same lock as the rest of this call, so two concurrent creations
        never get the same id. See ``_allocate_id`` / COM-446.

        A call that means to create an element (``id_prefix`` given, or
        ``intent="create"``) runs under the project's interprocess lock
        (``_interprocess_lock``), and the in-memory index is refreshed from
        disk right after that lock is acquired — so id issuance and the
        occupied-id check see the same, current-as-of-this-write state, no
        matter how stale this ``FilesystemStorage`` instance's own index
        was when the call started, or whether another process holds a
        different instance on the same project. See COM-446 / COM-447.
        Plain updates (neither flag set) are unaffected — they keep
        today's uncontended, no-reread path.

        An update replaces the element file atomically in place (temp file in
        the same folder + ``os.replace``); the parent's folder and sibling
        files are never removed, renamed or rewritten.








        ``reason`` (one of ``SIDE_EFFECT_REASONS``) and ``caused_by`` label a
        helper's front-matter write (status, deploy-record, approval) on its
        element/changed event; a status change without a reason is labelled
        ``status``.

        """
        if reason is not None and reason not in self.SIDE_EFFECT_REASONS:
            raise ValueError(f"unknown side-effect reason: {reason}")
        start = time.monotonic()
        outer = getattr(self._write_reason, "value", (None, None))
        self._write_reason.value = (reason, caused_by or run_id or actor)
        is_new_source = (
            element.aspect == "sources"
            and element.element_type == "source"
            and (id_prefix is not None or not (element.id and self.exists(element.id)))
        )
        try:
            result = self._write_element_op(
                element,
                strict_refs,
                dedupe_by_title,
                id_prefix,
                intent,
                actor,
                run_id,
                refuse_shrink,
                replace_provenance,
            )
            if is_new_source and not result.merged:
                # COM-2391: every intake path ends in this write
                from src.agents.open_core_analysis import auto_start_analysis

                auto_start_analysis(self, result.element_id, str(self._project_path))
            return result
        finally:
            self._write_reason.value = outer
            self._emit_write_op_event(element, actor, run_id, start)

    @implements("COM-1513")
    def current_revision(self) -> str:
        """The model's current revision: a token of the aspects tree state."""
        # Operator change 2026-11-20 (owner decision 1b): through the coalesced fingerprint (COM-1842)
        # like every other read-side caller. A raw walk of all element files on every
        # read_element / search_elements call ran in parallel request threads under the GIL.
        count, mtime_ns = self.bound_model_fingerprint()
        return f"{count}-{mtime_ns}"

    @implements("COM-3018", "COM-3018.model_revision")
    def model_revision(self) -> str:
        """The model's current revision token."""
        return self.current_revision()

    @implements("COM-1513")
    def apply_with_revision(
        self,
        expected_revision: str,
        element: Element,
        intent: Literal["create", "update"],
        actor: str | None = None,
        run_id: str | None = None,
    ) -> tuple[WriteResult, str]:
        """Apply a write only if ``expected_revision`` is the current revision.

        Compare, apply and the new revision all happen under one interprocess
        write lock. On a mismatch raises :class:`StaleRevisionError` naming
        the current revision and changes nothing; a stale client is refused,
        never merged (no title merge). Returns ``(result, new_revision)``.


        """

        def _apply() -> WriteResult:
            return self._write_element_tracked(
                element, False, False, None, intent, actor, run_id, False
            )

        return self._under_revision(expected_revision, _apply, [element.id])

    @implements("COM-1513")
    def changed_since(
        self, expected_revision: str, element_ids: list[str]
    ) -> list[str]:
        """The ``element_ids`` that changed after ``expected_revision``.

        A revision is ``<count>-<max mtime_ns>``: an element changed after it
        when its file is newer than that mtime. An unreadable revision counts
        every existing touched element as changed.


        """
        try:
            limit = int(expected_revision.split("-", 1)[1])
        except (IndexError, ValueError):
            limit = -1
        changed = []
        for eid in element_ids:
            rel = self._index.get(eid)
            if rel is None:
                continue
            try:
                mtime = (self._aspects_path / rel).stat().st_mtime_ns
            except OSError:
                continue
            if mtime > limit:
                changed.append(eid)
        return changed

    @implements("COM-1513")
    def delete_with_revision(
        self, expected_revision: str, element_id: str
    ) -> tuple[None, str]:
        """Delete an element (storage cascade) only if ``expected_revision``
        is the current revision; same compare-and-apply as
        :meth:`apply_with_revision`.


        """

        def _delete() -> None:
            self.delete_element(element_id)

        return self._under_revision(expected_revision, _delete, [element_id])

    @implements("COM-1513")
    def _under_revision(
        self,
        expected_revision: str,
        op: Callable[[], Any],
        touched: list[str] | None = None,
    ) -> Any:
        """Run ``op`` under the write lock unless an element in ``touched``
        changed after ``expected_revision``; returns ``(op result, new
        revision)``. A write elsewhere in the model never refuses it.


        """
        from src.storage.models import StaleRevisionError

        def _apply() -> tuple[Any, str]:
            current = self.current_revision()
            if expected_revision != current:
                changed = self.changed_since(expected_revision, touched or [])
                if changed:
                    raise StaleRevisionError(expected_revision, current, changed)
            result = op()
            return result, self.current_revision()

        if getattr(self._batch, "active", False):
            return _apply()
        self.refresh_if_changed()
        with self._interprocess_lock():
            if (
                not self._lock_unchanged
                and self._fingerprint_aspects() != self._last_fingerprint
            ):
                self.refresh_if_changed()
            return _apply()

    @implements("COM-1294", "COM-1296", "COM-1595", "COM-897")
    def _emit_write_op_event(
        self, element: Element, actor: str | None, run_id: str | None, start: float
    ) -> None:
        """One op event naming the written element, actor run and duration.

        Skip automatic events when the process has no project bound.

        The record's element is the written element and its parent span the
        caller's (the actor run's) span, never MOD-004 or the write's own span.
        The element was just written to this storage's model, so the event
        skips the model lookup (a tree glob per new id, COM-1296).

        The append goes through the journal writer -> ``store.append_event`` ->
        ``guard_journal_owner``: only the owner reaches the live journal, and
        the arguments below are unchanged (COM-1595).




        """
        from src import tracing

        if tracing._process_project is None:
            return
        duration_ms = round((time.monotonic() - start) * 1000, 2)
        if not element.id:
            return  # a create refused before its id was issued wrote nothing
        actor, run_id = _actor_run(actor, run_id)
        try:
            emit_op_event(
                "op/write_element",
                "info",
                f"write_element {element.id} by {actor or 'unknown'} "
                f"run {run_id or '-'} {duration_ms} ms",
                {"actor": actor, "run_id": run_id},
                element_id=element.id,
                operation="write_element",
                element_in_model=True,
                run_id=run_id,
                span_id=_span_id.get(),
                parent_span_id=_parent_span_id.get(),
                duration_ms=duration_ms,
                trace_level="trace",
                outcome="ok",
            )
        except ValueError:
            pass  # a refused event never undoes the write

    @implements("COM-1136")
    def _write_element_op(
        self,
        element: Element,
        strict_refs: bool,
        dedupe_by_title: bool,
        id_prefix: str | None,
        intent: Literal["create", "update"] | None,
        actor: str | None,
        run_id: str | None,
        refuse_shrink: bool,
        replace_provenance: bool = False,
    ) -> WriteResult:
        if id_prefix:
            intent = "create"
        # Refresh the index before every write when the aspects tree changed
        # (logged as index_rebuilt) — COM-1136.

        if not getattr(self._batch, "active", False):
            # Always parse changed files outside the inter-process lock; under
            # the lock only check the aspects fingerprint, releasing the lock
            # and retrying outside it when the tree changed in between (COM-1136).
            retrying = False
            while True:
                refreshed = self.refresh_if_changed()
                with self._interprocess_lock():
                    if (
                        not (retrying and not refreshed)
                        and not is_storage_owner(self._project_path)
                        and (
                            not self._lock_unchanged
                            or "_fingerprint_aspects" in self.__dict__
                            or "_interprocess_lock" in self.__dict__
                        )
                        and self._fingerprint_aspects() != self._last_fingerprint
                    ):
                        with self._walk_cv:
                            self._last_walk = None
                        retrying = True
                        continue
                    return self._write_element_tracked(
                        element,
                        strict_refs,
                        dedupe_by_title,
                        id_prefix,
                        intent,
                        actor,
                        run_id,
                        refuse_shrink,
                        replace_provenance,
                    )
        return self._write_element_tracked(
            element,
            strict_refs,
            dedupe_by_title,
            id_prefix,
            intent,
            actor,
            run_id,
            refuse_shrink,
            replace_provenance,
        )

    @implements("COM-1296")
    def _write_element_tracked(self, element: Element, *args: Any) -> WriteResult:
        """Write under the held interprocess lock, then advance the aspects
        fingerprint of this index past this write, so
        the next write or validation does not rebuild it from scratch.


        """
        before = self._last_fingerprint
        try:
            return self._write_element_locked(element, *args)
        finally:
            rel = self._index.get(element.id)
            path = self._aspects_path / rel if rel is not None else None
            existed = path is not None and str(path) in self._stamps
            stamp = self._record_stamp(path) if path is not None else None
            if stamp is not None:
                # The written file moves the fingerprint by itself: no tree
                # rescan under the lock. A write that touched more files
                # leaves the fingerprint behind, and the next refresh finds
                # them by their stamps.
                after = (
                    before[0] + (1 - existed),
                    max(before[1], stamp[0]),
                )
            else:
                after = self._fingerprint_aspects()
            if self._last_fingerprint == before:
                self._last_fingerprint = after
                walk = self._last_walk
                if walk is not None and walk[1] == before:
                    # a walk reused within the interval must not read as a foreign change
                    self._last_walk = (walk[0], after, walk[2])

    @implements("COM-410")
    def _raise_path_conflict(self, element_id: str, paths: list[str]) -> None:
        """Report one incident naming every path, then raise; no file is touched."""
        emit_op_event(
            "element/path_conflict_incident",
            "error",
            f"Element '{element_id}' has {len(paths)} files: {', '.join(paths)}",
            {"element_id": element_id, "paths": list(paths)},
            element_id="COM-410",
            operation="write_element",
            project_path=self._project_path,
            elements=[element_id],
            delivery=True,
            outcome="error",
        )
        raise ElementPathConflictError(element_id, paths)

    @implements("COM-409", "COM-2131")
    def _move_with_subtree(
        self,
        element_id: str,
        old: Path,
        target: Path,
        moved_out: list[tuple[Path, Path]] | None = None,
    ) -> Path:
        """Move an element file and its ``<ID>/`` subtree to ``target``.

        Parents go before children, each file by its own atomic replace;
        folders left empty are removed. Refuses with a path-conflict incident
        (nothing moved) when any destination exists. Moved descendant
        ``(from, to)`` pairs are appended to ``moved_out``.



        """
        old_sub = old.parent / element_id
        new_sub = target.parent / element_id
        files: list[tuple[Path, Path]] = []
        if old_sub.is_dir():
            for src in sorted(
                (p for p in old_sub.rglob("*") if p.is_file()),
                key=lambda p: (len(p.relative_to(old_sub).parts), str(p)),
            ):
                files.append((src, new_sub / src.relative_to(old_sub)))
        occupied = [str(p) for p in (target, new_sub) if p.exists()]
        occupied += [str(dst) for _, dst in files if dst.exists()]
        if occupied:
            self._raise_path_conflict(element_id, [str(old), *occupied])
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, target)
        for src, dst in files:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
            if moved_out is not None:
                moved_out.append((src, dst))
        # remove folders the move emptied, deepest first, never aspects/ itself
        if old_sub.is_dir():
            for d in sorted(
                (p for p in old_sub.rglob("*") if p.is_dir()), reverse=True
            ):
                try:
                    d.rmdir()
                except OSError:
                    pass
        # emptied parent folders, but keep aspects/ and each aspect's own dir
        cur = old_sub if old_sub.exists() else old_sub.parent
        while len(cur.relative_to(self._aspects_path).parts) > 1:
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent
        return target

    @implements("COM-410")
    def relocate_misplaced(
        self,
        aspect: str | None = None,
        dry_run: bool = False,
        skipped: list[tuple[str, str]] | None = None,
    ) -> list[tuple[str, str, str]]:
        """Move element files onto their parent-chain paths (``validate --fix``).

        Returns ``(id, from, to)`` relative to ``aspects/`` for every element
        whose single file is not at its ``_make_path`` place. ``aspect`` limits
        the elements considered. Parents move before their children, so a
        child follows its parent's new folder; descendants carried along are
        listed too. An id with two or more files, or whose target is
        occupied, is skipped (``(id, reason)`` appended to ``skipped``) and
        never overwritten. Each move is journaled as ``element/moved``.


        """
        with self._interprocess_lock():
            self.refresh_if_changed()
            moved: list[tuple[str, str, str]] = []
            elements: dict[str, Element] = {}
            for eid in list(self._index):
                try:
                    elements[eid] = self.read_element(eid)
                except Exception:
                    continue

            def depth(eid: str) -> int:
                n, seen = 0, {eid}
                parent = elements[eid].parent
                while parent and parent in elements and parent not in seen:
                    seen.add(parent)
                    n += 1
                    parent = elements[parent].parent
                return n

            for eid in sorted(elements, key=lambda i: (depth(i), i)):
                element = elements[eid]
                if aspect is not None and element.aspect != aspect:
                    continue
                if len(self._duplicate_paths.get(eid, ())) > 1:
                    if skipped is not None:
                        skipped.append((eid, "two or more files"))
                    continue
                old_rel = self._index[eid]
                old = self._aspects_path / old_rel
                target = self._make_path(element)
                if target == old:
                    continue
                if target.exists() or (target.parent / eid).exists():
                    if skipped is not None:
                        skipped.append((eid, "target occupied"))
                    continue
                rel = target.relative_to(self._aspects_path)
                moved.append((eid, str(old_rel), str(rel)))
                if dry_run:
                    continue
                carried: list[tuple[Path, Path]] = []
                self._move_with_subtree(eid, old, target, carried)
                self._cache_path(eid, rel)
                _emit_event(
                    "element/moved",
                    {
                        "element_id": eid,
                        "from_path": str(old_rel),
                        "to_path": str(rel),
                        "reason": "validate --fix",
                    },
                    elements=[eid],
                    project_path=str(self._project_path),
                )
                for src, dst in carried:
                    if dst.suffix != ".md" or dst.stem not in elements:
                        continue
                    src_rel = str(src.relative_to(self._aspects_path))
                    dst_rel = dst.relative_to(self._aspects_path)
                    self._cache_path(dst.stem, dst_rel)
                    moved.append((dst.stem, src_rel, str(dst_rel)))
                    _emit_event(
                        "element/moved",
                        {
                            "element_id": dst.stem,
                            "from_path": src_rel,
                            "to_path": str(dst_rel),
                            "reason": "validate --fix",
                        },
                        elements=[dst.stem],
                        project_path=str(self._project_path),
                    )
            if moved and not dry_run:
                self._rebuild_index()
            return moved

    @implements(
        "COM-446",
        "COM-1803",
        "COM-410",
        "COM-447",
        "COM-519",
        "COM-1135",
        "COM-1964",
        "REQ-004",
        "COM-793",
        "COM-2088",
        "COM-2039",
        "COM-702",
        "COM-2553",
        "COM-2131",
        "COM-409",
        "COM-520",
        "COM-2199",
        note="validate addresses before persisting a write.; COM-1946 -- count human plan/task status interventions.; drop_removed_attribute: a removed attribute is",
    )
    @implements("COM-447", "COM-2902", "COM-2458")
    def _write_element_locked(
        self,
        element: Element,
        strict_refs: bool = False,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
        refuse_shrink: bool = False,
        replace_provenance: bool = False,
    ) -> WriteResult:
        """The actual create/update, run under ``write_element``'s interprocess
        lock with a just-reread-from-disk index. See ``write_element``.
        """

        check_code_locations(element, self._project_path)
        _default_needs_vision(element)
        if id_prefix:
            element.id = self._allocate_id(id_prefix)
            intent = "create"

        old_path = self._index.get(element.id)

        # Resolve this id from disk before trusting the cached location: a
        # refresh may have coalesced a newly added or misplaced copy. Include
        # indexed paths as well, for files whose names differ from their ids.

        candidates = set(self._aspects_path.rglob(f"{element.id}.md"))
        candidates.update(
            self._aspects_path / p for p in self._duplicate_paths.get(element.id, ())
        )
        if old_path is not None:
            candidates.add(self._aspects_path / old_path)
        found = sorted(p for p in candidates if p.is_file())
        if len(found) > 1:
            self._raise_path_conflict(element.id, [str(p) for p in found])
        old_path = found[0].relative_to(self._aspects_path) if found else None
        if old_path is not None and self._index.get(element.id) != old_path:
            self._cache_path(element.id, old_path)

        # Creation was requested explicitly (not an update) but the id is
        # already taken by another element — reject immediately rather than
        # silently merging into it. Checked against the id index, not by
        # comparing file paths, so this fires even when the new element's
        # canonical path would land under a different parent.
        # Rejected at this write, not the next one — the occupying element's
        # path and the caller that reached this point are journaled right
        # here so the refusal itself is traceable, not just its cause.

        if intent == "create" and old_path is not None:
            _emit_event(
                "element/create_rejected",
                {
                    "element_id": element.id,
                    "occupied_by_path": str(old_path),
                    "entry": _caller_entry_path(),
                    "reason": "id already taken",
                },
                elements=[element.id],
                project_path=str(self._project_path),
            )
            raise ElementIdConflictError(element.id)

        # Update declared for an id nothing answers to: refuse, never create.

        # Disk resolution above searches all of aspects/, including other
        # aspects and nested parent folders, for both plain and explicit writes.

        if intent == "update" and old_path is None:
            raise ElementNotFoundForUpdateError(element.id)

        # An element whose file already exists at its own path is updated in
        # place, never created or renamed onto that path (an index that has
        # not seen the file yet must not turn the write into a create).

        if old_path is None and intent != "create":
            existing_file = self._make_path(element)
            if existing_file.is_file():
                old_path = existing_file.relative_to(self._aspects_path)
                self._cache_path(element.id, old_path)

        old_parent: str | None = None
        old_status: ElementStatus | None = None
        existing: Element | None = None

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

        kept_fields: list[str] = []
        shrink: tuple[int, int] | None = None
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
                    kept_fields.append("relationships")
                # Preserve children if incoming has none (None); overwrite if provided
                if element.children is not None:
                    pass  # use incoming as-is (even if empty [])
                elif existing.children:
                    element.children = existing.children
                    kept_fields.append("children")
                # Preserve parent if incoming has none, but respect explicit parent=null
                if not element.parent and existing.parent:
                    element.parent = existing.parent
                    kept_fields.append("parent")
                # Any non-empty incoming content replaces the stored one
                # (shorter or longer); only empty incoming keeps it.

                if (
                    refuse_shrink
                    and element.content
                    and existing.content
                    and len(element.content) < len(existing.content)
                ):
                    shrink = (len(existing.content), len(element.content))
                elif not element.content and existing.content:
                    element.content = existing.content
                    kept_fields.append("content")
                # Preserve title if incoming is empty
                if not element.title and existing.title:
                    element.title = existing.title
                    kept_fields.append("title")
                # Merge attributes: incoming keys win, existing keys not
                # touched by the incoming write are preserved. A caller
                # clears an attribute explicitly by setting it to None.
                element.attributes = {**existing.attributes, **element.attributes}
                # Merge provenance: preserve existing and union source files
                # unless the caller explicitly replaces provenance (COM-1803 sync).
                if not replace_provenance and (
                    existing.provenance is not None or element.provenance is not None
                ):
                    if element.provenance is None and existing.provenance is not None:
                        kept_fields.append("provenance")
                    element.provenance = merge_provenance(
                        existing.provenance, element.provenance
                    )
            except Exception:
                pass  # If we can't read existing, write the new one as-is
            if shrink is not None:
                raise ContentShrinkRefusedError(element.id, shrink[0], shrink[1])

            # operation refuse_points_on_confirmed_source: a point is a
            # non-empty line of the text; a confirmed source gains none.
            if (
                existing is not None
                and element.id.startswith("SRC-")
                and old_status == ElementStatus.CONFIRMED
            ):
                stored_points = {
                    ln.strip() for ln in (existing.content or "").splitlines()
                }
                added = [
                    ln.strip()
                    for ln in (element.content or "").splitlines()
                    if ln.strip() and ln.strip() not in stored_points
                ]
                if added:
                    raise PointsOnConfirmedSourceRefusedError(element.id, added)

        # A status change must name who made it; refused before anything is
        # written.
        if old_status is not None and old_status != element.status and not actor:
            raise StatusChangeActorMissingError(
                element.id, old_status.value, element.status.value
            )

        # A deprecation is refused while a child still points at the element;
        # a split parent (COM-2555) is retired with its children live.
        if (
            old_status is not None
            and old_status != ElementStatus.DEPRECATED
            and element.status == ElementStatus.DEPRECATED
            and "split_into_children" not in (element.tags or [])
        ):
            live = [
                s.id
                for s in self._summary_cache.values()
                if s.parent == element.id and s.status != ElementStatus.DEPRECATED
            ]
            if live:
                raise DeprecateWithLiveChildrenError(element.id, live)

        # The engine deprecates a source only through close_released_source
        # (E8, COM-119); its rule id travels as ``caused_by``.
        if (
            old_status is not None
            and old_status != element.status
            and element.status == ElementStatus.DEPRECATED
            and element.id.startswith("SRC-")
            and actor == "engine"
            and getattr(self._write_reason, "value", (None, None))[1]
            != "close_released_source"
        ):
            raise ValueError(
                f"Cannot deprecate source '{element.id}' as engine: only the "
                f"rule close_released_source may (pass caused_by=)."
            )

        # Drop explicit-clear (None) attribute values now that the merge is
        # resolved — they must not leak into caches/summaries as "cleared".
        if element.attributes:
            element.attributes = {
                k: v for k, v in element.attributes.items() if v is not None
            }

        # Attribute names must not collide with a core field or (when the
        # methodology schema is known) a declared relationship type — such
        # a collision would silently corrupt that other key on write.

        # dropped from the written file and the drop is journalled once.
        if "live_signal" in element.attributes:
            element.attributes = {
                k: v for k, v in element.attributes.items() if k != "live_signal"
            }
            from src.journal import get_journal  # noqa: PLC0415

            journal = get_journal(self._project_path)
            if journal is not None:
                journal.append(
                    "model/attribute-dropped",
                    {"element_id": element.id, "attributes": ["live_signal"]},
                    elements=[element.id],
                )
        if element.element_type == "kpi":
            targets = element.attributes.get("targets") or []
            target = element.attributes.get("target")
            declarations = [element.attributes]
            declarations += targets if isinstance(targets, list) else [targets]
            if isinstance(target, dict):
                declarations.append(target)
            for declaration in declarations:
                address = (
                    declaration.get("operation")
                    if isinstance(declaration, dict)
                    else None
                )
                if not address:
                    continue
                owner, dot, operation = address.partition(".")
                from src.mcp.operation_list import (  # noqa: PLC0415
                    code_operation_addresses,
                    operation_names,
                )

                try:
                    names = operation_names(
                        self.read_element(owner),
                        code_operation_addresses(self._project_path),
                    )
                except KeyError:
                    names = set()
                if not dot or operation not in names:
                    raise ValueError(
                        f"{element.id}: KPI target names unknown operation address {address!r}"
                    )
        collisions = find_attribute_collisions(element.attributes, self._schema)
        if collisions:
            raise ValueError(
                f"Element '{element.id}': attribute name(s) {collisions} collide "
                f"with a core field or relationship type and cannot be stored "
                f"as attributes."
            )

        self._refuse_self_violates(element)

        # Deduplication: if creating a new element (no old_path), check for existing
        # element with same title in same aspect (case-insensitive). If found, merge.
        if old_path is None and dedupe_by_title:
            existing_id = self._find_by_title(
                element.aspect,
                element.title,
                element_type=element.element_type,
                parent=element.parent,
            )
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
                    if element.provenance is not None:
                        dup.provenance = merge_provenance(
                            dup.provenance, element.provenance
                        )
                    self._refuse_self_violates(dup)
                    self._refuse_dependency_cycle(dup)
                    with self._rebuild_lock:
                        self._discard_index_path(dup.id)
                    path = self._aspects_path / self._index.get(
                        dup.id, self._make_path(dup)
                    )
                    # Use atomic write for the merged element
                    with atomic_write(path, prefix="spec-", suffix=".md") as tmp_path:
                        write_md_file(tmp_path, dup, schema=self._schema)
                        # Blob written before os.replace (Phase 6.1b): a crash
                        # between the two never leaves an element/changed event
                        # without a durable version to point at.
                        dup_after_text = tmp_path.read_text(encoding="utf-8")
                        dup_after_hash = self._blobs.put(dup_after_text)
                    dup_before_hash = (
                        self._blobs.put(dup_before_text)
                        if dup_before_text is not None
                        else None
                    )
                    # Update caches after dedup merge — locked so a
                    # concurrent _rebuild_index swap can't clobber this
                    # in-flight write (see _rebuild_index docstring).
                    with self._rebuild_lock:
                        self._cache_element(dup, path)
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
                    _emit_event(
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
                        project_path=str(self._project_path),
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
                    return WriteResult(element_id=dup.id, merged=True)
                except (DependencyCycleRefusedError, SelfViolatesRefusedError):
                    raise
                except Exception as exc:
                    logger.warning("dedup_merge_error", error=str(exc))
                    # Fall through to create new element

        # Reference validation
        self._validate_references(element, strict=strict_refs)

        # Cycle detection: walk parent chain instead of loading all elements
        if element.parent:
            cycle_msg = self._check_parent_cycle(element.id, element.parent)
            if cycle_msg:
                raise ValueError(cycle_msg)

        self._refuse_dependency_cycle(element)

        moved_from: Path | None = None
        moved_descendants: list[tuple[Path, Path]] = []
        if old_path:
            path = self._aspects_path / old_path
            # Compute the target after merging an omitted parent. Keep the
            # committed index intact if the move's preflight refuses it.

            target = self._make_path(element)
            if (old_parent or None) != (element.parent or None):
                # Parent change: the file and its subtree folder move to the
                # new nested place before the write (COM-409).

                if target != path:
                    moved_from = path
                    path = self._move_with_subtree(
                        element.id, path, target, moved_descendants
                    )
            elif target != path:
                # A single misplaced file remains its location, with one
                # folded conflict per element and run (COM-1295).

                _note_path_conflict(
                    str(self._project_path),
                    _actor_run(actor, run_id)[1],
                    {
                        "element_id": element.id,
                        "found_path": str(old_path),
                        "canonical_path": str(target.relative_to(self._aspects_path)),
                        "handled": "kept existing path; element lies outside its logical (parent-nested) place — analysts relocate it with its relationships (owner 2026-09-28, SRC-BUG-156)",
                    },
                )
        else:
            # _make_path returns relative path from _aspects_path
            path = self._make_path(element)

        after_hash: str | None = None
        with atomic_write(
            path, prefix="spec-", suffix=".md", replace=False
        ) as tmp_path:
            write_md_file(tmp_path, element, schema=self._schema)
            # Blob written before the file lands at its final path (Phase
            # 6.1b): a crash between the two never leaves an element/changed
            # event without a durable version to point at.
            after_text = tmp_path.read_text(encoding="utf-8")
            after_hash = self._blobs.put(after_text)
            if old_path is None:
                # New element: land the file with an operation that cannot
                # replace an existing one (os.link — COM-520). Updating an
                # existing element keeps the atomic os.replace below.

                create_element_file_from_tmp(str(tmp_path), path)
            else:
                os.replace(tmp_path, path)

        before_hash = self._blobs.put(before_text) if before_text is not None else None

        # Update the index + caches — locked so a concurrent _rebuild_index
        # swap can't clobber this in-flight write (see _rebuild_index
        # docstring); the section is kept to pure in-memory mutations, no
        # file I/O, so it stays short.
        with self._rebuild_lock:
            self._cache_element(element, path)

        # Sync parent: remove from old parent if parent changed, add to new parent
        # Note: old_parent was captured during merge phase (before file write)
        if element.parent and element.parent != old_parent:
            self._sync_parent_children(element.id, element.parent)
        if old_parent and old_parent != element.parent:
            self._remove_from_parent_children(element.id, old_parent)
        if moved_from is not None:
            # descendants moved with the subtree folder: re-index their paths
            self._rebuild_index()
            _emit_event(
                "element/moved",
                {
                    "element_id": element.id,
                    "from_path": str(moved_from.relative_to(self._aspects_path)),
                    "to_path": str(path.relative_to(self._aspects_path)),
                    "old_parent": old_parent,
                    "new_parent": element.parent,
                },
                elements=[element.id],
                project_path=str(self._project_path),
            )
            for src, dst in moved_descendants:
                if dst.suffix != ".md":
                    continue
                _emit_event(
                    "element/moved",
                    {
                        "element_id": dst.stem,
                        "from_path": str(src.relative_to(self._aspects_path)),
                        "to_path": str(dst.relative_to(self._aspects_path)),
                    },
                    elements=[dst.stem],
                    project_path=str(self._project_path),
                )

        # Fire-and-forget journal events: status transition (if any) + write
        if old_status is not None and old_status != element.status:
            if (
                element.element_type in {"plan", "task"}
                and actor
                and (
                    actor in {"operator", "owner", "human"}
                    or actor.startswith("human:")
                )
            ):
                from src.agents.operator_on_duty import journal_subject_intervention
                from src.agents.questions import QuestionList

                journal_subject_intervention(
                    QuestionList(self._project_path),
                    element.id,
                    old_status.value,
                    element.status.value,
                    "status_change",
                    actor=actor,
                )
            _emit_event(
                "status/transition",
                {
                    "element_id": element.id,
                    "old_status": old_status.value,
                    "new_status": element.status.value,
                    "by": actor,
                    "run_id": run_id,
                },
                elements=[element.id],
                project_path=str(self._project_path),
            )
        _emit_event(
            "element/changed",
            {
                "element_id": element.id,
                "action": (
                    {"create": "created", "update": "updated"}[intent]
                    if intent
                    else ("created" if old_path is None else "updated")
                ),
                "aspect": element.aspect,
                "element_type": element.element_type,
                "status": element.status.value,
                "before_hash": before_hash,
                "after_hash": after_hash,
                "path": str(path.relative_to(self._aspects_path)),
                # COM-702: a status change journals who made it (agent/human,
                # or an engine rule id) and the run that caused it.
                **(
                    {"by": actor, "run_id": run_id}
                    if old_status is not None and old_status != element.status
                    else {}
                ),
                # COM-1602: a helper's front-matter write names its reason.
                **self._write_reason_fields(
                    old_status is not None and old_status != element.status
                ),
            },
            elements=[element.id],
            project_path=str(self._project_path),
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
        return WriteResult(element_id=element.id, kept_fields=kept_fields)

    @implements("MOD-004.delete_element", "COM-551")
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
            self._uncache_element(element_id, path, element)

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
        _emit_event(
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
            project_path=str(self._project_path),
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

    def _retype(self, element_id: str) -> None:
        """Move ``element_id`` to its current (aspect, type) bucket, if the
        type index exists."""
        built = self._type_index
        if built is None or built[0] is not self._summary_cache:
            return
        _, buckets, keys = built
        old = keys.pop(element_id, None)
        if old is not None:
            buckets[old].discard(element_id)
        summary = self._summary_cache.get(element_id)
        if summary is not None:
            key = (summary.aspect, summary.element_type)
            buckets.setdefault(key, set()).add(element_id)
            keys[element_id] = key

    @implements("COM-2127", "COM-3018", "COM-3018.list_by_type")
    def list_by_type(self, aspect_name: str, element_type: str) -> list[ElementSummary]:
        """Summaries of one aspect's elements of one type, from an index kept
        up to date by writes (no walk over the aspect)."""
        built = self._type_index
        cache = self._summary_cache
        if built is None or built[0] is not cache:
            buckets: dict[Any, set[str]] = {}
            keys: dict[str, Any] = {}
            for eid, summary in list(cache.items()):
                key = (summary.aspect, summary.element_type)
                buckets.setdefault(key, set()).add(eid)
                keys[eid] = key
            built = self._type_index = (cache, buckets, keys)
        ids = built[1].get((aspect_name, element_type), ())
        return [cache[eid] for eid in sorted(ids) if eid in cache]

    @implements("COM-3018", "COM-3018.subtree_ids")
    def subtree_ids(self, roots: str | Iterable[str]) -> set[str]:
        """Return ``roots`` plus every descendant ID reachable via parent links."""
        root_set = {roots} if isinstance(roots, str) else set(roots)
        if not root_set:
            return set()
        by_parent: dict[str, list[str]] = {}
        for summary in self._summary_cache.values():
            parent = getattr(summary, "parent", None)
            if parent:
                by_parent.setdefault(parent, []).append(summary.id)
        found, pending = set(root_set), list(root_set)
        while pending:
            for child in by_parent.get(pending.pop(), ()):
                if child not in found:
                    found.add(child)
                    pending.append(child)
        return found

    @property
    def project_path(self) -> Path:
        return self._project_path

    @implements("COM-2127")
    def get_summaries(self, element_ids: Any) -> dict[str, ElementSummary]:
        """The summaries of the given ids only, looked up by key."""
        cache = self._summary_cache
        return {eid: cache[eid] for eid in element_ids if eid in cache}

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
        # list_all order (not set order), so both backends list alike (COM-2669)
        result = [s for eid, s in self._summary_cache.items() if eid in aspect_ids]
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    @implements("REQ-003")
    @implements("COM-1715")
    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        """List all project elements (summary form)."""
        result = list(self._summary_cache.values())
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        return result

    @implements("COM-568", "COM-2670")
    def find_related(self, element_id: str) -> list[ElementSummary]:
        """Find all elements related to this one: its parent, children and
        typed relationships (``operation_ref`` links excluded)."""
        try:
            element = self.read_element(element_id)
        except KeyError:
            return []

        related_ids: set[str] = set()
        if element.parent:
            related_ids.add(element.parent)
        related_ids.update(element.children or [])
        for entries in (element.relationships or {}).values():
            related_ids.update(entry.target for entry in entries)
        related_ids.update(element.derived_from or [])
        related_ids.update(element.covered_by or [])
        related_ids.discard(element_id)

        result: list[ElementSummary] = []
        # sorted by id, as GraphStorage returns it (read parity, COM-2669)
        for rid in sorted(related_ids):
            summary = self._summary_cache.get(rid)
            if summary is not None:
                result.append(summary)
            else:
                try:
                    result.append(element_to_summary(self.read_element(rid)))
                except KeyError:
                    pass  # broken link — skip

        return result

    @implements("REQ-003", "COM-1136")
    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        """Full-text search across ID, title and content."""
        if not query:
            return []

        query_lower = query.lower()
        result: list[ElementSummary] = []
        index = self._index

        for element_id, summary in list(self._summary_cache.items()):
            id_title = f"{element_id} {summary.title or ''}".lower()
            if query_lower in id_title:
                result.append(summary)
                continue
            rel_path = index.get(element_id)
            if rel_path is None:
                continue
            content = _read_element_content(self._aspects_path / rel_path)
            if content:
                content_lower = content.lower()
                if (
                    query_lower in content_lower
                    or query_lower in f"{id_title} {content_lower}"
                ):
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

    @implements("COM-3018", "COM-3018.element_location")
    def element_location(self, element_id: str) -> str | None:
        """Return the resolved file path of an element, or None if absent."""
        path = self._index.get(element_id)
        return str(self._aspects_path / path) if path else None

    @implements("WID-136", note="resolved against the aspects directory, so the")
    def get_element_paths(self) -> dict[str, str]:
        """All element file paths from the in-memory index (COM-2128).


        paths stat correctly whatever the server's working directory is.
        """
        return {
            eid: str(self._aspects_path / path) for eid, path in self._index.items()
        }

    @implements("REQ-003")
    def count_all(self) -> int:
        """Get total element count without loading summaries (scalability)."""
        return len(self._summary_cache)

    @implements("REQ-003")
    def exists(self, element_id: str) -> bool:
        """Check if an element exists."""
        return element_id in self._index

    @implements("COM-446")
    def allocate_id(self, prefix: str) -> str:
        """Public entry point for :meth:`_allocate_id` (see ``StorageAdapter.allocate_id``).

        Takes the same interprocess lock and rereads the index from disk
        first — a caller that only wants the id (not a full write) gets the
        same cross-process guarantee ``write_element(id_prefix=...)`` does.
        """
        with self._interprocess_lock():
            self.refresh_if_changed()
            return self._allocate_id(prefix)

    @implements("COM-446")
    def _allocate_id(self, prefix: str) -> str:
        """Compute and reserve the next free id for ``prefix``.

        Single point of "max + 1" issuance for the whole model: scans the
        current index (plus any ids reserved by writes still in flight),
        under the same lock writers use, and immediately reserves the
        result so a concurrent call never computes the same number.
        """
        with self._rebuild_lock:
            nums = [
                int(eid.split("-")[-1])
                for eid in set(self._index) | self._reserved_ids
                if eid.startswith(f"{prefix}-") and eid.split("-")[-1].isdigit()
            ]
            next_num = max(nums) + 1 if nums else 1
            new_id = f"{prefix}-{next_num:03d}"
            self._reserved_ids.add(new_id)
            return new_id

    @implements("REQ-099")
    def duplicate_ids(self) -> set[str]:
        """The ids currently backed by 2+ files, read from the index alone
        (no file is parsed) -- the hygiene sweep's per-sweep budget.


        """
        return {eid for eid, paths in self._duplicate_paths.items() if len(paths) > 1}

    @implements("REQ-053")
    def duplicate_id_report(self) -> dict[str, list[dict[str, object]]]:
        """Every id currently backed by 2+ files on disk, with enough detail
        to tell the files apart: absolute path, title and creation time of
        each.


        """
        report: dict[str, list[dict[str, object]]] = {}
        for element_id, rel_paths in self._duplicate_paths.items():
            if len(rel_paths) < 2:
                continue
            entries: list[dict[str, object]] = []
            for rel_path in rel_paths:
                abs_path = self._aspects_path / rel_path
                title = ""
                try:
                    title = parse_md_file(abs_path, schema=self._schema).title
                except Exception:
                    pass
                try:
                    stat = abs_path.stat()
                    created_ts = getattr(stat, "st_birthtime", stat.st_mtime)
                except OSError:
                    created_ts = 0.0
                entries.append(
                    {
                        "path": str(abs_path),
                        "title": title,
                        "created_at": created_ts,
                    }
                )
            report[element_id] = entries
        return report

    @implements("REQ-054", "COM-448")
    def reissue_duplicate_ids(self) -> dict[str, dict[str, str]]:
        """Split every duplicated id: the file already served by the index
        keeps the id; every other file backing that same id is re-issued a
        fresh id through :meth:`_allocate_id` (the single "max + 1"
        issuance point, COM-446), keeping its own content, parent,
        relationships, status and acceptance criteria intact — only its id
        changes. The kept id's own file is untouched.

        Every relationship elsewhere in the model that targets the old id
        and whose ``target_version`` fingerprint (content_fingerprint,
        captured at link time) matches the re-issued copy's own content is
        a reference to that specific copy — not to whichever file happened
        to keep the id — and is rewritten to the new id (COM-448). Links
        recorded before ``target_version`` existed, or that fingerprint-
        match the kept copy instead, are left pointing at the unchanged id.

        Returns ``{old_id: {stray_path: new_id}}`` for every id that had to
        be split (empty if nothing was duplicated).



        """
        remap: dict[str, dict[str, str]] = {}
        duplicates = {
            eid: paths for eid, paths in self._duplicate_paths.items() if len(paths) > 1
        }
        for old_id, rel_paths in duplicates.items():
            kept_rel_path = self._index.get(old_id)
            strays = [p for p in rel_paths if p != kept_rel_path]
            id_map: dict[str, str] = {}
            for stray_rel_path in strays:
                stray_abs_path = self._aspects_path / stray_rel_path
                element = parse_md_file(stray_abs_path, schema=self._schema)
                stray_fingerprint = content_fingerprint(element)
                prefix = old_id.rsplit("-", 1)[0]
                new_id = self.allocate_id(prefix)
                element.id = new_id
                self.write_element(
                    element, dedupe_by_title=False, id_prefix=None, intent="create"
                )
                stray_abs_path.unlink()
                id_map[str(stray_abs_path)] = new_id
                self._rewrite_references_to_reissued_id(
                    old_id, new_id, stray_fingerprint
                )
            if id_map:
                remap[old_id] = id_map
        self._rebuild_index()

        return remap

    def _rewrite_references_to_reissued_id(
        self, old_id: str, new_id: str, stray_fingerprint: str
    ) -> None:
        """Point every relationship that targeted ``old_id`` on behalf of
        the copy now re-issued as ``new_id`` at the new id instead,
        identifying "on behalf of" by comparing each link's
        ``target_version`` fingerprint (captured at link time) to
        ``stray_fingerprint`` — the only way to tell, after the fact, which
        of the two same-id copies a given link actually meant.
        """
        for element_id in list(self._index):
            if element_id in (old_id, new_id):
                continue
            try:
                element = self.read_element(element_id)
            except Exception:
                continue
            if not element.relationships:
                continue
            changed = False
            for entries in element.relationships.values():
                for entry in entries:
                    if (
                        entry.target == old_id
                        and entry.target_version == stray_fingerprint
                    ):
                        entry.target = new_id
                        changed = True
            if changed:
                self.write_element(element, dedupe_by_title=False)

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

    @implements("COM-1715", note="a miss refreshes the index only when the")
    def _resolve_path(self, element_id: str) -> Path:
        """Get the absolute path to the element's .md file.

        Raises:
            KeyError: element not found in
        """
        rel_path = self._index.get(element_id)
        if rel_path is None:
            # model fingerprint (bound by fingerprint_reuse_ms, COM-1842) changed
            # since the last rebuild; an unchanged model raises KeyError.
            if self.refresh_if_changed():
                rel_path = self._index.get(element_id)
            if rel_path is None:
                raise KeyError(
                    f"Element not found: {element_id}. "
                    f"Check the folder {self._aspects_path}"
                )
        return self._aspects_path / rel_path

    @implements("COM-409")
    def _make_path(self, element: Element) -> Path:
        """Determine the absolute path for an element (COM-409).

        The one rule for read and write: an element with an indexed parent is
        nested under it (``aspects/<parent aspect>/<PARENT>/<ID>.md``, aspect
        taken from the parent's location); otherwise it lives at
        ``aspects/<aspect>/<ID>.md``.
        ``write_element`` overwrites a single existing file where it is and
        journals ``element/path_conflict`` when that differs from this path;
        two files for one id raise ``ElementPathConflictError`` (COM-410).


        """
        if element.parent and element.parent in self._index:
            parent_rel = self._index[element.parent]
            if parent_rel.stem == element.parent:
                base = self._aspects_path / parent_rel.parent / element.parent
            else:
                base = self._aspects_path / parent_rel.parent
        else:
            base = self._aspects_path / element.aspect
        return base / f"{element.id}.md"

    def _cache_path(self, element_id: str, path: Path) -> None:
        if getattr(self, "_native_model", None) is not None:
            self.apply_changed_files([self._aspects_path / path])
        else:
            self._index[element_id] = path

    def _discard_index_path(self, element_id: str) -> None:
        # Python writers temporarily remove a path before deciding its location.
        # Rust publishes only committed file changes, keeping readers coherent.
        if getattr(self, "_native_model", None) is None:
            self._index.pop(element_id, None)

    def _invalidate_sibling_walks(self) -> None:
        """Clear cached walk fingerprints on sibling instances of the same aspects tree."""
        my_root = getattr(self, "_aspects_key", None)
        if my_root is None:
            try:
                my_root = str(self._aspects_path.resolve())
            except OSError:
                return
        bucket = _storages_by_aspects_key.get(my_root)
        if not bucket:
            return
        for other in tuple(bucket):
            if other is self:
                continue
            with other._walk_cv:
                other._last_walk = None
                other._watcher_stamps = None

    @implements("COM-1999.select_single_element_store", "COM-1136")
    def _cache_element(self, element: Element, path: Path) -> None:
        """Publish a committed write to the selected element store."""
        if getattr(self, "_native_model", None) is not None:
            self.apply_changed_files([path])
            self._invalidate_sibling_walks()
            return
        self._index[element.id] = path.relative_to(self._aspects_path)
        self._summary_cache[element.id] = element_to_summary(element)
        self._aspect_index.setdefault(element.aspect, set()).add(element.id)
        self._retype(element.id)
        self._unparsed_paths.add(str(path))
        self._update_title_cache(element.id, element.aspect, element.title)
        self._summary_version += 1
        self._invalidate_sibling_walks()

    def _uncache_element(
        self, element_id: str, path: Path, element: Element | None
    ) -> None:
        if getattr(self, "_native_model", None) is not None:
            self.apply_changed_files([path])
            self._invalidate_sibling_walks()
            return
        self._index.pop(element_id, None)
        self._summary_cache.pop(element_id, None)
        self._retype(element_id)
        self._unparsed_paths.discard(str(path))
        if element:
            self._remove_title_cache(element.id, element.aspect, element.title)
            aspect_set = self._aspect_index.get(element.aspect)
            if aspect_set:
                aspect_set.discard(element_id)
        self._summary_version += 1
        self._invalidate_sibling_walks()

    @implements("COM-521")
    def _find_by_title(
        self,
        aspect: str,
        title: str,
        *,
        element_type: str | None = None,
        parent: str | None = None,
        scoped: bool = True,
    ) -> str | None:
        """Find element ID by title within an aspect. Case-insensitive.

        With ``scoped`` (default) a match must also have ``element_type`` and
        ``parent`` equal to the given ones: a same-titled element of another
        type or under another parent is not a duplicate. The title cache
        answers first; only on a scope mismatch the aspect is scanned.
        Returns the ID of the first matching element, or None if not found.
        Used for deduplication when two agents create elements with the same title.


        """
        if not title:
            return None
        title_lower = title.strip().lower()
        want_parent = parent or None
        # Cache holds one id per title; absent there means no match at all.

        def in_scope(summary: ElementSummary) -> bool:
            return not scoped or (
                summary.element_type == element_type
                and (summary.parent or None) == want_parent
            )

        aspect_cache = self._title_cache.get(aspect)
        if aspect_cache is not None:
            cached = aspect_cache.get(title_lower)
            if cached is None or not scoped:
                return cached
        # Cache holds one id per title; scan for one inside the scope.
        for summary in self.list_aspect(aspect):
            if summary.title.strip().lower() == title_lower and in_scope(summary):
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

    @implements("COM-3101", "COM-3101.watch_project_changes_native", silent=True)
    def _ensure_aspects_watcher(self) -> Any:
        """Start or return the native notify-crate watcher for ``aspects/``."""
        if self._aspects_watcher is not None and self._aspects_watcher.is_active():
            return self._aspects_watcher
        if not self._aspects_path.is_dir():
            return None
        try:
            import spec_editor_core
        except ImportError:
            return None
        factory = getattr(spec_editor_core, "watch_project_changes_native", None)
        if factory is None:
            return None
        try:
            resolved = str(self._aspects_path.resolve())
            watcher = factory([resolved])
            self._aspects_watcher = watcher
            self._watcher_aspects_resolved = resolved
            weakref.finalize(self, _close_watcher_ref, watcher)
            return self._aspects_watcher
        except Exception:
            return None

    @implements("COM-3101", silent=True)
    def close_watcher(self) -> None:
        """Stop the native ``aspects/`` file watcher if active."""
        watcher = getattr(self, "_aspects_watcher", None)
        self._aspects_watcher = None
        self._watcher_stamps = None
        if watcher is not None:
            try:
                watcher.close()
            except Exception:
                pass

    def _normalize_watched_aspect_path(self, raw_path: str) -> str:
        aspects_str = str(self._aspects_path)
        resolved = self._watcher_aspects_resolved
        if resolved and resolved != aspects_str and raw_path.startswith(resolved):
            return aspects_str + raw_path[len(resolved) :]
        return raw_path

    @implements("COM-3101", silent=True)
    def _fingerprint_aspects(
        self, stamps: dict[str, tuple[int, int]] | None = None
    ) -> tuple[int, int]:
        """Cheap fingerprint of the aspects tree: (md_file_count, max_mtime_ns).

        When the native notify-crate watcher (COM-3101) is active, drains
        changed/deleted events and updates cached stamps with zero directory
        walks. Falls back to an explicit ``os.scandir`` stack on the initial
        scan or after a watcher overflow.
        """
        if not self._aspects_path.is_dir():
            self._watcher_stamps = None
            return (0, 0)

        watcher = self._ensure_aspects_watcher()
        watched_stamps = getattr(self, "_watcher_stamps", None)
        if watcher is not None and watched_stamps is not None:
            events = watcher.drain()
            if not events.get("overflow"):
                for raw in events.get("deleted") or ():
                    norm = self._normalize_watched_aspect_path(raw)
                    watched_stamps.pop(norm, None)
                for raw in events.get("changed") or ():
                    norm = self._normalize_watched_aspect_path(raw)
                    name = os.path.basename(norm)
                    if not (name.endswith(".md") and not name.startswith("spec-")):
                        continue
                    try:
                        st = os.stat(norm, follow_symlinks=False)
                        if os.path.isfile(norm):
                            watched_stamps[norm] = (st.st_mtime_ns, st.st_size)
                        else:
                            watched_stamps.pop(norm, None)
                    except OSError:
                        watched_stamps.pop(norm, None)
                count = len(watched_stamps)
                max_mtime_ns = max(
                    (mtime for mtime, _ in watched_stamps.values()), default=0
                )
                if stamps is not None:
                    stamps.update(watched_stamps)
                return (count, max_mtime_ns)

        count = 0
        max_mtime_ns = 0
        scanned: dict[str, tuple[int, int]] = {}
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
                        elif entry.name.endswith(".md") and not entry.name.startswith(
                            "spec-"
                        ):
                            # "spec-*.md" is a write_element temp file (see
                            # atomic_write): indexing it would shadow the
                            # element id and force a full rebuild (COM-1296).
                            count += 1
                            st = entry.stat(follow_symlinks=False)
                            mtime_ns = st.st_mtime_ns
                            scanned[entry.path] = (mtime_ns, st.st_size)
                            if mtime_ns > max_mtime_ns:
                                max_mtime_ns = mtime_ns
                    except OSError:
                        continue
        if watcher is not None:
            self._watcher_stamps = scanned
        if stamps is not None:
            stamps.update(scanned)
        return (count, max_mtime_ns)

    def _fingerprint_reuse_ms(self) -> float:
        """SPEC_EDITOR_FINGERPRINT_REUSE_MS: env, else local.yaml, else the built-in default."""
        cached = getattr(self, "_reuse_ms", None)
        if cached is None:
            from src.config.layered_settings import walk_bound_settings

            cached = self._reuse_ms = walk_bound_settings(self._project_path)[
                "fingerprint_reuse_ms"
            ]
        return cached

    @implements("COM-1842", silent=True)  # operator 20.11 per-call, no event
    def bound_model_fingerprint(self) -> tuple[int, int]:
        """Fingerprint of the aspects tree, walked at most once per
        SPEC_EDITOR_FINGERPRINT_REUSE_MS per process: a caller arriving within
        the interval reuses the last walk. Every read-side caller asks here.


        """
        return self._coalesced_fingerprint()[0]

    @implements(
        "COM-1296",
        "COM-1842.bound_model_fingerprint",
        "COM-2694",
        "COM-2694.serve_fingerprint_waiters",
        silent=True,
    )  # operator 20.11
    def _coalesced_fingerprint(
        self,
    ) -> tuple[tuple[int, int], dict[str, tuple[int, int]]]:
        """Fingerprint and stamps of the aspects tree, one walk for many threads.

        Concurrent callers on this instance share one walk: a caller that
        waited behind a walk which started after it arrived takes that walk's
        result instead of walking the 3 000 files again. The lock covers only
        the stat walk, never a parse, so a reader waits at most one walk.
        The returned stamps dict is shared and must not be mutated.



        """
        arrived = time.monotonic_ns()
        reuse_ns = int(self._fingerprint_reuse_ms() * 1_000_000)
        # A caller arriving while a walk runs waits on the condition, never
        # on a walk lock: the first walk that ends after it arrived serves it,
        # so it waits at most that walk however many threads loop.
        with self._walk_cv:
            seen = self._walks_done
            while True:
                cached = self._last_walk
                if cached is not None and (
                    self._walks_done != seen
                    or (reuse_ns and arrived - cached[0] < reuse_ns)
                ):
                    return cached[1], cached[2]
                if not self._walking:
                    self._walking = True
                    self._walk_holder = threading.current_thread().name
                    break
                self._walk_cv.wait()
        started = time.monotonic_ns()
        stamps: dict[str, tuple[int, int]] = {}
        try:
            fingerprint = self._fingerprint_aspects(stamps=stamps)
        except BaseException:
            with self._walk_cv:
                self._walking = False
                self._walk_cv.notify_all()
            raise
        with self._walk_cv:
            self._last_walk = (started, fingerprint, stamps)
            self._walks_done += 1
            self._walking = False
            self._walk_cv.notify_all()
        return fingerprint, stamps

    @implements(
        "COM-2877",
        "COM-3020",
        "COM-3020.refresh_in_background",
        silent=True,
    )
    def refresh_in_background(self) -> None:
        """Start :meth:`refresh_if_changed` on a daemon thread and return.

        The caller never waits for a fingerprint walk or the rebuild lock and
        keeps reading the held index. Runs at most once per fingerprint reuse
        interval, and while one such refresh runs, further calls start none.
        """
        reuse_ns = int(self._fingerprint_reuse_ms() * 1_000_000)
        if reuse_ns > 0:
            last_walk = self._last_walk
            if last_walk is not None and time.monotonic_ns() - last_walk[0] < reuse_ns:
                return
        running = self._background_refresh
        if not running.acquire(blocking=False):
            return

        def refresh() -> None:
            _in_background_refresh.active = True
            try:
                self.refresh_if_changed()
            except Exception:
                logger.warning("background_refresh_failed", exc_info=True)
            finally:
                _in_background_refresh.active = False
                running.release()

        try:
            threading.Thread(target=refresh, name="model-refresh", daemon=True).start()
        except BaseException:
            running.release()
            raise

    @implements("COM-2877", silent=True)
    def held_revision(self) -> str:
        """The revision of the held index, in the form of
        :meth:`current_revision`, read without walking the aspects tree."""
        count, mtime_ns = self._last_fingerprint
        return f"{count}-{mtime_ns}"

    @implements("REQ-409", silent=True)
    def summary_generation(self) -> tuple[int, int, int, int]:
        """O(1) revision token that advances on every change to the held summary cache."""
        return (
            self._summary_version,
            getattr(self, "_native_generation", 0) or 0,
            self._last_fingerprint[0],
            self._last_fingerprint[1],
        )

    @implements(
        "COM-1136",
        "COM-1715",
        "COM-3020",
        "COM-3020.refresh_if_changed",
    )
    def refresh_if_changed(self) -> bool:
        """Rebuild the index only if the on-disk aspects tree actually changed.

        Compares a cheap fingerprint (file count + max mtime) against the
        one recorded by the last successful rebuild. Callers such as
        ``list_all_elements`` that want to "pick up disk changes from
        external tools" on every call should use this instead of an
        unconditional ``_rebuild_index()`` — it's idempotent and cheap when
        nothing changed.

        For server-owned storage (``is_storage_owner``), foreground callers
        return immediately from the held index without walking synchronously;
        foreign changes are checked only via :meth:`refresh_in_background` at
        most once per fingerprint reuse interval.

        Returns:
            True if a rebuild was performed, False if the fingerprint was
            unchanged (index left as-is) or deferred to a background refresh.

        The op/index_rebuilt event is journalled at most once a minute.
        Incremental: only files whose (mtime_ns, size) differ from the ones
        this index was built from are parsed, and only their index and
        summary/search/title cache entries are replaced; deleted files are
        dropped.
        """
        if is_storage_owner(self._project_path) and not getattr(
            _in_background_refresh, "active", False
        ):
            self.refresh_in_background()
            return False
        last = self._last_fingerprint
        fingerprint, stamps = self._coalesced_fingerprint()
        if fingerprint == last:
            logger.debug("index_refresh_skipped", count=len(self._index))
            return False
        start = time.monotonic()
        self._files_parsed = 0
        try:
            self._refresh_changed(last, fingerprint, stamps)
        finally:
            now = time.monotonic()
            last_emit = self._last_index_rebuilt_emit
            if (
                last_emit is None
                or now - last_emit >= _INDEX_REBUILT_JOURNAL_INTERVAL_S
            ):
                self._last_index_rebuilt_emit = now
                _emit_event(
                    "index_rebuilt",
                    {
                        "duration_ms": round((now - start) * 1000, 2),
                        "files_parsed": self._files_parsed,
                        "entry": _caller_entry_path(),
                    },
                    # A caller without an @implements span (a plugin helper
                    # calling shared_storage) has no element in context.
                    element_id="COM-1715",
                )
        return True

    @_counted_rebuild
    def _refresh_changed(
        self,
        last: tuple[int, int],
        fingerprint: tuple[int, int],
        stamps: dict[str, tuple[int, int]],
    ) -> None:
        # Apply only the files changed, added or gone since this index was
        # built (another writer's elements), not a full rebuild (COM-1136,
        # COM-1296). A file that would add or drop a second copy of an id
        # goes through _rebuild_index, which alone tracks duplicates (COM-410)
        # and still re-parses only changed files via the parse cache (COM-631).
        known = self._stamps
        changed = [Path(p) for p, stamp in stamps.items() if known.get(p) != stamp]
        gone = [Path(p) for p in known if p not in stamps]
        if (
            last == (-1, -1)
            or any(
                p.stem in self._index and self._aspects_path / self._index[p.stem] != p
                for p in changed
            )
            or any(p.stem in self._duplicate_paths for p in gone)
        ):
            self._rebuild_index()
            return
        self._files_parsed = self.apply_changed_files(
            changed + gone, fingerprint=fingerprint
        )

    def _record_stamp(self, path: Path) -> tuple[int, int] | None:
        spath = str(path)
        watched = getattr(self, "_watcher_stamps", None)
        try:
            st = path.stat()
        except OSError:
            self._stamps.pop(spath, None)
            if watched is not None:
                watched.pop(spath, None)
            return None
        self._stamps[spath] = stamp = (st.st_mtime_ns, st.st_size)
        if (
            watched is not None
            and path.name.endswith(".md")
            and not path.name.startswith("spec-")
        ):
            watched[spath] = stamp
        return stamp

    @implements("COM-922", note="copy-on-write: the batch is applied to copies")
    def apply_changed_files(
        self, paths: list[Path], fingerprint: tuple[int, int] | None = None
    ) -> int:
        """Re-read only ``paths`` and apply them to the index as one batch.


        of the index dicts which are then swapped in with one rebinding per
        attribute, so readers keep the previous state until the batch is
        applied. A vanished or unparsable file drops its element.

        A file whose (mtime_ns, size) matches the process-wide parse cache
        reuses that result (COM-631). Returns the number of files parsed.
        """
        with self._rebuild_lock:
            index = dict(self._index)
            summary = dict(self._summary_cache)
            search = dict(self._search_cache)
            titles = {a: dict(t) for a, t in self._title_cache.items()}
            aspects = {a: set(ids) for a, ids in self._aspect_index.items()}
            stamps = dict(self._stamps)
            by_path = {p: eid for eid, p in index.items()}
            cache_key = str(self._aspects_path.resolve())
            parse_cache = _PARSE_CACHE.setdefault(cache_key, {})
            schema_token = _schema_token(self._schema)
            parsed = 0

            def drop(element_id: str) -> None:
                index.pop(element_id, None)
                old = summary.pop(element_id, None)
                search.pop(element_id, None)
                for ids in aspects.values():
                    ids.discard(element_id)
                if old is not None:
                    for tmap in titles.values():
                        for key in [k for k, v in tmap.items() if v == element_id]:
                            del tmap[key]

            for path in paths:
                path = Path(path)
                try:
                    rel = path.relative_to(self._aspects_path)
                except ValueError:
                    continue
                old_id = by_path.pop(rel, None)
                if old_id is not None:
                    drop(old_id)
                # Stat before parsing: a change racing the parse leaves an
                # older stamp, so the next refresh picks the file up again.
                try:
                    st = path.stat()
                except OSError:
                    stamps.pop(str(path), None)
                    parse_cache.pop(path, None)
                    continue
                stamps[str(path)] = (st.st_mtime_ns, st.st_size)
                hit = parse_cache.get(path)
                if hit is not None and hit[:3] == (
                    st.st_mtime_ns,
                    st.st_size,
                    schema_token,
                ):
                    result = hit[3]
                else:
                    result = _fast_parse_file_with_base(
                        (path, self._aspects_path), schema=self._schema
                    )
                    parsed += 1
                if result is None:
                    parse_cache.pop(path, None)
                    continue
                element_id, rel_path, aspect, title, entry, search_text = result
                index[element_id] = rel_path
                summary[element_id] = entry
                search[element_id] = search_text
                by_path[rel_path] = element_id
                if title:
                    titles.setdefault(aspect, {})[title.strip().lower()] = element_id
                if aspect:
                    aspects.setdefault(aspect, set()).add(element_id)
                parse_cache[path] = (
                    st.st_mtime_ns,
                    st.st_size,
                    schema_token,
                    result,
                )

            self._index = index
            self._summary_cache = summary
            self._search_cache = search
            self._title_cache = titles
            self._aspect_index = aspects
            self._stamps = stamps
            self._last_fingerprint = (
                fingerprint if fingerprint is not None else self._fingerprint_aspects()
            )
            self._summary_version += 1
        return parsed

    @implements("REQ-003")
    @_counted_rebuild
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
                self._stamps = {}
                self._last_fingerprint = (0, 0)
                self._summary_version += 1
                return

            md_files = list(self._aspects_path.rglob("*.md"))
            # Incremental rebuild: a file whose (mtime_ns, size) and parse
            # schema are unchanged since it was last parsed reuses that
            # parse result, so a rebuild after one element write parses one
            # file instead of all of them (~1 s of CPU per rebuild per
            # process on 1400 elements). The dict/set assembly below still
            # runs over every result, exactly as before.
            # Process-wide per aspects tree: every task builds its own
            # FilesystemStorage, and a per-instance cache would re-parse the
            # whole model on each construction.
            cache_key = getattr(self, "_aspects_key", None) or str(
                self._aspects_path.resolve()
            )
            previous = _PARSE_CACHE.get(cache_key) or {}
            live_storages = (
                previous._live_storages()
                if isinstance(previous, _TreeParseView)
                else None
            )
            cache_root = Path(cache_key) if live_storages is not None else None
            schema_token = _schema_token(self._schema)
            results: list[Any] = [None] * len(md_files)
            stamps: list[tuple[int, int] | None] = [None] * len(md_files)
            to_parse: list[int] = []
            for i, md_file in enumerate(md_files):
                try:
                    st = md_file.stat()
                except OSError:
                    to_parse.append(i)
                    continue
                stamps[i] = (st.st_mtime_ns, st.st_size)
                hit = (
                    previous.get_from(md_file, live_storages, cache_root)
                    if isinstance(previous, _TreeParseView)
                    and live_storages is not None
                    else previous.get(md_file)
                )
                if hit is not None and hit[:3] == (
                    st.st_mtime_ns,
                    st.st_size,
                    schema_token,
                ):
                    results[i] = hit[3]
                else:
                    to_parse.append(i)
            # Pass (file, base_path) tuples so relative paths are computed correctly
            args = [(md_files[i], self._aspects_path) for i in to_parse]
            self._files_parsed = len(args)
            parse_with_schema = functools.partial(
                _fast_parse_file_with_base, schema=self._schema
            )
            if len(args) > 8:
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=_REBUILD_MAX_WORKERS
                ) as executor:
                    parsed = list(executor.map(parse_with_schema, args))
            else:
                parsed = [parse_with_schema(a) for a in args]
            for i, result in zip(to_parse, parsed):
                results[i] = result
            parse_cache: dict[Path, tuple[int, int, str, Any]] = {}
            for i, md_file in enumerate(md_files):
                stamp = stamps[i]
                if stamp is not None and results[i] is not None:
                    parse_cache[md_file] = (
                        stamp[0],
                        stamp[1],
                        schema_token,
                        results[i],
                    )

            new_index: dict[str, Path] = {}
            new_summary_cache: dict[str, ElementSummary] = {}
            new_search_cache: dict[str, str] = {}
            new_title_cache: dict[str, dict[str, str]] = {}
            new_aspect_index: dict[str, set[str]] = {}
            new_all_paths: dict[str, list[Path]] = {}

            for result in results:
                if result is None:
                    continue
                element_id, rel_path, aspect, title, summary, search_text = result
                new_all_paths.setdefault(element_id, []).append(rel_path)
                new_index[element_id] = rel_path
                new_summary_cache[element_id] = summary
                new_search_cache[element_id] = search_text
                if title:
                    title_lower = title.strip().lower()
                    new_title_cache.setdefault(aspect, {})[title_lower] = element_id
                if aspect:
                    new_aspect_index.setdefault(aspect, set()).add(element_id)

            # An id found in 2+ files on disk (e.g. a canonical file plus a
            # stray leftover from a pre-migration layout) — see COM-410:
            # remembered so write_element() can refuse rather than silently
            # picking whichever file this scan happened to process last.
            new_duplicate_paths = {
                eid: paths for eid, paths in new_all_paths.items() if len(paths) > 1
            }

            # Atomic swap: each attribute is rebound in a single assignment
            # (dict/set object replaced wholesale, not mutated in place), so
            # readers see either the pre-rebuild or post-rebuild snapshot.
            self._index = new_index
            self._summary_cache = new_summary_cache
            self._search_cache = new_search_cache
            self._title_cache = new_title_cache
            self._aspect_index = new_aspect_index
            self._duplicate_paths = new_duplicate_paths
            self._stamps = {
                str(md_file): stamp
                for md_file, stamp in zip(md_files, stamps)
                if stamp is not None
            }
            _PARSE_CACHE[cache_key] = parse_cache
            started = time.monotonic_ns()
            stamps: dict[str, tuple[int, int]] = {}
            self._last_fingerprint = self._fingerprint_aspects(stamps=stamps)
            self._last_walk = (started, self._last_fingerprint, stamps)
            self._summary_version += 1

            logger.debug("index_rebuilt", count=len(self._index))

    @implements("COM-2458")
    def _refuse_self_violates(self, element: Element) -> None:
        """Refuse a violates link from an element to itself."""
        from src.storage.violates import refuse_self_violates

        for entry in (element.relationships or {}).get("violates", []):
            refusal = refuse_self_violates(element.id, entry.target)
            if refusal:
                raise SelfViolatesRefusedError(element.id, refusal)

    @implements("COM-2857", "COM-2857.refuse_dependency_cycle")
    def _refuse_dependency_cycle(self, element: Element) -> None:
        """Refuse new dependency links that return to this non-source element."""
        if element.aspect == "sources":
            return
        stored = self._summary_cache.get(element.id)
        stored_targets = {
            link.target
            for link in (stored.relationships if stored else {}).get("depends_on", [])
        }
        added_targets = {
            link.target for link in (element.relationships or {}).get("depends_on", [])
        } - stored_targets
        for target in sorted(added_targets):
            paths = [[element.id, target]]
            seen: set[str] = set()
            while paths:
                path = paths.pop()
                node = path[-1]
                if node == element.id:
                    raise DependencyCycleRefusedError(path)
                if node in seen:
                    continue
                seen.add(node)
                summary = self._summary_cache.get(node)
                if summary is None or summary.aspect == "sources":
                    continue
                targets = sorted(
                    link.target for link in summary.relationships.get("depends_on", [])
                )
                paths.extend([*path, following] for following in reversed(targets))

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
        current: str | None = parent_id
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

    SIDE_EFFECT_REASONS = (
        "children-sync",
        "reference-cleanup",
        "status",
        "deploy-record",
        "approval",
    )

    def _write_reason_fields(self, status_changed: bool) -> dict[str, Any]:
        """``reason``/``caused_by`` of the running ``write_element`` call."""
        reason, caused_by = getattr(self._write_reason, "value", (None, None))
        if reason is None and status_changed:
            reason = "status"
        return {"reason": reason, "caused_by": caused_by} if reason else {}

    @implements("COM-1602")
    def write_element_side_effect(
        self, element: Element, reason: str, caused_by: str | None
    ) -> None:
        """The one write path for a modification of an existing element file
        that is a side effect: stores the new text in the ContentStore and
        emits element/changed (action updated) with a reason and caused_by.
        The before_hash is the hash of the file text just before this write.


        """
        if reason not in self.SIDE_EFFECT_REASONS:
            raise ValueError(f"unknown side-effect reason: {reason}")
        path = self._resolve_path(element.id)
        try:
            before_text: str | None = path.read_text(encoding="utf-8")
        except OSError:
            before_text = None
        with atomic_write(path, prefix="spec-", suffix=".md") as tmp_path:
            write_md_file(tmp_path, element, schema=self._schema)
            after_text = tmp_path.read_text(encoding="utf-8")
            after_hash = self._blobs.put(after_text)
        before_hash = self._blobs.put(before_text) if before_text is not None else None
        with self._rebuild_lock:
            self._cache_element(element, path)
        _emit_event(
            "element/changed",
            {
                "element_id": element.id,
                "action": "updated",
                "aspect": element.aspect,
                "element_type": element.element_type,
                "status": element.status.value,
                "before_hash": before_hash,
                "after_hash": after_hash,
                "path": str(path.relative_to(self._aspects_path)),
                "reason": reason,
                "caused_by": caused_by,
            },
            elements=[element.id],
            project_path=str(self._project_path),
        )

    @contextlib.contextmanager
    @implements("COM-2145")
    def parent_update_lock(self):
        """Hold the project lock, then the children lock, for a parent
        read-modify-write. Every write path (``_write_element_op`` ->
        ``_sync_parent_children``) takes the project lock first and the
        children lock second; taking them in this order here means a parent
        update and a child creation can never wait for each other.


        """
        with self.batch_write():
            with self._children_sync_lock:
                yield

    def _sync_parent_children(self, child_id: str, parent_id: str) -> None:
        """Add child_id to parent's children (if not already there)."""
        with self._children_sync_lock:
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
                self.write_element_side_effect(parent, "children-sync", child_id)

    def _remove_from_parent_children(self, child_id: str, parent_id: str) -> None:
        """Remove child_id from parent's children."""
        with self._children_sync_lock:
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
                self.write_element_side_effect(parent, "children-sync", child_id)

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
                    new_entries = [e for e in entries if e.target != deleted_id]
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
                element.children = [c for c in element.children if c != deleted_id]
                needs_update = True

            if needs_update and element is not None:
                self.write_element_side_effect(element, "reference-cleanup", deleted_id)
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


def has_model(project_path: Path | str) -> bool:
    """Whether ``project_path`` holds a model at all (its ``aspects/`` tree).

    A caller that reaches the model only optionally asks here first instead
    of testing the directory itself (COM-2122).
    """
    return (Path(project_path) / "aspects").is_dir()


def temp_element_files(project_path: Path | str) -> set[Path]:
    """Unfinished write-element temp files (``spec-*.md``) under the model.

    Every element write goes through
    :func:`src.storage.atomic_write.atomic_write`, which stages the bytes in
    a ``spec-*.md`` file beside the target and renames it into place; a
    process killed mid-write leaves one behind. The aspects layout is the
    storage layer's own business, so callers outside it ask here rather than
    building the path themselves (COM-2122).
    """
    root = Path(project_path) / "aspects"
    return set(root.rglob("spec-*.md")) if root.is_dir() else set()


def rebase_model_history(storage, *, caused_by=None):
    """Explicit owner repair: files win, one normal journal append lists all ids.

    The drift guard itself never calls this. No file is rewritten. Missing
    files become verified deletion tombstones; restored files start a new chain.
    Blob puts may precede a failed append and safely deduplicate on retry.
    """
    from spec_editor_core_bridge import activation, history
    from spec_editor_core_bridge.model import _index

    from src.journal import get_journal

    if not history.enabled():
        raise RuntimeError("model-history is disabled")
    activation.require_access(storage._project_path)
    journal = get_journal(storage._project_path)
    if journal is None or not storage._blobs.enabled:
        raise RuntimeError("Journal is disabled; refusing history repair")
    with storage._interprocess_lock(), storage._rebuild_lock:
        activation.require_access(storage._project_path)
        storage.refresh_if_changed()
        native = _index(storage)
        base = storage._aspects_path.resolve()
        files = native.file_hashes()
        drift = history.reader(storage._project_path).drift(files, [], True)
        if not drift:
            storage._history_drift = []
            return {"rebased": 0, "seq": None, "remaining": []}
        prepared = []
        for item in drift:
            relative = Path(item["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError("Invalid history path")
            path = base / relative
            raw = None if item["file_hash"] is None else path.read_bytes()
            if raw is not None and storage._blobs.hash_of(raw) != item["file_hash"]:
                raise RuntimeError(
                    "File changed during history repair; refresh and retry"
                )
            if raw is None and path.exists():
                raise RuntimeError("Deleted file was restored during history repair")
            before = item["last_version_hash"]
            if before is not None and not storage._blobs.exists(before):
                raise RuntimeError("Previous version text is missing; refusing repair")
            prepared.append((item, path, raw))
        activation.require_access(storage._project_path)
        from src.storage.content_store import _native_content

        after_hashes = iter(
            _native_content.put_many(
                storage._blobs,
                [raw.decode("utf-8") for _, _, raw in prepared if raw is not None],
            )
        )
        changes = []
        for item, path, raw in prepared:
            after = next(after_hashes) if raw is not None else None
            summary = storage._summary_cache.get(item["element_id"])
            changes.append(
                {
                    "element_id": item["element_id"],
                    "action": "deleted"
                    if raw is None
                    else ("created" if item["previously_deleted"] else "updated"),
                    "before_hash": item["last_version_hash"],
                    "after_hash": after,
                    "path": item["path"],
                    "status": summary.status.value if summary else item.get("status"),
                    "aspect": summary.aspect if summary else None,
                    "element_type": summary.element_type if summary else None,
                    "reason": "rebased",
                    "caused_by": caused_by,
                }
            )
        # Preflight once more before the sole append. Do not publish a stale read.
        for item, path, raw in prepared:
            if (path.read_bytes() if path.exists() else None) != raw:
                raise RuntimeError(
                    "File changed during history repair; refresh and retry"
                )
        ids = [item["element_id"] for item in changes]
        event = journal.append(
            "element/changed",
            {
                "action": "updated",
                "reason": "rebased",
                "element_ids": ids,
                "changes": changes,
                "caused_by": caused_by,
            },
            elements=ids,
        )
        storage._history_drift = history.reader(storage._project_path).drift(
            files, [], True
        )
        return {
            "rebased": len(changes),
            "seq": event.seq,
            "remaining": storage._history_drift,
            "projection_error": history.model_history_status(storage._project_path).get(
                "projection_error"
            ),
        }
