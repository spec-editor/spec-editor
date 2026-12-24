"""Read-model projections over the journal event stream, plus a keyed registry."""

from __future__ import annotations

import os
import threading
import time
from contextvars import ContextVar, Token
from pathlib import Path

from src.journal.projections.base import Projection, apply
from src.journal.projections.cache import (
    LARGE_PROJECTION_KEYS,
    ProjectionCache,
    _projection_writer,
    drop_superseded_projection_versions,
    migrate_projection_tables,
    projection_saves_allowed,
    read_projection_rows,
)
from src.journal.projections.card_details import CardDetailsProjection
from src.journal.projections.duty import DutyProjection
from src.journal.projections.element_versions import ElementVersionsProjection
from src.journal.projections.kpi_samples import KpiSamplesProjection
from src.journal.projections.run_metrics import RunMetricsProjection
from src.journal.projections.task_attribution import TaskAttributionProjection
from src.journal.projections.task_records import TaskRecordsProjection
from src.journal.reader import JournalReader, shared_reader
from src.tracing import implements, implements_module

implements_module("MOD-017")


# ── Registry ──
#
# ``skill_lifecycle`` (COM-111's skill telemetry) and ``source_threshold``
# (COM-419's held sources) are plugin-owned too: they fold delivery events.
# ``agent_stats``, ``pipeline_state`` and ``run_tree`` are plugin-owned:
# they read event kinds outside the core event set, and a plugin
# registers them via ``SpecEditorPlugin.register_projections()`` (see
# ``get_merged_projections()`` below), merged back in when such a
# plugin is installed. ``element_versions`` stays: it is a pure
# function of ``element/changed``, which core still emits. Likewise
# ``task_attribution`` stays: it is a pure function of ``task/attributed``
# (COM-095), which core emits from ``attribution.events``. So does
# ``task_records``: it folds ``run/*``, ``task/failed``, ``task/verify``,
# ``evaluation/run``, ``gate/decision`` and ``team/composed`` into one task
# record per attempt (MOD-017).

PROJECTIONS: dict[str, Projection] = {
    "duty": DutyProjection(),
    "card_details": CardDetailsProjection(),
    # "delivery_state" belongs to the plugin's delivery-board projection, so
    # this module's task-record projection is registered under its own key.
    "task_records": TaskRecordsProjection(),
    "element_versions": ElementVersionsProjection(),
    "task_attribution": TaskAttributionProjection(),
    # The class × arm cost table (COM-092), including the attribution-category
    # distribution over completed attempts (COM-217) — read live the same way
    # every other projection is, instead of only through a unit test of the
    # pure function it wraps (REQ-046).
    "run_metrics": RunMetricsProjection(),
    "kpi_samples": KpiSamplesProjection(),
}


@implements("COM-178")
class ProjectionKeyCollisionError(RuntimeError):
    """A plugin tried to register a projection key a core projection already owns.

    Core and plugin projection keys must be disjoint — a silent skip used to
    leave whichever board/reader trusted the plugin's projection quietly
    starved of its own state. Raised at startup instead, so the collision is
    caught before anything reads from the wrong projection.


    """

    def __init__(self, plugin_name: str, key: str) -> None:
        self.plugin_name = plugin_name
        self.key = key
        super().__init__(
            f"Plugin {plugin_name} registered projection key {key!r}, which is "
            "already a core projection (src.journal.projections.PROJECTIONS). "
            "Core and plugin projection keys must be disjoint — rename the "
            "plugin's projection key."
        )


class ProjectionGetError(RuntimeError):
    """Loading a projection's state (:func:`get_projection`) failed.

    Wraps whatever the cache/fold raised so a caller (``projection_get``,
    :mod:`src.mcp.journal_tools`) can propagate one well-known failure type —
    and the key it was trying to load — instead of a bare, untyped exception
    reaching the caller (which the MCP layer would otherwise report as an
    opaque string, and a UI reader would otherwise have to treat the same as
    "no data yet").
    """

    def __init__(self, key: str, cause: Exception) -> None:
        self.key = key
        super().__init__(f"Failed to load projection {key!r}: {cause}")


def get_merged_projections() -> dict[str, Projection]:
    """:data:`PROJECTIONS` plus every plugin-registered projection
    (``SpecEditorPlugin.register_projections``).

    Never mutates :data:`PROJECTIONS` itself — built fresh on every call
    (plugin discovery is itself cached, so this is cheap). A plugin key that
    collides with a core key raises :class:`ProjectionKeyCollisionError`
    (fail loud: this is a startup-time configuration error, not a runtime
    condition to route around). A plugin key that collides with another
    plugin's key is logged and skipped: first-registered plugin wins.
    """
    import logging

    from src.hooks import get_plugins

    merged: dict[str, Projection] = dict(PROJECTIONS)
    for plugin in get_plugins():
        try:
            plugin_projections = plugin.register_projections()
        except Exception:
            logging.getLogger(__name__).warning(
                "Plugin %s.register_projections() raised; skipping.",
                type(plugin).__name__,
                exc_info=True,
            )
            continue
        for key, projection in (plugin_projections or {}).items():
            if key in PROJECTIONS:
                raise ProjectionKeyCollisionError(type(plugin).__name__, key)
            if key in merged:
                logging.getLogger(__name__).warning(
                    "Plugin %s registered projection key %r, already "
                    "registered by another plugin; skipping.",
                    type(plugin).__name__,
                    key,
                )
                continue
            merged[key] = projection
    return merged


#: Sweep-scoped projections built once at sweep start and shared by every rule (COM-2526).
_SWEEP_PROJECTIONS: ContextVar[dict[tuple[str, str], dict] | None] = ContextVar(
    "sweep_projections", default=None
)


@implements("COM-2526")
def bind_sweep_projection(
    project_path: str | Path, key: str, state: dict
) -> Token[dict[tuple[str, str], dict] | None]:
    """Bind ``state`` for ``(project_path, key)`` in the current context so
    every rule and helper in a sweep shares the state built once at start."""
    current = dict(_SWEEP_PROJECTIONS.get() or {})
    current[(str(Path(project_path).resolve()), key)] = state
    return _SWEEP_PROJECTIONS.set(current)


@implements("COM-2526")
def unbind_sweep_projection(token: Token[dict[tuple[str, str], dict] | None]) -> None:
    """Restore the previous sweep projection binding."""
    _SWEEP_PROJECTIONS.reset(token)


@implements("COM-3236", "COM-3236.query_remote_projection", silent=True)
def query_remote_projection(
    project_path: str | Path,
    key: str,
    *,
    section: str | None = None,
    row_keys: list[str] | None = None,
    committed: bool = False,
) -> dict | None:
    """Query a cached projection from a running ``se-server`` without opening local SQLite.

    Returns the projection state dict when ``se-server`` is running for ``project_path``
    and holds a cached snapshot for ``key``; returns ``None`` for the owning server process,
    when no ``se-server`` is running, or when the projection is not yet cached remotely.
    """
    from src.journal import store
    from src.storage.filesystem import is_storage_owner

    if is_storage_owner(project_path):
        return None
    args: dict[str, object] = {"key": key, "committed": committed}
    if section is not None:
        args["section"] = section
    if row_keys is not None:
        args["row_keys"] = list(row_keys)
    try:
        reply = store._post_system_command(project_path, "projection_query", args)
    except Exception:
        return None
    if not isinstance(reply, dict):
        return None
    value = reply.get("value")
    if (
        isinstance(value, dict)
        and value.get("found") is True
        and isinstance(value.get("state"), dict)
    ):
        return value["state"]
    return None


@implements(
    "COM-2221",
    "REQ-399",
    "COM-2690",
    "COM-2526",
    "COM-3236",
    note="display reads bypass folding and native writer paths.; read a projection, folding missing events only in memory.; ):",
)
def get_projection(
    project_path: str | Path,
    key: str,
    *,
    section: str | None = None,
    row_keys: list[str] | None = None,
    committed: bool = False,
) -> dict:
    """

    ``key`` may be a core key (:data:`PROJECTIONS`) or a plugin-registered
    one (see :func:`get_merged_projections`).

    Raises:
        KeyError: ``key`` is not a known projection key.
        ProjectionGetError: the cache/fold failed while loading ``key``'s state.

    With ``section`` and ``row_keys`` a large projection answers
    ``{section: {row_key: row}}`` for those rows only (
    from its indexed rows alone while it is up to date, otherwise from the
    in-memory fold of the missing events. With ``committed`` the last committed state
    is returned as it is, without folding newer events or taking a writer lock.


    """
    try:
        projection = get_merged_projections()[key]
    except KeyError:
        raise KeyError(f"Unknown projection key: {key!r}") from None

    query: tuple[str, list[str]] | None = (
        (section, row_keys)
        if section is not None and row_keys is not None and key in LARGE_PROJECTION_KEYS
        else None
    )

    def _answer(state: dict) -> dict:
        # A journal head past the stored rows must not widen a row query.
        if query is None:
            return state
        name, wanted = query
        rows = state.get(name) or {}
        return {name: {k: rows[k] for k in wanted if k in rows}}

    if not committed:
        bound = _SWEEP_PROJECTIONS.get()
        if bound is not None:
            shared = bound.get((str(Path(project_path).resolve()), key))
            if shared is not None:
                return _answer(shared)

    remote_state = query_remote_projection(
        project_path,
        key,
        section=section if query is not None else None,
        row_keys=row_keys if query is not None else None,
        committed=committed,
    )
    if remote_state is not None:
        return _answer(remote_state)

    if committed:
        try:
            return ProjectionCache(project_path).committed(projection)
        except Exception as exc:
            raise ProjectionGetError(key, exc) from exc

    if query is not None:
        stored = ProjectionCache(project_path).stored_last_seq(key)
        if stored and shared_reader(project_path).last_seq() <= stored:
            return {section: read_projection_rows(project_path, key, *query)}

    if key == "element_versions":
        try:
            from spec_editor_core_bridge import history
        except ImportError:
            history = None
        if history is not None and history.enabled():
            try:
                return _answer(history.compatibility_state(project_path))
            except Exception as exc:
                raise ProjectionGetError(key, exc) from exc

    cache = ProjectionCache(project_path)
    reader = shared_reader(project_path)
    try:
        state = cache.read_projection_in_memory(projection, reader)
    except Exception as exc:
        raise ProjectionGetError(key, exc) from exc
    report_slow_projection_read(
        project_path,
        key,
        int(cache.last_restore.get("tail_events", 0) or 0),
        float(cache.last_restore.get("fold_ms", 0.0) or 0.0),
    )
    return _answer(state)


#: Scheduling constants, not operator configuration. No ceiling prevents backoff.
WRITER_PERIOD_MIN_S = 0.5
WRITER_PERIOD_SAVE_FACTOR = 4.0
_measured_save_s = 0.0
_sweep_backoff_s = 0.0
_warm_sweep_bound_s = 0.0
_WRITERS: dict[str, tuple[threading.Thread, threading.Event]] = {}
_WRITERS_LOCK = threading.Lock()


@implements(
    "COM-2690",
    note="the writer period follows its measured save cost and sweep contention.; derive the period from measured saves and back off",
)
def projection_writer_period_s() -> float:
    """
    when a sweep waits longer than the release check's warm_sweep_s bound."""
    return max(
        WRITER_PERIOD_MIN_S,
        _measured_save_s * WRITER_PERIOD_SAVE_FACTOR,
        _sweep_backoff_s,
    )


@implements("COM-2690", note="grow the period until writer contention fits the")
def report_projection_writer_wait(wait_s: float) -> None:
    """
    release check's measured bound; absent a measurement, allow no added wait."""
    global _sweep_backoff_s
    if wait_s > _warm_sweep_bound_s:
        _sweep_backoff_s = 2 * max(projection_writer_period_s(), wait_s)


@implements(
    "COM-2725",
    "COM-2690",
    "COM-2760",
    note="journal one ``projection/slow-read`` event, naming; distinguish processes with the same role.",
)
def report_slow_projection_read(
    project_path: str | Path, key: str, tail_events: int, fold_ms: float
) -> bool:
    """
    the reading process's role and pid, when a read folded a tail that took longer than
    the writer period allows. True when it was journaled."""
    if tail_events <= 0 or fold_ms / 1000 <= projection_writer_period_s():
        return False
    try:
        from src.journal.store import process_role
        from src.tracing import emit_op_event

        emit_op_event(
            "projection/slow-read",
            "warning",
            f"projection {key} read folded {tail_events} events in {fold_ms} ms",
            {
                "projection": key,
                "tail_events": tail_events,
                "fold_ms": fold_ms,
                "role": process_role(),
                "pid": os.getpid(),
            },
            project_path=str(project_path),
            element_id="COM-2690",
            delivery=True,
            operation="projection/slow-read",
            outcome="slow",
        )
    except Exception:
        return False
    return True


@implements(
    "COM-2690",
    "COM-2721",
    note="use the release check's own bound, without another; build lagging card rows after saving stale projections",
)
def _write_stale_projections(project_path: str | Path, *, large: bool = True) -> int:
    """One writer round: save every projection whose stored state is behind
    the journal (the large ones too unless ``large`` is false). Returns how
    many were saved."""
    global _measured_save_s, _warm_sweep_bound_s
    if not projection_saves_allowed():
        return 0
    # Operator hotfix 24.11 (SRC-BUG-1861), put back after a rewrite of this function dropped
    # it: a green stand runs this code on the live journal database. Its writer replaced every
    # row of the large projections there, so the live server's next save could not write a
    # delta and replaced every row too (journal write lock held up to 65 s, sweeps of
    # 100-207 s). A green copy saves no projection; its reads fold the tail in memory.
    # Remove with the product fix of COM-2733.
    if os.environ.get("SPEC_EDITOR_COPY") == "green":
        return 0
    saved = 0
    save_s = 0.0
    head = shared_reader(project_path).last_seq()
    # tolerance setting or a dependency on the delivery plugin.
    for event in shared_reader(project_path).window(
        kinds=["delivery/server-release-checked"]
    ):
        bound = (event.payload.get("bound") or {}).get("warm_sweep_s")
        if isinstance(bound, (int, float)):
            _warm_sweep_bound_s = max(0.0, float(bound))
    for key in get_merged_projections():
        if not large and key in LARGE_PROJECTION_KEYS:
            continue
        stored = ProjectionCache(project_path).stored_last_seq(key) or 0
        if stored >= head:
            continue
        try:
            # The gate yields to passes in other threads between projections.
            # Waiting for a sweep is not counted as the writer's own save cost.
            with _projection_writer():
                started = time.perf_counter()
                save_projection(project_path, key)
                save_s += time.perf_counter() - started
        except Exception:
            continue
        saved += 1
    _measured_save_s = max(_measured_save_s, save_s)
    if large:
        try:
            from src.journal.projections import card_rows

            card_rows.build_card_rows(project_path)
        except Exception:
            pass
    return saved


@implements(
    "COM-2690",
    note="run_projection_writer: the one saver, outside sweep and duty pass.; save stale projections, then wait one",
)
def run_projection_writer(
    project_path: str | Path, stop: threading.Event | None = None, *, once: bool = False
) -> None:
    """
    derived period. ``once`` runs a single round."""
    stop = stop or threading.Event()
    while not stop.is_set():
        _write_stale_projections(project_path)
        if once:
            return
        stop.wait(projection_writer_period_s())


@implements("COM-2690", note="start exactly one writer thread per served project.")
def start_projection_writer(
    project_path: str | Path,
) -> tuple[threading.Thread, threading.Event]:
    """"""
    resolved = str(Path(project_path).resolve())
    with _WRITERS_LOCK:
        existing = _WRITERS.get(resolved)
        if existing is not None and existing[0].is_alive():
            return existing
        stop = threading.Event()
        thread = threading.Thread(
            target=run_projection_writer,
            args=(project_path, stop),
            name="projection-writer",
            daemon=True,
        )
        _WRITERS[resolved] = (thread, stop)
        thread.start()
        return thread, stop


@implements("COM-2724", note="save every stored projection at the journal head, so")
def restore_to_journal_head(project_path: str | Path, *, large: bool = True) -> int:
    """
    the next start folds only the events written since. Returns how many
    projections were saved.

    The server's start-up calls it with ``large=False``: the large
    projections' save runs after the server reaches running (the writer
    thread's first round), never before the first engine sweep (COM-2724).

    A round journals its own incidents while it saves (one
    ``projection/missing-slot`` per projection without a stored state,
    COM-2734), past the cursors it already saved. A second round folds them,
    and journals no incident of its own, so every stored cursor ends at the
    journal head and the next restore folds nothing."""
    saved = _write_stale_projections(project_path, large=large)
    if saved:
        saved += _write_stale_projections(project_path, large=large)
    return saved


@implements("COM-2690")
def save_projection(project_path: str | Path, key: str) -> dict:
    """The projection writer: fold the missing events and save the projection.

    Uses the same serialized writer as warm-up, rebuilds and consolidation;
    refused inside the engine sweep and the duty pass.

    Raises:
        KeyError: ``key`` is not a known projection key.
        ProjectionGetError: the fold or the save failed.
    """
    try:
        projection = get_merged_projections()[key]
    except KeyError:
        raise KeyError(f"Unknown projection key: {key!r}") from None
    try:
        return ProjectionCache(project_path).get(
            projection, shared_reader(project_path), save=True
        )
    except Exception as exc:
        raise ProjectionGetError(key, exc) from exc


@implements("COM-2133")
def rebuild_projection_tables(project_path: str | Path, key: str) -> dict:
    """Rebuild the named projection's state from the journal in one command.

    Folds every journal event from the first one into a blank state, stores it
    as the kept state and returns it.

    Raises:
        KeyError: ``key`` is not a known projection key.
        ProjectionGetError: the fold failed.


    """
    try:
        projection = get_merged_projections()[key]
    except KeyError:
        raise KeyError(f"Unknown projection key: {key!r}") from None
    try:
        return ProjectionCache(project_path).rebuild(
            projection, JournalReader(project_path)
        )
    except Exception as exc:
        raise ProjectionGetError(key, exc) from exc


#: How long a slow-built (>= SLOW_BUILD_S) loaded projection is reused after the seq moves.
SCREEN_PROJECTION_MIN_AGE_S = 5.0


#: Default bound (seconds) a projection load waits for a locked store.
DEFAULT_LOAD_LOCK_WAIT_S = 30.0
#: Setting that overrides the bound; ``0`` fails at the first lock.
LOAD_LOCK_WAIT_ENV = "SPEC_EDITOR_PROJECTION_LOCK_WAIT_S"
_LOAD_LOCK_RETRY_S = 0.05


def _load_lock_wait_s() -> float:
    try:
        return max(0.0, float(os.environ[LOAD_LOCK_WAIT_ENV]))
    except (KeyError, ValueError):
        return DEFAULT_LOAD_LOCK_WAIT_S


@implements("COM-2306")
def _journal_lock_holder(project_path: str | Path, key: str, waited: float) -> None:
    """Journal the writer holding the store's write lock: its transaction and duration."""
    from src.journal import store

    store.journal_lock_holder(store.db_path(project_path), f"projection {key}", waited)


@implements("COM-2247")
def load_projection_with_lock_wait(project_path: str | Path, key: str) -> dict:
    """:func:`get_projection`, retried while the store reports «database is locked».

    Waits at most the configured bound (:data:`LOAD_LOCK_WAIT_ENV`); a still-locked
    store then raises :class:`ProjectionGetError` naming the time waited. Any
    other error is raised at once, unretried.


    """
    bound = _load_lock_wait_s()
    started = time.monotonic()
    while True:
        try:
            return get_projection(project_path, key)
        except ProjectionGetError as exc:
            if "database is locked" not in str(exc).lower():
                raise
            waited = time.monotonic() - started
            if waited >= bound:
                _journal_lock_holder(project_path, key, waited)
                err = ProjectionGetError(
                    key,
                    RuntimeError(
                        f"database is locked; waited {waited:.1f}s (bound {bound:g}s)"
                    ),
                )
                raise err from exc
        time.sleep(_LOAD_LOCK_RETRY_S)


@implements("COM-378")
def load_projection(project_path: str | Path, key: str) -> dict:
    """:func:`get_projection`, memoized in-process until the journal's seq moves.

    The one loaded copy of a projection that every aggregating reader shares
    — ``economy_get``, ``pool_records_get``, ``agent_health`` and
    ``projection_get`` — so a page that fires them together loads each
    projection once, not once per tool. The returned state is shared:
    treat it as read-only. Raises what :func:`get_projection` raises (a
    failure is not memoized).


    """
    from src.journal.seq_cache import cached_by_seq

    def _build() -> dict:
        state = get_projection(project_path, key)
        # COM-975: a rebuilt projection is long-lived — freeze it out of the GC.
        from src.mcp import gc_maintain

        if gc_maintain._callback_installed:
            gc_maintain.freeze()
        return state

    # SRC-BUG-732: a slow fold stays valid for a few seconds while the sweep
    # moves the seq, so a screen call never refolds behind a sweep cycle.
    return cached_by_seq(
        project_path, f"projection:{key}", _build, min_age_s=SCREEN_PROJECTION_MIN_AGE_S
    )


__all__ = [
    "PROJECTIONS",
    "Projection",
    "apply",
    "ProjectionCache",
    "LARGE_PROJECTION_KEYS",
    "drop_superseded_projection_versions",
    "migrate_projection_tables",
    "read_projection_rows",
    "ProjectionGetError",
    "ProjectionKeyCollisionError",
    "get_merged_projections",
    "query_remote_projection",
    "get_projection",
    "save_projection",
    "run_projection_writer",
    "start_projection_writer",
    "projection_writer_period_s",
    "report_slow_projection_read",
    "restore_to_journal_head",
    "rebuild_projection_tables",
    "load_projection",
    "load_projection_with_lock_wait",
    "TaskRecordsProjection",
    "ElementVersionsProjection",
    "TaskAttributionProjection",
    "RunMetricsProjection",
]
