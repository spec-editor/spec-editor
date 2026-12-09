"""Operator-driven activation, rejection and rollback of manager policy versions.

Every decision is judged from COM-351 run records alone and makes no
model call; each one is journaled with the run ids and versions before/after.


"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

from .manager_policy_simulation import NEEDS_MODEL, get_run
from .manager_policy_versions import (
    CANDIDATE,
    get_active,
    read_state,
    read_version,
    write_state,
)

implements_module("COM-413")


ACTIVATED_KIND = "manager_policy/activated"
REJECTED_KIND = "manager_policy/rejected"
ROLLED_BACK_KIND = "manager_policy/rolled_back"


class ActivationError(ValueError):
    """Call refused: no paired runs, a worsening run, or nothing to roll back to."""


def _divergences(run: dict[str, Any]) -> int:
    return sum(
        1
        for p in run["decisions"]
        if p.get("operator_decision") is not None
        and p["status"] != NEEDS_MODEL
        and p["decision"] != p["operator_decision"]
    )


def _worsened(candidate: dict[str, Any], active: dict[str, Any]) -> bool:
    if _divergences(candidate) > _divergences(active):
        return True
    decided = {p["seq"] for p in active["decisions"] if p["status"] != NEEDS_MODEL}
    return any(
        p["status"] == NEEDS_MODEL and p["seq"] in decided
        for p in candidate["decisions"]
    )


def _paired_runs(
    project_path: str | Path, candidate_version: int, run_ids: list[str]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    active = get_active(project_path)
    runs = [get_run(project_path, r) for r in run_ids]
    by_active = {r["date"]: r for r in runs if r["policy_version"] == active}
    cand = [r for r in runs if r["policy_version"] == candidate_version]
    pairs = [(c, by_active[c["date"]]) for c in cand if c["date"] in by_active]
    if not pairs or len(pairs) != len(cand):
        raise ActivationError(
            f"candidate {candidate_version} needs runs paired with active {active} on the same days"
        )
    return pairs


def _journal(project_path: str | Path, kind: str, payload: dict[str, Any]) -> None:
    from src.tracing import emit_op_event

    emit_op_event(
        kind,
        "info",
        kind,
        payload,
        project_path=project_path,
        agent="operator",
        element_id="COM-413",
        delivery=True,
        operation=kind,
        outcome="ok",
    )


@implements("COM-413")
def activate(
    project_path: str | Path, candidate_version: int, run_ids: list[str]
) -> int:
    """Make ``candidate_version`` active if no paired day got worse; return it."""
    if read_version(project_path, candidate_version)["status"] != CANDIDATE:
        raise ActivationError(f"version {candidate_version} is not a candidate")
    pairs = _paired_runs(project_path, candidate_version, run_ids)
    worse = sorted(c["date"] for c, a in pairs if _worsened(c, a))
    if worse:
        raise ActivationError(f"candidate {candidate_version} worsens days {worse}")
    before = get_active(project_path)
    state = read_state(project_path)
    state["history"] = [*state.get("history", []), before]
    state["active"] = candidate_version
    write_state(project_path, state)
    _journal(
        project_path,
        ACTIVATED_KIND,
        {
            "run_ids": list(run_ids),
            "version_before": before,
            "version_after": candidate_version,
        },
    )
    return candidate_version


@implements("COM-413")
def reject(
    project_path: str | Path, candidate_version: int, run_ids: list[str]
) -> None:
    """Mark ``candidate_version`` rejected; the active version is untouched."""
    if read_version(project_path, candidate_version)["status"] != CANDIDATE:
        raise ActivationError(f"version {candidate_version} is not a candidate")
    state = read_state(project_path)
    state["rejected"] = [*state.get("rejected", []), candidate_version]
    write_state(project_path, state)
    active = get_active(project_path)
    _journal(
        project_path,
        REJECTED_KIND,
        {
            "run_ids": list(run_ids),
            "rejected_version": candidate_version,
            "version_before": active,
            "version_after": active,
        },
    )


@implements("COM-413")
def rollback(project_path: str | Path) -> int:
    """Restore the previously active version; return its number."""
    state = read_state(project_path)
    history = list(state.get("history", []))
    if not history:
        raise ActivationError("no previous active version to roll back to")
    before = get_active(project_path)
    state["active"] = history.pop()
    state["history"] = history
    write_state(project_path, state)
    _journal(
        project_path,
        ROLLED_BACK_KIND,
        {"run_ids": [], "version_before": before, "version_after": state["active"]},
    )
    return state["active"]
