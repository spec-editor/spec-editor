"""WID-068's data source: the active Claude Code Remote Control session URL."""

from pathlib import Path

from src.services.remote_control_session import (
    ENV_VAR,
    get_remote_control_session_url,
)


def test_no_session_when_unconfigured(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert get_remote_control_session_url(tmp_path) is None
    assert get_remote_control_session_url(None) is None


def test_env_var_wins(monkeypatch, tmp_path: Path):
    monkeypatch.setenv(ENV_VAR, "https://claude.ai/code/session/from-env")
    (tmp_path / "local.yaml").write_text(
        "remote_control:\n  session_url: https://claude.ai/code/session/from-file\n",
        encoding="utf-8",
    )
    assert (
        get_remote_control_session_url(tmp_path)
        == "https://claude.ai/code/session/from-env"
    )


def test_local_yaml_fallback(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    (tmp_path / "local.yaml").write_text(
        "remote_control:\n  session_url: https://claude.ai/code/session/from-file\n",
        encoding="utf-8",
    )
    assert (
        get_remote_control_session_url(tmp_path)
        == "https://claude.ai/code/session/from-file"
    )


def test_blank_env_var_falls_through_to_local_yaml(monkeypatch, tmp_path: Path):
    monkeypatch.setenv(ENV_VAR, "   ")
    (tmp_path / "local.yaml").write_text(
        "remote_control:\n  session_url: https://claude.ai/code/session/from-file\n",
        encoding="utf-8",
    )
    assert (
        get_remote_control_session_url(tmp_path)
        == "https://claude.ai/code/session/from-file"
    )


def test_missing_local_yaml_is_no_session(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert get_remote_control_session_url(tmp_path) is None


def test_malformed_local_yaml_is_no_session(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    (tmp_path / "local.yaml").write_text(
        "remote_control: [not, a, mapping]\n", encoding="utf-8"
    )
    assert get_remote_control_session_url(tmp_path) is None
