""""""

import io
import json
import re
from email.message import Message
from pathlib import Path

import pytest

import src.journal.context as journal_context
from src.mcp.server import MCPHandler, mcp_server
from src.tracing import implements_module, verifies

implements_module("COM-1361", note="an engine serves one registered project.")


@pytest.fixture
def engines(tmp_path, monkeypatch):
    """Two fixture projects A and B, one engine each, and the captured journal."""
    monkeypatch.setattr(MCPHandler, "_get_state", lambda self, p: {})
    events = []
    monkeypatch.setattr(
        journal_context,
        "emit",
        lambda kind, payload=None, **kw: events.append((kind, payload, kw)),
    )
    pa, pb = tmp_path / "A", tmp_path / "B"
    pa.mkdir()
    pb.mkdir()
    return (
        MCPHandler(project_path=pa, project_key="AAA"),
        MCPHandler(project_path=pb, project_key="BBB"),
        events,
    )


def test_serve_single_project_no_key_refuses_to_start(tmp_path):
    with pytest.raises(SystemExit):
        mcp_server(path=str(tmp_path), transport="stdio")


def test_serve_single_project_own_key_passes(engines):
    a, b, events = engines
    assert a.check_project_key("AAA") is True
    assert b.check_project_key("BBB") is True
    assert events == []


def test_serve_single_project_foreign_key_refused_and_journalled(engines):
    a, b, events = engines
    assert a.check_project_key("BBB") is False
    assert b.check_project_key("AAA") is False
    assert a.check_project_key(None) is True  # no key = own project (SRC-BUG-512)
    kinds = [e[0] for e in events]
    assert kinds == ["server/project_mismatch"] * 2
    payload = dict(events[0][1])
    assert payload.pop("build_revision")  # every event carries it (COM-2523)
    assert payload == {"engine_key": "AAA", "call_key": "BBB"}


def test_serve_single_project_agent_of_b_cannot_read_a(engines):
    """An agent carrying B's key is refused on A's engine, accepted on its own."""
    a, b, events = engines
    assert a.check_project_key("BBB") is False
    assert b.check_project_key("BBB") is True


def test_serve_single_project_path_loads_nothing(engines, tmp_path):
    a, _b, _events = engines
    other = tmp_path / "B"
    loaded = []
    a._get_state = lambda p: loaded.append(p) or {}
    a._dispatch_tool(
        {"name": "list_all_elements", "arguments": {"project_path": str(other)}}
    )
    assert str(other.resolve()) not in loaded


def test_serve_single_project_no_project_engine_loads_nothing():
    h = MCPHandler(project_key="AAA")
    res = h._dispatch_tool(
        {"name": "list_all_elements", "arguments": {"project_path": "/tmp/x"}}
    )
    assert "engine has no project" in str(res)


def test_serve_single_project_no_first_project_or_path_loading_in_code():
    src = Path(__file__).parents[1] / "src" / "mcp" / "server.py"
    text = src.read_text()
    assert not re.search(r'arguments\.get\(\s*"project_path"', text)
    assert not re.search(r"first[ _]project|projects\[0\]", text, re.I)


def test_serve_single_project_no_key_addresses_own_project(engines, monkeypatch):
    """Decision A: no key reaches the own project; strict mode refuses it (403)."""
    a, _b, events = engines
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: False))
    assert a.check_project_key(None) is True
    assert a.check_project_key("") is True
    assert events == []
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: True))
    assert a.check_project_key(None) is False
    assert a.check_project_key("BBB") is False
    assert [e[0] for e in events] == ["server/project_mismatch"] * 2


@verifies("COM-1626.guard_write_project")
def test_guard_write_project_refuses_keyless_and_foreign(
    engines, tmp_path, monkeypatch
):
    """"""
    a, b, events = engines
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: True))
    pa = str(tmp_path / "A")
    for tool in ("write_element", "allocate_id"):
        for key, path in (
            (None, None),
            (None, pa),
            ("BBB", pa),
            ("AAA", str(tmp_path / "B")),
        ):
            refusal = a.guard_write_project(tool, key, path)
            assert refusal["error"] == "project/mismatch"
            assert "AAA" in refusal["message"]
        assert a.guard_write_project(tool, "AAA", pa) is None
        assert a.guard_write_project(tool, "AAA", None) is None
    assert a.guard_write_project("read_element", None, None) is None
    assert len(events) == 3


@verifies("COM-1626.guard_write_project", note="B's identity on A's engine is refused.")
def test_guard_write_project_two_projects(engines, tmp_path):
    """"""
    a, b, events = engines
    refusal = a.guard_write_project("write_element", "BBB", str(tmp_path / "B"))
    assert refusal["error"] == "project/mismatch"
    assert refusal["caller"] == {"key": "BBB", "path": str(tmp_path / "B")}
    assert refusal["engine"]["key"] == "AAA"
    assert b.guard_write_project("write_element", "BBB", str(tmp_path / "B")) is None
    assert [e[0] for e in events] == ["server/project_mismatch"]


@verifies(
    "COM-1626.guard_write_project",
    note="a keyless write on a one-project engine is accepted.",
)
def test_guard_write_project_keyless_relaxed(engines, monkeypatch):
    """"""
    a, _b, _events = engines
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: False))
    assert a.check_project_key(None) is True
    assert a.guard_write_project("write_element", None, None) is None
    assert a.guard_write_project("allocate_id", None, None) is None
    assert a.guard_write_project("delete_element", None, None) is None
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: True))
    assert (
        a.guard_write_project("write_element", None, None)["error"]
        == "project/mismatch"
    )


@verifies("COM-2057.send_project_key", note="`/events?project=<key>` is the SSE")
def test_send_project_key_sse_query_reaches_the_events_stream(monkeypatch):
    """
    stream, not the proxy fallback (whose reply has no CORS header)."""
    from src.mcp.server import _MCPHTTPHandler

    routed = []
    monkeypatch.setattr(
        _MCPHTTPHandler,
        "_handle_sse",
        lambda self, channel="events": routed.append(channel),
    )
    monkeypatch.setattr(
        _MCPHTTPHandler, "_handle_planka_proxy", lambda self: routed.append("proxy")
    )
    handler = _MCPHTTPHandler.__new__(_MCPHTTPHandler)
    for path in ("/events", "/events?project=AAA"):
        handler.path = path
        handler.do_GET()
    assert routed == ["events", "events"]


@pytest.mark.parametrize("identity", ["header", "argument", "foreign", "missing"])
def test_http_project_identity_reaches_dispatch_in_strict_registry(
    engines, monkeypatch, identity
):
    """Exercise the HTTP ingress and dispatcher without opening a listener."""
    from src.mcp.server import _MCPHTTPHandler, _session_header

    engine, _other, events = engines
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: True))
    calls = []
    result = {"content": [{"type": "text", "text": "own project"}]}
    monkeypatch.setattr(
        engine, "_dispatch_tool", lambda params: calls.append(params) or result
    )
    monkeypatch.setattr(engine, "_record_tool_call", lambda *args, **kw: None)
    params = {"name": "read_element", "arguments": {"element_id": "MOD-1"}}
    headers = Message()
    if identity == "argument":
        params["arguments"]["project_key"] = "AAA"
    elif identity != "missing":
        headers["X-Project-Key"] = "BBB" if identity == "foreign" else "AAA"
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}
    ).encode()
    headers["Content-Length"] = str(len(payload))
    http = _MCPHTTPHandler.__new__(_MCPHTTPHandler)
    http.mcp_handler = engine
    http.path = "/mcp"
    http.client_address = ("127.0.0.1", 50000)
    http.headers = headers
    http.rfile = io.BytesIO(payload)
    http.wfile = io.BytesIO()
    statuses = []
    http.send_response = statuses.append
    http.send_header = lambda *args: None
    http.end_headers = lambda: None

    http.do_POST()

    body = json.loads(http.wfile.getvalue())
    assert _session_header.get() is None
    if identity in {"foreign", "missing"}:
        assert statuses == [403]
        assert body == {"error": "project_mismatch"}
        assert calls == []
        assert len(events) == 1
    else:
        assert statuses == [200]
        assert body == {"jsonrpc": "2.0", "id": 7, "result": result}
        assert calls == [params]
        assert events == []


@verifies("COM-2791.count_strict_projects")
def test_pathless_entry_keeps_keyless_allowed(engines, tmp_path, monkeypatch):
    """A record without a path is no project; two records with paths are strict."""
    from src.agents.tools import _guard_write_identity
    from src.storage.registry_path import resolve_registry_path

    a, _b, events = engines
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    registry = resolve_registry_path(home)
    assert registry.is_relative_to(tmp_path)
    own = tmp_path / "A"
    (own / "project.yaml").write_text("key: aaa\nname: A\n")
    storage = type("Storage", (), {"_project_path": own})()

    for pathless in ({"processes": {}}, {"path": ""}):
        registry.write_text(
            json.dumps({"AAA": {"path": str(own)}, "refused": pathless})
        )
        assert a.check_project_key(None) is True
        assert a.guard_write_project("write_element", None, None) is None
        assert _guard_write_identity(storage, None, None) is None
        assert events == []
        assert a.check_project_key("BBB") is False
        events.clear()

    registry.write_text(
        json.dumps({"AAA": {"path": str(own)}, "BBB": {"path": str(tmp_path / "B")}})
    )
    assert a.check_project_key(None) is False
    refusal = a.guard_write_project("write_element", None, None)
    assert refusal["error"] == "project/mismatch"
    assert _guard_write_identity(storage, None, None)["error"] == "project/mismatch"


@verifies("REQ-524")
def test_project_mismatch_journal_flood_throttled(engines, tmp_path, monkeypatch):
    """Repeated mismatches are refused every time while journal writes are coalesced per key pair."""
    import src.mcp.server_handler as server_handler

    a, _b, events = engines
    monkeypatch.setattr(MCPHandler, "_registry_is_strict", staticmethod(lambda: True))
    now = [100.0]
    monkeypatch.setattr(server_handler.time, "monotonic", lambda: now[0])
    pb = str(tmp_path / "B")

    # First mismatch for (AAA, BBB) emits immediately.
    assert a.check_project_key("BBB") is False
    assert len(events) == 1
    first_payload = dict(events[0][1])
    assert first_payload.pop("build_revision")
    assert first_payload == {"engine_key": "AAA", "call_key": "BBB"}

    # Repeated mismatches within cooldown (both check_project_key and guard_write_project)
    # are still refused immediately, but suppressed from the journal.
    for _ in range(5):
        now[0] += 1.0
        assert a.check_project_key("BBB") is False
        refusal = a.guard_write_project("write_element", "BBB", pb)
        assert refusal is not None
        assert refusal["error"] == "project/mismatch"
    assert len(events) == 1

    # A different key pair (AAA, "") is throttled independently and emits immediately.
    assert a.check_project_key(None) is False
    assert len(events) == 2
    keyless_payload = dict(events[1][1])
    assert keyless_payload.pop("build_revision")
    assert keyless_payload == {"engine_key": "AAA", "call_key": ""}

    # Repeated strict-mode keyless calls are also refused and suppressed within cooldown.
    refusal = a.guard_write_project("write_element", None, None)
    assert refusal is not None
    assert refusal["error"] == "project/mismatch"
    assert len(events) == 2

    # Once the cooldown window elapses, the next emission reports the suppressed count.
    now[0] += a._project_mismatch_cooldown_s
    assert a.check_project_key("BBB") is False
    assert len(events) == 3
    resumed_payload = dict(events[2][1])
    assert resumed_payload.pop("build_revision")
    assert resumed_payload == {"engine_key": "AAA", "call_key": "BBB", "suppressed": 10}

    # Keyless pair also reports its suppressed count after its cooldown elapses.
    refusal = a.guard_write_project("write_element", None, None)
    assert refusal is not None
    assert refusal["error"] == "project/mismatch"
    assert len(events) == 4
    keyless_resumed = dict(events[3][1])
    assert keyless_resumed.pop("build_revision")
    assert keyless_resumed == {"engine_key": "AAA", "call_key": "", "suppressed": 1}

    # A further emission after another quiet cooldown has no suppressed count.
    now[0] += a._project_mismatch_cooldown_s + 1.0
    assert a.check_project_key("BBB") is False
    assert len(events) == 5
    quiet_payload = dict(events[4][1])
    assert quiet_payload.pop("build_revision")
    assert quiet_payload == {"engine_key": "AAA", "call_key": "BBB"}
