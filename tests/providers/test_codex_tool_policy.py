import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.providers.codex_tool_policy_hook import blocked_reason

POLICY = {
    "allowed_tools": ["Read", "Edit", "Write", "Bash"],
    "disallowed_tools": [
        "Bash(git push*)",
        "Bash(git commit*)",
        "Bash(git reset --hard*)",
        "Bash(git clean*)",
        "Bash(rm -rf*)",
        "Bash(sudo*)",
        "Agent",
        "Task",
    ],
}


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git -C /tmp push origin main",
        "git -c user.name=Test commit -m hello",
        "echo ok && git reset --hard",
        "rm -rf build",
        "sudo true",
    ],
)
def test_configured_command_denials_are_preserved(command):
    assert blocked_reason("Bash", {"command": command}, POLICY)


@pytest.mark.parametrize(
    "command", ["git diff --stat", "python -m pytest tests", "npm run build"]
)
def test_normal_coding_commands_are_allowed(command):
    assert blocked_reason("Bash", {"command": command}, POLICY) is None


def test_background_agents_are_not_in_the_coder_toolset():
    assert blocked_reason("spawn_agent", {}, POLICY)


def test_hook_returns_a_supported_denial_and_fails_closed(tmp_path):
    script = Path(__file__).parents[2] / "src/providers/codex_tool_policy_hook.py"
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(POLICY))
    for path in [policy, tmp_path / "missing"]:
        result = subprocess.run(
            [sys.executable, str(script), str(path)],
            input=json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": "git push"}}
            ),
            text=True,
            capture_output=True,
            check=True,
        )
        assert (
            json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
            == "deny"
        )
