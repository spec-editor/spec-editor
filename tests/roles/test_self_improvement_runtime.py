"""Exercise the shared role layer against real prompts and journal events."""

import json
from io import BytesIO

import pytest

from src.journal.reader import JournalReader
from src.llm.gateway import LlmGateway
from src.memory.role_memory import MemorySource, MemoryStatus, RoleMemoryStore
from src.providers.base import LLMResponse, Message, MessageRole
from src.tracing import implements_module, verifies

implements_module("COM-2206", "COM-2207")


class RecordingProvider:
    """Offline model double shared with the execution-loop integration tests."""

    model = "fake/echo"

    def __init__(self, *, fail=False):
        self.fail = fail
        self.messages = []

    def supports_tools(self):
        return False

    async def complete(self, messages, **kwargs):
        self.messages.append(list(messages))
        if self.fail:
            raise RuntimeError("model failed")
        return LLMResponse(content="done", cost_usd=0.0)


def _assert_run_events(project, role, *, fail=False, memory_hits=0, memory_writes=0):
    events = list(JournalReader(project).iter_events())
    (config,) = [event for event in events if event.kind == "config/version"]
    (outcome,) = [event for event in events if event.kind == "outcome/labeled"]
    assert config.run_id and config.payload["run_id"] == config.run_id
    assert config.payload["role"] == role
    assert {"soul_version", "variant", "memory_hits"} <= config.payload.keys()
    assert config.payload["memory_hits"] == memory_hits
    assert outcome.run_id == config.run_id == outcome.payload["run_id"]
    assert outcome.payload["role"] == role
    assert outcome.payload["label"] == ("negative" if fail else "positive")
    assert "soul/loaded" not in {event.kind for event in events}
    assert len([event for event in events if event.kind == "memory/read"]) == bool(
        memory_hits
    )
    assert (
        len([event for event in events if event.kind == "memory/write"])
        == memory_writes
    )
    (experiment,) = [event for event in events if event.kind == "experiment/eligible"]
    assert experiment.run_id == config.run_id


@pytest.mark.parametrize(
    "role", ["duty-coordinator", "delivery-coordinator", "new-role"]
)
@pytest.mark.parametrize("fail", [False, True])
@verifies("COM-2206")
async def test_gateway_roles_share_mechanisms(tmp_path, role, fail):
    """Every role gets the same lifecycle, including failed model calls."""
    provider = RecordingProvider(fail=fail)

    async def complete():
        # Omit project_path to exercise the server/loop's bound-project path.
        with LlmGateway().run(role, provider=provider) as run:
            await run.complete([Message(role=MessageRole.USER, content="work")])

    if fail:
        with pytest.raises(RuntimeError, match="model failed"):
            await complete()
    else:
        await complete()
    _assert_run_events(tmp_path, role, fail=fail)


@pytest.mark.parametrize("disabled", ["", "backend", "environment"])
@verifies("COM-2206")
async def test_gateway_reads_only_enabled_approved_memory(
    tmp_path, monkeypatch, disabled
):
    """Approved memory reaches the prompt only when used."""
    role = "new-role"
    store = RoleMemoryStore(tmp_path)
    store.add(
        role,
        "the build cache lives in tmp",
        MemorySource.ENV_FACT,
        status=MemoryStatus.APPROVED,
    )
    store.add(role, "the pending lesson stays private", MemorySource.RUN_LESSON)
    if disabled == "backend":
        (tmp_path / "local.yaml").write_text(
            "memory:\n  backend: none\n", encoding="utf-8"
        )
    if disabled == "environment":
        monkeypatch.setenv("SPEC_EDITOR_MEMORY", "0")
    else:
        monkeypatch.delenv("SPEC_EDITOR_MEMORY", raising=False)
    provider = RecordingProvider()
    with LlmGateway(project_path=tmp_path).run(role, provider=provider) as run:
        await run.complete([Message(role=MessageRole.USER, content="work")])
    prompt = "\n".join(message.content or "" for message in provider.messages[0])
    assert ("the build cache lives in tmp" in prompt) == (not disabled)
    assert "the pending lesson stays private" not in prompt
    # Only the two actual store writes above produced memory/write events.
    _assert_run_events(tmp_path, role, memory_hits=int(not disabled), memory_writes=2)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("fail", [False, True])
@verifies("COM-2206")
def test_server_uses_shared_role_layer(tmp_path, monkeypatch, stream, fail):
    """HTTP and SSE outcomes share the gateway's real journal."""
    from src.mcp.server import MCPHandler, _MCPHTTPHandler
    from tests.test_mcp_server_openai_stream import _make_project, _parse_sse_events

    role = "delivery-coordinator"
    project = _make_project(tmp_path, agents=[role])
    provider = RecordingProvider(fail=fail)
    monkeypatch.setattr(
        "src.llm.gateway.agent_provider", lambda *args, **kwargs: provider
    )
    # Drive the real POST route and HTTP/SSE framing without binding a port.
    request = object.__new__(_MCPHTTPHandler)
    request.mcp_handler = MCPHandler(project_path=project, writable=True)
    request.path = "/v1/chat/completions"
    request.command = "POST"
    request.request_version = "HTTP/1.1"
    request.requestline = "POST /v1/chat/completions HTTP/1.1"
    body = json.dumps(
        {
            "model": role,
            "messages": [{"role": "user", "content": "work"}],
            "stream": stream,
        }
    ).encode()
    request.headers = {"Content-Length": str(len(body))}
    request.rfile = BytesIO(body)
    request.wfile = BytesIO()
    request.do_POST()
    headers, raw = request.wfile.getvalue().split(b"\r\n\r\n", 1)
    status = int(headers.splitlines()[0].split()[1])
    assert status == (500 if fail and not stream else 200)
    if stream:
        chunks = _parse_sse_events(raw)
        if fail:
            assert chunks[-1]["error"]["message"] == "model failed"
        else:
            assert chunks[-1] == "[DONE]"
    else:
        body = json.loads(raw)
        if fail:
            assert body["error"]["message"] == "model failed"
        else:
            assert body["choices"][0]["message"]["content"] == "done"
    _assert_run_events(project, role, fail=fail)
