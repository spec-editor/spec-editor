"""Worker spill writes must not inflate the owner's continuity marker."""

import os

from src.journal import continuity, store
from src.journal.writer import JournalWriter
from src.tracing import verifies


@verifies("REQ-376", note="COM-1146: this spill has no continuity refusal.")
def test_worker_spill_does_not_count_as_a_stored_event(tmp_path, monkeypatch):
    import src.tracing as tracing

    (tmp_path / "project.yaml").write_text("key: tst\nid: spill-runtime-test\n")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())

    monkeypatch.setattr(store, "_refused_unreplayed", [0])
    conn = store.connect(tmp_path)
    conn.execute("INSERT INTO journal_meta (key, value) VALUES ('store_enabled', '1')")
    conn.close()
    writer = JournalWriter(tmp_path)
    writer.append("task/done", {"n": 0})
    before = continuity.read_marker(tmp_path)
    with monkeypatch.context() as secondary:
        secondary.setattr(store, "journal_owner_pid", lambda p: os.getpid() + 1)
        for n in range(1, 4):
            writer.append("task/done", {"n": n})
    assert continuity.read_marker(tmp_path) == before
    assert continuity.journal_size(tmp_path) == (1, 1)
    assert continuity.journal_matches_marker(tmp_path)
    assert len(store.spill_path(tmp_path).read_text().splitlines()) == 3
    assert store.drain_journal_spill(tmp_path) == 3
    continuity.save_marker(tmp_path)
    writer.append("task/done", {"n": 4})
    assert continuity.read_marker(tmp_path) == {"count": 5, "last_seq": 5}
    events = store.load_events(tmp_path)
    assert [e.payload["n"] for e in events if e.kind == "task/done"] == list(range(5))
    assert not [e for e in events if e.kind == "journal/spill-replayed"]


def test_spill_replay_uses_an_index_instead_of_parsing_every_event(tmp_path):
    conn = store.connect(tmp_path)
    try:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM journal_events "
            "WHERE json_extract(data, '$.payload.spill_id') = ? LIMIT 1",
            ("absent-spill-id",),
        ).fetchall()
        assert any(
            "SEARCH" in row[3] and "journal_events_spill_id" in row[3] for row in plan
        )
    finally:
        conn.close()
