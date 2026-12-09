"""The selection record: COM-107's persisted account of one performer choice.

COM-107's last sentence is the whole of this module's job: «The decision on the chosen
method and the numeric values of coverage and proximity are written to the
selection record.» Every other module of this area computes the numbers
(:mod:`src.delegation.performer_match`) or decides between them
(:mod:`src.delegation.role_selection`, :mod:`src.delegation.gap_closure`); none
of them persists anything, by their own design — this is where the choice
finally reaches disk.

:class:`SelectionRecord` is one line of the record: the task the choice was
taken over, the role it landed on, :class:`SelectionMethod` — which of the four
ways COM-107 names closed the gap (reuse / catalog / external skill
/ new role), or none when nothing did — and the coverage and distance the
chosen role (or the nearest one, when nothing was chosen at all) was measured
at. :func:`record_for_selection` builds one off a
:class:`~src.delegation.role_selection.RoleSelection` without asking the
caller to re-derive any of it, and :func:`append_selection_record` /
:func:`read_selection_records` are the append-only file it lives in, beside
``agents.composed.yaml`` — the same shape :mod:`src.delegation.composed_journal`
already uses, kept separate because this file has one line per *selection*,
composed or not, while that one has one line per *decision about a role*.

Every outcome writes a line, which is what «a record on every selection» asks
for: a role already covering the requirement (``matched``) or reused
(``reused``) is worth recording too — its coverage and distance are exactly
what COM-107 asks a reuse to be decided on, and a reader checking why the
gap-closure rule fired *or didn't* needs the roles it passed over as much as
the one it composed. A ``blocked`` selection is recorded with no method and no
role: the record of the refusal is the coverage and distance the search
reached before it gave up.

The same line also carries COM-221's half of the story for a composed role:
:attr:`SelectionRecord.llm_model`, :attr:`~SelectionRecord.llm_effort` and
:attr:`~SelectionRecord.llm_provider` are the profile
:func:`~src.providers.composed_role_llm.resolve_composed_role_llm` activated
the role on, :attr:`~SelectionRecord.llm_source` which of its three rungs
answered (the role's own ``llm.model``, the per-role routing table, or the
project's named fallback) and :attr:`~SelectionRecord.llm_fallback` whether
that rung was a fallback. When none of the three rungs names an allowed
model, the role is not activated and carries none of those fields; instead
:attr:`~SelectionRecord.escalation_reason` holds COM-220's own text —
«model not allowed» — so the refusal and its cause are queryable from this
same task record, not only from the owner-facing escalation.




"""

from __future__ import annotations

import json
import os
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from src.delegation.gap_closure import GapClosureMethod
from src.delegation.role_composer import ProximityMetric
from src.delegation.role_selection import RoleSelection, SelectionOutcome
from src.delegation.role_spec import normalise_skill, task_key
from src.journal.models import now_ts
from src.providers.role_llm import Effort, ProfileSource, ResolvedRoleLLM
from src.tracing import implements, implements_module

implements_module("COM-107", "COM-220", "COM-221")


__all__ = [
    "SELECTION_RECORD_FILE_NAME",
    "SELECTION_RECORD_KIND",
    "SelectionMethod",
    "SelectionRecord",
    "SelectionRecordError",
    "append_selection_record",
    "read_selection_records",
    "record_for_selection",
    "selection_record_path",
]

#: The append-only file the record is kept in, beside ``agents.composed.yaml``.
SELECTION_RECORD_FILE_NAME = "delegation-selection.jsonl"

#: The kind a stored line names itself under.
SELECTION_RECORD_KIND = "delegation/selection"


@implements("COM-107")
class SelectionMethod(StrEnum):
    """Which of COM-107's four ways closed the gap — or reused a role instead.

    The three gap-closing ways are :mod:`src.delegation.gap_closure`'s own
    (:class:`~src.delegation.gap_closure.GapClosureMethod`) under the same
    names, so a caller that ran that decision hands its verdict straight to
    :func:`record_for_selection`. :attr:`REUSE` is the fourth way COM-107
    itself names first — «if a role exists with coverage not below the threshold and
    the minimal distance, it is reused» — and is not
    ``gap_closure``'s to know about, since a reused role never had a gap.


    """

    #: An existing role was reused — matched outright, or reused by COM-081's
    #: own rule for a role already composed for this task.
    REUSE = "reuse"
    #: (a) A skill already in the internal catalog closed the gap.
    INTERNAL_CATALOG = "internal_catalog"
    #: (b) A skill an external search found, quarantined and scanned, closed it.
    EXTERNAL_SEARCH = "external_search"
    #: (c) Neither closed it: a new point in the SOUL × skills space instead.
    NEW_ROLE = "new_role"

    @classmethod
    @implements("COM-107")
    def from_gap_closure(cls, method: GapClosureMethod) -> SelectionMethod:
        """The gap-closure verdict, as one of this enum's own values."""
        return cls(method.value)


#: The method a selection's own outcome implies, absent a gap-closure verdict
#: to read instead. ``BLOCKED`` is left out: nothing closed that gap.
_OUTCOME_METHOD: dict[SelectionOutcome, SelectionMethod] = {
    SelectionOutcome.REUSED: SelectionMethod.REUSE,
    SelectionOutcome.MATCHED: SelectionMethod.REUSE,
    SelectionOutcome.EXTEND_ROLE: SelectionMethod.INTERNAL_CATALOG,
    SelectionOutcome.COMPOSED: SelectionMethod.NEW_ROLE,
}


@implements("COM-107")
class SelectionRecordError(ValueError):
    """A selection record could not be written, or could not be read back."""


@implements("COM-107", "COM-220", "COM-221")
class SelectionRecord(BaseModel):
    """One line of the record: a selection, its method, its two numbers.

    :attr:`coverage` and :attr:`distance` are ``None`` only when no role was
    ever measured at all — a requirement with nothing selectable in the tree
    and no nearest candidate to fall back on. Every other outcome, including
    ``blocked``, carries the numbers the search reached before it answered.

    Frozen and append-only, like
    :class:`~src.delegation.composed_journal.ComposedJournalEntry` beside it: a
    later selection over the same task is a later line, never a rewrite of
    this one.

    :attr:`llm_model` through :attr:`llm_fallback` are COM-221's profile for a
    *composed* role's run — ``None``/``""`` for every outcome that never
    resolved one, which is every declared role (COM-059 routes those) and
    every composed role COM-221 refused to activate.
    :attr:`escalation_reason` is set instead, on that refusal: COM-220's own
    text, «model not allowed», so the cause is queryable from this record
    without following the owner-facing escalation back to its cycle.




    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The keys a stored line may carry; anything else is a schema error.
    JSON_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "seq",
            "ts",
            "kind",
            "task",
            "task_id",
            "role",
            "outcome",
            "method",
            "coverage",
            "distance",
            "distance_metric",
            "justification",
            "llm_model",
            "llm_effort",
            "llm_provider",
            "llm_source",
            "llm_fallback",
            "escalation_reason",
        }
    )

    #: The line's address in the file, assigned on append; ``None`` until then.
    seq: int | None = Field(default=None, ge=1)
    #: When the selection was taken, ISO-8601 UTC; stamped on append if blank.
    ts: str = ""
    #: The file this record belongs to — always ``delegation/selection``.
    kind: str = SELECTION_RECORD_KIND
    #: The task the selection was taken over, as it was worded.
    task: str = ""
    #: That task canonically, so a later selection over the same task is
    #: found however it was spelled the second time.
    task_id: str = Field(default="", validate_default=True)
    #: The role the selection landed on; empty only for ``blocked``.
    role: str = ""
    outcome: SelectionOutcome
    #: Which of COM-107's ways closed the gap; ``None`` for a ``blocked``
    #: selection, since nothing closed it.
    method: SelectionMethod | None = None
    #: The share of the requirement the role holds; ``None`` when no role was
    #: measured at all.
    coverage: float | None = Field(default=None, ge=0.0, le=1.0)
    #: How far the role sits from the requirement; ``None`` likewise.
    distance: float | None = Field(default=None, ge=0.0, le=1.0)
    #: Which metric :attr:`distance` was measured under; ``None`` alongside it.
    distance_metric: ProximityMetric | None = None
    justification: str = ""
    #: The registry id of the model a composed role was activated on
    #: (COM-221); ``""`` when this selection resolved no composed-role
    #: profile at all.
    llm_model: str = ""
    #: The effort level that model was activated at; ``""`` alongside
    #: :attr:`llm_model`.
    llm_effort: Effort = ""
    #: The provider that model is actually asked through.
    llm_provider: str = ""
    #: Which of COM-221's three rungs the profile came from — the role's own
    #: ``llm.model``, the per-role routing table, or the project's named
    #: fallback; ``""`` alongside :attr:`llm_model`.
    llm_source: ProfileSource | None = None
    #: Whether :attr:`llm_source` was the fallback rung.
    llm_fallback: bool = False
    #: COM-220's escalation reason when no rung named an allowed model —
    #: «model not allowed» — so the refusal is queryable here as well as
    #: on the owner-facing escalation. ``""`` for every other outcome.
    escalation_reason: str = ""

    @field_validator("task")
    @classmethod
    def _one_line_task(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("task_id")
    @classmethod
    def _canonical_task(cls, value: str, info: ValidationInfo) -> str:
        return task_key(value or info.data.get("task", ""))

    @field_validator("role")
    @classmethod
    def _canonical_role(cls, value: str) -> str:
        return normalise_skill(value)

    @field_validator("kind")
    @classmethod
    def _own_kind(cls, value: str) -> str:
        if value != SELECTION_RECORD_KIND:
            raise ValueError(
                f"a selection record is written under {SELECTION_RECORD_KIND!r}, "
                f"got {value!r}"
            )
        return value

    @implements("COM-107")
    def assert_writable(self) -> None:
        """Raise :class:`SelectionRecordError` unless the record justifies itself.

        The one refusal this file makes: a justification that is blank (or
        only whitespace). :class:`~src.delegation.role_selection.RoleSelection`
        already requires a non-empty justification, so this only ever fires
        against a record built by hand.


        """
        if not self.justification.strip():
            raise SelectionRecordError(
                "a delegation/selection record cannot be written without a "
                "justification: it is what the numbers were decided on"
            )

    def to_json_dict(self) -> dict[str, Any]:
        """The record as the one JSON object its line holds."""
        return {
            "seq": self.seq,
            "ts": self.ts,
            "kind": self.kind,
            "task": self.task,
            "task_id": self.task_id,
            "role": self.role,
            "outcome": self.outcome.value,
            "method": None if self.method is None else self.method.value,
            "coverage": self.coverage,
            "distance": self.distance,
            "distance_metric": (
                None if self.distance_metric is None else self.distance_metric.value
            ),
            "justification": self.justification,
            "llm_model": self.llm_model,
            "llm_effort": str(self.llm_effort),
            "llm_provider": self.llm_provider,
            "llm_source": None if self.llm_source is None else self.llm_source.value,
            "llm_fallback": self.llm_fallback,
            "escalation_reason": self.escalation_reason,
        }

    @classmethod
    @implements("COM-107")
    def from_json_dict(cls, data: Any) -> SelectionRecord:
        """Read a record back, refusing anything the schema does not describe."""
        if not isinstance(data, dict):
            raise SelectionRecordError(
                f"a {SELECTION_RECORD_KIND} record is a JSON object, "
                f"got {type(data).__name__}"
            )

        unknown = sorted(str(key) for key in data if key not in cls.JSON_KEYS)
        if unknown:
            raise SelectionRecordError(
                f"a {SELECTION_RECORD_KIND} record has unknown keys: "
                f"{', '.join(unknown)}; the schema is: "
                f"{', '.join(sorted(cls.JSON_KEYS))}"
            )

        raw_method = data.get("method")
        raw_metric = data.get("distance_metric")
        raw_llm_source = data.get("llm_source")
        # The enum validates the raw value; a missing outcome fails as ValueError.
        raw_outcome: Any = data.get("outcome")
        try:
            return cls(
                seq=data.get("seq"),
                ts=data.get("ts", "") or "",
                kind=data.get("kind", SELECTION_RECORD_KIND) or SELECTION_RECORD_KIND,
                task=data.get("task", "") or "",
                task_id=data.get("task_id", "") or "",
                role=data.get("role", "") or "",
                outcome=SelectionOutcome(raw_outcome),
                method=(None if raw_method is None else SelectionMethod(raw_method)),
                coverage=data.get("coverage"),
                distance=data.get("distance"),
                distance_metric=(
                    None if raw_metric is None else ProximityMetric(raw_metric)
                ),
                justification=data.get("justification", "") or "",
                llm_model=data.get("llm_model", "") or "",
                llm_effort=data.get("llm_effort", "") or "",
                llm_provider=data.get("llm_provider", "") or "",
                llm_source=(
                    None if raw_llm_source is None else ProfileSource(raw_llm_source)
                ),
                llm_fallback=bool(data.get("llm_fallback", False)),
                escalation_reason=data.get("escalation_reason", "") or "",
            )
        except (ValidationError, ValueError) as exc:
            raise SelectionRecordError(
                f"a {SELECTION_RECORD_KIND} record does not match the schema: {exc}"
            ) from exc


@implements("COM-107", "COM-220", "COM-221")
def record_for_selection(
    selection: RoleSelection,
    *,
    gap_closure_method: GapClosureMethod | None = None,
    llm: ResolvedRoleLLM | None = None,
    llm_escalation_reason: str = "",
) -> SelectionRecord:
    """The record ``selection`` is written as.

    ``gap_closure_method`` is COM-107's (a)/(b verdict when the caller ran
    :func:`~src.delegation.gap_closure.close_skill_gap` over the gap this
    selection found — it overrides the method the outcome alone would imply,
    since ``extend_role``/``composed`` cover both catalog and new-role paths
    and only the closure's own verdict says which. Left out, the method is
    read off the outcome alone: reused or matched roles reuse, an extended
    role's skills always come from the catalog
    (:func:`~src.delegation.role_composer.compose_role` draws only from it),
    a composed role is a new point, and a blocked selection closed nothing.

    ``llm`` is COM-221's profile when the caller resolved one for the
    composed role this selection is about
    (:func:`~src.providers.composed_role_llm.resolve_composed_role_llm`);
    left out, the record carries no profile, which is right for a declared
    role (COM-059 routes those on its own) and for a selection nobody
    resolved a profile for at all. ``llm_escalation_reason`` is the other
    side of the same check — COM-220's text, «model not allowed», when the
    caller's resolution found no allowed model — and the two are mutually
    exclusive: a caller passes one or the other, never both.




    """
    match = selection.match
    method = _OUTCOME_METHOD.get(selection.outcome)
    if gap_closure_method is not None and selection.outcome in (
        SelectionOutcome.EXTEND_ROLE,
        SelectionOutcome.COMPOSED,
    ):
        method = SelectionMethod.from_gap_closure(gap_closure_method)
    return SelectionRecord(
        task=selection.task,
        role=selection.role,
        outcome=selection.outcome,
        method=method,
        coverage=None if match is None else match.coverage,
        distance=None if match is None else match.distance,
        distance_metric=None if match is None else match.metric,
        justification=selection.justification,
        llm_model="" if llm is None else llm.model,
        llm_effort="" if llm is None else llm.effort,
        llm_provider="" if llm is None else llm.provider,
        llm_source=None if llm is None else llm.source,
        llm_fallback=False if llm is None else llm.fallback,
        escalation_reason=llm_escalation_reason,
    )


def selection_record_path(project_path: str | Path) -> Path:
    """The file the selection record is kept in, beside ``agents.composed.yaml``."""
    return Path(project_path) / SELECTION_RECORD_FILE_NAME


def _next_seq(project_path: str | Path) -> int:
    """One more than the highest ``seq`` stored; 1 for an empty or absent file."""
    path = selection_record_path(project_path)
    if not path.exists():
        return 1
    highest = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            seq = json.loads(line).get("seq")
        except (json.JSONDecodeError, AttributeError):
            continue
        if isinstance(seq, int) and seq > highest:
            highest = seq
    return highest + 1


@implements("COM-107")
def append_selection_record(
    project_path: str | Path, record: SelectionRecord
) -> SelectionRecord:
    """Append ``record`` to the file and return it as it was stored.

    The stored record differs from the one passed in by :attr:`~SelectionRecord.seq`
    (one more than the last line's) and :attr:`~SelectionRecord.ts` (stamped now
    when the caller left it blank). The write is one ``"a"``-mode line, flushed
    and fsynced, exactly as :func:`src.delegation.composed_journal.append_entry`
    writes its own.


    """
    record.assert_writable()

    path = selection_record_path(project_path)
    stored = record.model_copy(
        update={"seq": _next_seq(project_path), "ts": record.ts.strip() or now_ts()}
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(stored.to_json_dict(), ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    return stored


@implements("COM-107")
def read_selection_records(
    project_path: str | Path,
    *,
    role: str = "",
    task: str = "",
    limit: int = 0,
    offset: int = 0,
    newest_first: bool = True,
) -> tuple[SelectionRecord, ...]:
    """Every stored selection record matching the filters, newest first by default.

    An absent file is an empty record, not an error — nothing has been
    selected yet. A line that is not valid JSON, or is JSON the schema does
    not describe, raises :class:`SelectionRecordError` naming the line.
    ``limit=0`` (the default) asks for every match.


    """
    if limit < 0:
        raise ValueError(f"a page holds no fewer than no records, got limit={limit}")
    if offset < 0:
        raise ValueError(
            f"a page starts no earlier than the first record, got offset={offset}"
        )

    path = selection_record_path(project_path)
    records: list[SelectionRecord] = []
    if path.exists():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SelectionRecordError(
                    f"{path}: line {number} is not valid JSON: {exc}"
                ) from exc
            try:
                records.append(SelectionRecord.from_json_dict(data))
            except SelectionRecordError as exc:
                raise SelectionRecordError(f"{path}: line {number}: {exc}") from exc

    wanted_role = normalise_skill(role)
    wanted_task = task_key(task)
    matching = [
        item
        for item in records
        if (not wanted_role or item.role == wanted_role)
        and (not wanted_task or item.task_id == wanted_task)
    ]
    ordered = list(reversed(matching)) if newest_first else matching
    window = ordered[offset:] if limit == 0 else ordered[offset : offset + limit]
    return tuple(window)
