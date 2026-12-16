"""CLI tests for the bonus programme (COM-3011)."""

from __future__ import annotations

import json
from pathlib import Path

import click
from click.testing import CliRunner

from src.cli.commands import _PluginCommandsGroup, cli
from src.cli.commands_bonus import (
    bonus_credits_path,
    bonus_group,
    bonus_home,
    bonus_join_notice,
    bonus_membership_path,
    bonus_sending_enabled,
    compute_tester_summary,
    configure_bonus_cli,
)
from src.config.project_registry import registry_home
from src.hooks import SpecEditorPlugin
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module("COM-3011", "REQ-021")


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
    monkeypatch.chdir(tmp_path)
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


@verifies("REQ-021")
def test_bonus_join_previews_e2_summary_uses_registry_home_and_leave_disables_sending(
    tmp_path: Path, monkeypatch
):
    """bonus join previews the exact anonymized E2 summary, stores in registry_home(), and leave disables sending."""
    install_home = tmp_path / "install-home"
    proj = tmp_path / "sample-project"
    proj.mkdir()
    monkeypatch.chdir(tmp_path)
    (proj / "project.yaml").write_text(
        "key: sample-project\nname: SecretProjectTitle\nid: proj-sample-1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(install_home))
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")

    # Installation-home storage delegates directly to registry_home()
    assert bonus_home() == registry_home() == install_home
    assert bonus_membership_path() == install_home / "bonus.json"
    assert bonus_credits_path() == install_home / "bonus_credits.json"
    assert bonus_sending_enabled() is False

    # Seed project journal with first-run steps, pipeline run, stall/failure, views, and error signatures
    # alongside forbidden project text that must NEVER appear in the summary preview.
    writer = JournalWriter(proj)
    writer.append(
        "funnel/init_completed",
        {"project_title": "SecretProjectTitle", "path": "/Users/alice/secret/repo"},
        ts="2026-12-16T08:00:00+00:00",
    )
    writer.append(
        "funnel/mcp_connected",
        {"client_name": "cursor", "login": "alice@example.com"},
        ts="2026-12-16T08:05:00+00:00",
    )
    writer.append(
        "first_run/pool-checked",
        {"result": "accepted", "reason": "ok"},
        ts="2026-12-16T08:07:00+00:00",
    )
    writer.append(
        "funnel/ui_view_opened",
        {"view_id": "board"},
        ts="2026-12-16T08:10:00+00:00",
    )
    writer.append(
        "funnel/ui_view_opened",
        {"view_id": "board"},
        ts="2026-12-16T08:12:00+00:00",
    )
    writer.append(
        "status/transition",
        {"to": "confirmed", "title": "Confidential Requirement"},
        ts="2026-12-16T08:20:00+00:00",
    )
    writer.append(
        "run/start",
        {"prompt": "Never leak this prompt"},
        run_id="r-1",
        ts="2026-12-16T08:25:00+00:00",
    )
    writer.append(
        "run/end",
        {"duration_seconds": 1800},
        run_id="r-1",
        ts="2026-12-16T08:55:00+00:00",
    )
    writer.append(
        "delivery/plan-parked",
        {"reason": "blocked"},
        ts="2026-12-16T08:30:00+00:00",
    )
    writer.append(
        "task/failed",
        {"hostname": "secret-workstation.local"},
        ts="2026-12-16T08:35:00+00:00",
    )
    writer.append(
        "error/signature",
        {
            "exception_type": "RuntimeError",
            "module": "src.cli.commands",
            "line": 42,
            "version": "2.0.3",
            "message": "secret exception detail /Users/alice/secret",
        },
        ts="2026-12-16T08:40:00+00:00",
    )

    expected_summary = compute_tester_summary(proj)
    assert expected_summary["first_run_steps"] == {
        "first_confirmed_element": "2026-12-16T08:20:00+00:00",
        "init_completed": "2026-12-16T08:00:00+00:00",
        "mcp_connected": "2026-12-16T08:05:00+00:00",
        "pool_checked": "2026-12-16T08:07:00+00:00",
        "ui_view_opened": "2026-12-16T08:10:00+00:00",
    }
    assert expected_summary["pipeline_hours"] == 0.5
    assert expected_summary["stall_counts"] == {"delivery/plan-parked": 1}
    assert expected_summary["failure_counts"] == {"task/failed": 1}
    assert expected_summary["views_opened"] == {"board": 2}
    assert expected_summary["error_signatures"] == [
        {
            "exception_type": "RuntimeError",
            "module": "src.cli.commands",
            "line": 42,
            "product_version": "2.0.3",
        }
    ]
    assert expected_summary["product_version"]
    assert expected_summary["platform"]

    runner = CliRunner()

    # 0. Free-text tester codes with spaces/paths are rejected before writing anything
    bad_code = runner.invoke(
        cli,
        ["bonus", "join", "free text /Users/alice/secret", "-p", str(proj), "--yes"],
    )
    assert bad_code.exit_code != 0
    assert not (install_home / "bonus.json").exists()

    # 1. Declining consent shows the exact E2 summary preview, leaks no project text, and stores nothing
    declined = _invoke_json(
        runner, ["bonus", "join", "TESTER-99", "-p", str(proj)], input_text="n\n"
    )
    assert declined["ok"] is True
    assert declined["consent_given"] is False
    assert declined["joined"] is False
    assert declined["sending_enabled"] is False
    assert declined["summary_preview"] == expected_summary
    assert "Exact summary preview that will be sent:" in declined["output"]
    assert (
        json.dumps(expected_summary, indent=2, sort_keys=True, ensure_ascii=False)
        in declined["output"]
    )
    for forbidden in (
        "SecretProjectTitle",
        "/Users/alice",
        "alice@example.com",
        "Confidential Requirement",
        "Never leak this prompt",
        "secret-workstation",
        "secret exception detail",
    ):
        assert forbidden not in declined["output"]
    assert not (install_home / "bonus.json").exists()
    assert bonus_sending_enabled() is False

    # 1b. --dry-run previews the exact E2 summary and writes nothing even with --yes
    dry = _invoke_json(
        runner, ["bonus", "join", "TESTER-99", "-p", str(proj), "--yes", "--dry-run"]
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["summary_preview"] == expected_summary
    assert not (install_home / "bonus.json").exists()
    assert bonus_sending_enabled() is False

    # 2. Accepting consent shows the same exact E2 summary and persists code + random installation id
    accepted = _invoke_json(
        runner, ["bonus", "join", "TESTER-99", "-p", str(proj)], input_text="y\n"
    )
    assert accepted["ok"] is True
    assert accepted["consent_given"] is True
    assert accepted["joined"] is True
    assert accepted["sending_enabled"] is True
    assert accepted["code"] == "TESTER-99"
    assert accepted["installation_id"]
    assert accepted["summary_preview"] == expected_summary
    assert (install_home / "bonus.json").exists()
    assert bonus_sending_enabled() is True

    # Direct group invocation with -p also resolves the project summary
    direct = runner.invoke(
        bonus_group,
        ["join", "TESTER-99", "-p", str(proj), "--yes", "--dry-run", "--json"],
    )
    assert direct.exit_code == 0, direct.output
    assert json.loads(direct.output)["summary_preview"] == expected_summary

    # 3. Leaving disables sending while keeping installation storage under registry_home()
    dry_leave = _invoke_json(runner, ["bonus", "leave", "--dry-run"])
    assert dry_leave["ok"] is True
    assert dry_leave["dry_run"] is True
    assert bonus_sending_enabled() is True

    left = _invoke_json(runner, ["bonus", "leave"])
    assert left["ok"] is True
    assert left["joined"] is False
    assert left["sending_enabled"] is False
    assert bonus_sending_enabled() is False
    persisted = json.loads((install_home / "bonus.json").read_text(encoding="utf-8"))
    assert persisted["joined"] is False
    assert persisted["sending_enabled"] is False
    assert persisted["installation_id"] == accepted["installation_id"]
