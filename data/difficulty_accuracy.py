"""Was the pre-start difficulty estimate right? — counted from the records.

The classifier of COM-337 picks the rung a task *starts* on (COM-338), and a
pick nobody measures is a guess that never learns. This module is the measure:
per class key, over an observation window, the share of tasks whose start rung

* **hit** — it reached a confirmed outcome with no escalation at all;
* **underestimated** — the ladder had to raise the rung before the task
  confirmed, so the classifier started too cheap;
* **overestimated** — the task confirmed on the *first* attempt of a strong
  start rung although the outcome looks like one a cheap rung could have run:
  no more turns than ``cheap_outcome_turns_max`` and edits inside one module.

The three are exclusive, and a fourth count — ``retries_on_start_rung`` —
holds the tasks that took more than one attempt without the rung ever moving.
Those are retries and not a misclassification, so folding them into the
underestimates would overstate them; they are counted apart and the four
together are the tasks the shares divide.

**What is not measured says so.** A task started without a usable estimate
(none recorded, or :attr:`~data.task_record.TaskDifficulty.incomplete`) is
counted as ``without_classifier`` and never as a hit — the classifier did not
choose it (COM-338). A task the window holds that has not confirmed yet is
``unconfirmed``. Neither enters the denominator: a share of tasks nobody has
graded is not an accuracy. A class with no graded task at all reports its
shares as ``None`` — unknown, never ``0.0``, the same rule
:mod:`data.run_metrics` keeps.

**Deterministic, and that is the whole point.** Every field is read by name,
the attempts of a task are sorted by attempt number rather than trusted to
arrive in order, the rows come out in class-key order, and nothing here reads
a clock, calls a model or touches a file: the same records and the same policy
always give the same numbers, whatever order they were handed in. The
observation window is stated as an age in days per task by the caller that
folded the records — the one place a clock is read — and applied here.

The one number the measure needs that is not in the records lives in the
policy and not here (COM-340):
:attr:`~data.difficulty_policy.DifficultyPolicy.cheap_outcome_turns_max`. The
version of the thresholds it was measured under travels on the result, so a
number shown to an operator can be traced to the policy that produced it.

@implements COM-339
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum
from pathlib import PurePosixPath
import re

from pydantic import BaseModel, ConfigDict, Field, computed_field

from data.difficulty_policy import DifficultyPolicy
from data.run_metrics import is_passing_verdict
from data.task_class import class_key
from data.task_record import DifficultyBand, TaskRecord, content_hash
from src.tracing import implements

#: Decimal places a share is rounded to — as many as the autonomy share of the
#: Delivery Board keeps, so a percent printed from either reads the same.
_SHARE_DIGITS = 4

#: A 64-hex SHA-256 digest used for content/path tokens in ``files_changed``.
_HASH = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "ClassAccuracy",
    "ClassifierAccuracy",
    "StartRungVerdict",
    "TaskOutcome",
    "classifier_accuracy",
    "edited_modules",
    "encode_edited_file",
    "start_rung_verdict",
]


def _share(count: int, total: int) -> float | None:
    """``count`` of ``total``, or ``None`` when nothing was graded.

    Unknown is not zero: a class no graded task of which is in the window has
    no accuracy to report, and a share of ``0.0`` would read as a classifier
    that never got one right.
    """

    return None if not total else round(count / total, _SHARE_DIGITS)


class StartRungVerdict(StrEnum):
    """What one task says about the start rung its estimate picked."""

    #: Confirmed on the start rung, with no escalation.
    HIT = "hit"
    #: The ladder had to raise the rung before the task confirmed.
    UNDERESTIMATE = "underestimate"
    #: Confirmed at the first attempt of a strong rung, on a cheap outcome.
    OVERESTIMATE = "overestimate"
    #: More than one attempt, all of them on the rung the estimate picked.
    RETRY_ON_START_RUNG = "retry_on_start_rung"
    #: In the window, but no attempt of it has confirmed yet.
    UNCONFIRMED = "unconfirmed"
    #: Started without a usable estimate — the classifier did not choose it.
    WITHOUT_CLASSIFIER = "without_classifier"


class TaskOutcome(BaseModel):
    """One task's attempts, and the age that places it in the window.

    ``attempts`` may arrive in any order and is sorted by attempt number
    wherever it is read; ``age_days`` is how long ago the task's latest
    attempt ran, stated by the caller that folded the records, because a task
    record carries no moment of its own (see
    the economy extension's ``record_ts``).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempts: tuple[TaskRecord, ...] = Field(min_length=1)
    age_days: float = Field(ge=0.0)

    @property
    def ordered(self) -> tuple[TaskRecord, ...]:
        """The attempts by attempt number — the order every rule reads them in."""

        return tuple(sorted(self.attempts, key=lambda record: record.attempt))


class ClassAccuracy(BaseModel):
    """One class key's row: the four counts, and the three shares of them."""

    model_config = ConfigDict(extra="forbid")

    class_key: str
    role: str
    #: Graded tasks of this class in the window — the denominator of the
    #: shares, and the sum of the four counts below.
    tasks: int = 0
    hits: int = 0
    underestimates: int = 0
    overestimates: int = 0
    retries_on_start_rung: int = 0
    #: Tasks the window holds that the shares do not speak for.
    unconfirmed: int = 0
    without_classifier: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hit_share(self) -> float | None:
        """Share of graded tasks the start rung confirmed without escalation."""

        return _share(self.hits, self.tasks)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def underestimate_share(self) -> float | None:
        """Share of graded tasks whose rung the ladder had to raise."""

        return _share(self.underestimates, self.tasks)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def overestimate_share(self) -> float | None:
        """Share of graded tasks that started strong on a cheap outcome."""

        return _share(self.overestimates, self.tasks)


class ClassifierAccuracy(BaseModel):
    """The rows, the window they were counted over and the policy behind them."""

    model_config = ConfigDict(extra="forbid")

    window_days: int
    #: The revision of the classifier thresholds the measure ran under
    #: (COM-340), so a number can be traced to the policy that produced it.
    thresholds_version: int
    classes: list[ClassAccuracy] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tasks(self) -> int:
        """Graded tasks of every class in the window — the shares' denominator."""

        return sum(row.tasks for row in self.classes)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hits(self) -> int:
        return sum(row.hits for row in self.classes)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def underestimates(self) -> int:
        return sum(row.underestimates for row in self.classes)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def overestimates(self) -> int:
        return sum(row.overestimates for row in self.classes)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hit_share(self) -> float | None:
        """The window-wide share of hits, or ``None`` with nothing graded.

        The three window-wide shares are summed here and nowhere else, so a
        screen that shows them beside the per-class rows cannot add them up
        differently than the rows do.
        """

        return _share(self.hits, self.tasks)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def underestimate_share(self) -> float | None:
        return _share(self.underestimates, self.tasks)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def overestimate_share(self) -> float | None:
        return _share(self.overestimates, self.tasks)

    def of(self, class_key_: str) -> ClassAccuracy | None:
        """One class's row, or ``None`` if the window holds no task of it."""

        for row in self.classes:
            if row.class_key == class_key_:
                return row
        return None


@implements("COM-339")
def encode_edited_file(
    path: str | None = None, *, digest: str | None = None
) -> str | None:
    """Encode one changed file for ``TaskRecord.files_changed``.

    Preserves the top-level module identity (``<module>/<sha256>`` for nested
    paths, ``./<sha256>`` for root-level files) without storing raw file
    content or inner paths. Already-encoded entries are returned unchanged
    (idempotent). When no path is supplied, returns ``digest`` as-is.
    """

    clean_digest = (
        digest.strip().lower()
        if isinstance(digest, str) and _HASH.match(digest.strip().lower())
        else None
    )
    if path is None:
        return clean_digest
    raw = str(path).strip().replace("\\", "/")
    if not raw:
        return clean_digest
    if raw.startswith("./") and _HASH.match(raw[2:].lower()):
        return f"./{clean_digest or raw[2:].lower()}"
    if "/" not in raw and _HASH.match(raw.lower()):
        return clean_digest or raw.lower()
    trimmed = raw.lstrip("/")
    parts = tuple(p for p in PurePosixPath(trimmed).parts if p not in ("", "."))
    if not parts:
        return clean_digest
    if len(parts) == 2 and _HASH.match(parts[1].lower()):
        return f"{parts[0]}/{clean_digest or parts[1].lower()}"
    token = clean_digest or content_hash("/".join(parts))
    if len(parts) > 1:
        return f"{parts[0]}/{token}"
    return f"./{token}"


@implements("COM-339")
def edited_modules(files_changed: Sequence[str] | None) -> int | None:
    """How many modules the edits of an attempt touched, or ``None``.

    The module of a changed file is its top-level directory — a file at the
    repository root is its own module — which is a reading of the paths (or of
    the canonical ``<module>/<sha256>`` / ``./<sha256>`` entries produced by
    :func:`encode_edited_file`) and not a threshold, so it needs no policy
    behind it. ``None`` when the attempt recorded no file list at all or when
    an entry carries only a bare content hash with no module identity: an
    unmeasured edit set is not an empty one, and must not pass for «edits
    inside one module».
    """

    if files_changed is None:
        return None
    modules: set[str] = set()
    for entry in files_changed:
        raw = str(entry).strip().replace("\\", "/")
        if not raw:
            continue
        if raw.startswith("./") and _HASH.match(raw[2:].lower()):
            modules.add(f"./{raw[2:].lower()}")
            continue
        if "/" not in raw and _HASH.match(raw.lower()):
            return None
        trimmed = raw.lstrip("/")
        parts = tuple(p for p in PurePosixPath(trimmed).parts if p not in ("", "."))
        if not parts:
            continue
        modules.add(parts[0] if len(parts) > 1 else f"./{parts[0]}")
    return len(modules)


@implements("COM-092")
def _confirmed_at(attempts: Sequence[TaskRecord]) -> int | None:
    """The index of the attempt that confirmed the task, or ``None``."""

    for index, record in enumerate(attempts):
        verify = record.verify
        if verify is not None and is_passing_verdict(verify.verdict):
            return index
    return None


def _cheap_outcome(record: TaskRecord, *, policy: DifficultyPolicy) -> bool:
    """Whether a finished attempt looks like one a cheap rung could have run.

    Both signs must be measured *and* cheap: the turns at or below the
    policy's ``cheap_outcome_turns_max``, and the edits inside one module. An
    attempt that recorded neither is no evidence of an overestimate.
    """

    if record.turns is None or record.turns > policy.cheap_outcome_turns_max:
        return False
    modules = edited_modules(record.files_changed)
    return modules is not None and modules <= 1


@implements("COM-339")
def start_rung_verdict(
    outcome: TaskOutcome, *, policy: DifficultyPolicy
) -> StartRungVerdict:
    """What one task says about the rung its estimate started it on.

    The rung is read off the arm of each attempt (:attr:`~data.task_record.
    Arm.key`): the rung moved when an attempt up to and including the
    confirming one ran on another arm than the first did. An attempt with no
    arm recorded cannot show a move and is read as the rung before it.
    """

    attempts = outcome.ordered
    first = attempts[0]
    difficulty = first.difficulty
    if difficulty is None or difficulty.incomplete or first.arm is None:
        return StartRungVerdict.WITHOUT_CLASSIFIER
    confirmed_at = _confirmed_at(attempts)
    if confirmed_at is None:
        return StartRungVerdict.UNCONFIRMED
    if confirmed_at == 0:
        strong_start = difficulty.band is not DifficultyBand.LOW
        if strong_start and _cheap_outcome(first, policy=policy):
            return StartRungVerdict.OVERESTIMATE
        return StartRungVerdict.HIT
    start_rung = first.arm.key
    raised = any(
        record.arm is not None and record.arm.key != start_rung
        for record in attempts[1 : confirmed_at + 1]
    )
    if raised:
        return StartRungVerdict.UNDERESTIMATE
    return StartRungVerdict.RETRY_ON_START_RUNG


@implements("COM-339")
def classifier_accuracy(
    outcomes: Iterable[TaskOutcome],
    *,
    policy: DifficultyPolicy,
    window_days: int,
) -> ClassifierAccuracy:
    """The per-class accuracy of the start rung over the observation window.

    A task counts when its ``age_days`` is inside ``window_days``; the class
    it counts under is the class key of its first attempt
    (:func:`~data.task_class.class_key`) — the same key the rest of the
    delivery statistics is cut by, because the estimate does not replace the
    key but travels beside it (COM-337).

    An empty window gives an empty list of rows and not a row of zeros.
    """

    rows: dict[str, ClassAccuracy] = {}
    for outcome in outcomes:
        if outcome.age_days > window_days:
            continue
        first = outcome.ordered[0]
        key = class_key(first.role, first.task_class)
        row = rows.setdefault(key, ClassAccuracy(class_key=key, role=first.role))
        verdict = start_rung_verdict(outcome, policy=policy)
        if verdict is StartRungVerdict.WITHOUT_CLASSIFIER:
            row.without_classifier += 1
            continue
        if verdict is StartRungVerdict.UNCONFIRMED:
            row.unconfirmed += 1
            continue
        row.tasks += 1
        if verdict is StartRungVerdict.HIT:
            row.hits += 1
        elif verdict is StartRungVerdict.UNDERESTIMATE:
            row.underestimates += 1
        elif verdict is StartRungVerdict.OVERESTIMATE:
            row.overestimates += 1
        else:
            row.retries_on_start_rung += 1
    return ClassifierAccuracy(
        window_days=window_days,
        thresholds_version=policy.thresholds_version,
        classes=[rows[key] for key in sorted(rows)],
    )
