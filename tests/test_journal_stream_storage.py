"""COM-556/COM-602: storage follows the migration state; jsonl is an export after it."""

from __future__ import annotations

from pathlib import Path

from src.config.project_runtime_paths import project_runtime_dir
from src.journal.reader import JournalReader
from src.journal.store import db_path, export_jsonl, is_enabled, migrate_journal_store
from src.journal.writer import JournalWriter
from src.tracing import verifies


def _migrated(tmp_path: Path) -> None:
    w = JournalWriter(tmp_path)
    w.append("run/start", {}, ts="2026-01-05T00:00:00Z")
    w.append("run/end", {}, ts="2026-02-05T00:00:00Z")
    assert migrate_journal_store(tmp_path)["enabled"] is True


def test_journal_store_switch_requires_migration(tmp_path: Path) -> None:
    import json

    from src.journal.models import JournalEvent

    # COM-556/COM-602: seed an unmigrated file explicitly; the current
    # writer has just one write path, the event store.
    journal = tmp_path / "journal"
    journal.mkdir()
    event = JournalEvent(seq=1, ts="2026-01-05T00:00:00Z", kind="run/start")
    (journal / "2026-01-05.jsonl").write_text(
        json.dumps(event.model_dump(mode="json")) + "\n"
    )
    assert not is_enabled(tmp_path)
    assert JournalReader(tmp_path).last_seq() == 0
    migrate_journal_store(tmp_path)
    assert is_enabled(tmp_path)
    before = (tmp_path / "journal" / "2026-01-05.jsonl").read_text()
    ev = JournalWriter(tmp_path).append("run/end", {}, ts="2026-01-06T00:00:00Z")
    assert (tmp_path / "journal" / "2026-01-05.jsonl").read_text() == before
    assert [e.seq for e in JournalReader(tmp_path).iter_events()] == [1, 2, ev.seq]


def test_migrate_journal_store_idempotent(tmp_path: Path) -> None:
    _migrated(tmp_path)
    n = len(list(JournalReader(tmp_path).iter_events()))
    assert migrate_journal_store(tmp_path)["enabled"] is True
    assert len(list(JournalReader(tmp_path).iter_events())) == n


@verifies("COM-602.migrate_journal_store")
def test_migrate_journal_store_merges_own_rows(tmp_path: Path) -> None:
    """COM-602#AC-2: jsonl seq 100…199 + 20 own store rows (10 twins, 10 newer)."""
    import json

    from src.journal.models import JournalEvent
    from src.journal.store import connect

    jsonl = [
        JournalEvent(
            seq=100 + i,
            ts=f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z",
            kind="run/x",
            payload={"i": i},
        )
        for i in range(100)
    ]
    assert [e.seq for e in jsonl] == list(range(100, 200))
    (tmp_path / "journal").mkdir()
    (tmp_path / "journal" / "2026-01-01.jsonl").write_text(
        "".join(json.dumps(e.model_dump(mode="json")) + "\n" for e in jsonl)
    )
    # Own store rows seq 1…20: 1…10 twin jsonl seq 190…199, 11…20 were written after the switch.
    twins = [e.model_copy(update={"seq": i + 1}) for i, e in enumerate(jsonl[-10:])]
    newer = [
        JournalEvent(
            seq=11 + i, ts=f"2026-02-01T00:00:{i:02d}Z", kind="run/y", payload={"i": i}
        )
        for i in range(10)
    ]
    conn = connect(tmp_path)
    for e in twins + newer:
        conn.execute(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            (e.seq, e.ts, json.dumps(e.model_dump(mode="json"))),
        )
    conn.close()
    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "engine_cursor.json").write_text('{"seq": 15}')
    (rt / "engine_fired_keys.json").write_text('{"k": 5}')

    assert migrate_journal_store(tmp_path)["enabled"] is True

    conn = connect(tmp_path)
    (enabled,) = conn.execute(
        "SELECT value FROM journal_meta WHERE key = 'store_enabled'"
    ).fetchone()
    rows = conn.execute("SELECT seq, ts, data FROM journal_events").fetchall()
    conn.close()
    assert enabled == "1"
    history = [r for r in rows if json.loads(r[2])["kind"] != "journal/store_migrated"]
    # The jsonl history up to seq 199 plus the 10 newer rows: 100 + 10 rows, last seq 199 + 10.
    assert len(history) == len(jsonl) + 10
    assert max(seq for seq, _, _ in history) == 199 + 10
    assert sorted(seq for seq, _, _ in history) == list(range(100, 199 + 10 + 1))
    assert len(rows) == len(history) + 1  # + journal/store_migrated marker
    # No twin row remains as a separate row: every jsonl payload occurs exactly once.
    x_payloads = [
        json.loads(d)["payload"]["i"]
        for _, _, d in history
        if json.loads(d)["kind"] == "run/x"
    ]
    assert sorted(x_payloads) == list(range(100))
    assert not any(seq <= 20 for seq, _, _ in rows)
    # seqs strictly increase in ts order; the newer rows follow the last jsonl seq.
    by_ts = [seq for seq, _, _ in sorted(rows, key=lambda r: (r[1], r[0]))]
    assert all(a < b for a, b in zip(by_ts, by_ts[1:]))
    assert sorted(
        seq for seq, _, d in rows if json.loads(d)["kind"] == "run/y"
    ) == list(range(200, 210))
    # Engine cursor (old 15 = 5th newer row) and fired-keys (old 5 = twin of jsonl 194) renumbered.
    assert json.loads((rt / "engine_cursor.json").read_text())["seq"] == 199 + 5
    assert json.loads((rt / "engine_fired_keys.json").read_text()) == {"k": 194}

    n = len(list(JournalReader(tmp_path).iter_events()))
    migrate_journal_store(tmp_path)
    assert len(list(JournalReader(tmp_path).iter_events())) == n


def test_migrate_journal_store_199_jsonl_10_store_rows(bound_project: Path) -> None:
    tmp_path = bound_project
    """COM-602: 199 jsonl events (seq 1…199) + 10 own store rows written after the switch.

    @implements COM-602.migrate_journal_store
    """
    import json

    from src.journal.models import JournalEvent
    from src.journal.store import connect

    jsonl = [
        JournalEvent(
            seq=i + 1,
            ts=f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z",
            kind="run/x",
            payload={"i": i},
        )
        for i in range(199)
    ]
    (tmp_path / "journal").mkdir()
    (tmp_path / "journal" / "2026-01-01.jsonl").write_text(
        "".join(json.dumps(e.model_dump(mode="json")) + "\n" for e in jsonl)
    )
    conn = connect(tmp_path)
    for i in range(10):
        e = JournalEvent(
            seq=i + 1, ts=f"2026-02-01T00:00:{i:02d}Z", kind="run/y", payload={"i": i}
        )
        conn.execute(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            (e.seq, e.ts, json.dumps(e.model_dump(mode="json"))),
        )
    conn.close()

    assert migrate_journal_store(tmp_path)["enabled"] is True
    conn = connect(tmp_path)
    rows = conn.execute("SELECT seq, data FROM journal_events").fetchall()
    conn.close()
    history = [
        (s, json.loads(d))
        for s, d in rows
        if json.loads(d)["kind"] != "journal/store_migrated"
    ]
    assert sorted(s for s, _ in history) == list(range(1, 210))
    assert sorted(s for s, d in history if d["kind"] == "run/y") == list(
        range(200, 210)
    )
    assert sorted(
        d["payload"]["i"] for _, d in history if d["kind"] == "run/x"
    ) == list(range(199))

    n = len(list(JournalReader(tmp_path).iter_events()))
    migrate_journal_store(tmp_path)
    assert len(list(JournalReader(tmp_path).iter_events())) == n


def test_journal_stream_storage_readers_use_store_not_jsonl(tmp_path: Path) -> None:
    _migrated(tmp_path)
    assert db_path(tmp_path).is_file()
    assert JournalReader(tmp_path).last_seq() >= 2


def test_journal_stream_storage_jsonl_is_export(tmp_path: Path) -> None:
    _migrated(tmp_path)
    files = export_jsonl(tmp_path)
    assert [p.name for p in files][:2] == ["2026-01-05.jsonl", "2026-02-05.jsonl"]
    last = JournalReader(tmp_path).last_seq()
    files[0].write_text("garbage\n")
    assert JournalReader(tmp_path).last_seq() == last


@verifies("COM-842")
def test_migrate_op_events_unifies_old_rows(tmp_path: Path) -> None:
    """"""
    import sqlite3

    from src.journal.store import migrate_op_events, op_db_path

    # A separate project: the bound one already holds a current op_events table.
    project = tmp_path / "old"
    db = op_db_path(project)
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE op_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
        "element_id TEXT NOT NULL, operation TEXT, event TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO op_events (ts, element_id, operation, event) VALUES (?, ?, ?, ?)",
        [
            ("2026-01-01T00:00:00+00:00", "REQ-003", "", "op/finished"),
            ("2026-01-01T00:00:01+00:00", "COM-1", "MOD-1.f", "op/finished"),
        ],
    )
    conn.commit()
    conn.close()

    result = migrate_op_events(project)
    assert result["archived"] == 1
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT seq, level, message, host FROM op_events").fetchall()
    assert rows == [(2, "info", "op/finished", "default")]
    conn.close()
    arch = sqlite3.connect(db.with_name("events_archive.db"))
    assert arch.execute("SELECT seq FROM op_events").fetchall() == [(1,)]
    arch.close()
    assert not any(migrate_op_events(project).values())
