""""""

import json
import re
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-2027", note="removed duplicate MCP tools have no callers.")


ROOT = Path(__file__).resolve().parent.parent
REMOVED_TOOLS = (
    "generate_local_diagram",
    "ask_question",
    "sync_external_channels",
    "gates_pending",
)
CALLER_DIRS = (
    "packages/frontend/src",
    "plugins/atlas/src",
    "packages/vscode-extension/src",
    "packages/e2e/tests",
)


def test_no_removed_tool_name_in_caller_dirs():
    pattern = re.compile(r"\b(" + "|".join(REMOVED_TOOLS) + r")\b")
    hits = []
    for d in CALLER_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if (
                f.suffix not in {".ts", ".tsx", ".js", ".json"}
                or "node_modules" in f.parts
            ):
                continue
            for n, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{f.relative_to(ROOT)}:{n}")
    assert not hits, hits


def test_kept_diagram_call_renders_project_data(tmp_path):
    """The diagram call made by the VS Code smoke works on the real registry."""
    from src.mcp.server import MCPHandler
    from src.storage.models import Element
    from tests.test_mcp_server import _make_storage

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Smoke module",
            content="Module shown by the kept diagram tool.",
        )
    )
    handler = MCPHandler(project_path=tmp_path, writable=True)
    registry = handler.handle_request("tools/list")
    names = {tool["name"] for tool in registry["tools"]}
    assert {
        "write_element",
        "write_elements",
        "generate_diagram",
        "request_clarification",
    } <= names

    result = handler.handle_request(
        "tools/call",
        {
            "name": "generate_diagram",
            "arguments": {
                "aspect": "modules",
                "diagram_type": "flowchart",
                "engine": "template",
            },
        },
    )
    assert not result.get("isError"), result
    diagram = json.loads(result["content"][0]["text"])
    assert not diagram.get("error"), diagram
    assert diagram["element_count"] == 1
    assert "Smoke module" in diagram["diagram"]
