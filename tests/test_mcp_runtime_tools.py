"""Tests for the event-store-backed MCP tools: query_runtime,
summarize_runtime, trace_run, set_trace, get_trace
(src/mcp/runtime_tools.py, wired into src/mcp/server.py).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.journal.store import append_op_event
from src.mcp import runtime_tools as rt
from src.tracing import verifies
from tests.test_e2e_trace_level_live import (  # noqa: F401 - `server` is a fixture
    ELEMENT,
    _call,
    _wait_for_events,
    server,
)


def _ev(project: Path, element: str, op: str, run: str, n: int, **kw) -> None:
    append_op_event(
        project,
        {
            "ts": f"2026-01-01T00:00:{n:02d}+00:00",
            "element_id": element,
            "operation": op,
            "event": f"{op}/done",
            "level": kw.pop("level", "info"),
            "message": "m",
            "run_id": run,
            "outcome": kw.pop("outcome", "ok"),
            **kw,
        },
    )


class _Held:
    """A storage the process already holds: only the summaries' parents matter."""

    def __init__(self, parents: dict[str, str | None]) -> None:
        self._parents = parents

    def list_all(self) -> list:
        return [SimpleNamespace(id=i, parent=p) for i, p in self._parents.items()]


def _hold(project: Path, parents: dict[str, str | None]) -> None:
    from src.storage import filesystem as fs

    fs._shared_storage_cache[str(project.resolve())] = _Held(parents)  # type: ignore[assignment]


@pytest.fixture(autouse=True)
def _drop_held_trees():
    from src.storage import filesystem as fs

    before = set(fs._shared_storage_cache)
    yield
    for key in set(fs._shared_storage_cache) - before:
        fs._shared_storage_cache.pop(key, None)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A queried project apart from the bound one: binding a test journals its
    own operation events (the COM-2789 registry guard) into the bound store."""
    path = tmp_path / "queried"
    path.mkdir()
    return path


def _model(project: Path) -> None:
    _hold(project, {"MOD-004": None, "COM-842": "MOD-004", "MOD-001": None})


def _seed_events(project: Path) -> None:
    _model(project)
    _ev(project, "MOD-004", "write", "run-1", 1)
    _ev(project, "COM-842", "read", "run-1", 2, outcome="error", level="error")
    _ev(project, "MOD-001", "read", "run-2", 3, level="debug")


def test_query_runtime_empty_when_no_database(project: Path) -> None:
    assert rt.query_runtime(project) == {"events": [], "count": 0, "next_cursor": None}


@verifies("COM-843", "REQ-223", note="a read racing the store's creation is empty.")
def test_query_runtime_empty_while_store_is_created(project: Path) -> None:
    import sqlite3

    # The state a reader sees between the writer's file and its first table.
    (project / "runtime").mkdir()
    conn = sqlite3.connect(project / "runtime" / "op_events.db")
    conn.execute("PRAGMA user_version = 1")
    conn.close()

    assert rt.query_runtime(project) == {"events": [], "count": 0, "next_cursor": None}
    assert rt.summarize_runtime(project)["event_count"] == 0


def test_query_runtime_subtree_and_filters(project: Path) -> None:
    _seed_events(project)

    result = rt.query_runtime(project, element="MOD-004")
    assert [e["operation"] for e in result["events"]] == ["write", "read"]
    assert rt.query_runtime(project, element="COM-842")["count"] == 1
    assert rt.query_runtime(project, element="MOD-001")["count"] == 1
    assert rt.query_runtime(project)["count"] == 3

    assert rt.query_runtime(project, level="warn")["count"] == 1
    assert rt.query_runtime(project, level="debug")["count"] == 3
    window = rt.query_runtime(
        project, since="2026-01-01T00:00:02", until="2026-01-01T00:00:03+00:00"
    )
    assert window["count"] == 2
    assert rt.query_runtime(project, outcome="error")["count"] == 1


@verifies("COM-843")
def test_query_runtime_nested_descendants(tmp_path: Path) -> None:
    _hold(
        tmp_path,
        {"MOD-004": None, "COM-842": "MOD-004", "CHK-1": "COM-842", "X-9": None},
    )
    _ev(tmp_path, "MOD-004", "a", "r", 1)
    _ev(tmp_path, "CHK-1", "b", "r", 2)
    _ev(tmp_path, "X-9", "c", "r", 3)
    got = rt.query_runtime(tmp_path, element="MOD-004")
    assert [e["operation"] for e in got["events"]] == ["a", "b"]


def _store_rows(project: Path) -> int:
    import sqlite3

    from src.journal.store import op_db_path
    from src.tracing import drain_op_events

    drain_op_events()
    conn = sqlite3.connect(op_db_path(project))
    try:
        return conn.execute("SELECT COUNT(*) FROM op_events").fetchone()[0]
    finally:
        conn.close()


@verifies("COM-843")
def test_query_runtime_no_model_file_open(project: Path, monkeypatch) -> None:
    """With a warm (held) storage, 50 calls open no model file, build no
    storage and write no event into the runtime store (A2, E1, E3)."""
    import builtins
    import io

    from src.storage import filesystem as fs

    _model(project)  # warm storage: the tree the process already holds
    _ev(project, "COM-842", "read", "r", 1)
    rows_before = _store_rows(project)

    import threading

    caller = threading.current_thread()
    opened: list[str] = []
    real_path_open, real_open, real_io_open = Path.open, builtins.open, io.open

    def _seen(file) -> None:
        # only the calling thread's opens: background writers are not the lookup
        if threading.current_thread() is caller:
            opened.append(str(file))

    def spy_path_open(self, *a, **k):
        _seen(self)
        return real_path_open(self, *a, **k)

    def spy_open(file, *a, **k):
        _seen(file)
        return real_open(file, *a, **k)

    def spy_io_open(file, *a, **k):
        _seen(file)
        return real_io_open(file, *a, **k)

    monkeypatch.setattr(Path, "open", spy_path_open)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_io_open)
    monkeypatch.setattr(fs, "shared_storage", lambda *a, **k: pytest.fail("built"))
    monkeypatch.setattr(
        fs.FilesystemStorage, "__init__", lambda *a, **k: pytest.fail("built")
    )

    for _ in range(50):
        assert rt.query_runtime(project, element="MOD-004")["count"] == 1

    monkeypatch.undo()
    root = str(project.resolve())
    model_files = [
        p
        for p in opened
        if p.endswith(".md") or str(Path(p).resolve()).startswith(root)
    ]
    assert not model_files, model_files
    assert _store_rows(project) == rows_before == 1


def test_query_runtime_kind_filter_applied_before_paging(project: Path) -> None:

    # newer excluded events (4) outnumber a page (2)
    for n in range(8):
        beat = "agent/heartbeat" if n >= 4 else f"op{n}/done"
        _ev(project, "MOD-004", f"op{n}", "r", n, event=beat)

    page1 = rt.query_runtime(project, limit=2, exclude_events=["agent/heartbeat"])
    assert [e["operation"] for e in page1["events"]] == ["op2", "op3"]
    assert page1["next_cursor"] is not None
    page2 = rt.query_runtime(
        project,
        limit=2,
        exclude_events=["agent/heartbeat"],
        cursor=page1["next_cursor"],
    )
    assert [e["operation"] for e in page2["events"]] == ["op0", "op1"]
    assert page2["next_cursor"] is None


@verifies("CON-057")
def test_query_runtime_filters_applied_before_paging(tmp_path: Path) -> None:

    # matching events (even n) are interleaved with non-matching ones, so a page
    # filled before filtering would hold fewer than `limit` of them
    for n in range(8):
        match = n % 2 == 0
        _ev(
            tmp_path,
            "MOD-004" if match else "MOD-001",
            f"op{n}",
            "r",
            n,
            level="error" if match else "info",
            event="coder/started" if match else "other/done",
            signature="sig-a" if match else "sig-b",
        )

    page1 = rt.query_runtime(
        tmp_path,
        limit=2,
        level="error",
        event="coder/started",
        element="MOD-004",
        signature="sig-a",
    )
    assert [e["operation"] for e in page1["events"]] == ["op4", "op6"]
    page2 = rt.query_runtime(
        tmp_path,
        limit=2,
        level="error",
        event="coder/started",
        element="MOD-004",
        signature="sig-a",
        cursor=page1["next_cursor"],
    )
    assert [e["operation"] for e in page2["events"]] == ["op0", "op2"]
    assert page2["next_cursor"] is None
    assert rt.query_runtime(tmp_path, signature="sig-b")["count"] == 4
    assert rt.query_runtime(tmp_path, signature="nope")["count"] == 0


def test_query_runtime_pages_with_cursor(project: Path) -> None:
    for n in range(5):
        _ev(project, "MOD-004", f"op{n}", "r", n)

    page1 = rt.query_runtime(project, limit=2)
    assert [e["operation"] for e in page1["events"]] == ["op3", "op4"]
    page2 = rt.query_runtime(project, limit=2, cursor=page1["next_cursor"])
    assert [e["operation"] for e in page2["events"]] == ["op1", "op2"]
    page3 = rt.query_runtime(project, limit=2, cursor=page2["next_cursor"])
    assert [e["operation"] for e in page3["events"]] == ["op0"]
    assert page3["next_cursor"] is None


def test_summarize_runtime(tmp_path: Path) -> None:
    _seed_events(tmp_path)

    summary = rt.summarize_runtime(tmp_path, run_id="run-1")
    assert summary["event_count"] == 2
    assert summary["bin_seconds"] == 60
    assert sum(sum(b["counts"].values()) for b in summary["bins"]) == 2
    assert "events" not in summary


@verifies(
    "COM-555.summarize_runtime",
    "WID-100",
    note="counts per bin split by level, node subtree vs whole system.",
)
def test_summarize_runtime_bins(project: Path) -> None:
    """ """
    _seed_events(project)

    node = rt.summarize_runtime(project, element="MOD-004")
    assert node["event_count"] == 2
    assert node["bins"] == [
        {"start": "2026-01-01T00:00:00+00:00", "counts": {"info": 1, "error": 1}}
    ]

    system = rt.summarize_runtime(project)
    assert system["event_count"] == 3
    assert system["bins"] == [
        {
            "start": "2026-01-01T00:00:00+00:00",
            "counts": {"info": 1, "error": 1, "debug": 1},
        }
    ]

    fine = rt.summarize_runtime(project, bin_seconds=1)
    assert [b["start"][11:19] for b in fine["bins"]] == [
        "00:00:01",
        "00:00:02",
        "00:00:03",
    ]
    assert [b["counts"] for b in fine["bins"]] == [
        {"info": 1},
        {"error": 1},
        {"debug": 1},
    ]


def test_trace_run_requires_run_id(tmp_path: Path) -> None:
    _seed_events(tmp_path)

    result = rt.trace_run(tmp_path, run_id="run-1")
    assert result["run_id"] == "run-1"
    assert result["count"] == 2

    assert rt.trace_run(tmp_path, run_id="")["error"]


def _seed_events_with_io(project: Path) -> None:
    _ev(
        project,
        "MOD-004",
        "write",
        "run-io",
        1,
        payload={"inputs": {"key": "a"}, "outputs": {"ok": True}},
    )
    _ev(
        project,
        "MOD-001",
        "read",
        "run-io",
        2,
        payload={"inputs": {"key": "a"}, "outputs": {"value": 1}},
    )
    _ev(project, "MOD-004", "write", "run-other", 3, payload={})


def test_runtime_trace_inputs_outputs(tmp_path: Path) -> None:
    _seed_events_with_io(tmp_path)

    result = rt.runtime_trace(tmp_path, trace_id="run-io")
    assert result["trace_id"] == "run-io"
    assert result["count"] == 2
    ops = result["operations"]
    assert [o["operation"] for o in ops] == ["write", "read"]
    assert ops[0]["inputs"] == {"key": "a"}
    assert ops[0]["outputs"] == {"ok": True}
    assert ops[1]["outputs"] == {"value": 1}


def test_runtime_trace_marks_missing_data(tmp_path: Path) -> None:
    _ev(tmp_path, "MOD-004", "read", "run-gap", 9)

    ops = rt.runtime_trace(tmp_path, trace_id="run-gap")["operations"]
    assert ops[0]["data_missing"] is True
    assert ops[0]["inputs"] is None and ops[0]["outputs"] is None


def test_runtime_trace_unknown_run(tmp_path: Path) -> None:
    _seed_events_with_io(tmp_path)
    assert rt.runtime_trace(tmp_path, trace_id="nope")["error"] == "run not found"


def test_runtime_trace_requires_trace_id(tmp_path: Path) -> None:
    assert rt.runtime_trace(tmp_path, trace_id="")["error"]


def test_runtime_trace_storage_unavailable(project: Path) -> None:
    assert rt.runtime_trace(project, trace_id="run-io")["error"] == "store unavailable"


def test_runtime_access_methods() -> None:
    """COM-555: query_runtime, summarize_runtime and trace_run are wired into
    the MCP server (src/mcp/server.py) and named `<verb>_<object>` per
    Product/naming-conventions.md; set_trace/get_trace are element/host-level
    (COM-857) over src/storage/trace_config.py.
    """
    import inspect

    from src.mcp import server, server_handler
    from src.storage import trace_config

    names = {"query_runtime", "summarize_runtime", "trace_run"}
    for name in names:
        verb, _, obj = name.partition("_")
        assert verb and obj, f"{name} is not <verb>_<object>"
        assert hasattr(rt, name), f"{name} missing from src/mcp/runtime_tools.py"

    server_source = inspect.getsource(server) + "\n" + inspect.getsource(server_handler)
    for name in names:
        assert f'"{name}"' in server_source, f"{name} not wired into src/mcp/server.py"

    assert callable(trace_config.set_trace) and callable(trace_config.get_trace)


def test_get_trace_reports_inherited_from_ancestor(tmp_path: Path) -> None:
    """COM-857: get_trace names the ancestor a level is inherited from."""
    from types import SimpleNamespace

    els = {
        "MOD-1": SimpleNamespace(id="MOD-1", parent=None, attributes={}),
        "COM-1": SimpleNamespace(id="COM-1", parent="MOD-1", attributes={}),
    }
    storage = SimpleNamespace(read_element=lambda i: els[i])
    assert (
        rt.set_trace(
            tmp_path, element="MOD-1", host="h", level="info", _caller="owner"
        )["level"]
        == "info"
    )
    assert rt.set_trace(
        tmp_path, element="MOD-1", host="h", level="debug", _caller="owner"
    )["error"]

    inherited = rt.get_trace(tmp_path, storage, element="COM-1", host="h")
    assert (inherited["origin"], inherited["from_element"], inherited["level"]) == (
        "inherited",
        "MOD-1",
        "info",
    )
    assert rt.get_trace(tmp_path, storage, element="MOD-1", host="h")["origin"] == "own"
    assert (
        rt.get_trace(tmp_path, storage, element="COM-1", host="other")["origin"]
        == "default"
    )


def test_set_trace_rights(tmp_path: Path) -> None:
    """COM-857: owner, delivery manager, tester and devops may set; others may not."""
    for caller in ("owner", "delivery-manager", "tester", "devops", "Tester_2"):
        out = rt.set_trace(
            tmp_path, element="MOD-1", host="h", level="info", _caller=caller
        )
        assert out.get("level") == "info", caller
    for caller in ("", "mcp-anonymous", "coder", "analyst"):
        out = rt.set_trace(
            tmp_path, element="MOD-1", host="h", level="warn", _caller=caller
        )
        assert out["code"] == "forbidden", caller


def test_set_trace_cli_calls_same_operation(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from src.cli.commands_trace import trace_group

    res = CliRunner().invoke(
        trace_group, ["set", "MOD-1", "h", "debug", "--ttl", "60", "-p", str(tmp_path)]
    )
    assert res.exit_code == 0, res.output
    assert '"level": "debug"' in res.output


def test_set_trace_refused_for_coder_role(tmp_path: Path) -> None:
    out = rt.set_trace(
        tmp_path, element="MOD-1", host="h", level="info", _caller="coder"
    )
    assert out["code"] == "forbidden"


def test_set_trace_accepted_for_tester_role(tmp_path: Path) -> None:
    out = rt.set_trace(
        tmp_path, element="MOD-1", host="h", level="info", _caller="tester"
    )
    assert out.get("level") == "info"


def test_get_trace_granted_to_every_role() -> None:
    from src.providers.mcp_access import READ_ONLY_TOOLS

    assert "get_trace" in READ_ONLY_TOOLS
    assert "set_trace" not in READ_ONLY_TOOLS


def test_owner_sets_trace_via_dispatcher_and_cli(tmp_path: Path) -> None:
    out = rt.set_trace(
        tmp_path, element="MOD-1", host="h", level="info", _caller="owner"
    )
    assert out.get("level") == "info"
    test_set_trace_cli_calls_same_operation(tmp_path)


@verifies("COM-758", note="the MCP server runs as a separate process on a")
def test_set_trace_info_visible_in_query_runtime_without_restart(server) -> None:  # noqa: F811
    """
    temp project; `set_trace` info reaches it within a poll period and its
    `query_runtime` shows the info events without a restart."""
    import time

    project, port = server
    _call(port, "read_element", {"element_id": ELEMENT})
    time.sleep(1)
    before = _call(
        port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
    )
    assert not [e for e in before.get("events", []) if e["level"] == "info"]

    out = rt.set_trace(
        project, element=ELEMENT, host="default", level="info", _caller="owner"
    )
    assert out.get("level") == "info", out
    events = _wait_for_events(
        port, project, lambda evs: any(e["level"] == "info" for e in evs)
    )
    assert [e for e in events if e["level"] == "info"], events


@verifies("COM-555")
def test_outcome_exposed_by_query_and_summary(tmp_path: Path) -> None:
    """"""
    _seed_events(tmp_path)

    events = rt.query_runtime(tmp_path)["events"]
    assert events and all("outcome" in e for e in events)
    summary = rt.summarize_runtime(tmp_path)
    assert sum(summary["outcomes"].values()) == summary["event_count"]
    assert "error" in summary["outcomes"]
    assert rt.trace_run(tmp_path, run_id="")["error"]


@verifies("COM-555")
def test_schema_mismatch_is_internal_error(tmp_path: Path) -> None:
    """"""
    import sqlite3

    from src.mcp.runtime_tools import query_runtime, summarize_runtime

    # A separate project: the bound one already holds a current op_events table.
    project = tmp_path / "mismatched"
    (project / "runtime").mkdir(parents=True)
    conn = sqlite3.connect(project / "runtime" / "op_events.db")
    conn.execute(
        "CREATE TABLE op_events (seq INTEGER PRIMARY KEY, ts TEXT, level TEXT)"
    )
    conn.commit()
    conn.close()
    for result in (query_runtime(project), summarize_runtime(project)):
        assert result["error"] == "internal error"
        assert "no such column" in result["detail"]
        assert "migration" in result["hint"]


def _transcript_project(tmp_path: Path, *, keep_file: bool = True) -> None:
    import json

    rel = "logs/llm-runs/coder/run-t.jsonl"
    _ev(tmp_path, "COM-1112", "run/transcript", "run-t", 1, payload={"path": rel})
    if keep_file:
        f = tmp_path / rel
        f.parent.mkdir(parents=True)
        f.write_text(
            json.dumps(
                {
                    "kind": "model",
                    "run_id": "run-t",
                    "prompt": {"system": "S", "user": "U"},
                    "response": "R",
                    "tool_calls": [{"name": "x"}],
                    "truncated": True,
                    "original_length": {"response": 9},
                }
            )
            + "\n"
        )


def test_run_transcript_get_parts_keep_truncation_markers(tmp_path: Path) -> None:
    _transcript_project(tmp_path)
    before = (tmp_path / "logs/llm-runs/coder/run-t.jsonl").read_text()
    out = rt.run_transcript_get(tmp_path, run_id="run-t", part="response")
    rec = out["records"][0]
    assert rec["response"] == "R" and "prompt.system" not in rec
    assert rec["truncated"] is True and rec["original_length"] == {"response": 9}
    assert (
        rt.run_transcript_get(tmp_path, run_id="run-t", part="system")["records"][0][
            "prompt.system"
        ]
        == "S"
    )
    assert rt.run_transcript_get(tmp_path, run_id="run-t", part="tools")["records"][0][
        "tool_calls"
    ] == [{"name": "x"}]
    assert (
        rt.run_transcript_get(tmp_path, run_id="run-t")["records"][0]["prompt"]["user"]
        == "U"
    )
    assert (tmp_path / "logs/llm-runs/coder/run-t.jsonl").read_text() == before


def test_run_transcript_get_falls_back_to_trace_run(tmp_path: Path) -> None:
    _transcript_project(tmp_path, keep_file=False)
    assert rt.run_transcript_get(tmp_path, run_id="run-t") == rt.trace_run(
        tmp_path, run_id="run-t"
    )


def test_run_transcript_get_rejects_bad_part(tmp_path: Path) -> None:
    assert "error" in rt.run_transcript_get(tmp_path, run_id="r", part="nope")


def test_list_trace_own_and_inherited(tmp_path: Path) -> None:
    """COM-1329: list_trace returns own and inherited entries."""
    from types import SimpleNamespace

    els = {
        "MOD-1": SimpleNamespace(id="MOD-1", parent=None, attributes={}),
        "COM-1": SimpleNamespace(id="COM-1", parent="MOD-1", attributes={}),
    }
    storage = SimpleNamespace(
        read_element=lambda i: els[i], list_all=lambda: list(els.values())
    )
    rt.set_trace(tmp_path, element="MOD-1", host="h", level="info", _caller="owner")
    out = rt.list_trace(tmp_path, storage)["entries"]
    assert {(e["element"], e["origin"]) for e in out} == {
        ("MOD-1", "own"),
        ("COM-1", "inherited"),
    }
    assert rt.list_trace(tmp_path, storage, host="x")["entries"] == []


@verifies("COM-843")
def test_query_runtime_cursor_paging(project: Path) -> None:
    """The cursor loads the next, older page; order inside and across pages is
    stable, oldest to newest, newest last, and the last page has no cursor."""
    for n in range(7):
        _ev(project, "MOD-004", f"op{n}", "r", n)

    pages, cursor = [], None
    while True:
        page = rt.query_runtime(project, limit=3, cursor=cursor)
        pages.append([e["operation"] for e in page["events"]])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == [["op4", "op5", "op6"], ["op1", "op2", "op3"], ["op0"]]
    # same request again: the same page, in the same order
    again = rt.query_runtime(project, limit=3)
    assert [e["operation"] for e in again["events"]] == pages[0]


@verifies("COM-843")
def test_query_runtime_level_time_filters(tmp_path: Path) -> None:
    """Level and time-window filters apply before paging (a page holds
    ``limit`` matching events while that many exist) and the cursor keeps
    them (an older page holds no event outside the level or the window)."""
    levels = ("error", "warn", "info")
    # n % 3: error, warn, info; newest events (10, 11) lie after the window
    for n in range(12):
        _ev(tmp_path, "MOD-004", f"op{n}", "r", n, level=levels[n % 3])

    query = {
        "level": "warn",
        "since": "2026-01-01T00:00:02+00:00",
        "until": "2026-01-01T00:00:09+00:00",
        "limit": 2,
    }
    page1 = rt.query_runtime(tmp_path, **query)
    # filtered before paging: the newest (out-of-window) and info events do
    # not take page slots, so the page is full of matching events
    assert [e["operation"] for e in page1["events"]] == ["op7", "op9"]
    assert page1["count"] == 2 and page1["next_cursor"] is not None

    page2 = rt.query_runtime(tmp_path, **query, cursor=page1["next_cursor"])
    assert [e["operation"] for e in page2["events"]] == ["op4", "op6"]
    page3 = rt.query_runtime(tmp_path, **query, cursor=page2["next_cursor"])
    # the cursor keeps the window: op0/op1 (error/warn, before it) stay out
    assert [e["operation"] for e in page3["events"]] == ["op3"]
    assert page3["next_cursor"] is None

    every = [*page1["events"], *page2["events"], *page3["events"]]
    assert all(e["level"] in ("error", "warn") for e in every)
    assert all(query["since"] <= e["ts"] <= query["until"] for e in every)


@verifies("COM-843", note="REQ-048: one call within 200 ms")
def test_query_runtime_latency_budget(tmp_path: Path) -> None:
    """Five consecutive COM-843.query_runtime calls over a store with many
    events (20 000) each answer within the REQ-048 budget of 200 ms."""
    import time

    from src.journal.store import append_op_events
    from src.tracing import drain_op_events

    _hold(tmp_path, {"MOD-004": None, "COM-842": "MOD-004", "CHK-1": "COM-842"})
    owners = ("MOD-004", "COM-842", "CHK-1", "MOD-001")
    append_op_events(
        tmp_path,
        [
            {
                "ts": f"2026-01-01T{n // 3600 % 24:02d}:{n // 60 % 60:02d}:{n % 60:02d}+00:00",
                "element_id": owners[n % len(owners)],
                "operation": f"op{n}",
                "event": f"op{n}/done",
                "level": "info",
                "message": "m",
                "run_id": "r",
                "outcome": "ok",
            }
            for n in range(20_000)
        ],
    )
    drain_op_events()  # background writers must not overlap the measure
    rt.query_runtime(tmp_path, element="MOD-004")  # a warm process, as in the pipeline

    elapsed = []
    for _ in range(5):
        start = time.perf_counter()
        result = rt.query_runtime(tmp_path, element="MOD-004")
        elapsed.append(time.perf_counter() - start)
        assert result["count"] == 200 and result["next_cursor"] is not None
        assert {e["element_id"] for e in result["events"]} == set(owners[:3])
    assert all(t < 0.2 for t in elapsed), elapsed
