"""Card projections as indexed SQLite tables, written in the event's transaction.

Task records, element versions and card details of one element are rows keyed
by ``element_id``, ``plan_id`` and ``task_id``. :func:`apply_event` runs inside
the transaction that appends the event, so an event and its rows commit (or
roll back) together; :func:`read_slice` answers ``load_card`` with queries by
key and parses no projection JSON file.


"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements, implements_module

implements_module("COM-2127")
implements_module("COM-2721")
implements_module("COM-2723")


SEQ_KEY = "card_rows_seq"

DDL = (
    "CREATE TABLE IF NOT EXISTS card_task_rows (task_id TEXT NOT NULL, "
    "attempt TEXT NOT NULL, plan_id TEXT NOT NULL, last_ts TEXT NOT NULL, "
    "attempt_ts TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (task_id, attempt))",
    "CREATE INDEX IF NOT EXISTS card_task_rows_plan ON card_task_rows (plan_id)",
    "CREATE TABLE IF NOT EXISTS card_element_rows (element_id TEXT NOT NULL, "
    "kind TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL, "
    "PRIMARY KEY (element_id, kind, seq))",
    "CREATE TABLE IF NOT EXISTS card_plan_rows (plan_id TEXT NOT NULL, "
    "task_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (plan_id, task_id))",
)


_CARD_DETAIL_KINDS = frozenset(
    {"plan/applied", "task/verify", "evaluation/run", "gate/decision"}
)
_ELEMENT_VERSION_KIND = "element/changed"
_HELPERS: tuple[Any, ...] | None = None


def _card_helpers() -> tuple[Any, ...]:
    global _HELPERS
    if _HELPERS is None:
        from src.journal.projections.card_details import CardDetailsProjection
        from src.journal.projections.element_versions import ElementVersionsProjection
        from src.task_data.task_collector import (
            _NOT_TASK_ATTEMPT_KINDS,
            collects,
            record_from_event,
        )
        from src.task_data.task_record import TaskRecord, merge_records

        _HELPERS = (
            collects,
            _NOT_TASK_ATTEMPT_KINDS,
            record_from_event,
            TaskRecord,
            merge_records,
            CardDetailsProjection,
            ElementVersionsProjection,
        )
    return _HELPERS


def _affects_card_rows(event: JournalEvent) -> bool:
    """True when ``event`` can write to any ``card_*`` table."""
    kind = event.kind
    if kind == _ELEMENT_VERSION_KIND or kind in _CARD_DETAIL_KINDS:
        return True
    collects, not_task_attempt_kinds, *_ = _card_helpers()
    if collects(kind) and kind not in not_task_attempt_kinds:
        payload = event.payload
        return bool(payload.get("task_id")) and payload.get("attempt") is not None
    return False


def ensure_tables(conn: sqlite3.Connection) -> None:
    for statement in DDL:
        conn.execute(statement)


def applied_seq(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT value FROM journal_meta WHERE key = ?", (SEQ_KEY,)
    ).fetchone()
    return int(row[0]) if row else 0


def apply_event(conn: sqlite3.Connection, event: JournalEvent) -> None:
    """Write the rows ``event`` adds; call inside the append transaction."""
    if not _affects_card_rows(event):
        return
    (
        collects,
        not_task_attempt_kinds,
        record_from_event,
        TaskRecord,
        merge_records,
        CardDetailsProjection,
        ElementVersionsProjection,
    ) = _card_helpers()

    kind = event.kind
    if collects(kind) and kind not in not_task_attempt_kinds:
        record = record_from_event(event)
        if record is not None:
            attempt = str(record.attempt)
            stored = conn.execute(
                "SELECT data FROM card_task_rows WHERE task_id = ? AND attempt = ?",
                (record.task_id, attempt),
            ).fetchone()
            if stored is not None:
                record = merge_records(
                    TaskRecord.model_validate_json(stored[0]), record
                )
            conn.execute(
                "INSERT OR REPLACE INTO card_task_rows VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.task_id,
                    attempt,
                    record.task_id.partition("::")[0],
                    event.ts,
                    event.ts,
                    json.dumps(record.model_dump(by_alias=True, mode="json")),
                ),
            )

    if kind in _CARD_DETAIL_KINDS:
        details = CardDetailsProjection()
        facts = details.fold(details.initial(), event)
        for plan_id, tasks in facts["plans"].items():
            conn.execute("DELETE FROM card_plan_rows WHERE plan_id = ?", (plan_id,))
            conn.executemany(
                "INSERT INTO card_plan_rows VALUES (?, ?, ?)",
                [(plan_id, tid, json.dumps(fact)) for tid, fact in tasks.items()],
            )
        for element_id, entry in facts["elements"].items():
            conn.execute(
                "INSERT OR REPLACE INTO card_element_rows VALUES (?, 'details', 0, ?)",
                (element_id, json.dumps(_merged_details(conn, element_id, entry))),
            )

    if kind == _ELEMENT_VERSION_KIND:
        versions = ElementVersionsProjection()
        folded = versions.fold(versions.initial(), event)
        for element_id, entry in folded["elements"].items():
            for version in entry["versions"]:
                conn.execute(
                    "INSERT OR REPLACE INTO card_element_rows VALUES (?, 'version', ?, ?)",
                    (element_id, event.seq, json.dumps(version)),
                )


_DEFAULT_APPLY_EVENT = apply_event


def _merged_details(
    conn: sqlite3.Connection, element_id: str, entry: dict[str, Any]
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT data FROM card_element_rows "
        "WHERE element_id = ? AND kind = 'details' AND seq = 0",
        (element_id,),
    ).fetchone()
    merged = json.loads(row[0]) if row else {}
    merged.update(entry)
    return merged


def apply_in_transaction(conn: sqlite3.Connection, event: JournalEvent) -> None:
    """:func:`apply_event` under a savepoint; a failure leaves the rows behind.

    The event itself is never refused for its rows: on failure the applied
    sequence stops advancing and readers fall back to the folded projections.
    """
    if applied_seq(conn) != event.seq - 1:
        return
    if apply_event is _DEFAULT_APPLY_EVENT and not _affects_card_rows(event):
        conn.execute(
            "INSERT OR REPLACE INTO journal_meta (key, value) VALUES (?, ?)",
            (SEQ_KEY, str(event.seq)),
        )
        return
    conn.execute("SAVEPOINT card_rows")
    try:
        apply_event(conn, event)
        conn.execute(
            "INSERT OR REPLACE INTO journal_meta (key, value) VALUES (?, ?)",
            (SEQ_KEY, str(event.seq)),
        )
        conn.execute("RELEASE card_rows")
    except Exception:
        conn.execute("ROLLBACK TO card_rows")
        conn.execute("RELEASE card_rows")


@contextmanager
def _short_write(conn: sqlite3.Connection) -> Iterator[None]:
    """One short write transaction; the journal write lock is free after it."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _set_seq(conn: sqlite3.Connection, seq: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta (key, value) VALUES (?, ?)",
        (SEQ_KEY, str(seq)),
    )


def _stored_state(
    conn: sqlite3.Connection, key: str, *, load_sections: bool = True
) -> tuple[int, dict[str, Any]]:
    """``(last_seq, small state)`` of a stored projection; ``(0, {})`` if absent."""
    row = conn.execute(
        "SELECT data FROM projection_rows WHERE key = ? AND section = '' "
        "AND row_key = ''",
        (key,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT data FROM journal_projections WHERE slot = ?", (key,)
        ).fetchone()
    if row is None:
        return 0, {}
    record = json.loads(row[0])
    state = dict(record.get("state") or {})
    if load_sections:
        # A large projection keeps its mappings as rows; the meta row names them.
        for section in record.get("sections") or ():
            state[section] = {
                row_key: json.loads(data)
                for row_key, data in conn.execute(
                    "SELECT row_key, data FROM projection_rows "
                    "WHERE key = ? AND section = ?",
                    (key, section),
                )
            }
    return int(record.get("last_seq") or 0), state


def _row_batches(
    conn: sqlite3.Connection, key: str, section: str, batch: int
) -> Iterator[list[tuple[str, str]]]:
    """``(row_key, data)`` of one stored section, ``batch`` rows at a time."""
    after = None
    while True:
        rows = conn.execute(
            "SELECT row_key, data FROM projection_rows WHERE key = ? AND section = ? "
            "AND row_key > ? ORDER BY row_key LIMIT ?",
            (key, section, after if after is not None else "", batch),
        ).fetchall()
        if not rows:
            return
        yield rows
        after = rows[-1][0]


def _copy_stored_rows(conn: sqlite3.Connection, batch: int) -> int:
    """Copy the stored projections into the card tables; return the seq they cover.

    Each batch of stored rows is its own write transaction. The covered seq is
    the oldest ``last_seq`` of the three projections, so the events after it
    are replayed by :func:`_follow_events`; ``0`` when one is not stored.
    """
    versions_seq, _ = _stored_state(conn, "element_versions", load_sections=False)
    records_seq, _ = _stored_state(conn, "task_records", load_sections=False)
    details_seq, details = _stored_state(conn, "card_details")
    covered = min(versions_seq, records_seq, details_seq)
    with _short_write(conn):
        for table in ("card_task_rows", "card_element_rows", "card_plan_rows"):
            conn.execute(f"DELETE FROM {table}")
    if not covered:
        return 0
    for rows in _row_batches(conn, "element_versions", "elements", batch):
        with _short_write(conn):
            for element_id, data in rows:
                for version in json.loads(data).get("versions", ()):
                    conn.execute(
                        "INSERT OR REPLACE INTO card_element_rows "
                        "VALUES (?, 'version', ?, ?)",
                        (element_id, version["seq"], json.dumps(version)),
                    )
    attempt_ts = details.get("attempt_ts", {})
    for rows in _row_batches(conn, "task_records", "task_records", batch):
        with _short_write(conn):
            for task_id, data in rows:
                last = conn.execute(
                    "SELECT data FROM projection_rows WHERE key = 'task_records' "
                    "AND section = 'task_last_ts' AND row_key = ?",
                    (task_id,),
                ).fetchone()
                for attempt, record in json.loads(data).get("attempts", {}).items():
                    ts = attempt_ts.get(task_id, {}).get(attempt) or (
                        json.loads(last[0]) if last else ""
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO card_task_rows "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            task_id,
                            attempt,
                            task_id.partition("::")[0],
                            json.loads(last[0]) if last else ts,
                            ts,
                            json.dumps(record),
                        ),
                    )
    items = [("plan", k, v) for k, v in details.get("plans", {}).items()] + [
        ("element", k, v) for k, v in details.get("elements", {}).items()
    ]
    for start in range(0, len(items), batch):
        with _short_write(conn):
            for kind, key, value in items[start : start + batch]:
                if kind == "plan":
                    conn.executemany(
                        "INSERT OR REPLACE INTO card_plan_rows VALUES (?, ?, ?)",
                        [(key, tid, json.dumps(f)) for tid, f in value.items()],
                    )
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO card_element_rows "
                        "VALUES (?, 'details', 0, ?)",
                        (key, json.dumps(value)),
                    )
    with _short_write(conn):
        _set_seq(conn, covered)
    return covered


def _follow_events(conn: sqlite3.Connection, batch: int) -> None:
    """Apply the events after ``applied_seq`` ``batch`` at a time, one transaction each."""
    while True:
        with _short_write(conn):
            applied = applied_seq(conn)
            events = conn.execute(
                "SELECT seq, data FROM journal_events WHERE seq > ? "
                "ORDER BY seq LIMIT ?",
                (applied, batch),
            ).fetchall()
            for seq, data in events:
                event = JournalEvent.model_validate_json(data).model_copy(
                    update={"seq": seq}
                )
                apply_event(conn, event)
            if events:
                _set_seq(conn, events[-1][0])
        if len(events) < batch:
            return


@implements("COM-2721")
def build_card_rows(project_path: str | Path, batch: int = 200) -> int:
    """Build the card rows of a store with existing events; return ``applied_seq``.

    When ``card_rows_seq`` is behind the journal head, the rows are built from
    the stored ``projection_rows`` and the events after them, in short batches
    (one write transaction each, the journal write lock free between batches).
    At the head each next event is applied by :func:`apply_in_transaction`.
    """
    from src.journal import store

    conn = store.projection_connect(project_path, create=False)
    if conn is None:
        return 0
    try:
        (head,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()
        if applied_seq(conn) == head:
            return head
        if applied_seq(conn) == 0:
            _copy_stored_rows(conn, batch)
        _follow_events(conn, batch)
        return applied_seq(conn)
    finally:
        conn.close()


LAG_FINDING_SECONDS = 60.0
_LAG_FINDING_KEY = "card-rows-lag"
_lag_since: dict[str, float] = {}


@implements("COM-2723")
def report_card_rows_lag(
    project_path: str | Path, now: float | None = None
) -> str | None:
    """Raise one finding while ``card_rows_seq`` stays behind the journal head.

    The lag must last over :data:`LAG_FINDING_SECONDS` before a finding is
    raised; a repeated check while it lasts raises no second one. When the rows
    catch up the finding is closed. Returns the id of the open finding, if any.
    """
    import time

    from src.agents.questions import QuestionList
    from src.journal import store
    from src.tracing import emit_op_event

    project = str(project_path)
    now = time.monotonic() if now is None else now
    conn = store.projection_connect(project_path, create=False)
    if conn is None:
        return None
    try:
        (head,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM journal_events"
        ).fetchone()
        applied = applied_seq(conn)
    finally:
        conn.close()

    questions = QuestionList(Path(project_path))
    open_finding = next(
        (
            q
            for q in questions.list_open()
            if q.context.get("finding_key") == _LAG_FINDING_KEY
        ),
        None,
    )
    if applied >= head:
        _lag_since.pop(project, None)
        if open_finding is not None:
            questions.close_obsolete(open_finding.id, "card rows caught up")
        return None
    since = _lag_since.setdefault(project, now)
    if open_finding is not None:
        return open_finding.id
    if now - since <= LAG_FINDING_SECONDS:
        return None
    evidence = {
        "card_rows_seq": applied,
        "journal_head": head,
        "lag_seconds": now - since,
    }
    question = questions.ask(
        "devops",
        "Card rows lag behind the journal head: the keyed card path is idle",
        ["run build_card_rows", "inspect the journal writer"],
        audience="team",
        category="technical",
        source="COM-2723",
        context={"kind": "card_rows_lag", "finding_key": _LAG_FINDING_KEY, **evidence},
        rule="COM-2723",
        boundary="Diagnose why card_rows_seq is behind the journal head",
    )
    emit_op_event(
        "duty/finding",
        "warning",
        "card_rows_seq behind the journal head",
        {
            "check": _LAG_FINDING_KEY,
            "subject": project,
            "evidence": evidence,
            "question_id": question.id,
        },
        element_id="COM-2723",
        operation="report_card_rows_lag",
        project_path=project,
        telemetry=True,
        batched=True,
    )
    return question.id


def read_slice(
    conn: sqlite3.Connection, element_id: str, plan_id: str | None
) -> dict[str, Any]:
    """The rows of ``element_id`` and ``plan_id``, each read by its key."""
    versions = [
        json.loads(r[0])
        for r in conn.execute(
            "SELECT data FROM card_element_rows "
            "WHERE element_id = ? AND kind = 'version' ORDER BY seq",
            (element_id,),
        )
    ]
    row = conn.execute(
        "SELECT data FROM card_element_rows "
        "WHERE element_id = ? AND kind = 'details' AND seq = 0",
        (element_id,),
    ).fetchone()
    facts = {
        r[0]: json.loads(r[1])
        for r in conn.execute(
            "SELECT task_id, data FROM card_plan_rows WHERE plan_id = ?", (plan_id,)
        )
    }
    tasks = [
        (r[0], r[1], r[2], r[3], json.loads(r[4]))
        for r in conn.execute(
            "SELECT task_id, attempt, last_ts, attempt_ts, data "
            "FROM card_task_rows WHERE plan_id = ? ORDER BY task_id, attempt",
            (plan_id,),
        )
    ]
    return {
        "versions": versions,
        "element_details": json.loads(row[0]) if row else {},
        "facts": facts,
        "tasks": tasks,
    }
