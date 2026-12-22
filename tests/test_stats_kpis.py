from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from src.cli.commands_stats import stats_group


def test_stats_kpis_markdown_output(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(
        stats_group, ["kpis", "--path", str(tmp_path), "--since-hours", "24"]
    )
    assert result.exit_code == 0, result.output
    assert "Coding model KPIs" in result.output
    assert "Learning Loop KPIs" in result.output
    assert "Hermes Adaptives KPIs" in result.output
    assert "Backlog & Spec Hygiene KPIs" in result.output
    assert "Trace-Till-Debug & SRE Closure KPIs" in result.output


def test_stats_kpis_json_output(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(
        stats_group, ["kpis", "--path", str(tmp_path), "--since-hours", "12", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["since_hours"] == 12.0
    assert set(payload.keys()) == {
        "since_hours",
        "models",
        "learning_loop",
        "hermes_adaptives",
        "hygiene",
        "trace_closure",
    }


def _pipe_positions(line: str) -> list[int]:
    return [i for i, ch in enumerate(line) if ch == "|"]


def test_kpi_tables_are_fixed_width_aligned() -> None:
    from src.journal.kpis import (
        _format_table,
        format_hermes_adaptives_table,
        format_hygiene_table,
        format_learning_loop_table,
        format_trace_closure_table,
    )

    tables = [
        _format_table(
            [
                {
                    "provider": "claude-code",
                    "model": "opus",
                    "runs": 12,
                    "coder_ok": 10,
                    "coder_ok_pct": 83.3,
                    "verified_passed": 8,
                    "verified_tasks": 10,
                    "task_success_pct": 80.0,
                    "total_tokens": 123456,
                    "avg_tokens_per_run": 10288,
                    "metered_cost_usd": 1.2345,
                    "effective_cost_usd": 0.9876,
                    "cost_per_ok_run_usd": 0.0988,
                    "p50_duration_s": 42,
                    "p90_duration_s": 115,
                },
                {
                    "provider": "agy",
                    "model": "sonnet-4",
                    "runs": 3,
                    "coder_ok": 3,
                    "coder_ok_pct": 100.0,
                    "verified_passed": 0,
                    "verified_tasks": 0,
                    "task_success_pct": None,
                    "total_tokens": 500,
                    "avg_tokens_per_run": 166,
                    "metered_cost_usd": 0.0,
                    "effective_cost_usd": 0.0,
                    "cost_per_ok_run_usd": None,
                    "p50_duration_s": 5,
                    "p90_duration_s": 9,
                },
            ]
        ),
        format_learning_loop_table({"rule_captures": 4, "coding_runs": 10}),
        format_hermes_adaptives_table({"skill_catalog_loads": 2, "observer_runs": 1}),
        format_hygiene_table({"micro_sources": 5, "recent_sources": 10}),
        format_trace_closure_table({"bugs_with_trace_evidence": 1, "eligible_bugs": 2}),
    ]

    for table in tables:
        lines = table.splitlines()
        assert len(lines) >= 3
        expected_len = len(lines[0])
        expected_pipes = _pipe_positions(lines[0])
        assert expected_pipes
        for line in lines[1:]:
            assert len(line) == expected_len, f"Unaligned line:\n{table}"
            assert _pipe_positions(line) == expected_pipes, (
                f"Misaligned pipes:\n{table}"
            )
