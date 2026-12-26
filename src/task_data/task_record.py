"""``TaskRecord`` — one attempt of one delivery task — and its store.

A task record is the single row the whole cost layer learns from: what the
task was (identification and ``class``), which arm ran it, how the attempt
ended, what it cost, what verification said, and which past tasks it looked
like. It is history, not model: it lives in the ``task_records``
projection and is never written back into ``aspects/``.

Two invariants carry the module:

* ``(task_id, attempt)`` is unique. The record is assembled from several
  events — ``run/start``, ``run/end``, ``task/failed``, ``evaluation/run``,
  ``gate/decision``, the coder run log — arriving at different times, so
  :meth:`TaskRecordStore.upsert` merges into the existing row instead of
  appending a second one. Replaying the same event twice changes nothing.
* A missing metric is ``None``, and ``None`` is not ``0``. "No cost was
  measured" and "the attempt cost nothing" are different facts, and the
  statistics in :mod:`src.task_data.run_metrics` depend on telling them apart, so no
  metric here defaults to a number.

What is decided at the start of the attempt — the class key (COM-090), the
pre-start difficulty estimate (COM-337), the arm, the neighbours, the skill
the role was given to try (COM-111) — is frozen there:
:meth:`TaskRecordStore.upsert` never lets a later event rewrite it, because a
key recomputed after the fact would describe a decision nobody made.

A trial run of a newly picked skill is one of these records and nothing
else (COM-111): it carries its own ``attempt`` number — so it spends the
task's attempt budget the way every other row here does — plus
:attr:`TaskRecord.trial_run` and the :class:`SkillSource` the skill came
from, which is what tells the trial apart afterwards without taking it out
of the history. :func:`migrate_attempt_history` brings a history file
written before those two fields up to the current schema.

A row whose ``outcome`` is :attr:`Outcome.FAILED` says one more thing
(COM-282): the class of the failure, the engine cycle it was recorded in,
and the :class:`NextAction` the delivery manager assigned the task in that
cycle. :attr:`TaskRecord.next_action_assigned` is the flag those three
amount to — and :attr:`NextAction.AWAITING_HUMAN` is deliberately not one
of them, because waiting for an answer is not an action while the manager's
own remedies are unspent. The rule reading them is
``failed_task_next_action``.

The record also carries the ``run_id`` of the role run that produced the
attempt (COM-033), written onto it by
:class:`~src.llm.gateway.LlmGateway` before the first request: the row and
the run log of the prompts it was made of are read together, off one id.

"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.tracing import implements, implements_module

implements_module(
    "ENT-009",
    "MOD-017",
    "COM-033",
    "COM-111",
    "COM-282",
    "COM-345",
    "COM-408",
    "COM-454",
)


#: Value of a class facet that could not be derived from the available data.
#: A facet may stay unknown — it never blocks the start of a task (COM-090).
UNKNOWN = "unknown"

__all__ = [
    "COUNTS_AS_NEXT_ACTION",
    "UNKNOWN",
    "Arm",
    "CodingMode",
    "DifficultyBand",
    "FacetSource",
    "ManagerRunReason",
    "Neighbour",
    "NextAction",
    "Outcome",
    "SkillSource",
    "TaskClass",
    "TaskDifficulty",
    "TaskRecord",
    "TaskRecordStore",
    "VerifyResult",
    "content_hash",
    "merge_records",
    "migrate_attempt_history",
]


@implements("COM-454")
class CodingMode(StrEnum):
    """The coder context mode of the plan this attempt's task belongs to
    (COM-361, COM-454): ``shared_session`` — the plan's subtasks run in one
    CLI session, each continuing the last; ``fresh_session`` — every
    subtask runs in its own process with no carried context. Carried on
    the attempt so the offline comparison (SRC-BUG-137) can read it
    straight off ``task_records`` instead of joining back to the plan.

    """

    SHARED_SESSION = "shared_session"
    FRESH_SESSION = "fresh_session"


class Outcome(StrEnum):
    """How one attempt ended.

    ``EXHAUSTED`` is the end of the *task*, not of a run: the attempts
    ceiling of the class was reached, so no further step was launched
    (REQ-019). It is recorded on the attempt that was refused, which is what
    tells "we stopped trying" apart from "the last try failed".
    """

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    EXHAUSTED = "exhausted"


class FacetSource(StrEnum):
    """Where the value of one class facet came from.

    Recorded per facet so that statistics never silently mix a facet an
    analyst estimated with one a cheap model guessed (REQ-018).
    """

    DETERMINISTIC = "deterministic"
    LLM = "llm"


@implements("COM-337")
class DifficultyBand(StrEnum):
    """How hard a task looked before its first attempt (COM-337).

    Three bands and no number of its own: the band is what a caller routes
    on, the score behind it is carried for analysis only. Computed by
    :mod:`data.task_difficulty` from the record's own fields, never by a
    model.

    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@implements("COM-337")
class TaskDifficulty(BaseModel):
    """The pre-start difficulty estimate of a task and what it was read from.

    It sits beside :attr:`TaskRecord.task_class` and does not replace it: the
    class key stays the statistics key it always was, and this is the extra
    reading of *this* task the key cannot give — the size, how many modules it
    touches, whether it was handed an execution path and tests, and how work
    like it failed before.

    ``features`` is the whole list the ``score`` was computed from, in
    :data:`~data.task_difficulty.DIFFICULTY_FEATURES` order, each value either
    derived or :data:`UNKNOWN`. ``incomplete`` is "at least one feature stayed
    unknown": the estimate is then partial, which is a normal estimate — it
    never blocks a start.

    """

    model_config = ConfigDict(extra="forbid")

    score: int = 0
    band: DifficultyBand = DifficultyBand.LOW
    features: dict[str, str] = Field(default_factory=dict)
    incomplete: bool = True
    #: Whether the task's own record names code-level instructions — a target
    #: ``path``, what to change in it and the existing function/class it
    #: extends or replaces. ``True``/``False`` when the plan task states the
    #: three fields (COM-338); ``None`` when the plan task uses none of them,
    #: so the band-based estimate above decides instead.
    code_level_hints: bool | None = None


@implements("COM-111")
class SkillSource(StrEnum):
    """Where the skill the attempt was run with was taken from (COM-111).

    ``CATALOG`` — it was already in the skills catalog; ``EXTERNAL_SEARCH``
    — it was found outside it; ``GENERATED`` — it was written for this task.
    The three are kept apart because a trial run says nothing useful about
    the picking unless the history also says what was picked and from where.

    """

    CATALOG = "catalog"
    EXTERNAL_SEARCH = "external_search"
    GENERATED = "generated"


@implements("COM-345", "COM-408")
class ManagerRunReason(StrEnum):
    """Why one prompted run of the role-manager was launched for a task (COM-345, COM-408).

    The closed set COM-345 gives the manager: it drafts the plan, it is
    asked to make sense of a failure, or it is the class C/D gate. Nothing
    outside these three ever calls the model for a task event — a
    mechanical transition the deterministic engine makes on its own (COM-344)
    records no run and so no reason.

    """

    PLAN = "plan"
    FAILURE_ANALYSIS = "failure_analysis"
    GATE_CD = "gate_cd"


@implements("COM-282")
class NextAction(StrEnum):
    """What a task in status ``failed`` was assigned as its next action (COM-282).

    Three of these are what COM-282 counts: the delivery manager applied a
    remedy of its own closed set (COM-281), the plan was parked (COM-242), or
    an escalation was written up. ``AWAITING_HUMAN`` is the fourth and it is
    the one that does *not* count — a failed task left waiting for an answer
    while the manager still has an unspent remedy has been assigned nothing,
    which is exactly the state the requirement calls a defect. Once the set
    *is* spent the wait is the written-up escalation and is recorded as
    ``ESCALATION``, so no value here means "waiting, but legitimately".

    """

    REMEDY_APPLIED = "remedy_applied"
    PLAN_PARKED = "plan_parked"
    ESCALATION = "escalation"
    #: Waiting for the human — not an action, see above.
    AWAITING_HUMAN = "awaiting_human"


#: The assignments that satisfy COM-282. The flag
#: :attr:`TaskRecord.next_action_assigned` is membership in this set and
#: nothing else: a separate boolean beside the type could disagree with it,
#: and then neither would say what the task actually got.
#:
#:
COUNTS_AS_NEXT_ACTION: frozenset[NextAction] = frozenset(
    {
        NextAction.REMEDY_APPLIED,
        NextAction.PLAN_PARKED,
        NextAction.ESCALATION,
    }
)


def content_hash(content: bytes | str) -> str:
    """The identity of a changed file: a hash of its content, not its path.

    ``files_changed`` is keyed by content so that the same edit made to a
    renamed or moved file counts as the same change.
    """

    data = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


class TaskClass(BaseModel):
    """The ``class`` group of a task record.

    ``size``, ``novelty``, ``risk`` and ``domain`` are the facets the class
    key is built from (together with the role, which lives in the
    identification group); the rest describe the shape of the work and are
    carried for analysis. Every facet may be :data:`UNKNOWN`.

    ``n_ac`` is ``None`` when the number of acceptance criteria was never
    established — which is not the same as a task with zero criteria.
    """

    model_config = ConfigDict(extra="forbid")

    size: str = UNKNOWN
    novelty: str = UNKNOWN
    risk: str = UNKNOWN
    modules: list[str] = Field(default_factory=list)
    aspect: str | None = None
    element_type: str | None = None
    domain: str = UNKNOWN
    n_ac: int | None = None
    ac_kinds: list[str] = Field(default_factory=list)
    facet_sources: dict[str, FacetSource] = Field(default_factory=dict)


class Arm(BaseModel):
    """What was pulled to run the attempt — the unit statistics compare.

    An arm is the whole configuration, not just the model: two runs of the
    same model with different skills or a different SOUL version are
    different arms and are counted apart.

    ``account_id`` is the pool entry ``ModelPool.acquire`` returned in
    failover order (COM-123), carried so that the choice can be reproduced from the record alone. It
    is deliberately *not* part of :attr:`key`: two accounts of the same
    model are interchangeable for rotation (FIE-028), so counting them as
    two arms would split the statistics of one configuration in half.
    """

    model_config = ConfigDict(extra="forbid")

    account_id: str | None = None
    provider: str
    model: str
    effort: str | None = None
    skills: list[str] = Field(default_factory=list)
    soul_version: str | None = None
    brief_version: str | None = None

    @classmethod
    @implements("COM-123")
    def from_pool_entry(cls, entry: Any, **fields: Any) -> Arm:
        """The arm of a pool selection — account, provider and model (COM-123).

        ``entry`` is a :class:`~src.providers.model_registry.ModelRegistryEntry`;
        it is taken structurally so that this module, which is history and
        not runtime, keeps no import of the provider layer.

        """

        return cls(
            account_id=entry.account_id or None,
            provider=entry.provider,
            model=entry.model,
            **fields,
        )

    @property
    def key(self) -> str:
        """Stable identity of this arm, used as a column of the metrics table."""

        return "|".join(
            (
                f"provider={self.provider}",
                f"model={self.model}",
                f"effort={self.effort or UNKNOWN}",
                f"skills={','.join(sorted(self.skills)) or '-'}",
                f"soul={self.soul_version or UNKNOWN}",
                f"brief={self.brief_version or UNKNOWN}",
            )
        )


class VerifyResult(BaseModel):
    """What the tester said about the attempt."""

    model_config = ConfigDict(extra="forbid")

    verdict: str
    failed_ac: list[str] = Field(default_factory=list)


class Neighbour(BaseModel):
    """A past attempt that looked like this one (COM-091).

    Carries the outcome, the cost and the arm of the past attempt, so the
    caller can read "how did each arm do on work like this" straight off
    the record without a second lookup.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    attempt: int
    outcome: Outcome | None = None
    #: The class of the past attempt's failure, as :attr:`TaskRecord.failure_class`
    #: spells it — the "how did work like this fail before" the pre-start
    #: difficulty estimate reads (COM-337). ``None`` for a neighbour that did
    #: not fail, and for one nobody classified.
    failure_class: str | None = None
    cost_usd: float | None = None
    arm: Arm | None = None
    similarity: float | None = None


@implements("COM-2959", "COM-454", "FIE-029", "MOD-023", "COM-040", "COM-408")
class TaskRecord(BaseModel):
    """One attempt of one task, with all seven mandatory field groups.

    ``goal`` and ``element_titles`` are the text the neighbour search
    embeds (COM-091); they are kept on the record so the history index is a
    pure function of what was stored, with nothing to re-fetch.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # ── identification ──
    task_id: str
    plan_id: str
    element_ids: list[str] = Field(default_factory=list)
    role: str

    #: The run of the role that produced this attempt, as
    #: :class:`~src.llm.gateway.LlmGateway` minted it *before* the first
    #: request — the same id as the attempt's ``logs/llm-runs/<role>/<run_id>
    #: .jsonl`` file, its ``run/transcript`` events and the role decision
    #: event the run published (COM-033). It is what joins a stored attempt
    #: to the prompts and responses it was made of, so it is frozen at start
    #: like the rest of that group: a later event describing the attempt may
    #: not point it at another run. ``None`` for an attempt recorded outside
    #: a gateway run — no run log exists to point at.
    run_id: str | None = None

    # ── class (frozen at attempt start) ──
    task_class: TaskClass = Field(default_factory=TaskClass, alias="class")

    #: How hard the task looked before the first attempt was launched, and the
    #: features that reading was computed from (COM-337). Written once, before
    #: the start, by :func:`data.task_difficulty.estimate_difficulty`; frozen
    #: with the rest of that group, because an estimate recomputed after the
    #: attempt would describe a task nobody decided anything about. ``None``
    #: when no estimate was made — it complements the class key and is not
    #: required for the task to start.
    difficulty: TaskDifficulty | None = None

    # ── arm (frozen at attempt start) ──
    arm: Arm | None = None
    #: The arm was picked by the cold-start heuristic — fewer than N
    #: confirmed outcomes in the class, so no statistics and no sampling
    #: were involved (COM-100). Carried so later evaluations can tell a
    #: heuristic choice from one the policy actually reasoned about.
    cold_start: bool = False

    # ── the skill the attempt was given (frozen at attempt start) ──
    #: Where the skill the role ran with came from (COM-111). ``None`` when
    #: no skill was picked for this attempt — the role ran with the vector
    #: it already had.
    skill_source: SkillSource | None = None
    #: This attempt is the trial run of a newly picked skill (COM-111). The
    #: run is an ordinary rung of the escalation ladder — it has an
    #: ``attempt`` number of its own and so spends the attempt budget — and
    #: this flag is only what marks it as the one the skill was tried on:
    #: on ``outcome`` ``success`` the skill stays in the role's vector, on
    #: any other outcome it is not kept and the ladder goes on.
    trial_run: bool = False

    # ── course of the attempt ──
    attempt: int
    outcome: Outcome | None = None
    stop_reason: str | None = None
    attribution: str | None = None
    #: The coder context mode of this attempt's plan (COM-361, COM-454):
    #: ``None`` when nothing has folded it onto the attempt yet — not the
    #: same as either enum value, and never defaulted to one on read.
    #:
    coding_mode: CodingMode | None = None
    #: Project key the journal writer stamped on the attempt's events
    #: (FIE-028, FIE-029); the cost report and the Ops economy fold group by it.
    #:
    project: str | None = None

    # ── cost and volume; every metric null until measured, and null ≠ 0 ──
    cost_usd: float | None = None
    #: Tokens the attempt spent, prompt and completion together. Carried
    #: beside the cost because a rung of the ladder is compared on both:
    #: a bigger model that answers in half the tokens is not the same
    #: trade as one that answers in twice (REQ-009).
    tokens: int | None = None
    #: The model(s) the run actually spent tokens on, read off its
    #: ``modelUsage`` (COM-244) — distinct from :attr:`Arm.model`, the model
    #: the arm was configured with, so a rung that fell back or escalated
    #: mid-run is told apart from the rung it was launched as.
    model: str | None = None
    turns: int | None = None
    tool_calls: int | None = None
    edits: int | None = None
    #: Lines the attempt's diff added and deleted together; what the
    #: changed-lines budget of its class is computed from (COM-2604).
    changed_lines: int | None = None
    files_changed: list[str] | None = None
    subagents: int | None = None
    #: Prompt tokens served from the provider's cache, and prompt tokens
    #: paid at full price (REQ-085). Carried per task so the periods before
    #: and after the observation block can be compared with journal_query.
    cache_read_tokens: int | None = None
    fresh_prompt_tokens: int | None = None
    #: Count of coder policy hook validation refusals recorded in this run.
    policy_hook_refusals: int | None = None

    # ── the next action of a failed attempt (COM-282) ──
    #: The class of the failure, spelled as
    #: ``FailureClass`` does — a plain
    #: string here, like ``stop_reason``, because this module is history and
    #: keeps no import of the delivery layer. ``None`` for an attempt nobody
    #: classified, which for a failed one is a defect of its own (COM-206).
    failure_class: str | None = None
    #: The refining reason of the failure class, spelled as
    #: ``StallNoEditsReason`` does — again a
    #: plain string here. For the class ``stall_no_edits`` it is what tells a
    #: run that waited on a mechanism its environment cannot deliver apart
    #: from one that did not understand its task, and it is never ``None`` for
    #: that class: the reason is deterministic in the run's own traces, so an
    #: attempt of it that reached this record without one would be a reason
    #: nobody computed rather than a reason that does not exist (COM-260).
    failure_reason: str | None = None
    #: The engine cycle the failure was recorded in — the cycle the next
    #: action has to be assigned inside of (COM-282).
    failed_cycle: int | None = None
    #: The attribution category ``task/attributed`` (COM-095, MOD-023) gave
    #: this attempt — one of the attribution extension's categories,
    #: spelled as a plain string here for the same reason as ``failure_class``.
    #: ``None`` until the event has been published and folded.
    #:
    attribution_category: str | None = None
    #: What the manager assigned this failed task as its next action, and the
    #: engine cycle it did so in. Both ``None`` until something was assigned;
    #: the flag the two amount to is :attr:`next_action_assigned`.
    next_action: NextAction | None = None
    next_action_cycle: int | None = None

    # ── the compose-before-escalate budget (COM-040) ──
    #: The agent-composition budget this task has already SPENT: the keys of
    #: the agents the compose-before-escalate gate composed for it. The
    #: budget is one composed agent for the task's whole life, so a
    #: non-empty list means it is spent — which is what the next
    #: deterministic pass of the gate reads here (instead of composing a
    #: second agent) before going straight to escalation, whether that pass
    #: comes after an engine restart or after the same ``task_failed`` event
    #: was delivered twice. Folded from the ``team/composed`` event the
    #: composition writes, so re-delivering that event stores the same list
    #: again rather than a second agent beside it.
    #:
    composed_agents: list[str] = Field(default_factory=list)

    # ── verification ──
    verify: VerifyResult | None = None
    rework_cost_usd: float | None = None

    # ── role-manager cost attributed to this task (COM-408) ──
    #: Every prompted run of the role-manager caused by this task's own
    #: events, over the task's whole life so far. ``None`` until the
    #: aggregate has been folded at least once, like every other metric on
    #: this record; :func:`src.task_data.run_metrics.manager_cost_by_class`, which
    #: reads this field for the statistics report, is what turns an absent
    #: value into the ``0`` COM-408 requires — a task closed by mechanical
    #: transitions alone (COM-344) called the model zero times, which is a
    #: measured fact, not a missing one.
    #:
    manager_runs: int = 0
    #: Summed ``cost_usd`` of :attr:`manager_runs` runs.
    #:
    manager_cost_usd: float = 0.0
    #: The reason of each counted run, in the order the runs happened.
    #:
    manager_run_reasons: list[ManagerRunReason] = Field(default_factory=list)

    # ── history (frozen at attempt start) ──
    neighbours: list[Neighbour] = Field(default_factory=list)

    # ── text the neighbour search embeds ──
    goal: str | None = None
    element_titles: list[str] = Field(default_factory=list)

    @field_validator("manager_runs", "manager_cost_usd", mode="before")
    @classmethod
    @implements("COM-408")
    def _null_manager_cost_is_zero(cls, value: Any) -> Any:
        """An explicit ``null`` for the manager aggregate is a task with no
        manager runs: 0, never a validation error that fails the whole
        ``task_records`` projection (COM-408, SRC-BUG-201).

        """

        return 0 if value is None else value

    @implements("COM-408")
    def record_manager_run(self, cost_usd: float, reason: ManagerRunReason) -> None:
        """Charge one completed role-manager run to this attempt (COM-408).

        The run count goes up by one, ``cost_usd`` is added to the total and
        ``reason`` is appended. The executor cost is not touched.

        """

        self.manager_runs += 1
        self.manager_cost_usd += cost_usd
        self.manager_run_reasons.append(reason)

    @property
    def key(self) -> tuple[str, int]:
        """The unique key of the record."""

        return (self.task_id, self.attempt)

    @property
    @implements("COM-040")
    def compose_budget_spent(self) -> int:
        """How much of the task's agent-composition budget this attempt
        spent — the number of agents composed for it (COM-040).

        The budget is 1 per task for the task's whole life, so anything
        above 0 here says the gate is exhausted for this task and the next
        pass escalates instead of composing.

        """

        return len(self.composed_agents)

    @property
    @implements("COM-282")
    def next_action_assigned(self) -> bool:
        """Whether this attempt was assigned a next action that counts (COM-282).

        ``False`` for an attempt waiting on a human
        (:attr:`NextAction.AWAITING_HUMAN`) as surely as for one assigned
        nothing at all: the choice between a repeat, a refinement, an
        acceptance and a split is the manager's while it has one of them left
        (COM-281), so a wait in its place is not a next action.

        """

        return self.next_action in COUNTS_AS_NEXT_ACTION


#: Fields fixed when the attempt starts. A later event describing the same
#: attempt may fill in metrics and the verdict, but never rewrites who ran
#: what: the class key in particular is frozen at start (COM-090), as is the
#: difficulty estimate computed before it (COM-337).
FROZEN_AT_START: frozenset[str] = frozenset(
    {
        "task_id",
        "plan_id",
        "element_ids",
        "role",
        "run_id",
        "task_class",
        "difficulty",
        "arm",
        "cold_start",
        "skill_source",
        "trial_run",
        "attempt",
        "neighbours",
        "goal",
        "element_titles",
        "coding_mode",
    }
)


class TaskRecordStore:
    """Task records kept unique on ``(task_id, attempt)``.

    :meth:`upsert` is the only writer and is idempotent: feeding the same
    event twice leaves the store exactly as it was. A second event about an
    attempt already stored is merged into it — fields it does not carry
    (``None``, or an empty list) leave the stored value alone, and the
    fields of :data:`FROZEN_AT_START` are never overwritten at all.

    With ``path`` given the store is backed by a JSONL file, rewritten in
    key order after every change so two runs over the same records produce
    byte-identical files.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._records: dict[tuple[str, int], TaskRecord] = {}
        self._path = Path(path) if path is not None else None
        if self._path is not None and self._path.exists():
            self._load()

    # ── reading ──

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[TaskRecord]:
        return iter(self.records())

    def __contains__(self, key: object) -> bool:
        return key in self._records

    def records(self) -> list[TaskRecord]:
        """Every stored record, in ``(task_id, attempt)`` order."""

        return [self._records[key] for key in sorted(self._records)]

    def get(self, task_id: str, attempt: int) -> TaskRecord | None:
        """The record of one attempt, or ``None``."""

        return self._records.get((task_id, attempt))

    def for_task(self, task_id: str) -> list[TaskRecord]:
        """Every attempt of one task, in attempt order."""

        return [r for r in self.records() if r.task_id == task_id]

    # ── writing ──

    def upsert(self, record: TaskRecord) -> TaskRecord:
        """Store ``record``, merging it into the row of the same key.

        Returns the stored record, which is the merge result and not
        necessarily ``record`` itself.
        """

        existing = self._records.get(record.key)
        merged = record if existing is None else merge_records(existing, record)
        self._records[record.key] = merged
        self._save()
        return merged

    # ── persistence ──

    def _load(self) -> None:
        assert self._path is not None
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = TaskRecord.model_validate(json.loads(line))
            self._records[record.key] = record

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(
                r.model_dump(by_alias=True, mode="json"),
                ensure_ascii=False,
                sort_keys=True,
            )
            for r in self.records()
        ]
        self._path.write_text(
            "\n".join(lines) + "\n" if lines else "", encoding="utf-8"
        )


def _task_class_is_unknown(task_class: TaskClass) -> bool:
    """Whether ``task_class`` carries no known classification attributes."""

    return (
        task_class.size == UNKNOWN
        and task_class.novelty == UNKNOWN
        and task_class.risk == UNKNOWN
        and task_class.domain == UNKNOWN
        and not task_class.modules
        and task_class.aspect is None
        and task_class.element_type is None
        and task_class.n_ac is None
        and not task_class.ac_kinds
        and not task_class.facet_sources
    )


@implements("COM-2889")
def merge_records(existing: TaskRecord, incoming: TaskRecord) -> TaskRecord:
    """``existing`` updated with everything ``incoming`` actually carries.

    The one merge rule of the cost layer, shared by :meth:`TaskRecordStore.upsert`
    and by the ``task_records`` projection
    (:mod:`src.journal.projections.task_records`) so that a record assembled
    from a live run and the same record replayed from the journal come out
    identical.
    """

    merged: dict[str, Any] = existing.model_dump()
    incoming_data = incoming.model_dump()
    if existing.arm is None and incoming.arm is not None:
        merged["arm"] = incoming_data["arm"]
    if _task_class_is_unknown(existing.task_class) and not _task_class_is_unknown(
        incoming.task_class
    ):
        merged["task_class"] = incoming_data["task_class"]
    for name, value in incoming_data.items():
        if name in FROZEN_AT_START or value is None:
            continue
        if isinstance(value, list | dict | str) and not value:
            continue
        merged[name] = value
    return TaskRecord.model_validate(merged)


#: The keys a row written before COM-111 does not carry. A row missing any
#: of them is what :func:`migrate_attempt_history` rewrites.
_COM111_KEYS: frozenset[str] = frozenset({"skill_source", "trial_run"})


@implements("COM-111")
def migrate_attempt_history(path: str | Path) -> tuple[tuple[str, int], ...]:
    """Write the current schema's defaults into attempt rows stored without them.

    A history written before the skill fields existed already loads —
    :class:`TaskRecord` defaults the row to an attempt that picked no skill
    (``skill_source`` ``None``) and was not a trial run — so this is not
    needed to read one; it is what makes the file itself say what the loaded
    rows say, for whoever reads or edits it by hand. Idempotent: a file
    already carrying the keys is left alone and an absent one is not
    created, so it can be run at every startup. The keys of the migrated
    rows come back, in ``(task_id, attempt)`` order.

    """

    history_path = Path(path)
    if not history_path.exists():
        return ()
    stale = []
    for line in history_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if "task_id" in row and "attempt" in row and not set(row) >= _COM111_KEYS:
            stale.append((str(row["task_id"]), int(row["attempt"])))
    if not stale:
        return ()
    TaskRecordStore(history_path)._save()
    return tuple(sorted(stale))
