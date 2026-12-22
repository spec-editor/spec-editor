from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from src.cli.commands_adaptation import adaptation_group, collect_bootstrap_candidates


def test_collect_bootstrap_candidates_handles_live_and_explicit_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.journal.store.is_unified_store", lambda _p: True)

    fake_events = [
        SimpleNamespace(
            kind="task/failed",
            agent="coding",
            run_id="t1",
            payload={
                "role": "coding",
                "task_id": "t1",
                "error": "revision_digest_mismatch",
            },
        ),
        SimpleNamespace(
            kind="task/failed",
            agent="coding",
            run_id="t2",
            payload={
                "role": "coding",
                "task_id": "t2",
                "error": "revision_digest_mismatch",
            },
        ),
        SimpleNamespace(
            kind="task/failed",
            agent="coding",
            run_id="t3",
            payload={"role": "coding", "task_id": "t3", "error": "superseded"},
        ),
        SimpleNamespace(
            kind="task/failed",
            agent="coding",
            run_id="t4",
            payload={"role": "coding", "task_id": "t4", "error": "superseded"},
        ),
        SimpleNamespace(
            kind="task/attributed",
            agent="coding",
            run_id="t5",
            payload={"role": "coding", "task_id": "t5", "category": "brief_spec"},
        ),
        SimpleNamespace(
            kind="task/attributed",
            agent="coding",
            run_id="t6",
            payload={"role": "coding", "task_id": "t6", "category": "brief_spec"},
        ),
    ]

    class _FakeReader:
        def __init__(self, _project_path: Path) -> None:
            pass

        def iter_events(self, *, kinds, since_ts):
            assert "task/failed" in kinds
            return fake_events

    monkeypatch.setattr("src.journal.reader.JournalReader", _FakeReader)

    candidates = collect_bootstrap_candidates(tmp_path, since_days=7.0)
    assert len(candidates) == 2
    reasons = {c["reason"] for c in candidates}
    assert reasons == {"recurring_failure_signature", "brief_spec_attribution"}
    assert all("superseded" not in str(c["failure_signature"]) for c in candidates)

    runner = CliRunner()
    res = runner.invoke(
        adaptation_group,
        [
            "bootstrap",
            "--path",
            str(tmp_path),
            "--since-days",
            "7",
            "--dry-run",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    raw = res.output
    payload = json.loads(raw[raw.index("{") :])
    assert payload["dry_run"] is True
    assert payload["applied_count"] == 0
    assert len(payload["candidates"]) == 2
