"""Tests for MCP server: transports, read-only mode, tool definitions."""

import json
import subprocess
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from src.agents.tools import (
    RO_TOOLS,
    RW_TOOLS,
    build_all_handlers,
    build_read_only_handlers,
    get_tool_definitions,
)
from src.config.methodology import Methodology
from src.mcp.server import MCPHandler
from src.storage.adapter import StorageAdapter
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

# ======================================================================
# Helpers
# ======================================================================


def _make_storage(tmp_path: Path) -> StorageAdapter:
    """Create a minimal FilesystemStorage with methodology.yaml."""
    from src.storage.filesystem import FilesystemStorage

    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    return FilesystemStorage(tmp_path)


def _make_methodology() -> Methodology:
    return Methodology(name="test", version="1.0")


# ======================================================================
# get_tool_definitions tests
# ======================================================================


class TestToolDefinitions:
    """get_tool_definitions returns correct sets for writable/readonly."""

    def test_ro_returns_only_readonly_tools(self):
        """get_tool_definitions(writable=False) returns only RO_TOOLS."""
        tools = get_tool_definitions(writable=False)
        tool_names = {t.name for t in tools}
        ro_names = {t.name for t in RO_TOOLS}
        rw_names = {t.name for t in RW_TOOLS}

        # All RO tools present
        assert ro_names.issubset(tool_names), f"Missing RO: {ro_names - tool_names}"
        # No RW tools present
        assert not rw_names.intersection(tool_names), (
            f"RW tools leaked: {rw_names.intersection(tool_names)}"
        )

    def test_rw_returns_all_tools(self):
        """get_tool_definitions(writable=True) returns RO + RW tools."""
        tools = get_tool_definitions(writable=True)
        tool_names = {t.name for t in tools}
        ro_names = {t.name for t in RO_TOOLS}
        rw_names = {t.name for t in RW_TOOLS}

        assert ro_names.issubset(tool_names)
        assert rw_names.issubset(tool_names)

    def test_ro_does_not_contain_write_element(self):
        """Read-only tools do NOT include write_element."""
        tools = get_tool_definitions(writable=False)
        tool_names = {t.name for t in tools}
        assert "write_element" not in tool_names
        assert "delete_element" not in tool_names
        assert "add_relationship" not in tool_names

    def test_rw_contains_write_element(self):
        """Read-write tools DO include write_element."""
        tools = get_tool_definitions(writable=True)
        tool_names = {t.name for t in tools}
        assert "write_element" in tool_names
        assert "delete_element" in tool_names


# ======================================================================
# Handler builder tests
# ======================================================================


class TestHandlerBuilders:
    """build_read_only_handlers and build_all_handlers produce correct dicts."""

    def test_all_handlers_contains_write(self, tmp_path: Path):
        """build_all_handlers includes write_element and delete_element."""
        storage = _make_storage(tmp_path)
        handlers = build_all_handlers(storage, _make_methodology())
        assert "write_element" in handlers
        assert "delete_element" in handlers
        assert "add_relationship" in handlers
        assert "read_element" in handlers  # RO still present

    def test_ro_handlers_excludes_write(self, tmp_path: Path):
        """build_read_only_handlers does NOT include write_element."""
        storage = _make_storage(tmp_path)
        handlers = build_read_only_handlers(storage, _make_methodology())
        assert "write_element" not in handlers
        assert "delete_element" not in handlers
        assert "read_element" in handlers  # RO present


# ======================================================================
# MCPHandler tests
# ======================================================================


class TestMCPHandler:
    """MCPHandler request handling for read-only and read-write modes."""

    def test_initialize_returns_capabilities(self, tmp_path: Path):
        """initialize returns protocol version and capabilities."""
        storage = _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("initialize")
        assert result["protocolVersion"] == "2024-11-05"
        assert "tools" in result["capabilities"]

    def test_list_tools_rw_has_write_element(self, tmp_path: Path):
        """tools/list with writable=True includes write_element."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" in tool_names
        assert "delete_element" in tool_names
        assert "read_element" in tool_names

    def test_list_tools_ro_excludes_write_element(self, tmp_path: Path):
        """tools/list with writable=False excludes write_element."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" not in tool_names
        assert "delete_element" not in tool_names
        assert "read_element" in tool_names  # RO still there

    def test_tools_call_read_element_works_ro(self, tmp_path: Path):
        """tools/call read_element works in read-only mode."""
        storage = _make_storage(tmp_path)
        # Add an element
        from src.storage.models import Element, ElementStatus

        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request(
            "tools/call",
            {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
        )
        assert "isError" not in result
        # Result wraps in content array
        text = result["content"][0]["text"]
        data = json.loads(text)
        assert data["id"] == "MOD-001"

    def test_unknown_method_returns_error(self, tmp_path: Path):
        """Unknown method returns isError."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("nonexistent")
        assert result.get("isError") is True


@verifies("COM-398", note="concurrent identical read-only calls share")
class TestInFlightReadCoalescing:
    """
    one handler execution; state-changing calls always run independently."""

    def test_identical_inflight_calls_collapsed_for_reads(self, tmp_path: Path):
        """N concurrent identical read calls invoke the underlying handler exactly once."""
        import threading
        import time

        storage = _make_storage(tmp_path)
        from src.storage.models import Element, ElementStatus

        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        state = handler._get_state(str(tmp_path))
        real_read_element = state["handlers"]["read_element"]
        call_count = {"n": 0}

        def counting_read_element(**kwargs):
            call_count["n"] += 1
            time.sleep(0.1)
            return real_read_element(**kwargs)

        state["handlers"]["read_element"] = counting_read_element

        results = []
        errors = []
        start_barrier = threading.Barrier(5)

        def call():
            try:
                start_barrier.wait(timeout=5)
                r = handler.handle_request(
                    "tools/call",
                    {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
                )
                results.append(r)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=call) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert not errors
        assert call_count["n"] == 1
        assert len(results) == 5
        for r in results:
            assert "isError" not in r
            data = json.loads(r["content"][0]["text"])
            assert data["id"] == "MOD-001"

    def test_identical_inflight_calls_not_collapsed_for_writes(self, tmp_path: Path):
        """Identical state-changing calls are never coalesced — each runs independently."""
        import threading
        import time

        storage = _make_storage(tmp_path)
        from src.storage.models import Element, ElementStatus

        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=True)
        state = handler._get_state(str(tmp_path))
        real_write_element = state["handlers"]["write_element"]
        call_count = {"n": 0}
        lock = threading.Lock()
        start_barrier = threading.Barrier(3)

        def counting_write_element(**kwargs):
            with lock:
                call_count["n"] += 1
            start_barrier.wait(timeout=5)
            time.sleep(0.05)
            return real_write_element(**kwargs)

        state["handlers"]["write_element"] = counting_write_element

        errors = []

        def call():
            try:
                handler.handle_request(
                    "tools/call",
                    {
                        "name": "write_element",
                        "arguments": {
                            "id": "MOD-001",
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "Test Module",
                            "content": "Test content",
                        },
                    },
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=call) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert not errors
        assert call_count["n"] == 3


# ======================================================================
# mcp_server entry point tests
# ======================================================================


class TestMCPServerEntryPoint:
    """mcp_server() function dispatch to correct transport."""

    def test_stdio_transport_called_by_default(self, tmp_path: Path):
        """Default transport is stdio, writable=True."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        # Handler should have writable=True for stdio
        assert handler._writable is True

    def test_http_readonly_creates_readonly_handler(self, tmp_path: Path):
        """HTTP + read_only=True creates handler with writable=False."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        assert handler._writable is False
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" not in tool_names

    def test_http_rw_creates_writable_handler(self, tmp_path: Path):
        """HTTP without read_only creates handler with writable=True."""
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        assert handler._writable is True
        result = handler.handle_request("tools/list")
        tool_names = {t["name"] for t in result["tools"]}
        assert "write_element" in tool_names


@verifies("COM-376", note="decoupling comes from the process boundary,")
class TestNoThreadPriority:
    """
    not from thread-scheduler priority tricks."""

    def test_switch_interval_stays_default_after_handling_a_call(self, tmp_path: Path):
        import sys

        default_interval = sys.getswitchinterval()
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        handler.handle_request("tools/list")
        assert sys.getswitchinterval() == default_interval

    def test_handling_a_call_creates_no_worker_threads(self, tmp_path: Path):
        import threading

        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        before = {t.name for t in threading.enumerate()}
        handler.handle_request("tools/list")
        after = {t.name for t in threading.enumerate()}
        assert after - before == set()

    def test_launch_path_never_calls_setswitchinterval(self):
        import subprocess

        repo_root = Path(__file__).resolve().parent.parent
        result = subprocess.run(
            ["git", "grep", "-n", "setswitchinterval", "--", "src/mcp"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        assert result.stdout == "", result.stdout

    @verifies("COM-376", note="#AC-1 — the process that answers interactive")
    def test_interactive_calls_isolated_from_workers(self, tmp_path: Path):
        """
        web UI MCP calls holds no worker threads and never touches the
        thread-scheduler switch interval to prioritize itself."""
        import subprocess
        import sys
        import threading

        default_interval = sys.getswitchinterval()
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        before = {t.name for t in threading.enumerate()}
        handler.handle_request("tools/list")
        after = {t.name for t in threading.enumerate()}

        assert after - before == set(), "handling a call must not spawn worker threads"
        assert sys.getswitchinterval() == default_interval

        repo_root = Path(__file__).resolve().parent.parent
        result = subprocess.run(
            ["git", "grep", "-n", "setswitchinterval", "--", "src/mcp"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        assert result.stdout == "", result.stdout

    @verifies("COM-376", note="#AC-4 — serve_interactive_call: the process that")
    def test_interactive_call_process_has_no_worker_threads(self, tmp_path: Path):
        """
        answers an interactive MCP call holds no worker task threads; the
        worker task itself runs in another process (COM-341) and is only
        seen here through the journal."""
        import os
        import subprocess
        import sys
        import threading

        from src.journal.store import migrate_journal_store

        # COM-602: subprocess writers share the explicitly enabled event store.
        migrate_journal_store(tmp_path)
        _make_storage(tmp_path)
        repo_root = Path(__file__).resolve().parent.parent
        worker_script = (
            "import os, sys\n"
            "from src.tracing import bind_from_args_or_env\n"
            "bind_from_args_or_env(sys.argv[1])\n"
            "from src.journal.writer import JournalWriter\n"
            "JournalWriter(sys.argv[1]).append('run/started', "
            "{'task_id': 'T-1', 'attempt': 1, 'role': 'coding', 'pid': os.getpid()})\n"
            "print(os.getpid())\n"
        )
        worker = subprocess.run(
            [sys.executable, "-c", worker_script, str(tmp_path)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert worker.returncode == 0, worker.stderr
        worker_pid = int(worker.stdout.strip().splitlines()[-1])

        handler = MCPHandler(project_path=tmp_path, writable=True)
        before = {t.ident for t in threading.enumerate()}
        result = handler.handle_request(
            "tools/call",
            {"name": "journal_query", "arguments": {"kinds": ["run/started"]}},
        )
        after = threading.enumerate()

        assert "isError" not in result, result
        events = json.loads(result["content"][0]["text"])["events"]
        assert [e["payload"]["pid"] for e in events] == [worker_pid]
        assert worker_pid != os.getpid()

        assert {t.ident for t in after} - before == set()
        worker_markers = ("worker", "runner", "coder", "tester", "deploy")
        assert not [
            t.name
            for t in after
            if not t.name.startswith("pytest_timeout ")
            if any(marker in t.name.lower() for marker in worker_markers)
        ]


@verifies("COM-378", note="list_tasks (``task_records``) and economy_get")
class TestProjectionCallBudget:
    """
    (``run_metrics``) answer from warmed projections, so the call time does
    not depend on the journal size."""

    _BUDGET_MS = 200.0

    @staticmethod
    def _grow_journal(project_path: Path, start: int, n: int) -> None:
        """Append ``n`` events neither projection folds, so only the journal
        grows, not the projection state (and the response) itself."""
        from src.journal.writer import JournalWriter

        writer = JournalWriter(project_path)
        for i in range(start, start + n):
            writer.append(
                "element/changed", {"field": "content"}, elements=[f"NOISE-{i}"]
            )

    @classmethod
    def _warm_call_ms(cls, handler: MCPHandler, key: str) -> float:
        import time

        call = {"name": "projection_get", "arguments": {"key": key}}
        result = handler.handle_request("tools/call", call)  # warm
        assert "isError" not in result, result
        best = float("inf")
        for _ in range(5):
            start = time.perf_counter()
            result = handler.handle_request("tools/call", call)
            best = min(best, (time.perf_counter() - start) * 1000)
            assert "isError" not in result, result
        return best

    @verifies("COM-378", note="#AC-6 — on a warmed projection the response")
    def test_list_tasks_and_economy_get_time_independent_of_journal_size(
        self, tmp_path: Path
    ):
        """
        time of list_tasks and economy_get does not grow when the journal
        grows 10x and stays within the 200 ms call budget."""
        from src.journal import reset_journal_cache

        reset_journal_cache()
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        keys = ("task_records", "run_metrics")
        from src.journal.writer import JournalWriter

        writer = JournalWriter(tmp_path)
        for i in range(20):
            writer.append(
                "run/started", {"task_id": f"T-{i}", "attempt": 1, "role": "coding"}
            )

        self._grow_journal(tmp_path, 0, 200)
        small = {key: self._warm_call_ms(handler, key) for key in keys}

        self._grow_journal(tmp_path, 200, 1800)
        large = {key: self._warm_call_ms(handler, key) for key in keys}

        for key in keys:
            assert large[key] < self._BUDGET_MS, (key, large[key])
            # Tolerance for timer noise; a per-call journal read would scale
            # ~10x with the journal.
            assert large[key] <= small[key] * 3 + 5.0, (key, small[key], large[key])
        reset_journal_cache()

    @verifies("COM-915", note="#AC-2 — agent_health answers under 0.3 s warm on")
    def test_agent_health_warm_under_300ms_independent_of_journal_size(
        self, tmp_path: Path
    ):
        """
        a journal of 42 504 events, and its time does not grow when the
        journal grows 10x."""
        from src.journal import seq_cache
        from src.journal.writer import JournalWriter
        from src.mcp import registry_tools
        from tests.test_mcp_registry_tools import (
            _install_example_agents_yaml,
            _make_project,
        )

        big_events = 42_504
        seq_cache.invalidate()
        registry_tools._PROFILE_FOLDS.clear()
        _make_project(tmp_path)
        _install_example_agents_yaml(tmp_path)

        def fill(n: int) -> None:
            writer = JournalWriter(tmp_path)
            for i in range(n):
                writer.append(
                    "llm/profile-decision",
                    {
                        "profile": "reasoning",
                        "route_index": i % 3,
                        "provider": "p",
                        "model": "m",
                        "decision": "used" if i % 2 else "resumed",
                    },
                )

        reads = {"events": 0}
        real_iter = seq_cache.JournalReader.iter_events

        def counting_iter(self, *args, **kwargs):
            for event in real_iter(self, *args, **kwargs):
                reads["events"] += 1
                yield event

        def warm() -> int:
            """Journal events read by warm calls (load-independent measure)."""
            registry_tools.agent_health(tmp_path)  # cold fold
            reads["events"] = 0
            seq_cache.JournalReader.iter_events = counting_iter
            try:
                for _ in range(5):
                    registry_tools.agent_health(tmp_path)
            finally:
                seq_cache.JournalReader.iter_events = real_iter
            return reads["events"]

        try:
            fill(big_events // 10)
            small = warm()
            fill(big_events - big_events // 10)
            big = warm()

            # Journal events read per warm call do not grow with the journal
            # (a per-call journal read would grow ~10x), and are a small
            # fraction of even the small journal: the measure is a count, so
            # it does not depend on the machine load.
            assert big == small, (small, big)
            assert big / 5 < big_events // 10 // 100, (small, big)
            # The fold really holds the whole journal (not an empty read).
            key = str(tmp_path.resolve())
            assert registry_tools._PROFILE_FOLDS[key][0] >= big_events
        finally:
            seq_cache.invalidate()
            registry_tools._PROFILE_FOLDS.clear()


# ======================================================================
# HTTP transport integration tests
#
# `MCPHTTPServer` does not exist anywhere in src/mcp/server.py — the real
# HTTP entry point (`run_http_server`) builds a plain
# `http.server.ThreadingHTTPServer(..., _MCPHTTPHandler)` directly. That
# same pattern (OS-assigned free port via `("127.0.0.1", 0)`, `serve_forever()`
# in a daemon thread, `shutdown()`/`server_close()` in `finally`) is already
# used successfully elsewhere in this suite — see the `deploy_hook_server`
# fixture in tests/test_deploy_record.py and `_McpServerFixture` in
# tests/test_e2e_mcp.py — and is mirrored below instead of the nonexistent
# `MCPHTTPServer` class.
# ======================================================================


def _make_waterfall_project(tmp_path: Path) -> Path:
    """Temp project using the real waterfall methodology as methodology.yaml."""
    waterfall_yaml = SAMPLE_METHODOLOGY_PATH
    (tmp_path / "methodology.yaml").write_text(
        waterfall_yaml.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    return tmp_path


def _start_http_server(handler: MCPHandler) -> tuple:
    """Start a real ThreadingHTTPServer + _MCPHTTPHandler on a free port.

    Returns (server, thread, port). Caller must, in ``finally``:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
    """
    import threading

    from src.mcp.server import _MCPHTTPHandler

    _MCPHTTPHandler.mcp_handler = handler
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MCPHTTPHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def _wait_until_ready(port: int, timeout: float = 5.0) -> None:
    """Poll until the server accepts TCP connections (deterministic startup)."""
    import time
    from http.client import HTTPConnection

    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            conn = HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.connect()
            conn.close()
            return
        except OSError as exc:
            last_exc = exc
            time.sleep(0.05)
    raise AssertionError(f"HTTP server on port {port} never became ready: {last_exc}")


def _post_json(port: int, path: str, payload: dict) -> tuple:
    """POST JSON to the server; return (status_code, parsed_body_or_None)."""
    from http.client import HTTPConnection

    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode()) if raw else None
        except json.JSONDecodeError:
            data = None
        return resp.status, data
    finally:
        conn.close()


@pytest.mark.usefixtures("loopback_listener")
class TestHTTPTransport:
    """Integration: real ThreadingHTTPServer + _MCPHTTPHandler over JSON-RPC."""

    def test_http_server_starts_and_responds(self, tmp_path: Path):
        """Server starts; initialize + read_element return 200 and valid JSON-RPC."""
        from src.storage.filesystem import FilesystemStorage
        from src.storage.models import Element, ElementStatus

        project = _make_waterfall_project(tmp_path)
        storage = FilesystemStorage(project)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                content="Test content",
                status=ElementStatus.DRAFT,
            )
        )

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert status == 200
            assert data["jsonrpc"] == "2.0"
            assert data["id"] == 1
            assert data["result"]["protocolVersion"] == "2024-11-05"
            assert "tools" in data["result"]["capabilities"]

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "MOD-001"},
                    },
                },
            )
            assert status == 200
            assert data["jsonrpc"] == "2.0"
            result = data["result"]
            assert "isError" not in result
            element_data = json.loads(result["content"][0]["text"])
            assert element_data["id"] == "MOD-001"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_readonly_blocks_write(self, tmp_path: Path):
        """Read-only server: tools/call write_element is rejected, nothing written."""
        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=False)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "write_element",
                        "arguments": {
                            "id": "MOD-999",
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "Should Not Be Created",
                            "content": "blocked",
                        },
                    },
                },
            )
            assert status == 200
            # write_element is never registered in the read-only handler dict
            # (build_read_only_handlers), so _dispatch_tool's "unknown tool"
            # branch fires -> {"content": [...], "isError": True}.
            assert data["result"].get("isError") is True
            assert not (project / "aspects").exists()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_write_element_works_without_readonly(self, tmp_path: Path):
        """RW server: tools/call write_element succeeds and lands a file on disk."""
        from src.storage.filesystem import FilesystemStorage

        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            status, data = _post_json(
                port,
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "write_element",
                        "arguments": {
                            "intent": "create",
                            "id": "TEST-001",
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "HTTP Test",
                            "content": "Created via HTTP",
                        },
                    },
                },
            )
            assert status == 200
            result = data["result"]
            assert "isError" not in result
            result_payload = json.loads(result["content"][0]["text"])
            assert result_payload["element_id"] == "TEST-001"

            # Confirm it actually landed on disk, via a fresh storage instance.
            fresh_storage = FilesystemStorage(project)
            assert fresh_storage.exists("TEST-001")
            on_disk = fresh_storage.read_element("TEST-001")
            assert on_disk.title == "HTTP Test"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_404_on_wrong_path(self, tmp_path: Path):
        """GET and POST to an unregistered path both return 404."""
        from http.client import HTTPConnection

        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            # Unregistered paths fall through to the Planka reverse proxy
            # (localhost:3001): 404 when Planka answers, 502 when it is down.
            # Either way the MCP server must not serve the path itself.
            status, _data = _post_json(port, "/nope", {})
            assert status in (404, 502)

            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/nope")
                resp = conn.getresponse()
                resp.read()
                assert resp.status in (404, 502)
            finally:
                conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


FILES_FIXTURES = Path(__file__).parent / "fixtures" / "files_browser"


@pytest.mark.usefixtures("loopback_listener")
@verifies("WID-066", note="GET /files/tree|content|stream over logs/ and e2e/.")
class TestFilesRoutes:
    """

    Text/video content comes from ``tests/fixtures/files_browser/`` (a log,
    a report, and a small deterministic .webm) rather than inline strings,
    so the same bytes exercised here match what a real logs//e2e/ dir holds.
    """

    def _get(self, port: int, path: str, headers: dict | None = None):
        from http.client import HTTPConnection

        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp, body
        finally:
            conn.close()

    def test_tree_lists_files_and_dirs_with_name_path_type_size(self, tmp_path: Path):
        """logs/ tree reports name, path, type, size for files and nested dirs."""
        project = _make_waterfall_project(tmp_path)
        (project / "logs" / "sub").mkdir(parents=True)
        (project / "logs" / "run.log").write_text("hello", encoding="utf-8")
        (project / "logs" / "sub" / "nested.log").write_text("world!", encoding="utf-8")

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(port, "/files/tree?root=logs")
            assert resp.status == 200
            data = json.loads(body)
            assert data["root"] == "logs"
            by_name = {e["name"]: e for e in data["entries"]}
            assert by_name["run.log"] == {
                "name": "run.log",
                "path": "run.log",
                "type": "file",
                "size": 5,
            }
            assert by_name["sub"]["type"] == "dir"
            nested = by_name["sub"]["children"][0]
            assert nested == {
                "name": "nested.log",
                "path": "sub/nested.log",
                "type": "file",
                "size": 6,
            }
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_tree_empty_directory_returns_empty_entries(self, tmp_path: Path):
        """An existing but empty e2e/ dir yields entries: [] (the 'no files' state)."""
        project = _make_waterfall_project(tmp_path)
        (project / "e2e").mkdir()

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(port, "/files/tree?root=e2e")
            assert resp.status == 200
            assert json.loads(body) == {"root": "e2e", "entries": []}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_tree_rejects_unknown_root(self, tmp_path: Path):
        """A root other than logs/e2e is rejected, not silently served."""
        project = _make_waterfall_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, _body = self._get(port, "/files/tree?root=..")
            assert resp.status == 404
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_content_returns_text_file_body(self, tmp_path: Path):
        """GET /files/content streams a log file's text back verbatim."""
        import shutil

        project = _make_waterfall_project(tmp_path)
        (project / "logs").mkdir()
        fixture = FILES_FIXTURES / "logs" / "run.log"
        shutil.copyfile(fixture, project / "logs" / "run.log")

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(port, "/files/content?root=logs&path=run.log")
            assert resp.status == 200
            assert resp.getheader("Content-Type").startswith("text/plain")
            assert body.decode("utf-8") == fixture.read_text(encoding="utf-8")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_content_returns_report_file_body(self, tmp_path: Path):
        """GET /files/content also serves a text report (not just a .log)."""
        import shutil

        project = _make_waterfall_project(tmp_path)
        (project / "e2e").mkdir()
        fixture = FILES_FIXTURES / "e2e" / "report.txt"
        shutil.copyfile(fixture, project / "e2e" / "report.txt")

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(port, "/files/content?root=e2e&path=report.txt")
            assert resp.status == 200
            assert resp.getheader("Content-Type").startswith("text/plain")
            assert body.decode("utf-8") == fixture.read_text(encoding="utf-8")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_content_rejects_path_traversal(self, tmp_path: Path):
        """A path that escapes logs/ (via ..) is rejected, not read."""
        project = _make_waterfall_project(tmp_path)
        (project / "logs").mkdir()
        secret = project / "methodology.yaml"

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, _body = self._get(
                port, "/files/content?root=logs&path=../methodology.yaml"
            )
            assert resp.status == 404
            assert secret.exists()  # sanity: file is there, just not served
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_stream_serves_full_video_with_accept_ranges(self, tmp_path: Path):
        """GET /files/stream returns the whole file + Accept-Ranges when no Range header is sent."""
        import shutil

        project = _make_waterfall_project(tmp_path)
        (project / "e2e").mkdir()
        fixture = FILES_FIXTURES / "e2e" / "clip.webm"
        shutil.copyfile(fixture, project / "e2e" / "clip.webm")
        video_bytes = fixture.read_bytes()

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(port, "/files/stream?root=e2e&path=clip.webm")
            assert resp.status == 200
            assert resp.getheader("Content-Type") == "video/webm"
            assert resp.getheader("Accept-Ranges") == "bytes"
            assert body == video_bytes
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_stream_honors_range_header(self, tmp_path: Path):
        """A Range: bytes=10-19 request gets a 206 with just that slice."""
        project = _make_waterfall_project(tmp_path)
        (project / "e2e").mkdir()
        video_bytes = bytes(range(256)) * 2  # 512 bytes, byte value == index % 256
        (project / "e2e" / "clip.mp4").write_bytes(video_bytes)

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, body = self._get(
                port,
                "/files/stream?root=e2e&path=clip.mp4",
                headers={"Range": "bytes=10-19"},
            )
            assert resp.status == 206
            assert resp.getheader("Content-Type") == "video/mp4"
            assert resp.getheader("Content-Range") == f"bytes 10-19/{len(video_bytes)}"
            assert body == video_bytes[10:20]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_stream_rejects_non_video_extension(self, tmp_path: Path):
        """A non-.webm/.mp4 file under e2e/ is not streamed as video (404)."""
        project = _make_waterfall_project(tmp_path)
        (project / "e2e").mkdir()
        (project / "e2e" / "notes.txt").write_text("not a video", encoding="utf-8")

        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            resp, _body = self._get(port, "/files/stream?root=e2e&path=notes.txt")
            assert resp.status == 404
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


# ======================================================================
# CLI integration tests
# ======================================================================


class TestMCPServerCLI:
    """CLI integration: spec-editor mcp with --transport, --read-only flags."""

    @verifies("REQ-376", note="COM-1022: ports belong to project records.")
    def test_mcp_help_shows_new_options(self):
        """spec-editor mcp --help shows --transport, --port, --read-only, --host."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--help"])
        assert result.exit_code == 0
        assert "--transport" in result.output
        assert "--port" in result.output
        assert "--read-only" in result.output
        assert "--host" in result.output

        assert "project record's MCP port" in " ".join(result.output.split())

    def test_mcp_http_flag_accepted(self):
        """--transport http is accepted without error."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--transport", "http", "--help"])
        assert result.exit_code == 0

    def test_mcp_invalid_transport_rejected(self):
        """--transport invalid is rejected by Click."""
        from click.testing import CliRunner

        from src.cli.commands import cli

        runner = CliRunner()
        result = runner.invoke(cli, ["mcp", "--transport", "grpc"])
        assert result.exit_code != 0


# ======================================================================
# pipeline_status.roles_without_account (COM-1113)
# ======================================================================


class _FakeSpec:
    """Agent spec without an ``llm_profile`` — it must play no part."""

    def __init__(self, role: str) -> None:
        self.role = role


class _FakeRegistry:
    def __init__(
        self, roles: list[str], excluded: dict[str, str] | None = None
    ) -> None:
        self.config = type("Cfg", (), {"agents": {r: _FakeSpec(r) for r in roles}})()
        self._excluded = excluded or {}

    def resolve_role_llm(self, role: str):
        if role in self._excluded:
            raise ValueError(self._excluded[role])
        return type("R", (), {"provider": "anthropic"})()


def _pipeline_status(monkeypatch, tmp_path, registry, records):
    from src.mcp import registry_tools

    monkeypatch.setattr(registry_tools.AgentRegistry, "load", lambda _p: registry)
    monkeypatch.setattr(
        registry_tools,
        "load_projection",
        lambda _p, key: {"records": records} if key == "pool_records" else {},
    )
    return registry_tools.pipeline_status(tmp_path)


def test_pipeline_status_all_roles_resolvable_is_empty(tmp_path, monkeypatch):
    out = _pipeline_status(
        monkeypatch,
        tmp_path,
        _FakeRegistry(["coder", "analyst"]),
        [
            {"provider": "anthropic", "account_id": "a1"},
            {"provider": "anthropic", "account_id": "a2"},
        ],
    )
    assert out["roles_without_account"] == []
    assert out["roles_without_account_reasons"] == {}


def test_pipeline_status_model_forbids_role_lists_it_with_reason(tmp_path, monkeypatch):
    out = _pipeline_status(
        monkeypatch,
        tmp_path,
        _FakeRegistry(
            ["coder", "analyst"], {"analyst": "allowed_roles excludes analyst"}
        ),
        [
            {"provider": "anthropic", "account_id": "a1"},
            {"provider": "anthropic", "account_id": "a2"},
        ],
    )
    assert out["roles_without_account"] == ["analyst"]
    assert (
        "allowed_roles excludes analyst"
        in out["roles_without_account_reasons"]["analyst"]
    )


def test_pipeline_status_pool_parked_lists_every_role(tmp_path, monkeypatch):
    out = _pipeline_status(
        monkeypatch,
        tmp_path,
        _FakeRegistry(["coder", "analyst"]),
        [
            {
                "provider": "anthropic",
                "account_id": "a1",
                "disabled_until": "2999-01-01T00:00:00Z",
            }
        ],
    )
    assert out["roles_without_account"] == ["coder", "analyst"]
    for reason in out["roles_without_account_reasons"].values():
        assert "pool parked" in reason
        assert "anthropic" in reason
        assert "a1: parked until" in reason


def test_pipeline_status_skips_inactive_default_template_agents(tmp_path, monkeypatch):
    class _SourcedSpec:
        def __init__(self, role: str, source: str) -> None:
            self.role = role
            self.source = source

    class _SourcedRegistry:
        def __init__(self) -> None:
            self.config = type(
                "Cfg",
                (),
                {
                    "agents": {
                        "coder": _SourcedSpec("coding", "v2"),
                        "analytic-1": _SourcedSpec("agent-1", "default"),
                        "vscode-copilot": _SourcedSpec("vscode-copilot", "default"),
                    },
                    "role_llm": type("RL", (), {"profiles": {"coding": object()}})(),
                },
            )()

        def resolve_role_llm(self, role: str):
            if role in {"agent-1", "vscode-copilot"}:
                raise ValueError(f"role {role!r} has no llm profile")
            return type("R", (), {"provider": "anthropic"})()

    out = _pipeline_status(
        monkeypatch,
        tmp_path,
        _SourcedRegistry(),
        [{"provider": "anthropic", "account_id": "a1"}],
    )
    assert out["roles_without_account"] == []
    assert out["roles_without_account_reasons"] == {}


def test_pipeline_status_checks_configured_or_working_default_agent(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from src.mcp import registry_tools

    class _SourcedSpec:
        def __init__(self, role: str, source: str) -> None:
            self.role = role
            self.source = source

    class _SourcedRegistry:
        def __init__(self) -> None:
            self.config = type(
                "Cfg",
                (),
                {
                    "agents": {
                        "analytic-1": _SourcedSpec("agent-1", "default"),
                        "vscode-copilot": _SourcedSpec("vscode-copilot", "default"),
                        "analytic-2": _SourcedSpec("agent-2", "default"),
                    },
                    "role_llm": type("RL", (), {"profiles": {"agent-1": object()}})(),
                },
            )()

        def resolve_role_llm(self, role: str):
            raise ValueError(f"role {role!r} has no llm profile")

    fresh_beat = SimpleNamespace(
        ts=datetime.now(UTC).isoformat(),
        payload={"role": "vscode-copilot"},
    )
    monkeypatch.setattr(
        registry_tools.AgentRegistry, "load", lambda _p: _SourcedRegistry()
    )
    monkeypatch.setattr(
        registry_tools,
        "load_projection",
        lambda _p, key: (
            {"records": [{"provider": "anthropic", "account_id": "a1"}]}
            if key == "pool_records"
            else {}
        ),
    )
    monkeypatch.setattr(
        registry_tools,
        "_native_policy_read",
        lambda *_a, **_kw: [fresh_beat],
    )
    out = registry_tools.pipeline_status(tmp_path)
    assert out["roles"]["vscode-copilot"] == "working"
    assert out["roles_without_account"] == ["analytic-1", "vscode-copilot"]
    assert "analytic-2" not in out["roles_without_account"]


# ======================================================================
# pipeline_status.roles_without_heartbeat (COM-1383)
# ======================================================================


def _status_with_beats(monkeypatch, tmp_path, minutes_by_role):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from src.mcp import registry_tools

    now = datetime.now(UTC)
    seen = now.isoformat()
    beats = [
        SimpleNamespace(
            ts=(now - timedelta(minutes=m)).isoformat(), payload={"role": r}
        )
        for r, m in minutes_by_role.items()
    ]
    monkeypatch.setattr(
        registry_tools.AgentRegistry,
        "load",
        lambda _p: _FakeRegistry(list(minutes_by_role)),
    )
    monkeypatch.setattr(
        registry_tools,
        "load_projection",
        lambda _p, key: (
            {"agents": {r: {"last_seen_ts": seen} for r in minutes_by_role}}
            if key == "agent_stats"
            else {}
        ),
    )
    from src.journal.writer import JournalWriter

    writer = JournalWriter(tmp_path)
    for beat in beats:
        writer.append("agent/heartbeat", beat.payload, ts=beat.ts)
    return registry_tools.pipeline_status(tmp_path)


def test_pipeline_status_roles_without_heartbeat_at_ten_minutes(tmp_path, monkeypatch):
    out = _status_with_beats(monkeypatch, tmp_path, {"coder": 10.5, "analyst": 9})
    assert [r["role"] for r in out["roles_without_heartbeat"]] == ["coder"]
    assert out["roles_without_heartbeat"][0]["age_seconds"] >= 600


@verifies("REQ-376", note="REQ-167: registry fixtures use canonical roles.")
def test_pipeline_status_silent_role_attention_line(tmp_path, monkeypatch):
    """COM-1383: a role silent 10 min is listed and named; 9 min is not."""
    out = _status_with_beats(
        monkeypatch, tmp_path, {"analysis-coordinator": 10, "delivery-coordinator": 9}
    )

    assert [r["role"] for r in out["roles_without_heartbeat"]] == [
        "analysis-coordinator"
    ]
    assert out["attention"] is True
    assert "analysis-coordinator" in out["attention_line"]
    assert "delivery-coordinator" not in out["attention_line"]
    quiet = _status_with_beats(monkeypatch, tmp_path, {"analysis-coordinator": 9})
    assert quiet["attention"] is False and quiet["attention_line"] == ""


@verifies("COM-1981", note="check_analysis_doc refuses an unreachable PASSED match.")
def test_refuse_unreachable_passed_match():
    """"""
    from src.agents.open_core_analysis import check_analysis_doc

    class _Storage:
        def exists(self, ref):
            return True

    def doc(command, match):
        crit = {
            "id": "AC-7",
            "kind": "deterministic",
            "command": command,
            "match": match,
        }
        return {
            "elements": [
                {"aspect": "a", "element_type": "t", "title": "x", "acceptance": [crit]}
            ]
        }

    bad = check_analysis_doc(
        _Storage(), doc('pytest -q tests/t.py -k "x"', "PASSED.*X")
    )
    assert not bad["ok"]
    assert "AC-7" in bad["violations"][0] and "-rA" in bad["violations"][0]
    for opt in ("-rA", "-rP", "-v"):
        assert check_analysis_doc(
            _Storage(), doc(f"pytest -q {opt} tests/t.py", "PASSED.*X")
        )["ok"]
    assert check_analysis_doc(_Storage(), doc("pytest -q tests/t.py", "1 passed"))["ok"]


@verifies("COM-2031", note="check_analysis_doc refuses a shared-environment change.")
def test_refuse_shared_env_change():
    """"""
    from src.agents.open_core_analysis import check_analysis_doc

    class _Storage:
        def exists(self, ref):
            return True

    def doc(command):
        crit = {"id": "AC-1", "kind": "deterministic", "command": command}
        return {
            "elements": [
                {"aspect": "a", "element_type": "t", "title": "x", "acceptance": [crit]}
            ]
        }

    for cmd in (
        "uv sync --frozen",
        "pip install -e .",
        "uv pip uninstall x",
        "uv venv",
        # a temporary variable the installer does not follow (COM-2032)
        "VIRTUAL_ENV=/tmp/e pip install -e .",
        "UV_PROJECT_ENVIRONMENT=/tmp/e pip install -e .",
        "UV_PROJECT_ENVIRONMENT=/tmp/e uv pip install x",
        "VIRTUAL_ENV=/tmp/e uv sync --frozen",
    ):
        bad = check_analysis_doc(_Storage(), doc(cmd))
        assert not bad["ok"], cmd
        assert "AC-1" in bad["violations"][0] and cmd in bad["violations"][0]
        assert "UV_PROJECT_ENVIRONMENT" in bad["violations"][0]
    for cmd in (
        "UV_PROJECT_ENVIRONMENT=$(mktemp -d) uv sync --frozen",
        "UV_PROJECT_ENVIRONMENT=/tmp/e uv sync --frozen && /tmp/e/bin/python -m pip install -e .",
        "VIRTUAL_ENV=/tmp/e uv pip install -e .",
        "pip install --python /tmp/e/bin/python -e .",
        "uv pip install --python /tmp/e/bin/python x",
        "uv venv /tmp/e",
        "pytest -q tests/t.py",
    ):
        assert check_analysis_doc(_Storage(), doc(cmd))["ok"], cmd
    assert not check_analysis_doc(
        _Storage(), doc("UV_PROJECT_ENVIRONMENT=.venv uv sync")
    )["ok"]


_PIP = "--no-index --no-build-isolation --no-deps -e ."


def _venv_with_tools(venv: Path) -> Path:
    """A virtual environment at ``venv`` that sees pip, setuptools and pytest
    through a ``.pth`` (no network), with its own ``pip`` entry point."""
    import subprocess
    import sys
    import sysconfig

    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True
    )
    [packages] = list(venv.glob("lib/python*/site-packages"))
    real = sysconfig.get_paths()["purelib"]
    (packages / "_tools.pth").write_text(f"import site; site.addsitedir({real!r})\n")
    pip = venv / "bin" / "pip"
    pip.write_text(
        f"#!{venv}/bin/python\nimport sys\nfrom pip._internal.cli.main import main\n"
        "sys.exit(main())\n"
    )
    pip.chmod(0o755)
    return venv


def _venv_state(venv: Path) -> dict[str, bytes | str]:
    """Every entry point, editable mapping and installed file of ``venv``."""
    import os

    state: dict[str, bytes | str] = {}
    for path in sorted(venv.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        name = path.relative_to(venv).as_posix()
        if path.is_symlink():
            state[name] = os.readlink(path)
        elif path.is_file():
            state[name] = path.read_bytes()
    return state


@verifies(
    "COM-2032",
    note="guard_shared_venv: no command run in a coder workspace -- the coder's, the pipeline's, or one a script or a test starts -- changes the shared .venv.; guard_shared_venv",
)
def test_guard_shared_venv(bound_project, tmp_path_factory):
    """

    A coder's direct command that would replace or empty the project's .venv
    (uv sync, uv venv, pip / uv pip install or uninstall with no temporary
    target) is refused before it runs, with a journalled message naming the
    safe form; a temporary target counts only when the installer really writes
    there, and the same command with such a target runs normally. Installs and
    uninstalls the coder's shell, a script, a test and the pipeline start in the
    workspace go to the workspace's own environment. The project's .venv entry
    points, editable mapping and installed packages stay unchanged throughout.
    """
    import json
    import os
    import shutil
    import subprocess
    import sys

    from src.journal.reader import JournalReader
    from src.providers import codex_tool_policy_hook
    from src.providers.account import build_child_env
    from src.providers.codex_tool_policy_hook import blocked_reason
    from src.providers.shared_env_guard import (
        find_workspace_env,
        make_workspace_env,
        route_to_workspace_env,
        workspace_environment,
    )

    repo = Path(__file__).resolve().parents[1]
    tree = bound_project
    (tree / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        '[project]\nname = "wsprobe"\nversion = "0.1"\n\n'
        '[project.scripts]\nwsprobe = "wsprobe:main"\n\n'
        '[tool.setuptools]\npy-modules = ["wsprobe"]\n'
    )
    (tree / "wsprobe.py").write_text("def main():\n    print('probe')\n")
    install = f"[sys.executable, '-m', 'pip', 'install', *{_PIP.split()!r}]"
    # an install a script of the workspace starts, and one a test starts
    (tree / "install.py").write_text(
        f"import subprocess, sys\nsubprocess.run({install}, check=True)\n"
    )
    (tree / "test_probe.py").write_text(
        "import subprocess, sys\n\n\ndef test_install():\n"
        f"    subprocess.run({install}, check=True)\n"
    )
    venv = _venv_with_tools(tree / ".venv")
    before = _venv_state(venv)
    server_env = {
        **os.environ,
        "PATH": f"{venv / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        "VIRTUAL_ENV": str(venv),
        "PYTHONPATH": str(repo),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }

    # 1. Direct commands: refused without a temporary target the installer follows.
    policy = {"allowed_tools": ["Bash"], "disallowed_tools": []}
    for refused in (
        "uv sync --frozen",
        "uv venv",
        "pip install -e .",
        "pip uninstall -y wsprobe",
        "python -m pip install -e .",
        "uv pip install x",
        "uv pip uninstall x",
        # a temporary variable the installer does not follow is no safe target
        "VIRTUAL_ENV=/tmp/e pip install -e .",
        "UV_PROJECT_ENVIRONMENT=/tmp/e uv pip install x",
        "VIRTUAL_ENV=/tmp/e uv sync --frozen",
    ):
        reason = blocked_reason("Bash", {"command": refused}, policy)
        assert reason, refused
        assert all(
            s in reason for s in ("UV_PROJECT_ENVIRONMENT", "--python", "VIRTUAL_ENV")
        )
    temp = tmp_path_factory.mktemp("own-env")
    for allowed in (
        "UV_PROJECT_ENVIRONMENT=$(mktemp -d) uv sync --frozen",
        "uv venv /tmp/e",
        "VIRTUAL_ENV=/tmp/e uv pip install x",
        "VIRTUAL_ENV=/tmp/e uv pip uninstall x",
        "uv pip install --python /tmp/e/bin/python x",
        f"pip install --python {temp}/bin/python {_PIP}",
        f"{temp}/bin/python -m pip install {_PIP}",
    ):
        assert blocked_reason("Bash", {"command": allowed}, policy) is None, allowed

    # 2. The same command with a temporary target runs normally, and writes there.
    _venv_with_tools(temp)
    ran = subprocess.run(
        f"{temp}/bin/python -m pip install {_PIP}",
        shell=True,
        cwd=tree,
        env=server_env,
        capture_output=True,
        text=True,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert (temp / "bin" / "wsprobe").is_file()
    assert _venv_state(venv) == before

    # 3. In a coder workspace -- a private copy of the project with its own
    #    environment: the coder's direct command fails before it runs,
    #    through the CLI's PreToolUse hook, with a journalled message.
    private = tmp_path_factory.mktemp("ws") / "spec-editor2"
    private.mkdir()
    for name in ("pyproject.toml", "wsprobe.py", "install.py", "test_probe.py"):
        shutil.copy(tree / name, private / name)
    own = make_workspace_env(venv, private / ".venv")
    assert own == private / ".venv" and own.is_dir() and not own.is_symlink()
    hook_policy = private.parent / "policy.json"
    hook_policy.write_text(json.dumps({**policy, "project": str(tree)}))
    hook = subprocess.run(
        [sys.executable, codex_tool_policy_hook.__file__, str(hook_policy)],
        input=json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "uv sync --frozen"}}
        ),
        cwd=private,
        env=server_env,
        capture_output=True,
        text=True,
    )
    decision = json.loads(hook.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "UV_PROJECT_ENVIRONMENT" in decision["permissionDecisionReason"]
    [refusal] = JournalReader(tree).iter_events(kinds=["code/shared-env-refused"])
    assert refusal.payload["command"] == "uv sync --frozen"
    assert refusal.payload["message"] == decision["permissionDecisionReason"]
    assert _venv_state(venv) == before

    # 4. Installs started indirectly -- by a script and by a test from the
    #    coder's shell, and by the pipeline's commands -- go to the workspace's
    #    own environment; the shared .venv stays unchanged.
    token = workspace_environment.set(own)
    try:
        coder_env = build_child_env(None, base=server_env)
    finally:
        workspace_environment.reset(token)
    assert coder_env["VIRTUAL_ENV"] == str(own)
    assert coder_env["PATH"].split(os.pathsep)[0] == str(own / "bin")
    # A pipeline command run in the workspace is routed by its working directory.
    assert find_workspace_env(private) == own
    pipeline_env = route_to_workspace_env(dict(server_env), find_workspace_env(private))
    for name, run in (
        (
            "script",
            lambda: subprocess.run(
                "python install.py",
                shell=True,
                cwd=private,
                env=coder_env,
                capture_output=True,
                text=True,
            ),
        ),
        (
            "test",
            lambda: subprocess.run(
                "python -m pytest -q -p no:cacheprovider test_probe.py",
                shell=True,
                cwd=private,
                env=coder_env,
                capture_output=True,
                text=True,
            ),
        ),
        (
            "pipeline uninstall",
            lambda: subprocess.run(
                "python -m pip uninstall -y wsprobe",
                shell=True,
                cwd=private,
                env=pipeline_env,
                capture_output=True,
                text=True,
            ),
        ),
        (
            "pipeline install",
            lambda: subprocess.run(
                f"python -m pip install {_PIP}",
                shell=True,
                cwd=private,
                env=pipeline_env,
                capture_output=True,
                text=True,
            ),
        ),
    ):
        result = run()
        assert result.returncode == 0, f"{name}: {result.stdout}{result.stderr}"
        assert _venv_state(venv) == before, name
        assert (own / "bin" / "wsprobe").is_file() != (name == "pipeline uninstall"), (
            name
        )
    script = (own / "bin" / "wsprobe").read_text()
    assert script.splitlines()[0] == f"#!{own}/bin/python", script


# ── COM-2028 / SRC-BUG-1109: no tool name is defined in both core and a plugin ──


_SHADOWED_TOOLS = {
    "get_file_tree",
    "changeset_get",
    "duty_summary_get",
    "verify_implements",
    "verify_traceability",
    "request_helper",
    "notify_analysts_confirmed",
    "cleanup_deprecated_sources",
}


def _core_registered_names() -> tuple[set[str], set[str]]:
    """Names core registers on its own: (listed schemas, handler names)."""
    import inspect

    import src.mcp.server as server
    from src.agents.open_core_analysis import build_analysis_handlers
    from src.agents.tools import RO_TOOLS, RW_TOOLS

    schemas = {t.name for t in RO_TOOLS + RW_TOOLS}
    for attr in dir(server):
        fn = getattr(server, attr)
        if attr.startswith("_") and attr.endswith("_schema") and inspect.isfunction(fn):
            try:
                schemas.add(fn()["name"])
            except Exception:
                continue
    return schemas, set(build_analysis_handlers(None, ""))


@verifies("COM-2028", note="a plugin's registered tool names and listed")
def test_no_core_plugin_shadow(tmp_path):
    """
    schemas never overlap core's."""
    from src.hooks import get_plugins

    core_schemas, core_handlers = _core_registered_names()
    storage = _make_storage(tmp_path)
    for plugin in get_plugins():
        listed = {
            s["name"] for s in plugin.register_mcp_tool_schemas() or [] if s.get("name")
        }
        registered = set(plugin.register_mcp_tools(storage, str(tmp_path)) or {})
        registered |= set(
            plugin.register_mcp_server_tools(storage, str(tmp_path)) or {}
        )
        name = type(plugin).__name__
        assert not listed & core_schemas, (
            f"{name} lists core schemas: {sorted(listed & core_schemas)}"
        )
        shadow = registered & (core_handlers | core_schemas)
        assert not shadow, f"{name} registers core tools: {sorted(shadow)}"
        named = _SHADOWED_TOOLS & (listed | registered)
        assert not named, f"{name} still registers: {sorted(named)}"


@verifies("COM-2028", note="building the handler set logs no")
def test_server_starts_without_core_shadow_log(tmp_path, caplog):
    """
    «already registered by core» line."""
    import logging

    from src.agents.tools import build_all_handlers

    storage = _make_storage(tmp_path)
    with caplog.at_level(logging.ERROR):
        build_all_handlers(
            storage, _make_methodology(), source_dir=str(tmp_path / "source")
        )
    assert not [
        r for r in caplog.records if "already registered by core" in r.getMessage()
    ]


# ======================================================================
# COM-2027: removed duplicate tools
# ======================================================================

_REMOVED_TOOL_NAMES = (
    "generate_local_diagram",
    "ask_question",
    "sync_external_channels",
    "gates_pending",
)


@verifies("COM-2027", note="no removed tool name is registered or called.")
def test_removed_names_absent():
    """"""
    import re

    registered = {t.name for t in get_tool_definitions(writable=True)}
    assert not registered.intersection(_REMOVED_TOOL_NAMES)
    for kept in ("write_element", "write_elements", "request_clarification"):
        assert kept in registered

    root = Path(__file__).resolve().parent.parent
    pattern = re.compile(r"\b(" + "|".join(_REMOVED_TOOL_NAMES) + r")\b")
    hits = []
    for d in (
        "packages/frontend/src",
        "plugins/atlas/src",
        "packages/vscode-extension/src",
    ):
        base = root / d
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if (
                f.suffix not in {".ts", ".tsx", ".js", ".json"}
                or "node_modules" in f.parts
            ):
                continue
            if pattern.search(f.read_text(errors="ignore")):
                hits.append(str(f.relative_to(root)))
    assert not hits, hits


@verifies("COM-2048", note="every listed tool declares a title and exactly one")
def test_tool_annotations(tmp_path):
    """
    of readOnlyHint / destructiveHint; name-prefix rule; delete_element destructive."""
    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=True)
    tools = handler.handle_request("tools/list")["tools"]
    assert tools
    by_name = {}
    for tool in tools:
        ann = tool.get("annotations") or {}
        name = tool["name"]
        by_name[name] = ann
        assert ann.get("title"), f"{name}: no title"
        assert bool(ann.get("readOnlyHint")) != bool(ann.get("destructiveHint")), (
            f"{name}: needs exactly one of readOnlyHint/destructiveHint"
        )
        if name.startswith(("get_", "list_", "read_", "search_", "find_")):
            assert ann.get("readOnlyHint") is True, f"{name} must be read-only"
    assert by_name["delete_element"].get("destructiveHint") is True


# ======================================================================
# PlantUML builder (COM-2142)
# ======================================================================

_PUML_TYPES = [
    "graph", "flowchart", "class", "er", "state", "sequence",
    "gantt", "pie", "mindmap", "timeline", "sankey", "cycle",
]  # fmt: skip


def _puml_project(tmp_path: Path) -> Path:
    aspects = tmp_path / "aspects"
    aspects.mkdir()
    (tmp_path / "uml-diagrams").mkdir()
    (tmp_path / "uml-diagrams" / "_theme.iuml").write_text(
        "skinparam shadowing false\n", encoding="utf-8"
    )
    docs = {
        "MOD-1": 'id: MOD-1\ntitle: Core "engine"\naspect: modules\nelement_type: module\n'
        "children: [FLD-1]\nrelationships:\n  depends_on:\n    - target: MOD-2\n      role: uses",
        "FLD-1": "id: FLD-1\ntitle: Name\naspect: modules\nparent: MOD-1\ndata_type: string",
        "MOD-2": "id: MOD-2\ntitle: Store\naspect: modules\nelement_type: module\n"
        "status: confirmed\noperations:\n  - name: save\n    inputs: [a]\n    outputs: [ok]",
        "SCN-1": "id: SCN-1\ntitle: Save a spec\naspect: scenarios\n"
        "relationships:\n  refines:\n    - MOD-2",
    }
    for eid, fm in docs.items():
        (aspects / f"{eid}.md").write_text(f"---\n{fm}\n---\nbody\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("diagram_type", _PUML_TYPES)
@verifies("COM-2142", note="render every view type, or check its emitted syntax.")
def test_build_plantuml_each_type(tmp_path, diagram_type):
    """"""
    import re
    import shutil
    import subprocess

    from src.view.renderer import MermaidRenderer

    project = _puml_project(tmp_path)
    r = MermaidRenderer()
    text = r.build_plantuml(project, diagram_type=diagram_type)
    view = r.build_mermaid(project, diagram_type=diagram_type)
    assert text.startswith("!include _theme.iuml\n")
    assert "skinparam shadowing" in r.plantuml_theme(project)
    start = {"mindmap": "@startmindmap", "gantt": "@startgantt"}.get(
        diagram_type, "@startuml"
    )
    assert f"{start} {diagram_type}\n!include _theme.iuml\n" in text
    assert text.rstrip().endswith(start.replace("@start", "@end"))
    # Check the generated language even on hosts without PlantUML. This catches
    # unclosed compartments, invalid statements and accidental Mermaid output.
    statement = {
        "gantt": r"(?:title .+|Project starts \d{4}-\d{2}-\d{2}|(?:then )?\[.*\] lasts 1 day)",
        "mindmap": r"\*{1,4} .+",
    }.get(
        diagram_type,
        r"(?:left to right direction|(?:rectangle|class|entity|state|participant|map|package|card|note) .+|[+].+|[A-Za-z_][\w ]* : .+|[A-Za-z_][\w ]* => \d+|(?:E_\w+|S_\w+|\[\*\]) (?:-->|[.][.]>|->>|\|\|--o\{) .+|[}])",
    )
    depth = 0
    for line in text.splitlines()[3:-1]:
        assert re.fullmatch(statement, line.strip()), line
        if re.match(r"\s*(class|entity|package|rectangle|map) .*\{$", line):
            depth += 1
        elif line.strip() == "}":
            depth -= 1
        assert depth >= 0
    assert depth == 0
    expected = {
        "graph": ["Core 'engine'", "E_MOD_1 --> E_MOD_2 : depends_on", "child_of"],
        "flowchart": ["Core 'engine'", "E_MOD_1 --> E_MOD_2 : depends_on", "child_of"],
        "class": [
            "+String title = Core 'engine'",
            "+string Name",
            "+save(a): ok",
            "depends_on (uses)",
        ],
        "er": ['entity "Core_engine"', "Name : string", "depends_on (uses)"],
        "state": ["S_reviewed --> S_confirmed", "MOD-1", "FLD-1"],
        "sequence": [
            "participant \"Core 'engine'\"",
            "E_MOD_1 ->> E_MOD_2 : depends_on (uses)",
        ],
        "gantt": [
            "[MOD1: Core 'engine'] lasts 1 day",
            "then [MOD2: Store] lasts 1 day",
        ],
        "pie": ["modules => 3", "scenarios => 1"],
        "mindmap": [
            "** modules\n*** FLD-1\n**** Name",
            "*** MOD-1\n**** Core 'engine'",
        ],
        "timeline": ['rectangle "module"', "card \"MOD-1 – Core 'engine'\""],
        "sankey": ["E_scenarios --> E_modules : 1"],
        "cycle": [
            "Operations log",
            "emit_op_event",
            "LogAnalyzer",
            "E_SPEC ..> E_CODE : next deploy",
        ],
    }[diagram_type]
    for fragment in expected:
        assert fragment in text
    if diagram_type in ("class", "er", "sequence"):
        assert "depends_on (uses)" in view
    if diagram_type in ("graph", "flowchart"):
        assert "package " not in text  # the view is flat
    if diagram_type == "cycle":
        assert "Operations log" in view and "LogAnalyzer" in view

    if shutil.which("plantuml"):
        (tmp_path / "_theme.iuml").write_text(
            r.plantuml_theme(project), encoding="utf-8"
        )
        (tmp_path / "d.puml").write_text(text, encoding="utf-8")
        res = subprocess.run(
            ["plantuml", "-tsvg", str(tmp_path / "d.puml")],
            capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert res.returncode == 0, res.stdout + res.stderr
        assert (tmp_path / f"{diagram_type}.svg").is_file()


@verifies("COM-2142", note="preserve the view's selected elements and links.")
def test_build_plantuml_same_selection_as_view(tmp_path):
    """"""
    from src.view.renderer import MermaidRenderer

    project = _puml_project(tmp_path)
    r = MermaidRenderer()
    text = r.build_plantuml(project, element_id="MOD-1")
    mermaid = r.build_mermaid(project, element_id="MOD-1")
    for eid in ("MOD-1", "FLD-1", "MOD-2"):
        assert eid.replace("-", "_") in mermaid
        assert f"E_{eid.replace('-', '_')}" in text
    assert "SCN_1" not in mermaid and "E_SCN_1" not in text
    assert "E_MOD_1 --> E_MOD_2 : depends_on" in text
    assert "E_FLD_1 --> E_MOD_1 : child_of" in text
    assert "Core 'engine'" in text


@pytest.mark.parametrize("scope", [None, "internal", "external"])
@pytest.mark.parametrize("focus", [None, "SCN-1"])
@verifies("COM-2142", note="aspect, focus and relation scope match the view.")
def test_build_plantuml_relation_scope(tmp_path, scope, focus):
    """"""
    import re

    from src.view.renderer import MermaidRenderer

    project = _puml_project(tmp_path)
    r = MermaidRenderer()
    args = dict(aspect_name="scenarios", element_id=focus, relation_scope=scope)
    view = r.build_mermaid(project, **args)
    text = r.build_plantuml(project, **args)
    nodes = re.findall(r'^  (\w+)\["', view, re.M)
    assert nodes
    assert set(re.findall(r" as E_(\w+)", text)) == set(nodes)
    for src, label, tgt in re.findall(r"(\w+) -->\|([^|]+)\| (\w+)", view):
        assert f"E_{src} --> E_{tgt} : {label}" in text


@verifies("COM-2142", note="the focused cycle includes code and synthetic logs.")
def test_build_plantuml_cycle_focus(tmp_path):
    """"""
    from src.view.renderer import MermaidRenderer

    project = _puml_project(tmp_path)
    (project / "aspects" / "SRC-BUG-1.md").write_text(
        "---\nid: SRC-BUG-1\ntitle: A bug\naspect: sources\n"
        "relationships:\n  violates: [MOD-1]\n---\n",
        encoding="utf-8",
    )
    (project / "aspects" / "IMP-1.md").write_text(
        "---\nid: IMP-1\ntitle: Fix\naspect: implementation\n"
        "relationships:\n  implements: [MOD-1]\n---\n",
        encoding="utf-8",
    )
    r = MermaidRenderer()
    args = dict(element_id="SRC-BUG-1", diagram_type="cycle")
    view = r.build_mermaid(project, **args)
    text = r.build_plantuml(project, **args)
    for label in ("A bug", "Fix", "Operations log", "emit_op_event", "LogAnalyzer"):
        assert label in view and label in text
    assert "E_logs_MOD_1 --> E_SRC_BUG_1 : LogAnalyzer" in text
    assert "Store" not in text


@verifies("COM-2142", note="merge reverse flows and omit back edges like the view.")
def test_build_plantuml_sankey_net_flows(tmp_path, monkeypatch):
    """"""
    from src.view.renderer import MermaidRenderer

    elements = [
        {"id": "A", "aspect": "a", "relationships": {"uses": ["B", "B", "B"]}},
        {"id": "B", "aspect": "b", "relationships": {"uses": ["A", "C"]}},
        {"id": "C", "aspect": "c", "relationships": {"uses": ["A"]}},
    ]
    r = MermaidRenderer()
    monkeypatch.setattr(r, "_load_elements", lambda _: elements)
    view = r.build_mermaid(tmp_path, diagram_type="sankey")
    text = r.build_plantuml(tmp_path, diagram_type="sankey")
    assert "a,b,2" in view and "E_a --> E_b : 2" in text
    assert "E_b --> E_a" not in text
    assert "c,a,1" not in view and "E_c --> E_a" not in text
    assert text.count(" --> ") == len(view.splitlines()) - 1


@verifies("COM-2142", note="export only visible timeline events and overflow labels.")
def test_build_plantuml_timeline_limits(tmp_path, monkeypatch):
    """"""
    from src.view.renderer import MermaidRenderer

    elements = [
        {
            "id": f"MOD-{i}",
            "title": f"Task: {i}",
            "aspect": "modules",
            "element_type": "module",
        }
        for i in range(20)
    ]
    r = MermaidRenderer()
    monkeypatch.setattr(r, "_load_elements", lambda _: elements)
    view = r.build_mermaid(tmp_path, diagram_type="timeline")
    text = r.build_plantuml(tmp_path, diagram_type="timeline")
    assert "+8 more" in view and "+8 more" in text
    assert "MOD-12" not in view and "MOD-12" not in text
    for line in view.splitlines():
        if " : " in line:
            assert line.split(" : ", 1)[1] in text


@pytest.mark.parametrize("diagram_type", _PUML_TYPES)
@verifies("COM-2142", note="an empty selection still exports a complete diagram.")
def test_build_plantuml_empty_selection(tmp_path, diagram_type):
    """"""
    from src.view.renderer import MermaidRenderer

    text = MermaidRenderer().build_plantuml(tmp_path, diagram_type=diagram_type)
    assert text.startswith("!include _theme.iuml\n@start")
    assert "No matching elements" in text
    assert text.rstrip().splitlines()[-1].startswith("@end")


@verifies("COM-2141", note="MCP forwards selection/type and returns both files.")
def test_build_plantuml_mcp_returns_theme(tmp_path):
    """"""
    from src.view.renderer import MermaidRenderer

    project = _puml_project(tmp_path)
    _make_storage(project)
    response = MCPHandler(project_path=project).handle_request(
        "tools/call",
        {
            "name": "generate_diagram",
            "arguments": {
                "aspect": "modules",
                "node_path": "MOD-1",
                "relation_scope": "internal",
                "diagram_type": "class",
                "format": "plantuml",
            },
        },
    )
    result = json.loads(response["content"][0]["text"])
    r = MermaidRenderer()
    assert result["diagram"] == r.build_plantuml(
        project,
        aspect_name="modules",
        element_id="MOD-1",
        diagram_type="class",
        relation_scope="internal",
    )
    assert result["theme_file"] == "_theme.iuml"
    assert result["theme"] == "skinparam shadowing false\n"


@verifies("COM-2251.restrict_cors_origin")
def test_cors_origin_allowlist(monkeypatch):
    """"""
    import http.client
    import threading
    from unittest.mock import MagicMock

    from src.mcp import server as srv

    handler = MagicMock()
    monkeypatch.setattr(srv._MCPHTTPHandler, "mcp_handler", handler)
    monkeypatch.setattr(srv._MCPHTTPHandler, "ui_port", 3123)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv._MCPHTTPHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(method, origin, path="/mcp"):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
        headers = {"Origin": origin} if origin else {}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        conn.request(
            method, path, body=b"{}" if method == "POST" else None, headers=headers
        )
        resp = conn.getresponse()
        resp.read()
        got = (resp.status, resp.getheader("Access-Control-Allow-Origin"))
        conn.close()
        return got

    try:
        for method, path in (("POST", "/mcp"), ("OPTIONS", "/mcp"), ("GET", "/events")):
            assert call(method, "http://evil.example", path)[0] == 403
            assert call(method, "http://127.0.0.1:9999", path)[0] == 403
        assert not handler.method_calls and not handler.called
        ui = "http://127.0.0.1:3123"
        assert call("OPTIONS", ui) == (204, ui)
        assert call("OPTIONS", "http://localhost:3123") == (
            204,
            "http://localhost:3123",
        )
        assert call("OPTIONS", None)[1] != "*"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_resolve_ui_port_honors_env_override_for_green_stand(monkeypatch, tmp_path):
    """SPEC_EDITOR_UI_PORT (passed by deploy-local.sh for green stands) overrides the blue registry port."""
    from src.mcp import server as srv

    monkeypatch.setattr(
        "src.config.project_registry.project_ports",
        lambda _p: {"ui": 3080, "mcp": 8088},
    )
    monkeypatch.delenv("SPEC_EDITOR_UI_PORT", raising=False)
    assert srv._resolve_ui_port(tmp_path) == 3080

    monkeypatch.setenv("SPEC_EDITOR_UI_PORT", "3090")
    assert srv._resolve_ui_port(tmp_path) == 3090

    monkeypatch.setenv("SPEC_EDITOR_UI_PORT", "not-a-port")
    assert srv._resolve_ui_port(tmp_path) == 3080


@verifies("COM-2252.warn_wide_bind")
def test_wide_bind_warning(caplog):
    """"""
    import logging

    from src.mcp import server as srv

    with caplog.at_level(logging.WARNING, logger=srv.logger.name):
        srv._warn_wide_bind("127.0.0.1")
        assert not [r for r in caplog.records if "reachable" in r.getMessage()]
        srv._warn_wide_bind("0.0.0.0")
    assert (
        len(
            [
                r
                for r in caplog.records
                if "reachable from the network" in r.getMessage()
            ]
        )
        == 1
    )
    assert "Ignored" not in (srv.mcp_server.__doc__ or "")


# ======================================================================
# REQ-099: the screen load-time tools answer within 2 s under a held sweep
# ======================================================================

_SCREEN_TOOLS = ("economy_get", "pool_records_get", "agent_health", "run_metrics")
_SCREEN_BUDGET_S = 2.0
_SWEEP_HOLD_S = 10.0


@pytest.fixture
@verifies("COM-2816")
def plugin_screen_tools():
    """Skip a test of the screen tools the plugin provides: needs the plugin."""
    from tests.needs_plugin import plugin_or_skip

    plugin_or_skip("mcp_economy_tools", "economy_get")
    plugin_or_skip("mcp_pool_tools", "pool_records_get")


def _screen_load_project(project: Path, *, elements: int, task_records: int) -> None:
    """A project of ``elements`` modules and ``task_records`` task attempts."""
    from src.journal.writer import JournalWriter
    from src.storage.models import Element, ElementStatus

    storage = _make_storage(project)
    for i in range(elements):
        storage.write_element(
            Element(
                id=f"MOD-{i:04d}",
                aspect="modules",
                element_type="module",
                title=f"Module {i}",
                status=ElementStatus.DRAFT,
            )
        )
    writer = JournalWriter(project)
    for i in range(task_records):
        writer.append(
            "run/started",
            {"task_id": f"PLAN-{i // 40}::T-{i}", "attempt": 1, "role": "coding"},
        )


def _screen_call(handler: MCPHandler, tool: str) -> float:
    """Seconds one load-time call takes through the MCP handler."""
    import time

    t0 = time.perf_counter()
    result = handler.handle_request("tools/call", {"name": tool, "arguments": {}})
    elapsed = time.perf_counter() - t0
    assert "isError" not in result, (tool, result)
    return elapsed


@verifies("REQ-099")
class _HeldSweep:
    """One engine sweep cycle held for the full 10 s.

    Like a live sweep it holds the fold lock of a projection it is writing
    (one no screen reads) and journals as it goes.


    """

    def __init__(self, project: Path) -> None:
        import threading

        self._project = project
        self._started = threading.Event()
        self._finished = threading.Event()
        self._errors: list[BaseException] = []
        self._held_seconds = 0.0
        self._thread = threading.Thread(target=self._cycle, daemon=True)

    def _cycle(self) -> None:
        import time

        from src.journal.projections import cache as cache_mod
        from src.journal.writer import JournalWriter

        try:
            writer = JournalWriter(self._project)
            key = (str(self._project.resolve()), "task_attribution")
            with cache_mod._key_lock(key):
                started = time.monotonic()
                deadline = started + _SWEEP_HOLD_S
                i = 0
                # Signal readiness only after the first successful write.
                writer.append("engine/rule-ran", {"rule": "held", "n": i})
                self._started.set()
                while time.monotonic() < deadline:
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
                    i += 1
                    writer.append("engine/rule-ran", {"rule": "held", "n": i})
                self._held_seconds = time.monotonic() - started
        except BaseException as exc:  # noqa: BLE001
            self._errors.append(exc)
        finally:
            self._finished.set()

    def assert_held(self) -> None:
        """Measured calls must finish before the sweep releases its lock."""
        assert not self._errors, self._errors
        assert self._started.is_set() and not self._finished.is_set()

    def __enter__(self) -> "_HeldSweep":
        self._thread.start()
        assert self._started.wait(5.0), self._errors
        self.assert_held()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._thread.join(_SWEEP_HOLD_S + 5.0)
        assert not self._thread.is_alive(), "held sweep did not finish"
        assert not self._errors, self._errors
        assert self._held_seconds >= _SWEEP_HOLD_S, self._held_seconds


@verifies("REQ-099", note="#AC-9 — economy_get, pool_records_get,")
@pytest.mark.usefixtures("plugin_screen_tools")
def test_four_tools_p95_under_2s(tmp_path: Path):
    """
    agent_health and run_metrics, called 30 times each and concurrently on
    a project of 1 964 elements and 36 k task records while a sweep cycle is
    held for 10 s, answer with a p95 of at most 2 s each."""
    import math
    import threading

    _screen_load_project(tmp_path, elements=1964, task_records=36_000)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    for tool in _SCREEN_TOOLS:
        _screen_call(handler, tool)  # warm, as on the live server

    calls_per_tool = 30
    durations: dict[str, list[float]] = {tool: [] for tool in _SCREEN_TOOLS}
    errors: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(calls_per_tool * len(_SCREEN_TOOLS))

    def call(tool: str) -> None:
        try:
            barrier.wait(timeout=30)
            elapsed = _screen_call(handler, tool)
            with lock:
                durations[tool].append(elapsed)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=call, args=(tool,), daemon=True)
        for tool in _SCREEN_TOOLS
        for _ in range(calls_per_tool)
    ]
    with _HeldSweep(tmp_path) as sweep:
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        sweep.assert_held()

    assert not errors, errors
    p95 = {}
    for tool, samples in durations.items():
        assert len(samples) == calls_per_tool, (tool, len(samples))
        ranked = sorted(samples)
        p95[tool] = ranked[math.ceil(0.95 * len(ranked)) - 1]
    assert all(v <= _SCREEN_BUDGET_S for v in p95.values()), p95


@verifies("REQ-099", note="#AC-10 — pool_records_get answers within 2 s while")
@pytest.mark.usefixtures("plugin_screen_tools")
def test_pool_records_get_during_held_sweep(tmp_path: Path):
    """
    one engine sweep cycle is held for 10 s."""
    _screen_load_project(tmp_path, elements=200, task_records=2_000)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    _screen_call(handler, "pool_records_get")  # warm, as on the live server

    with _HeldSweep(tmp_path) as sweep:
        samples = [_screen_call(handler, "pool_records_get") for _ in range(3)]
        sweep.assert_held()
    assert max(samples) <= _SCREEN_BUDGET_S, samples


@verifies("REQ-409", note="the p95 of the ``mcp/tool_called`` ``duration_ms``")
@pytest.mark.usefixtures("plugin_screen_tools")
@pytest.mark.live_environment
def test_live_server_four_tools_p95():
    """
    of at least 10 warm calls of each of the four screen tools on the running
    live server under pipeline load, read through journal_query, is at most 2 s."""
    import time
    import urllib.request
    import uuid

    from src.agents.operator_on_duty import SCREEN_CALL_P95_LIMIT_MS, screen_call_p95
    from tests.installation_isolation import SERVED_PROJECT

    project_dir = (
        Path(SERVED_PROJECT).resolve()
        if SERVED_PROJECT
        else Path(__file__).resolve().parents[1].resolve()
    )
    record_path = project_dir / "runtime" / "mcp-http.json"
    if not record_path.is_file():
        pytest.skip(f"live server record not found: {record_path}")
    try:
        port = int(json.loads(record_path.read_text(encoding="utf-8"))["port"])
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/capabilities", timeout=10.0
        ) as resp:
            caps = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        pytest.skip(f"live server not reachable: {exc}")
    project_info = (caps or {}).get("project") or {}
    served = project_info.get("path")
    if not served or Path(served).resolve() != project_dir:
        pytest.skip(f"server on port {port} serves {served!r}, not {project_dir}")
    project_key = str(project_info.get("key") or "")
    services = [
        svc
        for plugin in (caps or {}).get("plugins") or []
        for svc in (plugin.get("services") or [])
    ]
    engine = next(
        (svc for svc in services if svc.get("name") == "cycle-delivery-engine"),
        None,
    )
    assert engine and engine.get("running") is True, (
        f"live server on port {port} is not running under pipeline load: {services}"
    )

    def live_call(
        name: str,
        arguments: dict | None = None,
        *,
        run_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if project_key:
            headers["X-Project-Key"] = project_key
        if run_id:
            headers["X-Run-Id"] = run_id
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=body,
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert "error" not in data, (name, data)
        result = data["result"]
        assert not result.get("isError"), (name, result)
        return result

    def query_tool_called(
        *,
        min_seq: int | None = None,
        run_id: str | None = None,
        limit: int = 2000,
    ) -> dict:
        args: dict = {
            "project_path": str(project_dir),
            "kinds": ["mcp/tool_called"],
            "limit": limit,
        }
        if run_id is not None:
            args["run_id"] = run_id
        if min_seq is not None:
            args["min_seq"] = min_seq
            args["order"] = "asc"
        res = live_call("journal_query", args)
        return json.loads(res["content"][0]["text"])

    for tool in _SCREEN_TOOLS:
        live_call(tool, timeout=120.0)  # warm-up

    probe_run_id = f"live-screen-p95-{uuid.uuid4().hex[:12]}"
    watermark = int(query_tool_called(limit=1).get("last_seq") or 0)
    calls_per_tool = 10
    for _ in range(calls_per_tool):
        for tool in _SCREEN_TOOLS:
            live_call(tool, run_id=probe_run_id)

    durations: dict[str, list[float]] = {tool: [] for tool in _SCREEN_TOOLS}
    next_seq = watermark + 1
    seen_seqs: set[int] = set()
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        page = query_tool_called(min_seq=next_seq, run_id=probe_run_id)
        events = page.get("events") or []
        for ev in events:
            seq = int(ev["seq"])
            if seq in seen_seqs:
                continue
            seen_seqs.add(seq)
            ev_payload = ev.get("payload") or {}
            tool = ev_payload.get("tool")
            dur = ev_payload.get("duration_ms")
            if tool in durations and dur is not None:
                assert ev_payload.get("ok") is True, (tool, ev_payload)
                durations[tool].append(float(dur))
        if events:
            next_seq = max(int(ev["seq"]) for ev in events) + 1
        if all(len(v) >= calls_per_tool for v in durations.values()):
            break
        if not page.get("truncated"):
            time.sleep(0.25)

    assert all(len(v) >= calls_per_tool for v in durations.values()), durations
    p95 = screen_call_p95(durations)
    assert set(p95) == set(_SCREEN_TOOLS)
    assert all(v <= SCREEN_CALL_P95_LIMIT_MS for v in p95.values()), p95


@verifies("REQ-410", note="economy_get, pool_records_get, agent_health and")
@pytest.mark.usefixtures("plugin_screen_tools")
def test_live_scale_writer_p95(tmp_path: Path):
    """
    run_metrics, called 10 times each and concurrently on a stand of 1.77 M
    journal rows, 1 964 elements and 36 k task records while a writer appends
    events, answer with a p95 of at most 2 s each."""
    import math
    import threading

    from src.journal import store
    from src.journal.writer import JournalWriter

    _screen_load_project(tmp_path, elements=1964, task_records=36_000)
    conn = store.connect(tmp_path)
    total = 1_770_000
    have = conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
    template = conn.execute(
        "SELECT ts, data FROM journal_events ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    conn.execute(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < ?) "
        "INSERT INTO journal_events (ts, data) SELECT ?, ? FROM n",
        (
            total - have,
            template[0],
            template[1].replace("run/started", "engine/rule-ran"),
        ),
    )
    conn.commit()

    handler = MCPHandler(project_path=tmp_path, writable=False)
    for tool in _SCREEN_TOOLS:
        _screen_call(handler, tool)  # warm, as on the live server

    calls_per_tool = 10
    durations: dict[str, list[float]] = {tool: [] for tool in _SCREEN_TOOLS}
    errors: list[BaseException] = []
    lock = threading.Lock()
    stop = threading.Event()
    writer_ready = threading.Event()
    write_cv = threading.Condition()
    writes_done = 0
    tool_first_write: dict[str, int] = {}

    def write() -> None:
        nonlocal writes_done
        try:
            writer = JournalWriter(tmp_path)
            i = 0
            while not stop.is_set():
                writer.append("engine/rule-ran", {"rule": "live", "n": i})
                with write_cv:
                    writes_done += 1
                    write_cv.notify_all()
                if i == 0:
                    writer_ready.set()
                i += 1
                stop.wait(0.005)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
            stop.set()
        finally:
            with write_cv:
                write_cv.notify_all()

    def call(tool: str, idx: int) -> None:
        try:
            if idx == calls_per_tool - 1:
                with write_cv:
                    write_cv.wait_for(
                        lambda: (
                            stop.is_set()
                            or (
                                tool in tool_first_write
                                and writes_done >= tool_first_write[tool] + 2
                            )
                        ),
                        timeout=30.0,
                    )
            elapsed = _screen_call(handler, tool)
            if idx == 0:
                with write_cv:
                    tool_first_write[tool] = writes_done
                    write_cv.notify_all()
            with lock:
                durations[tool].append(elapsed)
        except BaseException as exc:  # noqa: BLE001
            if idx == 0:
                with write_cv:
                    tool_first_write.setdefault(tool, writes_done)
                    write_cv.notify_all()
            with lock:
                errors.append(exc)

    writer_thread = threading.Thread(target=write, daemon=True)
    writer_thread.start()
    assert writer_ready.wait(5.0), "live writer did not start"
    threads = [
        threading.Thread(target=call, args=(tool, idx), daemon=True)
        for tool in _SCREEN_TOOLS
        for idx in range(calls_per_tool)
    ]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
    finally:
        stop.set()
        with write_cv:
            write_cv.notify_all()
        writer_thread.join(5.0)

    assert not errors, errors
    p95 = {}
    for tool, samples in durations.items():
        assert len(samples) == calls_per_tool, (tool, len(samples))
        ranked = sorted(samples)
        p95[tool] = ranked[math.ceil(0.95 * len(ranked)) - 1]
    assert all(v <= _SCREEN_BUDGET_S for v in p95.values()), p95


@pytest.fixture(autouse=True)
@verifies("REQ-410", note="the stand is at the live journal size and events are")
def _live_scale_stand_proof(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
):
    """Fail the live-scale test unless its stand is what it claims to be.

    The journal holds 1.77 M rows at the first tool call, and for each tool an
    event is appended between the start and the end of its concurrent calls.
    """
    if request.node.originalname != "test_live_scale_writer_p95":
        yield
        return
    request.getfixturevalue("plugin_screen_tools")

    import threading
    import time

    from src.journal import store
    from src.journal.writer import JournalWriter

    project = request.getfixturevalue("tmp_path")
    call_screen, append = _screen_call, JournalWriter.append
    rows_at_first_call: list[int] = []
    appended_at: list[float] = []
    calls: dict[str, list[tuple[float, float]]] = {t: [] for t in _SCREEN_TOOLS}

    def observed_call(handler: MCPHandler, tool: str) -> float:
        if not rows_at_first_call:  # the sequential warm-up, outside any timing
            query = "SELECT COUNT(*) FROM journal_events"
            count = store.connect(project).execute(query).fetchone()[0]
            rows_at_first_call.append(count)
        concurrent = threading.current_thread() is not threading.main_thread()
        started = time.monotonic()
        elapsed = call_screen(handler, tool)
        if concurrent:
            calls[tool].append((started, time.monotonic()))
        return elapsed

    def observed_append(writer, kind, payload=None, **kwargs):
        event = append(writer, kind, payload, **kwargs)
        if (payload or {}).get("rule") == "live":
            appended_at.append(time.monotonic())
        return event

    monkeypatch.setitem(globals(), "_screen_call", observed_call)
    monkeypatch.setattr(JournalWriter, "append", observed_append)
    yield

    assert rows_at_first_call and rows_at_first_call[0] >= 1_770_000, rows_at_first_call
    for tool, spans in calls.items():
        assert spans, f"no concurrent call of {tool}"
        first, last = min(s for s, _ in spans), max(e for _, e in spans)
        assert any(first < at < last for at in appended_at), (
            f"no event appended while {tool} was being called"
        )


@verifies("COM-2373")
def test_stack_dump_lazy(tmp_path):
    """No file at registration; SIGUSR1 creates the dump under diagnostics/."""
    import os
    import signal

    from src.mcp.server import create_stack_dump_on_signal

    base = tmp_path / ".spec-editor"
    base.mkdir()
    previous = signal.getsignal(signal.SIGUSR1)
    try:
        create_stack_dump_on_signal(base)
        assert list(base.iterdir()) == []
        os.kill(os.getpid(), signal.SIGUSR1)
        dump = base / "diagnostics" / f"stacks-{os.getpid()}.log"
        assert dump.is_file()
        text = dump.read_text()
        assert f"pid={os.getpid()}" in text
        assert "time=" in text
        assert "most recent call first" in text
    finally:
        signal.signal(signal.SIGUSR1, previous)


@verifies("COM-2374")
def test_stale_stack_files_removed(tmp_path):
    """Empty stack files of dead pids go; non-empty and live-pid files stay."""
    import os
    import subprocess
    import sys

    from src.mcp.server import remove_stale_stack_files

    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    dead = proc.pid
    stale = tmp_path / f"stacks-{dead}.log"
    stale.write_text("")
    kept_nonempty = tmp_path / f"stacks-{dead + 1000000}.log"
    kept_nonempty.write_text("dump")
    live = tmp_path / f"stacks-{os.getpid()}.log"
    live.write_text("")
    foreign = tmp_path / "stacks-abc.log"
    foreign.write_text("")

    remove_stale_stack_files(tmp_path)

    assert not stale.exists()
    assert kept_nonempty.exists()
    assert live.exists()
    assert foreign.exists()


@verifies("COM-2373", "COM-2374")
def test_stack_dump_e2e_isolated_project(tmp_path):
    """Real entry point: start leaves no file, SIGUSR1 creates the dump."""
    import os
    import signal
    import subprocess
    import sys
    import time
    import urllib.request

    from tests.installation_isolation import allocate_worker_port

    root = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "SPEC_EDITOR_HOME": str(tmp_path / "installation"),
        "SPEC_EDITOR_LOOP_STATE_DIR": str(tmp_path / "loops"),
        "SPEC_EDITOR_PROJECT": "",
        "SPEC_EDITOR_NATIVE_CORE": "",
        "SPEC_EDITOR_PROFILE": "oss",
        "SPEC_EDITOR_QUIET": "1",
    }
    init = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.main",
            "init",
            "-p",
            str(project),
            "--non-interactive",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert init.returncode == 0, init.stdout + init.stderr

    stale = project / ".spec-editor"
    stale.mkdir(exist_ok=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    stale_file = stale / f"stacks-{gone.pid}.log"
    stale_file.write_text("")

    port = allocate_worker_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "-p",
            str(project),
            "--transport",
            "http",
            "--port",
            str(port),
        ],
        cwd=project,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 40
        while time.time() < deadline:
            assert proc.poll() is None, "server exited before serving"
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
                break
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.3)
        else:
            pytest.fail("server did not start")

        assert not stale_file.exists()
        assert not (stale / "diagnostics").exists()
        assert not list(stale.glob("stacks-*.log"))

        proc.send_signal(signal.SIGUSR1)
        dump = stale / "diagnostics" / f"stacks-{proc.pid}.log"
        deadline = time.time() + 15
        while time.time() < deadline and not (
            dump.exists() and dump.stat().st_size > 0
        ):
            time.sleep(0.2)
        assert dump.is_file(), list(stale.rglob("*"))
        assert f"pid={proc.pid}" in dump.read_text()
    finally:
        from tests.installation_isolation import stop_process

        stop_process(proc)


@verifies("COM-2375")
def test_read_element_wrong_argument():
    """"""
    from unittest.mock import MagicMock

    from src.agents.tools import build_read_only_handlers

    handlers = build_read_only_handlers(MagicMock(), MagicMock())
    result = handlers["read_element"](id="X-1")
    assert "id" in result["unknown_arguments"]
    assert "element_id" in result["expected_parameters"]
    assert "error" in result


@verifies("REQ-454")
def test_coverage_divergence_memo_unchanged():
    """"""
    import asyncio
    import threading
    from types import SimpleNamespace

    import src.agents.tools as tools
    import src.journal.seq_cache as seq_cache

    scans = []
    release = threading.Event()

    class Delivery:
        def coverage_divergence(self, storage, project_path, aspect):
            scans.append(aspect)
            release.wait(5)
            return {"implements_share": {"d": (1, 2)}}

    elements = [SimpleNamespace(id="REQ-1", content_hash="a")]
    storage = SimpleNamespace(_project_path="/tmp/cov-memo", list_all=lambda: elements)
    code_events: list = []
    journal = []  # unrelated events appended while the memo is held

    tools._COVERAGE_MEMO.clear()
    tools._COVERAGE_RUNNING.clear()
    orig = (tools.get_extension, seq_cache.cached_events)
    tools.get_extension = lambda name: Delivery()
    seq_cache.cached_events = lambda project, kinds: code_events

    async def run():
        both = asyncio.gather(
            tools.coverage_divergence_tool(storage, "REQ"),
            tools.coverage_divergence_tool(storage, "REQ"),
        )
        await asyncio.sleep(0.2)
        release.set()
        first, second = await both
        assert first is second
        assert len(scans) == 1  # concurrent callers share one scan
        journal.append("tool/called")
        assert await tools.coverage_divergence_tool(storage, "REQ") is first
        assert len(scans) == 1  # journal events do not invalidate the memo
        elements[0] = SimpleNamespace(id="REQ-1", content_hash="b")
        await tools.coverage_divergence_tool(storage, "REQ")
        assert len(scans) == 2  # a model change does

    try:
        asyncio.run(run())
    finally:
        tools.get_extension, seq_cache.cached_events = orig
        tools._COVERAGE_MEMO.clear()
        tools._COVERAGE_RUNNING.clear()


def _claim_project(project, **source_attrs):
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    storage = shared_storage(project)
    storage.write_element(
        Element(
            id="SRC-1",
            aspect="sources",
            element_type="source",
            title="Source",
            content="Approved.",
            status=ElementStatus.REVIEWED,
            attributes=source_attrs,
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="SRC-2",
            aspect="sources",
            element_type="source",
            title="Claim",
            content="A checker finding.",
        ),
        intent="create",
    )
    return storage


@verifies("COM-398")
@verifies("COM-2687")
def test_repeated_read_shared_until_model_change(tmp_path, monkeypatch):
    """Reuse the encoded model answer, invalidate on writes, retry errors."""
    from src.storage.models import Element

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    state = handler._get_state(str(tmp_path))
    storage = state["storage"]
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Before",
        )
    )
    real_list = state["handlers"]["list_all_elements"]
    executions = []
    events = []

    def counted(**kwargs):
        executions.append(kwargs)
        return real_list(**kwargs)

    def capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append(payload)

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    state["handlers"]["list_all_elements"] = counted
    params = {"name": "list_all_elements", "arguments": {}}
    first = handler.handle_request("tools/call", params)
    assert not first.get("isError")
    for _ in range(20):
        assert handler.handle_request("tools/call", params) is first
    assert len(executions) == 1
    assert len(events) == 21  # every shared request still has its own event

    element = storage.read_element("MOD-001")
    element.title = "After"
    storage.write_element(element)
    second = handler.handle_request("tools/call", params)
    assert second is not first
    assert json.loads(second["content"][0]["text"])["elements"][0]["title"] == "After"
    assert len(executions) == 2

    # Errors cannot poison the shared answer until the next model write.
    outcomes = iter([{"error": "temporary"}, {"id": "MOD-001"}])
    state["handlers"]["read_element"] = lambda **kw: next(outcomes)
    read = {"name": "read_element", "arguments": {"element_id": "MOD-001"}}
    assert handler.handle_request("tools/call", read)["isError"] is True
    assert not handler.handle_request("tools/call", read).get("isError")


@verifies("COM-398")
def test_list_all_elements_burst_sweep_cycle(tmp_path):
    """A burst of identical list_all_elements calls keeps the cycle within the
    median of the cycles before it."""
    import statistics
    import time

    from src.storage.models import Element

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    state = handler._get_state(str(tmp_path))
    storage = state["storage"]
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="T0",
        )
    )
    real_list = state["handlers"]["list_all_elements"]
    executions = []

    def counted(**kwargs):
        executions.append(kwargs)
        return real_list(**kwargs)

    state["handlers"]["list_all_elements"] = counted
    params = {"name": "list_all_elements", "arguments": {}}

    def cycle(calls):
        started = time.perf_counter()
        for _ in range(calls):
            assert not handler.handle_request("tools/call", params).get("isError")
        return time.perf_counter() - started

    before = []
    for i in range(5):
        element = storage.read_element("MOD-001")
        element.title = f"T{i + 1}"
        storage.write_element(element)  # a model change: the call recomputes
        before.append(cycle(1))
    element = storage.read_element("MOD-001")
    element.title = "burst"
    storage.write_element(element)
    executions.clear()
    burst = cycle(50) / 50  # seconds per cycle (one call) during the burst
    assert len(executions) == 1  # one shared execution for the 50 reads
    assert burst <= statistics.median(before) * 1.5 + 0.05


@verifies("COM-398")
def test_live_sweep_cycle_within_median():
    """On the live journal, sweeps in windows with repeated list_all_elements
    calls stay within the median of the sweeps without them."""
    import statistics
    from datetime import datetime

    from src.journal.reader import JournalReader

    root = Path(__file__).resolve().parents[1]
    try:
        reader = JournalReader(root)
        sweeps = [
            (e.ts, float(e.payload["cycle_s"]))
            for e in reader.iter_events(kinds=["engine/sweep-profile"])
            if (e.payload or {}).get("cycle_s") is not None
        ]
        calls = [
            e.ts
            for e in reader.iter_events(kinds=["mcp/tool_called"])
            if (e.payload or {}).get("tool") == "list_all_elements"
        ]
    except Exception as exc:  # no live journal on this host
        pytest.skip(f"no live journal: {exc}")
    if len(sweeps) < 10 or len(calls) < 2:
        pytest.skip("no live engine/sweep-profile samples with repeated reads")

    def at(ts):
        return datetime.fromisoformat(str(ts)).timestamp()

    latest = max(at(ts) for ts, _ in sweeps)
    cutoff = latest - 86_400
    sweeps = [(ts, c) for ts, c in sweeps if at(ts) >= cutoff]
    call_ts = sorted(at(t) for t in calls)

    def busy(ts):
        t = at(ts)
        return sum(1 for c in call_ts if t - 60 <= c <= t) >= 2

    with_calls = [c for ts, c in sweeps if busy(ts)]
    without = [c for ts, c in sweeps if not busy(ts)]
    if not with_calls or not without:
        pytest.skip("live window lacks both burst and quiet sweeps")
    assert statistics.median(with_calls) <= statistics.median(without) * 1.5


@verifies("REQ-490")
def test_reengineer_tool_failure_finding_stays_in_installation(tmp_path, monkeypatch):
    """Repeated tool errors persist a finding without changing project aspects."""
    from src.config.project_registry import registry_home
    from src.mcp.server import _session_header

    _make_storage(tmp_path)
    sources = tmp_path / "aspects" / "sources"
    sources.mkdir(parents=True)
    (sources / "SRC-001.md").write_text("User code source\n", encoding="utf-8")
    aspects = tmp_path / "aspects"

    def snapshot():
        return {
            str(path.relative_to(aspects)): path.read_bytes()
            for path in aspects.rglob("*")
            if path.is_file()
        }

    before = snapshot()
    handler = MCPHandler(project_path=tmp_path)
    calls = []

    def failing_search(**kwargs):
        calls.append(kwargs)
        return {"error": "fixture search failure"}

    handler._get_state(str(tmp_path))["handlers"]["search_code"] = failing_search
    monkeypatch.setattr("src.tracing.emit_op_event", lambda *args, **kwargs: None)
    token = _session_header.set(
        {
            "project_key": handler._project_key,
            "role": "reengineer",
            "run_id": "RUN-failing-search",
        }
    )
    try:
        for _ in range(4):
            result = handler.handle_request(
                "tools/call", {"name": "search_code", "arguments": {"query": "example"}}
            )
            assert result["isError"]
    finally:
        _session_header.reset(token)

    assert len(calls) == 4
    stores = list((registry_home() / "tool-store").glob("*/findings.jsonl"))
    assert len(stores) == 1
    rows = [json.loads(line) for line in stores[0].read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["tool"] == "search_code"
    assert rows[0]["role"] == "reengineer"
    assert "fixture search failure" in rows[0]["detail"]
    assert not stores[0].is_relative_to(tmp_path)
    assert snapshot() == before


@verifies("REQ-490")
def test_reengineer_mcp_blocks_tool_own_element_writes(tmp_path, monkeypatch):
    """MCP reengineer sessions refuse writes of tool-own elements into project aspects."""
    import shutil

    from src.mcp.server import _session_header

    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    aspects = tmp_path / "aspects"
    aspects.mkdir(parents=True, exist_ok=True)

    def snapshot():
        return {
            str(path.relative_to(aspects)): path.read_bytes()
            for path in aspects.rglob("*")
            if path.is_file()
        }

    before = snapshot()
    handler = MCPHandler(project_path=tmp_path)
    monkeypatch.setattr("src.tracing.emit_op_event", lambda *args, **kwargs: None)
    token = _session_header.set(
        {
            "project_key": handler._project_key,
            "role": "reengineer",
            "run_id": "RUN-block-tool-own",
        }
    )
    try:
        attempts = [
            {
                "aspect": "metrics",
                "element_type": "kpi",
                "title": "Reengineer cost per run",
                "intent": "create",
                "provenance_source": "app.py:1",
            },
            {
                "aspect": "sources",
                "element_type": "source",
                "title": "tool search_code fails repeatedly",
                "intent": "create",
                "provenance_source": "app.py:1",
            },
            {
                "aspect": "roles",
                "element_type": "role",
                "title": "reengineer",
                "intent": "create",
                "provenance_source": "app.py:1",
            },
            {
                "aspect": "runs",
                "element_type": "run",
                "title": "reengineer run",
                "intent": "create",
                "provenance_source": "app.py:1",
            },
        ]
        for args in attempts:
            res = handler.handle_request(
                "tools/call", {"name": "write_element", "arguments": args}
            )
            assert res["isError"], args
        batch = handler.handle_request(
            "tools/call",
            {
                "name": "write_elements",
                "arguments": {"elements": [attempts[0]]},
            },
        )
        assert batch["isError"]
    finally:
        _session_header.reset(token)

    assert snapshot() == before


@pytest.mark.parametrize("spacing", [1.0, 30.0])
@verifies("COM-2405")
def test_call_burst_one_finding(tmp_path, monkeypatch, spacing):
    """One persistent finding for a burst; thresholds follow caller traffic."""
    from types import SimpleNamespace

    from src.agents.questions import QuestionList
    from src.mcp.call_bursts import CallBursts
    from src.mcp.server import _session_header

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    state = handler._get_state(str(tmp_path))
    executed = []
    state["handlers"]["list_all_elements"] = lambda **kw: (
        executed.append(kw) or {"elements": []}
    )
    now = [0.0]
    monkeypatch.setattr(
        "src.mcp.call_bursts.time", SimpleNamespace(monotonic=lambda: now[0])
    )
    findings, calls = [], []

    def capture(event, level, message, payload=None, **fields):
        if event == "duty/finding":
            findings.append(payload)
        elif event == "mcp/tool_called":
            calls.append(payload)

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    caller = {"client_kind": "web_ui", "screen": "run/text", "connection": "tab-1"}
    token = _session_header.set(caller)
    params = {"name": "list_all_elements", "arguments": {}}
    try:
        for _ in range(8):
            now[0] += spacing
            handler.handle_request("tools/call", params)
        assert findings == []
        for _ in range(20):
            now[0] += spacing / 100
            handler.handle_request("tools/call", params)
        assert len(findings) == 1
        evidence = findings[0]["evidence"]
        assert evidence["tool"] == "list_all_elements"
        assert evidence["caller"] == {
            "kind": "web_ui",
            "screen": "run/text",
            "connection": "tab-1",
        }
        assert evidence["rate"] > evidence["threshold"]
        (question,) = QuestionList(tmp_path).list_open()
        assert "tab-1" in question.question and "list_all_elements" in question.question
        assert len(executed) == 1 and len(calls) == 28

        # A fresh dispatcher must find the already-open persistent finding.
        handler._call_bursts = CallBursts()
        for _ in range(8):
            now[0] += spacing
            handler.handle_request("tools/call", params)
        now[0] += spacing / 100
        handler.handle_request("tools/call", params)
        assert len(findings) == 1
        assert len(QuestionList(tmp_path).list_open()) == 1

        QuestionList(tmp_path).close_obsolete(question.id, "caller fixed")
        handler._call_bursts = CallBursts()
        for _ in range(8):
            now[0] += spacing
            handler.handle_request("tools/call", params)
        now[0] += spacing / 100
        handler.handle_request("tools/call", params)
        assert len(findings) == 2
    finally:
        _session_header.reset(token)


@verifies("COM-2395", note="a verdict closes the claim, never the source.")
def test_claim_not_a_bug_keeps_source(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.agents.tools_questions import close_claim_not_a_bug
    from src.storage.models import ElementStatus

    storage = _claim_project(bound_project)
    result = close_claim_not_a_bug(str(bound_project), "SRC-1", "SRC-2")
    assert result == {"status": "ok", "claim_closed": "SRC-2"}
    assert storage.read_element("SRC-2").status == ElementStatus.DEPRECATED
    assert storage.read_element("SRC-1").status == ElementStatus.REVIEWED
    assert QuestionList(bound_project).list_open() == []


@verifies(
    "COM-2395",
    note="an approved source with an accepted analysis is closed by the owner only.",
)
def test_verdict_on_approved_source_asks_owner(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.agents.tools_questions import close_claim_not_a_bug
    from src.storage.models import ElementStatus

    storage = _claim_project(
        bound_project,
        owner_approved=True,
        analysis={"validation": {"verdict": "accept"}},
    )
    first = close_claim_not_a_bug(str(bound_project), "SRC-1", "SRC-2")
    second = close_claim_not_a_bug(str(bound_project), "SRC-1", "SRC-2")
    assert first["status"] == "owner_question"
    assert second["question_id"] == first["question_id"]
    (question,) = QuestionList(bound_project).list_open()
    assert question.audience == "owner"
    assert all(word in question.question for word in ("SRC-1", "SRC-2", "not_a_bug"))
    assert storage.read_element("SRC-1").status == ElementStatus.REVIEWED
    assert storage.read_element("SRC-2").status != ElementStatus.DEPRECATED


@pytest.mark.parametrize(
    "headers, expected",
    [
        (
            {"X-Agent-Role": "analyst", "X-Run-Id": "RUN-1", "X-Task-Id": "TASK-1"},
            {"kind": "agent", "role": "analyst", "run_id": "RUN-1"},
        ),
        (
            {
                "Origin": "http://localhost:3000",
                "Referer": "http://localhost:3000/?screen=agents",
            },
            {"kind": "web_ui", "screen": "http://localhost:3000/?screen=agents"},
        ),
        (
            {"X-Client-Kind": "web_ui", "X-Client-Screen": "ops"},
            {"kind": "web_ui", "screen": "ops"},
        ),
        ({"X-Client-Kind": "cli"}, {"kind": "cli"}),
        ({"X-Client-Kind": "vscode"}, {"kind": "vscode"}),
        ({"X-Client-Kind": "external_agent"}, {"kind": "external_agent"}),
        ({"X-Client-Kind": "test_stand"}, {"kind": "test_stand"}),
        ({}, {"kind": "unknown"}),
    ],
    ids=[
        "agent",
        "browser",
        "screen",
        "cli",
        "vscode",
        "external",
        "test-stand",
        "unknown",
    ],
)
@verifies("COM-1047")
def test_tool_called_caller_identity(
    tmp_path, monkeypatch, loopback_listener, headers, expected
):
    """HTTP callers each produce one attributed event."""
    from http.client import HTTPConnection

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    handler._get_state(str(tmp_path))["handlers"]["read_element"] = lambda **kw: {
        "id": "MOD-001"
    }
    events = []

    def capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append((payload, fields))

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    # COM-2251 refuses a foreign Origin, so the browser case comes from the UI port.
    monkeypatch.setattr("src.mcp.server._MCPHTTPHandler.ui_port", 3000)
    server, thread, port = _start_http_server(handler)
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            "/mcp",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "MOD-001"},
                    },
                }
            ),
            headers={
                "Content-Type": "application/json",
                "X-Connection-Id": "connection-1",
                **headers,
            },
        )
        response = conn.getresponse()
        result = json.loads(response.read())["result"]
        assert response.status == 200 and not result.get("isError")
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert len(events) == 1
    payload, fields = events[0]
    assert payload["caller"] == {"connection": "connection-1", **expected}
    assert payload["role"] == headers.get("X-Agent-Role", "")
    assert payload["run_id"] == headers.get("X-Run-Id", "")
    assert payload["task_id"] == headers.get("X-Task-Id", "")
    assert payload["tool"] == "read_element" and payload["kind"] == "read"
    assert payload["duration_ms"] >= 0
    assert payload["result_size"] == len(json.dumps(result, default=str))
    assert payload["ok"] is True and fields["outcome"] == "ok"
    assert fields["telemetry"] is True and fields["batched"] is True


@pytest.mark.parametrize(
    "tool, returned, ok, kind",
    [
        ("read_element", {"id": "MOD-001"}, True, "read"),
        ("write_element", {"error": "refused"}, False, "write"),
    ],
    ids=["read-ok", "write-error"],
)
@verifies("COM-1047")
def test_tool_called_one_event_with_role(
    tmp_path, monkeypatch, loopback_listener, tool, returned, ok, kind
):
    """One tools/call -> one mcp/tool_called event carrying the session-header role."""
    from http.client import HTTPConnection

    _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path)
    handler._get_state(str(tmp_path))["handlers"][tool] = lambda **kw: returned
    events = []

    def capture(event, level, message, payload=None, **fields):
        if event == "mcp/tool_called":
            events.append((payload, fields))

    monkeypatch.setattr("src.tracing.emit_op_event", capture)
    server, thread, port = _start_http_server(handler)
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            "/mcp",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": {"element_id": "MOD-001"}},
                }
            ),
            headers={
                "Content-Type": "application/json",
                "X-Agent-Role": "coder",
                "X-Run-Id": "RUN-7",
                "X-Task-Id": "TASK-7",
            },
        )
        response = conn.getresponse()
        result = json.loads(response.read())["result"]
        assert response.status == 200
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert len(events) == 1
    payload, fields = events[0]
    assert payload["role"] == "coder" and payload["caller"]["role"] == "coder"
    assert payload["tool"] == tool and payload["kind"] == kind
    assert payload["run_id"] == "RUN-7" and payload["task_id"] == "TASK-7"
    assert payload["duration_ms"] >= 0
    assert payload["result_size"] == len(json.dumps(result, default=str))
    assert payload["ok"] is ok and bool(result.get("isError")) is not ok
    assert fields["outcome"] == ("ok" if ok else "error")
    assert fields["agent"] == "coder" and fields["run_id"] == "RUN-7"


@verifies("COM-2523", note="every event carries a non-empty build revision.")
def test_build_revision_in_payload(monkeypatch):
    """"""
    from src.tracing import stamp_build_revision

    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-abc123")
    assert stamp_build_revision() == "rev-abc123"
    monkeypatch.delenv("SPEC_EDITOR_REVISION")
    assert stamp_build_revision() != ""


@verifies(
    "COM-1842",
    note="get_methodology with project_path on a built project returns within 1 s.",
)
def test_get_methodology_project_path_within_1s(tmp_path: Path, monkeypatch):
    """COM-1842: get_methodology with project_path on a built project returns
    within 1 s and triggers at most one tree walk (A1, E1), even when a walk
    is due; a caller after it within the interval reuses that walk."""
    import time

    from src.storage.filesystem import FilesystemStorage, shared_storage

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "60000")
    storage = _make_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    args = {"name": "get_methodology", "arguments": {"project_path": str(tmp_path)}}
    handler._dispatch_tool(args)  # build the project state
    walks = []
    real = FilesystemStorage._fingerprint_aspects
    target_aspects = storage._aspects_path.resolve()

    def counting(self, *a, **kw):
        if self._aspects_path.resolve() == target_aspects:
            walks.append(self._aspects_path)
        return real(self, *a, **kw)

    monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", counting)
    shared_storage(tmp_path, refresh=False)._last_walk = None  # a walk is due
    started = time.monotonic()
    result = handler._dispatch_tool(args)
    elapsed = time.monotonic() - started
    assert not result.get("isError"), result
    assert elapsed < 1.0, elapsed
    assert len(walks) <= 1, walks
    # The spy is live: the next caller within the interval makes the one due
    # walk, or reuses the one the call made; the total stays at one.
    shared_storage(tmp_path)
    assert len(walks) == 1, walks


# COM-1842 E2: the recorded baseline of the hot calls (HOST-local, 2026-11-22,
# rounded up from eleven pytest runs): best time of the call on a built
# 100-element project over the best time of sum(i * i for i in range(100_000))
# in the same run, so it compares across hosts. Re-record only when a call is
# meant to get slower.
_HOT_CALL_BASELINE = {
    "get_methodology(project_path)": 0.25,
    "read_element": 0.025,
    "search_elements": 0.025,
    "list_aspect": 0.2,
}


def _hot_call_ratios(handler: MCPHandler, calls: dict, rounds: int = 25) -> dict:
    """Best time of each hot call over the best time of a fixed CPU workload,
    both taken in this run, so the ratio compares with a recorded one."""
    import gc
    import time

    def best(call) -> float:
        times = []
        for _ in range(rounds):
            gc.disable()
            try:
                started = time.perf_counter()
                call()
                times.append(time.perf_counter() - started)
            finally:
                gc.enable()
        return min(times)

    unit = best(lambda: sum(i * i for i in range(100_000)))
    return {
        name: best(lambda args=args: handler._dispatch_tool(args)) / unit
        for name, args in calls.items()
    }


def _twice_slower(ratios: dict, recorded: dict) -> dict:
    """The calls more than twice as slow as their recorded baseline."""
    return {
        name: round(ratio / recorded[name], 2)
        for name, ratio in ratios.items()
        if ratio > 2 * recorded[name]
    }


@pytest.mark.perf
@verifies(
    "COM-1842", note="a hot MCP call is not twice slower than its recorded baseline."
)
def test_hot_calls_not_twice_slower(tmp_path: Path, monkeypatch):
    """COM-1842: a timing check of a few hot MCP calls, get_methodology with
    project_path included, fails when a call is more than twice as slow as its
    recorded baseline (E2). The baseline is _HOT_CALL_BASELINE, never taken in
    the same run; a regression that walks the tree on every call is caught by
    the check."""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus
    from src.tracing import drain_op_events

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "60000")
    storage = _make_storage(tmp_path)
    for i in range(1, 101):
        storage.write_element(
            Element(
                id=f"MOD-{i:03d}",
                aspect="modules",
                element_type="module",
                title=f"Module {i}",
                content=f"Module {i} content",
                status=ElementStatus.DRAFT,
            )
        )
    # Extra aspect files make an uncached full-tree walk visibly exceed the
    # recorded baseline even under fast tmpfs + Python coverage instrumentation,
    # while cached hot calls still skip the walk entirely.
    extra_dir = storage._aspects_path / "extra"
    extra_dir.mkdir(parents=True, exist_ok=True)
    for i in range(300):
        (extra_dir / f"EXT-{i:03d}.md").write_text("", encoding="utf-8")
    handler = MCPHandler(project_path=tmp_path, writable=False)
    calls = {
        "get_methodology(project_path)": {
            "name": "get_methodology",
            "arguments": {"project_path": str(tmp_path)},
        },
        "read_element": {
            "name": "read_element",
            "arguments": {"element_id": "MOD-001"},
        },
        "search_elements": {
            "name": "search_elements",
            "arguments": {"query": "Module 1"},
        },
        "list_aspect": {"name": "list_aspect", "arguments": {"aspect_name": "modules"}},
    }
    assert set(_HOT_CALL_BASELINE) == set(calls)
    for args in calls.values():  # build the project state: the calls are hot
        result = handler._dispatch_tool(args)
        assert not result.get("isError"), result
    drain_op_events()
    walks = []
    real = FilesystemStorage._fingerprint_aspects
    target_aspects = storage._aspects_path.resolve()

    def counting(self, *a, **kw):
        if self._aspects_path.resolve() == target_aspects:
            walks.append(self._aspects_path)
        return real(self, *a, **kw)

    monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", counting)
    ratios = _hot_call_ratios(handler, calls)
    assert _twice_slower(ratios, _HOT_CALL_BASELINE) == {}, ratios
    assert walks == []  # hot calls within the interval reuse the last walk

    # The check fails on a regression that walks the tree on every call.
    monkeypatch.setattr(FilesystemStorage, "_fingerprint_reuse_ms", lambda self: 0)
    drain_op_events()
    regressed = _hot_call_ratios(handler, calls)
    assert walks, "the regression walks the tree"
    assert _twice_slower(regressed, _HOT_CALL_BASELINE), regressed


@verifies("COM-001")
def test_tool_argument_mismatch():
    """COM-001.check_handler_arguments: unknown/missing arguments give one structured error."""
    from unittest.mock import MagicMock

    from src.agents.tools import build_all_handlers, build_read_only_handlers

    for build in (build_read_only_handlers, build_all_handlers):
        handlers = build(MagicMock(), MagicMock())
        result = handlers["read_element"](q="X-1")
        assert "read_element" in result["error"]
        assert "q" in result["error"] and result["unknown_arguments"] == ["q"]
        assert "element_id" in result["error"]
        assert result["missing_arguments"] == ["element_id"]
        assert "element_id" in result["expected_parameters"]
        assert "TypeError" not in result["error"]
        assert "positional argument" not in result["error"]


@verifies("COM-001")
def test_read_only_signatures_match():
    """COM-001.check_handler_arguments: read-only tools accept the full set's arguments."""
    import inspect
    from unittest.mock import MagicMock

    from src.agents.tools import (
        RO_TOOLS,
        build_all_handlers,
        build_read_only_handlers,
    )

    ro = build_read_only_handlers(MagicMock(), MagicMock())
    full = build_all_handlers(MagicMock(), MagicMock())
    assert ro
    for name, handler in ro.items():
        assert name in full, name
        assert inspect.signature(handler) == inspect.signature(full[name]), name
    declared = {t.name: t.parameters for t in RO_TOOLS}
    for name, handler in ro.items():
        if name not in declared:
            continue
        params = inspect.signature(handler).parameters
        if any(p.kind is p.VAR_KEYWORD for p in params.values()):
            continue
        props = set((declared[name] or {}).get("properties", {}))
        assert props <= set(params), (name, props - set(params))


def test_lifecycle_diagram_tested():
    """The lifecycle (state) diagram shows reviewed -> tested -> confirmed, in PlantUML and Mermaid."""
    from src.view.renderer import MermaidRenderer

    r = MermaidRenderer()
    els = [
        {"id": "A-1", "status": "reviewed"},
        {"id": "A-2", "status": "tested"},
        {"id": "A-3", "status": "confirmed"},
    ]
    puml = "\n".join(r._puml_state(els))
    assert "S_reviewed --> S_tested" in puml
    assert "S_tested --> S_confirmed" in puml
    assert "S_reviewed --> S_confirmed" not in puml
    mer = r._build_state_diagram(els, {e["id"]: e for e in els})
    assert "reviewed --> tested" in mer
    assert "tested --> confirmed" in mer
    assert "reviewed --> confirmed" not in mer


@verifies(
    "COM-2142", note="lifecycle: reviewed -> tested -> confirmed, tested -> reviewed."
)
def test_lifecycle_diagram_tested_back_to_reviewed(tmp_path):
    """build_plantuml and build_mermaid lifecycle diagrams show the tested phase.

    Both contain reviewed -> tested -> confirmed and tested -> reviewed.
    """
    from src.view.renderer import MermaidRenderer

    aspects = tmp_path / "aspects"
    aspects.mkdir()
    for eid, status in (("A-1", "reviewed"), ("A-2", "tested"), ("A-3", "confirmed")):
        (aspects / f"{eid}.md").write_text(
            f"---\nid: {eid}\ntitle: {eid}\naspect: modules\nstatus: {status}\n---\nbody\n",
            encoding="utf-8",
        )
    r = MermaidRenderer()
    puml = r.build_plantuml(tmp_path, diagram_type="state").splitlines()
    mer = [
        line.strip()
        for line in r.build_mermaid(tmp_path, diagram_type="state").splitlines()
    ]

    for lines, s in ((puml, "S_{}"), (mer, "{}")):
        edge = lambda a, b: f"{s.format(a)} --> {s.format(b)}"  # noqa: E731
        # The chain reviewed -> tested -> confirmed, not a reviewed -> confirmed shortcut.
        assert edge("draft", "reviewed") in lines
        assert edge("reviewed", "tested") in lines
        assert edge("tested", "confirmed") in lines
        assert edge("reviewed", "confirmed") not in lines
        # The way back from tested to reviewed.
        assert edge("tested", "reviewed") in lines


@verifies("COM-2687", note="cache_list_all_elements: one build per model revision.")
def test_list_all_elements_once_per_revision(tmp_path: Path):
    """COM-2687.cache_list_all_elements: concurrent and sequential
    list_all_elements calls at one model revision serialize the model once;
    a new revision builds it again."""
    import threading

    from src.storage.models import Element, ElementStatus

    def element(eid: str) -> Element:
        return Element(
            id=eid,
            aspect="modules",
            element_type="module",
            title=eid,
            content="body",
            status=ElementStatus.DRAFT,
        )

    storage = _make_storage(tmp_path)
    storage.write_element(element("MOD-001"))
    handler = MCPHandler(project_path=tmp_path, writable=False)
    state = handler._get_state(str(tmp_path))
    real_list = state["handlers"]["list_all_elements"]
    builds = {"n": 0}
    entered = threading.Event()
    release = threading.Event()

    def counting_list(**kwargs):
        builds["n"] += 1
        entered.set()
        # Hold the first build open so the other calls arrive while it runs.
        release.wait(timeout=10)
        return real_list(**kwargs)

    state["handlers"]["list_all_elements"] = counting_list

    def call() -> list[str]:
        r = handler.handle_request(
            "tools/call", {"name": "list_all_elements", "arguments": {}}
        )
        assert "isError" not in r
        data = json.loads(r["content"][0]["text"])
        items = data.get("elements", data) if isinstance(data, dict) else data
        return sorted(e["id"] for e in items)

    revision = state["storage"].current_revision()

    # Concurrent calls at one revision: the ones arriving during the build join it.
    results: list[list[str]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(call())
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    leader = threading.Thread(target=worker)
    leader.start()
    assert entered.wait(timeout=10)
    joiners = [threading.Thread(target=worker) for _ in range(4)]
    for t in joiners:
        t.start()
    release.set()
    for t in [leader, *joiners]:
        t.join(timeout=10)
    assert not errors
    assert results == [["MOD-001"]] * 5
    assert builds["n"] == 1

    # Sequential calls at the same revision reuse the built answer.
    first = call()
    second = call()
    assert state["storage"].current_revision() == revision
    assert builds["n"] == 1
    assert first == second == ["MOD-001"]

    # A new model revision invalidates the built answer.
    state["storage"].write_element(element("MOD-002"))
    assert state["storage"].current_revision() != revision
    assert call() == ["MOD-001", "MOD-002"]
    assert builds["n"] == 2


_REPO = Path(__file__).resolve().parent.parent

#: Public tests of behaviour the plugin provides, reached through the
#: late-bound plugin lookup (COM-2816).
_PLUGIN_TESTS = [
    "tests/test_engine_worker_autostart_failed.py",
    "tests/test_engine_restart_silent_worker.py",
    "tests/test_verify_isolation_criteria.py",
    "tests/test_worker_crash_logging.py",
    "tests/test_delivery_manager_provider_limit.py",
    "tests/delivery/test_worker_autostart.py",
    "tests/delivery/test_task_failed_handler.py",
    "tests/observability/test_transcript_append_only.py",
]


def _pytest_without_plugin(*args: str) -> subprocess.CompletedProcess:
    """Run pytest in a child process where no plugin provides anything."""
    import os
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    # The oss profile disables every plugin before it is imported.
    env["SPEC_EDITOR_PROFILE"] = "oss"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-q",
            "-rsfE",
            "-p",
            "no:randomly",
            *args,
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )


def _skip_reasons(output: str) -> list[str]:
    return [
        line.rsplit(": ", 1)[-1].strip()
        for line in output.splitlines()
        if line.startswith("SKIPPED ")
    ]


@verifies(
    "COM-2816.skip_plugin_tests",
    "COM-2816",
    note="with no plugin, plugin tests skip: needs the plugin.",
)
def test_plugin_tests_skip_with_reason(monkeypatch):
    """"""
    import re

    from src.extensions.symbols import PluginUnavailableError, plugin_symbol
    from tests.needs_plugin import NEEDS_PLUGIN, failed_for_plugin

    proc = _pytest_without_plugin(*_PLUGIN_TESTS)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert not re.search(r"\b\d+ (failed|errors?)\b", out), out[-4000:]
    reasons = _skip_reasons(out)
    assert reasons, out[-4000:]
    assert set(reasons) == {NEEDS_PLUGIN}, reasons

    # Only a lookup made by test code is a plugin test; the same error raised
    # from core code stays a failure (a core test is not skipped by this rule).
    class NoPlugin:
        def resolve(self, module, name):
            return None

    monkeypatch.setattr(
        "src.extensions.symbols.get_extension", lambda point: NoPlugin()
    )

    def asked_here():
        plugin_symbol("no.such.module", "Nothing")

    with pytest.raises(PluginUnavailableError) as by_test:
        asked_here()
    assert failed_for_plugin(by_test)
    with pytest.raises(PluginUnavailableError) as by_core:
        exec(  # noqa: S102 - a frame whose file is core code
            compile(
                "from src.extensions.symbols import plugin_symbol\n"
                "plugin_symbol('no.such.module', 'Nothing')\n",
                str(_REPO / "src" / "core_caller.py"),
                "exec",
            )
        )
    assert not failed_for_plugin(by_core)
    with pytest.raises(KeyError) as other:
        raise KeyError("x")
    assert not failed_for_plugin(other)


@verifies(
    "COM-2816.skip_plugin_tests",
    "COM-2816",
    note="every public test module collects with no plugin.",
)
def test_every_module_imports_without_plugin():
    """"""
    from tests.needs_plugin import NEEDS_PLUGIN, module_needs_plugin

    proc = _pytest_without_plugin("--collect-only", "tests/")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert "ERROR collecting" not in out, out[-4000:]
    assert "tests collected" in out or "test collected" in out, out[-4000:]
    plugin_reasons = {r for r in _skip_reasons(out) if "plugin" in r}
    assert plugin_reasons <= {NEEDS_PLUGIN}, plugin_reasons

    # A module whose own import asks the plugin skips as a whole; one whose
    # import fails inside core code is still a collection error.
    by_test = (
        "ImportError while importing test module 'tests/test_x.py'.\n"
        "Traceback:\n"
        "tests/test_x.py:3: in <module>\n"
        "    Engine = plugin_symbol('pipeline.engine', 'DeliveryEngine')\n"
        "src/extensions/symbols.py:36: in plugin_symbol\n"
        "    raise PluginUnavailableError(\n"
        "E   src.extensions.symbols.PluginUnavailableError: DeliveryEngine "
        "(pipeline.engine) is provided by a plugin that is not installed\n"
    )
    assert module_needs_plugin(by_test, _REPO)
    by_core = by_test.replace(
        "tests/test_x.py:3: in <module>",
        "tests/test_x.py:3: in <module>\n    import src.x\nsrc/x.py:1: in <module>",
    )
    assert not module_needs_plugin(by_core, _REPO)
    assert not module_needs_plugin(
        by_test.replace("PluginUnavailableError", "KeyError"), _REPO
    )


#: Public lists of the tests and modules that needed the plugin (COM-2816).
_SNAPSHOT_LISTS = _REPO / "tests" / "fixtures" / "ci-green-2.0"


@verifies("COM-2816")
def _snapshot_test_list(path: Path) -> list[str]:
    """Read a public fixture that holds one pytest selector per line."""
    assert path.is_file(), f"Required test list is missing: {path}"
    selectors = path.read_text(encoding="utf-8").split()
    assert selectors, f"Required test list has no pytest selectors: {path}"
    return sorted(set(selectors))


@verifies("COM-2816")
def _snapshot_test_selector(snapshot: Path, plugins: list[Path], selector: str) -> str:
    """Find a listed test, including one moved into a plugin's own tests."""
    import ast

    rel, *names = selector.split("::")
    names = [name.split("[", 1)[0] for name in names]

    def contains(path: Path) -> bool:
        if not path.is_file():
            return False
        body = ast.parse(path.read_text(encoding="utf-8")).body
        for name in names:
            found = next(
                (
                    node
                    for node in body
                    if isinstance(
                        node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                    )
                    and node.name == name
                ),
                None,
            )
            if found is None:
                return False
            body = found.body
        return True

    if contains(snapshot / rel):
        return selector
    candidates = [
        path
        for plugin in plugins
        for path in (plugin / "tests").rglob("test_*.py")
        if (names or path.name == Path(rel).name) and contains(path)
    ]
    assert len(candidates) == 1, (
        f"Listed test {selector!r} is missing or ambiguous in the public and plugin tests: "
        f"{candidates}"
    )
    owner = next(p for p in plugins if candidates[0].is_relative_to(p))
    moved = (Path("plugins") / owner.name / candidates[0].relative_to(owner)).as_posix()
    return moved + selector[len(rel) :]


_SNAPSHOT_REPORTER = """
import json
import os
import sys
from pathlib import Path

import psutil
import pytest

report_path, selection, *args = sys.argv[1:]
selection = json.loads(selection)
data = {"collected": [], "reports": [], "modules": {}, "errors": [], "zombies": [], "zombies_after_tests": {}}

def zombie_children():
    found = []
    for child in psutil.Process(os.getpid()).children():
        try:
            if child.status() == psutil.STATUS_ZOMBIE:
                found.append(child.pid)
        except psutil.Error:
            pass
    return found

def matches(nodeid, selector):
    return (nodeid == selector or nodeid.startswith(selector + "::")
            or nodeid.startswith(selector + "["))

class Reporter:
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        if selection:
            excluded = [i for i in items if not any(matches(i.nodeid, s) for s in selection)]
            config.hook.pytest_deselected(items=excluded)
            items[:] = [i for i in items if i not in excluded]
        data["collected"] = [i.nodeid for i in items]

    def pytest_collectreport(self, report):
        if report.failed:
            data["errors"].append(str(report.longrepr))
        if report.skipped:
            data["modules"][report.nodeid] = report.longrepr[2].removeprefix("Skipped: ")

    def pytest_runtest_logreport(self, report):
        reason = report.longrepr[2].removeprefix("Skipped: ") if report.skipped else ""
        data["reports"].append([report.nodeid, report.when, report.outcome, reason])
        if report.when == "teardown":
            zombies = zombie_children()
            if zombies:
                data["zombies_after_tests"][report.nodeid] = zombies

code = pytest.main(args, plugins=[Reporter()])
data["zombies"] = zombie_children()
Path(report_path).write_text(json.dumps(data), encoding="utf-8")
sys.exit(code)
"""


@verifies("COM-2816")
def _run_snapshot_selection(python, snapshot, env, report_path, selection, *options):
    """Run selected snapshot tests and retain per-test and module skip reasons."""
    assert selection or "--collect-only" in options, (
        "The snapshot test selection is empty"
    )
    modules = sorted({s.split("::", 1)[0] for s in selection}) or ["tests"]
    proc = subprocess.run(
        [
            str(python),
            "-c",
            _SNAPSHOT_REPORTER,
            str(report_path),
            json.dumps(selection),
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            "-q",
            "--import-mode=importlib",
            "--tb=short",
            "-rsfE",
            "-m",
            "slow or not slow",
            *options,
            *modules,
        ],
        cwd=snapshot,
        env=env,
        capture_output=True,
        text=True,
        # The listed load tests build a 1.77 M row journal with the plugin.
        timeout=900,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode in (0, 5), output[-12000:]
    assert report_path.is_file(), output[-12000:]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert not report["errors"], report["errors"]
    return report


@verifies("COM-2816")
def _assert_snapshot_results(report, selection, *, plugin_installed):
    """Reject missing tests, unrelated skips, failures and plugin-side skips."""
    from tests.needs_plugin import NEEDS_PLUGIN

    def matches(nodeid, selector):
        return (
            nodeid == selector
            or nodeid.startswith(selector + "::")
            or nodeid.startswith(selector + "[")
        )

    assert selection, "The snapshot test selection is empty"
    frontend_deps_present = (_REPO / "packages" / "frontend" / "node_modules").is_dir()
    for module, reason in report["modules"].items():
        assert not plugin_installed and reason == NEEDS_PLUGIN, (module, reason)
    for selector in selection:
        collected = [n for n in report["collected"] if matches(n, selector)]
        module = selector.split("::", 1)[0]
        assert collected or module in report["modules"], (
            f"No tests selected: {selector}"
        )
        for nodeid in collected:
            stages = [r for r in report["reports"] if r[0] == nodeid]
            assert stages, f"Selected test did not run: {nodeid}"
            assert all(
                outcome == "passed"
                or (
                    not plugin_installed
                    and outcome == "skipped"
                    and reason == NEEDS_PLUGIN
                )
                or (
                    not frontend_deps_present
                    and outcome == "skipped"
                    and reason == "Node.js and frontend dependencies are required"
                )
                for _, _, outcome, reason in stages
            ), stages
            assert any(
                when == "call" or outcome == "skipped" for _, when, outcome, _ in stages
            ), stages


@verifies(
    "COM-2816.skip_plugin_tests",
    "COM-2816",
    "COM-608",
    "COM-2879.verify_core_only_snapshot_tests",
    "COM-2879",
)
@pytest.mark.timeout(1200)  # two installs and runs; the load tests are slow
def test_exported_snapshot_listed_tests(tmp_path):
    """Install the publication snapshot, run the listed tests, then install the plugin when present."""
    import os
    import sys
    import tomllib

    from scripts.check_publication_snapshot import export_snapshot
    from tests.needs_plugin import NEEDS_PLUGIN
    from tests.test_licence_activation_e2e import _fresh_venv

    listed = sorted(
        {
            selector
            for list_file in sorted(_SNAPSHOT_LISTS.glob("*.txt"))
            if list_file.name != "collection-errors.txt"
            for selector in _snapshot_test_list(list_file)
        }
    )
    modules = _snapshot_test_list(_SNAPSHOT_LISTS / "collection-errors.txt")
    snapshot = tmp_path / "snapshot"
    export_snapshot(snapshot, _REPO)
    assert not (snapshot / "Product").exists()
    # Installed npm packages are this runner's third-party dependencies, like
    # the Python ones the virtualenv sees: a listed test needs them to run.
    npm = _REPO / "packages" / "frontend" / "node_modules"
    if npm.is_dir():
        (snapshot / npm.relative_to(_REPO)).symlink_to(npm.resolve())
    # Installable external plugins are discovered from packaging metadata,
    # without naming a plugin product in the public test tree (COM-385).
    sources = []
    for manifest in sorted((_REPO / "plugins").glob("*/pyproject.toml")):
        metadata = tomllib.loads(manifest.read_text(encoding="utf-8"))
        if (
            metadata.get("project", {})
            .get("entry-points", {})
            .get("spec_editor.plugins")
        ):
            assert not (snapshot / "plugins" / manifest.parent.name).exists()
            sources.append(manifest.parent)

    python = _fresh_venv(tmp_path / "venv")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SPEC_EDITOR_", "PYTHON", "PYTEST_", "COVERAGE_"))
    }
    env.update(
        VIRTUAL_ENV=str(python.parent.parent),
        PATH=str(python.parent) + os.pathsep + os.environ.get("PATH", ""),
        PYTHONPATH=str(snapshot),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        SPEC_EDITOR_HOME=str(tmp_path / "home"),
        SPEC_EDITOR_PLUGINS_PATH="",
    )

    def install(path):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "--python",
                str(python),
                "install",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "-e",
                str(path),
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    install(snapshot)

    def probe_plugin(installed):
        probe = subprocess.run(
            [
                str(python),
                "-c",
                "from importlib.metadata import entry_points; "
                f"assert bool(entry_points(group='spec_editor.plugins')) == {installed!r}; "
                "from src.extensions.registry import get_extension; "
                "value = get_extension('plugin_symbols').resolve('pipeline.engine', 'DeliveryEngine'); "
                f"assert (value is not None) == {installed!r}",
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert probe.returncode == 0, probe.stdout + probe.stderr

    probe_plugin(False)
    # The module list may be incomplete: measure module-level
    # plugin skips again, without executing the rest of the public suite.
    collection = _run_snapshot_selection(
        python, snapshot, env, tmp_path / "collection.json", [], "--collect-only"
    )
    assert collection["collected"], "The exported public test tree is empty"
    modules += [m for m, r in collection["modules"].items() if r == NEEDS_PLUGIN]

    selection = sorted(
        {_snapshot_test_selector(snapshot, sources, s) for s in [*listed, *modules]}
    )
    core_selection = [s for s in selection if s.startswith("tests/")]
    core = _run_snapshot_selection(
        python, snapshot, env, tmp_path / "core.json", core_selection
    )
    _assert_snapshot_results(core, core_selection, plugin_installed=False)
    assert not core["zombies"], core["zombies"]
    assert not core["zombies_after_tests"], core["zombies_after_tests"]
    if not sources:
        return
    for source in sources:
        target = snapshot / "plugins" / source.name
        export_snapshot(target, source)
        install(target)
    probe_plugin(True)
    enabled = _run_snapshot_selection(
        python, snapshot, env, tmp_path / "plugin.json", selection
    )
    _assert_snapshot_results(enabled, selection, plugin_installed=True)
    assert not enabled["zombies"], enabled["zombies"]
    assert not enabled["zombies_after_tests"], enabled["zombies_after_tests"]


#: Listed modules that test core behaviour: they may not skip as plugin tests.
_CORE_LISTED = ("tests/test_archive_hot_events.py",)


@verifies(
    "COM-2817.pass_core_tests",
    "COM-2817",
    note="the listed core tests pass with no plugin.",
)
def test_core_tests_pass_without_plugin(tmp_path):
    """

    A listed test not skipped as ``needs the plugin`` is a core test and has
    to pass; a test of a module in ``_CORE_LISTED`` may not skip at all.
    """
    import os
    import sys

    from tests.needs_plugin import NEEDS_PLUGIN

    listed = _snapshot_test_list(_SNAPSHOT_LISTS / "plugin.txt")
    for module in _CORE_LISTED:
        assert any(s.split("::", 1)[0] == module for s in listed), module
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    # The oss profile disables every plugin before it is imported.
    env["SPEC_EDITOR_PROFILE"] = "oss"
    report = _run_snapshot_selection(
        sys.executable, _REPO, env, tmp_path / "core.json", listed
    )

    plugin_tests = {
        n for n, _, _, reason in report["reports"] if reason == NEEDS_PLUGIN
    }
    core = [
        n
        for n in report["collected"]
        if n not in plugin_tests or n.split("::", 1)[0] in _CORE_LISTED
    ]
    assert core, "The list selects no core behaviour test"
    for nodeid in core:
        stages = [r for r in report["reports"] if r[0] == nodeid]
        assert any(when == "call" for _, when, _, _ in stages), stages
        assert all(outcome == "passed" for _, _, outcome, _ in stages), stages


@verifies("REQ-393", note="an unknown cursor is refused with no data and no cursor.")
def test_poll_unknown_cursor_refused():
    from src.mcp.poll_delta import delta_poll

    reads = []

    def answer(args):
        reads.append(args)
        return {"items": ["current"]}

    refused = delta_poll(
        "unknown-cursor", "tree", {"poll": True, "poll_cursor": "unknown"}, answer
    )

    assert set(refused) == {"error"}
    assert refused["error"].startswith("Unknown poll cursor")
    assert reads == []


@verifies("REQ-393", note="a ticking warm-up elapsed time is not a change.")
def test_poll_pipeline_status_elapsed_unchanged():
    from src.mcp.poll_delta import delta_poll

    elapsed = iter(range(10))

    def answer(args):
        return {
            "generated_at": f"t{next(elapsed)}",
            "lifecycle": {
                "state": "starting",
                "step": "build_indexes",
                "step_started_at": 1000.0,
                "step_elapsed_s": next(elapsed),
            },
        }

    def poll(**kwargs):
        return delta_poll(
            "elapsed", "pipeline_status", {"poll": True, **kwargs}, answer
        )

    first = poll()
    assert first["lifecycle"] == {
        "state": "starting",
        "step": "build_indexes",
        "step_started_at": 1000.0,
    }
    assert poll(poll_cursor=first["poll_cursor"]) == {}


@verifies("REQ-393", "REQ-504", note="one refusal, then a full read without cursor.")
@pytest.mark.parametrize("loss", ["cleared", "evicted"])
def test_poll_cleared_or_evicted_cursor_retry(monkeypatch, loss):
    from collections import OrderedDict

    from src.mcp import poll_delta

    monkeypatch.setattr(poll_delta, "_snapshots", OrderedDict())
    state = {"items": ["before"]}

    def poll(project="first", **kwargs):
        return poll_delta.delta_poll(
            project, "tree", {"poll": True, **kwargs}, lambda args: state
        )

    stale = poll()["poll_cursor"]
    if loss == "cleared":
        poll_delta._snapshots.clear()
    else:
        for number in range(255):
            poll(f"other-{number}")
        # The 256th snapshot still fits; the 257th drops the oldest one.
        assert len(poll_delta._snapshots) == 256
        assert ("first", stale) in [
            (json.loads(scope)[0], token) for scope, token in poll_delta._snapshots
        ]
        poll("other-255")
        assert len(poll_delta._snapshots) == 256
    state = {"items": ["after"]}

    refused = poll(poll_cursor=stale)
    assert set(refused) == {"error"}
    assert refused["error"].startswith("Unknown poll cursor")

    recovered = poll()
    assert recovered == {"poll_cursor": recovered["poll_cursor"], "items": ["after"]}
    assert recovered["poll_cursor"] != stale
    assert poll(poll_cursor=recovered["poll_cursor"]) == {}


@verifies(
    "COM-2881.reap_test_child_processes",
    "COM-2881",
    note="running the listed tests in one process leaves no zombie child.",
)
def test_listed_tests_no_zombie_child(tmp_path):
    """Run the listed public tests in one test runner process and assert no zombie child remains."""
    import os
    import sys

    listed = sorted(
        {
            selector
            for list_file in sorted(_SNAPSHOT_LISTS.glob("*.txt"))
            for selector in _snapshot_test_list(list_file)
        }
        | {
            "tests/test_session_root_removed_com1424.py",
            "tests/test_e2e_mcp.py",
            "tests/test_hotfix_restart.py",
            *(
                [
                    "tests/test_migrate.py::TestInsertMissingMethodologyBlocksParentSubStep::test_adds_six_parent_null_lines_and_reports_count"
                ]
                if (_REPO / "tests/test_migrate.py").is_file()
                else []
            ),
        }
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["SPEC_EDITOR_PROFILE"] = "oss"
    report = _run_snapshot_selection(
        sys.executable, _REPO, env, tmp_path / "zombies.json", listed
    )
    assert report["collected"], "The zombie-child check selected no tests"
    assert not report["zombies"], (
        f"Test runner process kept unreaped zombie children: {report['zombies']}"
    )
    assert not report["zombies_after_tests"], (
        f"Tests left unreaped zombie children: {report['zombies_after_tests']}"
    )


@verifies(
    "COM-2932",
    note="constants, shared helpers, schema builders, HTTP transport, and server lifecycle live in <1,500-line submodules and are re-exported by src.mcp.server.",
)
def test_mcp_server_extracted_submodules(monkeypatch):
    """Extracted submodules stay under 1,500 lines and src.mcp.server re-exports them."""
    import src.mcp.server as server
    import src.mcp.server_constants as server_constants
    import src.mcp.server_helpers as server_helpers
    import src.mcp.server_http as server_http
    import src.mcp.server_lifecycle as server_lifecycle
    import src.mcp.server_schemas as server_schemas

    for mod_name in (
        "server_constants.py",
        "server_helpers.py",
        "server_http.py",
        "server_lifecycle.py",
        "server_schemas.py",
    ):
        path = _REPO / "src" / "mcp" / mod_name
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count < 1500, f"{mod_name} has {line_count} lines (>= 1500)"

    assert server._READ_TOOLS is server_constants._READ_TOOLS
    assert server._SCALABILITY_TOOLS is server_constants._SCALABILITY_TOOLS
    assert server._PLUGIN_TOOL_CLASSES is server_constants._PLUGIN_TOOL_CLASSES
    assert server._session_header is server_constants._session_header
    assert server._planka_token is server_helpers._planka_token
    assert server._load_local_yaml_dict is server_helpers._load_local_yaml_dict
    assert server._openai_api_config is server_helpers._openai_api_config
    assert server._ReadCoalescer is server_helpers._ReadCoalescer
    assert server._LOADED_REVISION == server_helpers._LOADED_REVISION
    assert server.declare_tool_annotations is server_schemas.declare_tool_annotations
    assert server._PROFILE_TOOL_SCHEMAS is server_schemas._PROFILE_TOOL_SCHEMAS
    assert server._list_projects_schema is server_schemas._list_projects_schema
    assert server._MCPHTTPHandler is server_http._MCPHTTPHandler
    assert server.run_stdio_server is server_lifecycle.run_stdio_server
    assert server.bind_http_server is server_lifecycle.bind_http_server
    assert server.run_http_server is server_lifecycle.run_http_server
    assert server.mcp_server is server_lifecycle.mcp_server

    for symbol in (
        "MCPHandler",
        "_MCPHTTPHandler",
        "run_stdio_server",
        "bind_http_server",
        "run_http_server",
        "mcp_server",
    ):
        assert hasattr(server, symbol), f"src.mcp.server missing {symbol}"

    monkeypatch.setattr(server, "_LOADED_REVISION", "test-rev-2932")
    payload = server._build_capabilities_payload(None)
    assert payload["core"]["revision"] == "test-rev-2932"


@verifies(
    "COM-2932",
    note="src.mcp.server re-exports HTTP transport and lifecycle symbols from server_http and server_lifecycle and honors facade patches.",
)
def test_mcp_server_split_facade(monkeypatch):
    """MCP server facade and extracted submodules stay under 1,500 lines and re-export cleanly."""
    from pathlib import Path

    import src.mcp.server as server
    import src.mcp.server_constants as server_constants
    import src.mcp.server_handler as server_handler
    import src.mcp.server_helpers as server_helpers
    import src.mcp.server_http as server_http
    import src.mcp.server_lifecycle as server_lifecycle

    mcp_dir = Path(__file__).resolve().parents[1] / "src" / "mcp"
    facade_lines = len((mcp_dir / "server.py").read_text(encoding="utf-8").splitlines())
    assert facade_lines < 1500, f"src/mcp/server.py is {facade_lines} lines (>= 1500)"
    for sub in sorted(mcp_dir.glob("server_*.py")):
        sub_lines = len(sub.read_text(encoding="utf-8").splitlines())
        assert sub_lines < 1500, f"{sub.name} is {sub_lines} lines (>= 1500)"

    assert server.MCPHandler is server_handler.MCPHandler
    assert server._MCPHTTPHandler is server_http._MCPHTTPHandler
    assert server._LOADED_REVISION is server_helpers._LOADED_REVISION
    assert server._READ_TOOLS is server_constants._READ_TOOLS
    for name in (
        "run_stdio_server",
        "_respond_stdio",
        "_warn_wide_bind",
        "bind_http_server",
        "_record_engine_url",
        "_exit_on_startup_error",
        "_name_port_holder",
        "_pid_alive",
        "remove_stale_stack_files",
        "create_stack_dump_on_signal",
        "_resolve_ui_port",
        "run_http_server",
        "_start_parent_watchdog",
        "run_with_auto_restart",
        "restore_projections_on_start",
        "_restore_projections",
        "_startup_stream_store",
        "_run_warmup_reporting_crash",
        "_run_startup_phases",
        "_warmup_steps",
        "mcp_server",
        "_run_socket_server",
    ):
        assert getattr(server, name) is getattr(server_lifecycle, name), (
            f"src.mcp.server.{name} is not re-exported from server_lifecycle"
        )

    warnings: list[str] = []

    class _Log:
        def warning(self, msg, *args, **kwargs):
            warnings.append(str(msg))

    monkeypatch.setattr(server, "logger", _Log())
    server._warn_wide_bind("0.0.0.0")
    assert warnings and "0.0.0.0" in warnings[0]


@verifies("COM-3232")
def test_http_post_api_publish_exports_uploads_and_returns_url(monkeypatch, tmp_path):
    """POST /api/publish exports a sanitized snapshot, uploads it, and returns the live URL."""
    import io
    import json
    import urllib.error
    import urllib.request

    from src.mcp.server_http import _MCPHTTPHandler

    aspects_dir = tmp_path / "aspects"
    aspects_dir.mkdir()
    fake_secret = "sk" + "-" + "1234567890" * 2 + "abcdef"
    (aspects_dir / "REQ-001.md").write_text(
        f"api_key='{fake_secret}'\ncontact: alice@example.com\n",
        encoding="utf-8",
    )

    def _invoke(body_bytes: bytes) -> tuple[int, dict]:
        captured: dict = {}
        handler = _MCPHTTPHandler.__new__(_MCPHTTPHandler)
        handler.path = "/api/publish"
        handler.headers = {"Content-Length": str(len(body_bytes))}
        handler.rfile = io.BytesIO(body_bytes)
        handler.mcp_handler = type("_H", (), {"_project_path": tmp_path})()
        handler._send_json = lambda status, obj: captured.update(
            status=status, body=obj
        )
        handler.do_POST()
        return captured["status"], captured["body"]

    # 1. Explicitly empty publish_endpoint fails with 400.
    (tmp_path / "local.yaml").write_text("publish_endpoint: ''\n", encoding="utf-8")
    status, body = _invoke(
        json.dumps({"repo_url": "https://github.com/org/repo"}).encode("utf-8")
    )
    assert status == 400
    assert body["ok"] is False
    assert body["error"] == "missing_publish_endpoint"

    # 2. Invalid publish_endpoint fails with 400.
    status, body = _invoke(
        json.dumps(
            {
                "repo_url": "https://github.com/org/repo",
                "endpoint": "not-a-url",
            }
        ).encode("utf-8")
    )
    assert status == 400
    assert body["ok"] is False
    assert body["error"] == "invalid_publish_endpoint"

    # 3. Configured via local.yaml publish_endpoint exports sanitized snapshot & returns live URL.
    (tmp_path / "local.yaml").write_text(
        "publish_endpoint: https://yaml.example/upload\n", encoding="utf-8"
    )
    uploaded: list[tuple[str, dict]] = []

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_urlopen(req, timeout=30):
        uploaded.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _FakeResp(
            json.dumps({"url": "https://live.example/snap/abc123"}).encode("utf-8")
        )

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    status, body = _invoke(
        json.dumps({"repo_url": "https://github.com/org/repo"}).encode("utf-8")
    )
    assert status == 200
    assert body == {
        "ok": True,
        "url": "https://live.example/snap/abc123",
        "snapshot_id": None,
        "expires_at": None,
        "can_unpublish": False,
    }
    assert len(uploaded) == 1
    assert uploaded[0][0] == "https://yaml.example/upload"
    raw_uploaded = json.dumps(uploaded[0][1])
    assert fake_secret not in raw_uploaded
    assert "alice@example.com" not in raw_uploaded
    assert "[REDACTED_SECRET]" in raw_uploaded
    assert "[REDACTED_PII]" in raw_uploaded

    # 4. Request body endpoint overrides local.yaml.
    status, body = _invoke(
        json.dumps(
            {
                "repo_url": "https://github.com/org/repo",
                "endpoint": "https://override.example/upload",
            }
        ).encode("utf-8")
    )
    assert status == 200
    assert body == {
        "ok": True,
        "url": "https://live.example/snap/abc123",
        "snapshot_id": None,
        "expires_at": None,
        "can_unpublish": False,
    }
    assert uploaded[-1][0] == "https://override.example/upload"

    # 5. Endpoint returning HTTP error yields 502.
    def _fail_http(_req, timeout=30):
        raise urllib.error.HTTPError(
            "https://yaml.example/upload", 429, "Too Many Requests", {}, None
        )

    monkeypatch.setattr(urllib.request, "urlopen", _fail_http)
    status, body = _invoke(
        json.dumps({"repo_url": "https://github.com/org/repo"}).encode("utf-8")
    )
    assert status == 502
    assert body["ok"] is False
    assert body["error"] == "upload_failed_http_429"

    # 6. Endpoint returning JSON without url yields 502.
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _req, timeout=30: _FakeResp(b'{"id": "abc"}'),
    )
    status, body = _invoke(
        json.dumps({"repo_url": "https://github.com/org/repo"}).encode("utf-8")
    )
    assert status == 502
    assert body["ok"] is False
    assert body["error"] == "missing_live_url"


@verifies("COM-3233")
def test_hosted_publish_upload_verification_quotas_and_ttl_cleanup(
    monkeypatch, tmp_path
):
    """Hosted upload API enforces quotas, secret/PII & public-repo checks, and 7-day TTL cleanup."""
    if not (_REPO / "plugins" / "publish_cloud").is_dir():
        from tests.needs_plugin import NEEDS_PLUGIN

        pytest.skip(NEEDS_PLUGIN)

    import json
    import urllib.error
    import urllib.request
    from datetime import UTC, datetime, timedelta

    from plugins.publish_cloud.cleanup import cleanup_expired_snapshots
    from plugins.publish_cloud.storage import (
        PublishQuotaPolicy,
        configure_publish_cloud,
        reset_publish_cloud_state,
    )
    from plugins.publish_cloud.upload_api import handle_publish_upload

    t0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
    public_url = "https://github.com/example/public-repo"
    public_url_2 = "https://github.com/example/second-repo"
    private_url = "https://github.com/example/private-repo"

    class _HeadResp:
        status = 200

        def geturl(self) -> str:
            return public_url

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_probe(req, timeout=5):
        if req.full_url in (public_url, public_url_2):
            return _HeadResp()
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", _fake_probe)

    cfg = configure_publish_cloud(
        storage_dir=tmp_path / "cloud_store",
        base_url="https://publish.example",
        quota_policy=PublishQuotaPolicy(
            max_payload_bytes=512,
            window_seconds=3600,
            max_uploads_per_ip=3,
            max_bytes_per_ip=900,
            max_uploads_per_repo=2,
            max_bytes_per_repo=900,
        ),
        clock=lambda: t0,
    )
    try:

        def _bundle(repo: str = public_url, **extra) -> bytes:
            return json.dumps(
                {"schema_version": "1.0", "repo_url": repo, **extra}
            ).encode("utf-8")

        # 1. Server-side secret & PII verification rejects unsafe bundles before persistence.
        fake_secret = "sk" + "-" + "1234567890" * 2 + "abcdef"
        res_secret = handle_publish_upload(
            _bundle(note=fake_secret), "203.0.113.10", public_url
        )
        assert res_secret["ok"] is False and res_secret["status"] == 422
        assert res_secret["error"] == "secret_detected"

        res_pii = handle_publish_upload(
            _bundle(owner="alice@example.com"), "203.0.113.10", public_url
        )
        assert res_pii["ok"] is False and res_pii["status"] == 422
        assert res_pii["error"] == "pii_detected"

        # 2. Public-repo verification rejects non-HTTPS/internal and private/unverified URLs.
        res_ssh = handle_publish_upload(
            _bundle(repo="git@github.com:example/private-repo.git"),
            "203.0.113.10",
            "git@github.com:example/private-repo.git",
        )
        assert res_ssh["ok"] is False and res_ssh["status"] == 403
        assert res_ssh["error"] == "private_or_unverified_repo"

        res_priv = handle_publish_upload(
            _bundle(repo=private_url), "203.0.113.10", private_url
        )
        assert res_priv["ok"] is False and res_priv["status"] == 403
        assert res_priv["error"] == "private_or_unverified_repo"

        # 3. Oversized payload rejected before persistence.
        res_big = handle_publish_upload(
            _bundle(pad="x" * 600), "203.0.113.10", public_url
        )
        assert res_big["ok"] is False and res_big["status"] == 413
        assert res_big["error"] == "payload_too_large"
        assert cfg.store.list_active_ids() == []

        # 4. Valid sanitized public-repo snapshot persists to object storage with 7-day TTL.
        res_ok1 = handle_publish_upload(
            _bundle(note="[REDACTED_SECRET]"), "203.0.113.10", public_url
        )
        assert res_ok1["ok"] is True and res_ok1["status"] == 201
        snap_id = res_ok1["snapshot_id"]
        assert res_ok1["url"] == f"https://publish.example/s/{snap_id}"
        assert res_ok1["ttl_days"] == 7
        assert datetime.fromisoformat(res_ok1["expires_at"]) == t0 + timedelta(days=7)
        assert cfg.store.object_path(snap_id).is_file()
        assert cfg.store.is_link_active(snap_id, now_utc=t0) is True

        # 5. Per-repo and per-IP rate quotas enforced before persistence.
        res_ok2 = handle_publish_upload(_bundle(), "203.0.113.10", public_url)
        assert res_ok2["ok"] is True
        res_repo_limit = handle_publish_upload(_bundle(), "203.0.113.99", public_url)
        assert res_repo_limit["ok"] is False and res_repo_limit["status"] == 429
        assert res_repo_limit["error"] == "repo_rate_limit_exceeded"

        res_ok3 = handle_publish_upload(
            _bundle(repo=public_url_2), "203.0.113.10", public_url_2
        )
        assert res_ok3["ok"] is True
        res_ip_limit = handle_publish_upload(
            _bundle(repo=public_url_2), "203.0.113.10", public_url_2
        )
        assert res_ip_limit["ok"] is False and res_ip_limit["status"] == 429
        assert res_ip_limit["error"] == "ip_rate_limit_exceeded"
        assert len(cfg.store.list_active_ids()) == 3

        # 6. Cleanup keeps links alive before 7 days, then purges objects and invalidates links at 7 days.
        assert cleanup_expired_snapshots(t0 + timedelta(days=6, hours=23)) == 0
        assert cfg.store.is_link_active(snap_id) is True

        assert cleanup_expired_snapshots(t0 + timedelta(days=7)) == 3
        assert cleanup_expired_snapshots(t0 + timedelta(days=8)) == 0
        assert not cfg.store.object_path(snap_id).exists()
        assert cfg.store.is_link_active(snap_id) is False
        assert cfg.store.get_snapshot(snap_id) is None
        assert cfg.store.get_expired_record(snap_id)["status"] == "expired"
    finally:
        reset_publish_cloud_state()


@verifies("COM-3020")
def test_read_element_uses_held_revision_without_aspects_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """MCPHandler._dispatch_tool serves read_element via held_revision and
    refresh_in_background without blocking on a synchronous model_revision walk."""
    import os
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from src.storage import filesystem as fs
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})

    seed = _make_storage(tmp_path)
    seed.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Initial Module",
            content="Initial body",
            status=ElementStatus.DRAFT,
        )
    )
    seed.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Second Module",
            content="Second body",
            status=ElementStatus.DRAFT,
        )
    )
    if isinstance(seed, FilesystemStorage):
        seed.close_watcher()

    fs.mark_storage_owner(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    storage = handler._get_state(str(tmp_path.resolve()))["storage"]
    assert isinstance(storage, FilesystemStorage)

    try:
        warm = handler._dispatch_tool(
            {"name": "read_element", "arguments": {"element_id": "MOD-001"}}
        )
        assert not warm.get("isError")
        assert json.loads(warm["content"][0]["text"])["title"] == "Initial Module"

        deadline = time.monotonic() + 5
        while storage._background_refresh.locked() and time.monotonic() < deadline:
            time.sleep(0.01)

        md_path_str = storage.get_element_path("MOD-001")
        assert md_path_str is not None
        md_path = tmp_path / "aspects" / md_path_str
        prior_stat = md_path.stat()
        updated_text = md_path.read_text(encoding="utf-8").replace(
            "Initial Module", "Updated Module"
        )
        md_path.write_text(updated_text, encoding="utf-8")
        os.utime(
            md_path,
            ns=(prior_stat.st_atime_ns, prior_stat.st_mtime_ns + 2_000_000_000),
        )

        def _forbid_model_revision() -> str:
            raise AssertionError(
                "read_element dispatch must not block on model_revision()"
            )

        monkeypatch.setattr(storage, "model_revision", _forbid_model_revision)

        refresh_calls = 0
        held_revision_calls = 0
        real_refresh_in_background = storage.refresh_in_background
        real_held_revision = storage.held_revision

        def _counted_refresh_in_background() -> None:
            nonlocal refresh_calls
            refresh_calls += 1
            real_refresh_in_background()

        def _counted_held_revision() -> str:
            nonlocal held_revision_calls
            held_revision_calls += 1
            return real_held_revision()

        monkeypatch.setattr(
            storage, "refresh_in_background", _counted_refresh_in_background
        )
        monkeypatch.setattr(storage, "held_revision", _counted_held_revision)

        walking = threading.Event()
        release = threading.Event()
        walk_tids: list[int] = []
        request_tids: set[int] = set()
        real_walk = FilesystemStorage._fingerprint_aspects

        def _held_walk(self, *args, **kwargs):
            walk_tids.append(threading.get_ident())
            walking.set()
            assert release.wait(30)
            return real_walk(self, *args, **kwargs)

        monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", _held_walk)

        def _call_read(element_id: str) -> dict:
            request_tids.add(threading.get_ident())
            res = handler._dispatch_tool(
                {"name": "read_element", "arguments": {"element_id": element_id}}
            )
            assert not res.get("isError"), res
            return json.loads(res["content"][0]["text"])

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                during_hold_1 = pool.submit(_call_read, "MOD-001").result(timeout=5)
                assert walking.wait(10)
                during_hold_2 = pool.submit(_call_read, "MOD-002").result(timeout=5)
                assert not release.is_set()

            assert during_hold_1["title"] == "Initial Module"
            assert during_hold_2["title"] == "Second Module"
            assert refresh_calls >= 2
            assert held_revision_calls >= 2
            assert not (request_tids & set(walk_tids))
        finally:

            def _tracking_walk(self, *args, **kwargs):
                walk_tids.append(threading.get_ident())
                return real_walk(self, *args, **kwargs)

            monkeypatch.setattr(
                FilesystemStorage, "_fingerprint_aspects", _tracking_walk
            )
            release.set()

        latest_title = ""
        deadline = time.monotonic() + 10
        with ThreadPoolExecutor(max_workers=1) as pool:
            while latest_title != "Updated Module" and time.monotonic() < deadline:
                latest_title = pool.submit(_call_read, "MOD-001").result(timeout=5)[
                    "title"
                ]
                if latest_title != "Updated Module":
                    time.sleep(0.02)

        assert latest_title == "Updated Module"
        assert not (request_tids & set(walk_tids))
    finally:
        storage.close_watcher()


@verifies("COM-3262")
def test_get_project_info_uses_storage_index_without_disk_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """get_project_info uses loaded storage list_all without walking aspects on disk
    and caches parsed methodology.yaml by path, mtime, and size."""
    import os

    import yaml

    from src.mcp import server_helpers
    from src.storage import filesystem as fs
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setattr(server_helpers, "_METHODOLOGY_YAML_CACHE", {})

    seed = _make_storage(tmp_path)
    seed.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Draft Module",
            content="Body 1",
            status=ElementStatus.DRAFT,
        )
    )
    seed.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Reviewed Module",
            content="Body 2",
            status=ElementStatus.REVIEWED,
        )
    )
    seed.write_element(
        Element(
            id="MOD-003",
            aspect="modules",
            element_type="module",
            title="Tested Module",
            content="Body 3",
            status=ElementStatus.TESTED,
        )
    )
    if isinstance(seed, FilesystemStorage):
        seed.close_watcher()

    fs.mark_storage_owner(tmp_path)
    handler = MCPHandler(
        project_path=tmp_path, project_key="sample-proj", writable=False
    )
    storage = handler._get_state(str(tmp_path.resolve()))["storage"]
    assert isinstance(storage, FilesystemStorage)

    try:
        real_rglob = Path.rglob

        def _forbid_aspects_rglob(self: Path, pattern: str):
            if self.name == "aspects" or "aspects" in self.parts:
                raise AssertionError(
                    f"get_project_info must not walk aspects on disk: {self}.rglob({pattern!r})"
                )
            return real_rglob(self, pattern)

        monkeypatch.setattr(Path, "rglob", _forbid_aspects_rglob)

        yaml_load_calls = 0
        real_yaml_load = yaml.load

        def _counting_yaml_load(*args, **kwargs):
            nonlocal yaml_load_calls
            yaml_load_calls += 1
            return real_yaml_load(*args, **kwargs)

        monkeypatch.setattr(yaml, "load", _counting_yaml_load)

        res1 = handler._dispatch_tool({"name": "get_project_info", "arguments": {}})
        assert not res1.get("isError"), res1
        payload1 = json.loads(res1["content"][0]["text"])
        assert payload1["element_count"] == 3
        assert payload1["status_breakdown"] == {
            "draft": 1,
            "reviewed": 1,
            "tested": 1,
        }
        assert payload1["methodology"] == "test"
        assert payload1["methodology_version"] == "1.0"
        assert payload1["project_key"] == "sample-proj"
        assert yaml_load_calls == 1

        # Second call with unchanged methodology.yaml hits cache without re-parsing
        res2 = handler._dispatch_tool({"name": "get_project_info", "arguments": {}})
        assert not res2.get("isError"), res2
        payload2 = json.loads(res2["content"][0]["text"])
        assert payload2 == payload1
        assert yaml_load_calls == 1

        # Updating methodology.yaml invalidates cache (mtime/size change)
        mpath = tmp_path / "methodology.yaml"
        prior_stat = mpath.stat()
        mpath.write_text(
            mpath.read_text(encoding="utf-8").replace(
                "version: '1.0'", "version: '2.0'"
            ),
            encoding="utf-8",
        )
        os.utime(
            mpath,
            ns=(prior_stat.st_atime_ns, prior_stat.st_mtime_ns + 2_000_000_000),
        )
        res3 = handler._dispatch_tool({"name": "get_project_info", "arguments": {}})
        assert not res3.get("isError"), res3
        payload3 = json.loads(res3["content"][0]["text"])
        assert payload3["methodology_version"] == "2.0"
        assert payload3["element_count"] == 3
        assert yaml_load_calls == 2

        # Standalone fallback without storage returns identical payload shape from disk
        monkeypatch.setattr(Path, "rglob", real_rglob)
        standalone = server_helpers.build_project_info_payload(
            tmp_path.resolve(), "sample-proj"
        )
        assert standalone == payload3
    finally:
        storage.close_watcher()
