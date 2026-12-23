"""record_write under 4 concurrent writer processes."""

import multiprocessing as mp

from src.journal import store
from src.journal.continuity import journal_size, read_marker
from src.journal.writer import JournalWriter
from src.tracing import implements_module

implements_module("COM-727")


def _enable_store(project):
    # COM-906: these writers exercise a project explicitly migrated to SQLite.
    conn = store.connect(project)
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta (key, value) VALUES ('store_enabled', '1')"
    )
    conn.close()


PROCS = 4
PER_PROC = 25


def _worker(path, start, errors):
    try:
        from src.tracing import bind_from_args_or_env

        bind_from_args_or_env(path)
        start.wait()
        w = JournalWriter(path)
        for _ in range(PER_PROC):
            w.append("a/b")
    except BaseException as exc:  # noqa: BLE001
        errors.put(repr(exc))


def test_journal_continuity_concurrent(tmp_path):
    _enable_store(tmp_path)
    ctx = mp.get_context("spawn")
    start = ctx.Event()
    errors = ctx.Queue()
    procs = [
        ctx.Process(target=_worker, args=(str(tmp_path), start, errors))
        for _ in range(PROCS)
    ]
    try:
        for p in procs:
            p.start()
        start.set()
        for p in procs:
            p.join(120)
        assert all(p.exitcode == 0 for p in procs)
        assert errors.empty()
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
                p.join(5)
            if p.is_alive():
                p.kill()
                p.join(5)
        errors.close()
    assert not list((tmp_path / "runtime").glob("*.tmp"))
    count, last = journal_size(tmp_path)
    marker = read_marker(tmp_path)
    conn = store.connect(tmp_path)
    try:
        ab_count = conn.execute(
            "SELECT COUNT(*) FROM journal_events WHERE json_extract(data, '$.kind') = 'a/b'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert ab_count == PROCS * PER_PROC
    assert count >= PROCS * PER_PROC
    assert marker == {"count": count, "last_seq": last}


def test_journal_continuity_concurrent_marker_failure_keeps_write(
    tmp_path, monkeypatch
):
    """A marker failure after the event is stored does not fail the append."""
    from src.journal import continuity

    def boom(*_a, **_k):
        raise OSError("marker disk full")

    _enable_store(tmp_path)
    monkeypatch.setattr(continuity, "_write_marker", boom)
    monkeypatch.setattr(continuity, "_record_failure_logged", False)
    w = JournalWriter(str(tmp_path))
    w.append("a/b")
    w.append("a/b")
    count, last = journal_size(tmp_path)
    assert (count, last) == (2, 2)
    assert read_marker(tmp_path) is None
    assert not list((tmp_path / "runtime").glob("*.tmp"))
