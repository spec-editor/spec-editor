"""COM-2153: evaluate the invariants declared on operations, without a language model.

An invariant (COM-2152) sits in the ``invariants`` list of an operation of the guarded
element: ``name``, ``predicate`` (the name of a predicate registered here, or passed by
a plugin) and ``expected`` (``no offending ids``). Evaluating one runs its predicate over
the model and the journal. A predicate returns the offending ids; any returned id breaches
the invariant and yields exactly one finding naming all of them. An invariant that cannot be
evaluated (unknown predicate, unreadable expectation, a predicate that raises) is returned as
an error, never as satisfied; the hourly validation reports it through COM-2041.







"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.journal.reader import JournalReader
from src.journal.store import connect_op_store
from src.storage.models import Element
from src.tracing import implements, implements_module

implements_module(
    "COM-2153",
    "COM-2153.evaluate_invariants",
    "COM-2154",
    "COM-2154.check_parent_lists_child",
    "COM-2155",
    "COM-2155.check_write_has_event",
)


Predicate = Callable[[Path, "list[Element]", datetime], "list[str]"]

WINDOW = timedelta(hours=1)
WRITE_LIMIT_MS = 30_000.0
_EXPECTED_NONE = frozenset({"none", "no offending ids", "empty", "[]", "0"})
_EVENT_SLACK = timedelta(seconds=5)


@implements("COM-2154.check_parent_lists_child")
def check_parent_lists_child(
    project_path: Path, elements: list[Element], now: datetime
) -> list[str]:
    """Ids of the elements whose parent exists but does not list them in its children."""
    by_id = {e.id: e for e in elements}
    return sorted(
        e.id
        for e in elements
        if e.parent
        and e.parent in by_id
        and e.id not in (by_id[e.parent].children or [])
    )


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


@implements("COM-2155.check_write_has_event")
def check_write_has_event(
    project_path: Path, elements: list[Element], now: datetime
) -> list[str]:
    """Ids of the elements whose file changed within the window with no element/changed event
    at or after that change.


    """
    from src.storage.filesystem import shared_storage

    since = now - WINDOW
    changed: dict[str, datetime] = {}
    root = shared_storage(project_path)._aspects_path
    for path in root.rglob("*.md"):
        if "_deleted" in path.relative_to(root).parts:
            continue
        mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        if mtime >= since:
            changed[path.stem] = mtime
    if not changed:
        return []
    last_event: dict[str, datetime] = {}
    for event in JournalReader(project_path).iter_events(
        kinds=["element/changed"], since_ts=(since - _EVENT_SLACK).isoformat()
    ):
        at = _ts(event.ts)
        for element_id in event.elements:
            if element_id in changed and at > last_event.get(
                element_id, at - timedelta(days=1)
            ):
                last_event[element_id] = at
    return sorted(
        element_id
        for element_id, mtime in changed.items()
        if element_id not in last_event or last_event[element_id] < mtime - _EVENT_SLACK
    )


@implements("COM-1296")
def check_write_over_30s(
    project_path: Path, elements: list[Element], now: datetime
) -> list[str]:
    """Ids of the elements with a write_element operation longer than 30 s within the window."""
    from src.journal.store import is_unified_store, query_unified_op_events

    since_iso = (now - WINDOW).isoformat()
    if is_unified_store(project_path):
        res = query_unified_op_events(
            project_path,
            operation="write_element",
            since=since_iso,
            limit=2000,
        )
        return sorted(
            {
                str(ev["element_id"])
                for ev in res.get("events", [])
                if ev.get("element_id")
                and ev.get("duration_ms") is not None
                and float(ev["duration_ms"]) > WRITE_LIMIT_MS
            }
        )

    conn = connect_op_store(project_path, create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT DISTINCT element_id FROM op_events "
            "WHERE operation = 'write_element' AND duration_ms > ? AND ts >= ?",
            [WRITE_LIMIT_MS, since_iso],
        ).fetchall()
    finally:
        conn.close()
    return sorted(str(row[0]) for row in rows if row[0])


PREDICATES: dict[str, Predicate] = {
    "check_parent_lists_child": check_parent_lists_child,
    "check_write_has_event": check_write_has_event,
    "check_write_over_30s": check_write_over_30s,
}


def declared_invariants(elements: list[Element]) -> list[tuple[str, str, Any]]:
    """(guarded element id, operation name, invariant record) for every declared invariant."""
    found: list[tuple[str, str, Any]] = []
    for element in elements:
        operations = (element.attributes or {}).get("operations")
        for op in operations if isinstance(operations, list) else []:
            invariants = op.get("invariants") if isinstance(op, Mapping) else None
            for record in invariants if isinstance(invariants, list) else []:
                found.append((element.id, str(op.get("name") or "?"), record))
    return found


@implements("COM-2153.evaluate_invariants")
def evaluate_invariants(
    project_path: str | Path,
    elements: list[Element] | None = None,
    *,
    predicates: Mapping[str, Callable[..., list[str]]] | None = None,
    now: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Evaluate every declared invariant; no model call.

    Returns ``{"findings": [...], "errors": [...]}``: one finding per breached invariant
    (``element``, ``invariant``, ``predicate``, ``offending`` with all ids) and one error per
    invariant that could not be evaluated (``element``, ``invariant``, ``cause``).


    """
    root = Path(project_path)
    when = (now or datetime.now(UTC)).astimezone(UTC)
    if elements is None:
        from src.storage.filesystem import shared_storage

        storage = shared_storage(root)
        elements = [storage.read_element(s.id) for s in storage.list_all()]
    registry = {**PREDICATES, **(predicates or {})}
    findings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    cache: dict[str, list[str]] = {}
    for element_id, op_name, record in declared_invariants(elements):
        record = record if isinstance(record, Mapping) else {}
        name = str(record.get("name") or "").strip() or "?"
        predicate_name = str(record.get("predicate") or "").strip()

        def fail(cause: str) -> None:
            errors.append(
                {
                    "element": element_id,
                    "operation": op_name,
                    "invariant": name,
                    "cause": cause,
                }
            )

        if str(record.get("expected") or "").strip().lower() not in _EXPECTED_NONE:
            fail(
                f"expected result {record.get('expected')!r} is not 'no offending ids'"
            )
            continue
        predicate = registry.get(predicate_name)
        if predicate is None:
            fail(f"predicate {predicate_name!r} is not known")
            continue
        try:
            if predicate_name not in cache:
                cache[predicate_name] = [
                    str(i) for i in predicate(root, elements, when)
                ]
        except Exception as exc:
            fail(f"predicate {predicate_name} failed: {type(exc).__name__}: {exc}")
            continue
        if cache[predicate_name]:
            findings.append(
                {
                    "element": element_id,
                    "operation": op_name,
                    "invariant": name,
                    "predicate": predicate_name,
                    "offending": list(cache[predicate_name]),
                }
            )
    return {"findings": findings, "errors": errors}
