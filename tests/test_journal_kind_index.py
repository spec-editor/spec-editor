""""""

import sqlite3
from datetime import UTC, datetime, timedelta

from src.config.project_runtime_paths import project_runtime_dir
from src.journal import store
from src.journal.models import JournalEvent
from src.tracing import implements_module

implements_module(
    "COM-1833",
    note="the journal store creates journal_events_kind on the live journal and the archive.",
)


_SELECT = "SELECT seq FROM journal_events WHERE json_extract(data, '$.kind') = 't/k'"


def _indexes(conn):
    return {r[1] for r in conn.execute("PRAGMA index_list(journal_events)")}


def test_journal_kind_index(tmp_path, monkeypatch):
    from src import tracing

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    for hours in (60, 1):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts=(datetime.now(UTC) - timedelta(hours=hours)).isoformat(),
                kind="t/k",
                payload={},
            ),
        )
    live = store.connect(tmp_path)
    assert "journal_events_kind" in _indexes(live)
    plan = " ".join(str(r) for r in live.execute("EXPLAIN QUERY PLAN " + _SELECT))
    assert "journal_events_kind" in plan

    monkeypatch.setattr(store, "JOURNAL_HOT_MAX_BYTES", 1)
    assert store._archive_journal_events(tmp_path) >= 1
    archive = project_runtime_dir(tmp_path) / "journal_archive.db"
    arch = sqlite3.connect(archive)
    before = arch.execute(
        "SELECT sql FROM sqlite_master WHERE name='journal_events_kind'"
    ).fetchall()
    assert "journal_events_kind" in _indexes(arch)
    plan = " ".join(str(r) for r in arch.execute("EXPLAIN QUERY PLAN " + _SELECT))
    assert "journal_events_kind" in plan

    store._archive_journal_events(tmp_path)  # second run changes nothing
    after = arch.execute(
        "SELECT sql FROM sqlite_master WHERE name='journal_events_kind'"
    ).fetchall()
    assert before == after and len(after) == 1
    arch.close()
