"""Unit tests for the start-time methodology selection wizard MCP tool (WID-169)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from src.config.methodology import MethodologyManager
from src.mcp.methodology_wizard import (
    propose_start_methodology,
    propose_start_methodology_schema,
    propose_start_methodology_tool,
)
from src.mcp.server_constants import _READ_ONLY_TOOLS, _READ_TOOLS
from src.mcp.server_handler import MCPHandler
from src.mcp.server_schemas import build_mcp_handler_schemas
from src.tracing import verifies


@verifies("WID-169")
def test_propose_start_methodology_from_description():
    """Describing a product returns a proposed methodology with per-topic reasons."""
    result = propose_start_methodology(
        product_description="Clinical hospital patient records and medical device safety"
    )
    assert result["status"] == "ok"
    assert result["source"] == "catalog"
    assert result["input_mode"] == "description"
    assert result["requires_confirmation"] is True

    proposed = result["proposed_methodology"]
    assert proposed["name"]
    assert proposed["topics"]
    for topic in proposed["topics"]:
        assert topic["name"]
        assert topic["title"]
        assert topic["reason"]


@verifies("WID-169")
def test_propose_start_methodology_from_repository(tmp_path: Path):
    """Pointing at a repository scans metadata files and returns topic reasons without writing."""
    repo_dir = tmp_path / "sample-repo"
    repo_dir.mkdir()
    (repo_dir / "README.md").write_text(
        "# Payment Ledger\nFintech banking settlement and regulatory compliance.\n",
        encoding="utf-8",
    )
    (repo_dir / "payments").mkdir()

    before_files = sorted(p.name for p in repo_dir.iterdir())
    result = propose_start_methodology(repository_path=str(repo_dir))
    after_files = sorted(p.name for p in repo_dir.iterdir())

    assert before_files == after_files
    assert result["status"] == "ok"
    assert result["input_mode"] == "repository"
    assert result["requires_confirmation"] is True
    assert any("README.md" in sig for sig in result["repository_signals"])
    assert any("payments" in sig for sig in result["repository_signals"])
    assert result["proposed_methodology"]["topics"]


@verifies("WID-169")
def test_propose_start_methodology_missing_repository_returns_error(tmp_path: Path):
    """A nonexistent repository path returns a clean error response."""
    missing = tmp_path / "does-not-exist"
    result = propose_start_methodology(repository_path=str(missing))
    assert result["status"] == "error"
    assert "does not exist" in result["error"]
    assert result["requires_confirmation"] is True


@verifies("WID-169")
def test_propose_start_methodology_mcp_readonly_registration():
    """propose_start_methodology is registered as a read-only MCP tool with schema."""
    assert "propose_start_methodology" in _READ_TOOLS
    assert "propose_start_methodology" in _READ_ONLY_TOOLS

    schema = propose_start_methodology_schema()
    assert schema["name"] == "propose_start_methodology"
    assert "product_description" in schema["inputSchema"]["properties"]
    assert "repository_path" in schema["inputSchema"]["properties"]

    all_schemas = build_mcp_handler_schemas(None, "")
    assert any(t["name"] == "propose_start_methodology" for t in all_schemas)

    direct = propose_start_methodology_tool(
        project_path=".",
        product_description="Internal enterprise workflow management system",
    )
    assert direct["status"] == "ok"
    assert direct["proposed_methodology"]["topics"]


@verifies("WID-169")
def test_propose_start_methodology_mcp_handler_dispatch(tmp_path: Path):
    """MCPHandler exposes propose_start_methodology in tools/list and serves read-only tools/call."""
    project = tmp_path / "proj"
    project.mkdir()
    default_method = MethodologyManager().find("waterfall")
    assert default_method is not None
    shutil.copy(default_method, project / "methodology.yaml")

    handler = MCPHandler(project_path=project, writable=False)
    listed = handler.handle_request("tools/list")["tools"]
    schema = next((t for t in listed if t["name"] == "propose_start_methodology"), None)
    assert schema is not None
    assert schema["annotations"]["readOnlyHint"] is True
    assert schema["annotations"]["idempotentHint"] is True

    call_resp = handler.handle_request(
        "tools/call",
        {
            "name": "propose_start_methodology",
            "arguments": {
                "project_path": str(project),
                "product_description": "Clinical hospital patient records and medical device safety",
            },
        },
    )
    assert not call_resp.get("isError"), call_resp
    payload = json.loads(call_resp["content"][0]["text"])
    assert payload["status"] == "ok"
    assert payload["requires_confirmation"] is True
    assert payload["proposed_methodology"]["topics"]
    for topic in payload["proposed_methodology"]["topics"]:
        assert topic["reason"]
