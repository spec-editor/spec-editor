"""End-to-end tests for provider selection in ``spec-editor init`` and CLI menu."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import yaml
from click.testing import CliRunner

from src.cli import menu
from src.cli.commands import cli
from src.cli.commands_agents import require_usable_model_pool
from src.cli.commands_init import _offer_account_login
from src.providers.factory import configured_local_endpoints
from src.providers.model_registry import load_registry


def test_init_with_gemini_subscription_scaffolds_gemini_everywhere(
    tmp_path: Path,
) -> None:
    project = tmp_path / "gem-proj"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "gemini-subscription",
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "config_dir" not in result.output
    assert "Gemini" in result.output or "Antigravity" in result.output

    reg_path = project / "config" / "llm.models.yaml"
    reg = load_registry(reg_path, use_cache=False)
    assert reg.default_provider is not None
    assert reg.default_provider.provider == "gemini-subscription"
    assert reg.providers == ("gemini-subscription",)
    assert {m.provider for m in reg.models} == {"gemini-subscription"}
    assert {m.model for m in reg.models} == {"gemini-4-neon"}

    local = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert local["llm"]["default_provider"] == {"provider": "gemini-subscription"}
    assert local["roles"]["reengineer"]["llm"] == {
        "model": "subscription-strong",
        "effort": "high",
    }

    agents = yaml.safe_load((project / "agents.yaml").read_text(encoding="utf-8"))
    assert agents["llm_profiles"]["reasoning"]["chain"] == [
        {"provider": "gemini-subscription", "model": "gemini-4-neon"}
    ]


def test_init_with_chatgpt_subscription_scaffolds_chatgpt(tmp_path: Path) -> None:
    project = tmp_path / "codex-proj"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "chatgpt-subscription",
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "config_dir" not in result.output

    reg = load_registry(project / "config" / "llm.models.yaml", use_cache=False)
    assert reg.default_provider is not None
    assert reg.default_provider.provider == "chatgpt-subscription"
    assert {m.model for m in reg.models} == {"gpt-6.1-sol", "gpt-6-luna"}

    local = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert local["llm"]["default_provider"] == {"provider": "chatgpt-subscription"}


def test_init_with_openai_scaffolds_provider_defaults_and_pool(tmp_path: Path) -> None:
    from spec_editor_cycle.pipeline.engine_registry import _pool_capacity_for_role
    from spec_editor_cycle.provider_pipeline.model_registry import check_pool_configured

    project = tmp_path / "openai-proj"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "openai",
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "OPENAI_API_KEY" in result.output
    assert "claude-code" not in result.output

    reg = load_registry(project / "config" / "llm.models.yaml", use_cache=False)
    assert reg.default_provider is not None
    assert reg.default_provider.provider == "openai"
    assert all(m.provider == "openai" for m in reg.models)
    assert all("deepseek" not in m.model for m in reg.models)

    local = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert local["llm"]["default_provider"] == {"provider": "openai"}
    assert local["llm"]["models"][0]["provider"] == "openai"
    assert local["llm"]["models"][0]["credentials"] == {"api_key": "${OPENAI_API_KEY}"}
    assert local["roles"]["reengineer"]["llm"] == {
        "model": "default-strong",
        "effort": "high",
    }

    # Pool preflight and analysis-coordinator slot capacity both succeed.
    entries = check_pool_configured(project)
    assert [e.account_id for e in entries] == ["openai-main"]
    require_usable_model_pool(str(project))
    cap = _pool_capacity_for_role(project, "analysis-coordinator")
    assert cap is not None and cap.total == 1


def test_init_with_groq_uses_groq_api_key_env_var(tmp_path: Path) -> None:
    project = tmp_path / "groq-proj"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "groq",
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "GROQ_API_KEY" in result.output
    local = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert local["llm"]["models"][0]["credentials"] == {"api_key": "${GROQ_API_KEY}"}


def test_init_with_ollama_needs_no_api_key(tmp_path: Path) -> None:
    project = tmp_path / "ollama-proj"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "ollama",
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "ollama serve" in result.output
    local = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert local["llm"]["models"][0]["credentials"] == {
        "base_url": "http://localhost:11434"
    }
    require_usable_model_pool(str(project))


def test_init_with_local_endpoint_scaffolds_endpoints_and_bypasses_pool_cap(
    tmp_path: Path,
) -> None:
    from spec_editor_cycle.pipeline.engine_registry import _pool_capacity_for_role

    project = tmp_path / "local-ep"
    url = "http://10.0.113.10:8081/v1"
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--provider",
            "local-endpoint",
            "--endpoint-url",
            url,
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert url in result.output

    endpoints = configured_local_endpoints(project)
    assert "analysis-coordinator" in endpoints
    assert endpoints["analysis-coordinator"]["base_url"] == url
    assert endpoints["analysis-coordinator"]["model"] == "qwen4-35b-a3b"

    # Both startup preflight and analysis-coordinator slot capacity succeed without a subscription account.
    require_usable_model_pool(str(project))
    assert _pool_capacity_for_role(project, "analysis-coordinator") is None


def test_offer_account_login_dispatches_to_gemini_adapter_and_skips_api_providers(
    tmp_path: Path, monkeypatch
) -> None:
    fake_adapter = MagicMock()
    fake_adapter.display_name = "Gemini"
    fake_adapter.uses_account_isolation = False
    fake_adapter.default_reasoning_model = "gemini-4-neon"
    fake_adapter.login_hint = "Run agy"

    monkeypatch.setattr(
        "src.providers.subscriptions.get_subscription_adapter",
        lambda p: fake_adapter if p == "gemini-subscription" else None,
    )
    monkeypatch.setattr("click.confirm", lambda *a, **k: True)
    monkeypatch.setattr("click.prompt", lambda *a, **k: "gemini-main")

    _offer_account_login(tmp_path, "gemini-subscription", model="gemini-4-neon")
    fake_adapter.setup_account.assert_called_once_with(
        tmp_path, "gemini-main", model="gemini-4-neon"
    )

    # Non-subscription API providers must not trigger any login prompt.
    monkeypatch.setattr(
        "click.confirm",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not prompt")),
    )
    _offer_account_login(tmp_path, "openai")
    _offer_account_login(tmp_path, "local-endpoint")


def test_cli_menu_init_entry_runs_interactively() -> None:
    entry = next(e for e, _ in menu.build_entries(cli) if e.argv == ("init",))
    assert entry.takes_terminal is True
    assert entry.print_only is False


def test_init_interactive_prompt_selects_local_endpoint(
    tmp_path: Path, monkeypatch
) -> None:
    """Interactive prompt lets the user pick local-endpoint and scaffolds local_endpoints."""
    project = tmp_path / "interactive-ep"
    monkeypatch.setattr("src.cli.commands_init.require_tty_or_hint", lambda _ni: None)
    monkeypatch.setattr("src.cli.commands_init.offer_mcp_install", lambda _p: None)
    monkeypatch.setattr("src.cli.commands_init._offer_vscode_install", lambda: None)
    monkeypatch.setattr(
        "src.cli.commands_config.configure_hosts_interactive", lambda _p: None
    )
    # Prompt answers: provider, endpoint URL, model, optional API key,
    # then empty defaults for any module choice prompts.
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--path",
            str(project),
            "--methodology",
            "waterfall",
            "--language",
            "en",
        ],
        input="local-endpoint\nhttp://127.0.0.1:9000/v1\nmy-qwen\n\n\n\n\n\n\n\n\n\n",
    )
    assert result.exit_code == 0, result.output
    endpoints = configured_local_endpoints(project)
    assert endpoints["analysis-coordinator"] == {
        "base_url": "http://127.0.0.1:9000/v1",
        "model": "my-qwen",
        "api_key": "",
    }
