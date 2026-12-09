"""Role-tool integration uses real HTTP/stdio boundaries and a scripted model."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.providers.base import (
    LLMProvider,
    LLMResponse,
    LLMUsage,
    Message,
    MessageRole,
    ToolCall,
)
from src.providers.mcp_access import McpAccess
from src.providers.role_tools import McpRoleSession, RoleToolProvider, RoleToolsError


class Model(LLMProvider):
    model = "test-model"
    provider_key = "test-provider"
    account_id = "selected-account"

    def __init__(self, requested="read_element"):
        self.requests = []
        self.requested = requested

    def supports_tools(self):
        return True

    async def complete(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.requests.append((list(messages), tools))
        usage = LLMUsage(prompt_tokens=10, completion_tokens=2, total_tokens=12)
        if len(self.requests) == 1:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name=self.requested,
                        arguments={"element_id": "REQ-1"},
                    )
                ],
                response_items=[{"type": "reasoning", "encrypted_content": "retained"}],
                usage=usage,
            )
        return LLMResponse(content="checked", usage=usage)


@pytest.fixture
def mcp(tmp_path, monkeypatch, loopback_listener):
    (tmp_path / "project.yaml").write_text("key: role-test\nid: fixture\n")
    calls = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers["X-Project-Key"] == "role-test"
            assert self.headers["X-Agent-Role"] == "analyst"
            method = request["method"]
            if method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": name,
                            "description": name,
                            "inputSchema": {"type": "object"},
                        }
                        for name in (
                            "read_element",
                            "write_element",
                            "check_analysis_doc",
                        )
                    ]
                }
            elif method == "tools/call":
                calls.append(request["params"])
                evidence_file = tmp_path / "mcp-evidence.txt"
                evidence = (
                    evidence_file.read_text()
                    if evidence_file.exists()
                    else "requirement evidence"
                )
                result = {"content": [{"type": "text", "text": evidence}]}
            else:
                result = {}
            body = json.dumps(
                {"jsonrpc": "2.0", "id": request["id"], "result": result}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    access = McpAccess(
        transport="http",
        config={
            "mcpServers": {
                "spec-editor": {"url": f"http://127.0.0.1:{server.server_port}/mcp"}
            }
        },
        allowed_tools=("read_element", "check_analysis_doc"),
        extra_allowed_tools=("Read",),
    )
    monkeypatch.setattr(
        "src.providers.role_tools.grant_headless_role_access", lambda *a, **kw: access
    )
    monkeypatch.setattr(
        "src.providers.role_tools.emit_mcp_access_resolved", lambda *a, **kw: None
    )
    try:
        yield tmp_path, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.asyncio
async def test_role_without_explicit_tools_reads_mcp_and_replays_reasoning(mcp):
    project, calls = mcp
    model = Model()
    role = RoleToolProvider(model, project, "analyst")
    result = await role.complete([Message(role=MessageRole.USER, content="Check it")])
    assert result.content == "checked" and result.usage.total_tokens == 24
    assert calls == [{"name": "read_element", "arguments": {"element_id": "REQ-1"}}]
    assert {t.name for t in model.requests[0][1]} == {
        "read_element",
        "check_analysis_doc",
        "Read",
    }
    assert model.requests[1][0][-2].response_items[0]["encrypted_content"] == "retained"
    assert model.requests[1][0][-1].tool_call_id == "call-1"
    assert result.tool_trace[0]["element_id"] == "REQ-1"
    assert (
        role.provider_key == "test-provider" and role.account_id == "selected-account"
    )


@pytest.mark.asyncio
async def test_large_mcp_evidence_is_bounded_without_breaking_tool_pairs(mcp):
    project, calls = mcp
    (project / "mcp-evidence.txt").write_text(
        'evidence "quoted" \\ Unicode Ω\n' * 20000
    )

    class RepeatedModel(Model):
        async def complete(
            self, messages, tools=None, temperature=0.7, max_tokens=4096
        ):
            self.requests.append((list(messages), tools))
            assert (
                sum(
                    len(m.content or "") for m in messages if m.role == MessageRole.TOOL
                )
                <= 6000
            )
            if len(self.requests) == 5:
                return LLMResponse(content="checked after narrowing evidence")
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id=f"call-{len(self.requests)}",
                        name="read_element",
                        arguments={"element_id": "REQ-1"},
                    )
                ],
                response_items=[{"type": "reasoning", "encrypted_content": "retained"}],
            )

    model = RepeatedModel()
    response = await RoleToolProvider(
        model,
        project,
        "analyst",
        max_tool_result_chars=4096,
        max_tool_history_chars=6000,
    ).complete([Message(role=MessageRole.USER, content="Check the requirement")])
    assert response.content == "checked after narrowing evidence" and len(calls) == 4
    history = model.requests[-1][0]
    assistants = [m for m in history if m.role == MessageRole.ASSISTANT]
    results = [m for m in history if m.role == MessageRole.TOOL]
    assert [m.tool_calls[0].id for m in assistants] == [m.tool_call_id for m in results]
    assert all(
        m.response_items[0]["encrypted_content"] == "retained" for m in assistants
    )
    assert all(len(m.content) <= 4096 for m in results)
    assert json.loads(results[0].content)["compacted"] is True
    assert json.loads(results[-1].content)["truncated"] is True


@pytest.mark.asyncio
async def test_role_cannot_invoke_unadvertised_model_writes(mcp):
    project, calls = mcp
    model = Model("write_element")
    result = await RoleToolProvider(model, project, "analyst").complete([])
    assert calls == [] and result.tool_trace[0]["result"] == "error"
    assert "not permitted" in model.requests[1][0][-1].content


@pytest.mark.asyncio
async def test_caller_supplied_tools_remain_owned_by_caller(mcp):
    project, calls = mcp
    model = Model()
    result = await RoleToolProvider(model, project, "analyst").complete([], tools=[])
    assert result.tool_calls and len(model.requests) == 1 and calls == []


def test_repository_reads_refuse_symlink_escape(mcp, tmp_path_factory):
    project, _ = mcp
    outside = tmp_path_factory.mktemp("outside") / "secret"
    outside.write_text("secret")
    (project / "link").symlink_to(outside)
    result = RoleToolProvider(Model(), project, "analyst")._read_file(
        {"file_path": "link"}
    )
    assert "outside" in result["error"]


@pytest.mark.asyncio
async def test_stdio_connection_initializes_and_reaps_child(tmp_path):
    script = tmp_path / "mcp.py"
    script.write_text(
        "import sys,json\nfor line in sys.stdin:\n r=json.loads(line)\n print(json.dumps({'id':r['id'],'result':{'tools':[]}}),flush=True)\n"
    )
    access = McpAccess(
        transport="stdio",
        config={
            "mcpServers": {
                "spec-editor": {"command": sys.executable, "args": [str(script)]}
            }
        },
    )
    session = McpRoleSession(tmp_path, "analyst", access)
    async with session:
        assert await session.rpc("tools/list", {}) == {"tools": []}
    assert session.proc.returncode is not None


@pytest.mark.asyncio
async def test_round_budget_does_not_run_forever(mcp):
    project, _ = mcp
    with pytest.raises(RoleToolsError, match="round limit"):
        await RoleToolProvider(Model(), project, "analyst", max_rounds=1).complete([])
