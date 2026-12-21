import sqlite3

from src.runtime_stores import check_release_stores
from src.tracing import verifies


@verifies("COM-2588.report_store_refused")
def test_store_refused_incident(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_refused_incident"""
    from src import runtime_stores
    from src.journal.reader import JournalReader
    from src.journal.store import append_op_event

    refused = _make(tmp_path, "runtime/op_events.db", 2)
    before = refused.read_bytes()
    runtime_stores._verified.clear()

    record = {
        "element_id": "COM-2588",
        "operation": "report_store_refused",
        "event": "probe",
        "level": "info",
        "message": "probe",
    }
    append_op_event(tmp_path, record)
    append_op_event(tmp_path, record)

    incidents = [
        e
        for e in JournalReader(tmp_path).iter_events(kinds=["delivery/incident"])
        if (e.payload or {}).get("signature") == "store-refused:op_events.db"
    ]
    assert len(incidents) == 1
    assert incidents[0].payload["source"] == "COM-2588"
    assert "op_events.db" in incidents[0].payload["summary"]
    assert refused.read_bytes() == before


def _make(root, rel, version):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (1)")
    con.execute(f"PRAGMA user_version = {version}")
    con.commit()
    con.close()
    return path


def test_release_check_refused_store(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k release_check_refused_store"""
    _make(tmp_path, "runtime/events.db", 0)
    _make(tmp_path, "runtime/op_events.db", 1)
    validation = _make(tmp_path, ".spec-editor/validation-requests.sqlite3", 7)

    failures = check_release_stores(tmp_path)
    assert len(failures) == 1
    assert "validation-requests.sqlite3" in failures[0]

    seen = []

    def opener(copy, version):
        seen.append(sqlite3.connect(copy).execute("PRAGMA user_version").fetchone()[0])
        return None

    assert check_release_stores(tmp_path, opener) == []
    assert sorted(seen) == [0, 1, 7]
    con = sqlite3.connect(validation)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 7
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 1
    con.close()


def test_release_check_skips_legacy_dbs_when_migrated(tmp_path):
    """After native migration, retired events.db/op_events.db must not be opened."""
    from src import legacy_db

    legacy_db.install()
    _make(tmp_path, "runtime/events.db", 0)
    _make(tmp_path, "runtime/op_events.db", 1)
    _make(tmp_path, ".spec-editor/validation-requests.sqlite3", 1)
    (tmp_path / "runtime/tracestorage").mkdir(parents=True, exist_ok=True)
    (tmp_path / "runtime/tracestorage/events.sqlite").write_bytes(b"migrated")

    assert check_release_stores(tmp_path) == []

    (tmp_path / ".spec-editor/validation-requests.sqlite3").unlink()
    _make(tmp_path, ".spec-editor/validation-requests.sqlite3", 9)
    failures = check_release_stores(tmp_path)
    assert len(failures) == 1
    assert "validation-requests.sqlite3" in failures[0]


@verifies("COM-2040.recreate_validation_store")
def test_store_version_zero_adopted(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_version_zero_adopted"""
    import pytest

    from src import runtime_stores
    from src.runtime_stores import StoreVersionError, ensure_store_version

    # tmp_path is the bound project: keep the stores where the process's journal does not write
    op = tmp_path / "stores" / "runtime" / "op_events.db"
    op.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(op)
    con.execute("CREATE TABLE op_events (seq INTEGER PRIMARY KEY, kind TEXT)")
    con.executemany("INSERT INTO op_events (kind) VALUES (?)", [("a",), ("b",)])
    con.commit()
    con.close()

    runtime_stores._verified.clear()
    assert ensure_store_version(op, 1) is None
    con = sqlite3.connect(op)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 1
    # the process may append its own op events to the adopted store; the old rows stay
    rows = con.execute(
        "SELECT seq, kind FROM op_events WHERE seq <= 2 ORDER BY seq"
    ).fetchall()
    assert rows == [(1, "a"), (2, "b")]
    con.close()

    refused = _make(tmp_path, "other/runtime/op_events.db", 2)
    before = refused.read_bytes()
    with pytest.raises(StoreVersionError) as err:
        ensure_store_version(refused, 1)
    assert (
        str(refused) in str(err.value)
        and "2" in str(err.value)
        and "1" in str(err.value)
    )
    assert refused.read_bytes() == before


@verifies("COM-2040.recreate_validation_store")
def test_store_missing_created(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_missing_created"""
    from src import runtime_stores
    from src.mcp.validation_requests import recreate_validation_store
    from src.runtime_stores import OP_STORE_VERSION, ensure_store_version

    runtime_stores._verified.clear()
    # tmp_path is the bound project: keep the stores where the process's journal does not write
    validation = tmp_path / "stores" / ".spec-editor" / "validation-requests.sqlite3"
    recreate_validation_store(validation)
    op = tmp_path / "stores" / "runtime" / "op_events.db"
    ensure_store_version(op, OP_STORE_VERSION)
    for path, version in (
        (validation, runtime_stores.VALIDATION_STORE_VERSION),
        (op, OP_STORE_VERSION),
    ):
        con = sqlite3.connect(path)
        assert con.execute("PRAGMA user_version").fetchone()[0] == version
        assert con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        con.close()


@verifies("COM-2040.recreate_validation_store")
def test_store_current_unchanged(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_current_unchanged"""
    from src import runtime_stores
    from src.runtime_stores import ensure_store_version

    path = _make(tmp_path, "runtime/op_events.db", 1)
    before = path.read_bytes()
    runtime_stores._verified.clear()
    ensure_store_version(path, 1)
    assert path.read_bytes() == before


@verifies("COM-2040.recreate_validation_store")
def test_store_mismatch_refused(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_mismatch_refused"""
    import os

    import pytest

    from src import runtime_stores
    from src.runtime_stores import StoreVersionError, ensure_store_version

    path = _make(tmp_path, ".spec-editor/validation-requests.sqlite3", 3)
    before = path.read_bytes()
    runtime_stores._verified.clear()
    with pytest.raises(StoreVersionError) as err:
        ensure_store_version(path, 1)
    message = str(err.value)
    assert "validation-requests.sqlite3" in message
    assert "3" in message and "1" in message
    assert str(os.getpid()) in message
    assert path.read_bytes() == before


@verifies("COM-2588.report_store_refused")
def test_store_refused_open_incident(tmp_path):
    """@implements python -m pytest -q -rA tests/test_runtime_stores.py -k store_refused_open_incident"""
    import pytest

    from src import runtime_stores
    from src.journal.reader import JournalReader
    from src.runtime_stores import StoreVersionError, ensure_store_version

    path = _make(tmp_path, ".spec-editor/validation-requests.sqlite3", 3)
    before = path.read_bytes()
    runtime_stores._verified.clear()
    for _ in range(2):
        with pytest.raises(StoreVersionError):
            ensure_store_version(path, 1)

    incidents = [
        e
        for e in JournalReader(tmp_path).iter_events(kinds=["delivery/incident"])
        if (e.payload or {}).get("signature")
        == "store-refused:validation-requests.sqlite3"
    ]
    assert len(incidents) == 1
    assert incidents[0].payload["source"] == "COM-2588"
    assert "validation-requests.sqlite3" in incidents[0].payload["summary"]
    assert path.read_bytes() == before
