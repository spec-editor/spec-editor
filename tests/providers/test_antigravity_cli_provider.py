"""gemini-subscription: the Antigravity CLI (``agy``) provider.

Fixtures under ``fixtures/agy`` are real ``agy`` 1.5.24 output captured on
2026-12-04 (spike of the Gemini subscription plan). A fake ``agy`` shell
script stands in for the binary, so no quota is spent here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agents.constants import GEMINI_SUBSCRIPTION
from src.providers.antigravity_cli_provider import (
    AntigravityCliProvider,
    classify_agy_error,
    global_mcp_server_names,
    parse_agy_stream,
    parse_usage_report,
    render_mcp_config,
    render_permissions,
)
from src.providers.base import Message, MessageRole
from src.providers.errors import RETRY_POLICIES, ProviderError, ProviderErrorCode
from src.providers.mcp_access import READ_ONLY_TOOLS, McpAccess, http_config
from src.providers.role_timeout import RoleCallTimeoutError
from src.tracing import verifies

FIXTURES = Path(__file__).parent / "fixtures" / "agy"


def _http_access(extra: tuple[str, ...] = ()) -> McpAccess:
    return McpAccess(
        transport="http",
        config=http_config(
            "http://127.0.0.1:8001/mcp",
            {
                "X-Project-Key": "p",
                "X-Agent-Role": "analyst",
                "X-Run-Id": "r",
                "X-Task-Id": "t",
            },
        ),
        allowed_tools=READ_ONLY_TOOLS,
        extra_allowed_tools=extra,
        url="http://127.0.0.1:8001/mcp",
    )


def _fake_agy(
    tmp_path: Path, stdout_file: Path, *, exit_code: int = 0, stderr: str = ""
) -> str:
    """A fake ``agy`` that records argv, stdin and its workspace, then prints
    ``stdout_file``."""
    out = tmp_path / "seen"
    out.mkdir(exist_ok=True)
    script = tmp_path / "agy"
    script.write_text(
        "#!/bin/sh\n"
        f'cat > "{out}/stdin.txt"\n'
        f'for a in "$@"; do printf "%s\\n" "$a"; done > "{out}/argv.txt"\n'
        f'pwd > "{out}/cwd.txt"\n'
        f'[ -f AGENTS.md ] && cp AGENTS.md "{out}/AGENTS.md"\n'
        f'if [ -f .agents/mcp_config.json ]; then cp .agents/mcp_config.json "{out}/mcp_config.json"; '
        f'else rm -f "{out}/mcp_config.json"; fi\n'
        f'cat "{stdout_file}"\n'
        + (f"printf '%s\\n' '{stderr}' >&2\n" if stderr else "")
        + f"exit {exit_code}\n"
    )
    script.chmod(0o755)
    return str(script)


def _seen(tmp_path: Path, name: str) -> str:
    return (tmp_path / "seen" / name).read_text()


def _messages() -> list[Message]:
    return [
        Message(role=MessageRole.SYSTEM, content="You are the analyst."),
        Message(role=MessageRole.USER, content="Read REQ-042."),
    ]


def _provider(
    binary: str, monkeypatch: pytest.MonkeyPatch, access: McpAccess | None = None, **kw
) -> AntigravityCliProvider:
    provider = AntigravityCliProvider(
        "gemini-4-neon", binary=binary, timeout_s=60, mcp_access=access, **kw
    )
    if access is None:
        monkeypatch.setattr(
            AntigravityCliProvider, "resolve_mcp_access", lambda self: None
        )
    return provider


# ── stream parsing (real fixtures) ──


def test_parse_stream_maps_mcp_calls_to_tool_trace() -> None:
    result, trace, init = parse_agy_stream(
        (FIXTURES / "stream_mcp_tools.jsonl").read_text()
    )
    assert result["status"] == "SUCCESS"
    assert "zebra-17" in result["response"]
    assert init["permission_mode"] == "request-review"
    names = [(t["server"], t["name"], t["result"]) for t in trace]
    assert names == [
        ("spec-editor", "read_element", "ok"),
        ("spec-editor", "write_element", "error"),
        (None, "run_command", "error"),
    ]
    assert "token=zebra-17" in trace[0]["output"]
    assert "not enabled" in trace[1]["output"]
    assert "deny rule" in trace[2]["output"]
    assert trace[2]["purpose"] == "echo hi"


def test_parse_stream_builtin_read_keeps_path() -> None:
    result, trace, _ = parse_agy_stream(
        (FIXTURES / "stream_read_file.jsonl").read_text()
    )
    assert result["response"] == "alpha\n"
    assert trace == [
        {
            "name": "read_file",
            "server": None,
            "element_id": None,
            "purpose": "/tmp/agy-spike/note.txt",
            "result": "ok",
            "path": "/tmp/agy-spike/note.txt",
            "output": "1 lines, 6 bytes",
        }
    ]


def test_parse_stream_without_result_raises() -> None:
    with pytest.raises(json.JSONDecodeError):
        parse_agy_stream('{"event":"init","init":{}}\nnot json\n')


# ── rendering one role's access ──


def test_no_access_denies_every_tool() -> None:
    perms = render_permissions(None)["permissions"]
    assert perms["allow"] == []
    for rule in (
        "mcp(*)",
        "command(*)",
        "write_file(*)",
        "read_file(*)",
        "read_url(*)",
        "execute_url(*)",
    ):
        assert rule in perms["deny"]
    assert render_mcp_config(None) is None


def test_agent_role_gets_its_allowlist_only() -> None:
    access = _http_access()
    config = render_mcp_config(access)
    server = config["mcpServers"]["spec-editor"]
    assert server["serverUrl"] == "http://127.0.0.1:8001/mcp"
    assert server["headers"]["X-Agent-Role"] == "analyst"
    assert server["enabledTools"] == list(READ_ONLY_TOOLS)
    assert all(server["tools"][t] == {"eager": True} for t in READ_ONLY_TOOLS)
    perms = render_permissions(access)["permissions"]
    assert perms["allow"] == ["mcp(spec-editor/*)"]
    assert "command(*)" in perms["deny"] and "read_file(*)" in perms["deny"]
    assert "mcp(*)" not in perms["deny"]


def test_extra_cli_tools_map_to_agy_rules() -> None:
    analyst = render_permissions(_http_access(("Read",)))["permissions"]
    assert "read_file(*)" in analyst["allow"]
    assert "read_file(*)" not in analyst["deny"]
    assert "write_file(*)" in analyst["deny"] and "command(*)" in analyst["deny"]
    coder = render_permissions(_http_access(("Read", "Edit", "Write", "Bash")))[
        "permissions"
    ]
    assert {"read_file(*)", "write_file(*)", "command(*)"} <= set(coder["allow"])
    assert "command(*)" not in coder["deny"]


def test_unavailable_access_renders_no_server() -> None:
    access = McpAccess(transport="none", warning="model access unavailable")
    assert render_mcp_config(access) is None
    assert "mcp(*)" in render_permissions(access)["permissions"]["deny"]


def test_judge_gets_no_mcp_like_on_claude_code() -> None:
    provider = AntigravityCliProvider(
        "gemini-4-neon", role="tester-judge", timeout_s=30
    )
    assert provider.resolve_mcp_access() is None


# ── the whole call through a fake agy ──


async def test_complete_runs_agy_with_role_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(tmp_path, FIXTURES / "stream_mcp_tools.jsonl")
    provider = _provider(
        binary,
        monkeypatch,
        access=_http_access(),
        effort="high",
        account_id="gemini-main",
    )
    response = await provider.complete(_messages())

    assert "zebra-17" in response.content
    assert response.tool_calls is None
    assert [t["name"] for t in response.tool_trace] == [
        "read_element",
        "write_element",
        "run_command",
    ]
    assert response.usage.prompt_tokens > 0 and response.usage.cache_read_tokens > 0
    assert response.cost_usd is None
    assert provider.effort == "high" and provider.effort_applied
    assert provider.model == f"{GEMINI_SUBSCRIPTION}/gemini-4-neon"
    assert provider.provider_key == GEMINI_SUBSCRIPTION

    argv = _seen(tmp_path, "argv.txt").splitlines()
    assert argv[:4] == [
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]
    assert argv[argv.index("--model") + 1] == "gemini-4-neon"
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--print-timeout") + 1] == "60s"
    assert "--disable-slash-commands" in argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["permissions"]["allow"] == ["mcp(spec-editor/*)"]
    assert "-p" not in argv and "--conversation" not in argv

    stdin = json.loads(_seen(tmp_path, "stdin.txt"))
    assert stdin["event"] == "user"
    assert "Read REQ-042." in stdin["message"]["content"]
    assert "You are the analyst." not in stdin["message"]["content"]
    assert "You are the analyst." in _seen(tmp_path, "AGENTS.md")
    config = json.loads(_seen(tmp_path, "mcp_config.json"))
    assert config["mcpServers"]["spec-editor"]["enabledTools"] == list(READ_ONLY_TOOLS)
    # The per-call workspace is a throwaway directory.
    assert not Path(_seen(tmp_path, "cwd.txt").strip()).exists()


async def test_tool_less_call_writes_no_mcp_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(tmp_path, FIXTURES / "stream_read_file.jsonl")
    response = await _provider(binary, monkeypatch).complete(_messages())
    assert response.content == "alpha"
    assert not (tmp_path / "seen" / "mcp_config.json").exists()
    argv = _seen(tmp_path, "argv.txt").splitlines()
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert "mcp(*)" in settings["permissions"]["deny"]
    assert "--effort" not in argv


def test_call_env_never_carries_an_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "AGY_ADC_AUTH",
    ):
        monkeypatch.setenv(key, "x")
    env = AntigravityCliProvider("gemini-4-neon", timeout_s=30).call_env()
    assert not {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "AGY_ADC_AUTH",
    } & set(env)


# ── failures ──


async def test_invalid_model_is_invalid_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(tmp_path, FIXTURES / "error_invalid_model.json", exit_code=1)
    with pytest.raises(ProviderError) as info:
        await _provider(binary, monkeypatch).complete(_messages())
    assert info.value.code is ProviderErrorCode.INVALID_REQUEST


def _result_file(tmp_path: Path, **result) -> Path:
    payload = {
        "conversation_id": "",
        "status": "ERROR",
        "response": "",
        "num_turns": 0,
        "usage": {},
        **result,
    }
    path = tmp_path / "result.jsonl"
    path.write_text(json.dumps({"event": "result", "result": payload}) + "\n")
    return path


async def test_quota_goes_to_the_limit_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(
        tmp_path,
        _result_file(
            tmp_path,
            error="RESOURCE_EXHAUSTED: weekly quota reached",
            finished_reason="error",
        ),
        exit_code=3,
    )
    provider = _provider(binary, monkeypatch, account_id="gemini-main")
    limited: list[str] = []
    monkeypatch.setattr(
        provider, "_raise_if_limited", lambda detail, **kw: limited.append(detail)
    )
    with pytest.raises(ProviderError) as info:
        await provider.complete(_messages())
    assert info.value.code is ProviderErrorCode.QUOTA
    assert limited and "RESOURCE_EXHAUSTED" in limited[0]


async def test_agy_error_line_on_stderr_is_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(
        tmp_path,
        _result_file(tmp_path, error="model call failed", finished_reason="error"),
        exit_code=3,
        stderr='AGY_ERROR: {"status":"UNAUTHENTICATED","code":401,"retryable":false}',
    )
    with pytest.raises(ProviderError) as info:
        await _provider(binary, monkeypatch).complete(_messages())
    assert info.value.code is ProviderErrorCode.AUTH


async def test_print_timeout_is_a_role_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(
        tmp_path,
        _result_file(tmp_path, error="", finished_reason="print_timeout"),
        exit_code=3,
    )
    with pytest.raises(RoleCallTimeoutError):
        await _provider(binary, monkeypatch).complete(_messages())


async def test_server_error_is_retried_once_then_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.providers.errors as errors

    monkeypatch.setattr(errors.asyncio, "sleep", _no_sleep)
    binary = _fake_agy(
        tmp_path,
        _result_file(tmp_path, error="UNAVAILABLE: backend overloaded"),
        exit_code=3,
    )
    with pytest.raises(ProviderError) as info:
        await _provider(binary, monkeypatch).complete(_messages())
    assert info.value.code is ProviderErrorCode.SERVER


async def _no_sleep(*_a, **_k) -> None:
    return None


def test_classify_agy_error_table() -> None:
    assert classify_agy_error("authentication required") is ProviderErrorCode.AUTH
    assert classify_agy_error("Too Many Requests") is ProviderErrorCode.RATE_LIMIT
    assert classify_agy_error("x", "print_timeout") is ProviderErrorCode.TIMEOUT
    assert classify_agy_error("something odd") is ProviderErrorCode.SERVER


def test_retry_policy_does_not_retry_rate_limits() -> None:
    policy = RETRY_POLICIES[GEMINI_SUBSCRIPTION]
    assert ProviderErrorCode.RATE_LIMIT not in policy
    assert ProviderErrorCode.SERVER in policy


# ── sessions ──


async def test_session_resume_sends_only_the_new_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_agy(tmp_path, FIXTURES / "stream_read_file.jsonl")
    provider = _provider(binary, monkeypatch)
    assert provider.open_session()
    await provider.complete(_messages())
    first = provider.session_id
    assert first == "ca6a8868-ee55-42d4-82b8-a92eac952bbc"
    provider.resume_session(first)
    follow_up = [
        *_messages(),
        Message(role=MessageRole.ASSISTANT, content="alpha"),
        Message(role=MessageRole.USER, content="And again?"),
    ]
    await provider.complete(follow_up)
    argv = _seen(tmp_path, "argv.txt").splitlines()
    assert argv[argv.index("--conversation") + 1] == first
    content = json.loads(_seen(tmp_path, "stdin.txt"))["message"]["content"]
    assert content == "User: And again?"
    assert "You are the analyst." in _seen(tmp_path, "AGENTS.md")
    provider.close_session()


# ── quota report ──


def test_usage_report_normalises_buckets() -> None:
    report = parse_usage_report((FIXTURES / "usage.json").read_text())
    gemini = report["groups"][0]
    assert gemini["name"] == "Gemini Models"
    assert set(gemini["windows"]) == {"weekly", "5h"}
    assert gemini["windows"]["5h"]["used_percent"] == pytest.approx(1.37, abs=0.01)
    assert gemini["windows"]["weekly"]["resets_at"] == "2026-12-11T08:32:51Z"


def test_usage_report_not_signed_in_is_auth() -> None:
    with pytest.raises(ProviderError) as info:
        parse_usage_report(
            json.dumps({"status": "ERROR", "error": "authentication required"}), "", 1
        )
    assert info.value.code is ProviderErrorCode.AUTH


# ── wiring: registry, factory, settings, account records ──


def test_registry_declares_gemini_records() -> None:
    from src.providers.model_registry import load_registry

    root = Path(__file__).resolve().parents[2]
    registry = load_registry(root / "config" / "llm.models.yaml", use_cache=False)
    records = {r.id: r for r in registry.models}
    neon = records["gemini-neon"]
    assert (neon.provider, neon.model) == (GEMINI_SUBSCRIPTION, "gemini-4-neon")
    assert list(neon.efforts) == ["low", "medium", "high", "xhigh"]
    assert "tester-judge" in neon.allowed_roles and "coding" in neon.allowed_roles
    opus = records["antigravity-opus"]
    assert opus.provider == GEMINI_SUBSCRIPTION and opus.vision
    assert "reengineer" not in opus.allowed_roles
    assert {"tester", "tester-judge"} <= set(opus.allowed_roles)


def test_reengineer_under_gemini_subscription_runs_on_gemini_neon(
    tmp_path: Path,
) -> None:
    import shutil

    from src.providers.model_registry import clear_registry_cache
    from src.providers.role_llm import load_role_llm_config

    root = Path(__file__).resolve().parents[2]
    (tmp_path / "config").mkdir()
    shutil.copy(
        root / "config" / "llm.models.yaml", tmp_path / "config" / "llm.models.yaml"
    )
    (tmp_path / "local.yaml").write_text(
        "llm:\n  default_provider:\n    provider: gemini-subscription\n",
        encoding="utf-8",
    )
    clear_registry_cache()
    try:
        resolved = load_role_llm_config(tmp_path).resolve("reengineer")
        assert resolved.provider == GEMINI_SUBSCRIPTION
        assert resolved.model == "gemini-carbon"
        assert resolved.provider_model == "gemini-4-carbon"
        assert str(resolved.effort) == "high"
    finally:
        clear_registry_cache()


def test_factory_builds_agy_provider_from_a_decision(tmp_path: Path) -> None:
    from src.providers.factory import ProviderDecision, build_provider_for_decision

    decision = ProviderDecision(
        role="analyst",
        provider=GEMINI_SUBSCRIPTION,
        model="gemini-neon",
        provider_model="gemini-4-neon",
        effort="high",
        account_id="gemini-main",
    )
    provider = build_provider_for_decision(tmp_path, decision, role="analyst")
    assert isinstance(provider, AntigravityCliProvider)
    assert provider.model == f"{GEMINI_SUBSCRIPTION}/gemini-4-neon"
    assert provider.account_id == "gemini-main"
    assert provider._effort == "high" and provider._role == "analyst"


def test_create_provider_dispatches_without_an_api_key(tmp_path: Path) -> None:
    from src.config.settings import AgentConfig, create_provider
    from src.providers.antigravity_adapter import AntigravitySubscriptionAdapter
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    (tmp_path / "local.yaml").write_text("llm: {}\n")
    adapter.write_pool_record(tmp_path, "gemini-main", login="me@example.com")
    provider = create_provider(
        AgentConfig(
            provider=GEMINI_SUBSCRIPTION, model="gemini-4-neon", role="tester-judge"
        ),
        project_path=tmp_path,
    )
    assert isinstance(provider, AntigravityCliProvider)
    assert provider.account_id == "gemini-main"


def test_second_gemini_account_is_written_parked(tmp_path: Path) -> None:
    import yaml

    from src.providers.antigravity_adapter import (
        PARKED_UNTIL,
        AntigravitySubscriptionAdapter,
    )
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    (tmp_path / "local.yaml").write_text("# operator note\nllm:\n  models: []\n")
    first = adapter.write_pool_record(tmp_path, "gemini-main")
    second = adapter.write_pool_record(tmp_path, "gemini-spare")
    assert "disabled_until" not in first
    assert second["disabled_until"] == PARKED_UNTIL
    assert adapter.configured_account(tmp_path) == "gemini-main"
    assert [r["account_id"] for r in adapter.account_records(tmp_path)] == [
        "gemini-main",
        "gemini-spare",
    ]
    # the commented original is kept beside the rewritten file
    assert list(tmp_path.glob("local.yaml.bak-gemini-*"))
    third = adapter.write_pool_record(tmp_path, "gemini-spare", enable=True)
    assert "disabled_until" not in third
    data = yaml.safe_load((tmp_path / "local.yaml").read_text())
    assert len(data["llm"]["models"]) == 2


# ── eager MCP tool naming, agy models parser, example registry ──


def test_parse_stream_eager_mcp_tool_name() -> None:
    stream = "\n".join(
        [
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 2,
                        "state": "ACTIVE",
                        "step_type": "tool",
                        "tool_name": "mcp_spec-editor_read_element",
                        "tool_info": {
                            "name": "mcp_spec-editor_read_element",
                            "parameters": {"element_id": "MOD-001"},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 2,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "mcp_spec-editor_read_element",
                        "tool_info": {
                            "name": "mcp_spec-editor_read_element",
                            "parameters": {"element_id": "MOD-001"},
                            "output": "Verification token: gem-abc",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "c1",
                        "status": "SUCCESS",
                        "response": "gem-abc\n",
                        "usage": {"input_tokens": 100, "output_tokens": 5},
                    },
                }
            ),
        ]
    )
    result, trace, _ = parse_agy_stream(stream)
    assert result["status"] == "SUCCESS"
    assert trace == [
        {
            "name": "read_element",
            "server": "spec-editor",
            "element_id": "MOD-001",
            "purpose": "MOD-001",
            "result": "ok",
            "output": "Verification token: gem-abc",
        }
    ]


def test_parse_agy_models_skips_spinner() -> None:
    from src.providers.antigravity_cli_provider import parse_agy_models

    tty_raw = (
        "\r⠋ Fetching available models...\r⠙ Fetching available models...\r"
        "gemini-4-neon-high             Gemini 4 Neon (High)\n"
        "gemini-4-neon-medium           Gemini 4 Neon (Medium)\n"
        "claude-opus-5-5-high           Claude Opus 5.5 (High)\n"
    )
    piped_raw = (
        "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        "gemini-4-neon-medium\tGemini 4 Neon (Medium)\n"
        "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
    )
    expected = [
        {"id": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
        {"id": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"},
        {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
    ]
    assert parse_agy_models(tty_raw) == expected
    assert parse_agy_models(piped_raw) == expected


def test_gemini_example_registry_validates() -> None:
    from src.providers.model_registry import load_registry

    root = Path(__file__).resolve().parents[2]
    registry = load_registry(
        root / "data" / "gemini.models.example.yaml", use_cache=False
    )
    ids = {r.id for r in registry.models}
    assert {"gemini-neon", "antigravity-opus"} <= ids


# ── Phase 2 CLI: account login/logout/status/models/probe/setup + menu ──


def test_cli_account_login_and_logout_gemini_never_touch_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner

    from src.cli import commands_chatgpt
    from src.providers.subscriptions import get_subscription_adapter

    def forbidden(*_a, **_k):
        raise AssertionError("ChatGPT OAuth must not run for gemini-subscription")

    monkeypatch.setattr(commands_chatgpt, "login", forbidden)
    monkeypatch.setattr(commands_chatgpt, "logout", forbidden)

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert adapter is not None
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        adapter,
        "run_cli_login",
        lambda *, no_browser=False: seen.append(("login", no_browser)) or 0,
    )
    monkeypatch.setattr(
        adapter,
        "run_cli_logout",
        lambda: seen.append(("logout", False)) or 0,
    )

    runner = CliRunner()
    res_in = runner.invoke(
        commands_chatgpt.account_group,
        ["login", "--provider", GEMINI_SUBSCRIPTION, "--no-browser"],
    )
    assert res_in.exit_code == 0, res_in.output
    assert seen == [("login", True)]

    res_out = runner.invoke(
        commands_chatgpt.account_group, ["logout", "--provider", GEMINI_SUBSCRIPTION]
    )
    assert res_out.exit_code == 0, res_out.output
    assert seen == [("login", True), ("logout", False)]


def test_cli_account_status_models_probe_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from src.cli import commands_chatgpt
    from src.providers.antigravity_adapter import AntigravitySubscriptionAdapter
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    adapter.clear_status_cache()
    (tmp_path / "local.yaml").write_text("llm: {}\n")
    adapter.write_pool_record(tmp_path, "gemini-main", login="u@example.com")

    usage = parse_usage_report((FIXTURES / "usage.json").read_text())
    monkeypatch.setattr(adapter, "cli_status", lambda: (True, "1.5.24"))
    monkeypatch.setattr(adapter, "fetch_usage", lambda: usage)
    monkeypatch.setattr(
        adapter,
        "list_models",
        lambda account_id="default": [
            {"id": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"}
        ],
    )
    monkeypatch.setattr(
        adapter,
        "probe",
        lambda account_id="default", *, model=None, strength="low": {
            "ok": True,
            "model": model,
            "effort": strength,
            "tokens": 100,
        },
    )

    runner = CliRunner()
    st_human = runner.invoke(
        commands_chatgpt.account_group,
        ["status", "--provider", GEMINI_SUBSCRIPTION, "-p", str(tmp_path)],
    )
    assert st_human.exit_code == 0, st_human.output
    assert "Provider: gemini-subscription" in st_human.output
    assert "Status:   connected (cli 1.5.24)" in st_human.output
    assert "Gemini Models:" in st_human.output

    st = runner.invoke(
        commands_chatgpt.account_group,
        ["status", "--provider", GEMINI_SUBSCRIPTION, "-p", str(tmp_path), "--json"],
    )
    assert st.exit_code == 0, st.output
    st_data = json.loads(st.output)
    assert st_data["connected"] is True
    assert st_data["cli"] == "1.5.24"
    assert st_data["active_account"] == "gemini-main"
    assert st_data["quota"][0]["name"] == "Gemini Models"

    md = runner.invoke(
        commands_chatgpt.account_group,
        ["models", "--provider", GEMINI_SUBSCRIPTION],
    )
    assert md.exit_code == 0, md.output
    assert json.loads(md.output)[0]["id"] == "gemini-4-neon-medium"

    pr = runner.invoke(
        commands_chatgpt.account_group,
        [
            "probe",
            "--provider",
            GEMINI_SUBSCRIPTION,
            "--model",
            "gemini-4-neon",
            "--effort",
            "low",
        ],
    )
    assert pr.exit_code == 0, pr.output
    assert json.loads(pr.output) == {
        "ok": True,
        "model": "gemini-4-neon",
        "effort": "low",
        "tokens": 100,
    }


def test_cli_account_setup_gemini_verifies_login_and_parks_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from src.cli import commands_chatgpt
    from src.providers import provider_setup
    from src.providers.antigravity_adapter import (
        PARKED_UNTIL,
        AntigravitySubscriptionAdapter,
    )
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    adapter.clear_status_cache()

    project = tmp_path / "proj"
    project.mkdir()
    (project / "local.yaml").write_text("llm: {}\n")
    home = tmp_path / "se-home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))

    usage = parse_usage_report((FIXTURES / "usage.json").read_text())
    monkeypatch.setattr(adapter, "cli_status", lambda: (True, "1.5.24"))
    monkeypatch.setattr(adapter, "fetch_usage", lambda: usage)
    monkeypatch.setattr(
        provider_setup,
        "probe_account_mcp",
        lambda p, **_kw: {"status": "passed", "reason": ""},
    )

    runner = CliRunner()
    first = runner.invoke(
        commands_chatgpt.account_group,
        ["setup", "gemini-main", "--provider", GEMINI_SUBSCRIPTION, "-p", str(project)],
    )
    assert first.exit_code == 0, first.output
    first_data = json.loads(first.output)
    assert first_data["render_mode"] == "agy_workspace"
    assert first_data["mcp_probe"]["status"] == "passed"
    assert first_data["pool_record"]["account_id"] == "gemini-main"
    assert "parked" not in first_data

    second = runner.invoke(
        commands_chatgpt.account_group,
        [
            "setup",
            "gemini-spare",
            "--provider",
            GEMINI_SUBSCRIPTION,
            "-p",
            str(project),
        ],
    )
    assert second.exit_code == 0, second.output
    second_data = json.loads(second.output)
    assert second_data["parked"] is True
    assert second_data["pool_record"]["disabled_until"] == PARKED_UNTIL


def test_cli_account_setup_gemini_reports_missing_cli_or_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from src.cli import commands_chatgpt
    from src.providers.antigravity_adapter import AntigravitySubscriptionAdapter
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    adapter.clear_status_cache()

    runner = CliRunner()
    monkeypatch.setattr(
        adapter, "cli_status", lambda: (False, "'agy' not found on PATH")
    )
    missing = runner.invoke(
        commands_chatgpt.account_group,
        [
            "setup",
            "gemini-main",
            "--provider",
            GEMINI_SUBSCRIPTION,
            "-p",
            str(tmp_path),
        ],
    )
    assert missing.exit_code != 0
    assert "Antigravity CLI not found" in missing.output

    monkeypatch.setattr(adapter, "cli_status", lambda: (True, "1.5.24"))

    def not_signed_in():
        raise ProviderError(
            ProviderErrorCode.AUTH,
            "authentication required",
            provider=GEMINI_SUBSCRIPTION,
        )

    monkeypatch.setattr(adapter, "fetch_usage", not_signed_in)
    no_auth = runner.invoke(
        commands_chatgpt.account_group,
        [
            "setup",
            "gemini-main",
            "--provider",
            GEMINI_SUBSCRIPTION,
            "-p",
            str(tmp_path),
        ],
    )
    assert no_auth.exit_code != 0
    assert "Not signed in to Antigravity" in no_auth.output
    assert "Run `agy`" in no_auth.output


def test_provider_agnostic_layers_never_hardcode_agy_or_gemini() -> None:
    """Enforce strict architectural layer boundaries in open-source core:
    ``agy``, Antigravity, and ``gemini-subscription`` specifics stay inside
    ``src/providers/antigravity_*`` (plus constants/settings_model/errors/clients),
    never leaking into higher core layers (CLI, settings, factory, setup).
    """
    import re

    root = Path(__file__).resolve().parents[2]
    guarded_files = [
        "src/providers/provider_setup.py",
        "src/providers/factory.py",
        "src/providers/reset_at.py",
        "src/config/settings.py",
        "src/cli/commands_chatgpt.py",
        "src/cli/commands_init.py",
        "src/cli/menu.py",
    ]
    forbidden = re.compile(
        r"\bagy\b|antigravity|gemini-subscription|GEMINI_SUBSCRIPTION|gemini models",
        re.IGNORECASE,
    )
    offences: list[str] = []
    for rel in guarded_files:
        path = root / rel
        if not path.is_file():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = forbidden.search(line)
            if match:
                offences.append(f"{rel}:{lineno}: matched {match.group(0)!r}")
    assert not offences, (
        "Provider specifics leaked outside the provider layer:\n" + "\n".join(offences)
    )


@verifies("COM-196")
def test_arm_model_canonical_registry_id() -> None:
    from src.providers.factory import ProviderDecision
    from src.task_data.task_record import Arm

    decision_with_account_model = ProviderDecision(
        role="tester",
        provider=GEMINI_SUBSCRIPTION,
        model="antigravity-opus",
        provider_model="claude-opus-5-5",
        effort="high",
        account_id="gemini-main",
        account_model="gemini-4-neon",
    )
    fields = decision_with_account_model.journal_fields()
    assert fields["model"] == "antigravity-opus"
    assert fields["arm"] == {
        "account_id": "gemini-main",
        "provider": GEMINI_SUBSCRIPTION,
        "model": "antigravity-opus",
        "effort": "high",
    }
    assert fields["account_model"] == "gemini-4-neon"
    validated_arm = Arm.model_validate(fields["arm"])
    assert validated_arm.model == "antigravity-opus"

    decision_without_account_model = ProviderDecision(
        role="analyst",
        provider=GEMINI_SUBSCRIPTION,
        model="gemini-neon",
        provider_model="gemini-4-neon",
        effort="medium",
        account_id="gemini-main",
    )
    fields_no_acct = decision_without_account_model.journal_fields()
    assert fields_no_acct["arm"]["model"] == "gemini-neon"
    assert "account_model" not in fields_no_acct


@verifies("COM-196")
def test_journal_fields_required_and_rung_reason() -> None:
    from src.providers.factory import (
        DIFFICULTY_START,
        ESCALATED,
        NO_TRIGGER,
        RISK_GATE,
        ROLE_PROFILE,
        RUNG_REASONS,
        VISION_REQUIRED,
        ProviderDecision,
        ProviderDecisionError,
    )

    base = dict(
        role="coder",
        provider=GEMINI_SUBSCRIPTION,
        model="gemini-neon",
        provider_model="gemini-4-neon",
        effort="high",
        account_id="gemini-main",
    )

    expected_rung_reasons = [
        (DIFFICULTY_START, "estimate", 1),
        (ESCALATED, "climbed_after_failure", 2),
        (ROLE_PROFILE, "pinned", 1),
        (NO_TRIGGER, "pinned", 2),
        (RISK_GATE, "pinned", 1),
        (VISION_REQUIRED, "pinned", 1),
    ]
    assert set(RUNG_REASONS) == {"estimate", "climbed_after_failure", "pinned"}

    secret_substrings = (
        "token",
        "secret",
        "api_key",
        "password",
        "credential",
        "config_dir",
        "auth_path",
        "oauth",
    )

    for reason, expected_rung, attempt in expected_rung_reasons:
        decision = ProviderDecision(**base, reason=reason, attempt=attempt)
        fields = decision.journal_fields()
        assert fields["provider"] == GEMINI_SUBSCRIPTION
        assert fields["model"] == "gemini-neon"
        assert fields["effort"] == "high"
        assert fields["account_id"] == "gemini-main"
        assert fields["attempt"] == attempt
        assert fields["rung_reason"] == expected_rung
        assert fields["rung_reason"] in RUNG_REASONS

        all_keys = list(fields.keys()) + list(fields["arm"].keys())
        for key in all_keys:
            lowered = key.lower()
            assert not any(bad in lowered for bad in secret_substrings), (
                f"unexpected credential-like key {key!r} in journal_fields"
            )

    for required_field in ("provider", "model", "effort", "account_id"):
        for bad_value in ("", "   "):
            with pytest.raises(ProviderDecisionError, match=required_field):
                ProviderDecision(**{**base, required_field: bad_value})

    for bad_attempt in (0, -1, True, False, "1"):
        with pytest.raises(ProviderDecisionError, match="attempt"):
            ProviderDecision(**{**base, "attempt": bad_attempt})  # type: ignore[arg-type]

    for bad_reason in ("", "unknown_reason"):
        with pytest.raises(ProviderDecisionError, match="rung_reason"):
            ProviderDecision(**{**base, "reason": bad_reason})


@verifies("COM-196")
def test_journal_fields_route_change_reason() -> None:
    from src.providers.factory import (
        DIFFICULTY_START,
        ESCALATED,
        NO_TRIGGER,
        RISK_GATE,
        ROLE_PROFILE,
        VISION_REQUIRED,
        ProviderDecision,
    )

    base = dict(
        role="coder",
        provider=GEMINI_SUBSCRIPTION,
        model="gemini-neon",
        provider_model="gemini-4-neon",
        effort="high",
        account_id="gemini-main",
    )

    escalated = ProviderDecision(
        **base,
        attempt=2,
        reason=ESCALATED,
        trigger="verification_failed",
        rung_floor=1,
    ).journal_fields()
    assert escalated["route_change_reason"] == ESCALATED
    assert escalated["rung_reason"] == "climbed_after_failure"
    assert escalated["trigger"] == "verification_failed"
    assert escalated["rung_floor"] == 1

    difficulty = ProviderDecision(
        **base,
        reason=DIFFICULTY_START,
        start_rung=1,
        difficulty_band="medium",
        difficulty_score=4,
    ).journal_fields()
    assert difficulty["route_change_reason"] == DIFFICULTY_START
    assert difficulty["rung_reason"] == "estimate"

    risk_gate = ProviderDecision(
        **base,
        reason=RISK_GATE,
        risk_gate="high_risk",
    ).journal_fields()
    assert risk_gate["route_change_reason"] == RISK_GATE
    assert risk_gate["risk_gate"] == "high_risk"
    assert risk_gate["rung_reason"] == "pinned"

    vision = ProviderDecision(
        **base,
        reason=VISION_REQUIRED,
        vision_required=True,
    ).journal_fields()
    assert vision["route_change_reason"] == VISION_REQUIRED
    assert vision["vision_required"] is True
    assert vision["rung_reason"] == "pinned"

    for unchanged_reason in (ROLE_PROFILE, NO_TRIGGER):
        fields = ProviderDecision(**base, reason=unchanged_reason).journal_fields()
        assert "route_change_reason" not in fields
        assert "risk_gate" not in fields
        assert "trigger" not in fields
        assert "vision_required" not in fields
        assert fields["rung_reason"] == "pinned"


def test_cli_account_status_defaults_to_project_provider_and_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """account status without --provider/--account reads llm.provider and active account from project config."""
    from click.testing import CliRunner

    from src.cli import commands_chatgpt
    from src.providers.antigravity_adapter import AntigravitySubscriptionAdapter
    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert isinstance(adapter, AntigravitySubscriptionAdapter)
    adapter.clear_status_cache()
    (tmp_path / "local.yaml").write_text(
        "llm:\n"
        "  provider: gemini-subscription\n"
        "  models:\n"
        "    - account_id: parked-codex\n"
        "      provider: chatgpt-subscription\n"
        "      model: gpt-6.1-sol\n"
        "      disabled_until: '2099-01-01T00:00:00+00:00'\n"
        "    - account_id: my-gemini\n"
        "      provider: gemini-subscription\n"
        "      model: gemini-4-neon\n",
        encoding="utf-8",
    )
    usage = parse_usage_report((FIXTURES / "usage.json").read_text())
    monkeypatch.setattr(adapter, "cli_status", lambda: (True, "1.6.0"))
    monkeypatch.setattr(adapter, "fetch_usage", lambda: usage)

    runner = CliRunner()
    res = runner.invoke(
        commands_chatgpt.account_group,
        ["status", "-p", str(tmp_path), "--json"],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["active_account"] == "my-gemini"
    assert data["connected"] is True
    assert data["quota"][0]["name"] == "Gemini Models"

    # account login clears parked cooldowns for the resolved account.
    limits_file = tmp_path / ".spec-editor" / "provider_account_limits.json"
    limits_file.parent.mkdir(parents=True, exist_ok=True)
    limits_file.write_text(
        json.dumps(
            {
                "my-gemini": "2099-01-01T00:00:00+00:00",
                "my-gemini@coding": "2099-01-01T00:00:00+00:00",
                "other-acct": "2099-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "run_cli_login", lambda *, no_browser=False: 0)
    res_login = runner.invoke(
        commands_chatgpt.account_group,
        ["login", "--provider", GEMINI_SUBSCRIPTION, "-p", str(tmp_path)],
    )
    assert res_login.exit_code == 0, res_login.output
    assert "Cleared 2 parked cooldown(s)" in res_login.output
    remaining = json.loads(limits_file.read_text(encoding="utf-8"))
    assert remaining == {"other-acct": "2099-01-01T00:00:00+00:00"}

    # account status --refresh also clears parked cooldowns and reports them.
    limits_file.write_text(
        json.dumps({"my-gemini": "2099-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    res_ref = runner.invoke(
        commands_chatgpt.account_group,
        ["status", "-p", str(tmp_path), "--refresh"],
    )
    assert res_ref.exit_code == 0, res_ref.output
    assert "Refreshed: cleared 1 parked cooldown(s) for 'my-gemini'" in res_ref.output
    assert json.loads(limits_file.read_text(encoding="utf-8")) == {}

    # Explicit --provider / --account still override the project config.
    seen: list[tuple[str, str]] = []

    class _StubAdapter:
        def status_summary(self, project: str, account: str) -> dict:
            seen.append((project, account))
            return {"account": account, "connected": False}

    monkeypatch.setattr(
        commands_chatgpt,
        "get_subscription_adapter",
        lambda prov: _StubAdapter() if prov == "chatgpt-subscription" else adapter,
    )
    override = runner.invoke(
        commands_chatgpt.account_group,
        [
            "status",
            "-p",
            str(tmp_path),
            "--provider",
            "chatgpt-subscription",
            "--account",
            "custom-alias",
        ],
    )
    assert override.exit_code == 0, override.output
    assert seen == [(str(tmp_path), "custom-alias")]


def test_foreign_global_mcp_servers_are_disabled_and_denied(tmp_path: Path) -> None:
    cfg = tmp_path / "mcp_config.json"
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "spec-editor": {"serverUrl": "http://127.0.0.1:8001/mcp"},
                    "spec-editor-spec-editor2-7c6224": {
                        "serverUrl": "http://127.0.0.1:8088/mcp"
                    },
                    "other-srv": {"command": "other"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert global_mcp_server_names(cfg) == (
        "other-srv",
        "spec-editor-spec-editor2-7c6224",
    )
    assert global_mcp_server_names(tmp_path / "missing.json") == ()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert global_mcp_server_names(bad) == ()

    access = _http_access()
    rendered_cfg = render_mcp_config(
        access, global_servers=("spec-editor-spec-editor2-7c6224", "spec-editor")
    )
    assert rendered_cfg is not None
    assert rendered_cfg["mcpServers"]["spec-editor"]["serverUrl"] == (
        "http://127.0.0.1:8001/mcp"
    )
    assert rendered_cfg["mcpServers"]["spec-editor-spec-editor2-7c6224"] == {
        "disabled": True
    }
    assert render_mcp_config(None, global_servers=("other-srv",)) is None

    perms = render_permissions(
        access, global_servers=("spec-editor-spec-editor2-7c6224", "spec-editor")
    )["permissions"]
    assert perms["allow"] == ["mcp(spec-editor/*)"]
    assert "mcp(spec-editor-spec-editor2-7c6224/*)" in perms["deny"]
    assert "mcp(spec-editor/*)" not in perms["deny"]


async def test_success_with_empty_response_raises_empty_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.providers.errors as errors

    monkeypatch.setattr(errors.asyncio, "sleep", _no_sleep)
    result_path = _result_file(
        tmp_path,
        status="SUCCESS",
        response="",
        finished_reason="canceled",
        usage={"input_tokens": 10, "output_tokens": 0},
    )
    binary = _fake_agy(tmp_path, result_path, exit_code=0)
    provider = _provider(binary, monkeypatch)
    calls = 0
    orig = provider._complete_once

    async def _counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await orig(*args, **kwargs)

    monkeypatch.setattr(provider, "_complete_once", _counting)
    with pytest.raises(ProviderError) as info:
        await provider.complete(_messages())
    assert info.value.code is ProviderErrorCode.EMPTY_RESPONSE
    assert "empty response" in str(info.value)
    assert calls >= 2
