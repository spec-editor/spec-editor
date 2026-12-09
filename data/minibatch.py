"""The replay mini-batch: past inputs of one class, split selection/holdout.

A candidate change to a role's SOUL or to one of its skills is never
accepted because it looked better on the next live task. For a text role
the input and the output of every past attempt are already in the attempt
journal (SRC-BUG-031), so the candidate is replayed on work that has
already been done: 8–12 past inputs of the *same class*, split into a
selection set the candidate is tuned on and a holdout set it must confirm
on. This module builds that batch and nothing else — it does not run the
candidate, score it or decide anything.

Three properties carry it:

* **Determinism.** The same store and the same class always give the same
  batch, down to the order of the items. Candidates are ordered by a hash
  of ``(class_key, task_id, attempt)`` rather than by ``task_id``, so the
  batch is spread over the history instead of clustering on whichever task
  ids happen to sort first, and the spread is reproducible.
* **No overlap.** :attr:`Minibatch.selection` and :attr:`Minibatch.holdout`
  are disjoint by construction — they are two slices of one ordering — so a
  confirmation on the holdout is a confirmation on inputs the candidate was
  not selected against.
* **Too little history is a status, not an error.** With fewer than
  :data:`MIN_LOGS` usable logs the batch comes back
  :attr:`~MinibatchStatus.AWAITING_DATA` with both sets empty: the caller
  leaves the candidate unapplied and waits for data (COM-104), instead of
  accepting it on a batch too small to mean anything.

Every batch carries its :class:`MinibatchProvenance` — which logs it was
built from, for which role and class, and under which SOUL version — so a
later acceptance or rejection can be traced back to the exact inputs it was
decided on.

@implements COM-104
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from enum import StrEnum
from math import ceil

from pydantic import BaseModel, ConfigDict, Field

from data.task_class import class_key
from data.task_record import TaskClass, TaskRecord, TaskRecordStore

#: Fewer usable logs than this and no batch is built at all: the candidate
#: stays in ``awaiting_data`` and is not applied (COM-104).
MIN_LOGS = 8

#: The batch never grows past this — replaying more costs more and buys
#: little (COM-104).
MAX_LOGS = 12

#: Share of the batch held back from selection and used only to confirm.
HOLDOUT_RATIO = 1 / 3

__all__ = [
    "HOLDOUT_RATIO",
    "MAX_LOGS",
    "MIN_LOGS",
    "Minibatch",
    "MinibatchInput",
    "MinibatchProvenance",
    "MinibatchStatus",
    "build_minibatch",
    "extend_with_protected_instances",
]


class MinibatchStatus(StrEnum):
    """Whether the journal held enough of the class to replay on."""

    READY = "ready"
    AWAITING_DATA = "awaiting_data"


class MinibatchInput(BaseModel):
    """One past input the candidate is replayed on.

    It is the *input* side of a stored attempt — what the role was asked to
    do — never its output: the whole point of a replay is to produce the
    output again under the candidate.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    attempt: int
    role: str
    goal: str | None = None
    element_ids: list[str] = Field(default_factory=list)
    element_titles: list[str] = Field(default_factory=list)

    @property
    def log_id(self) -> str:
        """Identity of the log this input was read from."""

        return f"{self.task_id}#{self.attempt}"


class MinibatchProvenance(BaseModel):
    """Where a batch came from: logs, class, role, SOUL version.

    ``candidates`` is the number of usable logs of the class that existed
    when the batch was built, which is what tells "8 logs, all of them
    taken" apart from "40 logs, 12 taken" and is the number an
    ``awaiting_data`` batch is waiting on.
    """

    model_config = ConfigDict(extra="forbid")

    role: str
    class_key: str
    task_class: TaskClass
    soul_version: str | None = None
    log_ids: list[str] = Field(default_factory=list)
    candidates: int = 0


class Minibatch(BaseModel):
    """A replay batch: the selection set, the holdout set, and provenance."""

    model_config = ConfigDict(extra="forbid")

    status: MinibatchStatus
    selection: list[MinibatchInput] = Field(default_factory=list)
    holdout: list[MinibatchInput] = Field(default_factory=list)
    provenance: MinibatchProvenance

    @property
    def ready(self) -> bool:
        """True when the candidate may be replayed on this batch."""

        return self.status is MinibatchStatus.READY

    def __len__(self) -> int:
        return len(self.selection) + len(self.holdout)


def _is_replayable(record: TaskRecord) -> bool:
    """Whether the record carries an input a candidate can be re-run on.

    A record first seen on a late event keeps empty identification (see
    :mod:`data.task_collector`); there is nothing to replay in it, so it is
    not a usable log however well it matches the class.
    """

    return bool((record.goal or "").strip() or record.element_titles)


def _order_key(key: str, record: TaskRecord) -> tuple[str, str, int]:
    """Deterministic, well-mixed position of one log within its class."""

    digest = hashlib.sha256(
        f"{key}|{record.task_id}|{record.attempt}".encode()
    ).hexdigest()
    return (digest, record.task_id, record.attempt)


def _input(record: TaskRecord) -> MinibatchInput:
    return MinibatchInput(
        task_id=record.task_id,
        attempt=record.attempt,
        role=record.role,
        goal=record.goal,
        element_ids=list(record.element_ids),
        element_titles=list(record.element_titles),
    )


def build_minibatch(
    role: str,
    task_class: TaskClass,
    records: TaskRecordStore | Iterable[TaskRecord] = (),
    *,
    soul_version: str | None = None,
) -> Minibatch:
    """The replay batch for ``role`` × ``task_class``, or ``awaiting_data``.

    ``records`` is the attempt journal — a
    :class:`~data.task_record.TaskRecordStore` or any iterable of records.
    Only logs whose class key equals this one and which carry a replayable
    input are eligible; of those, up to :data:`MAX_LOGS` are taken in the
    deterministic order described in the module docstring and cut into a
    selection set and a holdout set that never overlap. Fewer than
    :data:`MIN_LOGS` eligible logs and the batch is empty with status
    :attr:`~MinibatchStatus.AWAITING_DATA`.

    Pure: no clock, no randomness, no model call. Two calls with the same
    journal and class return equal batches, item for item.

    @implements COM-104
    """

    key = class_key(role, task_class)
    eligible = [
        record
        for record in records
        if class_key(record.role, record.task_class) == key and _is_replayable(record)
    ]
    eligible.sort(key=lambda record: _order_key(key, record))

    provenance = MinibatchProvenance(
        role=role,
        class_key=key,
        task_class=task_class,
        soul_version=soul_version,
        candidates=len(eligible),
    )
    if len(eligible) < MIN_LOGS:
        return Minibatch(status=MinibatchStatus.AWAITING_DATA, provenance=provenance)

    chosen = [_input(record) for record in eligible[:MAX_LOGS]]
    cut = ceil(len(chosen) * (1 - HOLDOUT_RATIO))
    provenance.log_ids = [item.log_id for item in chosen]
    return Minibatch(
        status=MinibatchStatus.READY,
        selection=chosen[:cut],
        holdout=chosen[cut:],
        provenance=provenance,
    )


def extend_with_protected_instances(
    minibatch: Minibatch,
    protected_log_ids: Sequence[str],
    records: TaskRecordStore | Iterable[TaskRecord] = (),
) -> Minibatch:
    """``minibatch`` with every log id in ``protected_log_ids`` inside it (COM-104).

    A caller — chiefly reflection's protected successes
    (:func:`~data.contrastive_reflection.with_protected_instances`) — names
    instances the candidate must not regress on beyond whatever
    :func:`build_minibatch` already drew. They go into the holdout set, never
    selection: an instance the candidate is *tuned* on is not evidence it was
    left alone.

    An id already present in the batch is not added twice, and one whose
    record is missing from ``records`` is skipped rather than invented.
    ``minibatch`` is not modified — the extended batch is returned.
    """

    if not protected_log_ids:
        return minibatch

    present = {item.log_id for item in (*minibatch.selection, *minibatch.holdout)}
    wanted = [log_id for log_id in protected_log_ids if log_id not in present]
    if not wanted:
        return minibatch

    by_log_id = {f"{record.task_id}#{record.attempt}": record for record in records}
    added = [
        _input(record)
        for log_id in wanted
        if (record := by_log_id.get(log_id)) is not None
    ]
    if not added:
        return minibatch

    provenance = minibatch.provenance.model_copy(
        update={
            "log_ids": [
                *minibatch.provenance.log_ids,
                *(item.log_id for item in added),
            ]
        }
    )
    return minibatch.model_copy(
        update={"holdout": [*minibatch.holdout, *added], "provenance": provenance}
    )
