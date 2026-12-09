"""COM-163: the system prompt must match the run's actual model access.

Verified by execution, like the wiring it sits next to (COM-162): the
shared fake ``claude`` binary (``tests/integration/conftest.py``) records
the argv it was really invoked with, and the assertions are made on the
``--system-prompt`` value that reached the CLI — not on the prompt
constants a role assembles in memory.

With MCP up, the prompt keeps the shared block naming spec-editor's
read-only tools. With an unavailable access (``transport="none"``; an
unreachable server fails the run instead, COM-152), that block must be gone
— no tool name, no "check the model with the tools first" instruction — and
replaced by an explicit note that the model cannot be read and the answer
rests on the passed text alone. Either way the call log records the
``mcp_available`` flag the call ran with.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import structlog

from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.mcp_access import (
    MODEL_CHECK_PROMPT,
    NO_MODEL_TOOLS_PROMPT,
    READ_ONLY_TOOLS,
    McpAccess,
    system_prompt_for_access,
)
from tests.integration.conftest import CliRecorder

# How every agent role assembles its system prompt: own brief, the shared
# model-check block, own response schema.
ROLE_SYSTEM_PROMPT = "\n\n".join(
    (
        "You are an analyst on the analysis team.",
        MODEL_CHECK_PROMPT,
        "Respond with JSON ONLY.",
    )
)


#: The access of a launch that has no model tools.
NO_ACCESS = McpAccess(transport="none")


async def _run_role(project: Path, *, mcp_access: McpAccess | None = None) -> None:
    provider = ClaudeCodeProvider(
        model="sonnet", role="analyst", project_path=project, mcp_access=mcp_access
    )
    await provider.complete(
        [
            Message(role=MessageRole.SYSTEM, content=ROLE_SYSTEM_PROMPT),
            Message(role=MessageRole.USER, content="Analyse SRC-BUG-001."),
        ]
    )


# ──────────────────────────────────────────────────────────────────
# The prompt the CLI really got
# ──────────────────────────────────────────────────────────────────


class TestPromptMatchesAccess:
    async def test_without_mcp_no_tool_names_and_an_explicit_note(
        self, fake_claude: CliRecorder, project: Path
    ) -> None:
        await _run_role(project, mcp_access=NO_ACCESS)

        system_prompt = fake_claude.system_prompt()
        for tool in READ_ONLY_TOOLS:
            assert tool not in system_prompt
        assert "Check the model before you answer" not in system_prompt
        assert NO_MODEL_TOOLS_PROMPT in system_prompt
        # The role's own brief and schema are untouched.
        assert "You are an analyst on the analysis team." in system_prompt
        assert "Respond with JSON ONLY." in system_prompt
        # ...and no MCP was passed either, so the prompt matches the launch.
        assert "--mcp-config" not in fake_claude.argv()

    async def test_with_mcp_the_tool_block_stays(
        self, fake_claude: CliRecorder, project: Path, mcp_transports
    ) -> None:
        mcp_transports(up=True)

        await _run_role(project)

        system_prompt = fake_claude.system_prompt()
        assert MODEL_CHECK_PROMPT in system_prompt
        for tool in READ_ONLY_TOOLS:
            assert tool in system_prompt
        assert NO_MODEL_TOOLS_PROMPT not in system_prompt
        assert "--mcp-config" in fake_claude.argv()

    async def test_role_less_call_prompt_is_passed_through(
        self, fake_claude: CliRecorder, mcp_transports
    ) -> None:
        """A prompt that never promised tools gets no note bolted on."""
        mcp_transports(up=False)
        provider = ClaudeCodeProvider(model="sonnet")

        await provider.complete(
            [Message(role=MessageRole.SYSTEM, content="You are terse.")]
        )

        assert fake_claude.system_prompt() == "You are terse."


# ──────────────────────────────────────────────────────────────────
# The flag in the call log
# ──────────────────────────────────────────────────────────────────


class TestCallLogRecordsTheFlag:
    @pytest.mark.parametrize("up", [True, False])
    async def test_mcp_available_is_logged_for_the_call(
        self,
        fake_claude: CliRecorder,
        project: Path,
        mcp_transports,
        up: bool,
    ) -> None:
        mcp_transports(up=up)

        with structlog.testing.capture_logs() as logs:
            await _run_role(project, mcp_access=None if up else NO_ACCESS)

        calls = [entry for entry in logs if entry["event"] == "claude_code_call"]
        assert len(calls) == 1
        assert calls[0]["mcp_available"] is up
        assert calls[0]["role"] == "analyst"


# ──────────────────────────────────────────────────────────────────
# The assembly step itself
# ──────────────────────────────────────────────────────────────────


class TestSystemPromptForAccess:
    def test_available_passes_the_text_through_unchanged(self) -> None:
        assert (
            system_prompt_for_access(ROLE_SYSTEM_PROMPT, mcp_available=True)
            == ROLE_SYSTEM_PROMPT
        )

    def test_unavailable_swaps_the_block_in_place(self) -> None:
        assembled = system_prompt_for_access(ROLE_SYSTEM_PROMPT, mcp_available=False)

        assert assembled == ROLE_SYSTEM_PROMPT.replace(
            MODEL_CHECK_PROMPT, NO_MODEL_TOOLS_PROMPT
        )

    def test_the_note_names_no_tool(self) -> None:
        for tool in READ_ONLY_TOOLS:
            assert tool not in NO_MODEL_TOOLS_PROMPT
