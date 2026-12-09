"""COM-862 — a claude-code CLI that cannot be started is a typed environment fault.

Verified by *execution*: the provider really tries to launch a binary that is
not on PATH (or is not executable) and the tests assert on the error type, so
callers can tell the fault apart from a task result.


"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import (
    ClaudeCodeProvider,
    ProviderNotStartedError,
)
from src.tracing import implements_module

implements_module("COM-862")


def _messages() -> list[Message]:
    return [Message(role=MessageRole.USER, content="go")]


async def test_missing_binary_raises_provider_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ClaudeCodeProvider, "resolve_mcp_access", lambda self: None)
    provider = ClaudeCodeProvider(
        model="sonnet", timeout_s=15, binary="claude-definitely-not-installed-com862"
    )
    with pytest.raises(ProviderNotStartedError, match="not found on PATH") as info:
        await provider.complete(_messages())
    assert info.value.provider == "claude-code"
    assert "claude-definitely-not-installed-com862" in info.value.detail


async def test_unstartable_binary_raises_provider_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ClaudeCodeProvider, "resolve_mcp_access", lambda self: None)
    not_executable = tmp_path / "claude"
    not_executable.write_text("#!/bin/sh\necho hi\n")
    not_executable.chmod(0o644)
    provider = ClaudeCodeProvider(
        model="sonnet", timeout_s=15, binary=str(not_executable)
    )
    with pytest.raises(ProviderNotStartedError, match="could not be started") as info:
        await provider.complete(_messages())
    assert info.value.provider == "claude-code"
