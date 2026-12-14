"""CLI tests for the bonus programme (COM-3011)."""

from __future__ import annotations

import json
from pathlib import Path

import click
from click.testing import CliRunner

from src.cli.commands import _PluginCommandsGroup, cli
from src.cli.commands_bonus import (
    bonus_credits_path,
    bonus_join_notice,
    bonus_membership_path,
    configure_bonus_cli,
)
from src.hooks import SpecEditorPlugin
from src.tracing import implements_module, verifies

implements_module("COM-3011")


def _invoke_json(
    runner: CliRunner, args: list[str], *, input_text: str | None = None
) -> dict:
    result = runner.invoke(cli, [*args, "--json"], input=input_text)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


@verifies("COM-3011")
def test_bonus_status_and_join_notice(tmp_path: Path, monkeypatch):
    """Bonus CLI: status splits pending/confirmed credits and join shows one notice before consent."""
    home = tmp_path / "spec-editor-home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")
    runner = CliRunner()

    # 1. Not joined by default; sending is off; 0 free months left
    initial = _invoke_json(runner, ["bonus", "status"])
    assert initial["ok"] is True
    assert initial["joined"] is False
    assert initial["sending_enabled"] is False
    assert initial["pending_total"] == 0.0
    assert initial["confirmed_total"] == 0.0
    assert initial["free_months_left"] == 0.0
    assert "Bonus programme: not joined" in initial["output"]
    assert "Free months left: 0" in initial["output"]

    # 2. Seed per-action pending and confirmed credits: pending and confirmed stay apart
    bonus_credits_path().parent.mkdir(parents=True, exist_ok=True)
    bonus_credits_path().write_text(
        json.dumps(
            {
                "actions": {
                    "stats_month": {"pending": 1, "confirmed": 2},
                    "confirmed_defect": {"pending": 2, "confirmed": 1},
                    "published_case": {"pending": 3, "confirmed": 0},
                    "contributed_work": {"pending": 1, "confirmed": 2},
                },
                "months_used": 1,
                "max_free_months": 12,
            }
        ),
        encoding="utf-8",
    )
    status = _invoke_json(runner, ["bonus", "status"])
    assert status["ok"] is True
    assert status["credits"]["stats_month"]["pending"] == 1.0
    assert status["credits"]["stats_month"]["confirmed"] == 2.0
    assert status["credits"]["confirmed_defect"]["pending"] == 2.0
    assert status["credits"]["confirmed_defect"]["confirmed"] == 1.0
    assert status["credits"]["published_case"]["pending"] == 3.0
    assert status["credits"]["published_case"]["confirmed"] == 0.0
    assert status["credits"]["contributed_work"]["pending"] == 1.0
    assert status["credits"]["contributed_work"]["confirmed"] == 2.0
    assert status["pending_total"] == 7.0
    assert status["confirmed_total"] == 5.0
    # Free months left counts confirmed credits only (5 confirmed - 1 used = 4), never pending
    assert status["free_months_left"] == 4.0
    assert "Pending" in status["output"]
    assert "Confirmed" in status["output"]
    assert "Real-project stats month" in status["output"]
    assert "Confirmed fixed defect" in status["output"]
    assert "Published case" in status["output"]
    assert "Contributed agent work" in status["output"]
    assert "Free months left: 4" in status["output"]

    # 3. Pre-join notice helper states what is shared and what is earned
    notice = bonus_join_notice(code="TESTER-42")
    assert "What is shared:" in notice
    assert "What is earned:" in notice
    assert "TESTER-42" in notice

    # 4. Declining `bonus join` displays the notice once and does NOT record membership
    declined = _invoke_json(runner, ["bonus", "join", "TESTER-42"], input_text="n\n")
    assert declined["ok"] is True
    assert declined["consent_given"] is False
    assert declined["joined"] is False
    assert declined["sending_enabled"] is False
    assert declined["output"].count("Bonus programme notice") == 1
    assert "What is shared:" in declined["output"]
    assert "What is earned:" in declined["output"]
    assert not bonus_membership_path().exists()

    # 5. Accepting `bonus join` displays the notice once and persists code + installation id
    accepted = _invoke_json(runner, ["bonus", "join", "TESTER-42"], input_text="y\n")
    assert accepted["ok"] is True
    assert accepted["consent_given"] is True
    assert accepted["joined"] is True
    assert accepted["sending_enabled"] is True
    assert accepted["notice_accepted"] is True
    assert accepted["code"] == "TESTER-42"
    assert accepted["installation_id"]
    assert accepted["output"].count("Bonus programme notice") == 1

    persisted = json.loads(bonus_membership_path().read_text(encoding="utf-8"))
    assert persisted["joined"] is True
    assert persisted["code"] == "TESTER-42"
    assert persisted["installation_id"] == accepted["installation_id"]
    assert persisted["sending_enabled"] is True

    # 6. `bonus leave` turns sending off and persists the change
    left = _invoke_json(runner, ["bonus", "leave"])
    assert left["ok"] is True
    assert left["joined"] is False
    assert left["sending_enabled"] is False
    assert "Statistics sending is off" in left["output"]

    persisted_after_leave = json.loads(
        bonus_membership_path().read_text(encoding="utf-8")
    )
    assert persisted_after_leave["joined"] is False
    assert persisted_after_leave["sending_enabled"] is False

    # 7. Compatible with SpecEditorPlugin.register_cli_commands
    class _BonusPlugin(SpecEditorPlugin):
        def register_cli_commands(self, cli_group) -> None:
            configure_bonus_cli(cli_group)

    root = _PluginCommandsGroup(name="spec-editor")
    root._plugins_registered = True
    _BonusPlugin().register_cli_commands(root)
    assert "bonus" in root.commands
    assert isinstance(root.commands["bonus"], click.Group)
    assert {"status", "join", "leave"}.issubset(set(root.commands["bonus"].commands))
