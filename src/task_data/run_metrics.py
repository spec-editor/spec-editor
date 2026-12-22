"""``run_metrics`` — the class × arm table routing reads.

Three numbers per cell, all about the tasks whose **first** attempt used
that arm on that class, because that first step is the decision the table
exists to inform:

* ``first_attempt_success_rate`` — how often the first attempt succeeded;
* ``cost_usd_to_confirmed`` — what the whole task cost, over every attempt
  and its rework, for the tasks that reached ``confirmed``;
* ``partial_share`` — how often the first attempt came back ``partial``.

Most cells are thin, so every estimate is smoothed hierarchically: the
cell's own observations if there are at least ``min_observations`` of them,
otherwise the role × arm level, otherwise the global level. Each estimate
reports both its ``n`` and the ``level`` it came from, so a measured number
is never mistaken for a borrowed one.

A cell with no observations at any level is ``unknown`` — ``value=None`` —
and not ``0``. "Never tried" and "never worked" are opposite facts, and a
router that confuses them stops exploring.

Beside the table runs a second, flatter cut of the same records: one row per
``(role, model, effort)`` — :class:`RoleModelRow` — counting every attempt
that ran on that rung, its pass rate, what it cost in total and on average,
and how many tokens it spent. That is the cut the escalation ladder
(COM-061) is read in: ``sonnet``, then ``opus``/``medium``, then
``opus``/``high`` for one role over one period of runs, side by side, so a
rung that costs three times as much for the same pass rate is visible rather
than inferred. Unlike the class × arm table it counts *every* attempt, not
just the first of each task — an escalated second attempt is precisely the
observation the comparison is about — and it smooths nothing: a rung's
numbers are that rung's own.

A rung no attempt of which reported a cost is not an empty column but a
**collection defect**, and says so: :attr:`RoleModelRow.cost_missing`. The
cost of a run that was never measured cannot be told from zero by reading a
blank, and a ladder compared on blanks always finds the expensive rung free.

Beside the rungs sits :attr:`RunMetricsTable.attribution_categories` (COM-217):
a count per attribution category over every
*completed* attempt (one with a recorded ``outcome``) whose
``attribution_category`` has been folded in from a published ``task/attributed``
event. An attempt nobody has attributed yet contributes to no category —
absence here is "not attributed", never "attributed as nothing".


Beside both cuts sits a third, unrelated to either: :attr:`RunMetricsTable.replay_costs`,
one :class:`ReplayCostEntry` per COM-114 replay run (a candidate SOUL/skill
re-run against its benchmark set), built by :func:`replay_cost_entries` from
the coder replay run records
themselves. This is the price of *training*, not of serving a task — a
replay run consumes no user task and confirms nothing — so it is kept in its
own list rather than folded into the cells or rungs above, which are both
read purely off live :class:`~src.task_data.task_record.TaskRecord` attempts. A run
the budget cap or COM-115's early stop cut short is not dropped: its entry
carries whatever it actually spent, with :attr:`ReplayCostEntry.interrupted`
set, so the training price of a candidate that never finished is not lost
from the total either. :attr:`RunMetricsTable.training_cost_usd` is that
total, over every entry regardless of verdict — the component REQ-020 says
enters the cost objective J as an explicit-sign cost, not a cell of it.

Beside the rungs also sits :attr:`RunMetricsTable.manager_cost_by_class` (COM-408):
the role-manager's own cost, attributed to the tasks whose events triggered
it and aggregated by class — median, sum and ``n`` over one observation per
task, ``0`` included for a task no manager run ever touched. It is read off
:attr:`~src.task_data.task_record.TaskRecord.manager_cost_usd`, never mixed into
``cost_usd_to_confirmed`` above, which prices the executor alone.

"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.agents.role_alias import fold_role
from src.task_data.task_class import class_key
from src.task_data.task_record import UNKNOWN, Arm, Outcome, TaskRecord
from src.tracing import implements, implements_module

implements_module('COM-217', 'COM-092', 'COM-408', 'REQ-009', 'REQ-020', 'COM-609')


#: A coder replay run of the attribution extension (COM-638). The core never
#: imports the plugin, so the run is read by attribute only and
#: replay_cost_entries() compares its enums by value.
#:
CoderReplayRun = Any

#: Verify verdicts that close a task as passing. Cost is accumulated up to them.
PASSING_VERDICTS: frozenset[str] = frozenset({"confirmed", "pass"})


@implements("COM-092")
def is_passing_verdict(verdict: str | None) -> bool:
    """Whether a verification verdict counts as passing (confirmed or pass)."""

    return verdict in PASSING_VERDICTS


#: Observations a cell needs before its own number is trusted over the
#: number of the level above it.
DEFAULT_MIN_OBSERVATIONS = 5

#: Efforts from the cheapest rung to the dearest, which is the order the
#: ladder is read in. An effort outside the ladder — or none recorded —
#: sorts after all of them rather than in the middle of them.
_EFFORT_ORDER: tuple[str, ...] = ("low", "medium", "high", "xhigh")

__all__ = [
    "DEFAULT_MIN_OBSERVATIONS",
    "PASSING_VERDICTS",
    "Estimate",
    "EstimateLevel",
    "AttributionCategoryCount",
    "ManagerCostByClass",
    "ReplayCostEntry",
    "ReplayRunType",
    "RoleModelRow",
    "RunMetricsCell",
    "RunMetricsTable",
    "attribution_category_counts",
    "is_passing_verdict",
    "manager_cost_by_class",
    "replay_cost_entries",
    "role_model_metrics",
    "run_metrics",
]


class EstimateLevel(StrEnum):
    """Which level of the hierarchy an estimate was taken from."""

    CLASS = "class"
    ROLE = "role"
    GLOBAL = "global"


class Estimate(BaseModel):
    """One smoothed number, with the evidence behind it.

    ``value is None`` means unknown: nothing was observed at any level.
    ``n`` counts the observations of the level the value came from, not of
    the cell that asked for it.
    """

    model_config = ConfigDict(extra="forbid")

    value: float | None = None
    n: int = 0
    level: EstimateLevel | None = None

    @property
    def unknown(self) -> bool:
        """Whether this estimate rests on no observation at all."""

        return self.value is None


class RunMetricsCell(BaseModel):
    """One class × arm cell of the table."""

    model_config = ConfigDict(extra="forbid")

    class_key: str
    arm_key: str
    role: str
    arm: Arm
    first_attempt_success_rate: Estimate = Field(default_factory=Estimate)
    cost_usd_to_confirmed: Estimate = Field(default_factory=Estimate)
    partial_share: Estimate = Field(default_factory=Estimate)


@implements('REQ-009')
class RoleModelRow(BaseModel):
    """One ``(role, model, effort)`` rung, over every attempt that ran on it.

    ``pass_rate`` is the share of *graded* attempts that succeeded — an
    attempt whose outcome was never recorded has not ended, and counting it
    as a failure would make an unfinished run look like a bad rung.
    ``None`` when nothing on this rung was graded at all.

    The cost and token totals cover only the attempts that measured them
    (:attr:`cost_attempts`, :attr:`token_attempts`), and
    :attr:`cost_missing` says that no attempt of this rung measured a cost
    — the collection defect of REQ-009, not a rung that ran for free.

    """

    model_config = ConfigDict(extra="forbid")

    role: str
    model: str
    effort: str = UNKNOWN
    attempts: int = 0
    graded: int = 0
    passes: int = 0
    pass_rate: float | None = None
    cost_attempts: int = 0
    cost_usd_total: float | None = None
    cost_usd_avg: float | None = None
    token_attempts: int = 0
    tokens_total: int | None = None
    cost_missing: bool = True

    @property
    def rung(self) -> str:
        """The rung as the ladder names it — ``"opus/high"``."""

        return f"{self.model}/{self.effort}"


@implements('COM-217')
class AttributionCategoryCount(BaseModel):
    """How many completed attempts a given attribution category was folded
    into (COM-217).

    ``category`` is the plain string
    attribution category the attribution extension wrote to
    :attr:`~src.task_data.task_record.TaskRecord.attribution_category` — kept as a
    string here for the same reason as ``TaskRecord.attribution_category``
    itself: this module stays free of an import of the attribution layer.

    """

    model_config = ConfigDict(extra="forbid")

    category: str
    count: int


@implements('COM-408')
class ManagerCostByClass(BaseModel):
    """Cost of the role-manager, attributed to tasks of one class (COM-408).

    One row per task counts, whether or not the role-manager ever ran for
    it: a task closed by mechanical transitions alone contributes its
    ``0`` like any other, so ``n`` is the number of *tasks*, not of manager
    runs. ``median_cost_usd`` and ``sum_cost_usd`` are ``None`` only when
    ``n`` is ``0`` — no task of this class was observed in the period —
    which is the one case COM-408 calls unknown rather than zero.

    Reported beside, and never mixed into, :attr:`RunMetricsCell.cost_usd_to_confirmed`
    — that cell is the executor's cost, this row is the manager's overhead
    on the same tasks.

    """

    model_config = ConfigDict(extra="forbid")

    class_key: str
    median_cost_usd: float | None = None
    sum_cost_usd: float | None = None
    n: int = 0


class ReplayRunType(StrEnum):
    """What a :class:`ReplayCostEntry` prices — a replay run, or the training
    price the run rolls up into (REQ-020)."""

    REPLAY = "replay"
    LEARNING = "learning"


@implements('REQ-020')
class ReplayCostEntry(BaseModel):
    """One COM-114 replay run's cost, kept apart from live task costs (REQ-020).

    Built from one coder replay run
    by :func:`replay_cost_entries` — never from a
    :class:`~src.task_data.task_record.TaskRecord`, which is what every cell and rung
    above this instead reads. ``interrupted`` is set for a run the budget cap
    or COM-115's early stop cut short: such a run still carries whatever
    ``cost_usd`` it actually spent, and is never left out of the total on
    account of not having reached a normal verdict.

    """

    model_config = ConfigDict(extra="forbid")

    run_type: ReplayRunType
    candidate_id: str
    benchmark_set_id: str
    tasks_count: int
    cost_usd: float
    verdict: str | None
    interrupted: bool


@implements('REQ-020', 'COM-638', note="the plugin's StrEnums compared by value, so the")
def replay_cost_entries(
    runs: Iterable[CoderReplayRun],
    *,
    run_type: ReplayRunType = ReplayRunType.REPLAY,
) -> list[ReplayCostEntry]:
    """The training-cost entries (REQ-020) of ``runs``, one per run.

    Every run contributes an entry — a run still ``pending``/``running``
    included, at whatever it has spent so far — so a candidate's training
    price is never understated by waiting for a verdict that has not
    happened yet.

    """

    # core needs no import of the plugin (see the CoderReplayRun note above).
    interrupted_verdicts = frozenset({"aborted_by_budget", "rejected_early"})

    entries = []
    for run in runs:
        interrupted = (
            run.status == "aborted_by_budget" or run.verdict in interrupted_verdicts
        )
        entries.append(
            ReplayCostEntry(
                run_type=run_type,
                candidate_id=run.candidate_ref,
                benchmark_set_id=run.benchmark_set_id,
                tasks_count=len(run.task_record_refs),
                cost_usd=run.cost_usd,
                verdict=run.verdict.value if run.verdict is not None else None,
                interrupted=interrupted,
            )
        )
    return entries


@implements('COM-408')
class RunMetricsTable(BaseModel):
    """The whole table, in a fixed cell order, and its rungs (REQ-009)."""

    model_config = ConfigDict(extra="forbid")

    cells: list[RunMetricsCell] = Field(default_factory=list)
    #: The ``(role, model, effort)`` cut of the same records (REQ-009), by
    #: role, then by model, then by rising effort.
    by_role_model: list[RoleModelRow] = Field(default_factory=list)
    #: The training-cost cut (REQ-020): one entry per COM-114 replay run,
    #: never a cell or rung above, both of which are live-task-only.
    replay_costs: list[ReplayCostEntry] = Field(default_factory=list)
    #: The distribution of completed attempts across attribution categories
    #: (COM-217), sorted by category name. An attempt not yet attributed
    #: (``attribution_category is None``) contributes to no entry here.
    attribution_categories: list[AttributionCategoryCount] = Field(default_factory=list)
    #: The role-manager overhead per task, by class (COM-408) — kept apart
    #: from :attr:`cells`, whose ``cost_usd_to_confirmed`` is the executor's
    #: cost and never mixed with the manager's.
    #:
    manager_cost_by_class: list[ManagerCostByClass] = Field(default_factory=list)
    min_observations: int = DEFAULT_MIN_OBSERVATIONS

    @property
    def training_cost_usd(self) -> float:
        """The training-cost component of J (REQ-020): the $ sum of
        :attr:`replay_costs`, over every entry regardless of verdict.

        J subtracts this as a cost with an explicit sign; this property
        itself reports the plain, non-negative $ total spent.
        """

        return sum(entry.cost_usd for entry in self.replay_costs)

    def get(self, class_key_: str, arm_key: str) -> RunMetricsCell | None:
        """The cell of one class and arm, or ``None`` if it is not in the table."""

        for cell in self.cells:
            if cell.class_key == class_key_ and cell.arm_key == arm_key:
                return cell
        return None

    @implements('REQ-009')
    def rung(self, role: str, model: str, effort: str = UNKNOWN) -> RoleModelRow | None:
        """One rung's row, or ``None`` if that rung never ran.

        """

        for row in self.by_role_model:
            if row.role == role and row.model == model and row.effort == effort:
                return row
        return None

    @implements('REQ-009')
    def rungs(self, role: str) -> list[RoleModelRow]:
        """Every rung one role ran on, in the table's own order: by model,
        and within a model by rising effort — which is what puts
        ``sonnet`` beside ``opus``/``medium`` beside ``opus``/``high`` for
        the one role the ladder escalated.

        """

        return [row for row in self.by_role_model if row.role == role]


class _Observations:
    """The samples of one metric, bucketed by the three levels."""

    def __init__(self) -> None:
        self.by_cell: dict[tuple[str, str], list[float]] = {}
        self.by_role: dict[tuple[str, str], list[float]] = {}
        self.overall: list[float] = []

    def add(self, class_key_: str, role: str, arm_key: str, sample: float) -> None:
        self.by_cell.setdefault((class_key_, arm_key), []).append(sample)
        self.by_role.setdefault((role, arm_key), []).append(sample)
        self.overall.append(sample)

    def estimate(
        self, class_key_: str, role: str, arm_key: str, min_observations: int
    ) -> Estimate:
        """The smoothed estimate for one cell: class, then role, then global."""

        levels = (
            (EstimateLevel.CLASS, self.by_cell.get((class_key_, arm_key), [])),
            (EstimateLevel.ROLE, self.by_role.get((role, arm_key), [])),
            (EstimateLevel.GLOBAL, self.overall),
        )
        for level, samples in levels:
            if len(samples) >= min_observations:
                return Estimate(value=_mean(samples), n=len(samples), level=level)
        # Nothing reached the threshold. Each level up holds at least as
        # many samples as the one below, so the broadest level with any
        # observation is the best evidence left; with none anywhere the
        # answer is unknown, not zero.
        for level, samples in reversed(levels):
            if samples:
                return Estimate(value=_mean(samples), n=len(samples), level=level)
        return Estimate()


def _mean(samples: Sequence[float]) -> float:
    return sum(samples) / len(samples)


@implements("COM-092")
def _cost_to_confirmed(attempts: Sequence[TaskRecord]) -> float | None:
    """What the task cost up to and including the attempt that confirmed it.

    ``None`` when the task never reached a passing verdict, and also when it
    did but no cost was ever measured — an unmeasured task must not enter
    the average as a free one.
    """

    total = 0.0
    measured = False
    for record in attempts:
        if record.cost_usd is not None:
            total += record.cost_usd
            measured = True
        if record.rework_cost_usd is not None:
            total += record.rework_cost_usd
            measured = True
        if record.verify is not None and is_passing_verdict(record.verify.verdict):
            return total if measured else None
    return None


class _Rung:
    """The running sums of one ``(role, model, effort)`` row."""

    def __init__(self) -> None:
        self.attempts = 0
        self.graded = 0
        self.passes = 0
        self.cost_attempts = 0
        self.cost_total = 0.0
        self.token_attempts = 0
        self.tokens_total = 0

    def add(self, record: TaskRecord) -> None:
        self.attempts += 1
        if record.outcome is not None:
            self.graded += 1
            if record.outcome is Outcome.SUCCESS:
                self.passes += 1
        if record.cost_usd is not None:
            self.cost_attempts += 1
            self.cost_total += record.cost_usd
        if record.tokens is not None:
            self.token_attempts += 1
            self.tokens_total += record.tokens


@implements("COM-092")
def _effort_rank(effort: str) -> int:
    """Where one effort sits on the ladder; anything unladdered sorts last."""

    try:
        return _EFFORT_ORDER.index(effort)
    except ValueError:
        return len(_EFFORT_ORDER)


@implements('REQ-009')
def role_model_metrics(records: Iterable[TaskRecord]) -> list[RoleModelRow]:
    """The ``(role, model, effort)`` rows over ``records`` (REQ-009).

    Every attempt with an arm counts, including the second and third of a
    task: a rung is judged by what it did when it ran, and the attempts the
    ladder escalated into are the ones the comparison exists for. An
    attempt with no arm records no rung and is skipped.

    """

    rungs: dict[tuple[str, str, str], _Rung] = {}
    for record in records:
        if record.arm is None:
            continue
        key = (fold_role(record.role), record.arm.model, record.arm.effort or UNKNOWN)
        rungs.setdefault(key, _Rung()).add(record)

    rows: list[RoleModelRow] = []
    for role, model, effort in sorted(
        rungs, key=lambda key: (key[0], key[1], _effort_rank(key[2]), key[2])
    ):
        rung = rungs[(role, model, effort)]
        rows.append(
            RoleModelRow(
                role=role,
                model=model,
                effort=effort,
                attempts=rung.attempts,
                graded=rung.graded,
                passes=rung.passes,
                pass_rate=(rung.passes / rung.graded if rung.graded else None),
                cost_attempts=rung.cost_attempts,
                cost_usd_total=(rung.cost_total if rung.cost_attempts else None),
                cost_usd_avg=(
                    rung.cost_total / rung.cost_attempts if rung.cost_attempts else None
                ),
                token_attempts=rung.token_attempts,
                tokens_total=(rung.tokens_total if rung.token_attempts else None),
                # Not "this rung was free": nobody measured what it cost.
                cost_missing=rung.cost_attempts == 0,
            )
        )
    return rows


@implements('COM-217')
def attribution_category_counts(
    records: Iterable[TaskRecord],
) -> list[AttributionCategoryCount]:
    """The distribution of completed attempts across attribution categories
    (COM-217).

    A "completed" attempt is one with a recorded ``outcome`` — success,
    partial or failure all count, since attribution folds onto any of them
    once ``task/attributed`` has been published for the attempt. An attempt
    whose ``attribution_category`` is still ``None`` (the event has not been
    published or folded yet) contributes to no entry, rather than to some
    implicit "not attributed" bucket.

    """

    counts: dict[str, int] = {}
    for record in records:
        if record.outcome is None or record.attribution_category is None:
            continue
        counts[record.attribution_category] = (
            counts.get(record.attribution_category, 0) + 1
        )

    return [
        AttributionCategoryCount(category=category, count=counts[category])
        for category in sorted(counts)
    ]


@implements('COM-408')
def manager_cost_by_class(records: Iterable[TaskRecord]) -> list[ManagerCostByClass]:
    """The role-manager cost per task, aggregated by class (COM-408).

    ``records`` is grouped by task first — a task's own manager cost is
    read off its first attempt, the one the class key itself is read off
    (COM-090) — then every task contributes one observation to its class,
    ``0`` included for a task whose ``manager_cost_usd`` was never folded
    (``None``, same as "no manager run"). A class with no task at all in
    ``records`` is left out of the result rather than reported as zero.

    """

    by_class: dict[str, list[float]] = {}
    for records_of_task in _by_task(records).values():
        first = min(records_of_task, key=lambda r: r.attempt)
        key = class_key(first.role, first.task_class)
        by_class.setdefault(key, []).append(first.manager_cost_usd or 0.0)

    return [
        ManagerCostByClass(
            class_key=key,
            median_cost_usd=statistics.median(costs),
            sum_cost_usd=sum(costs),
            n=len(costs),
        )
        for key, costs in sorted(by_class.items())
    ]


def _by_task(records: Iterable[TaskRecord]) -> dict[str, list[TaskRecord]]:
    """``records`` grouped by ``task_id``."""

    by_task: dict[str, list[TaskRecord]] = {}
    for record in records:
        by_task.setdefault(record.task_id, []).append(record)
    return by_task


def run_metrics(
    records: Iterable[TaskRecord],
    *,
    min_observations: int = DEFAULT_MIN_OBSERVATIONS,
    replay_runs: Iterable[CoderReplayRun] = (),
) -> RunMetricsTable:
    """The class × arm table over ``records``, and their rungs (REQ-009).

    Tasks whose first attempt records no arm are skipped: they belong to no
    column. An empty input gives an empty table rather than a table of
    zeros.

    ``replay_runs`` populates :attr:`RunMetricsTable.replay_costs` (REQ-020)
    — the training-cost entries, kept apart from ``records`` because a
    replay run is never itself a :class:`~src.task_data.task_record.TaskRecord`.
    """

    collected = [
        record.model_copy(update={"role": fold_role(record.role)})
        if fold_role(record.role) != record.role
        else record
        for record in records
    ]
    attempts_by_task: dict[str, list[TaskRecord]] = {}
    for record in collected:
        attempts_by_task.setdefault(record.task_id, []).append(record)

    success = _Observations()
    partial = _Observations()
    cost = _Observations()
    cells: dict[tuple[str, str], RunMetricsCell] = {}

    for task_id in sorted(attempts_by_task):
        attempts = sorted(attempts_by_task[task_id], key=lambda r: r.attempt)
        first = attempts[0]
        if first.arm is None:
            continue
        key = class_key(first.role, first.task_class)
        arm_key = first.arm.key
        cells.setdefault(
            (key, arm_key),
            RunMetricsCell(
                class_key=key, arm_key=arm_key, role=first.role, arm=first.arm
            ),
        )

        if first.outcome is not None:
            success.add(
                key,
                first.role,
                arm_key,
                1.0 if first.outcome is Outcome.SUCCESS else 0.0,
            )
            partial.add(
                key,
                first.role,
                arm_key,
                1.0 if first.outcome is Outcome.PARTIAL else 0.0,
            )
        confirmed_cost = _cost_to_confirmed(attempts)
        if confirmed_cost is not None:
            cost.add(key, first.role, arm_key, confirmed_cost)

    table = RunMetricsTable(
        cells=[],
        by_role_model=role_model_metrics(collected),
        replay_costs=replay_cost_entries(replay_runs),
        attribution_categories=attribution_category_counts(collected),
        manager_cost_by_class=manager_cost_by_class(collected),
        min_observations=min_observations,
    )
    for key, arm_key in sorted(cells):
        cell = cells[(key, arm_key)]
        cell.first_attempt_success_rate = success.estimate(
            key, cell.role, arm_key, min_observations
        )
        cell.cost_usd_to_confirmed = cost.estimate(
            key, cell.role, arm_key, min_observations
        )
        cell.partial_share = partial.estimate(key, cell.role, arm_key, min_observations)
        table.cells.append(cell)
    return table
