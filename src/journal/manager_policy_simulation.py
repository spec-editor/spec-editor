"""Replay one journal day through the deterministic part of the manager policy."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.journal.native_streams import iter_events as _native_journal_iter
from src.journal.native_streams import source_policy as _native_source_policy
from src.tracing import implements, implements_module

from .reader import JournalReader

implements_module("COM-351")


DECISION_POINT_KIND = "manager/decision_point"
NEEDS_MODEL = "requires_model"


class SimulationError(ValueError):
    """Unknown policy version or a day without journal records."""


def _policy_dir(project_path: str | Path) -> Path:
    return Path(project_path) / "manager_policy"


def _load_rules(project_path: str | Path, policy_version: int) -> list[dict[str, Any]]:
    path = _policy_dir(project_path) / "versions" / f"{policy_version}.json"
    if not path.is_file():
        raise SimulationError(f"policy version {policy_version} does not exist")
    return list(json.loads(path.read_text(encoding="utf-8")).get("rules", []))


def _evaluate(rules: list[dict[str, Any]], inputs: dict[str, Any]) -> dict[str, Any]:
    """First rule whose ``when`` equals the recorded inputs decides; else needs a model."""
    for rule in rules:
        when = rule.get("when") or {}
        if all(inputs.get(k) == v for k, v in when.items()):
            return {
                "status": "decided",
                "rule": rule.get("id"),
                "decision": rule.get("decision"),
            }
    return {"status": NEEDS_MODEL, "rule": None, "decision": None}


@implements("COM-351")
def simulate_day(project_path: str | Path, date: str, policy_version: int) -> str:
    """Run ``date`` (YYYY-MM-DD) through ``policy_version``; return the run id.

    Reads only journal events and the version file, makes no model call, and
    writes only the run record. Errors raise before any record is created.


    """
    rules = _load_rules(project_path, policy_version)
    events = [
        e
        for e in _native_journal_iter(
            JournalReader(project_path),
            kinds=[DECISION_POINT_KIND],
            since_ts=f"{date}T00:00:00.000Z",
            until_ts=f"{date}T23:59:59.999Z",
        )
        if e.ts.startswith(date)
    ]
    if not events:
        raise SimulationError(f"no journal records for {date}")
    points = []
    for e in events:
        inputs = (e.payload or {}).get("inputs") or {}
        points.append(
            {
                "seq": e.seq,
                "inputs": inputs,
                "operator_decision": (e.payload or {}).get("operator_decision"),
                **_evaluate(rules, inputs),
            }
        )
    runs = _policy_dir(project_path) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_id = f"RUN-{len(list(runs.glob('RUN-*.json'))) + 1}"
    record = {
        "run_id": run_id,
        "date": date,
        "policy_version": policy_version,
        "decisions": points,
        "model_calls": 0,
    }
    (runs / f"{run_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return run_id


@implements("COM-351")
def get_run(project_path: str | Path, run_id: str) -> dict[str, Any]:
    """Return the run record: date, version, per-point decisions, model calls."""
    path = _policy_dir(project_path) / "runs" / f"{run_id}.json"
    if not path.is_file():
        raise SimulationError(f"run {run_id} does not exist")
    return json.loads(path.read_text(encoding="utf-8"))


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    simulate_day,
    "e90bac86258bb75d5fd5b86e4822273363beed900f906528820d5a9a8deaa027",
    "820567959018d84bf81bfb8f6dcf589d90f7c2d56b799a1ba10ff9826a463e49",
)
