"""COM-297 — verify_account_identity probes the login under build_child_env."""

from pathlib import Path

import pytest

from src.providers.account import AccountIsolation
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.tracing import implements_module

implements_module("COM-297")


def _provider(
    tmp_path: Path, monkeypatch, rc: int, out: bytes, seen: list, events: list
):
    provider = ClaudeCodeProvider(
        account=AccountIsolation(account_id="acc1", config_dir=tmp_path),
        project_path=tmp_path,
    )

    async def fake_run_cli(argv, prompt, cwd, env, timeout, meta):
        seen.append(env)
        return rc, b"", out

    monkeypatch.setattr(provider, "_run_cli", fake_run_cli)

    def record(*args, **kwargs):
        if args[0] != "op/finished":  # operation traces, not the login outcome
            events.append((args, kwargs))

    monkeypatch.setattr("src.tracing.emit_op_event", record)
    return provider


@pytest.mark.asyncio
async def test_verify_account_identity_not_logged_in_marks_unusable(
    tmp_path: Path, monkeypatch
) -> None:
    seen: list = []
    events: list = []
    provider = _provider(tmp_path, monkeypatch, 1, b"Not logged in", seen, events)
    assert await provider.verify_account_identity() is False
    assert provider.account_usable is False
    assert seen == [provider.call_env()]
    ((args, _),) = events
    assert args[0] == "provider/login-failed"
    assert args[3]["account_id"] == "acc1"
    assert args[3]["env_keys"] == sorted(provider.call_env())


@pytest.mark.asyncio
async def test_verify_account_identity_logged_in_stays_usable(
    tmp_path: Path, monkeypatch
) -> None:
    events: list = []
    provider = _provider(tmp_path, monkeypatch, 0, b"", [], events)
    assert await provider.verify_account_identity() is True
    assert provider.account_usable is True and not events
