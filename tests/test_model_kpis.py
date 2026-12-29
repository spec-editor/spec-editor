from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.tracing import verifies

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "model_kpis.py"


def _load_model_kpis():
    spec = importlib.util.spec_from_file_location("model_kpis", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_events_db(project_path: Path, rows: list[tuple[int, str, str]]) -> None:
    db_path = project_path / "runtime" / "events.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE journal_events (seq INTEGER PRIMARY KEY, ts TEXT, data TEXT)"
        )
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


@verifies("COM-3157")
def test_iter_kpi_events_missing_store_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    import src.journal.store as journal_store

    monkeypatch.setattr(journal_store, "is_unified_store", lambda _p: False)

    assert model_kpis._iter_kpi_events(tmp_path, "2026-01-01T00:00:00") == []


@verifies("COM-3157")
def test_iter_kpi_events_reads_legacy_events_db_and_skips_malformed_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    import src.journal.store as journal_store

    monkeypatch.setattr(journal_store, "is_unified_store", lambda _p: False)

    old_ts = "2025-01-01T00:00:00"
    new_ts = "2026-12-01T10:00:00"
    _write_events_db(
        tmp_path,
        [
            (1, old_ts, json.dumps({"kind": "run/start", "agent": "coding"})),
            (2, new_ts, "{not-valid-json"),
            (
                3,
                new_ts,
                json.dumps(
                    {
                        "kind": "run/end",
                        "agent": "coding",
                        "run_id": "run-1",
                        "payload": {"status": "ok"},
                    }
                ),
            ),
        ],
    )

    events = model_kpis._iter_kpi_events(tmp_path, "2026-12-01T00:00:00")

    assert len(events) == 1
    ts, ev = events[0]
    assert ts == new_ts
    assert ev["kind"] == "run/end"
    assert ev["run_id"] == "run-1"


@verifies("COM-3157")
def test_iter_kpi_events_reads_unified_journal_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    import src.journal.reader as journal_reader
    import src.journal.store as journal_store

    sample_event = SimpleNamespace(
        ts="2026-12-01T12:00:00Z",
        kind="llm/call-finished",
        agent="coding",
        run_id="run-sample",
        payload={"provider": "provider-a", "model": "model-a"},
    )

    class _FakeReader:
        def __init__(self, _project_path: Path) -> None:
            pass

        def iter_events(self, *, kinds, since_ts):
            assert "llm/call-finished" in kinds
            assert since_ts == "2026-12-01T00:00:00"
            return [sample_event]

    monkeypatch.setattr(journal_store, "is_unified_store", lambda _p: True)
    monkeypatch.setattr(journal_reader, "JournalReader", _FakeReader)

    events = model_kpis._iter_kpi_events(tmp_path, "2026-12-01T00:00:00")

    assert events == [
        (
            "2026-12-01T12:00:00Z",
            {
                "kind": "llm/call-finished",
                "agent": "coding",
                "run_id": "run-sample",
                "payload": {"provider": "provider-a", "model": "model-a"},
            },
        )
    ]


@verifies("COM-3157", "COM-3271")
def test_collect_model_kpis_aggregates_runs_verdicts_tokens_and_costs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    start_ts = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S")
    call_ts = (now - timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%S")
    end_ts = (now - timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%S")

    sample_events = [
        (
            start_ts,
            {
                "kind": "run/start",
                "agent": "coding",
                "run_id": "run-1",
                "payload": {
                    "task_id": "sample-task-1",
                    "attempt": 1,
                    "provider": "provider-a",
                    "model": "model-a",
                },
            },
        ),
        (
            call_ts,
            {
                "kind": "llm/call-finished",
                "agent": "coding",
                "run_id": "run-1",
                "payload": {
                    "role": "coding",
                    "provider": "provider-a",
                    "model": "model-a",
                    "attempt": 1,
                    "prompt_tokens": 1000,
                    "cache_read_tokens": 400,
                    "completion_tokens": 200,
                    "cost_usd": 0.25,
                    "duration_ms": 5000,
                },
            },
        ),
        (
            end_ts,
            {
                "kind": "run/end",
                "agent": "coding",
                "run_id": "run-1",
                "payload": {
                    "task_id": "sample-task-1",
                    "attempt": 1,
                    "status": "ok",
                },
            },
        ),
        (
            end_ts,
            {
                "kind": "task/verify",
                "agent": "verify",
                "run_id": "run-1",
                "payload": {
                    "task_id": "sample-task-1",
                    "attempt": 1,
                    "verdict": "pass",
                },
            },
        ),
    ]

    monkeypatch.setattr(
        model_kpis, "_iter_kpi_events", lambda _p, _lookback: sample_events
    )

    rows = model_kpis.collect_model_kpis(tmp_path, since_hours=1.0)

    assert len(rows) == 1
    row = rows[0]
    assert row["provider"] == "provider-a"
    assert row["model"] == "model-a"
    assert row["runs"] == 1
    assert row["executed_runs"] == 1
    assert row["skipped_runs"] == 0
    assert row["provider_failures"] == 0
    assert row["coder_ok"] == 1
    assert row["coder_ok_pct"] == 100.0
    assert row["verified_tasks"] == 1
    assert row["verified_passed"] == 1
    assert row["task_success_pct"] == 100.0
    assert row["fresh_prompt_tokens"] == 600
    assert row["cache_read_tokens"] == 400
    assert row["completion_tokens"] == 200
    assert row["total_tokens"] == 1200
    assert row["metered_cost_usd"] == 0.25
    assert row["effective_cost_usd"] == 0.25
    assert row["p50_duration_s"] == 5.0


def _event(
    ts: str,
    kind: str,
    *,
    agent: str = "coding",
    run_id: str = "run-1",
    payload: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        ts=ts,
        kind=kind,
        agent=agent,
        run_id=run_id,
        payload=payload or {},
    )


def _patch_learning_reader(
    monkeypatch: pytest.MonkeyPatch, events: list[SimpleNamespace]
) -> None:
    import src.journal.reader as journal_reader
    import src.journal.store as journal_store

    class _FakeReader:
        def __init__(self, _project_path: Path) -> None:
            pass

        def iter_events(self, *, kinds, since_ts):
            return [e for e in events if e.kind in kinds and e.ts >= since_ts]

    monkeypatch.setattr(journal_store, "is_unified_store", lambda _p: True)
    monkeypatch.setattr(journal_reader, "JournalReader", _FakeReader)


@verifies("COM-3166")
def test_learning_loop_liveness_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    ts = lambda mins: (now - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731

    events = [
        _event(ts(30), "learning/rule-created", payload={"failure_signature": "sig-a"}),
        _event(ts(25), "learning/rule-created", payload={"failure_signature": "sig-b"}),
        _event(
            ts(20),
            "learning/rule-injected",
            run_id="run-1",
            payload={"task_id": "sample-1", "prompt_bloat_bytes": 120},
        ),
        _event(ts(18), "delegation/skill-choice", run_id="run-1", payload={}),
        _event(
            ts(15), "run/end", agent="coding", run_id="run-1", payload={"status": "ok"}
        ),
        _event(
            ts(10), "run/end", agent="coding", run_id="run-2", payload={"status": "ok"}
        ),
        _event(ts(8), "learning/rollback", payload={"class_key": "sample-class"}),
        _event(ts(5), "learning/paused", payload={"class_key": "sample-class"}),
    ]
    _patch_learning_reader(monkeypatch, events)

    metrics = model_kpis.collect_learning_loop_kpis(tmp_path, since_hours=1.0)

    assert metrics["rule_captures"] == 2
    assert metrics["rule_injections"] == 1
    assert metrics["coding_runs"] == 2
    assert metrics["injection_rate_pct"] == 50.0
    assert metrics["skill_used_runs"] == 1
    assert metrics["skill_utilization_rate_pct"] == 50.0
    assert metrics["rollback_count"] == 1
    assert metrics["pause_count"] == 1


@verifies("COM-3166")
def test_learning_loop_impact_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    ts = lambda hours=0, mins=0: (now - timedelta(hours=hours, minutes=mins)).strftime(  # noqa: E731
        "%Y-%m-%dT%H:%M:%S"
    )

    events = [
        # Rule created 2 days ago recurs today -> counts toward repeat failure.
        _event(
            ts(hours=48),
            "learning/rule-created",
            payload={"failure_signature": "sig-recur"},
        ),
        # Rule created 2 days ago does not recur.
        _event(
            ts(hours=48),
            "learning/rule-created",
            payload={"failure_signature": "sig-clean"},
        ),
        # Rule created 10 days ago is outside 7-day lookback.
        _event(
            ts(hours=240),
            "learning/rule-created",
            payload={"failure_signature": "sig-old"},
        ),
        _event(
            ts(mins=50),
            "task/failed",
            run_id="run-1",
            payload={"task_id": "sample-1", "failure_signature": "sig-recur"},
        ),
        _event(
            ts(mins=45),
            "learning/rule-injected",
            run_id="run-1",
            payload={
                "task_id": "sample-1",
                "cohort": "treatment",
                "prompt_bloat_bytes": 100,
            },
        ),
        _event(
            ts(mins=40),
            "learning/rule-injected",
            run_id="run-2",
            payload={
                "task_id": "sample-2",
                "cohort": "holdout",
                "prompt_bloat_bytes": 200,
            },
        ),
        _event(
            ts(mins=30),
            "llm/call-finished",
            agent="coding",
            run_id="run-1",
            payload={
                "role": "coding",
                "element_id": "EL-1",
                "prompt_tokens": 900,
                "completion_tokens": 100,
            },
        ),
        _event(
            ts(mins=25),
            "llm/call-finished",
            agent="reflection",
            run_id="run-r",
            payload={
                "role": "reflection",
                "prompt_tokens": 30,
                "completion_tokens": 10,
            },
        ),
        _event(
            ts(mins=20),
            "task/verify",
            agent="verify",
            run_id="run-1",
            payload={
                "task_id": "sample-1",
                "element_id": "EL-1",
                "attempt": 1,
                "verdict": "pass",
            },
        ),
        _event(
            ts(mins=15),
            "task/verify",
            agent="verify",
            run_id="run-2",
            payload={
                "task_id": "sample-2",
                "element_id": "EL-2",
                "attempt": 1,
                "verdict": "fail",
            },
        ),
        _event(
            ts(mins=10),
            "task/verify",
            agent="verify",
            run_id="run-2",
            payload={
                "task_id": "sample-2",
                "element_id": "EL-2",
                "attempt": 2,
                "verdict": "pass",
            },
        ),
    ]
    _patch_learning_reader(monkeypatch, events)

    metrics = model_kpis.collect_learning_loop_kpis(tmp_path, since_hours=1.0)

    assert metrics["tracked_rules_count"] == 2
    assert metrics["repeat_failure_count"] == 1
    assert metrics["repeat_failure_recurrence_rate_pct"] == 50.0
    assert metrics["first_pass_ver_treatment_pct"] == 100.0
    assert metrics["first_pass_ver_holdout_pct"] == 0.0
    assert metrics["verified_elements"] == 2
    assert metrics["avg_retries_per_verified_element"] == 0.5
    assert metrics["avg_tokens_per_verified_element"] == 500
    assert metrics["reflection_tokens"] == 40
    assert metrics["total_conveyor_tokens"] == 1040
    assert metrics["learning_overhead_ratio_pct"] == 3.85
    assert metrics["overhead_within_guardrail"] is True
    assert metrics["avg_prompt_bloat_bytes"] == 150.0


@verifies("COM-3166")
def test_learning_loop_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    ts = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S")

    events = [
        _event(ts, "learning/rule-created", payload={"failure_signature": "sig-1"}),
        _event(
            ts,
            "learning/rule-injected",
            run_id="run-1",
            payload={
                "task_id": "sample-1",
                "cohort": "treatment",
                "prompt_bloat_bytes": 128,
            },
        ),
        _event(ts, "run/end", agent="coding", run_id="run-1", payload={"status": "ok"}),
        _event(
            ts,
            "llm/call-finished",
            agent="coding",
            run_id="run-1",
            payload={
                "role": "coding",
                "element_id": "EL-1",
                "prompt_tokens": 980,
                "completion_tokens": 20,
            },
        ),
        _event(
            ts,
            "llm/call-finished",
            agent="reflection",
            run_id="run-r",
            payload={"role": "reflection", "prompt_tokens": 20, "completion_tokens": 5},
        ),
        _event(
            ts,
            "task/verify",
            agent="verify",
            run_id="run-1",
            payload={
                "task_id": "sample-1",
                "element_id": "EL-1",
                "attempt": 1,
                "verdict": "pass",
            },
        ),
    ]
    _patch_learning_reader(monkeypatch, events)
    monkeypatch.setattr(model_kpis, "collect_model_kpis", lambda _p, since_hours: [])

    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "1"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "Learning Loop KPIs" in out
    assert "Rule captures (learning/rule-created)" in out
    assert "Injection rate (learning/rule-injected)" in out
    assert "Learning overhead ratio" in out
    assert "ok (< 5%)" in out
    assert "Avg prompt-bloat bytes" in out
    assert "128.0" in out


def _write_minimal_methodology(project_path: Path) -> None:
    (project_path / "methodology.yaml").write_text(
        "\n".join(
            [
                "name: sample",
                "version: '1.0'",
                "aspects:",
                "  - name: sources",
                "    title: Sources",
                "    element_types:",
                "      - name: source",
                "        title: Source",
                "        attributes:",
                "          - name: created_at",
                "            type: string",
                "            title: Created At",
                "          - name: target",
                "            type: string",
                "            title: Target",
                "          - name: context",
                "            type: string",
                "            title: Context",
                "          - name: reason",
                "            type: string",
                "            title: Reason",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _write_source_md(
    project_path: Path,
    source_id: str,
    *,
    status: str = "draft",
    tags: list[str] | None = None,
    attributes: dict | None = None,
    covered_by: list[str] | None = None,
    body: str = "",
) -> None:
    src_dir = project_path / "aspects" / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"id: {source_id}",
        "aspect: sources",
        "element_type: source",
        f"title: Sample {source_id}",
        f"status: {status}",
    ]
    if tags:
        lines.append(f"tags: {json.dumps(tags)}")
    if covered_by:
        lines.append(f"covered_by: {json.dumps(covered_by)}")
    for k, v in (attributes or {}).items():
        lines.append(f"{k}: {json.dumps(v)}")
    lines.append("---")
    lines.append(body)
    (src_dir / f"{source_id}.md").write_text("\n".join(lines), encoding="utf-8")


@verifies("COM-3171")
def test_hygiene_kpis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_kpis = _load_model_kpis()
    _write_minimal_methodology(tmp_path)
    now = datetime.now(UTC)
    recent_ts = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    old_ts = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
    long_body = (
        "Detailed sample source description covering context and acceptance criteria. "
        * 3
    )
    assert len(long_body.strip()) >= 150

    # 1. Well-formed recent source (long body + target ref) -> neither micro nor owner-deprecated.
    _write_source_md(
        tmp_path,
        "SRC-1",
        attributes={"created_at": recent_ts, "target": "MOD-1"},
        body=long_body,
    )
    # 2. Short recent source with ref -> micro.
    _write_source_md(
        tmp_path,
        "SRC-2",
        attributes={"created_at": recent_ts, "context": "sample/path.py"},
        body="Too short.",
    )
    # 3. Long recent source missing target/context ref -> micro.
    _write_source_md(
        tmp_path,
        "SRC-3",
        attributes={"created_at": recent_ts},
        body=long_body,
    )
    # 4. Recent deprecated noise source without delivery -> micro + owner-deprecated.
    _write_source_md(
        tmp_path,
        "SRC-4",
        status="deprecated",
        tags=["noise"],
        attributes={"created_at": recent_ts, "reason": "noise from generator"},
        body="Short noise item.",
    )
    # 5. Recent deprecated duplicate WITH delivery -> NOT owner-deprecated.
    _write_source_md(
        tmp_path,
        "SRC-5",
        status="deprecated",
        tags=["duplicate"],
        covered_by=["REQ-1"],
        attributes={"created_at": recent_ts, "reason": "duplicate"},
        body=long_body,
    )
    # 6. Old source outside window -> ignored.
    _write_source_md(
        tmp_path,
        "SRC-OLD",
        status="deprecated",
        tags=["noise"],
        attributes={"created_at": old_ts},
        body="Old item.",
    )

    events = [
        _event(
            recent_ts,
            "task/attributed",
            agent="verify",
            run_id="run-1",
            payload={"task_id": "sample-1", "attempt": 1, "category": "brief_spec"},
        ),
        _event(
            recent_ts,
            "task/attributed",
            agent="verify",
            run_id="run-2",
            payload={
                "task_id": "sample-2",
                "attempt": 1,
                "category": "model_capability",
            },
        ),
        _event(
            recent_ts,
            "task/attributed",
            agent="verify",
            run_id="run-3",
            payload={
                "task_id": "sample-3",
                "attempt": 1,
                "category": "pass",
                "verdict": "pass",
            },
        ),
        _event(
            old_ts,
            "task/attributed",
            agent="verify",
            run_id="run-old",
            payload={"task_id": "sample-old", "attempt": 1, "category": "brief_spec"},
        ),
    ]
    _patch_learning_reader(monkeypatch, events)
    monkeypatch.setattr(model_kpis, "collect_model_kpis", lambda _p, since_hours: [])

    metrics = model_kpis.collect_hygiene_kpis(tmp_path, since_hours=24.0)

    assert metrics["recent_sources"] == 5
    assert metrics["micro_sources"] == 3
    assert metrics["micro_source_ratio"] == 60.0
    assert metrics["owner_deprecated_sources"] == 1
    assert metrics["owner_deprecation_rate"] == 20.0
    assert metrics["total_attributed_failures"] == 2
    assert metrics["brief_spec_failures"] == 1
    assert metrics["brief_spec_rework_rate"] == 50.0

    # Verify Markdown table output via main().
    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "24"])
    table_out = capsys.readouterr().out
    assert rc == 0
    assert "Backlog & Spec Hygiene KPIs" in table_out
    assert "Micro-source ratio" in table_out
    assert "60.0%" in table_out
    assert "brief_spec rework rate" in table_out
    assert "50.0%" in table_out
    assert "Owner deprecation rate" in table_out
    assert "20.0%" in table_out

    # Verify JSON output via main().
    rc = model_kpis.main(
        ["--project-path", str(tmp_path), "--since-hours", "24", "--json"]
    )
    raw_json = capsys.readouterr().out
    json_out = json.loads(raw_json[raw_json.index("{") :])
    assert rc == 0
    assert json_out["hygiene"]["micro_source_ratio"] == 60.0
    assert json_out["hygiene"]["brief_spec_rework_rate"] == 50.0
    assert json_out["hygiene"]["owner_deprecation_rate"] == 20.0


@verifies("COM-3178")
def test_collect_trace_closure_kpis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_kpis = _load_model_kpis()
    (tmp_path / "methodology.yaml").write_text(
        "\n".join(
            [
                "name: sample",
                "version: '1.0'",
                "aspects:",
                "  - name: sources",
                "    title: Sources",
                "    element_types:",
                "      - name: source",
                "        title: Source",
                "        attributes:",
                "          - name: reproduced",
                "            type: boolean",
                "            title: Reproduced",
                "          - name: trace_evidence",
                "            type: object",
                "            title: Trace Evidence",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    now = datetime.now(UTC)
    recent_ts = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    old_ts = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")

    # 1. Active bug with populated trace_evidence.operations -> eligible & attached.
    _write_source_md(
        tmp_path,
        "SRC-BUG-1",
        status="draft",
        attributes={
            "trace_evidence": {
                "trace_id": "tr-1",
                "operations": [{"element_id": "MOD-1", "operation": "op_a"}],
            }
        },
        body="Bug with trace evidence.",
    )
    # 2. Active bug with empty operations -> eligible, NOT attached.
    _write_source_md(
        tmp_path,
        "SRC-BUG-2",
        status="draft",
        attributes={"trace_evidence": {"trace_id": "tr-2", "operations": []}},
        body="Bug without operations.",
    )
    # 3. Active bug with no trace_evidence -> eligible, NOT attached.
    _write_source_md(
        tmp_path,
        "SRC-BUG-3",
        status="draft",
        body="Bug without trace evidence.",
    )
    # 4. Deprecated bug without reproduced -> excluded.
    _write_source_md(
        tmp_path,
        "SRC-BUG-4",
        status="deprecated",
        attributes={"reproduced": False},
        body="Deprecated unreproduced bug.",
    )
    # 5. Deprecated bug WITH reproduced=True and trace evidence -> eligible & attached.
    _write_source_md(
        tmp_path,
        "SRC-BUG-5",
        status="deprecated",
        attributes={
            "reproduced": True,
            "trace_evidence": {
                "trace_id": "tr-5",
                "operations": [{"element_id": "MOD-2", "operation": "op_b"}],
            },
        },
        body="Deprecated but reproduced bug.",
    )
    # 6. Non-bug source -> excluded.
    _write_source_md(
        tmp_path,
        "SRC-1",
        status="draft",
        body="Not a bug element.",
    )

    # Set up tasks/sre backlog entries.
    def _write_task(subdir: str, filename: str, data: dict) -> None:
        task_dir = tmp_path / "tasks" / "sre" / subdir
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / filename).write_text(json.dumps(data), encoding="utf-8")

    _write_task("pending", "sre-stall-aaa.json", {"task_id": "sre-stall-aaa"})
    _write_task("in_progress", "sample-captured.json", {"task_id": "sample-captured"})
    _write_task("done", "sre-stall-bbb.json", {"task_id": "sre-stall-bbb"})
    _write_task(
        "closed",
        "sample-kind.json",
        {"task_id": "sample-kind", "payload": {"kind": "stall_trace"}},
    )
    _write_task("pending", "unrelated.json", {"task_id": "unrelated"})

    events = [
        _event(
            recent_ts,
            "trace/evidence-attached",
            agent="ops",
            run_id="run-1",
            payload={"bug_id": "SRC-BUG-1"},
        ),
        _event(
            recent_ts,
            "trace/evidence-attached",
            agent="ops",
            run_id="run-2",
            payload={"bug_id": "SRC-BUG-5"},
        ),
        _event(
            old_ts,
            "trace/evidence-attached",
            agent="ops",
            run_id="run-old",
            payload={"bug_id": "SRC-BUG-9"},
        ),
        _event(
            recent_ts,
            "ops/stall-trace-captured",
            agent="ops",
            run_id="run-3",
            payload={"task_id": "sample-captured"},
        ),
    ]
    _patch_learning_reader(monkeypatch, events)
    monkeypatch.setattr(model_kpis, "collect_model_kpis", lambda _p, since_hours: [])

    metrics = model_kpis.collect_trace_closure_kpis(tmp_path, since_hours=24.0)

    assert metrics["eligible_bugs"] == 4
    assert metrics["bugs_with_trace_evidence"] == 2
    assert metrics["trace_evidence_attachment_rate"] == 50.0
    assert metrics["trace_evidence_attached_events"] == 2
    assert metrics["sre_stall_trace_backlog"] == {
        "pending": 2,
        "completed": 2,
        "total": 4,
    }

    # Verify Markdown output via main().
    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "24"])
    table_out = capsys.readouterr().out
    assert rc == 0
    assert "Trace-Till-Debug & SRE Closure KPIs" in table_out
    assert "Evidence attachment rate (SRC-BUG-*)" in table_out
    assert "50.0%" in table_out
    assert "Evidence attached events (trace/evidence-attached)" in table_out
    assert "Stall-trace backlog (pending / completed)" in table_out
    assert "2 / 2" in table_out

    # Verify JSON output via main().
    rc = model_kpis.main(
        ["--project-path", str(tmp_path), "--since-hours", "24", "--json"]
    )
    raw_json = capsys.readouterr().out
    json_out = json.loads(raw_json[raw_json.index("{") :])
    assert rc == 0
    assert json_out["trace_closure"]["trace_evidence_attachment_rate"] == 50.0
    assert json_out["trace_closure"]["trace_evidence_attached_events"] == 2
    assert json_out["trace_closure"]["sre_stall_trace_backlog"] == {
        "pending": 2,
        "completed": 2,
        "total": 4,
    }

    # Verify legacy sqlite events.db fallback for trace/evidence-attached events.
    import src.journal.store as journal_store

    monkeypatch.setattr(journal_store, "is_unified_store", lambda _p: False)
    _write_events_db(
        tmp_path,
        [
            (
                1,
                recent_ts,
                json.dumps(
                    {
                        "kind": "trace/evidence-attached",
                        "agent": "ops",
                        "payload": {"bug_id": "SRC-BUG-1"},
                    }
                ),
            ),
            (
                2,
                old_ts,
                json.dumps(
                    {
                        "kind": "trace/evidence-attached",
                        "agent": "ops",
                        "payload": {"bug_id": "SRC-BUG-2"},
                    }
                ),
            ),
            (
                3,
                recent_ts,
                json.dumps({"kind": "other/event", "agent": "ops", "payload": {}}),
            ),
        ],
    )
    legacy_metrics = model_kpis.collect_trace_closure_kpis(tmp_path, since_hours=24.0)
    assert legacy_metrics["trace_evidence_attached_events"] == 1


def test_learning_loop_counts_skill_used_and_rule_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    ts = lambda mins: (now - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731

    events = [
        _event(ts(20), "learning/skill-used", run_id="run-a", payload={"skill": "s1"}),
        _event(ts(18), "learning/rule-rolled-back", payload={"rule_id": "r-1"}),
        _event(ts(16), "learning/rollback", payload={"rule_id": "r-2"}),
        _event(
            ts(10), "run/end", agent="coding", run_id="run-a", payload={"status": "ok"}
        ),
        _event(
            ts(5), "run/end", agent="coding", run_id="run-b", payload={"status": "ok"}
        ),
    ]
    _patch_learning_reader(monkeypatch, events)

    metrics = model_kpis.collect_learning_loop_kpis(tmp_path, since_hours=1.0)

    assert metrics["skill_used_runs"] == 1
    assert metrics["skill_utilization_rate_pct"] == 50.0
    assert metrics["rollback_count"] == 2


def test_shared_storage_reused_and_trace_closure_avoids_read_element(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    (tmp_path / "methodology.yaml").write_text(
        "name: demo\nversion: '1.0'\n", encoding="utf-8"
    )

    bug_summary = SimpleNamespace(
        id="SRC-BUG-10",
        status="draft",
        attributes={
            "trace_evidence": {
                "trace_id": "tr-10",
                "operations": [{"element_id": "COM-1", "operation": "op"}],
            }
        },
        relationships={},
        covered_by=[],
        tags=[],
    )
    exp_summary = SimpleNamespace(id="EXP-1", status="running", attributes={})

    class _FakeStorage:
        def __init__(self) -> None:
            self.read_calls = 0

        def list_aspect(self, aspect: str):
            if aspect == "sources":
                return [bug_summary]
            if aspect == "experiments":
                return [exp_summary]
            return []

        def read_element(self, _element_id: str):
            self.read_calls += 1
            raise AssertionError(
                "collect_trace_closure_kpis must not call read_element"
            )

    fake_storage = _FakeStorage()
    open_calls = 0

    import src.storage.backend as storage_backend

    def _fake_select(_path: Path):
        nonlocal open_calls
        open_calls += 1
        return fake_storage

    monkeypatch.setattr(storage_backend, "select_storage_backend", _fake_select)
    _patch_learning_reader(monkeypatch, [])
    monkeypatch.setattr(model_kpis, "collect_model_kpis", lambda _p, since_hours: [])
    # Avoid triggering read_element inside collect_hygiene_kpis by filtering on summary attrs.
    old_ts = (datetime.now(UTC) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
    bug_summary.attributes["created_at"] = old_ts

    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "24"])

    assert rc == 0
    assert open_calls == 1
    assert fake_storage.read_calls == 0


def test_hermes_adaptives_kpis_and_formatting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    recent_ts = (now - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S")
    old_ts = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")

    events = [
        _event(recent_ts, "delegation/skill-catalog-loaded"),
        _event(recent_ts, "delegation/skill-catalog-loaded"),
        _event(recent_ts, "learning/skill-used"),
        _event(recent_ts, "delegation/skill-choice"),
        _event(recent_ts, "skill/trial-started"),
        _event(recent_ts, "experiment/eligible"),
        _event(recent_ts, "experiment/eligible"),
        _event(recent_ts, "experiment/eligible"),
        _event(recent_ts, "experiment/eligible"),
        _event(recent_ts, "experiment/assigned"),
        _event(recent_ts, "observer/run-started"),
        _event(recent_ts, "observer/run-stopped"),
        _event(recent_ts, "observer/no-findings"),
        _event(old_ts, "delegation/skill-catalog-loaded"),
        _event(old_ts, "experiment/assigned"),
    ]
    _patch_learning_reader(monkeypatch, events)
    monkeypatch.setattr(model_kpis, "collect_model_kpis", lambda _p, since_hours: [])

    class _FakeStorage:
        def list_aspect(self, aspect: str):
            if aspect == "experiments":
                return [
                    SimpleNamespace(id="EXP-1", status="running"),
                    SimpleNamespace(id="EXP-2", status="draft"),
                    SimpleNamespace(id="EXP-3", status="closed"),
                    SimpleNamespace(id="SRC-9", status="draft"),
                ]
            return []

    fake_storage = _FakeStorage()
    metrics = model_kpis.collect_hermes_adaptives_kpis(
        tmp_path, since_hours=24.0, storage=fake_storage
    )

    assert metrics["skill_catalog_loads"] == 2
    assert metrics["skill_activations"] == 3
    assert metrics["experiment_eligible"] == 4
    assert metrics["experiment_assigned"] == 1
    assert metrics["experiment_assignment_rate_pct"] == 25.0
    assert metrics["active_experiments"] == 2
    assert metrics["total_experiments"] == 3
    assert metrics["observer_runs"] == 1
    assert metrics["observer_completed"] == 1
    assert metrics["observer_no_findings"] == 1

    table = model_kpis.format_hermes_adaptives_table(metrics)
    assert "Skills" in table
    assert "Experiments" in table
    assert "Observer" in table
    assert "25.0%" in table
    assert "2 / 3" in table

    monkeypatch.setattr(model_kpis, "_open_storage", lambda _p: fake_storage)
    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "24"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Hermes Adaptives KPIs" in out
    assert "Catalog loads (delegation/skill-catalog-loaded)" in out

    rc = model_kpis.main(
        ["--project-path", str(tmp_path), "--since-hours", "24", "--json"]
    )
    raw = capsys.readouterr().out
    payload = json.loads(raw[raw.index("{") :])
    assert rc == 0
    assert payload["hermes_adaptives"]["experiment_assignment_rate_pct"] == 25.0
    assert payload["hermes_adaptives"]["active_experiments"] == 2


def test_hygiene_kpis_filters_abstract_storage_via_element_changed_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    recent_ts = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    old_ts = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")

    summaries = [
        SimpleNamespace(
            id="SRC-IN-1",
            status="draft",
            attributes={},
            relationships={},
            covered_by=[],
            tags=[],
        ),
        SimpleNamespace(
            id="SRC-OUT-1",
            status="draft",
            attributes={},
            relationships={},
            covered_by=[],
            tags=[],
        ),
    ]
    elements = {
        "SRC-IN-1": SimpleNamespace(
            id="SRC-IN-1",
            content="short",
            parent=None,
            derived_from=[],
            covered_by=[],
            relationships={},
            provenance=None,
            attributes={},
        ),
    }

    class _AbstractStorage:
        def __init__(self) -> None:
            self.read_ids: list[str] = []

        def list_aspect(self, aspect: str):
            return summaries if aspect == "sources" else []

        def read_element(self, element_id: str):
            self.read_ids.append(element_id)
            return elements[element_id]

    fake_storage = _AbstractStorage()
    events = [
        _event(recent_ts, "element/changed", payload={"element_id": "SRC-IN-1"}),
        _event(old_ts, "element/changed", payload={"element_id": "SRC-OUT-1"}),
    ]
    _patch_learning_reader(monkeypatch, events)

    metrics = model_kpis.collect_hygiene_kpis(
        tmp_path, since_hours=24.0, storage=fake_storage
    )

    assert fake_storage.read_ids == ["SRC-IN-1"]
    assert metrics["recent_sources"] == 1
    assert metrics["micro_sources"] == 1
    assert metrics["micro_source_ratio"] == 100.0


@verifies("COM-3270")
def test_skipped_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-executed lifecycle terminations land in skipped_runs and are excluded
    from the coder_ok_pct denominator."""
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)

    def ts(minutes_ago: int) -> str:
        return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")

    def lifecycle(run_id: str, minutes_ago: int, **kwargs) -> list[tuple[str, dict]]:
        base = kwargs.pop("base_payload", {})
        events: list[tuple[str, dict]] = [
            (
                ts(minutes_ago),
                {
                    "kind": "run/start",
                    "agent": "coding",
                    "run_id": run_id,
                    "payload": {
                        "task_id": f"sample-task-{run_id}",
                        "attempt": 1,
                        "provider": "provider-a",
                        "model": "model-a",
                        **base,
                    },
                },
            )
        ]
        if kwargs.pop("with_call", False):
            events.append(
                (
                    ts(minutes_ago - 1),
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
                ts(max(minutes_ago - 2, 0)),
                {
                    "kind": "run/end",
                    "agent": "coding",
                    "run_id": run_id,
                    "payload": {
                        "task_id": f"sample-task-{run_id}",
                        "attempt": 1,
                        **kwargs.pop("end_payload", {}),
                    },
                },
            )
        )
        return events

    sample_events: list[tuple[str, dict]] = []
    # Executed and successful.
    sample_events += lifecycle(
        "run-ok", 30, with_call=True, end_payload={"status": "ok"}
    )
    # Non-executed lifecycle terminations.
    sample_events += lifecycle("run-deferred", 25, end_payload={"status": "deferred"})
    sample_events += lifecycle("run-cancelled", 20, end_payload={"status": "cancelled"})
    sample_events += lifecycle(
        "run-superseded", 15, end_payload={"status": "superseded"}
    )
    # Failed before completion with a plan-superseded error and no model output.
    sample_events += lifecycle(
        "run-plan-super",
        10,
        end_payload={"status": "failed", "error": "plan-superseded before completion"},
    )
    # Same shape but reported via the reason field.
    sample_events += lifecycle(
        "run-plan-closed",
        8,
        end_payload={"status": "failed", "reason": "plan-already-closed"},
    )
    # Genuine executed failure: no skip marker, still in the denominator.
    sample_events += lifecycle(
        "run-real-fail",
        6,
        end_payload={"status": "failed", "error": "crashed mid-edit"},
    )
    # Marker present but the model did produce output: not skipped.
    sample_events += lifecycle(
        "run-marked-with-output",
        4,
        with_call=True,
        end_payload={
            "status": "failed",
            "error": "plan-superseded after partial output",
        },
    )

    monkeypatch.setattr(
        model_kpis, "_iter_kpi_events", lambda _p, _lookback: sample_events
    )

    rows = model_kpis.collect_model_kpis(tmp_path, since_hours=1.0)

    assert len(rows) == 1
    row = rows[0]
    assert row["provider"] == "provider-a"
    assert row["model"] == "model-a"
    assert row["runs"] == 8
    assert row["skipped_runs"] == 5
    assert row["coder_ok"] == 1
    # The three genuine outcomes (one ok, two executed failures) remain in the
    # denominator: 1 / (8 - 5) ~= 33.3%.
    assert row["coder_ok_pct"] == 33.3


@verifies("COM-3270")
def test_skipped_runs_all_skipped_returns_zero_ok_pct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)
    end_ts = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
    sample_events = [
        (
            end_ts,
            {
                "kind": "run/end",
                "agent": "coding",
                "run_id": "run-only-deferred",
                "payload": {
                    "task_id": "sample-task-deferred",
                    "attempt": 1,
                    "provider": "provider-a",
                    "model": "model-a",
                    "status": "deferred",
                },
            },
        ),
    ]
    monkeypatch.setattr(
        model_kpis, "_iter_kpi_events", lambda _p, _lookback: sample_events
    )

    rows = model_kpis.collect_model_kpis(tmp_path, since_hours=1.0)

    assert len(rows) == 1
    assert rows[0]["runs"] == 1
    assert rows[0]["skipped_runs"] == 1
    assert rows[0]["coder_ok"] == 0
    assert rows[0]["coder_ok_pct"] == 0.0


@verifies("COM-3271")
def test_collect_model_kpis_separates_executed_skipped_and_provider_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify executed_runs, skipped_runs, provider_failures, coder_ok_pct over
    executed runs, backward-compatible keys, and skip/prov_err table columns."""
    from src.journal.kpis import _ModelStats

    st = _ModelStats(provider="provider-a", model="model-a")
    assert st.skipped_runs == 0
    assert st.provider_failures == 0

    model_kpis = _load_model_kpis()
    now = datetime.now(UTC)

    def ts(minutes_ago: int) -> str:
        return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")

    def lifecycle(
        run_id: str,
        minutes_ago: int,
        *,
        end_payload: dict,
        with_call: bool = False,
    ) -> list[tuple[str, dict]]:
        evs: list[tuple[str, dict]] = [
            (
                ts(minutes_ago),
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
            evs.append(
                (
                    ts(minutes_ago - 1),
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
                            "cost_usd": 0.20,
                            "duration_ms": 3000,
                        },
                    },
                )
            )
        evs.append(
            (
                ts(max(minutes_ago - 2, 0)),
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
        return evs

    sample_events: list[tuple[str, dict]] = []
    # 2 executed ok runs.
    sample_events += lifecycle(
        "run-ok-1", 50, with_call=True, end_payload={"status": "ok"}
    )
    sample_events += lifecycle(
        "run-ok-2", 45, with_call=True, end_payload={"status": "ok"}
    )
    sample_events.append(
        (
            ts(43),
            {
                "kind": "task/verify",
                "agent": "verify",
                "run_id": "run-ok-1",
                "payload": {
                    "task_id": "sample-task-run-ok-1",
                    "attempt": 1,
                    "verdict": "pass",
                },
            },
        )
    )
    # 4 skipped runs (deferred, cancelled, superseded, pre-completion plan-already-closed).
    sample_events += lifecycle("run-deferred", 40, end_payload={"status": "deferred"})
    sample_events += lifecycle("run-cancelled", 35, end_payload={"status": "cancelled"})
    sample_events += lifecycle(
        "run-superseded", 30, end_payload={"status": "superseded"}
    )
    sample_events += lifecycle(
        "run-plan-closed",
        25,
        end_payload={"status": "failed", "reason": "plan-already-closed"},
    )
    # 2 provider_failure runs (count in executed_runs and provider_failures).
    sample_events += lifecycle(
        "run-prov-1",
        20,
        end_payload={"status": "provider_failure", "error": "upstream 529"},
    )
    sample_events += lifecycle(
        "run-prov-2",
        15,
        end_payload={"status": "provider_failure", "error": "rate limited"},
    )
    # 1 genuine executed failure.
    sample_events += lifecycle(
        "run-fail", 10, end_payload={"status": "failed", "error": "bad patch"}
    )

    monkeypatch.setattr(
        model_kpis, "_iter_kpi_events", lambda _p, _lookback: sample_events
    )
    _patch_learning_reader(monkeypatch, [])

    rows = model_kpis.collect_model_kpis(tmp_path, since_hours=1.0)
    assert len(rows) == 1
    row = rows[0]

    # Backward-compatible keys preserved alongside new COM-3271 keys.
    assert row["provider"] == "provider-a"
    assert row["model"] == "model-a"
    assert row["runs"] == 9
    assert row["skipped_runs"] == 4
    assert row["executed_runs"] == 5
    assert row["executed_runs"] == row["runs"] - row["skipped_runs"]
    assert row["provider_failures"] == 2
    assert row["coder_ok"] == 2
    # 2 ok out of 5 executed runs (2 ok + 2 provider_failure + 1 failed) = 40.0%.
    assert row["coder_ok_pct"] == 40.0
    assert row["verified_tasks"] == 1
    assert row["verified_passed"] == 1
    assert row["task_success_pct"] == 100.0
    assert row["total_tokens"] == 600
    assert row["metered_cost_usd"] == 0.4
    assert row["effective_cost_usd"] == 0.4
    assert row["cost_per_ok_run_usd"] == 0.2

    # Direct _format_table check including a legacy dict lacking new keys.
    legacy_row = {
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
    table = model_kpis._format_table([row, legacy_row])
    lines = table.splitlines()
    headers = [cell.strip() for cell in lines[0].split("|")]
    assert "skip" in headers
    assert "prov_err" in headers
    first_cells = [cell.strip() for cell in lines[2].split("|")]
    second_cells = [cell.strip() for cell in lines[3].split("|")]
    assert first_cells[headers.index("runs")] == "9"
    assert first_cells[headers.index("skip")] == "4"
    assert first_cells[headers.index("ok")] == "2"
    assert first_cells[headers.index("ok%")] == "40.0%"
    assert first_cells[headers.index("prov_err")] == "2"
    assert second_cells[headers.index("skip")] == "0"
    assert second_cells[headers.index("prov_err")] == "0"
    assert all(len(line) == len(lines[0]) for line in lines)

    # CLI Markdown and JSON output via main().
    rc = model_kpis.main(["--project-path", str(tmp_path), "--since-hours", "1"])
    md_out = capsys.readouterr().out
    assert rc == 0
    assert "prov_err" in md_out
    assert "skip" in md_out

    rc = model_kpis.main(
        ["--project-path", str(tmp_path), "--since-hours", "1", "--json"]
    )
    raw_json = capsys.readouterr().out
    json_payload = json.loads(raw_json[raw_json.index("{") :])
    assert rc == 0
    assert json_payload["models"][0]["runs"] == 9
    assert json_payload["models"][0]["executed_runs"] == 5
    assert json_payload["models"][0]["skipped_runs"] == 4
    assert json_payload["models"][0]["provider_failures"] == 2
    assert json_payload["models"][0]["coder_ok_pct"] == 40.0
