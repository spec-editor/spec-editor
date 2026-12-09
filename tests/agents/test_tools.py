"""ToolRegistry tests — tool registry."""

import asyncio
from pathlib import Path

import pytest

from src.agents.tools import (
    _get_provider_for_project,
    allocate_id_tool,
    get_tool_definitions,
)
from src.tracing import verifies


class TestToolRegistry:
    """ToolRegistry: registry with filtering by writable and skills."""

    def test_all_tools_have_unique_names(self):
        """All tools have unique names."""
        tools = get_tool_definitions(writable=True)
        names = [t.name for t in tools]
        assert len(names) == len(set(names)), f"Duplicates: {names}"

    def test_readonly_tools_subset_of_all(self):
        """RO tools are a subset of all tools."""
        all_tools = {t.name for t in get_tool_definitions(writable=True)}
        ro_tools = {t.name for t in get_tool_definitions(writable=False)}
        assert ro_tools.issubset(all_tools)

    def test_write_tools_not_in_readonly(self):
        """Write tools are NOT available in read-only mode."""
        ro_names = {t.name for t in get_tool_definitions(writable=False)}
        write_names = {
            "write_element",
            "delete_element",
            "add_relationship",
            "remove_relationship",
            "report_complete",
            "escalate",
            "request_clarification",
        }
        for name in write_names:
            assert name not in ro_names, f"{name} should not be read-only"

    @verifies("COM-446")
    def test_allocate_id_tool_present_and_write_only(self):
        """allocate_id is a write tool: hidden RO, present writable."""
        ro_names = {t.name for t in get_tool_definitions(writable=False)}
        rw_names = {t.name for t in get_tool_definitions(writable=True)}
        assert "allocate_id" not in ro_names
        assert "allocate_id" in rw_names

    def test_required_readonly_tools_present(self):
        """Critical RO tools are in place."""
        names = {t.name for t in get_tool_definitions(writable=False)}
        required = {
            "read_element",
            "list_aspect",
            "run_validate",
            "run_metrics",
            "get_methodology",
        }
        assert required.issubset(names), f"Missing: {required - names}"

    # test_code_verification_tools_present/_not_in_write and the
    # verify_implements/verify_traceability/annotate_code schema-shape
    # checks are covered by the plugin's own test suite — those three
    # tools' ToolDefs moved out of get_tool_definitions() into the
    # plugin's own CODE_TOOL_SCHEMAS (see docs/PLUGINS.md "Tool schemas
    # moved, not just handlers").

    def test_every_tool_has_valid_json_schema(self):
        """Every tool has a valid JSON schema for parameters."""

        for tool in get_tool_definitions(writable=True):
            params = tool.parameters
            assert "type" in params, f"{tool.name}: missing type"
            assert params["type"] == "object", f"{tool.name}: type != object"
            if "required" in params:
                for req in params["required"]:
                    assert req in params.get("properties", {}), (
                        f"{tool.name}: required '{req}' not in properties"
                    )


@verifies("COM-446")
class TestAllocateIdTool:
    """allocate_id_tool: MCP-facing wrapper around storage.allocate_id."""

    def test_returns_ok_with_reserved_id(self, tmp_path: Path):
        from src.storage.filesystem import FilesystemStorage

        store = FilesystemStorage(tmp_path)
        result = asyncio.run(allocate_id_tool(store, "SRC"))
        assert result == {"status": "ok", "id": "SRC-001"}
        assert store.exists("SRC-001") is False

    def test_successive_calls_never_repeat(self, tmp_path: Path):
        from src.storage.filesystem import FilesystemStorage

        store = FilesystemStorage(tmp_path)
        first = asyncio.run(allocate_id_tool(store, "SRC"))
        second = asyncio.run(allocate_id_tool(store, "SRC"))
        assert first["id"] != second["id"]


class TestGetProviderForProject:
    """_get_provider_for_project: local.yaml `agents:` vs top-level `llm:`."""

    def test_top_level_llm_block_is_honored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        (tmp_path / "local.yaml").write_text(
            "llm:\n  provider: deepseek\n  model: deepseek/deepseek-v4-pro\n",
            encoding="utf-8",
        )
        captured: dict = {}

        def _fake_create_provider(config, settings=None, *, project_path=None):
            captured["project_path"] = project_path
            captured["provider"] = config.provider
            captured["model"] = config.model
            return object()

        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        _get_provider_for_project(str(tmp_path))

        assert captured["provider"] == "deepseek"
        assert captured["model"] == "deepseek/deepseek-v4-pro"
        # The project is passed on: a claude-code role provider cannot
        # resolve MCP access without it (COM-162).
        assert captured["project_path"] == str(tmp_path)

    def test_explicit_agents_block_wins_over_llm_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        (tmp_path / "local.yaml").write_text(
            "llm:\n"
            "  provider: deepseek\n"
            "  model: deepseek/deepseek-v4-pro\n"
            "agents:\n"
            "  agent_1:\n"
            "    provider: anthropic\n"
            "    model: claude-sonnet-4\n",
            encoding="utf-8",
        )
        captured: dict = {}

        def _fake_create_provider(config, settings=None, *, project_path=None):
            captured["project_path"] = project_path
            captured["provider"] = config.provider
            captured["model"] = config.model
            return object()

        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        _get_provider_for_project(str(tmp_path))

        assert captured["provider"] == "anthropic"
        assert captured["model"] == "claude-sonnet-4"

    def test_llm_block_temperature_and_max_tokens_passed_through(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        (tmp_path / "local.yaml").write_text(
            "llm:\n"
            "  provider: deepseek\n"
            "  model: deepseek/deepseek-v4-pro\n"
            "  temperature: 0.4\n"
            "  max_tokens: 2048\n",
            encoding="utf-8",
        )
        captured: dict = {}

        def _fake_create_provider(config, settings=None, *, project_path=None):
            captured["project_path"] = project_path
            captured["temperature"] = config.temperature
            captured["max_tokens"] = config.max_tokens
            return object()

        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        _get_provider_for_project(str(tmp_path))

        assert captured["temperature"] == 0.4
        assert captured["max_tokens"] == 2048

    def test_no_local_yaml_falls_back_to_env_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        for var in (
            "SPEC_EDITOR__AGENT_1__PROVIDER",
            "SPEC_EDITOR__AGENT_1__MODEL",
        ):
            monkeypatch.delenv(var, raising=False)
        captured: dict = {}

        def _fake_create_provider(config, settings=None, *, project_path=None):
            captured["project_path"] = project_path
            captured["provider"] = config.provider
            captured["model"] = config.model
            return object()

        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        _get_provider_for_project(str(tmp_path))

        assert captured["provider"] == "openai"
        assert captured["model"] == "gpt-4o"
