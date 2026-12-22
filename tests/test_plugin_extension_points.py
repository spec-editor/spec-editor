"""Tests for the phase 11.1 plugin extension points (``src/hooks.py`` +
wiring into ``src/mcp/server.py``, ``src/journal/**``, ``src/mcp/system_tools.py``).

A fake plugin is injected via ``src.hooks.register_test_plugin`` /
``clear_test_plugins`` — see ``docs/PLUGINS.md``'s "Discovery order" note —
instead of monkeypatching ``get_plugins`` directly, so real (already
discovered) plugins keep working normally alongside it.

HTTP-level tests mirror ``tests/test_breakpoint_hook.py``'s pattern: a real
``ThreadingHTTPServer`` + ``_MCPHTTPHandler`` bound to an OS-assigned free
port, in-process.
"""

from __future__ import annotations

import http.client
import json
import shutil
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import src.mcp.server as server_mod
from src.config._data_path import data_path
from src.hooks import (
    PluginProfile,
    PluginRoute,
    RouteResponse,
    ServiceContext,
    SpecEditorPlugin,
    _scan_plugins_dir,
    clear_test_plugins,
    register_test_plugin,
)
from src.journal.models import get_merged_known_kinds, is_known_kind
from src.journal.projections import PROJECTIONS, get_merged_projections, get_projection
from src.mcp.server import MCPHandler, _MCPHTTPHandler
from src.mcp.system_tools import _get_plugin_system_commands, handle_system_command
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

# ======================================================================
# Isolation: never let a test-injected plugin/service leak into another test
# ======================================================================


@pytest.fixture(autouse=True)
def _clean_plugin_state():
    clear_test_plugins()
    server_mod._ACTIVE_PLUGIN_SERVICES.clear()
    server_mod._PLUGIN_TOOL_CLASSES.clear()
    yield
    clear_test_plugins()
    server_mod._ACTIVE_PLUGIN_SERVICES.clear()
    server_mod._PLUGIN_TOOL_CLASSES.clear()


# ======================================================================
# Fixtures
# ======================================================================


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "source").mkdir(exist_ok=True)
    return tmp_path


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    d = tmp_path / "ui_dist"
    d.mkdir()
    (d / "fake-ui.js").write_text("console.log('fake');")
    (d / "fake-ui.css").write_text("body { color: red; }")
    (d / "fake-ui.js.map").write_text("{}")
    (d / "data.json").write_text('{"a": 1}')
    (d / "icon.svg").write_text("<svg></svg>")
    (d / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (d / "font.woff2").write_bytes(b"wOF2fake")
    (d / "engine.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
    return d


class _FakeService:
    def __init__(self, name: str = "fake-service"):
        self.name = name
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def status(self) -> dict:
        return {"name": self.name, "running": self.started and not self.stopped}


class _FakeProjection:
    def __init__(self, key: str):
        self.key = key

    def initial(self) -> dict:
        return {"count": 0}

    def fold(self, state, event):
        state["count"] += 1
        return state


def _get_exact(ctx):
    return RouteResponse(200, {"ok": True, "path": ctx.path, "query": ctx.query})


def _post_exact(ctx):
    payload = ctx.json()
    return RouteResponse(
        200, {"received": payload, "project_path_set": bool(ctx.project_path)}
    )


def _get_prefix(ctx):
    return RouteResponse(200, {"prefix_path": ctx.path})


def _get_broken(ctx):
    raise RuntimeError("boom")


class _FakePlugin(SpecEditorPlugin):
    """Configurable fake plugin exercising every phase 11.1 extension point."""

    def __init__(
        self,
        *,
        name: str = "faketestplugin",
        service: _FakeService | None = None,
        static_dir: Path | None = None,
        system_command_value: str = "from-fake",
        projection_key: str = "fake_projection",
        shadow_core_projection: bool = False,
        shadow_core_command: bool = False,
        server_tools: dict | None = None,
        tool_classes: dict | None = None,
    ):
        self._name = name
        self._service = service
        self._static_dir = static_dir
        self._system_command_value = system_command_value
        self._server_tools = server_tools or {}
        self._tool_classes = tool_classes or {}
        # "element_versions" is core's one remaining PROJECTIONS key as of
        # phase 11.2 (agent_stats/pipeline_state/run_tree moved to the
        # plugin) — still a valid "a plugin tries to shadow a core key"
        # fixture regardless of which key core happens to keep.
        self._projection_key = (
            "element_versions" if shadow_core_projection else projection_key
        )
        self._projection = _FakeProjection(self._projection_key)
        self._shadow_core_command = shadow_core_command

    def register_http_routes(self) -> list[PluginRoute]:
        return [
            PluginRoute(method="GET", path="/plugins/fake/exact", handler=_get_exact),
            PluginRoute(method="POST", path="/plugins/fake/exact", handler=_post_exact),
            PluginRoute(
                method="GET",
                path="/plugins/fake/prefix/",
                handler=_get_prefix,
                prefix=True,
            ),
            PluginRoute(method="GET", path="/plugins/fake/broken", handler=_get_broken),
        ]

    def register_projections(self) -> dict:
        return {self._projection_key: self._projection}

    def register_event_kinds(self) -> set[str]:
        return {"fake/kind"}

    def register_services(self, ctx: ServiceContext) -> list:
        if self._service is None:
            return []
        return [self._service]

    def register_system_commands(self) -> dict:
        name = "chat" if self._shadow_core_command else "fake_command"
        return {
            name: lambda args: {
                "status": "ok",
                "source": self._system_command_value,
                "args": args,
            }
        }

    def capabilities(self) -> dict:
        return {"name": self._name, "version": "0.1.0", "features": ["testing"]}

    def frontend_manifest(self):
        if self._static_dir is None:
            return None
        return {
            "name": self._name,
            "version": "0.1.0",
            "entry": "fake-ui.js",
            "styles": ["fake-ui.css"],
            "sections": [{"id": "fake", "label": "Fake", "order": 99}],
            "requires_core": ">=0.0.0",
        }

    def frontend_static_dir(self):
        return self._static_dir

    def register_mcp_server_tools(self, storage, project_path: str) -> dict:
        return dict(self._server_tools)

    def mcp_server_tool_classes(self) -> dict:
        return dict(self._tool_classes)


@pytest.fixture
def http_server(project: Path, static_dir: Path, loopback_listener):
    """Real HTTP server with one fake plugin (routes + manifest/static +
    a fake service) registered."""
    service = _FakeService()
    plugin = _FakePlugin(service=service, static_dir=static_dir)
    register_test_plugin(plugin)

    handler = MCPHandler(project_path=project, writable=True)
    _MCPHTTPHandler.mcp_handler = handler
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MCPHTTPHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            port=port, project=project, plugin=plugin, service=service, handler=handler
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


_UI_ORIGIN = "http://127.0.0.1:3123"  # the project's web UI (COM-2251)


@pytest.fixture
def ui_origin(monkeypatch) -> str:
    """The origin CORS headers are echoed to: the UI port of the project."""
    monkeypatch.setattr(_MCPHTTPHandler, "ui_port", 3123)
    return _UI_ORIGIN


def _get(port: int, path: str, origin: str | None = None) -> tuple[int, bytes, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers={"Origin": origin} if origin else {})
    resp = conn.getresponse()
    data = resp.read()
    headers = dict(resp.getheaders())
    conn.close()
    return resp.status, data, headers


def _post(port: int, path: str, body: bytes) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        path,
        body=body,
        headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
    )
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


# ======================================================================
# 1. HTTP routes (register_http_routes / PluginRoute)
# ======================================================================


class TestPluginHttpRoutes:
    def test_get_exact_route(self, http_server, ui_origin):
        status, body, headers = _get(
            http_server.port, "/plugins/fake/exact?q=hi", origin=ui_origin
        )
        assert status == 200
        assert headers.get("Access-Control-Allow-Origin") == ui_origin
        payload = json.loads(body)
        assert payload == {
            "ok": True,
            "path": "/plugins/fake/exact",
            "query": {"q": ["hi"]},
        }

    def test_post_exact_route(self, http_server):
        status, body = _post(
            http_server.port, "/plugins/fake/exact", json.dumps({"x": 1}).encode()
        )
        assert status == 200
        payload = json.loads(body)
        assert payload["received"] == {"x": 1}
        assert payload["project_path_set"] is True

    def test_get_prefix_route(self, http_server):
        status, body, _ = _get(http_server.port, "/plugins/fake/prefix/anything/here")
        assert status == 200
        assert json.loads(body) == {"prefix_path": "/plugins/fake/prefix/anything/here"}

    def test_broken_handler_returns_500_not_a_crash(self, http_server):
        status, body, _ = _get(http_server.port, "/plugins/fake/broken")
        assert status == 500
        payload = json.loads(body)
        assert payload == {"error": "boom"}

        # Server is still alive for a normal request right after.
        status2, _, _ = _get(http_server.port, "/plugins/fake/exact")
        assert status2 == 200

    def test_match_plugin_route_exact_wins_over_prefix(self):
        plugin = _FakePlugin()
        register_test_plugin(plugin)
        route = server_mod._match_plugin_route("GET", "/plugins/fake/exact")
        assert route is not None
        assert route.prefix is False
        assert route.path == "/plugins/fake/exact"

    def test_match_plugin_route_unknown_path_returns_none(self):
        plugin = _FakePlugin()
        register_test_plugin(plugin)
        assert server_mod._match_plugin_route("GET", "/totally/unknown/path") is None
        assert server_mod._match_plugin_route("POST", "/plugins/fake/exact") is not None
        assert server_mod._match_plugin_route("DELETE", "/plugins/fake/exact") is None


# ======================================================================
# 2. Projections + event kinds
# ======================================================================


class TestProjectionsAndEventKinds:
    def test_projections_merge_and_resolve_end_to_end(self, project):
        plugin = _FakePlugin(projection_key="fake_projection")
        register_test_plugin(plugin)

        merged = get_merged_projections()
        assert merged["fake_projection"].key == "fake_projection"
        # "element_versions" is core's one remaining PROJECTIONS key as of
        # phase 11.2 ("run_tree" et al. moved to the plugin) — still
        # present unconditionally, whether or not a plugin happens to
        # be installed in this test run.
        assert "element_versions" in merged  # core keys still all present

        state = get_projection(project, "fake_projection")
        assert state["count"] == 0

    def test_plugin_projection_shadowing_core_key_aborts_startup(self):
        from src.journal.projections import ProjectionKeyCollisionError

        plugin = _FakePlugin(shadow_core_projection=True)  # tries "element_versions"
        register_test_plugin(plugin)

        with pytest.raises(ProjectionKeyCollisionError) as excinfo:
            get_merged_projections()
        assert excinfo.value.key == "element_versions"
        # Core's own registry is untouched by the aborted merge.
        assert PROJECTIONS["element_versions"] is not None

    def test_plugin_vs_plugin_projection_collision_first_registered_wins(self):
        plugin_a = _FakePlugin(projection_key="dup_key")
        plugin_b = _FakePlugin(projection_key="dup_key")
        register_test_plugin(plugin_a)
        register_test_plugin(plugin_b)

        merged = get_merged_projections()
        assert merged["dup_key"] is plugin_a._projection

    def test_event_kinds_merge(self):
        assert is_known_kind("fake/kind") is False

        plugin = _FakePlugin()
        register_test_plugin(plugin)

        assert is_known_kind("fake/kind") is True
        assert "fake/kind" in get_merged_known_kinds()
        assert is_known_kind("run/start") is True  # core kind unaffected
        assert is_known_kind("totally/unknown") is False


# ======================================================================
# 3. Services (register_services / PluginService)
# ======================================================================


class TestPluginServices:
    def test_services_start_stop_and_status_via_capabilities(self, http_server):
        hs = http_server
        storage = hs.handler._state.get("storage")
        assert storage is not None
        assert hs.service.started is False

        server_mod._start_plugin_services(hs.project, storage, "http", True)
        assert hs.service.started is True

        status, body, _ = _get(hs.port, "/capabilities")
        assert status == 200
        entry = _plugin_entry(json.loads(body), "faketestplugin")
        assert entry["services"] == [{"name": "fake-service", "running": True}]

        server_mod._stop_plugin_services()
        assert hs.service.stopped is True

        status, body, _ = _get(hs.port, "/capabilities")
        entry = _plugin_entry(json.loads(body), "faketestplugin")
        assert entry["services"] == []

    def test_services_not_started_in_read_only_mode(self, project):
        service = _FakeService()
        plugin = _FakePlugin(service=service)
        register_test_plugin(plugin)

        server_mod._start_plugin_services(project, object(), "http", False)
        assert service.started is False

    def test_services_not_started_without_storage(self, project):
        service = _FakeService()
        plugin = _FakePlugin(service=service)
        register_test_plugin(plugin)

        server_mod._start_plugin_services(project, None, "http", True)
        assert service.started is False


# ======================================================================
# 4. System commands (register_system_commands)
# ======================================================================


class TestPluginSystemCommands:
    def test_system_command_merge_and_dispatch(self):
        plugin = _FakePlugin(system_command_value="plugin-a")
        register_test_plugin(plugin)

        commands = _get_plugin_system_commands()
        assert "fake_command" in commands

        result = handle_system_command({"command": "fake_command", "x": 1})
        assert result == {
            "status": "ok",
            "source": "plugin-a",
            "args": {"command": "fake_command", "x": 1},
        }

    def test_system_command_plugin_collision_first_registered_wins(self):
        plugin_a = _FakePlugin(system_command_value="plugin-a")
        plugin_b = _FakePlugin(system_command_value="plugin-b")
        register_test_plugin(plugin_a)
        register_test_plugin(plugin_b)

        commands = _get_plugin_system_commands()
        result = commands["fake_command"]({"command": "fake_command"})
        assert result["source"] == "plugin-a"

    def test_system_command_core_collision_is_skipped(self):
        plugin = _FakePlugin(shadow_core_command=True)  # tries to register "chat"
        register_test_plugin(plugin)

        commands = _get_plugin_system_commands()
        assert "chat" not in commands  # core always wins

    def test_unknown_command_still_errors(self):
        result = handle_system_command({"command": "still_unknown_xyz"})
        assert result == {
            "status": "error",
            "message": "Unknown command 'still_unknown_xyz'",
        }


# ======================================================================
# 5. /capabilities (HTTP route + MCP tool)
# ======================================================================


def _plugin_entry(payload: dict, name: str) -> dict:
    return next(p for p in payload["plugins"] if p["name"] == name)


class TestCapabilities:
    def test_payload_with_and_without_plugin(self, project):
        handler = MCPHandler(project_path=project, writable=True)

        baseline = server_mod._build_capabilities_payload(handler)
        assert "version" in baseline["core"]
        assert not any(p["name"] == "faketestplugin" for p in baseline["plugins"])

        plugin = _FakePlugin()
        register_test_plugin(plugin)

        with_plugin = server_mod._build_capabilities_payload(handler)
        entry = _plugin_entry(with_plugin, "faketestplugin")
        assert entry["version"] == "0.1.0"
        assert entry["features"] == ["testing"]
        assert entry["ui"]["manifest_url"] is None  # no static_dir registered here
        assert entry["services"] == []
        assert entry["vscode"] is None

    def test_capabilities_http_route(self, http_server):
        status, body, _ = _get(http_server.port, "/capabilities")
        assert status == 200
        payload = json.loads(body)
        entry = _plugin_entry(payload, "faketestplugin")
        assert entry["ui"]["manifest_url"] == "/plugins/faketestplugin/manifest.json"

    def test_capabilities_mcp_tool(self, project):
        plugin = _FakePlugin()
        register_test_plugin(plugin)

        handler = MCPHandler(project_path=project, writable=True)
        result = handler.handle_request(
            "tools/call", {"name": "capabilities", "arguments": {}}
        )
        assert result.get("isError") is not True
        payload = json.loads(result["content"][0]["text"])
        entry = _plugin_entry(payload, "faketestplugin")
        assert entry["features"] == ["testing"]

    def test_capabilities_tool_listed_in_tools_list(self, project):
        handler = MCPHandler(project_path=project, writable=True)
        result = handler.handle_request("tools/list", {})
        names = {t["name"] for t in result["tools"]}
        assert "capabilities" in names


# ======================================================================
# 6. Frontend manifest + static asset serving
# ======================================================================


class TestFrontendManifestAndStatic:
    def test_manifest_rewrites_entry_and_styles_to_served_urls(self, http_server):
        status, body, _ = _get(
            http_server.port, "/plugins/faketestplugin/manifest.json"
        )
        assert status == 200
        manifest = json.loads(body)
        assert manifest["name"] == "faketestplugin"
        assert manifest["entry"] == "/plugins/faketestplugin/ui/fake-ui.js"
        assert manifest["styles"] == ["/plugins/faketestplugin/ui/fake-ui.css"]
        assert manifest["sections"] == [{"id": "fake", "label": "Fake", "order": 99}]

    def test_manifest_404_for_unknown_plugin_name(self, http_server):
        status, _, _ = _get(http_server.port, "/plugins/doesnotexist/manifest.json")
        assert status == 404

    @pytest.mark.parametrize(
        "filename,expected_content_type",
        [
            ("fake-ui.js", "application/javascript"),
            ("fake-ui.css", "text/css"),
            ("fake-ui.js.map", "application/json"),
            ("data.json", "application/json"),
            ("icon.svg", "image/svg+xml"),
            ("icon.png", "image/png"),
            ("font.woff2", "font/woff2"),
        ],
    )
    def test_static_asset_content_types(
        self, http_server, filename, expected_content_type
    ):
        status, body, headers = _get(
            http_server.port, f"/plugins/faketestplugin/ui/{filename}"
        )
        assert status == 200
        assert headers.get("Content-Type") == expected_content_type
        assert headers.get("Cache-Control") == "no-cache"
        assert len(body) > 0

    @verifies("COM-1509", note="wasm type, cross-origin headers.")
    def test_plugin_asset_wasm_content_type_and_cors(self, http_server, ui_origin):
        """"""
        status, body, headers = _get(
            http_server.port,
            "/plugins/faketestplugin/ui/engine.wasm",
            origin=ui_origin,
        )
        assert status == 200
        assert headers.get("Content-Type") == "application/wasm"
        assert headers.get("Access-Control-Allow-Origin") == ui_origin
        assert headers.get("Cross-Origin-Resource-Policy") == "cross-origin"
        assert body.startswith(b"\x00asm")

    def test_plugin_asset_wasm_worker_script_is_javascript(
        self, http_server, ui_origin
    ):
        status, _, headers = _get(
            http_server.port,
            "/plugins/faketestplugin/ui/fake-ui.js",
            origin=ui_origin,
        )
        assert status == 200
        assert headers.get("Content-Type") == "application/javascript"
        assert headers.get("Access-Control-Allow-Origin") == ui_origin

    @verifies("COM-1509", note="the bundle comes from the pinned build.")
    def test_plugin_bundle_from_pinned_build(self, http_server, tmp_path, monkeypatch):
        """"""
        import src.mcp.server as server_mod

        tree = tmp_path / "tree" / "plugins" / "cyc" / "dist"
        build = tmp_path / "build"
        pinned = build / "plugins" / "cyc" / "dist"
        tree.mkdir(parents=True)
        pinned.mkdir(parents=True)
        (tree / "app.js").write_bytes(b"working-tree")
        (pinned / "app.js").write_bytes(b"pinned-build")
        (tree / "only-tree.js").write_bytes(b"x")
        monkeypatch.setattr(server_mod, "_plugin_build_root", lambda: build)
        http_server.plugin._static_dir = tree

        status, body, _ = _get(http_server.port, "/plugins/faketestplugin/ui/app.js")
        assert status == 200
        assert body == b"pinned-build"
        status, _, _ = _get(http_server.port, "/plugins/faketestplugin/ui/only-tree.js")
        assert status == 404

    @verifies(
        "COM-1509",
        note="missing pinned bundle suppresses manifest and capabilities url.",
    )
    def test_plugin_manifest_omitted_when_pinned_bundle_missing(
        self, http_server, tmp_path, monkeypatch
    ):
        """"""
        import src.mcp.server as server_mod

        tree = tmp_path / "tree" / "plugins" / "cyc" / "dist"
        build = tmp_path / "build"
        tree.mkdir(parents=True)
        build.mkdir(parents=True)
        (tree / "app.js").write_bytes(b"working-tree")
        monkeypatch.setattr(server_mod, "_plugin_build_root", lambda: build)
        http_server.plugin._static_dir = tree

        status, body, _ = _get(http_server.port, "/capabilities")
        assert status == 200
        entry = _plugin_entry(json.loads(body), "faketestplugin")
        assert entry["ui"]["manifest_url"] is None

        status, _, _ = _get(http_server.port, "/plugins/faketestplugin/manifest.json")
        assert status == 404

    def test_static_asset_path_traversal_rejected(self, http_server):
        status, _, _ = _get(
            http_server.port, "/plugins/faketestplugin/ui/../../../secret.txt"
        )
        assert status == 404

    def test_static_asset_double_slash_absolute_bypass_rejected(self, http_server):
        # A leading-slash rel_path (from a "//" in the URL) must never be
        # allowed to override the static dir join.
        status, _, _ = _get(http_server.port, "/plugins/faketestplugin/ui//etc/passwd")
        assert status == 404

    def test_static_asset_404_for_missing_file(self, http_server):
        status, _, _ = _get(http_server.port, "/plugins/faketestplugin/ui/missing.js")
        assert status == 404

    def test_static_asset_404_for_unknown_plugin_name(self, http_server):
        status, _, _ = _get(http_server.port, "/plugins/doesnotexist/ui/foo.js")
        assert status == 404

    def test_manifest_and_static_none_when_plugin_has_no_static_dir(self, project):
        plugin = _FakePlugin(static_dir=None)
        register_test_plugin(plugin)
        assert plugin.frontend_manifest() is None
        assert plugin.frontend_static_dir() is None


# ======================================================================
# 6. mcp_server_tool_classes — plugin latency classification for _log_perf
# ======================================================================


def _capture_perf_warnings():
    """A ``logging.StreamHandler`` attached to ``src.mcp.server``'s logger,
    at WARNING level — mirrors ``tests/test_scalability.py``'s own
    ``_log_perf`` test pattern (structlog's destination is the stdlib
    logger of that name, not stdout/caplog)."""
    import io
    import logging

    logger = logging.getLogger("src.mcp.server")
    orig_level = logger.level
    logger.setLevel(logging.WARNING)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.WARNING)
    logger.addHandler(handler)
    return logger, handler, stream, orig_level


class TestMcpServerToolClasses:
    """A plugin's ``mcp_server_tool_classes()`` is merged into
    ``src.mcp.server._PLUGIN_TOOL_CLASSES`` whenever its
    ``register_mcp_server_tools()``-provided tools are wired into a
    project's handlers, and ``_log_perf`` consults it for a tool name
    neither of the core's own ``_READ_TOOLS``/``_WRITE_TOOLS`` sets
    cover."""

    def test_plugin_tool_class_is_merged_and_honoured_by_log_perf(self, project):
        plugin = _FakePlugin(
            server_tools={"fake_plugin_read_tool": lambda **kw: {"ok": True}},
            tool_classes={"fake_plugin_read_tool": "read"},
        )
        register_test_plugin(plugin)

        # Loading a project merges every installed plugin's
        # mcp_server_tool_classes() into the module-level lookup.
        MCPHandler(project_path=project, writable=True)
        assert server_mod._PLUGIN_TOOL_CLASSES.get("fake_plugin_read_tool") == "read"

        logger, handler, stream, orig_level = _capture_perf_warnings()
        try:
            server_mod._log_perf(
                "fake_plugin_read_tool", server_mod._READ_THRESHOLD_MS + 50
            )
            assert "perf_slow_read" in stream.getvalue()
        finally:
            logger.removeHandler(handler)
            logger.setLevel(orig_level)

    def test_plugin_tool_without_explicit_class_defaults_to_write(self, project):
        plugin = _FakePlugin(
            server_tools={"fake_unclassified_tool": lambda **kw: {"ok": True}},
            tool_classes={},
        )
        register_test_plugin(plugin)

        MCPHandler(project_path=project, writable=True)
        assert server_mod._PLUGIN_TOOL_CLASSES.get("fake_unclassified_tool") == "write"

        logger, handler, stream, orig_level = _capture_perf_warnings()
        try:
            server_mod._log_perf(
                "fake_unclassified_tool", server_mod._WRITE_THRESHOLD_MS + 50
            )
            assert "perf_slow_write" in stream.getvalue()
        finally:
            logger.removeHandler(handler)
            logger.setLevel(orig_level)

    def test_plugin_write_tool_withheld_on_read_only_project(self, project):
        """A plugin's own write tool (classified "write") must be absent
        from a read-only project's handler set, exactly as core's own
        write tools are — even though it is no longer named in the
        core's ``_WRITE_TOOLS`` frozenset."""
        plugin = _FakePlugin(
            server_tools={"fake_plugin_write_tool": lambda **kw: {"ok": True}},
            tool_classes={"fake_plugin_write_tool": "write"},
        )
        register_test_plugin(plugin)

        handler = MCPHandler(project_path=project, writable=False)
        state = handler._get_state(str(project))
        assert "fake_plugin_write_tool" not in state["handlers"]


# ======================================================================
# 7. Guard: _READ_TOOLS/_WRITE_TOOLS must only ever name core-registered
#    tools — a plugin-owned tool belongs in mcp_server_tool_classes()
#    instead, never back in these frozensets.
# ======================================================================


class TestCoreToolSetsAreCoreOnly:
    def test_every_core_set_name_is_registered_under_oss_profile(
        self, project, monkeypatch
    ):
        monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
        handler = MCPHandler(project_path=project, writable=True)
        names = {t["name"] for t in handler.handle_request("tools/list")["tools"]}

        core_sets = server_mod._READ_TOOLS | server_mod._WRITE_TOOLS
        missing = core_sets - names
        assert not missing, (
            f"_READ_TOOLS/_WRITE_TOOLS name tools the OSS build (core "
            f"only) never registers — plugin-owned name(s) crept back "
            f"in: {missing}"
        )


# ======================================================================
# 8. Directory plugin discovery generalizes beyond one hardcoded package
# ======================================================================


class TestScanPluginsDirGeneralizesPackageName:
    """``_scan_plugins_dir`` finds a directory plugin's package by
    globbing ``src/*/plugin.py`` instead of hardcoding one specific
    package name — any single package under a plugin directory's own
    ``src/`` is discovered, whatever it is called."""

    def test_discovers_plugin_under_an_arbitrary_package_name(self, tmp_path):
        plugins_root = tmp_path / "plugins"
        plugin_dir = plugins_root / "reviews"
        pkg_dir = plugin_dir / "src" / "spec_editor_reviews"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "__init__.py").write_text("")
        (pkg_dir / "plugin.py").write_text(
            "from src.hooks import SpecEditorPlugin\n\n\n"
            "class ReviewsPlugin(SpecEditorPlugin):\n"
            "    pass\n"
        )

        found: list = []
        profile = PluginProfile()  # default_enabled=True — allows everything
        plugin_src = plugin_dir / "src"
        try:
            _scan_plugins_dir(plugins_root, found, profile, set())

            assert len(found) == 1
            origin, instance = found[0]
            assert origin.plugin_id == "reviews"
            assert origin.source == "directory"
            assert isinstance(instance, SpecEditorPlugin)
            assert type(instance).__module__ == "spec_editor_reviews.plugin"
            assert type(instance).__name__ == "ReviewsPlugin"
        finally:
            import sys

            sys.modules.pop("spec_editor_reviews.plugin", None)
            sys.modules.pop("spec_editor_reviews", None)
            try:
                sys.path.remove(str(plugin_src))
            except ValueError:
                pass
