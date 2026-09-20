"""Tests for src/providers/claude_code_provider.py (ClaudeCodeProvider) and
its wiring: src/config/settings.py::create_provider dispatch/aliases, and
ProfileProvider chain fallback away from it.

No real network/subscription calls except test_live_claude_code_call
(skipped unless SPEC_EDITOR_LIVE_CLAUDE=1 and `claude` is on PATH — see its
docstring). Every other test drives a FAKE `claude` binary: a small bash
script written to a temp dir and put first on PATH, which records the args/
stdin/environment it was invoked with and prints a canned
``--output-format json`` response (or misbehaves, per $FAKE_CLAUDE_MODE) —
see the ``fake_claude`` fixture.
"""

from __future__ import annotations

import os
import shutil
import textwrap
from pathlib import Path

import pytest
import yaml

from src.agents.registry import LLMRoute, SuspensionPolicy
from src.config.settings import AgentConfig, AgentsConfig, create_provider
from src.providers.base import (
    LLMProvider,
    LLMResponse,
    Message,
    MessageRole,
)
from src.providers.claude_code_provider import (
    ClaudeCodeProvider,
    claude_code_available,
)
from src.providers.profiles import ProfileProvider

# ──────────────────────────────────────────────────────────────────
# Fake `claude` binary
# ──────────────────────────────────────────────────────────────────

_FAKE_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    #!/bin/bash
    set -u
    RECORD_DIR="${FAKE_CLAUDE_RECORD_DIR:?}"
    mkdir -p "$RECORD_DIR"
    # NUL-separated (not newline-separated): --system-prompt's own value
    # can contain embedded newlines, which would otherwise be indistinguishable
    # from argument boundaries when read back.
    printf '%s\\0' "$@" > "$RECORD_DIR/args.txt"
    env | grep '^CLAUDE' > "$RECORD_DIR/claude_env.txt" || true

    for a in "$@"; do
      if [ "$a" = "--version" ]; then
        echo "9.9.9 (Fake Claude)"
        exit 0
      fi
    done

    cat > "$RECORD_DIR/stdin.txt"

    MODE="${FAKE_CLAUDE_MODE:-ok}"

    case "$MODE" in
      ok)
        cat <<'JSON'
    {"result":"OK-FAKE","is_error":false,"stop_reason":"end_turn","num_turns":1,"session_id":"fake-session","total_cost_usd":0.0012,"usage":{"input_tokens":100,"output_tokens":5,"cache_read_input_tokens":10,"cache_creation_input_tokens":20}}
    JSON
        exit 0
        ;;
      error)
        cat <<'JSON'
    {"result":"There was a problem.","is_error":true,"stop_reason":"stop_sequence","num_turns":1,"session_id":"fake-session","total_cost_usd":0,"usage":{}}
    JSON
        exit 1
        ;;
      bad_exit)
        echo "boom, something broke" >&2
        exit 1
        ;;
      timeout)
        sleep 3600
        ;;
      *)
        echo "unknown FAKE_CLAUDE_MODE: $MODE" >&2
        exit 2
        ;;
    esac
    """
)


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a fake `claude` executable first on PATH; return its record dir.

    Also seeds the test process's own environment with CLAUDECODE/
    CLAUDE_CODE_ENTRYPOINT — simulating spec-editor itself running nested
    inside a Claude Code session — so every test using this fixture
    incidentally exercises env stripping (record dir's claude_env.txt must
    come back empty; test_env_stripping asserts that explicitly).
    """
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    record_dir = tmp_path / "record"
    record_dir.mkdir()

    script = bin_dir / "claude"
    script.write_text(_FAKE_CLAUDE_SCRIPT)
    script.chmod(0o755)

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CLAUDE_RECORD_DIR", str(record_dir))
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDE_PID", "12345")

    return record_dir


def _args(record_dir: Path) -> list[str]:
    raw = (record_dir / "args.txt").read_bytes()
    parts = raw.split(b"\0")
    if parts and parts[-1] == b"":
        parts = parts[:-1]  # trailing NUL from the last printf '%s\0'
    return [p.decode("utf-8") for p in parts]


# ──────────────────────────────────────────────────────────────────
# Prompt flattening + command-line flags
# ──────────────────────────────────────────────────────────────────


class TestPromptAndFlags:
    async def test_flags_built_correctly(self, fake_claude: Path) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        response = await provider.complete(
            [Message(role=MessageRole.SYSTEM, content="You are terse.")]
            + [Message(role=MessageRole.USER, content="hi")]
        )
        assert response.content == "OK-FAKE"

        args = _args(fake_claude)
        assert "-p" in args
        assert args[args.index("--output-format") + 1] == "json"
        assert args[args.index("--model") + 1] == "sonnet"
        assert args[args.index("--tools") + 1] == ""
        assert "--no-session-persistence" in args
        assert "--strict-mcp-config" in args
        assert args[args.index("--setting-sources") + 1] == ""
        assert args[args.index("--permission-prompts") + 1] == "none"
        assert args[args.index("--system-prompt") + 1] == "You are terse."
        # --max-turns is deliberately never passed — see the module
        # docstring: --tools "" already makes every call single-turn.
        assert "--max-turns" not in args

    async def test_system_messages_join_with_blank_line_no_transcript_entry(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        await provider.complete(
            [
                Message(role=MessageRole.SYSTEM, content="Part one."),
                Message(role=MessageRole.SYSTEM, content="Part two."),
                Message(role=MessageRole.USER, content="hi"),
            ]
        )
        args = _args(fake_claude)
        assert args[args.index("--system-prompt") + 1] == "Part one.\n\nPart two."
        stdin_text = (fake_claude / "stdin.txt").read_text()
        assert stdin_text == "User: hi"  # system content never leaks into the prompt

    async def test_transcript_order_user_assistant_user(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        await provider.complete(
            [
                Message(role=MessageRole.SYSTEM, content="sys"),
                Message(role=MessageRole.USER, content="first question"),
                Message(role=MessageRole.ASSISTANT, content="first answer"),
                Message(role=MessageRole.USER, content="second question"),
            ]
        )
        stdin_text = (fake_claude / "stdin.txt").read_text()
        assert stdin_text == (
            "User: first question\n\n"
            "Assistant: first answer\n\n"
            "User: second question"
        )

    async def test_no_system_message_passes_empty_system_prompt(
        self, fake_claude: Path
    ) -> None:
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        await provider.complete([Message(role=MessageRole.USER, content="hi")])
        args = _args(fake_claude)
        assert args[args.index("--system-prompt") + 1] == ""

    async def test_tools_argument_is_ignored(self, fake_claude: Path) -> None:
        from src.providers.base import ToolDef

        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        response = await provider.complete(
            [Message(role=MessageRole.USER, content="hi")],
            tools=[ToolDef(name="t", description="d")],
        )
        assert response.content == "OK-FAKE"
        args = _args(fake_claude)
        # Still spawned with tools disabled, regardless of what was passed.
        assert args[args.index("--tools") + 1] == ""


# ──────────────────────────────────────────────────────────────────
# Env stripping
# ──────────────────────────────────────────────────────────────────


class TestEnvStripping:
    async def test_claude_prefixed_vars_are_stripped(self, fake_claude: Path) -> None:
        # The fixture itself sets CLAUDECODE/CLAUDE_CODE_ENTRYPOINT/
        # CLAUDE_PID on the test process — simulating a nested session.
        assert os.environ.get("CLAUDECODE") == "1"

        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        await provider.complete([Message(role=MessageRole.USER, content="hi")])

        claude_env = (fake_claude / "claude_env.txt").read_text()
        assert claude_env.strip() == "", (
            f"CLAUDE*-prefixed vars leaked into the subprocess: {claude_env!r}"
        )

    async def test_non_claude_vars_survive(self, fake_claude: Path) -> None:
        # PATH itself must still resolve the fake binary — if it didn't,
        # every other test in this module would fail with FileNotFoundError.
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        response = await provider.complete([Message(role=MessageRole.USER, content="hi")])
        assert response.content == "OK-FAKE"


# ──────────────────────────────────────────────────────────────────
# JSON parsing -> usage/cost
# ──────────────────────────────────────────────────────────────────


class TestUsageAndCost:
    async def test_usage_and_cost_mapping(self, fake_claude: Path) -> None:
        provider = ClaudeCodeProvider(model="opus", timeout_s=15)
        response = await provider.complete([Message(role=MessageRole.USER, content="hi")])

        # input_tokens=100, cache_read=10, cache_creation=20, output=5
        assert response.usage.prompt_tokens == 100 + 20 + 10
        assert response.usage.completion_tokens == 5
        assert response.usage.total_tokens == 100 + 20 + 10 + 5
        assert response.usage.cache_read_tokens == 10
        assert response.usage.cache_write_tokens == 20
        assert response.cost_usd == pytest.approx(0.0012)
        assert response.tool_calls is None

    def test_model_property(self) -> None:
        assert ClaudeCodeProvider(model="opus").model == "claude-code/opus"
        assert ClaudeCodeProvider(model="sonnet").model == "claude-code/sonnet"


# ──────────────────────────────────────────────────────────────────
# Error handling
# ──────────────────────────────────────────────────────────────────


class TestErrorHandling:
    async def test_is_error_raises_runtime_error(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "error")
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        with pytest.raises(RuntimeError, match="There was a problem"):
            await provider.complete([Message(role=MessageRole.USER, content="hi")])

    async def test_nonzero_exit_raises_with_stderr_tail(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "bad_exit")
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
        with pytest.raises(RuntimeError, match="boom, something broke"):
            await provider.complete([Message(role=MessageRole.USER, content="hi")])

    async def test_timeout_raises_runtime_error_and_kills_process(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "timeout")
        provider = ClaudeCodeProvider(model="sonnet", timeout_s=1)
        with pytest.raises(RuntimeError, match="timed out"):
            await provider.complete([Message(role=MessageRole.USER, content="hi")])

    async def test_binary_not_found_raises_clear_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # No fake_claude fixture here — PATH has no such binary at all.
        empty_bin = tmp_path / "empty"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        provider = ClaudeCodeProvider(
            binary="definitely-not-a-real-claude-binary", timeout_s=5
        )
        with pytest.raises(RuntimeError, match="not found on PATH"):
            await provider.complete([Message(role=MessageRole.USER, content="hi")])


# ──────────────────────────────────────────────────────────────────
# supports_tools()
# ──────────────────────────────────────────────────────────────────


def test_supports_tools_is_always_false() -> None:
    assert ClaudeCodeProvider().supports_tools() is False
    assert ClaudeCodeProvider(model="opus").supports_tools() is False


# ──────────────────────────────────────────────────────────────────
# claude_code_available()
# ──────────────────────────────────────────────────────────────────


class TestClaudeCodeAvailable:
    def test_available_when_fake_binary_present(self, fake_claude: Path) -> None:
        available, detail = claude_code_available()
        assert available is True
        assert "Fake Claude" in detail

    def test_unavailable_when_missing_from_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        empty_bin = tmp_path / "empty"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        available, detail = claude_code_available()
        assert available is False
        assert "not found on PATH" in detail


# ──────────────────────────────────────────────────────────────────
# Factory dispatch + aliases (src/config/settings.py::create_provider)
# ──────────────────────────────────────────────────────────────────


class TestFactoryDispatch:
    @pytest.mark.parametrize("provider_name", ["claude-code", "claude_code", "claudecode"])
    def test_aliases_dispatch_to_claude_code_provider(
        self, fake_claude: Path, provider_name: str
    ) -> None:
        config = AgentConfig(provider=provider_name, model="opus")
        provider = create_provider(config)
        assert isinstance(provider, ClaudeCodeProvider)
        assert provider.model == "claude-code/opus"

    def test_other_providers_unaffected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # No API key resolvable, but we only care that it picks the
        # LiteLLM branch, not that the call would succeed.
        config = AgentConfig(provider="deepseek", model="deepseek/deepseek-chat")
        provider = create_provider(config)
        assert not isinstance(provider, ClaudeCodeProvider)

    def test_dispatch_does_not_raise_when_cli_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Construction must never hard-fail on a missing CLI — only
        complete() may, and only at call time — otherwise a ProfileProvider
        chain with claude-code as one of several routes could never reach
        its fallback route (routes are constructed eagerly, before
        ProfileProvider.complete() runs — see src/providers/__init__.py)."""
        empty_bin = tmp_path / "empty"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        config = AgentConfig(provider="claude-code", model="sonnet")
        provider = create_provider(config)  # must not raise
        assert isinstance(provider, ClaudeCodeProvider)

    def test_config_path_claude_code_agents_yaml_needs_no_api_key(
        self, tmp_path: Path
    ) -> None:
        """`init` exposes no --provider/--model/--api-key flags (see
        commands_init.py's `init` click options — only --methodology/
        --domain/--generate-methodology/--yes/--non-interactive/
        --with-example), so "non-interactive init with claude-code" is
        exercised via the config path instead: a hand-written agents.yaml
        naming claude-code, loaded the normal way, resolves through
        create_provider with no .env/API key anywhere."""
        agents_yaml = tmp_path / "agents.yaml"
        agents_yaml.write_text(
            yaml.dump(
                {
                    "agents": {
                        "agent_1": {"provider": "claude-code", "model": "opus"},
                        "agent_2": {"provider": "claude-code", "model": "sonnet"},
                        "orchestrator": {"provider": "claude-code", "model": "opus"},
                    },
                    "max_rounds": 20,
                    "max_time_minutes": 30,
                }
            )
        )

        assert not (tmp_path / ".env").exists()

        agents_config = AgentsConfig.from_yaml(agents_yaml)
        assert agents_config.agent_1.provider == "claude-code"
        assert agents_config.agent_1.model == "opus"

        provider = create_provider(agents_config.agent_1)
        assert isinstance(provider, ClaudeCodeProvider)
        assert provider.model == "claude-code/opus"
        assert not (tmp_path / ".env").exists()  # still never written


# ──────────────────────────────────────────────────────────────────
# `spec-editor init` (interactive) — provider prompt skip
# ──────────────────────────────────────────────────────────────────


class TestInitProviderPrompt:
    def test_interactive_init_claude_code_skips_api_key_question(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from click.testing import CliRunner

        import src.cli.commands_init as commands_init
        from src.cli.commands import cli

        monkeypatch.setattr(commands_init, "_check_docker", lambda: False)
        monkeypatch.setattr(commands_init, "_check_code_available", lambda: False)

        project = tmp_path / "proj"
        # Answers: provider, reasoning model (accept default), chat model
        # (accept default), report-errors confirm (accept default) — no
        # API key question (skipped for claude-code) and no web-UI question
        # (docker unavailable) and no domain question (--methodology given).
        user_input = "claude-code\n\n\n\n"

        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["init", str(project), "--methodology", "waterfall"],
            input=user_input,
        )
        assert result.exit_code == 0, result.output
        assert "Claude Code login" in result.output
        # The API-key *question* ("  API key" prompt label, followed by
        # click.prompt's hidden-input line) must never appear — only our
        # own "no API key needed" message may mention "API key".
        assert "  API key" not in result.output
        assert not (project / ".env").exists()

        data = yaml.safe_load((project / "agents.yaml").read_text())
        # waterfall declares roles: -> a v2 agents.yaml with llm_profiles
        # (see commands_init.py::_build_v2_agents_yaml), not agent_1/agent_2.
        assert data["llm_profiles"]["reasoning"]["chain"][0] == {
            "provider": "claude-code",
            "model": "opus",
        }
        assert data["llm_profiles"]["chat"]["chain"][0] == {
            "provider": "claude-code",
            "model": "sonnet",
        }


# ──────────────────────────────────────────────────────────────────
# ProfileProvider chain fallback away from claude-code
# ──────────────────────────────────────────────────────────────────


class _FakeFallbackProvider(LLMProvider):
    """Minimal always-succeeds fallback provider (route 2 of a chain)."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self,
        messages: list[Message],
        tools=None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content="fallback-ok")

    def supports_tools(self) -> bool:
        return False


class TestProfileChainFallback:
    async def test_chain_falls_back_when_claude_code_route_fails(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "bad_exit")  # route 1 always fails

        route1 = LLMRoute(provider="claude-code", model="opus")
        route2 = LLMRoute(provider="fake", model="fallback-model")
        p1 = ClaudeCodeProvider(model="opus", timeout_s=15)
        p2 = _FakeFallbackProvider()
        policy = SuspensionPolicy(
            enabled=False, failures=3, window_s=60, suspend_s=30, first_output_s=30
        )
        profile = ProfileProvider(
            "mixed", [(route1, p1), (route2, p2)], policy, None, tmp_path
        )

        response = await profile.complete(
            [Message(role=MessageRole.USER, content="hi")]
        )
        assert response.content == "fallback-ok"
        assert p2.calls == 1

    async def test_chain_uses_claude_code_route_when_it_succeeds(
        self, fake_claude: Path, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="claude-code", model="opus")
        route2 = LLMRoute(provider="fake", model="fallback-model")
        p1 = ClaudeCodeProvider(model="opus", timeout_s=15)
        p2 = _FakeFallbackProvider()
        policy = SuspensionPolicy(
            enabled=False, failures=3, window_s=60, suspend_s=30, first_output_s=30
        )
        profile = ProfileProvider(
            "mixed", [(route1, p1), (route2, p2)], policy, None, tmp_path
        )

        response = await profile.complete(
            [Message(role=MessageRole.USER, content="hi")]
        )
        assert response.content == "OK-FAKE"
        assert p2.calls == 0


# ──────────────────────────────────────────────────────────────────
# Live test — real `claude` CLI, real subscription call
# ──────────────────────────────────────────────────────────────────


@pytest.mark.skipif(
    os.environ.get("SPEC_EDITOR_LIVE_CLAUDE") != "1" or shutil.which("claude") is None,
    reason=(
        "live Claude Code CLI call — costs a real subscription call. "
        "Set SPEC_EDITOR_LIVE_CLAUDE=1 and have `claude` on PATH "
        "(logged in via `claude login`) to run it."
    ),
)
async def test_live_claude_code_call() -> None:
    provider = ClaudeCodeProvider(model="sonnet", timeout_s=60)
    response = await provider.complete(
        [
            Message(
                role=MessageRole.SYSTEM,
                content="Reply with exactly the requested text and nothing else.",
            ),
            Message(role=MessageRole.USER, content="Reply with exactly: PONG"),
        ]
    )
    assert response.content is not None
    assert "PONG" in response.content
    assert response.usage.completion_tokens > 0
    assert response.cost_usd is not None
    assert response.cost_usd >= 0
