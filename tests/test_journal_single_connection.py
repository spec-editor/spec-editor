"""COM-964: one sqlite connection per process and thread, mmap_size=0."""

import sqlite3
import threading

import pytest

from src.journal import store
from src.tracing import verifies


def test_journal_store_connection_per_thread_and_mmap_off(tmp_path):
    a = store.connect(tmp_path)
    b = store.connect(tmp_path)
    assert a is b
    assert a.execute("PRAGMA mmap_size").fetchone()[0] == 0
    a.close()
    assert store.connect(tmp_path) is a  # close() keeps the shared handle
    other = []

    def in_thread():
        c = store.connect(tmp_path)
        other.append(
            (c, store.connect(tmp_path), c.execute("PRAGMA mmap_size").fetchone()[0])
        )

    t = threading.Thread(target=in_thread)
    t.start()
    t.join()
    first, second, mmap = other[0]
    assert first is second and first is not a
    assert mmap == 0


@verifies("COM-964")
def test_journal_store_dead_thread_connection_closed(tmp_path):
    """"""
    store.connect(tmp_path)
    before = store.journal_connection_counts()
    holder = []

    def in_thread():
        holder.append(store.connect(tmp_path))

    t = threading.Thread(target=in_thread)
    t.start()
    t.join()
    assert store.journal_connection_counts()["open"] == before["open"]
    assert store.journal_connection_counts()["threads"] == before["threads"]
    try:
        holder[0].execute("SELECT 1")
    except Exception as exc:
        assert "closed" in str(exc).lower()
    else:
        raise AssertionError("dead thread's connection was not closed")


@verifies("COM-2765")
def test_sweep_closes_unlinked_connection(tmp_path):
    """@implements python -m pytest -q tests/test_journal_single_connection.py -k sweep_closes_unlinked_connection

    COM-2765.close_removed_file_connections: the sweep closes a live thread's
    connections to a removed and to a replaced file; that thread asks for
    neither path again.
    """
    paths = {name: tmp_path / f"{name}.db" for name in ("removed", "replaced", "kept")}
    held: dict[str, sqlite3.Connection] = {}
    opened, release = threading.Event(), threading.Event()

    def owner():
        for name, path in paths.items():
            held[name] = store.open_journal_connection(path)
            held[name].execute("CREATE TABLE t (x)")
        opened.set()
        release.wait(30)

    thread = threading.Thread(target=owner)
    thread.start()
    try:
        assert opened.wait(30)
        paths["removed"].unlink()
        successor = tmp_path / "successor.db"
        successor.write_bytes(b"")
        successor.replace(paths["replaced"])

        # A connection in the middle of a call is not closed underneath it ...
        entered, finish = threading.Event(), threading.Event()

        def hold_lock():
            with held["removed"]._journal_lock:
                entered.set()
                finish.wait(30)

        busy = threading.Thread(target=hold_lock)
        busy.start()
        try:
            assert entered.wait(30)
            store.connect(tmp_path / "other")  # the regular sweep, from this thread
            assert not held["removed"]._journal_closed
            assert held["replaced"]._journal_closed
        finally:
            finish.set()
            busy.join(30)

        # ... the next sweep closes it.
        store.journal_connection_counts()
        assert thread.is_alive()
        for name in ("removed", "replaced"):
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                held[name].execute("SELECT 1")
            held[name].close()  # the owner's own cleanup stays harmless
        assert held["kept"].execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
    finally:
        release.set()
        thread.join(30)
