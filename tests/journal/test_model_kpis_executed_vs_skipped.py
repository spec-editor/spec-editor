"""Executed vs skipped vs provider-failure separation in model KPIs (COM-3271).

``collect_model_kpis`` classifies every coding lifecycle termination into one
of three buckets:

* skipped (deferred, cancelled, superseded, or terminated before the model ran),
* provider_failure (the provider itself errored),
* executed (everything else, including genuine failures and successes).

``coder_ok_pct`` is computed over executed runs only, and the rendered table
shows dedicated ``skip`` and ``prov_err`` columns.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.journal.kpis import (
    _format_table,
    _ModelStats,
    collect_model_kpis,
)
from src.tracing import verifies


def _ts(now: datetime, minutes_ago: int) -> str:
    return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _lifecycle(
    now: datetime,
    run_id: str,
    minutes_ago: int,
    *,
    end_payload: dict,
    with_call: bool = False,
) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = [
        (
            _ts(now, minutes_ago),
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
    ]
    if with_call:
        events.append(
            (
                _ts(now, minutes_ago - 1),
                {
                    "kind": "llm/call-finished",
                    "agent": "coding",
                    "run_id": run_id,
                    "payload": {
                        "role": "coding",
                        "provider": "provider-a",
                        "model": "model-a",
                        "attempt": 1,
                        "prompt_tokens": 100,
                        "cache_read_tokens": 0,
                        "completion_tokens": 50,
                    },
                },
            )
        )
    events.append(
        (
            _ts(now, max(minutes_ago - 2, 0)),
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
    return events


@pytest.fixture()
def mixed_sample_events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    now = datetime.now(UTC)
    events: list[tuple[str, dict]] = []
    # One executed success.
    events += _lifecycle(
        now, "run-ok", 40, with_call=True, end_payload={"status": "ok"}
    )
    # Two skipped: deferred and cancelled.
    events += _lifecycle(now, "run-deferred", 35, end_payload={"status": "deferred"})
    events += _lifecycle(now, "run-cancelled", 30, end_payload={"status": "cancelled"})
    # Skipped: superseded.
    events += _lifecycle(
        now, "run-superseded", 25, end_payload={"status": "superseded"}
    )
    # Skipped: failed before completion carrying a plan-superseded marker.
    events += _lifecycle(
        now,
        "run-pre-marker",
        20,
        end_payload={"status": "failed", "error": "plan-superseded before completion"},
    )
    # Two provider failures.
    events += _lifecycle(
        now,
        "run-prov-1",
        15,
        end_payload={"status": "provider_failure", "error": "upstream 529 overloaded"},
    )
    events += _lifecycle(
        now,
        "run-prov-2",
        10,
        end_payload={"status": "provider_failure", "error": "rate limited"},
    )
    # One genuine executed failure.
    events += _lifecycle(
        now, "run-real-fail", 5, end_payload={"status": "failed", "error": "bad patch"}
    )

    monkeypatch.setattr(
        "src.journal.kpis._iter_kpi_events", lambda _p, _lookback: events
    )
    return events


@verifies("COM-3271")
def test_provider_failures_tracked_separately_on_model_stats() -> None:
    st = _ModelStats(provider="provider-a", model="model-a")
    assert st.skipped_runs == 0
    assert st.provider_failures == 0


@verifies("COM-3271")
def test_collect_model_kpis_splits_executed_skipped_and_provider_failures(
    tmp_path: Path,
    mixed_sample_events: list[tuple[str, dict]],
) -> None:
    rows = collect_model_kpis(tmp_path, since_hours=1.0)

    assert len(rows) == 1
    row = rows[0]
    # Backward-compatible keys preserved.
    assert row["runs"] == 8
    assert row["coder_ok"] == 1
    # New keys added alongside.
    assert row["skipped_runs"] == 4
    assert row["provider_failures"] == 2
    assert row["executed_runs"] == 4
    assert row["executed_runs"] == row["runs"] - row["skipped_runs"]
    # ok% over executed runs only: 1 ok out of 4 executed (2 provider failures
    # plus 1 genuine failure are executed-but-not-ok); skips are excluded.
    assert row["coder_ok_pct"] == 25.0


@verifies("COM-3271")
def test_only_provider_failures_yields_full_skip_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    events = _lifecycle(
        now,
        "run-prov-only",
        5,
        end_payload={"status": "provider_failure", "error": "upstream down"},
    )
    monkeypatch.setattr(
        "src.journal.kpis._iter_kpi_events", lambda _p, _lookback: events
    )

    rows = collect_model_kpis(tmp_path, since_hours=1.0)

    assert len(rows) == 1
    row = rows[0]
    assert row["runs"] == 1
    assert row["executed_runs"] == 1
    assert row["skipped_runs"] == 0
    assert row["provider_failures"] == 1
    assert row["coder_ok"] == 0
    assert row["coder_ok_pct"] == 0.0


@verifies("COM-3271")
def test_format_table_shows_skip_and_prov_err_columns(mixed_sample_events=None) -> None:
    rows = [
        {
            "provider": "provider-a",
            "model": "model-a",
            "runs": 8,
            "executed_runs": 4,
            "skipped_runs": 4,
            "provider_failures": 2,
            "coder_ok": 1,
            "coder_ok_pct": 25.0,
            "verified_passed": 1,
            "verified_tasks": 1,
            "task_success_pct": 100.0,
            "total_tokens": 450,
            "avg_tokens_per_run": 56,
            "metered_cost_usd": 0.5,
            "effective_cost_usd": 0.4,
            "cost_per_ok_run_usd": 0.4,
            "p50_duration_s": 10.0,
            "p90_duration_s": 20.0,
        }
    ]
    table = _format_table(rows)
    lines = table.splitlines()
    headers = [h.strip() for h in lines[0].split("|")]
    assert "skip" in headers
    assert "prov_err" in headers
    values = [cell.strip() for cell in lines[2].split("|")]
    assert values[headers.index("skip")] == "4"
    assert values[headers.index("prov_err")] == "2"
    # Fixed-width alignment holds across all lines.
    width = len(lines[0])
    assert all(len(line) == width for line in lines)


@verifies("COM-3271")
def test_format_table_defaults_new_counters_to_zero() -> None:
    """Rows lacking the new keys (older callers) still render safely."""
    rows = [
        {
            "provider": "provider-b",
            "model": "model-b",
            "runs": 2,
            "coder_ok": 2,
            "coder_ok_pct": 100.0,
            "verified_passed": 0,
            "verified_tasks": 0,
            "task_success_pct": None,
            "total_tokens": 100,
            "avg_tokens_per_run": 50,
            "metered_cost_usd": 0.0,
            "effective_cost_usd": 0.0,
            "cost_per_ok_run_usd": None,
            "p50_duration_s": 1.0,
            "p90_duration_s": 2.0,
        }
    ]
    table = _format_table(rows)
    lines = table.splitlines()
    headers = [h.strip() for h in lines[0].split("|")]
    values = [cell.strip() for cell in lines[2].split("|")]
    assert values[headers.index("skip")] == "0"
    assert values[headers.index("prov_err")] == "0"
