"""CLI tests for Support spec-editor contribution mode (COM-2987)."""

from __future__ import annotations

import json
from pathlib import Path

import click
from click.testing import CliRunner

from src.cli.commands import _PluginCommandsGroup, cli
from src.cli.commands_contribution import (
    configure_contribution_cli,
    contribution_config_path,
    contribution_queue_path,
    contribution_usage_path,
)
from src.hooks import SpecEditorPlugin
from src.tracing import implements_module, verifies

implements_module("COM-2987")


def _invoke_json(runner: CliRunner, args: list[str]) -> dict:
    result = runner.invoke(cli, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


@verifies("COM-2987")
def test_contribution_cli_toggle_limits_and_usage(tmp_path: Path, monkeypatch):
    """Contribution CLI: off by default, toggle, limits, queue filtering, usage, and plugin hook."""
    home = tmp_path / "spec-editor-home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")
    runner = CliRunner()

    # 1. Off by default
    initial = _invoke_json(runner, ["contribution", "status"])
    assert initial["ok"] is True
    assert initial["enabled"] is False
    assert "Contribution mode: off" in initial["output"]

    # 2. Turn on and off, verifying persistence
    turned_on = _invoke_json(runner, ["contribution", "on"])
    assert turned_on["enabled"] is True
    assert (
        json.loads(contribution_config_path().read_text(encoding="utf-8"))["enabled"]
        is True
    )

    turned_off = _invoke_json(runner, ["contribution", "off"])
    assert turned_off["enabled"] is False
    assert (
        json.loads(contribution_config_path().read_text(encoding="utf-8"))["enabled"]
        is False
    )

    # 3. Configure and persist resource and schedule limits
    saved = _invoke_json(
        runner,
        [
            "contribution",
            "limits",
            "--cpu-share",
            "40",
            "--disk-space",
            "12.5",
            "--usage-window-share",
            "15",
            "--allowed-hours",
            "22:00-06:00",
            "--account",
            "member-claude",
        ],
    )
    assert saved["limits"] == {
        "cpu_share_pct": 40.0,
        "disk_space_gb": 12.5,
        "usage_window_share_pct": 15.0,
        "allowed_hours": "22:00-06:00",
        "account": "member-claude",
    }

    reloaded = _invoke_json(runner, ["contribution", "status"])
    assert reloaded["limits"] == saved["limits"]

    # Reject invalid limit bounds
    bad = runner.invoke(cli, ["contribution", "limits", "--cpu-share", "150"])
    assert bad.exit_code != 0

    # 4. Queue inspection: only approved tasks, with persistent excluded task kinds
    queue_tasks = [
        {
            "id": "TASK-1",
            "kind": "bugfix",
            "title": "Fix parser crash",
            "approved": True,
        },
        {"id": "TASK-2", "kind": "docs", "title": "Update README", "approved": True},
        {
            "id": "TASK-3",
            "kind": "refactor",
            "title": "Extract helper",
            "approved": True,
        },
        {
            "id": "TASK-4",
            "kind": "bugfix",
            "title": "Unapproved draft",
            "approved": False,
        },
    ]
    contribution_queue_path().parent.mkdir(parents=True, exist_ok=True)
    contribution_queue_path().write_text(
        json.dumps({"tasks": queue_tasks}), encoding="utf-8"
    )

    q_filtered = _invoke_json(
        runner,
        [
            "contribution",
            "queue",
            "--exclude-kind",
            "refactor",
            "--exclude-kind",
            "docs",
        ],
    )
    assert q_filtered["excluded_kinds"] == ["docs", "refactor"]
    assert q_filtered["total_approved"] == 3
    assert q_filtered["excluded_count"] == 2
    assert [t["id"] for t in q_filtered["tasks"]] == ["TASK-1"]
    assert "Excluded task kinds: docs, refactor" in q_filtered["output"]

    # Exclusions persist on subsequent inspection and can be re-included
    q_persisted = _invoke_json(runner, ["contribution", "queue"])
    assert q_persisted["excluded_kinds"] == ["docs", "refactor"]
    assert [t["id"] for t in q_persisted["tasks"]] == ["TASK-1"]

    q_reincluded = _invoke_json(
        runner, ["contribution", "queue", "--include-kind", "docs"]
    )
    assert q_reincluded["excluded_kinds"] == ["refactor"]
    assert [t["id"] for t in q_reincluded["tasks"]] == ["TASK-1", "TASK-2"]

    # 5. Usage reporting: runs, tokens, and subscription usage window share
    contribution_usage_path().write_text(
        json.dumps(
            {
                "runs": 4,
                "tokens": 184200,
                "usage_window_share_pct": 12.5,
            }
        ),
        encoding="utf-8",
    )
    usage = _invoke_json(runner, ["contribution", "usage"])
    assert usage["runs"] == 4
    assert usage["tokens"] == 184200
    assert usage["usage_window_share_pct"] == 12.5
    assert "4" in usage["output"]
    assert "184200" in usage["output"]
    assert "12.5%" in usage["output"]

    # 6. Compatible with SpecEditorPlugin.register_cli_commands
    class _ContributionPlugin(SpecEditorPlugin):
        def register_cli_commands(self, cli_group) -> None:
            configure_contribution_cli(cli_group)

    root = _PluginCommandsGroup(name="spec-editor")
    root._plugins_registered = True
    _ContributionPlugin().register_cli_commands(root)
    assert "contribution" in root.commands
    assert isinstance(root.commands["contribution"], click.Group)
