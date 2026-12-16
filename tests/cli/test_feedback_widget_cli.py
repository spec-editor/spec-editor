"""Deterministic CLI tests for the product feedback widget switch and status."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from src.cli.commands import cli
from src.cli.commands_agents import (
    PLUGIN_MISSING_EXIT,
    PLUGIN_MISSING_NOTICE,
    commercial_plugin_present,
)
from src.cli.commands_core import (
    show_feedback_widget_status,
    toggle_product_feedback_widget,
)
from src.config.layered_settings import (
    DEFAULTS,
    PROJECT_KEYS,
    read_project_settings,
    write_project_settings,
)
from src.tracing import verifies


def _init_project(runner: CliRunner, tmp_path: Path) -> Path:
    proj = tmp_path / "sample-project"
    init = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
    assert init.exit_code == 0, init.output
    return proj


def _invoke_status(runner: CliRunner, proj: Path, *extra: str) -> str:
    env = {"SPEC_EDITOR_QUIET": "1"} if "--json" in extra else {}
    res = runner.invoke(cli, ["status", "-p", str(proj), *extra], env=env)
    assert res.exit_code == 0, res.output
    return res.stdout


@verifies(
    "COM-2996",
    "COM-2996.toggle_product_feedback_widget",
    "COM-2996.show_feedback_widget_status",
)
def test_widget_cli_short_form_and_status(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    proj = _init_project(runner, tmp_path)

    # Project setting is registered in PROJECT_KEYS and off by default.
    assert "feedback_widget" in PROJECT_KEYS
    assert DEFAULTS["feedback_widget"]["enabled"] is False
    assert show_feedback_widget_status(proj) == {
        "enabled": False,
        "state": "off",
        "location": "footer",
        "public_endpoint": "",
    }

    sync_calls: list[dict] = []
    monkeypatch.setattr(
        "src.cli.commands_agents.commercial_plugin_present", lambda: True
    )
    monkeypatch.setattr(
        "src.mcp.system_tools._get_plugin_system_commands",
        lambda: {
            "sync_product_feedback_widget": lambda args: (
                sync_calls.append(args) or {"ok": True}
            )
        },
    )
    monkeypatch.setattr(
        "src.cli.commands_core.check_environment", lambda *a, **kw: True
    )
    monkeypatch.setattr("src.cli.commands_core.print_ui_link", lambda *a, **kw: None)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    monkeypatch.chdir(proj)

    # Short CLI form without options prints current state and the two commands that change it.
    short_res = runner.invoke(cli, ["widget"])
    assert short_res.exit_code == 0, short_res.output
    assert "Product feedback widget: off" in short_res.output
    assert "spec-editor widget on" in short_res.output
    assert "spec-editor widget off" in short_res.output

    # Status reports default off state in both text and JSON.
    status_text_off = _invoke_status(runner, proj)
    assert "Product feedback widget: off" in status_text_off
    status_json_off = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_off["feedback_widget"] == {
        "enabled": False,
        "state": "off",
        "location": "footer",
        "public_endpoint": "",
    }

    # Turning it on without options updates local.yaml and triggers plugin sync.
    on_res = runner.invoke(cli, ["widget", "on"])
    assert on_res.exit_code == 0, on_res.output
    assert "Product feedback widget: on" in on_res.output
    assert read_project_settings(proj)["feedback_widget"] == {
        "enabled": True,
        "location": "footer",
    }
    assert sync_calls == [{"project_path": str(proj.resolve())}]

    status_text_on = _invoke_status(runner, proj)
    assert "Product feedback widget: on (location: footer)" in status_text_on
    status_json_on = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_on["feedback_widget"] == {
        "enabled": True,
        "state": "on",
        "location": "footer",
        "public_endpoint": "",
    }

    # --dry-run previews without modifying local.yaml or triggering sync.
    dry_res = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "--location",
            "header",
            "--endpoint",
            "https://feedback.example.com",
            "--dry-run",
        ],
    )
    assert dry_res.exit_code == 0, dry_res.output
    assert "dry-run" in dry_res.output.lower()
    assert read_project_settings(proj)["feedback_widget"] == {
        "enabled": True,
        "location": "footer",
    }
    assert len(sync_calls) == 1

    # Setting a custom location and public endpoint persists and appears in status.
    custom_res = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "--location",
            "header",
            "--endpoint",
            "https://feedback.example.com",
            "--json",
        ],
    )
    assert custom_res.exit_code == 0, custom_res.output
    custom_payload = json.loads(custom_res.stdout)
    assert custom_payload["ok"] is True
    assert custom_payload["enabled"] is True
    assert custom_payload["location"] == "header"
    assert custom_payload["public_endpoint"] == "https://feedback.example.com"
    assert custom_payload["synced"] is True

    status_text_custom = _invoke_status(runner, proj)
    assert (
        "Product feedback widget: on (location: header, endpoint: https://feedback.example.com)"
        in status_text_custom
    )
    status_json_custom = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_custom["feedback_widget"] == {
        "enabled": True,
        "state": "on",
        "location": "header",
        "public_endpoint": "https://feedback.example.com",
    }

    # Turning it off updates local.yaml, triggers plugin sync, and status reports off.
    off_res = runner.invoke(cli, ["widget", "off"])
    assert off_res.exit_code == 0, off_res.output
    assert "Product feedback widget: off" in off_res.output
    assert read_project_settings(proj)["feedback_widget"]["enabled"] is False
    assert len(sync_calls) == 3

    status_json_after_off = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_after_off["feedback_widget"]["enabled"] is False
    assert status_json_after_off["feedback_widget"]["state"] == "off"


@verifies("COM-2996", "COM-2996.toggle_product_feedback_widget")
def test_widget_cli_core_only_refusal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    assert commercial_plugin_present() is False

    proj = tmp_path / "oss-project"
    proj.mkdir()
    initial = {"project_slug": "sample-oss"}
    write_project_settings(proj, initial)

    runner = CliRunner()
    for args in (
        ["-p", str(proj)],
        ["on", "-p", str(proj)],
        ["off", "-p", str(proj)],
    ):
        res = runner.invoke(toggle_product_feedback_widget, args)
        assert res.exit_code == PLUGIN_MISSING_EXIT
        assert res.exit_code != 0
        lines = [line for line in res.output.splitlines() if line.strip()]
        assert lines == [PLUGIN_MISSING_NOTICE]
        assert read_project_settings(proj) == initial

    cli_res = runner.invoke(
        cli,
        ["widget", "on", "-p", str(proj)],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert cli_res.exit_code == PLUGIN_MISSING_EXIT
    assert [line for line in cli_res.output.splitlines() if line.strip()] == [
        PLUGIN_MISSING_NOTICE
    ]
    assert read_project_settings(proj) == initial
