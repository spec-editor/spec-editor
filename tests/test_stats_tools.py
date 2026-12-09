""""""

import json

from click.testing import CliRunner

from src.cli.commands import cli
from src.journal.writer import JournalWriter
from src.tracing import implements_module

implements_module("COM-1052", note="`spec-editor stats tools --since` export.")


def test_stats_tools_since_exports_role_tool_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")
    w = JournalWriter(tmp_path)
    for _ in range(2):
        w.append(
            "mcp/tool_called",
            {
                "tool": "read_element",
                "role": "analyst",
                "duration_ms": 10,
                "ok": True,
                "kind": "read",
            },
            agent="analyst",
        )
    w.append(
        "llm/call-finished",
        {
            "role": "analyst",
            "prompt_tokens": 5,
            "completion_tokens": 5,
            "cost_usd": 0.5,
        },
        agent="analyst",
    )
    for role, tool in (("coder", "Edit"), ("tester", "Bash")):
        d = tmp_path / "logs" / "llm-runs" / role
        d.mkdir(parents=True)
        (d / "R1.jsonl").write_text(
            json.dumps(
                {
                    "ts": "2999-01-01T00:00:00Z",
                    "kind": "model",
                    "role": role,
                    "run_id": "R1",
                    "task_id": "T1",
                    "tool": tool,
                    "tool_use": tool,
                }
            )
            + "\n"
        )

    def export(since: str) -> dict:
        result = CliRunner().invoke(
            cli, ["stats", "tools", "--since", since, "--path", str(tmp_path), "--json"]
        )
        assert result.exit_code == 0, result.output
        return {(r["role"], r["tool"]): r for r in json.loads(result.output)["tools"]}

    rows = export("2000-01-01T00:00:00Z")
    analyst = rows[("analyst", "read_element")]
    assert analyst["calls"] == 2
    assert analyst["tokens"] == 10 and analyst["cost_usd"] == 0.5
    assert rows[("coder", "Edit")]["calls"] == 1
    assert rows[("tester", "Bash")]["calls"] == 1

    # The period starts at --since: earlier records are left out.
    later = export("2500-01-01T00:00:00Z")
    assert set(later) == {("coder", "Edit"), ("tester", "Bash")}

    table = CliRunner().invoke(
        cli,
        ["stats", "tools", "--since", "2000-01-01T00:00:00Z", "--path", str(tmp_path)],
    )
    assert table.exit_code == 0, table.output
    assert "tokens" in table.output and "coder" in table.output
