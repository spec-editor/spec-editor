""""""

from pathlib import Path

import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-1704", note="the CLI command queues a reengineer task.")
pytestmark = pytest.mark.usefixtures(
    "agent_runtime", "usable_model_pool", "answering_mcp"
)


ROOT = Path(__file__).resolve().parent.parent


def test_reengineer_cli_command_queues_task(tmp_path, monkeypatch):
    calls = []
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")

    def fake(arguments):
        calls.append(arguments)
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "done"}]}
        return {"status": "ok", "task_id": "T1"}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)
    code = tmp_path / "code"
    code.mkdir()
    result = CliRunner().invoke(
        cli,
        [
            "reengineer",
            str(code),
            "--deep",
            "--phases",
            "structure, api",
            "-p",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert [c["command"] for c in calls] == [
        "worker_start",
        "enqueue_task",
        "list_tasks",
    ]
    assert calls[1]["role"] == "reengineer"
    assert calls[1]["payload"] == {
        "code_dir": str(code.resolve()),
        "deep": True,
        "phases": ["structure", "api", "behaviour"],  # --deep adds behaviour
        "ci_threshold": 0.7,
    }


def test_reengineer_cli_command_fails_with_reason(tmp_path, monkeypatch):
    (tmp_path / "methodology.yaml").write_text("name: t\n", encoding="utf-8")

    def fake(arguments):
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "failed", "reason": "no writes"}]}
        return {"status": "ok", "task_id": "T1"}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)
    result = CliRunner().invoke(cli, ["reengineer", str(tmp_path), "-p", str(tmp_path)])
    assert result.exit_code == 1
    assert "no writes" in result.output


def test_reengineer_cli_command_works_without_path_option(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    other = tmp_path / "other"
    proj.mkdir()
    other.mkdir()
    (proj / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    calls = []

    def fake(arguments):
        calls.append(arguments)
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "done"}]}
        return {"status": "ok", "task_id": "T1"}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", fake)
    monkeypatch.chdir(other)
    result = CliRunner().invoke(cli, ["reengineer", str(proj)])
    assert result.exit_code == 0, result.output
    assert [c["command"] for c in calls] == [
        "worker_start",
        "enqueue_task",
        "list_tasks",
    ]
    assert calls[1]["payload"]["code_dir"] == str(proj.resolve())


@verifies("REQ-490", note="exercise CLI setup with deterministic worker facts.")
def test_init_reengineer_keeps_tool_records_in_installation(tmp_path, monkeypatch):
    """"""
    import json

    from src.config.project_registry import registry_home
    from src.journal.writer import JournalWriter
    from src.roles.self_improvement import (
        _tool_store_dir,
        define_role_kpis,
        record_tool_finding,
        role_kpi_values,
    )
    from src.storage.filesystem import shared_storage

    runner = CliRunner()
    result = runner.invoke(cli, ["init", "-p", str(tmp_path), "--non-interactive"])
    assert result.exit_code == 0, result.output
    aspects = tmp_path / "aspects"
    before = {p.relative_to(aspects): p.read_bytes() for p in aspects.rglob("*.md")}
    assert not any(
        s.element_type in {"role", "kpi", "run"}
        for s in shared_storage(tmp_path).list_all()
    )

    def worker(arguments):
        if arguments["command"] == "enqueue_task":
            role = arguments["role"]
            writer = JournalWriter(tmp_path)
            writer.append("run/start", {}, agent=role)
            writer.append("llm/call-finished", {"cost_usd": 0.25}, agent=role)
            writer.append("outcome/labeled", {"label": "positive"}, agent=role)
            define_role_kpis(tmp_path, role)
            record_tool_finding(tmp_path, "read_file", role, "repeated failure")
            return {"status": "ok", "task_id": "T1"}
        if arguments["command"] == "list_tasks":
            return {"items": [{"id": "T1", "status": "done"}]}
        return {"status": "ok"}

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", worker)
    result = runner.invoke(cli, ["reengineer", str(tmp_path), "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert {
        p.relative_to(aspects): p.read_bytes() for p in aspects.rglob("*.md")
    } == before
    values = role_kpi_values(tmp_path, "reengineer")
    assert {entry["key"]: entry["value"] for entry in values.values()} == {
        "cost_per_run": 0.25,
        "positive_outcome_share": 1.0,
    }
    store = _tool_store_dir(tmp_path)
    assert store.is_relative_to(registry_home())
    assert not store.is_relative_to(tmp_path)
    assert json.loads((store / "role_kpis.json").read_text())["kpis"] == values
    findings = [
        json.loads(line) for line in (store / "findings.jsonl").read_text().splitlines()
    ]
    assert len(findings) == 1
    assert findings[0]["role"] == "reengineer"
    assert findings[0]["tool"] == "read_file"


def test_reengineer_docs_entry_points():
    text = (ROOT / "docs" / "PLUGINS.md").read_text(encoding="utf-8")
    assert "spec-editor reengineer [CODE_DIR]" in text
    assert "Reengineer from code" in text
