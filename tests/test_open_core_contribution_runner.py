"""Comprehensive deterministic acceptance tests for COM-2989 open-core contribution runner."""

from __future__ import annotations

import asyncio
import json
import shlex
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from src.agents.contribution_runner import (
    PLUGIN_ID,
    REASON_ALLOWED_HOURS_LIMIT,
    REASON_CPU_LIMIT,
    REASON_DISK_LIMIT,
    REASON_USAGE_WINDOW_LIMIT,
    MemberContributionLimits,
    NonQueueContributionTaskError,
    ResourceSnapshot,
    attach_open_core_runner_plugin,
    build_isolated_runner_env,
    discover_open_core_runner_plugin,
    enforce_member_limits,
    is_within_allowed_hours,
    resolve_runner_toolset,
    run_open_core_contribution_task,
    validate_contribution_queue_task,
)
from src.hooks import PluginProfile
from src.providers.coder_tool_policy import (
    APPROVED_CODER_TOOLSET,
    NON_INTERACTIVE_UNSAFE_TOOLS,
    UnsafeCoderToolError,
)
from src.providers.coding_limits import CodingRunStoppedError
from src.tracing import implements_module, verifies

implements_module("COM-2989")


def _create_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@example.org"], cwd=path, check=True
    )
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=path, check=True)
    (path / "greeter.py").write_text(
        "def greet(name: str) -> str:\n    return ''\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "greeter.py"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "seed"], cwd=path, check=True)
    return path


def _create_noop_claude(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    binary = bin_dir / "claude"
    binary.write_text(
        f"""#!{sys.executable}
import json
import sys

_ = sys.stdin.read()
print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "left unchanged",
    "usage": {{"input_tokens": 25, "output_tokens": 10}},
}}), flush=True)
""",
        encoding="utf-8",
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return binary


class _StaticTokenSource:
    def access_token(self) -> str:
        return "test-token"


@verifies("COM-2989")
def test_attachable_plugin_discovery_without_commercial_runtime(tmp_path: Path) -> None:
    plugins_root = tmp_path / "plugins"
    plugin_file = attach_open_core_runner_plugin(plugins_root)
    assert plugin_file.is_file()

    profile = PluginProfile(
        name="isolated-free",
        default_enabled=False,
        overrides={PLUGIN_ID: True},
    )
    found = discover_open_core_runner_plugin(plugins_root, profile=profile)
    assert found is not None
    origin, plugin = found
    assert origin.plugin_id == PLUGIN_ID
    assert origin.source == "directory"
    caps = plugin.capabilities()
    assert caps["name"] == PLUGIN_ID
    assert caps["free_version"] is True
    assert "worker_start" not in plugin.register_system_commands()


@verifies("COM-2989")
def test_queue_validation_and_coder_tool_policy_enforcement(tmp_path: Path) -> None:
    queue_file = tmp_path / "contribution-queue.json"
    check_cmd = f'{shlex.quote(sys.executable)} -c "assert 1 == 1"'
    queue_file.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "Q-1",
                        "kind": "bugfix",
                        "title": "Fix greeter",
                        "approved": True,
                        "acceptance": [check_cmd],
                    },
                    {
                        "id": "Q-UNAPPROVED",
                        "kind": "bugfix",
                        "title": "Draft",
                        "approved": False,
                        "acceptance": [check_cmd],
                    },
                    {
                        "id": "Q-NO-CHECKS",
                        "kind": "docs",
                        "title": "No checks",
                        "approved": True,
                        "acceptance": [],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    approved = validate_contribution_queue_task({"id": "Q-1"}, queue_path=queue_file)
    assert approved.task_id == "Q-1"
    assert approved.acceptance_commands == (check_cmd,)

    for invalid in (
        {"id": "Q-MISSING"},
        {"id": "Q-UNAPPROVED"},
        {"id": "Q-NO-CHECKS"},
        {"id": "Q-1", "from_queue": False},
        {"id": "Q-1", "target_repo": "plugin"},
    ):
        with pytest.raises(NonQueueContributionTaskError):
            validate_contribution_queue_task(invalid, queue_path=queue_file)

    assert resolve_runner_toolset() == APPROVED_CODER_TOOLSET
    for unsafe in NON_INTERACTIVE_UNSAFE_TOOLS:
        with pytest.raises(UnsafeCoderToolError):
            resolve_runner_toolset(["Read", unsafe])


@verifies("COM-2989")
def test_allowed_hours_and_mid_run_limit_stop_and_failing_checks(
    tmp_path: Path,
) -> None:
    assert is_within_allowed_hours(
        "22:00-06:00", datetime(2026, 12, 15, 23, 30, tzinfo=UTC)
    )
    assert is_within_allowed_hours(
        "22:00-06:00", datetime(2026, 12, 15, 5, 59, tzinfo=UTC)
    )
    assert not is_within_allowed_hours(
        "22:00-06:00", datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    )
    assert is_within_allowed_hours(
        "09:00-17:00", datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    )
    assert not is_within_allowed_hours(
        "09:00-17:00", datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
    )

    limits = MemberContributionLimits(
        cpu_share_pct=30.0,
        disk_space_gb=4.0,
        usage_window_share_pct=15.0,
        allowed_hours="00:00-08:00",
    )
    ok_time = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)

    with pytest.raises(CodingRunStoppedError) as disk_err:
        enforce_member_limits(
            limits,
            ResourceSnapshot(
                cpu_percent=5.0,
                disk_free_gb=1.2,
                usage_window_used_pct=2.0,
                now=ok_time,
            ),
        )
    assert disk_err.value.reason == REASON_DISK_LIMIT

    with pytest.raises(CodingRunStoppedError) as cpu_err:
        enforce_member_limits(
            limits,
            ResourceSnapshot(
                cpu_percent=30.0,
                disk_used_gb=0.1,
                usage_window_used_pct=2.0,
                now=ok_time,
            ),
        )
    assert cpu_err.value.reason == REASON_CPU_LIMIT

    with pytest.raises(CodingRunStoppedError) as win_err:
        enforce_member_limits(
            limits,
            ResourceSnapshot(
                cpu_percent=5.0,
                disk_used_gb=0.1,
                usage_window_used_pct=16.0,
                now=ok_time,
            ),
        )
    assert win_err.value.reason == REASON_USAGE_WINDOW_LIMIT

    with pytest.raises(CodingRunStoppedError) as hrs_err:
        enforce_member_limits(
            limits,
            ResourceSnapshot(
                cpu_percent=5.0,
                disk_used_gb=0.1,
                usage_window_used_pct=2.0,
                now=datetime(2026, 12, 15, 11, 0, tzinfo=UTC),
            ),
        )
    assert hrs_err.value.reason == REASON_ALLOWED_HOURS_LIMIT

    # Failing acceptance check reports status="checks_failed".
    repo = _create_git_repo(tmp_path / "repo")
    noop_claude = _create_noop_claude(tmp_path / "bin")
    failing_check = (
        f"{shlex.quote(sys.executable)} -c "
        f"\"import greeter; assert greeter.greet('Ada') == 'Hello, Ada'\""
    )
    queue = [
        {
            "id": "Q-GREET",
            "kind": "feature",
            "title": "Implement greet(name)",
            "approved": True,
            "acceptance": [failing_check],
        }
    ]
    failed_res = asyncio.run(
        run_open_core_contribution_task(
            {"id": "Q-GREET"},
            public_repo_path=repo,
            queue_tasks=queue,
            provider_name="claude-code",
            claude_binary=str(noop_claude),
            limits=limits,
            workspace_root=tmp_path / "runs",
            clock=lambda: ok_time,
            runtime_present=lambda: False,
        )
    )
    assert failed_res.status == "checks_failed"
    assert failed_res.checks_passed is False
    assert len(failed_res.check_results) == 1
    assert failed_res.check_results[0].passed is False

    # Mid-run limit breach on turn 2 of ChatGPTSubscriptionProvider stops immediately.
    probe_calls = 0

    def _escalating_probe(_ws: Path | None) -> ResourceSnapshot:
        nonlocal probe_calls
        probe_calls += 1
        window_pct = 5.0 if probe_calls < 4 else 15.5
        return ResourceSnapshot(
            cpu_percent=10.0,
            disk_used_gb=0.05,
            usage_window_used_pct=window_pct,
            now=ok_time,
        )

    def _chatgpt_two_turn(_req: httpx.Request) -> httpx.Response:
        event = {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "Read",
                        "arguments": json.dumps({"path": "greeter.py"}),
                    }
                ],
                "usage": {"input_tokens": 30, "output_tokens": 15, "total_tokens": 45},
            },
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(event)}\n\n".encode(),
        )

    with pytest.raises(CodingRunStoppedError) as raised_stop:
        asyncio.run(
            run_open_core_contribution_task(
                {"id": "Q-GREET"},
                public_repo_path=repo,
                queue_tasks=queue,
                provider_name="chatgpt-subscription",
                chatgpt_token_source=_StaticTokenSource(),
                chatgpt_transport=httpx.MockTransport(_chatgpt_two_turn),
                limits=limits,
                workspace_root=tmp_path / "runs",
                clock=lambda: ok_time,
                resource_probe=_escalating_probe,
                runtime_present=lambda: False,
                raise_on_stop=True,
            )
        )
    assert raised_stop.value.reason == REASON_USAGE_WINDOW_LIMIT


@verifies("COM-2989")
def test_isolated_env_and_member_project_boundary(tmp_path: Path) -> None:
    isolated_home = tmp_path / "iso-home"
    dirty_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/Users/member",
        "SPEC_EDITOR_HOME": "/Users/member/.spec-editor",
        "SPEC_EDITOR_PROJECT": "/Users/member/private-project",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "OPENAI_API_KEY": "sk-openai-secret",
        "CLAUDE_CONFIG_DIR": "/Users/member/.claude",
        "GITHUB_TOKEN": "ghp_secret",
        "SSH_AUTH_SOCK": "/tmp/member-ssh.sock",
    }
    clean_env = build_isolated_runner_env(isolated_home, base_env=dirty_env)
    assert Path(clean_env["HOME"]).resolve() == isolated_home.resolve()
    assert clean_env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert clean_env["SPEC_EDITOR_PLUGINS_PATH"] == ""
    for forbidden in (
        "SPEC_EDITOR_HOME",
        "SPEC_EDITOR_PROJECT",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "CLAUDE_CONFIG_DIR",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
    ):
        assert forbidden not in clean_env

    # Refuses cloning a member project path as the public repository.
    member_repo = _create_git_repo(tmp_path / "member-project")
    check_cmd = f'{shlex.quote(sys.executable)} -c "assert True"'
    with pytest.raises(PermissionError):
        asyncio.run(
            run_open_core_contribution_task(
                {"id": "Q-ISO", "approved": True, "acceptance": [check_cmd]},
                public_repo_path=member_repo,
                member_project_path=member_repo,
                workspace_root=tmp_path / "runs",
                runtime_present=lambda: False,
            )
        )
