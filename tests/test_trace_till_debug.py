"""COM-572: trace_till_debug raises debug with ttl and returns run evidence."""

from __future__ import annotations

from pathlib import Path

from src.journal.store import append_op_event
from src.storage import trace_config as tc
from src.storage import trace_till_debug as ttd_mod
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.storage.trace_till_debug import raise_debug_on_failure, trace_till_debug
from src.tracing import verifies


def _seed(tmp_path: Path) -> None:
    """One failed operation of run t1 in the project op-event store (COM-571)."""
    append_op_event(
        tmp_path,
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "element_id": "COM-1",
            "operation": "run",
            "event": "run/done",
            "level": "error",
            "message": "m",
            "run_id": "t1",
            "outcome": "error",
            "payload": {"inputs": {"a": 1}, "outputs": {"b": 2}},
        },
    )


def _seed_chain(tmp_path: Path) -> None:
    """Two-step run t2 across COM-1 and COM-2 in execution order."""
    append_op_event(
        tmp_path,
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "element_id": "COM-1",
            "operation": "step_a",
            "event": "op/done",
            "level": "info",
            "message": "a",
            "run_id": "t2",
            "outcome": "ok",
            "payload": {"inputs": {"x": 10}, "outputs": {"y": 20}},
        },
    )
    append_op_event(
        tmp_path,
        {
            "ts": "2026-01-01T00:00:02+00:00",
            "element_id": "COM-2",
            "operation": "step_b",
            "event": "op/done",
            "level": "error",
            "message": "b",
            "run_id": "t2",
            "outcome": "error",
            "payload": {"inputs": {"y": 20}, "outputs": {"err": "boom"}},
        },
    )


def _make_bug(storage: FilesystemStorage, bug_id: str = "SRC-BUG-1") -> Element:
    bug = Element(
        aspect="sources",
        element_type="source",
        id=bug_id,
        title=f"Bug {bug_id}",
        status=ElementStatus.DRAFT,
    )
    storage.write_element(bug, dedupe_by_title=False)
    return bug


def _make_remark(storage: FilesystemStorage, remark_id: str = "RMK-1") -> Element:
    remark = Element(
        aspect="remarks",
        element_type="remark",
        id=remark_id,
        title="Contract drift remark",
        status=ElementStatus.DRAFT,
        attributes={"kind": "contract_drift"},
    )
    storage.write_element(remark, dedupe_by_title=False)
    return remark


@verifies("COM-572")
def test_trace_till_debug_raises_level_and_returns_evidence(tmp_path: Path) -> None:
    _seed(tmp_path)
    result = trace_till_debug(
        tmp_path, element="COM-1", host="dev", ttl=60, trace_id="t1"
    )
    assert result["operations"][0]["inputs"] == {"a": 1}
    assert result["operations"][0]["outputs"] == {"b": 2}
    assert result["chain"] == [{"element": "COM-1", "operation": "run"}]
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "debug"


@verifies("COM-572")
def test_trace_till_debug_builds_chain_from_trace_id_without_element(
    tmp_path: Path,
) -> None:
    _seed_chain(tmp_path)
    result = trace_till_debug(tmp_path, element=None, host="dev", ttl=60, trace_id="t2")
    assert result["element"] == "COM-1"
    assert result["chain"] == [
        {"element": "COM-1", "operation": "step_a"},
        {"element": "COM-2", "operation": "step_b"},
    ]
    assert len(result["operations"]) == 2
    assert result["operations"][1]["outputs"] == {"err": "boom"}
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "debug"


@verifies("COM-572")
def test_trace_till_debug_builds_chain_from_element_without_trace_id(
    tmp_path: Path,
) -> None:
    _seed_chain(tmp_path)
    result = trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=60)
    assert result["chain"] == [
        {"element": "COM-1", "operation": "step_a"},
        {"element": "COM-2", "operation": "step_b"},
    ]
    assert result["operations"] == []
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "debug"
    assert tc.get_trace(tmp_path, element="COM-2", host="dev")["level"] == "debug"


@verifies("COM-572")
def test_raise_debug_on_failure_resolves_known_host_with_ttl(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("SPEC_EDITOR_HOST", raising=False)
    storage = FilesystemStorage(tmp_path)
    known_host = Element(
        aspect="infrastructure",
        element_type="host",
        id="HOST-local",
        title="Local host",
        status=ElementStatus.REVIEWED,
    )
    storage.write_element(known_host, dedupe_by_title=False)

    result = raise_debug_on_failure(tmp_path, "COM-1", storage=storage)
    assert result["host"] == "HOST-local"
    assert result["level"] == "debug"
    assert (
        tc.get_trace(tmp_path, element="COM-1", host="HOST-local")["level"] == "debug"
    )


@verifies("COM-572")
def test_trace_till_debug_level_returns_after_ttl(tmp_path: Path) -> None:
    trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0.001)
    import time

    time.sleep(0.01)
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None


@verifies("COM-572")
def test_trace_till_debug_requires_ttl(tmp_path: Path) -> None:
    result = trace_till_debug(tmp_path, element="COM-1", host="dev", ttl=0)
    assert "error" not in result
    assert "ttl" in result["evidence_missing"]


@verifies("COM-572")
def test_trace_till_debug_undefined_host_skips_set_trace_and_attaches(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path)
    storage = FilesystemStorage(tmp_path)
    _make_bug(storage, "SRC-BUG-1")

    calls: list[dict] = []

    def spy_set_trace(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return {"level": "debug"}

    monkeypatch.setattr(ttd_mod, "set_trace", spy_set_trace)

    for bad_host in (None, "", "   "):
        result = trace_till_debug(
            tmp_path,
            element="COM-1",
            host=bad_host,
            ttl=60,
            trace_id="t1",
            storage=storage,
            attach_to="SRC-BUG-1",
        )
        assert calls == []
        assert result["level"] is None
        assert "host undefined" in result["evidence_missing"]
        assert result["attached_to"] == "SRC-BUG-1"
        assert result["operations"][0]["inputs"] == {"a": 1}

        ev = storage.read_element("SRC-BUG-1").attributes["trace_evidence"]
        assert "host undefined" in ev["evidence_missing"]
        assert ev["operations"][0]["operation"] == "run"


@verifies("COM-572")
def test_trace_till_debug_unknown_host_skips_set_trace_and_attaches(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path)
    storage = FilesystemStorage(tmp_path)
    known_host = Element(
        aspect="infrastructure",
        element_type="host",
        id="HOST-local",
        title="Local host",
        status=ElementStatus.REVIEWED,
    )
    storage.write_element(known_host, dedupe_by_title=False)
    _make_bug(storage, "SRC-BUG-2")

    calls: list[dict] = []

    def spy_set_trace(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return {"level": "debug"}

    monkeypatch.setattr(ttd_mod, "set_trace", spy_set_trace)

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="HOST-unknown",
        ttl=60,
        trace_id="t1",
        storage=storage,
        attach_to="SRC-BUG-2",
    )
    assert calls == []
    assert result["level"] is None
    assert "unknown host: HOST-unknown" in result["evidence_missing"]
    assert result["attached_to"] == "SRC-BUG-2"
    assert result["operations"][0]["inputs"] == {"a": 1}

    ev = storage.read_element("SRC-BUG-2").attributes["trace_evidence"]
    assert "unknown host: HOST-unknown" in ev["evidence_missing"]
    assert ev["chain"] == [{"element": "COM-1", "operation": "run"}]


@verifies("COM-572")
def test_trace_till_debug_unknown_trace_id_does_not_block(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path)
    storage = FilesystemStorage(tmp_path)
    _make_bug(storage, "SRC-BUG-3")

    rt_calls = 0
    orig_rt = ttd_mod.runtime_trace

    def spy_rt(*args, **kwargs):
        nonlocal rt_calls
        rt_calls += 1
        return orig_rt(*args, **kwargs)

    monkeypatch.setattr(ttd_mod, "runtime_trace", spy_rt)

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="dev",
        ttl=60,
        trace_id="nope",
        storage=storage,
        attach_to="SRC-BUG-3",
    )
    assert rt_calls == 1
    assert "error" not in result
    assert "runtime_trace" in result["evidence_missing"]
    assert result["operations"] == []
    assert result["chain"] == []
    assert result["attached_to"] == "SRC-BUG-3"

    ev = storage.read_element("SRC-BUG-3").attributes["trace_evidence"]
    assert ev["trace_id"] == "nope"
    assert ev["operations"] == []
    assert "runtime_trace" in ev["evidence_missing"]


@verifies("COM-572")
def test_trace_till_debug_set_trace_refusal_still_collects(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path)
    storage = FilesystemStorage(tmp_path)
    _make_bug(storage, "SRC-BUG-4")

    st_calls = 0
    orig_st = ttd_mod.set_trace

    def spy_st(*args, **kwargs):
        nonlocal st_calls
        st_calls += 1
        return orig_st(*args, **kwargs)

    monkeypatch.setattr(ttd_mod, "set_trace", spy_st)

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="dev",
        ttl=0,
        trace_id="t1",
        storage=storage,
        attach_to="SRC-BUG-4",
    )
    assert st_calls == 1
    assert result["level"] is None
    assert "set_trace" in result["evidence_missing"]
    assert result["operations"][0]["operation"] == "run"
    assert result["attached_to"] == "SRC-BUG-4"

    ev = storage.read_element("SRC-BUG-4").attributes["trace_evidence"]
    assert "set_trace" in ev["evidence_missing"]
    assert ev["operations"][0]["inputs"] == {"a": 1}


@verifies("COM-572")
def test_trace_till_debug_failed_reproduction_attaches_to_contract_drift(
    tmp_path: Path,
) -> None:
    storage = FilesystemStorage(tmp_path)
    _make_remark(storage, "RMK-1")

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="dev",
        ttl=60,
        trace_id=None,
        storage=storage,
        attach_to="RMK-1",
    )
    assert result["level"] == "debug"
    assert result["operations"] == []
    assert "not reproduced" in result["evidence_missing"]
    assert result["attached_to"] == "RMK-1"

    ev = storage.read_element("RMK-1").attributes["trace_evidence"]
    assert ev["trace_id"] is None
    assert ev["operations"] == []
    assert "not reproduced" in ev["evidence_missing"]


@verifies("COM-572")
def test_trace_till_debug_attach_error_does_not_block_caller(
    tmp_path: Path,
) -> None:
    _seed(tmp_path)
    storage = FilesystemStorage(tmp_path)

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="dev",
        ttl=60,
        trace_id="t1",
        storage=storage,
        attach_to="SRC-BUG-MISSING",
    )
    assert "attach_error" in result
    assert "attached_to" not in result
    assert result["operations"][0]["inputs"] == {"a": 1}


@verifies("COM-572")
def test_trace_till_debug_unified_store_attaches_trace_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    """Unified store uses query_unified_op_events without legacy DB reads and attaches evidence."""
    import sqlite3

    from src import legacy_db
    from src.journal.store import canonical_store_path

    legacy_db.install()
    store_db = canonical_store_path(tmp_path)
    store_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store_db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS hosts(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS elements(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS observation_config("
            "element INTEGER NOT NULL REFERENCES elements,"
            "host INTEGER NOT NULL REFERENCES hosts,"
            "level INTEGER NOT NULL, flag INTEGER NOT NULL, expires_ms INTEGER,"
            "PRIMARY KEY(element, host)) WITHOUT ROWID"
        )

    storage = FilesystemStorage(tmp_path)
    _make_bug(storage, "SRC-BUG-9999")

    monkeypatch.setattr(
        "src.journal.store.query_unified_op_events",
        lambda project_path, **kwargs: {
            "events": [
                {
                    "element_id": "COM-1",
                    "operation": "execute",
                    "ts": "2026-12-19T00:00:00Z",
                    "outcome": "error",
                    "payload": {"inputs": {"x": 1}, "outputs": {"ok": False}},
                }
            ],
            "next_cursor": None,
        },
    )

    result = trace_till_debug(
        tmp_path,
        element="COM-1",
        host="HOST-1",
        ttl=60.0,
        trace_id="run-unified-1",
        storage=storage,
        attach_to="SRC-BUG-9999",
    )
    assert result["attached_to"] == "SRC-BUG-9999"
    assert len(result["operations"]) == 1
    assert result["operations"][0]["inputs"] == {"x": 1}
    assert tc.get_trace(tmp_path, element="COM-1", host="HOST-1")["level"] == "debug"

    updated = storage.read_element("SRC-BUG-9999")
    ev = updated.attributes["trace_evidence"]
    assert ev["trace_id"] == "run-unified-1"
    assert ev["operations"][0]["operation"] == "execute"
