"""COM-1370 — build_child_env gives a child an explicit minimal environment."""

from pathlib import Path

import pytest

from src.providers.account import AccountIsolation, build_child_env
from src.tracing import implements_module

implements_module("COM-1370")


def test_build_child_env_drops_unnamed_parent_variables(tmp_path: Path) -> None:
    account = AccountIsolation(account_id="a", config_dir=tmp_path)
    env = build_child_env(
        account,
        base={
            "PATH": "/usr/bin",
            "SPEC_EDITOR_PROJECT_KEY": "k",
            "SPEC_EDITOR_ENGINE_URL": "http://e",
            "SPEC_EDITOR_STATE_DIR": "/s",
            "SPEC_EDITOR_QUEUE_PREFIX": "k:tasks:",
            "ONLY_IN_PARENT": "1",
        },
    )
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert (
        env["SPEC_EDITOR_PROJECT_KEY"] == "k"
        and env["SPEC_EDITOR_ENGINE_URL"] == "http://e"
    )
    assert "ONLY_IN_PARENT" not in env and "SPEC_EDITOR_QUEUE_PREFIX" not in env


def test_build_child_env_reads_process_environment_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONLY_IN_PARENT", "1")
    monkeypatch.setenv("SPEC_EDITOR_PROJECT_KEY", "k")
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_PREFIX", "k:tasks:")
    env = build_child_env(AccountIsolation(account_id="a", config_dir=tmp_path))
    assert env["SPEC_EDITOR_PROJECT_KEY"] == "k"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert "ONLY_IN_PARENT" not in env and "SPEC_EDITOR_QUEUE_PREFIX" not in env


def test_build_child_env_without_account_has_no_login() -> None:
    env = build_child_env(None, base={"CLAUDE_CONFIG_DIR": "/x", "PATH": "/p"})
    assert env == {"PATH": "/p"}


def test_build_child_env_login_keys_without_account() -> None:
    env = build_child_env(
        None, base={"USER": "u", "LOGNAME": "u", "HOME": "/h", "SECRET": "x"}
    )
    assert env == {"USER": "u", "LOGNAME": "u", "HOME": "/h"}


def test_build_child_env_login_keys_with_account(tmp_path: Path) -> None:
    account = AccountIsolation(account_id="a", config_dir=tmp_path)
    env = build_child_env(account, base={"USER": "u", "LOGNAME": "u"})
    assert env["USER"] == "u" and env["LOGNAME"] == "u"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)


def test_build_child_env_login_keys_xdg_on_linux_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = {"XDG_CONFIG_HOME": "/c"}
    monkeypatch.setattr("src.providers.account.sys.platform", "linux")
    assert build_child_env(None, base=base) == base
    monkeypatch.setattr("src.providers.account.sys.platform", "darwin")
    assert build_child_env(None, base=base) == {}
