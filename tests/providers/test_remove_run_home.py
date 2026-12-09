"""COM-1450: the per-run spec-editor-home-* dir is removed when the CLI exits."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from src.providers.account import AccountIsolation
from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider

_RESULT = '{"type":"result","result":"pong","usage":{},"session_id":"s"}'


def _homes(base: Path) -> set[str]:
    return {p.name for p in base.glob("spec-editor-home-*")}


def _provider(
    tmp_path: Path, body: str, mp: pytest.MonkeyPatch, **kw
) -> ClaudeCodeProvider:
    cli = tmp_path / "bin" / "claude"
    cli.parent.mkdir()
    cli.write_text("#!/bin/sh\n" + body)
    cli.chmod(0o755)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    mp.setattr(tempfile, "tempdir", str(tmp))
    mp.setattr(ClaudeCodeProvider, "resolve_mcp_access", lambda self: None)
    return ClaudeCodeProvider(
        model="sonnet",
        binary=str(cli),
        account=AccountIsolation(account_id="a", token="t"),
        **kw,
    )


def _msgs() -> list[Message]:
    return [Message(role=MessageRole.USER, content="ping")]


async def test_remove_run_home_exit_0(tmp_path, monkeypatch):
    p = _provider(
        tmp_path,
        f"cat >/dev/null; touch \"$HOME/x\"; echo '{_RESULT}'\n",
        monkeypatch,
        timeout_s=30,
    )
    assert (await p.complete(_msgs())).content == "pong"
    assert _homes(tmp_path / "tmp") == set()


async def test_remove_run_home_exit_1(tmp_path, monkeypatch):
    p = _provider(
        tmp_path,
        'cat >/dev/null; touch "$HOME/x"; echo boom >&2; exit 1\n',
        monkeypatch,
        timeout_s=30,
    )
    with pytest.raises(Exception):  # noqa: B017
        await p.complete(_msgs())
    assert _homes(tmp_path / "tmp") == set()


async def test_remove_run_home_timeout(tmp_path, monkeypatch):
    p = _provider(tmp_path, 'touch "$HOME/x"; sleep 30\n', monkeypatch, timeout_s=1)
    with pytest.raises(Exception):  # noqa: B017
        await p.complete(_msgs())
    assert _homes(tmp_path / "tmp") == set()


async def test_remove_run_home_cancelled(tmp_path, monkeypatch):
    p = _provider(tmp_path, 'touch "$HOME/x"; sleep 30\n', monkeypatch, timeout_s=60)
    task = asyncio.ensure_future(p.complete(_msgs()))
    await asyncio.sleep(1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _homes(tmp_path / "tmp") == set()
