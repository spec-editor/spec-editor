"""Shared builders for the routing-calibrator tests."""

from __future__ import annotations

from data.routing_calibrator import Ladder, Step
from data.task_record import Arm, TaskClass, TaskDifficulty, TaskRecord, VerifyResult

CHEAP = Step(key="sonnet/medium", cost_usd=1.0, strength=1)
MID = Step(key="opus/medium", cost_usd=4.0, strength=2)
STRONG = Step(key="opus/high", cost_usd=9.0, strength=3)

SHORT_LADDER = Ladder(key="short", steps=[CHEAP])
FULL_LADDER = Ladder(key="full", steps=[CHEAP, MID, STRONG])


def make_record(
    *,
    task_id: str,
    attempt: int = 1,
    role: str = "coder",
    risk: str = "low",
    model: str = "sonnet",
    effort: str = "medium",
    verdict: str | None = "confirmed",
    cost_usd: float | None = 1.0,
    rework_cost_usd: float | None = None,
    difficulty: TaskDifficulty | None = None,
) -> TaskRecord:
    """One task record, verified unless ``verdict`` is ``None``.

    ``difficulty`` is the pre-start estimate the attempt started under, as the
    thresholds in force at the time scored it (COM-337); ``None`` for an
    attempt started before any estimate was made.
    """

    return TaskRecord(
        task_id=task_id,
        plan_id="plan-1",
        role=role,
        attempt=attempt,
        **{"class": TaskClass(size="s", novelty="known", risk=risk, domain="core")},
        arm=Arm(provider="anthropic", model=model, effort=effort),
        difficulty=difficulty,
        cost_usd=cost_usd,
        rework_cost_usd=rework_cost_usd,
        verify=None if verdict is None else VerifyResult(verdict=verdict),
    )
