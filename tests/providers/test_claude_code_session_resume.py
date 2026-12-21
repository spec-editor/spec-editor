"""SRC-068 item 1 — a claude-code call can keep its session and a later call
can continue it as a follow-up turn instead of a fresh call.

Verified by *execution*, like ``test_claude_code_stream_json.py``: a fake
``claude`` goes first on PATH and records, per call, the argv it got, what
arrived on stdin and the directory it ran in. The provider keeps every call
stateless (``--no-session-persistence``) until a session is opened; a turn
after ``resume_session`` is ``--resume <id>`` with only the new message on
stdin and the session's own system prompt; and the gateway line of such a
turn records only that message, marked ``session_resumed``.
"""

from __future__ import annotations

import json
import os
import textwrap
from pathlib import Path

import pytest

from src.llm.gateway import LlmGateway
from src.providers import account
from src.providers.base import LLMProvider, LLMResponse, Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.tracing import verifies

_FAKE_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    #!/bin/bash
    set -u
    RECORD_DIR="${FAKE_CLAUDE_RECORD_DIR:?}"
    N=$(ls "$RECORD_DIR" | grep -c '^args-' || true)
    N=$((N + 1))
    printf '%s\\0' "$@" > "$RECORD_DIR/args-$N.txt"
    cat > "$RECORD_DIR/stdin-$N.txt"
    pwd -P > "$RECORD_DIR/cwd-$N.txt"
    for a in "$@"; do
      if [ "$a" = "--resume" ] && [ "${FAKE_CLAUDE_RESUME:-ok}" = "fail" ]; then
        echo "No conversation found with session ID: x" >&2
        exit 1
      fi
    done
    cat <<JSON
    {"type":"result","subtype":"success","result":"DONE","is_error":false,"stop_reason":"end_turn","num_turns":1,"session_id":"${FAKE_CLAUDE_SESSION_ID:-sess-abc}","usage":{"input_tokens":10,"output_tokens":2,"cache_read_input_tokens":900,"cache_creation_input_tokens":0}}
    JSON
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
    script.write_text(_FAKE_CLAUDE_SCRIPT)
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CLAUDE_RECORD_DIR", str(record_dir))
    # The child env is an allow-list (COM-1370); let the fake's own controls through.
    monkeypatch.setattr(
        account,
        "CHILD_ENV_KEYS",
        account.CHILD_ENV_KEYS
        | {"FAKE_CLAUDE_RECORD_DIR", "FAKE_CLAUDE_RESUME", "FAKE_CLAUDE_SESSION_ID"},
    )
    return record_dir


def _args(record_dir: Path, n: int) -> list[str]:
    parts = (record_dir / f"args-{n}.txt").read_bytes().split(b"\0")
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    return [part.decode("utf-8") for part in parts]


def _stdin(record_dir: Path, n: int) -> str:
    return (record_dir / f"stdin-{n}.txt").read_text()


def _cwd(record_dir: Path, n: int) -> str:
    return (record_dir / f"cwd-{n}.txt").read_text().strip()


def _flag_value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _first_turn() -> list[Message]:
    return [
        Message(role=MessageRole.SYSTEM, content="You are the analyst."),
        Message(role=MessageRole.USER, content="THE WHOLE PROMPT"),
    ]


def _follow_up() -> list[Message]:
    return [Message(role=MessageRole.USER, content="1 violation must be fixed: X")]


class TestProviderSession:
    async def test_a_call_without_a_session_stays_stateless(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)

        await provider.complete(_first_turn())

        args = _args(fake_claude, 1)
        assert "--no-session-persistence" in args
        assert "--resume" not in args
        assert provider.session_id == ""

    async def test_an_open_session_persists_and_reports_its_id(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)

        assert provider.open_session() is True
        await provider.complete(_first_turn())

        args = _args(fake_claude, 1)
        assert "--no-session-persistence" not in args
        assert "--resume" not in args
        assert provider.session_id == "sess-abc"
        provider.close_session()

    async def test_a_resumed_turn_sends_only_the_new_message(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())

        provider.resume_session(provider.session_id)
        await provider.complete(_follow_up())

        first, follow_up = _args(fake_claude, 1), _args(fake_claude, 2)
        assert _flag_value(follow_up, "--resume") == "sess-abc"
        assert "--no-session-persistence" not in follow_up
        # Only the new turn goes to stdin; the whole prompt stays in the session.
        assert _stdin(fake_claude, 1) == "User: THE WHOLE PROMPT"
        assert _stdin(fake_claude, 2) == "User: 1 violation must be fixed: X"
        # The session's own system prompt is passed again, unchanged.
        assert _flag_value(follow_up, "--system-prompt") == _flag_value(
            first, "--system-prompt"
        )
        assert "You are the analyst." in _flag_value(follow_up, "--system-prompt")
        # Both turns ran in the one directory the session keeps.
        assert _cwd(fake_claude, 1) == _cwd(fake_claude, 2)
        # The same tools block is passed on the follow-up turn too.
        assert _flag_value(follow_up, "--tools") == _flag_value(first, "--tools")
        assert provider.session_id == "sess-abc"
        provider.close_session()

    async def test_a_resume_is_spent_by_one_call(self, fake_claude: Path) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())
        provider.resume_session(provider.session_id)
        await provider.complete(_follow_up())

        await provider.complete(_first_turn())

        assert "--resume" not in _args(fake_claude, 3)
        provider.close_session()

    async def test_a_failed_resume_leaves_no_session_to_resume(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())
        monkeypatch.setenv("FAKE_CLAUDE_RESUME", "fail")

        provider.resume_session(provider.session_id)
        with pytest.raises(RuntimeError, match="No conversation found"):
            await provider.complete(_follow_up())

        assert provider.session_id == ""
        provider.close_session()

    async def test_closing_removes_the_directory_and_calls_are_stateless_again(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())
        session_dir = Path(_cwd(fake_claude, 1))
        assert session_dir.is_dir()

        provider.close_session()
        await provider.complete(_first_turn())

        assert not session_dir.exists()
        assert provider.session_id == ""
        assert "--no-session-persistence" in _args(fake_claude, 2)
        assert _cwd(fake_claude, 2) != str(session_dir)

    @verifies("COM-3123")
    async def test_a_forked_turn_passes_fork_session_and_is_spent_by_one_call(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())
        source_id = provider.session_id
        assert source_id == "sess-abc"

        monkeypatch.setenv("FAKE_CLAUDE_SESSION_ID", "sess-fork-1")
        assert provider.fork_provider_session(source_id) is True
        await provider.complete(_follow_up())

        fork_args = _args(fake_claude, 2)
        assert _flag_value(fork_args, "--resume") == "sess-abc"
        assert "--fork-session" in fork_args
        assert "--no-session-persistence" not in fork_args
        assert _stdin(fake_claude, 2) == "User: 1 violation must be fixed: X"
        assert provider.session_id == "sess-fork-1"

        # Fork flag is spent by the one call.
        await provider.complete(_first_turn())
        third_args = _args(fake_claude, 3)
        assert "--resume" not in third_args
        assert "--fork-session" not in third_args
        provider.close_session()

    @verifies("COM-3123")
    async def test_resume_after_fork_clears_fork_flag(self, fake_claude: Path) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        provider.open_session()
        await provider.complete(_first_turn())

        assert provider.fork_provider_session(provider.session_id) is True
        provider.resume_session(provider.session_id)
        await provider.complete(_follow_up())

        args = _args(fake_claude, 2)
        assert _flag_value(args, "--resume") == "sess-abc"
        assert "--fork-session" not in args
        provider.close_session()

    @verifies("COM-3123")
    def test_unsupported_provider_reports_fork_unsupported(self) -> None:
        provider = _SessionlessProvider()
        assert provider.fork_provider_session("sess-abc") is False
        assert provider.session_id == ""


class _SessionlessProvider(LLMProvider):
    async def complete(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        return LLMResponse(content="ok")

    def supports_tools(self) -> bool:
        return False


class TestGatewaySession:
    async def test_the_follow_up_line_records_only_the_new_turn(
        self, fake_claude: Path, tmp_path: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        gateway = LlmGateway(lambda role: provider, project_path=tmp_path)

        with gateway.run("analyst", task_id="SRC-1") as run:
            assert run.open_session() is True
            await run.complete(_first_turn())
            session_id = run.session_id
            await run.complete(_follow_up(), session_id=session_id)
            log_path = run.path

        assert session_id == "sess-abc"
        assert _flag_value(_args(fake_claude, 2), "--resume") == "sess-abc"
        lines = [json.loads(line) for line in log_path.read_text().splitlines()]
        assert [line["attempt"] for line in lines] == [1, 2]
        assert "session_resumed" not in lines[0]
        assert lines[0]["prompt"]["user"] == "THE WHOLE PROMPT"
        assert lines[1]["session_resumed"] is True
        assert lines[1]["session_id"] == "sess-abc"
        assert lines[1]["prompt"] == {
            "system": None,
            "user": "1 violation must be fixed: X",
        }
        # The turn's own usage is on its line, so the follow-up is measurable.
        assert lines[1]["usage"]["cache_read_tokens"] == 900
        # The session lives exactly as long as the run.
        assert provider.session_id == ""
        assert not Path(_cwd(fake_claude, 1)).exists()

    async def test_a_provider_without_sessions_leaves_every_call_fresh(
        self, tmp_path: Path
    ) -> None:
        gateway = LlmGateway(lambda role: _SessionlessProvider(), project_path=tmp_path)

        with gateway.run("analyst") as run:
            assert run.open_session() is False
            await run.complete(_first_turn())
            assert run.session_id == ""

    @verifies("COM-3124")
    async def test_fork_session_switches_role_prompt_and_records_metadata(
        self, fake_claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        analyst_provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        planner_provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        gateway = LlmGateway(
            lambda role: analyst_provider if role == "analyst" else planner_provider,
            project_path=tmp_path,
        )

        with gateway.run("analyst", task_id="SRC-1") as analyst_run:
            assert analyst_run.open_session() is True
            await analyst_run.complete(_first_turn())
            analyst_session_id = analyst_run.session_id

        monkeypatch.setenv("FAKE_CLAUDE_SESSION_ID", "sess-fork-dc")
        dc_messages = [
            Message(
                role=MessageRole.SYSTEM, content="You are the delivery-coordinator."
            ),
            Message(role=MessageRole.USER, content="Draft the plan for COM-1."),
        ]
        with gateway.run("delivery-coordinator", task_id="COM-1") as dc_run:
            await dc_run.complete(
                dc_messages,
                session_id=analyst_session_id,
                fork_session=True,
            )
            forked_id = dc_run.session_id
            log_path = dc_run.path

        assert analyst_session_id == "sess-abc"
        assert forked_id == "sess-fork-dc"
        dc_args = _args(fake_claude, 2)
        assert _flag_value(dc_args, "--resume") == "sess-abc"
        assert "--fork-session" in dc_args
        assert "You are the delivery-coordinator." in _flag_value(
            dc_args, "--system-prompt"
        )
        assert "You are the analyst." not in _flag_value(dc_args, "--system-prompt")
        assert _stdin(fake_claude, 2) == "User: Draft the plan for COM-1."

        lines = [json.loads(line) for line in log_path.read_text().splitlines()]
        assert len(lines) == 1
        assert lines[0]["session_forked"] is True
        assert lines[0]["session_resumed"] is True
        assert lines[0]["session_id"] == "sess-abc"
        assert lines[0]["forked_session_id"] == "sess-fork-dc"
        # Forked session cleaned up on run exit.
        assert planner_provider.session_id == ""
        assert not Path(_cwd(fake_claude, 2)).exists()

    @verifies("COM-3124")
    async def test_fork_session_falls_back_cold_on_unsupported_provider(
        self, tmp_path: Path
    ) -> None:
        gateway = LlmGateway(lambda role: _SessionlessProvider(), project_path=tmp_path)

        with gateway.run("delivery-coordinator", task_id="COM-1") as dc_run:
            await dc_run.complete(
                _first_turn(),
                session_id="sess-abc",
                fork_session=True,
            )
            log_path = dc_run.path

        lines = [json.loads(line) for line in log_path.read_text().splitlines()]
        assert len(lines) == 1
        assert "session_forked" not in lines[0]
        assert "session_resumed" not in lines[0]
