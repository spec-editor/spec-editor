"""COM-1389 / COM-1391: the prompt reaches the CLI without the event loop,
and a missing-stdin exit is retried once as a transport error."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import (
    ClaudeCodeProvider,
    ProviderTransportError,
)

_RESULT = '{"type":"result","result":"pong","usage":{},"session_id":"s"}'
_ERR = "Warning: no stdin data received in 3s, proceeding without it"


def _fake(tmp_path: Path, body: str) -> str:
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def _provider(binary: str, monkeypatch: pytest.MonkeyPatch) -> ClaudeCodeProvider:
    monkeypatch.setattr(ClaudeCodeProvider, "resolve_mcp_access", lambda self: None)
    return ClaudeCodeProvider(model="sonnet", timeout_s=30, binary=binary)


def _msgs() -> list[Message]:
    return [Message(role=MessageRole.USER, content="ping")]


async def test_feed_prompt_fake_cli_stdin_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"""if [ -t 0 ] || ! grep -q ping; then echo '{_ERR}' >&2; exit 1; fi
echo '{_RESULT}'
"""
    resp = await _provider(_fake(tmp_path, body), monkeypatch).complete(_msgs())
    assert resp.content == "pong"
    assert resp.transport_retry == 0


async def test_feed_prompt_blocked_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gives up like CLI 2.1.291 unless stdin has data immediately.
    body = f"""d=$(cat)
[ -n "$d" ] || {{ echo '{_ERR}' >&2; exit 1; }}
echo '{_RESULT}'
"""
    provider = _provider(_fake(tmp_path, body), monkeypatch)
    orig = provider._run_cli

    async def blocked(*a, **kw):
        import asyncio

        task = asyncio.ensure_future(orig(*a, **kw))
        time.sleep(0.2)  # the loop is busy right after spawn
        return await task

    monkeypatch.setattr(provider, "_run_cli", blocked)
    assert (await provider.complete(_msgs())).content == "pong"


async def test_retry_transport_failure_fails_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flag = tmp_path / "seen"
    body = f"""cat >/dev/null
if [ ! -e {flag} ]; then touch {flag}; echo '{_ERR}' >&2; exit 1; fi
echo '{_RESULT}'
"""
    resp = await _provider(_fake(tmp_path, body), monkeypatch).complete(_msgs())
    assert resp.content == "pong"
    assert resp.transport_retry == 1


async def test_retry_transport_failure_fails_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"cat >/dev/null\necho '{_ERR}' >&2\nexit 1\n"
    with pytest.raises(ProviderTransportError):
        await _provider(_fake(tmp_path, body), monkeypatch).complete(_msgs())
