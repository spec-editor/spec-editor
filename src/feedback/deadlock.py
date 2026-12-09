"""Deterministic technical-deadlock detector."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from src.journal.models import JournalEvent
from src.journal.store import append_event
from src.tracing import implements_module

implements_module("COM-467")


DEADLOCK_EVENT_KIND = "deadlock/detected"
DEFAULT_DEADLOCK_THRESHOLD = 3


@dataclass(frozen=True)
class Attempt:
    """One failed attempt: a failure signature and a code fingerprint."""

    failure: str
    code_hash: str


@dataclass(frozen=True)
class DeadlockDecision:
    action: str  # "replan" | "question"
    task_id: str
    attempts: int
    failure: str


def detect_deadlock(
    project_path: str | Path,
    task_id: str,
    attempts: Sequence[Attempt],
    *,
    threshold: int = DEFAULT_DEADLOCK_THRESHOLD,
    action: str = "question",
) -> DeadlockDecision | None:
    """Return a replan/question decision when the last ``threshold`` attempts
    failed identically with unchanged code, and record ``deadlock/detected``."""
    if action not in ("replan", "question"):
        raise ValueError(f"action must be 'replan' or 'question', got {action!r}")
    if threshold < 1 or len(attempts) < threshold:
        return None
    tail = attempts[-threshold:]
    if len({(a.failure, a.code_hash) for a in tail}) != 1:
        return None
    decision = DeadlockDecision(action, task_id, threshold, tail[-1].failure)
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    append_event(
        project_path,
        JournalEvent(
            seq=1,
            ts=ts,
            kind=DEADLOCK_EVENT_KIND,
            elements=[task_id],
            payload={
                "action": action,
                "attempts": threshold,
                "failure": decision.failure,
            },
        ),
    )
    return decision
