import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.journal.reader import JournalReader
from src.providers.codex_tool_policy_hook import (
    POLICY_HOOK_FAILURE_EVENT,
    blocked_reason,
    derive_policy_hook_timeout,
    derive_shell_router_timeout,
    enforce_coder_long_run_routing,
)
from src.tracing import verifies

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


@verifies("COM-2957")
def test_policy_hook_timeout_journals_cause_and_names_step(tmp_path):
    script = Path(__file__).parents[2] / "src/providers/codex_tool_policy_hook.py"
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: test-proj\n", encoding="utf-8")
    policy_path = tmp_path / "policy-run-1.json"
    policy = {
        **POLICY,
        "project": str(project),
        "run_id": "run-timeout-1",
        "shell_router": [sys.executable, "-c", "import time; time.sleep(5)"],
        "shell_router_timeout": 0.1,
    }
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo hello"}})

    for _ in range(2):
        result = subprocess.run(
            [sys.executable, str(script), str(policy_path)],
            input=payload,
            text=True,
            capture_output=True,
            check=True,
        )
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert "shell_router" in decision["permissionDecisionReason"]

    events = list(JournalReader(project).iter_events(kinds=[POLICY_HOOK_FAILURE_EVENT]))
    assert len(events) == 1
    assert events[0].payload["step"] == "shell_router"
    assert events[0].payload["exception_type"] == "TimeoutExpired"
    assert events[0].run_id == "run-timeout-1"
    assert "COM-2957" in events[0].elements

    policy_path_2 = tmp_path / "policy-run-2.json"
    policy_path_2.write_text(
        json.dumps({**policy, "run_id": "run-timeout-2"}), encoding="utf-8"
    )
    result_2 = subprocess.run(
        [sys.executable, str(script), str(policy_path_2)],
        input=payload,
        text=True,
        capture_output=True,
        check=True,
    )
    assert (
        "shell_router"
        in json.loads(result_2.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    )
    events_after = list(
        JournalReader(project).iter_events(kinds=[POLICY_HOOK_FAILURE_EVENT])
    )
    assert len(events_after) == 2
    assert events_after[1].run_id == "run-timeout-2"


@verifies("COM-2957")
def test_policy_hook_step_failures_journal_once_per_cause_and_name_step(tmp_path):
    script = Path(__file__).parents[2] / "src/providers/codex_tool_policy_hook.py"
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: test-proj\n", encoding="utf-8")
    env = {**os.environ, "SPEC_EDITOR_PROJECT": str(project)}
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ok"}})

    # 1. read_policy failure (missing policy file)
    missing_policy = tmp_path / "missing-policy.json"
    for _ in range(2):
        res = subprocess.run(
            [sys.executable, str(script), str(missing_policy)],
            input=call,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        decision = json.loads(res.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert "read_policy" in decision["permissionDecisionReason"]

    # 2. blocked_reason failure (policy missing required keys)
    bad_policy = tmp_path / "bad-policy.json"
    bad_policy.write_text(json.dumps({"project": str(project)}), encoding="utf-8")
    for _ in range(2):
        res = subprocess.run(
            [sys.executable, str(script), str(bad_policy)],
            input=call,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        decision = json.loads(res.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert "blocked_reason" in decision["permissionDecisionReason"]

    # 3. audit_append failure (.audit path is a directory)
    audit_policy = tmp_path / "audit-policy.json"
    audit_policy.write_text(
        json.dumps({**POLICY, "project": str(project)}), encoding="utf-8"
    )
    audit_policy.with_suffix(".audit").mkdir()
    for _ in range(2):
        res = subprocess.run(
            [sys.executable, str(script), str(audit_policy)],
            input=call,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        decision = json.loads(res.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert "audit_append" in decision["permissionDecisionReason"]

    events = list(JournalReader(project).iter_events(kinds=[POLICY_HOOK_FAILURE_EVENT]))
    recorded = [(ev.payload["step"], ev.payload["exception_type"]) for ev in events]
    assert recorded == [
        ("read_policy", "FileNotFoundError"),
        ("blocked_reason", "KeyError"),
        ("audit_append", "IsADirectoryError"),
    ]


@verifies("COM-2958")
def test_shell_router_timeout_derived_and_retried_once(tmp_path):
    script = Path(__file__).parents[2] / "src/providers/codex_tool_policy_hook.py"
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: test-proj\n", encoding="utf-8")

    # 1. Timeout is derived from measured host durations, not a fixed 10s constant.
    fast_timeout = derive_shell_router_timeout(
        measured_durations=[0.2, 0.25, 0.3], load_factor=1.0
    )
    slow_timeout = derive_shell_router_timeout(
        measured_durations=[2.0, 3.0, 4.0], load_factor=1.0
    )
    assert slow_timeout > fast_timeout
    assert slow_timeout > 10.0

    durations_file = project / ".spec-editor" / "shell_router_durations.json"
    durations_file.parent.mkdir(parents=True, exist_ok=True)
    durations_file.write_text(
        json.dumps({"durations": [3.5, 4.0, 4.5]}), encoding="utf-8"
    )
    from_host_file = derive_shell_router_timeout(project=project, load_factor=1.0)
    assert from_host_file > slow_timeout
    assert derive_policy_hook_timeout(from_host_file) >= int(from_host_file * 2) + 1

    # 2. A router that times out once and succeeds on retry lets the call through.
    counter_file = tmp_path / "router_attempts.txt"
    flaky_router = tmp_path / "flaky_router.py"
    flaky_router.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        f"counter = Path({str(counter_file)!r})\n"
        "attempt = int(counter.read_text()) + 1 if counter.exists() else 1\n"
        "counter.write_text(str(attempt))\n"
        "if attempt == 1:\n"
        "    time.sleep(2.0)\n"
        "print(json.dumps({}))\n",
        encoding="utf-8",
    )
    policy_path = tmp_path / "policy-retry.json"
    policy = {
        **POLICY,
        "project": str(project),
        "run_id": "run-retry-once",
        "shell_router": [sys.executable, str(flaky_router)],
        "shell_router_timeout": 0.25,
    }
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo hello"}})
    res = subprocess.run(
        [sys.executable, str(script), str(policy_path)],
        input=payload,
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(res.stdout)
    assert out.get("hookSpecificOutput", {}).get("permissionDecision") != "deny"
    assert int(counter_file.read_text()) == 2
    assert (
        list(JournalReader(project).iter_events(kinds=[POLICY_HOOK_FAILURE_EVENT]))
        == []
    )

    # 3. Non-timeout errors are not retried.
    fail_counter = tmp_path / "fail_attempts.txt"
    failing_router = tmp_path / "failing_router.py"
    failing_router.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"counter = Path({str(fail_counter)!r})\n"
        "attempt = int(counter.read_text()) + 1 if counter.exists() else 1\n"
        "counter.write_text(str(attempt))\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    routed, denial = enforce_coder_long_run_routing(
        {"tool_name": "Bash", "tool_input": {"command": "echo fail"}},
        {
            **POLICY,
            "project": str(project),
            "run_id": "run-fail-no-retry",
            "shell_router": [sys.executable, str(failing_router)],
            "shell_router_timeout": 2.0,
        },
        policy_path=tmp_path / "policy-fail.json",
    )
    assert routed is None
    assert denial and "shell_router" in denial
    assert int(fail_counter.read_text()) == 1
