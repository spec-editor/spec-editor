"""Open-source unit tests for AntigravityCodingClient (Phase 4).

Tests permission rendering, spotless MCP config staging/restoration, live
stream-json parsing, CodingRunLimits stop enforcement, API-key stripping,
and error classification — without importing any optional plugin.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from src.agents.constants import GEMINI_SUBSCRIPTION
from src.providers.antigravity_coding_client import (
    AntigravityCodingClient,
    _stage_mcp_config,
    render_coding_permissions,
)
from src.providers.coding_limits import CodingRunLimits, CodingRunStoppedError
from src.providers.errors import ProviderError, ProviderErrorCode
from src.providers.mcp_access import McpAccess
from src.providers.subscriptions import get_subscription_adapter


def _write_fake_agy(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-agy"
    script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_render_coding_permissions_honors_allowed_and_disallowed_tools() -> None:
    access = McpAccess(
        transport="http",
        config={"mcpServers": {"spec-editor": {"url": "http://127.0.0.1:9999/mcp"}}},
        allowed_tools=("read_element",),
        extra_allowed_tools=("Read", "Edit", "Write", "Bash"),
    )
    perms = render_coding_permissions(
        access,
        {
            "allowed_tools": ["Read", "Grep", "Edit", "Write", "Bash", "WebFetch"],
            "disallowed_tools": ["WebFetch", "WebSearch"],
        },
    )
    allow = set(perms["permissions"]["allow"])
    deny = set(perms["permissions"]["deny"])
    assert {
        "mcp(spec-editor/*)",
        "read_file(*)",
        "write_file(*)",
        "command(*)",
    } <= allow
    assert "read_url(*)" not in allow
    assert {"read_url(*)", "execute_url(*)", "download_url(*)"} <= deny

    # Disallowing Bash removes command(*) and explicitly denies it.
    no_bash = render_coding_permissions(
        None,
        {"allowed_tools": ["Read", "Edit", "Bash"], "disallowed_tools": ["Bash"]},
    )
    assert "command(*)" not in no_bash["permissions"]["allow"]
    assert "command(*)" in no_bash["permissions"]["deny"]
    assert "mcp(*)" in no_bash["permissions"]["deny"]

    # Scoped Bash(...) denies must NOT strip command(*) from allow; they become
    # word-prefix command(...) deny rules (Deny > Allow in agy).
    scoped = render_coding_permissions(
        access,
        {
            "allowed_tools": ["Read", "Edit", "Write", "Bash"],
            "disallowed_tools": [
                "Bash(git push*)",
                "Bash(git commit*)",
                "Bash(rm -rf*)",
                "Bash(sudo*)",
                "Agent",
            ],
        },
    )
    assert "command(*)" in scoped["permissions"]["allow"]
    assert "command(*)" not in scoped["permissions"]["deny"]
    assert {
        "command(git push)",
        "command(git commit)",
        "command(rm -rf)",
        "command(sudo)",
    } <= set(scoped["permissions"]["deny"])


def test_stage_mcp_config_restores_repo_on_success_and_error(tmp_path: Path) -> None:
    cfg = {"mcpServers": {"spec-editor": {"serverUrl": "http://127.0.0.1:8000/mcp"}}}

    # Fresh repo: .agents/ created temporarily and removed cleanly afterwards.
    repo = tmp_path / "fresh"
    repo.mkdir()
    with _stage_mcp_config(repo, cfg):
        staged = repo / ".agents" / "mcp_config.json"
        assert staged.is_file()
        assert "spec-editor" in json.loads(staged.read_text())["mcpServers"]
    assert not (repo / ".agents").exists()

    # Existing .agents/mcp_config.json: merged during run, exact bytes restored even on error.
    existing_repo = tmp_path / "existing"
    (existing_repo / ".agents").mkdir(parents=True)
    orig = json.dumps({"mcpServers": {"other": {"command": "foo"}}}, indent=2) + "\n"
    (existing_repo / ".agents" / "mcp_config.json").write_text(orig, encoding="utf-8")
    with pytest.raises(RuntimeError, match="boom"):
        with _stage_mcp_config(existing_repo, cfg):
            merged = json.loads(
                (existing_repo / ".agents" / "mcp_config.json").read_text()
            )
            assert set(merged["mcpServers"]) == {"other", "spec-editor"}
            raise RuntimeError("boom")
    assert (existing_repo / ".agents" / "mcp_config.json").read_text() == orig


@pytest.mark.asyncio
async def test_coding_client_streams_edits_usage_session_and_strips_api_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")

    monkeypatch.setenv("GEMINI_API_KEY", "must-not-leak")
    monkeypatch.setenv("GOOGLE_API_KEY", "must-not-leak-2")

    fake_bin = _write_fake_agy(
        tmp_path,
        """
import json, os, sys
from pathlib import Path

assert "GEMINI_API_KEY" not in os.environ, "GEMINI_API_KEY leaked"
assert "GOOGLE_API_KEY" not in os.environ, "GOOGLE_API_KEY leaked"
assert "--model" in sys.argv and "gemini-4-neon" in sys.argv
assert "--effort" in sys.argv and "medium" in sys.argv
assert "--resume" in sys.argv and "prev-conv" in sys.argv
assert "--disable-slash-commands" in sys.argv

user_msg = json.loads(sys.stdin.readline())
assert user_msg["event"] == "user"

target = Path.cwd() / "calc.py"
target.write_text("def add(a, b): return a + b\\n", encoding="utf-8")

events = [
    {"event": "init", "conversation_id": "conv-42", "init": {"model": "gemini-4-neon"}},
    {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "agent_response"}},
    {
        "event": "step_update",
        "step_update": {
            "step_index": 2,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "edit_file",
            "tool_info": {"name": "edit_file", "parameters": {"Path": str(target)}},
        },
    },
    {
        "event": "step_update",
        "step_update": {
            "step_index": 3,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest"}, "output": "1 passed"},
        },
    },
    {
        "event": "result",
        "result": {
            "conversation_id": "conv-42",
            "status": "SUCCESS",
            "response": "Fixed add() and ran tests.",
            "usage": {"input_tokens": 500, "output_tokens": 80, "cache_read_tokens": 120, "total_tokens": 580},
        },
    },
]
for ev in events:
    print(json.dumps(ev), flush=True)
""",
    )

    spawned: list[int] = []
    exited: list[int] = []
    items: list[dict] = []

    client = AntigravityCodingClient(
        repo,
        account_id="gemini-main",
        binary=str(fake_bin),
        workspace_path=repo,
        on_spawn=lambda p: spawned.append(p.pid),
        on_exit=lambda p: exited.append(p.pid),
        on_item=items.append,
    )
    monkeypatch.setattr(client, "_resolve_mcp_access", lambda: None)

    result = await client.run(
        "Fix calc.py", model="gemini-4-neon", effort="medium", session_id="prev-conv"
    )
    assert result["output"] == "Fixed add() and ran tests."
    assert result["files_changed"] == ["calc.py"]
    assert result["session_id"] == "conv-42"
    assert result["usage"] == {
        "inputTokens": 500,
        "outputTokens": 80,
        "totalTokens": 580,
        "cachedInputTokens": 120,
    }
    assert len(result["tool_trace"]) == 2
    assert spawned and spawned == exited
    assert {"type": "commandExecution"} in items


@pytest.mark.asyncio
async def test_coding_client_stops_on_repeat_loop_and_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    loop_bin = _write_fake_agy(
        tmp_path,
        """
import json, sys, time
sys.stdin.readline()
for idx in range(1, 10):
    print(json.dumps({
        "event": "step_update",
        "step_update": {
            "step_index": idx,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "read_file",
            "tool_info": {"name": "read_file", "parameters": {"Path": "missing.py"}, "error": "not found"},
        },
    }), flush=True)
time.sleep(30)
""",
    )
    limits = CodingRunLimits(
        max_turns=50,
        stall_turns=25,
        stall_turns_before_first_edit=45,
        repeat_limit=3,
        cost_budget_usd=4.0,
        refusals_limit=2,
    )
    client = AntigravityCodingClient(
        repo, binary=str(loop_bin), workspace_path=repo, limits=limits
    )
    monkeypatch.setattr(client, "_resolve_mcp_access", lambda: None)
    with pytest.raises(CodingRunStoppedError) as exc_info:
        await client.run("Fix bug")
    assert exc_info.value.reason == "repeat"

    refuse_bin = _write_fake_agy(
        tmp_path,
        """
import json, sys
sys.stdin.readline()
for idx in range(1, 5):
    print(json.dumps({
        "event": "step_update",
        "step_update": {
            "step_index": idx,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {
                "name": "run_command",
                "parameters": {"CommandLine": f"cmd {idx}"},
                "error": "Tool call denied by permission policy",
            },
        },
    }), flush=True)
""",
    )
    client2 = AntigravityCodingClient(
        repo, binary=str(refuse_bin), workspace_path=repo, limits=limits
    )
    monkeypatch.setattr(client2, "_resolve_mcp_access", lambda: None)
    with pytest.raises(CodingRunStoppedError) as exc_info2:
        await client2.run("Fix bug")
    assert exc_info2.value.reason == "refused"


@pytest.mark.asyncio
async def test_coding_client_classifies_quota_and_auth_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    quota_bin = _write_fake_agy(
        tmp_path,
        """
import json, sys
sys.stdin.readline()
print(json.dumps({
    "event": "result",
    "result": {
        "status": "AGY_ERROR",
        "error": {"message": "RESOURCE_EXHAUSTED: 5-hour quota reached"},
    },
}), flush=True)
sys.exit(1)
""",
    )
    client = AntigravityCodingClient(repo, binary=str(quota_bin), workspace_path=repo)
    monkeypatch.setattr(client, "_resolve_mcp_access", lambda: None)
    with pytest.raises(ProviderError) as err:
        await client.run("Fix")
    assert err.value.code is ProviderErrorCode.QUOTA

    auth_bin = _write_fake_agy(
        tmp_path,
        """
import sys
sys.stdin.readline()
sys.stderr.write("UNAUTHENTICATED: not signed in\\n")
sys.exit(1)
""",
    )
    client2 = AntigravityCodingClient(repo, binary=str(auth_bin), workspace_path=repo)
    monkeypatch.setattr(client2, "_resolve_mcp_access", lambda: None)
    with pytest.raises(ProviderError) as err2:
        await client2.run("Fix")
    assert err2.value.code is ProviderErrorCode.AUTH


def test_adapter_build_coding_client_returns_antigravity_client(tmp_path: Path) -> None:
    adapter = get_subscription_adapter(GEMINI_SUBSCRIPTION)
    assert adapter is not None
    assert adapter.supports_coding is True
    client = adapter.build_coding_client(tmp_path, account_id="gemini-main")
    assert isinstance(client, AntigravityCodingClient)
    assert client.account_id == "gemini-main"
    assert os.fspath(client.workspace_path) == os.fspath(tmp_path.resolve())


def test_build_command_folds_effort_for_gemini_4_carbon(tmp_path: Path) -> None:
    client = AntigravityCodingClient(tmp_path, binary="agy", workspace_path=tmp_path)

    carbon_cmd = client._build_command("gemini-4-carbon", "high", "", {})
    assert carbon_cmd[carbon_cmd.index("--model") + 1] == "gemini-4-carbon-high"
    assert "--effort" not in carbon_cmd

    neon_cmd = client._build_command("gemini-4-neon", "medium", "", {})
    assert neon_cmd[neon_cmd.index("--model") + 1] == "gemini-4-neon"
    assert neon_cmd[neon_cmd.index("--effort") + 1] == "medium"


def test_render_coding_permissions_denies_foreign_global_mcp_servers() -> None:
    access = McpAccess(
        transport="http",
        config={"mcpServers": {"spec-editor": {"url": "http://127.0.0.1:9999/mcp"}}},
        allowed_tools=("read_element",),
        extra_allowed_tools=("Read",),
    )
    perms = render_coding_permissions(
        access,
        {"allowed_tools": ["Read"]},
        global_servers=("spec-editor-spec-editor2-7c6224", "spec-editor"),
    )["permissions"]
    assert "mcp(spec-editor/*)" in perms["allow"]
    assert "mcp(spec-editor-spec-editor2-7c6224/*)" in perms["deny"]
    assert "mcp(spec-editor/*)" not in perms["deny"]

    no_mcp = render_coding_permissions(
        None,
        {"allowed_tools": ["Read"]},
        global_servers=("spec-editor-spec-editor2-7c6224",),
    )["permissions"]
    assert "mcp(*)" in no_mcp["deny"]
    assert "mcp(spec-editor-spec-editor2-7c6224/*)" not in no_mcp["deny"]
