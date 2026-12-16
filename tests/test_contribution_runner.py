"""Acceptance tests for the open-core attachable contribution runner (COM-2989)."""

from __future__ import annotations

import asyncio
import json
import shlex
import stat
import subprocess
import sys
import textwrap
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
    discover_open_core_runner_plugin,
    resolve_runner_toolset,
    run_open_core_contribution_task,
)
from src.cli.commands_agents import agent_runtime_present
from src.hooks import PluginProfile, get_plugin_origins
from src.providers.coder_tool_policy import (
    NON_INTERACTIVE_UNSAFE_TOOLS,
    UnsafeCoderToolError,
)
from src.providers.coding_limits import CodingRunStoppedError
from src.tracing import implements_module, verifies

implements_module("COM-2989")

REPO_ROOT = Path(__file__).resolve().parent.parent


def _init_public_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "config", "user.email", "maintainer@example.org"],
        cwd=repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Maintainer"],
        cwd=repo_dir,
        check=True,
    )
    (repo_dir / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return 0\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "calc.py"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_dir, check=True)
    return repo_dir


def _make_fake_claude_binary(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "claude"
    code = f"""#!{sys.executable}
import json
import os
import pathlib
import sys

prompt = sys.stdin.read()
cwd = pathlib.Path.cwd()
target = cwd / "calc.py"
if target.is_file():
    target.write_text("def add(a: int, b: int) -> int:\\n    return a + b\\n", encoding="utf-8")

report = {{
    "cwd": str(cwd.resolve()),
    "home": os.environ.get("HOME", ""),
    "argv": sys.argv[1:],
    "has_anthropic_key": "ANTHROPIC_API_KEY" in os.environ,
    "has_openai_key": "OPENAI_API_KEY" in os.environ,
    "has_member_project": "SPEC_EDITOR_PROJECT" in os.environ,
    "has_member_home": "SPEC_EDITOR_HOME" in os.environ,
    "has_github_token": "GITHUB_TOKEN" in os.environ,
    "prompt": prompt,
}}
event = {{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": json.dumps(report),
    "usage": {{"input_tokens": 110, "output_tokens": 40}},
}}
print(json.dumps(event), flush=True)
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class _MemoryChatGPTTokenSource:
    def access_token(self) -> str:
        return "isolated-test-subscription-token"


def _make_chatgpt_mock_transport(
    observed_payloads: list[dict],
) -> httpx.AsyncBaseTransport:
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        payload = json.loads(request.content.decode("utf-8"))
        observed_payloads.append(payload)
        if call_count == 1:
            event = {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {
                            "type": "function_call",
                            "call_id": "call_write_1",
                            "name": "Write",
                            "arguments": json.dumps(
                                {
                                    "path": "calc.py",
                                    "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                                }
                            ),
                        }
                    ],
                    "usage": {
                        "input_tokens": 80,
                        "output_tokens": 30,
                        "total_tokens": 110,
                    },
                },
            }
        else:
            event = {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": "Implemented add(a, b).",
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 90,
                        "output_tokens": 20,
                        "total_tokens": 110,
                    },
                },
            }
        sse_body = f"data: {json.dumps(event)}\n\n"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )

    return httpx.MockTransport(_handler)


@verifies("COM-2989")
def test_open_core_runner_isolation_checks_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Attachable open-core plugin loads via _discover_dev_plugins without the commercial plugin.
    shipped_plugins_dir = REPO_ROOT / "plugins"
    if (shipped_plugins_dir / PLUGIN_ID / "plugin.py").is_file():
        plugins_dir = shipped_plugins_dir
    else:
        plugins_dir = tmp_path / "attached-plugins"
        attach_open_core_runner_plugin(plugins_dir)

    free_profile_path = tmp_path / "free-contribution-profile.yaml"
    free_profile_path.write_text(
        textwrap.dedent(
            f"""\
            name: free-contribution
            default: off
            defaults:
              builtin: on
              entry_point: off
              directory: off
            plugins:
              {PLUGIN_ID}: on
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(plugins_dir))
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", str(free_profile_path))

    assert agent_runtime_present() is False
    origin_ids = {origin.plugin_id for origin in get_plugin_origins()}
    assert PLUGIN_ID in origin_ids

    discovered = discover_open_core_runner_plugin(
        plugins_dir,
        profile=PluginProfile(
            name="free-only",
            default_enabled=False,
            overrides={PLUGIN_ID: True},
        ),
    )
    assert discovered is not None
    plugin_origin, runner_plugin = discovered
    assert plugin_origin.plugin_id == PLUGIN_ID
    assert plugin_origin.source == "directory"
    assert runner_plugin.capabilities()["name"] == PLUGIN_ID

    # 2. Set up member secrets, settings, and project that the runner MUST NEVER read or leak.
    member_home = tmp_path / "member-home"
    (member_home / ".spec-editor").mkdir(parents=True)
    (member_home / ".spec-editor" / "credentials.json").write_text(
        '{"secret": "DO-NOT-READ"}', encoding="utf-8"
    )
    member_project = tmp_path / "member-private-project"
    member_project.mkdir(parents=True)
    (member_project / "local.yaml").write_text(
        "api_key: SECRET_MEMBER_KEY\n", encoding="utf-8"
    )
    (member_project / ".env").write_text(
        "OPENAI_API_KEY=sk-member-secret\n", encoding="utf-8"
    )

    monkeypatch.setenv("HOME", str(member_home))
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(member_home / ".spec-editor"))
    monkeypatch.setenv("SPEC_EDITOR_PROJECT", str(member_project))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-member-secret-key-12345")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-member-secret-key-12345")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_member_private_token_12345")

    # 3. Public repository & pre-approved contribution queue.
    public_repo = _init_public_git_repo(tmp_path / "public-repo")
    acceptance_cmd = (
        f'{shlex.quote(sys.executable)} -c "import calc; assert calc.add(2, 3) == 5"'
    )
    queue_tasks = [
        {
            "id": "CONTRIB-101",
            "kind": "bugfix",
            "title": "Implement add(a, b) in calc.py",
            "approved": True,
            "acceptance": [acceptance_cmd],
            "element_ids": ["COM-2989"],
            "paths": ["calc.py"],
        },
        {
            "id": "CONTRIB-DRAFT",
            "kind": "bugfix",
            "title": "Unapproved draft task",
            "approved": False,
            "acceptance": [acceptance_cmd],
        },
        {
            "id": "CONTRIB-LIC",
            "kind": "plugin",
            "title": "Commercial plugin task",
            "approved": True,
            "requires_license": True,
            "acceptance": [acceptance_cmd],
        },
    ]

    # 4. Forbidden-tools policy rejects any NON_INTERACTIVE_UNSAFE_TOOLS entry.
    for unsafe_tool in NON_INTERACTIVE_UNSAFE_TOOLS:
        with pytest.raises(UnsafeCoderToolError):
            resolve_runner_toolset(["Read", "Edit", unsafe_tool])

    # 5. Non-queue, unapproved, and plugin-scoped tasks are rejected.
    for rejected_task in (
        {
            "id": "OUTSIDE-999",
            "title": "Not in queue",
            "approved": True,
            "acceptance": [acceptance_cmd],
        },
        {"id": "CONTRIB-DRAFT"},
        {"id": "CONTRIB-LIC"},
        {"id": "CONTRIB-101", "origin": "ad_hoc", "acceptance": [acceptance_cmd]},
    ):
        with pytest.raises(NonQueueContributionTaskError):
            asyncio.run(
                runner_plugin.run_task(
                    task=rejected_task,
                    public_repo_path=public_repo,
                    queue_tasks=queue_tasks,
                    workspace_root=tmp_path / "workspaces",
                )
            )

    # 6. Headless ClaudeCodeProvider run on a separate checkout passes brief, policy, and checks.
    fake_claude = _make_fake_claude_binary(tmp_path / "fake-bin")
    fixed_clock = lambda: datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
    limits = MemberContributionLimits(
        cpu_share_pct=40.0,
        disk_space_gb=2.0,
        usage_window_share_pct=20.0,
        allowed_hours="22:00-06:00",
    )

    claude_result = asyncio.run(
        runner_plugin.run_task(
            task={"id": "CONTRIB-101"},
            public_repo_path=public_repo,
            queue_tasks=queue_tasks,
            provider_name="claude-code",
            model="sonnet",
            claude_binary=str(fake_claude),
            limits=limits,
            workspace_root=tmp_path / "workspaces",
            member_project_path=member_project,
            clock=fixed_clock,
            resource_probe=lambda _ws: ResourceSnapshot(
                cpu_percent=12.0,
                disk_used_gb=0.1,
                usage_window_used_pct=5.0,
                now=fixed_clock(),
            ),
        )
    )

    assert claude_result.status == "passed"
    assert claude_result.free_version is True
    assert claude_result.checks_passed is True
    assert claude_result.changed_files == ("calc.py",)
    assert claude_result.checkout_path is not None
    assert claude_result.checkout_path.resolve() != public_repo.resolve()
    assert member_project.resolve() not in claude_result.checkout_path.resolve().parents
    assert "return 0" in (public_repo / "calc.py").read_text(encoding="utf-8")
    assert "return a + b" in (claude_result.checkout_path / "calc.py").read_text(
        encoding="utf-8"
    )

    observed = json.loads(claude_result.agent_output)
    assert Path(observed["cwd"]).resolve() == claude_result.checkout_path.resolve()
    assert Path(observed["home"]).resolve() != member_home.resolve()
    assert observed["has_anthropic_key"] is False
    assert observed["has_openai_key"] is False
    assert observed["has_member_project"] is False
    assert observed["has_member_home"] is False
    assert observed["has_github_token"] is False
    assert "Implement add(a, b) in calc.py" in observed["prompt"]
    assert acceptance_cmd in observed["prompt"]
    assert "--disallowed-tools" in observed["argv"]
    disallowed_idx = observed["argv"].index("--disallowed-tools") + 1
    for unsafe_tool in NON_INTERACTIVE_UNSAFE_TOOLS:
        assert unsafe_tool in observed["argv"][disallowed_idx].split(",")

    # 7. Headless ChatGPTSubscriptionProvider run also executes isolated tool calls and checks.
    chatgpt_payloads: list[dict] = []
    chatgpt_result = asyncio.run(
        run_open_core_contribution_task(
            task={"id": "CONTRIB-101"},
            public_repo_path=public_repo,
            queue_tasks=queue_tasks,
            provider_name="chatgpt-subscription",
            model="gpt-6.1-sol",
            chatgpt_token_source=_MemoryChatGPTTokenSource(),
            chatgpt_transport=_make_chatgpt_mock_transport(chatgpt_payloads),
            limits=limits,
            workspace_root=tmp_path / "workspaces",
            member_project_path=member_project,
            clock=fixed_clock,
            resource_probe=lambda _ws: ResourceSnapshot(
                cpu_percent=10.0,
                disk_used_gb=0.05,
                usage_window_used_pct=4.0,
                now=fixed_clock(),
            ),
        )
    )
    assert chatgpt_result.status == "passed"
    assert chatgpt_result.checks_passed is True
    assert chatgpt_result.turns == 2
    assert chatgpt_result.tokens_used == 220
    assert chatgpt_result.changed_files == ("calc.py",)
    assert len(chatgpt_payloads) == 2

    # 8. Member resource limit guards stop execution with CodingRunStoppedError reasons.
    limit_cases = [
        (
            ResourceSnapshot(
                cpu_percent=45.0,
                disk_used_gb=0.1,
                usage_window_used_pct=5.0,
                now=fixed_clock(),
            ),
            fixed_clock,
            REASON_CPU_LIMIT,
        ),
        (
            ResourceSnapshot(
                cpu_percent=10.0,
                disk_used_gb=2.5,
                usage_window_used_pct=5.0,
                now=fixed_clock(),
            ),
            fixed_clock,
            REASON_DISK_LIMIT,
        ),
        (
            ResourceSnapshot(
                cpu_percent=10.0,
                disk_used_gb=0.1,
                usage_window_used_pct=20.0,
                now=fixed_clock(),
            ),
            fixed_clock,
            REASON_USAGE_WINDOW_LIMIT,
        ),
        (
            ResourceSnapshot(
                cpu_percent=10.0,
                disk_used_gb=0.1,
                usage_window_used_pct=5.0,
                now=datetime(2026, 12, 15, 14, 0, tzinfo=UTC),
            ),
            lambda: datetime(2026, 12, 15, 14, 0, tzinfo=UTC),
            REASON_ALLOWED_HOURS_LIMIT,
        ),
    ]
    for snap, case_clock, expected_reason in limit_cases:
        stopped = asyncio.run(
            runner_plugin.run_task(
                task={"id": "CONTRIB-101"},
                public_repo_path=public_repo,
                queue_tasks=queue_tasks,
                provider_name="claude-code",
                claude_binary=str(fake_claude),
                limits=limits,
                workspace_root=tmp_path / "workspaces",
                clock=case_clock,
                resource_probe=lambda _ws, s=snap: s,
            )
        )
        assert stopped.status == "stopped"
        assert stopped.stopped_reason == expected_reason
        assert isinstance(stopped.stopped_error, CodingRunStoppedError)
        assert stopped.turns == 0
        assert stopped.checks_passed is False
