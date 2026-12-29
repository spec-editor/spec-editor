from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from src.cli.commands_stats import stats_group
from src.tracing import verifies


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


@verifies("COM-3271")
def test_kpi_tables_are_fixed_width_aligned() -> None:
    from src.journal.kpis import (
        _format_table,
        format_hermes_adaptives_table,
        format_hygiene_table,
        format_learning_loop_table,
        format_trace_closure_table,
    )

    model_table = _format_table(
        [
            {
                "provider": "provider-a",
                "model": "model-a",
                "runs": 12,
                "executed_runs": 9,
                "skipped_runs": 3,
                "provider_failures": 2,
                "coder_ok": 7,
                "coder_ok_pct": 77.8,
                "verified_passed": 6,
                "verified_tasks": 7,
                "task_success_pct": 85.7,
                "total_tokens": 123456,
                "avg_tokens_per_run": 10288,
                "metered_cost_usd": 1.2345,
                "effective_cost_usd": 0.9876,
                "cost_per_ok_run_usd": 0.1411,
                "p50_duration_s": 42,
                "p90_duration_s": 115,
            },
            {
                "provider": "provider-b",
                "model": "model-b",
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
    )

    tables = [
        model_table,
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

    model_lines = model_table.splitlines()
    headers = [cell.strip() for cell in model_lines[0].split("|")]
    assert "skip" in headers
    assert "prov_err" in headers
    first_row = [cell.strip() for cell in model_lines[2].split("|")]
    second_row = [cell.strip() for cell in model_lines[3].split("|")]
    assert first_row[headers.index("runs")] == "12"
    assert first_row[headers.index("skip")] == "3"
    assert first_row[headers.index("ok")] == "7"
    assert first_row[headers.index("ok%")] == "77.8%"
    assert first_row[headers.index("prov_err")] == "2"
    # Backward-compatible rows omitting skipped_runs/provider_failures default to 0.
    assert second_row[headers.index("skip")] == "0"
    assert second_row[headers.index("prov_err")] == "0"


def _build_coding_kpi_events() -> list[tuple[str, dict]]:
    now = datetime.now(UTC)

    def _ts(minutes_ago: int) -> str:
        return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")

    raw_events: list[tuple[str, dict]] = []

    def _add_lifecycle(
        run_id: str,
        minutes_ago: int,
        *,
        end_payload: dict,
        with_call: bool = False,
    ) -> None:
        raw_events.append(
            (
                _ts(minutes_ago),
                {
                    "kind": "run/start",
                    "agent": "coding",
                    "run_id": run_id,
                    "payload": {
                        "task_id": f"sample-task-{run_id}",
                        "attempt": 1,
                        "provider": "provider-a",
                        "model": "model-a",
                    },
                },
            )
        )
        if with_call:
            raw_events.append(
                (
                    _ts(minutes_ago - 1),
                    {
                        "kind": "llm/call-finished",
                        "agent": "coding",
                        "run_id": run_id,
                        "payload": {
                            "role": "coding",
                            "provider": "provider-a",
                            "model": "model-a",
                            "attempt": 1,
                            "prompt_tokens": 200,
                            "cache_read_tokens": 50,
                            "completion_tokens": 100,
                            "cost_usd": 0.12,
                            "duration_ms": 4000,
                        },
                    },
                )
            )
        raw_events.append(
            (
                _ts(max(minutes_ago - 2, 0)),
                {
                    "kind": "run/end",
                    "agent": "coding",
                    "run_id": run_id,
                    "payload": {
                        "task_id": f"sample-task-{run_id}",
                        "attempt": 1,
                        **end_payload,
                    },
                },
            )
        )

    # 1 executed ok run
    _add_lifecycle("run-ok", 45, with_call=True, end_payload={"status": "ok"})
    # 4 skipped runs (deferred, cancelled, superseded, pre-completion plan-superseded)
    _add_lifecycle("run-deferred", 40, end_payload={"status": "deferred"})
    _add_lifecycle("run-cancelled", 35, end_payload={"status": "cancelled"})
    _add_lifecycle("run-superseded", 30, end_payload={"status": "superseded"})
    _add_lifecycle(
        "run-pre-marker",
        25,
        end_payload={"status": "failed", "error": "plan-superseded before completion"},
    )
    # 2 provider_failure runs (executed, tracked separately in provider_failures)
    _add_lifecycle(
        "run-prov-1",
        20,
        end_payload={"status": "provider_failure", "error": "upstream 529"},
    )
    _add_lifecycle(
        "run-prov-2",
        15,
        end_payload={"status": "provider_failure", "error": "rate limited"},
    )
    # 1 genuine executed failed run
    _add_lifecycle(
        "run-fail",
        10,
        end_payload={"status": "failed", "error": "assertion failed"},
    )
    return raw_events


@verifies("COM-3271")
def test_stats_kpis_cli_separates_executed_skipped_and_provider_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _build_coding_kpi_events()
    monkeypatch.setattr(
        "src.journal.kpis._iter_kpi_events", lambda _p, _lookback: events
    )
    runner = CliRunner()

    json_res = runner.invoke(
        stats_group,
        ["kpis", "--path", str(tmp_path), "--since-hours", "24", "--json"],
    )
    assert json_res.exit_code == 0, json_res.output
    payload = json.loads(json_res.output)
    assert len(payload["models"]) == 1
    row = payload["models"][0]
    assert row["provider"] == "provider-a"
    assert row["model"] == "model-a"
    assert row["runs"] == 8
    assert row["skipped_runs"] == 4
    assert row["executed_runs"] == 4
    assert row["executed_runs"] == row["runs"] - row["skipped_runs"]
    assert row["provider_failures"] == 2
    assert row["coder_ok"] == 1
    # ok% is 1 / 4 executed runs = 25.0% (skipped runs excluded; failed & provider_failure included).
    assert row["coder_ok_pct"] == 25.0

    md_res = runner.invoke(
        stats_group,
        ["kpis", "--path", str(tmp_path), "--since-hours", "24"],
    )
    assert md_res.exit_code == 0, md_res.output
    output_lines = md_res.output.splitlines()
    header_idx = next(
        i
        for i, line in enumerate(output_lines)
        if "provider" in line and "prov_err" in line
    )
    table_lines = output_lines[header_idx : header_idx + 3]
    expected_pipes = _pipe_positions(table_lines[0])
    for line in table_lines[1:]:
        assert len(line) == len(table_lines[0])
        assert _pipe_positions(line) == expected_pipes
    headers = [cell.strip() for cell in table_lines[0].split("|")]
    values = [cell.strip() for cell in table_lines[2].split("|")]
    assert values[headers.index("runs")] == "8"
    assert values[headers.index("skip")] == "4"
    assert values[headers.index("ok")] == "1"
    assert values[headers.index("ok%")] == "25.0%"
    assert values[headers.index("prov_err")] == "2"
