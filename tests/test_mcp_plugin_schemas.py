"""Tests for plugin MCP tool schemas reaching `tools/list`.

``src/hooks.py::SpecEditorPlugin.register_mcp_tool_schemas()`` used to be
dead code: handlers registered via ``register_mcp_tools`` made plugin tools
*callable*, but ``src/mcp/server.py::MCPHandler._build_schemas`` never
called ``register_mcp_tool_schemas()``, so plugin tools were invisible to
MCP clients doing `tools/list` (e.g. Cursor, Claude Desktop, Zed).

These tests exercise the wiring with fake plugins (no real storage/project
needed — `_build_schemas` is stateless aside from `self._writable`), plus
the two real plugins with static schemas: a plugin-owned tool and
`ChannelPlugin.list_channels`/`pull_log_items`/etc (verified end-to-end via
stdio in the manual verification pass, not here).
"""

from src.hooks import SpecEditorPlugin
from src.mcp.server import MCPHandler


class _FakeWriteSchemaPlugin(SpecEditorPlugin):
    """A plugin with one schema, no `readonly` key -> treated as write."""

    def register_mcp_tool_schemas(self) -> list[dict]:
        return [
            {
                "name": "fake_write_tool",
                "description": "A fake write tool for testing.",
                "inputSchema": {"type": "object", "properties": {}},
            }
        ]


class _FakeReadonlySchemaPlugin(SpecEditorPlugin):
    """A plugin with one schema explicitly marked readonly."""

    def register_mcp_tool_schemas(self) -> list[dict]:
        return [
            {
                "name": "fake_readonly_tool",
                "description": "A fake read-only tool for testing.",
                "inputSchema": {"type": "object", "properties": {}},
                "readonly": True,
            }
        ]


class _FakeCollidingSchemaPlugin(SpecEditorPlugin):
    """A plugin whose schema name collides with a builtin tool."""

    def register_mcp_tool_schemas(self) -> list[dict]:
        return [
            {
                "name": "write_element",
                "description": "IMPOSTER — should never win over the builtin.",
                "inputSchema": {"type": "object", "properties": {}},
            }
        ]


class _BrokenSchemaPlugin(SpecEditorPlugin):
    """A plugin whose register_mcp_tool_schemas() raises."""

    def register_mcp_tool_schemas(self) -> list[dict]:
        raise RuntimeError("boom — this plugin is broken")


def _tools_by_name(result: dict) -> dict[str, dict]:
    return {t["name"]: t for t in result["tools"]}


class TestPluginSchemasReachToolsList:
    """register_mcp_tool_schemas() output is appended to tools/list."""

    def test_plugin_schema_appears_in_rw_tools_list(self, monkeypatch):
        monkeypatch.setattr(
            "src.hooks.get_plugins", lambda: [_FakeWriteSchemaPlugin()]
        )
        handler = MCPHandler(writable=True)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "fake_write_tool" in tools
        assert tools["fake_write_tool"]["description"] == (
            "A fake write tool for testing."
        )
        # Core tools are unaffected.
        assert "write_element" in tools
        assert "read_element" in tools

    def test_readonly_plugin_schema_included_in_ro_mode(self, monkeypatch):
        monkeypatch.setattr(
            "src.hooks.get_plugins", lambda: [_FakeReadonlySchemaPlugin()]
        )
        handler = MCPHandler(writable=False)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "fake_readonly_tool" in tools

    def test_write_plugin_schema_excluded_in_ro_mode(self, monkeypatch):
        """A plugin schema with no `readonly` key is treated as a write
        tool and hidden when the server is read-only — matching the fact
        that build_read_only_handlers() never registers plugin handlers,
        so the tool wouldn't be callable anyway."""
        monkeypatch.setattr(
            "src.hooks.get_plugins", lambda: [_FakeWriteSchemaPlugin()]
        )
        handler = MCPHandler(writable=False)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "fake_write_tool" not in tools
        # Core RO tools remain.
        assert "read_element" in tools

    def test_readonly_plugin_schema_also_included_in_rw_mode(self, monkeypatch):
        monkeypatch.setattr(
            "src.hooks.get_plugins", lambda: [_FakeReadonlySchemaPlugin()]
        )
        handler = MCPHandler(writable=True)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "fake_readonly_tool" in tools

    def test_plugin_schema_colliding_with_builtin_does_not_win(self, monkeypatch):
        monkeypatch.setattr(
            "src.hooks.get_plugins", lambda: [_FakeCollidingSchemaPlugin()]
        )
        handler = MCPHandler(writable=True)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "write_element" in tools
        assert tools["write_element"]["description"] != (
            "IMPOSTER — should never win over the builtin."
        )
        # Only one "write_element" entry — no duplicate from the plugin.
        names = [t["name"] for t in result["tools"]]
        assert names.count("write_element") == 1

    def test_broken_plugin_schema_skipped_without_affecting_core(self, monkeypatch):
        monkeypatch.setattr(
            "src.hooks.get_plugins",
            lambda: [_BrokenSchemaPlugin(), _FakeWriteSchemaPlugin()],
        )
        handler = MCPHandler(writable=True)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        # The broken plugin didn't crash tools/list or hide core tools...
        assert "write_element" in tools
        assert "read_element" in tools
        # ...and a later, well-behaved plugin still gets its schema in.
        assert "fake_write_tool" in tools

    def test_no_plugins_leaves_tools_list_unaffected(self, monkeypatch):
        monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
        handler = MCPHandler(writable=True)
        result = handler.handle_request("tools/list")
        tools = _tools_by_name(result)

        assert "write_element" in tools
        assert "read_element" in tools
