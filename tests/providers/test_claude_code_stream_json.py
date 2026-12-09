"""COM-229 — the claude-code CLI runs in streaming JSON mode for every role.

Verified by *execution*, never by reading the provider: a fake ``claude``
goes first on PATH, :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`
really launches it, and the tests assert on the argv it was invoked with and
on what the provider made of the stream it printed.

What the stream is *for* is the last test here: the tool calls and the usage
it reports reach the attempt's run-log line through the gateway (COM-033,
COM-228) — a role never asks for streaming, it asks the gateway for a run.


"""

from __future__ import annotations

import json
import os
import textwrap
from pathlib import Path

import pytest

from src.llm.gateway import LlmGateway
from src.llm.llm_run_recorder import LlmRunRecorder
from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.tracing import implements_module

implements_module("COM-229")


#: Every role that calls the model. None of them is allowed to be the one
#: that gets a non-streaming call — that was the defect of SRC-BUG-031.
ALL_CALLING_ROLES = (
    "analyst-manager",
    "run_analyst",
    "project-manager",
    "tester",
    "devops",
    "coding",
)

from tests.registry_stub import register_engine  # noqa: E402

_FAKE_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    #!/bin/bash
    set -u
    RECORD_DIR="@RECORD_DIR@"
    mkdir -p "$RECORD_DIR"
    printf '%s\\0' "$@" > "$RECORD_DIR/args.txt"
    cat > /dev/null
    case "$(cat "$RECORD_DIR/mode" 2>/dev/null || echo tools)" in
      tools)
        cat <<'JSON'
    {"type":"system","subtype":"init","session_id":"fake","tools":["Read"]}
    {"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"mcp__spec-editor__read_element","input":{"id":"COM-229"}}]}}
    {"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","content":"COM-229 ...","is_error":false}]}}
    {"type":"assistant","message":{"content":[{"type":"tool_use","id":"t2","name":"Read","input":{"file_path":"/nope.txt"}}]}}
    {"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t2","content":"no such file","is_error":true}]}}
    a stray stdout line that is not JSON
    {"type":"assistant","message":{"content":[{"type":"text","text":"DONE"}]}}
    {"type":"result","subtype":"success","result":"DONE","is_error":false,"stop_reason":"end_turn","num_turns":3,"session_id":"fake","total_cost_usd":0.005,"usage":{"input_tokens":100,"output_tokens":7,"cache_read_input_tokens":10,"cache_creation_input_tokens":20}}
    JSON
        ;;
      bare)
        cat <<'JSON'
    {"type":"result","subtype":"success","result":"DONE","is_error":false,"stop_reason":"end_turn","num_turns":1,"session_id":"fake"}
    JSON
        ;;
      no_result)
        cat <<'JSON'
    {"type":"system","subtype":"init","session_id":"fake","tools":[]}
    JSON
        ;;
    esac
    exit 0
    """
)


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake ``claude`` first on PATH; returns its record dir."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    record_dir = tmp_path / "record"
    record_dir.mkdir()

    script = bin_dir / "claude"
    script.write_text(_FAKE_CLAUDE_SCRIPT.replace("@RECORD_DIR@", str(record_dir)))
    script.chmod(0o755)

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    (record_dir / "mode").write_text("tools")
    return record_dir


def _args(record_dir: Path) -> list[str]:
    parts = (record_dir / "args.txt").read_bytes().split(b"\0")
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    return [part.decode("utf-8") for part in parts]


def _messages() -> list[Message]:
    return [
        Message(role=MessageRole.SYSTEM, content="You are terse."),
        Message(role=MessageRole.USER, content="go"),
    ]


class TestStreamingCliForEveryRole:
    @pytest.mark.parametrize("role", ALL_CALLING_ROLES)
    async def test_every_role_is_launched_in_streaming_json_mode(
        self, fake_claude: Path, role: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Not only the coder: the mode is the provider's, not the role's."""
        monkeypatch.setattr(ClaudeCodeProvider, "resolve_mcp_access", lambda self: None)
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15, role=role)
        await provider.complete(_messages())

        args = _args(fake_claude)
        assert args[args.index("--output-format") + 1] == "stream-json"
        # `-p` prints only the result without it, so the events would be lost.
        assert "--verbose" in args
        assert "json" not in args

    async def test_a_role_less_call_streams_too(self, fake_claude: Path) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        await provider.complete(_messages())
        args = _args(fake_claude)
        assert args[args.index("--output-format") + 1] == "stream-json"


class TestStreamIsTurnedIntoTheAttemptsFields:
    async def test_tool_calls_and_usage_come_off_the_stream(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        response = await provider.complete(_messages())

        assert response.content == "DONE"
        assert response.usage.completion_tokens == 7
        assert response.usage.prompt_tokens == 130  # input + cache read + write
        assert response.cost_usd == 0.005
        assert response.tool_trace == [
            {
                "name": "read_element",
                "server": "spec-editor",
                "element_id": None,
                "purpose": '{"id": "COM-229"}',
                "result": "ok",
                "output": "COM-229 ...",
            },
            {
                "name": "Read",
                "server": None,
                "element_id": None,
                "purpose": "/nope.txt",
                "result": "error",
                "path": "/nope.txt",
                "output": "no such file",
            },
        ]

    async def test_a_stream_without_tool_calls_or_usage_is_still_an_answer(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Missing stream detail empties the fields; it never fails the call."""
        (fake_claude / "mode").write_text("bare")
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        response = await provider.complete(_messages())

        assert response.content == "DONE"
        assert response.tool_trace == []
        assert response.usage.total_tokens == 0

    async def test_a_stream_with_no_result_event_is_a_failed_call(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (fake_claude / "mode").write_text("no_result")
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        with pytest.raises(RuntimeError, match="could not parse CLI JSON output"):
            await provider.complete(_messages())


class TestStreamReachesTheRunLog:
    async def test_the_attempt_line_carries_the_streams_tool_calls_and_usage(
        self, fake_claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """COM-229 + COM-228: what the stream saw is what the line says."""
        project = register_engine(monkeypatch, tmp_path, "PRJ", tmp_path / "proj")
        monkeypatch.setattr(
            "src.providers.mcp_access.probe_http", lambda url, timeout_s=2.0: True
        )
        gateway = LlmGateway(recorder=LlmRunRecorder(tmp_path / "llm-runs"))
        provider = ClaudeCodeProvider(
            model="sonnet", timeout_s=15, role="tester", project_path=project
        )

        with gateway.run("tester", task_id="T-1", provider=provider) as run:
            await run.complete(_messages())

        record = json.loads(run.path.read_text(encoding="utf-8").splitlines()[0])
        assert record["provider"] == "claude-code"
        assert record["outcome"] == "ok"
        assert [call["name"] for call in record["tool_calls"]] == [
            "read_element",
            "Read",
        ]
        assert [call["result"] for call in record["tool_calls"]] == ["ok", "error"]
        assert record["usage"]["completion_tokens"] == 7
        assert record["cost"] == 0.005
