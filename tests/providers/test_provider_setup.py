import pytest

from src.providers import provider_setup as ps
from src.providers.mcp_access import McpAccess
from src.tracing import verifies


def _access():
    return McpAccess(
        transport="http",
        config={"mcpServers": {"s": {"url": "x"}}},
        allowed_tools=("get_methodology", "read_element"),
    )


@verifies("ENT-007")
def test_resolve_role_tool_set_analyst_same_on_claude_code_and_chatgpt():
    """"""
    assert ps.resolve_role_tool_set(_access()) == ("get_methodology", "read_element")
    assert ps.resolve_role_tool_set(McpAccess(transport="none", config=None)) == ()


def test_probe_account_mcp_setup():
    assert (
        ps.probe_account_mcp(None, access=_access(), call=lambda a, t: None)["status"]
        == "passed"
    )

    def boom(a, t):
        raise RuntimeError("down")

    assert ps.probe_account_mcp(None, access=_access(), call=boom) == {
        "status": "failed",
        "reason": "down",
    }


@pytest.mark.parametrize(
    "provider,mode",
    [
        pytest.param("claude-code", "cli_flags", id="claude_code"),
        pytest.param("codex", "mcp_servers", id="codex_coder"),
        pytest.param("chatgpt-subscription", "remote_mcp", id="responses"),
        pytest.param("gemini-subscription", "agy_workspace", id="gemini_subscription"),
        pytest.param("litellm", "tool_loop", id="litellm"),
    ],
)
def test_setup_provider_account_renders(tmp_path, provider, mode):
    rec = ps.setup_provider_account(
        "x", provider, home=tmp_path, probe=lambda p: {"status": "passed", "reason": ""}
    )
    assert rec["render_mode"] == mode and rec["mcp_probe"]["status"] == "passed"


def test_setup_provider_account_ollama_tool_less(tmp_path):
    rec = ps.setup_provider_account("o", "ollama", home=tmp_path)
    assert (
        rec["render_mode"] is None
        and rec["mcp_probe"]["reason"] == "provider is tool-less"
    )


def test_exclude_tool_roles_failed_probe_tool_less_returns_after_pass(tmp_path):
    bad = lambda p: {"status": "failed", "reason": "down"}
    good = lambda p: {"status": "passed", "reason": ""}
    ps.setup_provider_account("a", "claude-code", home=tmp_path, probe=bad)
    ps.setup_provider_account("o", "ollama", home=tmp_path, probe=good)
    ex = ps.exclude_tool_roles(ps.load_accounts(tmp_path))
    assert "down" in ex["a"] and ex["o"] == "provider is tool-less"
    ps.recheck_account("a", home=tmp_path, probe=good)
    assert "a" not in ps.exclude_tool_roles(ps.load_accounts(tmp_path))


def test_probe_account_mcp_health_check_after_restart(tmp_path):
    ps.setup_provider_account(
        "a",
        "claude-code",
        home=tmp_path,
        probe=lambda p: {"status": "failed", "reason": "x"},
    )
    rec = ps.recheck_account(
        "a", home=tmp_path, probe=lambda p: {"status": "passed", "reason": ""}
    )
    assert rec["mcp_probe"]["status"] == "passed"


@verifies("COM-1695")
def test_probe_account_mcp_codex_resources_show(tmp_path, monkeypatch):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_dispatcher import resources_show
    from src.config import layered_settings

    ps.setup_provider_account(
        "c",
        "claude-code",
        home=tmp_path,
        probe=lambda p: {"status": "failed", "reason": "mcp down"},
    )
    monkeypatch.setattr(
        layered_settings, "load_accounts", lambda home=None: ps.load_accounts(tmp_path)
    )
    result = CliRunner().invoke(resources_show, ["--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "excluded from tool roles" in result.output and "mcp down" in result.output
