"""Contrastive background reflection over one task class (COM-103).

:mod:`data.rejected_adaptations` already holds COM-103's denylist — what
reflection may not propose again — but not the reflection itself. This
module is that reflection: the two trace sets it reads, the one candidate
it may come back with, and the review every candidate passes before it is
handed on to COM-104's acceptance gate.

Reflection is **contrastive**. It never looks at failures alone, because a
candidate derived only from what broke can fix a recurring error and break
what already worked. So :func:`collect_contrastive_samples` reads two
separate sets of the *same* class off the attempt journal:

* the failed attempts, each with the textual feedback said about it —
  validators, the judge, and whatever review reached the caller
  (:func:`failure_feedback`);
* the successful attempts of the class, the positive sample.

:func:`reflect` is the entry point, and it is deliberately narrow:

* **Fewer than :data:`MIN_FAILURES` failures and it does not start at all.**
  The status comes back :attr:`~ReflectionStatus.AWAITING_FAILURES`, the
  cheap model is never called and nothing is proposed.
* **The model call is a port** (:data:`ReflectFn`), injected rather than made
  here: this module owns when to reflect and what to accept back from it,
  not how to talk to a provider. The port is expected to enforce its own
  deadline and raise; anything it raises leaves the status
  :attr:`~ReflectionStatus.NO_PROPOSAL` rather than propagating, so a
  reflection that times out or answers malformed JSON never disturbs the
  task that triggered it.
* **Background.** :func:`reflect_in_background` runs that port off the
  caller's thread, so reflection does not block the tasks it learns from.
* **Exactly one candidate, expressed as one operation.**
  :class:`CandidateEdit` carries a single :class:`EditOperation` out of a
  closed set — add, remove, replace — with the fragment it addresses spelled
  out, and a :class:`ReflectionProposal` carries one such edit or none.
  An operation outside the set is not a candidate this module can represent,
  so it is rejected at parse time.
* **Every failure is attributed** ``prompt``, ``skill`` or ``unknown``
  (:class:`FailureAttribution`), and the recurring error the candidate
  addresses must be named.
* **The successes the candidate must not worsen are named explicitly** and
  carried on the proposal; :func:`with_protected_instances` is what puts
  them into COM-104's acceptance mini-batch, where its Pareto rule is what
  actually holds the candidate to them.

Nothing here applies anything. A :attr:`~ReflectionStatus.READY` proposal is
an input to COM-104's replay gate and to nothing else.

@implements COM-103
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from data.minibatch import Minibatch, extend_with_protected_instances
from data.rejected_adaptations import (
    AdaptationCandidate,
    AdaptationKind,
    RejectedAdaptation,
    RejectedAdaptationStore,
    is_same_edit,
)
from data.task_class import class_key
from data.task_record import Outcome, TaskClass, TaskRecord, TaskRecordStore

_logger = logging.getLogger(__name__)

#: Failures of one class that must be on record before reflection runs at
#: all. Below this the class has no repetition to generalise from, so no
#: cheap-model call is made and no candidate is proposed (COM-103).
MIN_FAILURES = 3

__all__ = [
    "MIN_FAILURES",
    "CandidateEdit",
    "ContrastiveSamples",
    "EditOperation",
    "FailureAttribution",
    "ReflectFn",
    "ReflectionDraft",
    "ReflectionProposal",
    "ReflectionStatus",
    "ReflectionTrace",
    "collect_contrastive_samples",
    "failed_classes",
    "failure_feedback",
    "reflect",
    "reflect_in_background",
    "review_draft",
    "schedule_reflections",
    "with_protected_instances",
]


class ReflectionStatus(StrEnum):
    """How one reflection over a class ended.

    ``AWAITING_FAILURES`` — fewer than :data:`MIN_FAILURES` failures of the
    class are on record, so reflection did not start; ``NO_PROPOSAL`` — it
    ran (or was attempted) and produced nothing this module will pass on;
    ``READY`` — there is exactly one candidate to put through COM-104's
    acceptance gate.
    """

    READY = "ready"
    AWAITING_FAILURES = "awaiting_failures"
    NO_PROPOSAL = "no_proposal"


class EditOperation(StrEnum):
    """The closed set of operations a candidate may be expressed as.

    ``ADD`` writes a new fragment (a learned rule, a skill instruction),
    ``REMOVE`` drops one that is there, ``REPLACE`` swaps one for another.
    A candidate is exactly one of these — a wider rewrite is not an
    operation of this set and cannot be represented, which is what keeps
    reflection from overwriting a document it was asked to correct in one
    place.

    @implements COM-230
    """

    ADD = "add"
    REMOVE = "remove"
    REPLACE = "replace"


class FailureAttribution(StrEnum):
    """What reflection blames one failure on: the prompt, the skill, or nothing.

    ``UNKNOWN`` is a real verdict and not a missing one: a failure whose
    cause the traces do not show is attributed ``unknown`` rather than
    guessed into one of the other two.
    """

    PROMPT = "prompt"
    SKILL = "skill"
    UNKNOWN = "unknown"


def failure_feedback(record: TaskRecord, extra: Sequence[str] = ()) -> tuple[str, ...]:
    """The textual feedback said about one failed attempt, source by source.

    Reads what the journal already carries — the judge's verdict and the
    acceptance criteria the validators failed
    (:class:`~data.task_record.VerifyResult`), why the run stopped, and how
    the failure was classified — and appends ``extra``, which is where
    feedback stored outside the record (a user's review) is passed in. Each
    entry is prefixed with where it came from, so reflection reads a judge's
    sentence as a judge's sentence and not as a validator's.

    Pure; an attempt nobody said anything about comes back empty rather than
    with placeholder text.
    """

    parts: list[str] = []
    if record.verify is not None:
        verdict = record.verify.verdict.strip()
        if verdict:
            parts.append(f"judge: {verdict}")
        if record.verify.failed_ac:
            failed = ", ".join(record.verify.failed_ac)
            parts.append(f"validators: failed acceptance criteria {failed}")
    for label, value in (
        ("stop_reason", record.stop_reason),
        ("failure_class", record.failure_class),
        ("failure_reason", record.failure_reason),
    ):
        if value and value.strip():
            parts.append(f"{label}: {value.strip()}")
    parts.extend(text.strip() for text in extra if text and text.strip())
    return tuple(parts)


class ReflectionTrace(BaseModel):
    """One attempt of the class as reflection reads it.

    ``feedback`` is filled for a failed attempt (:func:`failure_feedback`)
    and empty for a successful one — a success is the positive sample, there
    is nothing said against it to read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    attempt: int
    role: str
    outcome: Outcome
    goal: str | None = None
    element_ids: tuple[str, ...] = ()
    element_titles: tuple[str, ...] = ()
    attribution: str | None = None
    feedback: tuple[str, ...] = ()

    @property
    def log_id(self) -> str:
        """Identity of the log this trace was read from.

        The same ``task_id#attempt`` spelling
        :attr:`~data.minibatch.MinibatchInput.log_id` uses, so a protected
        success names the same instance in the proposal and in the
        acceptance batch.
        """

        return f"{self.task_id}#{self.attempt}"


class ContrastiveSamples(BaseModel):
    """The two trace sets and the denylist one reflection is given.

    ``failures`` and ``successes`` are disjoint by construction — they are
    two outcomes of the same reading — and both are ordered by
    ``(task_id, attempt)``, so the same journal always produces the same
    input to the model. ``banned_edits`` is the class's target's share of
    the denylist (:class:`~data.rejected_adaptations.RejectedAdaptationStore`),
    handed over so reflection does not propose a refused edit again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    class_key: str
    task_class: TaskClass
    failures: tuple[ReflectionTrace, ...] = ()
    successes: tuple[ReflectionTrace, ...] = ()
    banned_edits: tuple[RejectedAdaptation, ...] = ()

    @property
    def enough_failures(self) -> bool:
        """Whether the class has the :data:`MIN_FAILURES` reflection needs."""

        return len(self.failures) >= MIN_FAILURES

    @property
    def failure_log_ids(self) -> tuple[str, ...]:
        """The log id of every failed attempt, in sample order."""

        return tuple(trace.log_id for trace in self.failures)

    @property
    def success_log_ids(self) -> tuple[str, ...]:
        """The log id of every successful attempt, in sample order."""

        return tuple(trace.log_id for trace in self.successes)


class CandidateEdit(BaseModel):
    """The one change a reflection proposes, as one operation of the closed set.

    ``kind`` and ``target`` say what the operation is applied to — the
    ``## learned`` section of a role's SOUL, or one skill's document — and
    are spelled with the same
    :class:`~data.rejected_adaptations.AdaptationKind` the denylist is keyed
    by, so a candidate and a refusal of it describe the same thing.

    The fragment is addressed exactly, and which fields carry it follows
    from the operation:

    * :attr:`EditOperation.ADD` — ``text`` is the fragment to write, and
      ``anchor`` must be empty: an addition addresses nothing existing.
    * :attr:`EditOperation.REMOVE` — ``anchor`` is the existing fragment to
      drop, and ``text`` must be empty: a removal writes nothing.
    * :attr:`EditOperation.REPLACE` — ``anchor`` is what goes and ``text``
      is what comes in its place, and the two must differ.

    Anything else is not a candidate: an operation outside
    :class:`EditOperation`, an extra field, or a combination the rules above
    do not allow raises instead of being represented.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EditOperation
    kind: AdaptationKind
    target: str
    #: The fragment written by :attr:`EditOperation.ADD` /
    #: :attr:`EditOperation.REPLACE`.
    text: str = ""
    #: The existing fragment addressed by :attr:`EditOperation.REMOVE` /
    #: :attr:`EditOperation.REPLACE`.
    anchor: str = ""

    @model_validator(mode="after")
    def _check_operands(self) -> CandidateEdit:
        if not self.target.strip():
            raise ValueError("a candidate edit must name the target it applies to")
        text, anchor = self.text.strip(), self.anchor.strip()
        if self.operation is EditOperation.ADD:
            if not text:
                raise ValueError("an 'add' candidate must carry the text to add")
            if anchor:
                raise ValueError(
                    "an 'add' candidate addresses no existing fragment: "
                    "leave 'anchor' empty"
                )
        elif self.operation is EditOperation.REMOVE:
            if not anchor:
                raise ValueError(
                    "a 'remove' candidate must address the fragment to remove "
                    "in 'anchor'"
                )
            if text:
                raise ValueError(
                    "a 'remove' candidate writes nothing: leave 'text' empty"
                )
        else:
            if not anchor or not text:
                raise ValueError(
                    "a 'replace' candidate must carry both the fragment it replaces "
                    "('anchor') and the text replacing it"
                )
            if text == anchor:
                raise ValueError(
                    "a 'replace' candidate must change the fragment it addresses"
                )
        return self

    @property
    def candidate(self) -> AdaptationCandidate:
        """This edit as the denylist matches it (COM-103).

        The text a refusal is keyed by is what the operation *decides on*:
        the new fragment for an addition or a replacement, the addressed one
        for a removal.
        """

        return AdaptationCandidate(
            kind=self.kind, target=self.target, text=self.text or self.anchor
        )


class ReflectionDraft(BaseModel):
    """What the cheap model comes back with, before this module reviews it.

    Separate from :class:`ReflectionProposal` because it is untrusted: the
    attributions may not cover every failure, the protected instances may
    name traces that are not in the positive sample, and the edit may repeat
    one already refused. :func:`review_draft` is what turns a draft into a
    proposal, or into a refusal to pass it on.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The recurring error common to the failures and absent from the
    #: successes, in reflection's own words.
    recurring_error: str = ""
    #: ``log_id`` → what the failure is blamed on. A failure left out is
    #: read as :attr:`FailureAttribution.UNKNOWN`.
    attributions: Mapping[str, FailureAttribution] = Field(default_factory=dict)
    #: The one candidate, or ``None`` when reflection found nothing to change.
    edit: CandidateEdit | None = None
    #: The successful instances the candidate must not worsen.
    protected_log_ids: tuple[str, ...] = ()


class ReflectionProposal(BaseModel):
    """The reviewed outcome of one reflection over one class.

    A :attr:`ReflectionStatus.READY` proposal carries exactly one
    :attr:`edit`, the :attr:`recurring_error` it addresses, an
    :attr:`attributions` entry for every failure of the sample, and the
    :attr:`protected_log_ids` that go into the acceptance mini-batch. Any
    other status carries no edit at all and a :attr:`reason` saying why.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    class_key: str
    status: ReflectionStatus
    recurring_error: str = ""
    attributions: Mapping[str, FailureAttribution] = Field(default_factory=dict)
    edit: CandidateEdit | None = None
    protected_log_ids: tuple[str, ...] = ()
    reason: str = ""

    @model_validator(mode="after")
    def _check_status(self) -> ReflectionProposal:
        if self.status is ReflectionStatus.READY:
            if self.edit is None:
                raise ValueError("a 'ready' proposal must carry its one candidate edit")
            if not self.recurring_error.strip():
                raise ValueError(
                    "a 'ready' proposal must name the recurring error its "
                    "candidate addresses"
                )
        elif self.edit is not None:
            raise ValueError(
                f"a {self.status.value!r} proposal proposes nothing: "
                "it must carry no edit"
            )
        return self

    @property
    def ready(self) -> bool:
        """Whether there is a candidate to put through COM-104's gate."""

        return self.status is ReflectionStatus.READY


#: The cheap-model call, injected. Takes the two trace sets and the denylist
#: and comes back with one draft, or ``None`` when it found nothing worth
#: changing. Expected to enforce its own deadline and to raise rather than
#: hang — :func:`reflect` turns anything it raises into
#: :attr:`ReflectionStatus.NO_PROPOSAL`.
ReflectFn = Callable[[ContrastiveSamples], "ReflectionDraft | None"]


def _trace(
    record: TaskRecord, feedback: Sequence[str] | None = None
) -> ReflectionTrace:
    failed = record.outcome is Outcome.FAILED
    return ReflectionTrace(
        task_id=record.task_id,
        attempt=record.attempt,
        role=record.role,
        outcome=record.outcome or Outcome.FAILED,
        goal=record.goal,
        element_ids=tuple(record.element_ids),
        element_titles=tuple(record.element_titles),
        attribution=record.attribution,
        feedback=failure_feedback(record, feedback or ()) if failed else (),
    )


def collect_contrastive_samples(
    role: str,
    task_class: TaskClass,
    records: TaskRecordStore | Iterable[TaskRecord] = (),
    *,
    denylist: RejectedAdaptationStore | Sequence[RejectedAdaptation] | None = None,
    feedback: Mapping[str, Sequence[str]] | None = None,
) -> ContrastiveSamples:
    """The two trace sets of ``role`` × ``task_class``, plus the denylist.

    ``records`` is the attempt journal — a
    :class:`~data.task_record.TaskRecordStore` or any iterable of records.
    Only attempts whose class key equals this one are read, and of those only
    the two outcomes reflection contrasts:
    :attr:`~data.task_record.Outcome.FAILED` on one side and
    :attr:`~data.task_record.Outcome.SUCCESS` on the other. An attempt that
    ended ``partial``, was ``exhausted`` before it ran, or carries no outcome
    yet belongs to neither sample — reflection must not read a half-result as
    either evidence of the recurring error or evidence against it.

    ``feedback`` is textual feedback held outside the journal (a user's
    review), keyed by :attr:`ReflectionTrace.log_id` and appended to the
    failure's own feedback. ``denylist`` is the project's refusals; the
    edits it holds for ``role`` are carried on the samples.

    Pure: no clock, no randomness, no model call. The same journal and class
    always give the same samples, trace for trace.
    """

    key = class_key(role, task_class)
    feedback = feedback or {}
    failures: list[ReflectionTrace] = []
    successes: list[ReflectionTrace] = []
    for record in sorted(records, key=lambda item: (item.task_id, item.attempt)):
        if class_key(record.role, record.task_class) != key:
            continue
        if record.outcome is Outcome.FAILED:
            log_id = f"{record.task_id}#{record.attempt}"
            failures.append(_trace(record, feedback.get(log_id)))
        elif record.outcome is Outcome.SUCCESS:
            successes.append(_trace(record))

    if isinstance(denylist, RejectedAdaptationStore):
        banned = tuple(denylist.entries(target=role))
    else:
        banned = tuple(entry for entry in (denylist or ()) if entry.target == role)

    return ContrastiveSamples(
        role=role,
        class_key=key,
        task_class=task_class,
        failures=tuple(failures),
        successes=tuple(successes),
        banned_edits=banned,
    )


def review_draft(
    samples: ContrastiveSamples, draft: ReflectionDraft | None
) -> ReflectionProposal:
    """Turn what the model said into a proposal, or refuse to pass it on.

    Pure, and the single place a draft becomes a candidate. In order:

    1. No draft at all — reflection found nothing — is
       :attr:`ReflectionStatus.NO_PROPOSAL`.
    2. Attributions are normalised against the sample: a failure the draft
       left out is attributed :attr:`FailureAttribution.UNKNOWN`, and an
       entry for a log id that is not a failure of this class is dropped.
       The result is kept whatever the status ends up being — the
       attributions are facts about the failures, not part of the candidate.
    3. A draft that names no recurring error, or carries no edit, proposes
       nothing.
    4. An edit the denylist already refuses (same kind, same target, same
       normalised fingerprint) is not passed on again.
    5. Protected instances are intersected with the positive sample, in
       sample order. When the class has successes and none of them is named,
       the candidate is not passed on either: without them the acceptance
       mini-batch has nothing holding the candidate to what already works.
    """

    failure_ids = samples.failure_log_ids
    if draft is None:
        return ReflectionProposal(
            class_key=samples.class_key,
            status=ReflectionStatus.NO_PROPOSAL,
            attributions=dict.fromkeys(failure_ids, FailureAttribution.UNKNOWN),
            reason="reflection came back with nothing to change",
        )

    attributions = {
        log_id: draft.attributions.get(log_id, FailureAttribution.UNKNOWN)
        for log_id in failure_ids
    }

    def refuse(reason: str) -> ReflectionProposal:
        return ReflectionProposal(
            class_key=samples.class_key,
            status=ReflectionStatus.NO_PROPOSAL,
            recurring_error=draft.recurring_error,
            attributions=attributions,
            reason=reason,
        )

    if not draft.recurring_error.strip():
        return refuse(
            "reflection named no recurring error common to the failures and "
            "absent from the successes"
        )
    if draft.edit is None:
        return refuse(
            "reflection named a recurring error but proposed no change for it"
        )

    denied = next(
        (
            entry
            for entry in samples.banned_edits
            if is_same_edit(draft.edit.candidate, entry)
        ),
        None,
    )
    if denied is not None:
        return refuse(
            f"the proposed edit was already {denied.reason.value} for this target "
            "and must not be proposed again"
        )

    protected = tuple(
        log_id
        for log_id in samples.success_log_ids
        if log_id in draft.protected_log_ids
    )
    if samples.successes and not protected:
        return refuse(
            "reflection named no successful instance the candidate must not "
            f"worsen, though {len(samples.successes)} successful attempts of "
            "the class are on record"
        )

    return ReflectionProposal(
        class_key=samples.class_key,
        status=ReflectionStatus.READY,
        recurring_error=draft.recurring_error,
        attributions=attributions,
        edit=draft.edit,
        protected_log_ids=protected,
    )


def reflect(samples: ContrastiveSamples, reflect_fn: ReflectFn) -> ReflectionProposal:
    """Reflect over ``samples`` with the cheap model behind ``reflect_fn``.

    Below :data:`MIN_FAILURES` failures the status is
    :attr:`ReflectionStatus.AWAITING_FAILURES` and ``reflect_fn`` is not
    called at all — a class that has not failed three times pays for no
    reflection. Otherwise the port is called once and its answer goes
    through :func:`review_draft`.

    Never raises on the port's account: a timeout, an unavailable provider
    or an answer that does not validate is logged and comes back as
    :attr:`ReflectionStatus.NO_PROPOSAL`, so the task that triggered the
    reflection is never taken down by it.

    @implements COM-103
    """

    if not samples.enough_failures:
        return ReflectionProposal(
            class_key=samples.class_key,
            status=ReflectionStatus.AWAITING_FAILURES,
            reason=(
                f"{len(samples.failures)} failures of class {samples.class_key!r} on "
                f"record, {MIN_FAILURES} needed before reflection runs"
            ),
        )

    try:
        draft = reflect_fn(samples)
    except Exception as exc:  # noqa: BLE001 — reflection must never break a task
        _logger.warning(
            "contrastive reflection for class %s did not come back: %s",
            samples.class_key,
            exc,
        )
        return ReflectionProposal(
            class_key=samples.class_key,
            status=ReflectionStatus.NO_PROPOSAL,
            attributions=dict.fromkeys(
                samples.failure_log_ids, FailureAttribution.UNKNOWN
            ),
            reason=f"the reflection call did not come back: {exc}",
        )

    return review_draft(samples, draft)


def reflect_in_background(
    samples: ContrastiveSamples,
    reflect_fn: ReflectFn,
    *,
    executor: Executor | None = None,
) -> Future[ReflectionProposal]:
    """Run :func:`reflect` off the caller's thread (COM-103).

    Reflection is background work: the tasks of the class go on while the
    cheap model reads their traces. The samples are collected by the caller,
    before this returns, so nothing touches the journal from another thread;
    only the model call and the review of its answer are handed over.

    With fewer than :data:`MIN_FAILURES` failures no work is submitted at
    all — the returned future is already resolved with the
    :attr:`ReflectionStatus.AWAITING_FAILURES` proposal. ``executor``
    defaults to a single-worker thread pool private to this module, so one
    class's reflection does not race another's.

    @implements COM-103
    """

    if not samples.enough_failures:
        done: Future[ReflectionProposal] = Future()
        done.set_result(reflect(samples, reflect_fn))
        return done
    pool = executor if executor is not None else _default_executor()
    return pool.submit(reflect, samples, reflect_fn)


_EXECUTOR: ThreadPoolExecutor | None = None


def _default_executor() -> ThreadPoolExecutor:
    """The module's own one-worker pool, created on first use."""

    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="contrastive-reflection"
        )
    return _EXECUTOR


def failed_classes(
    records: TaskRecordStore | Iterable[TaskRecord],
) -> dict[str, tuple[TaskRecord, ...]]:
    """Failed attempts grouped by class key, for classes with ≥ MIN_FAILURES.

    The failure accumulator (COM-103, COM-090): scans the records, keeps
    ``outcome=failed`` attempts, and groups them by
    :func:`~data.task_class.class_key`. Pure; ordered by ``(task_id, attempt)``.

    @implements COM-103
    """

    grouped: dict[str, list[TaskRecord]] = {}
    for record in sorted(records, key=lambda item: (item.task_id, item.attempt)):
        if record.outcome is Outcome.FAILED:
            grouped.setdefault(class_key(record.role, record.task_class), []).append(
                record
            )
    return {
        key: tuple(items) for key, items in grouped.items() if len(items) >= MIN_FAILURES
    }


def schedule_reflections(
    records: TaskRecordStore | Iterable[TaskRecord],
    reflect_fn: ReflectFn,
    *,
    denylist: RejectedAdaptationStore | Sequence[RejectedAdaptation] | None = None,
    executor: Executor | None = None,
) -> dict[str, Future[ReflectionProposal]]:
    """Start a background reflection for every class with ≥ 3 failures.

    Trigger and scheduling only: each class gets one
    :func:`reflect_in_background` future, keyed by class key, and the caller
    does not wait on them. Classes below :data:`MIN_FAILURES` get none.

    @implements COM-103
    """

    snapshot = list(records)
    futures: dict[str, Future[ReflectionProposal]] = {}
    for key, failed in failed_classes(snapshot).items():
        samples = collect_contrastive_samples(
            failed[0].role, failed[0].task_class, snapshot, denylist=denylist
        )
        futures[key] = reflect_in_background(samples, reflect_fn, executor=executor)
    return futures


def with_protected_instances(
    minibatch: Minibatch,
    proposal: ReflectionProposal,
    records: TaskRecordStore | Iterable[TaskRecord] = (),
) -> Minibatch:
    """``minibatch`` with every instance ``proposal`` protects inside it (COM-103).

    The successes reflection said the candidate must not worsen are named on
    the proposal; this is what puts them into the acceptance batch, where
    COM-104's Pareto rule — no instance may regress — is what actually holds
    the candidate to them. A thin wrapper over
    :func:`~data.minibatch.extend_with_protected_instances`, the same helper
    COM-104's own service entry point uses to protect instances that were not
    named by a reflection proposal at all.
    """

    return extend_with_protected_instances(
        minibatch, proposal.protected_log_ids, records
    )
