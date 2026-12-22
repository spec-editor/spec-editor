"""Indexed first-creation timestamps, including events moved to the archive."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from src.tracing import implements_module
from src.utils.timeutil import to_utc

implements_module("COM-1731.report", "COM-1860")


_CREATED_WHERE = (
    "json_extract(data, '$.kind') = 'element/changed' "
    "AND json_extract(data, '$.payload.action') = 'created'"
)
CREATED_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS journal_events_created "
    "ON journal_events (json_extract(data, '$.payload.element_id'), seq, ts) "
    f"WHERE {_CREATED_WHERE}"
)
FIRST_CREATED_SQL = (
    "SELECT seq, ts FROM journal_events INDEXED BY journal_events_created "
    f"WHERE {_CREATED_WHERE} "
    "AND json_extract(data, '$.payload.element_id') = ? ORDER BY seq LIMIT 1"
)


def first_created_times(
    project_path: str | Path, element_ids: Iterable[str]
) -> dict[str, datetime]:
    """One indexed row per element and store, ordered by journal sequence.

    The partial index is maintained by SQLite on writes and archives. Ensuring
    it here also covers an archive made before this index was introduced.
    No event history is decoded or folded by the report.
    """
    from src.journal import store
    from src.legacy_db import LegacyDatabaseReadError
    from src.tracing import drain_op_events

    wanted = set(element_ids)
    if not wanted:
        return {}
    drain_op_events()
    first: dict[str, tuple[int, datetime]] = {}
    live = store.db_path(project_path)
    legacy_blocked = False
    for path in (live.with_name("journal_archive.db"), live):
        if not path.is_file():
            continue
        try:
            conn = store.open_journal_connection(path)
        except LegacyDatabaseReadError:
            legacy_blocked = True
            break
        try:
            conn.execute(CREATED_INDEX_SQL)
            for element_id in wanted:
                row = conn.execute(FIRST_CREATED_SQL, (element_id,)).fetchone()
                if row is not None and (
                    element_id not in first or row[0] < first[element_id][0]
                ):
                    first[element_id] = (
                        row[0],
                        to_utc(datetime.fromisoformat(row[1].replace("Z", "+00:00"))),
                    )
        finally:
            conn.close()
    if legacy_blocked:
        from src.journal.reader import JournalReader

        reader = JournalReader(Path(project_path))
        for element_id in wanted:
            for event in reader.iter_events(
                kinds=["element/changed"], element=element_id
            ):
                if (event.payload or {}).get("action") == "created":
                    if element_id not in first or event.seq < first[element_id][0]:
                        first[element_id] = (
                            event.seq,
                            to_utc(
                                datetime.fromisoformat(
                                    event.ts.replace("Z", "+00:00")
                                )
                            ),
                        )
                    break
    # Deferred writes are readable in this process before the writer stores them.
    for event in list(store._pending.get(store._pending_key(project_path), ())):
        pending_id = event.payload.get("element_id")
        if (
            event.kind == "element/changed"
            and event.payload.get("action") == "created"
            and pending_id in wanted
            and pending_id not in first
        ):
            first[pending_id] = (
                event.seq,
                to_utc(datetime.fromisoformat(event.ts.replace("Z", "+00:00"))),
            )
    return {element_id: value[1] for element_id, value in first.items()}
