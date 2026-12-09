""""""

from src.journal import store
from src.journal.continuity import check_journal_continuity, read_marker, save_marker
from src.journal.models import JournalEvent
from src.tracing import implements_module, verifies

implements_module("COM-603")


@verifies("REQ-376")
def _seed(tmp_path, n):
    """Seed the active journal source (COM-556, COM-2137)."""
    for i in range(1, n + 1):
        store.append_event(
            tmp_path,
            JournalEvent(seq=i, ts="2026-10-13T00:00:00.000Z", kind="a/b"),
        )


@verifies("REQ-376")
def _truncate(tmp_path, *, keep_first=True):
    """Corrupt the store without advancing its continuity marker."""
    conn = store.connect(tmp_path, create=False)
    assert conn is not None
    try:
        conn.execute(
            "DELETE FROM journal_events WHERE seq > 1"
            if keep_first
            else "DELETE FROM journal_events WHERE seq < 3"
        )
        conn.commit()
    finally:
        conn.close()


def test_journal_continuity_on_start_passes_when_intact(tmp_path):
    _seed(tmp_path, 3)
    save_marker(tmp_path)
    assert check_journal_continuity(tmp_path)


def test_journal_continuity_on_start_fails_when_shorter(tmp_path, capsys):
    _seed(tmp_path, 3)
    save_marker(tmp_path)
    _truncate(tmp_path)
    assert read_marker(tmp_path) == {"count": 3, "last_seq": 3}
    assert not check_journal_continuity(tmp_path)
    # both values and the source are reported: as an event or, failing that, on stderr
    out = capsys.readouterr().err + "\n".join(
        e.model_dump_json() for e in store.load_events(tmp_path)
    )
    assert "continuity" in out and "last_seq" in out
