"""COM-353/COM-354/COM-355: the duty summary of an arbitrary interval, folded
out of the journal alone.

The night the operator wrote down by hand (SRC-BUG-134) is already in the
journal: the incidents, the tasks that finished, the verifications, the
releases, the account limits that fired and every intervention someone made.
This module reads those records back for a caller-given ``[since, until)`` and
assembles them — nothing else is a source, and no model is called. Two
consequences the requirement asks for follow from that directly:

* **Deterministic.** The only inputs are the interval and the journal records
  in it; rows are ordered by ``(ts, seq)``, sections by :data:`SECTION_ORDER`.
  Repeated assembly over an unchanged journal returns a byte-identical
  :meth:`DutySummary.payload`.
* **Never silent.** An interval with no records still returns a summary, with
  :attr:`DutySummary.no_events` set and :data:`NO_EVENTS_MARKER` spelled out;
  a section with no rows is returned present-and-empty with
  :data:`EMPTY_SECTION_MARKER`, never omitted. A blank screen with no
  explanation is the defect COM-354/COM-356 name.

The fixed section set is COM-354's own list — incidents, done/verified/released,
account limits — plus the interventions of COM-355. Every row carries a
:class:`SourceRef` back to the journal record (and the model elements) it was
derived from, so a reader can always get to what the row is a reading of.

Interventions (COM-355) are classified by origin — human, operator, Ops role —
from what the record itself says: an origin field of the payload, else the
agent key, else the kind. One record makes one row: rows of different origins
are never merged, and a record whose origin cannot be determined is kept with
:data:`ORIGIN_UNDETERMINED` rather than dropped, because an intervention nobody
can attribute is exactly the one the owner needs to see.




"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.journal.models import JournalEvent
from src.journal.reader import JournalReader
from src.tracing import implements, implements_module
from src.utils.timeutil import _iso

implements_module("COM-353", "COM-354", "COM-355")


#: Said of an interval whose journal holds no record this summary reads.
NO_EVENTS_MARKER = "no events recorded in interval"

#: Said of a section that is present but has no row in this interval.
EMPTY_SECTION_MARKER = "no data in interval"

#: The origin of an intervention the journal does not let us attribute.
ORIGIN_UNDETERMINED = "undetermined"

#: The three origins COM-355 keeps apart, plus the undetermined one.
ORIGIN_HUMAN = "human"
ORIGIN_OPERATOR = "operator"
ORIGIN_OPS = "ops"

#: Incidents: a failure recognised by some feature — the cause of a deploy
#: failure, an error signature, a plan-health defect.
INCIDENT_KINDS: tuple[str, ...] = (
    "delivery/deploy-incident-opened",
    "delivery/deploy-incident-repeat",
    "delivery/deploy-incident-escalated",
    "delivery/deploy-incident-paused",
    "delivery/error-signature-recorded",
    "delivery/plan-health-defect",
)

#: Done: a delivery task that finished, and the branch of one that landed.
DONE_KINDS: tuple[str, ...] = ("task/done", "task/merge")

#: Verified: the tester's verdict on one attempt.
VERIFIED_KINDS: tuple[str, ...] = ("task/verify",)

#: Released: a revision that reached a stand.
RELEASED_KINDS: tuple[str, ...] = (
    "delivery/green-stand-deployed",
    "delivery/blue-revision-promoted",
)

#: Account limits: the pause a provider limit caused, and the lift of it.
ACCOUNT_LIMIT_KINDS: tuple[str, ...] = ("provider/rate_limited", "provider/resumed")

#: The limit reasons that mean a window was used up rather than merely hit —
#: the plugin's ``LimitReason`` two subscription windows.
EXHAUSTION_REASONS: frozenset[str] = frozenset(
    {"session_limit", "weekly_limit", "quota_exhausted"}
)

#: Interventions: the records of someone acting on the run from outside its
#: own automation — the Ops role, a human, an operator of the installation.
INTERVENTION_KINDS: tuple[str, ...] = (
    "duty/action",
    "duty/action-proposed",
    "duty/action-failed",
    "duty/escalated",
    "ops/action-applied",
    "ops/escalated",
    "delivery/validator-human-round-recorded",
    "delivery/deploy-incident-resolved",
    "gate/decision",
    "server/restart_requested",
)

#: SRE: what the ``sre`` role did over the interval — one kind per count.
SRE_KINDS: dict[str, str] = {
    "sre/incident-triaged": "triaged",
    "sre/source-filed": "filed",
    "sre/question-raised": "raised",
    "sre/call-cost": "cost",
}

#: Section ids in the order the summary always presents them.
SECTION_ORDER: tuple[str, ...] = (
    "incidents",
    "done_verified_released",
    "account_limits",
    "interventions",
    "sre",
)

_SECTION_TITLES: dict[str, str] = {
    "incidents": "Incidents",
    "done_verified_released": "Done / checked / released",
    "account_limits": "Account limits",
    "interventions": "Interventions",
    "sre": "SRE",
}

#: Payload keys that name what an incident was recognised by, most specific
#: first — the row shows the first one the record actually carries.
_RECOGNISED_BY_KEYS: tuple[str, ...] = (
    "cause_key",
    "cause",
    "signature",
    "check",
    "defect",
    "reason",
    "detail",
)

#: Payload keys that name who intervened.
_ORIGIN_KEYS: tuple[str, ...] = (
    "origin",
    "actor",
    "requested_by",
    "decided_by",
    "applied_by",
    "answered_by",
    "author",
    "by",
    "source",
    "role",
)

#: Payload keys that name what an intervention was aimed at.
_TARGET_KEYS: tuple[str, ...] = (
    "subject",
    "task_id",
    "task",
    "addressee_id",
    "element_id",
    "role",
    "plan_id",
    "source_id",
)

#: Payload keys that name how something came out.
_OUTCOME_KEYS: tuple[str, ...] = (
    "outcome",
    "result",
    "decision",
    "verdict",
    "status",
    "action",
)

__all__ = [
    "ACCOUNT_LIMIT_KINDS",
    "DONE_KINDS",
    "DUTY_KINDS",
    "EMPTY_SECTION_MARKER",
    "EXHAUSTION_REASONS",
    "INCIDENT_KINDS",
    "INTERVENTION_KINDS",
    "NO_EVENTS_MARKER",
    "ORIGIN_HUMAN",
    "ORIGIN_OPERATOR",
    "ORIGIN_OPS",
    "ORIGIN_UNDETERMINED",
    "RELEASED_KINDS",
    "SECTION_ORDER",
    "SRE_KINDS",
    "VERIFIED_KINDS",
    "DutyRow",
    "DutySection",
    "DutySummary",
    "SourceRef",
    "build_duty_summary",
    "read_duty_records",
]

#: Every kind the summary reads — the selection handed to the reader.
DUTY_KINDS: tuple[str, ...] = tuple(
    dict.fromkeys(
        INCIDENT_KINDS
        + DONE_KINDS
        + VERIFIED_KINDS
        + RELEASED_KINDS
        + ACCOUNT_LIMIT_KINDS
        + INTERVENTION_KINDS
        + tuple(SRE_KINDS)
    )
)


@implements("COM-354")
class SourceRef(BaseModel):
    """Where a row came from: the journal record, and the elements it touches.

    ``journal_seq`` is the record's own sequence number, which is what makes a
    row checkable — the reader can fetch exactly the record the row is a
    reading of. ``elements`` carries the model elements the record named, so a
    row derived through an element links to it too.


    """

    model_config = ConfigDict(frozen=True)

    journal_seq: int
    kind: str
    ts: str
    run_id: str = ""
    agent: str = ""
    elements: tuple[str, ...] = ()


@implements("COM-354", "COM-355")
class DutyRow(BaseModel):
    """One line of one section, with its back-reference to the journal.

    The fields a section does not use stay empty rather than absent: the UI
    renders one row shape, and an empty string is a rendering decision it can
    make on its own.



    """

    model_config = ConfigDict(frozen=True)

    #: The journal kind the row was read off.
    kind: str
    #: The moment the producer stamped on the record.
    at: str
    #: What happened, in the words of the record.
    title: str
    #: Incidents: the feature the incident was recognised by.
    recognised_by: str = ""
    #: done/verified/released: which of the three this row is.
    activity: str = ""
    #: Account limits: the affected account, and whether the limit was hit or
    #: the window exhausted.
    account_id: str = ""
    limit_event: str = ""
    #: Interventions: who intervened, on what, and how it came out.
    origin: str = ""
    target: str = ""
    outcome: str = ""
    ref: SourceRef


@implements("COM-354")
class DutySection(BaseModel):
    """One section of the summary — present even when it has no rows."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    rows: tuple[DutyRow, ...] = ()
    marker: str = ""
    #: SRE only: incidents triaged, sources filed, questions raised, cost (USD).
    counts: dict[str, float] = {}

    @property
    def empty(self) -> bool:
        """Whether the interval left this section without a single row."""
        return not self.rows


@implements("COM-353", "COM-354")
class DutySummary(BaseModel):
    """The duty summary of one interval: the interval, and its sections."""

    model_config = ConfigDict(frozen=True)

    since: str
    until: str
    sections: tuple[DutySection, ...] = ()
    marker: str = ""

    @property
    def no_events(self) -> bool:
        """Whether the interval holds no record any section could read."""
        return all(section.empty for section in self.sections)

    def section(self, section_id: str) -> DutySection | None:
        """The section with this id, or ``None`` if the id is not one of ours."""
        for section in self.sections:
            if section.id == section_id:
                return section
        return None

    @implements("COM-353")
    def payload(self) -> dict[str, Any]:
        """The summary as a renderer (and a serialiser) gets it.

        Deterministic by construction: the same journal and the same interval
        give the same dict, key for key and row for row.


        """
        data = self.model_dump(mode="json")
        data["no_events"] = self.no_events
        for section, model in zip(data["sections"], self.sections, strict=True):
            section["empty"] = model.empty
        return data


@implements("COM-353")
def read_duty_records(
    project_path: str | Path,
    *,
    since: datetime | str,
    until: datetime | str,
) -> list[JournalEvent]:
    """The journal records of ``[since, until)`` this summary is built from.

    Half-open on purpose: two adjacent intervals share no record, so a night
    and the day after it never count one incident twice. The reader's own
    ``until_ts`` bound is inclusive, hence the strict comparison here.


    """
    since_ts = _ts(since)
    until_ts = _ts(until)
    reader = JournalReader(project_path)
    records = [
        record
        for record in reader.iter_events(
            kinds=DUTY_KINDS, since_ts=since_ts, until_ts=until_ts
        )
        if since_ts <= record.ts < until_ts
    ]
    return sorted(records, key=lambda record: (record.ts, record.seq))


@implements("COM-353", "COM-354", "COM-355")
def build_duty_summary(
    project_path: str | Path,
    *,
    since: datetime | str,
    until: datetime | str,
) -> DutySummary:
    """Assemble the duty summary of ``[since, until)`` from the journal alone.

    No model call, no wall-clock read, no counting of anything the journal does
    not already say: one record becomes one row of one section.




    """
    rows: dict[str, list[DutyRow]] = {section: [] for section in SECTION_ORDER}
    for record in read_duty_records(project_path, since=since, until=until):
        for section_id, row in _rows_for(record):
            rows[section_id].append(row)

    return DutySummary(
        since=_ts(since),
        until=_ts(until),
        sections=tuple(
            DutySection(
                id=section_id,
                title=_SECTION_TITLES[section_id],
                rows=tuple(rows[section_id]),
                marker="" if rows[section_id] else EMPTY_SECTION_MARKER,
                counts=_sre_counts(rows[section_id]) if section_id == "sre" else {},
            )
            for section_id in SECTION_ORDER
        ),
        marker=(
            NO_EVENTS_MARKER
            if not any(rows[section_id] for section_id in SECTION_ORDER)
            else ""
        ),
    )


# ── Internals ──


def _rows_for(record: JournalEvent) -> list[tuple[str, DutyRow]]:
    """The rows one record produces, as ``(section id, row)`` pairs.

    A record can belong to two sections at once — an escalated incident is an
    incident *and* an intervention — and then it is one row in each: the owner
    needs both readings, and neither hides the other.
    """
    ref = _ref(record)
    produced: list[tuple[str, DutyRow]] = []

    if record.kind in INCIDENT_KINDS:
        produced.append(
            (
                "incidents",
                DutyRow(
                    kind=record.kind,
                    at=record.ts,
                    title=_title(record),
                    recognised_by=_recognised_by(record),
                    ref=ref,
                ),
            )
        )
    activity = _activity(record.kind)
    if activity:
        produced.append(
            (
                "done_verified_released",
                DutyRow(
                    kind=record.kind,
                    at=record.ts,
                    title=_title(record),
                    activity=activity,
                    target=_first(record.payload, _TARGET_KEYS)
                    or _first_element(record),
                    outcome=_first(record.payload, _OUTCOME_KEYS),
                    ref=ref,
                ),
            )
        )
    if record.kind in ACCOUNT_LIMIT_KINDS:
        produced.append(
            (
                "account_limits",
                DutyRow(
                    kind=record.kind,
                    at=record.ts,
                    title=_title(record),
                    account_id=_account_id(record),
                    limit_event=_limit_event(record),
                    target=_first(record.payload, _TARGET_KEYS),
                    outcome=_first(record.payload, _OUTCOME_KEYS),
                    ref=ref,
                ),
            )
        )
    if record.kind in INTERVENTION_KINDS:
        produced.append(
            (
                "interventions",
                DutyRow(
                    kind=record.kind,
                    at=record.ts,
                    title=_title(record),
                    origin=_origin(record),
                    target=_first(record.payload, _TARGET_KEYS)
                    or _first_element(record),
                    outcome=_first(record.payload, _OUTCOME_KEYS),
                    ref=ref,
                ),
            )
        )
    if record.kind in SRE_KINDS:
        produced.append(
            (
                "sre",
                DutyRow(
                    kind=record.kind,
                    at=record.ts,
                    title=_title(record),
                    activity=SRE_KINDS[record.kind],
                    target=_first(record.payload, _TARGET_KEYS)
                    or _first_element(record),
                    outcome=_first(record.payload, ("cost_usd",) + _OUTCOME_KEYS),
                    ref=ref,
                ),
            )
        )
    return produced


def _sre_counts(rows: Sequence[DutyRow]) -> dict[str, float]:
    """The four SRE counts, read off the section's own rows."""
    counts: dict[str, float] = {"triaged": 0, "filed": 0, "raised": 0, "cost": 0.0}
    for row in rows:
        if row.activity == "cost":
            try:
                counts["cost"] += float(row.outcome)
            except ValueError:
                pass
        else:
            counts[row.activity] += 1
    return counts


def _ref(record: JournalEvent) -> SourceRef:
    """The back-reference of every row read off ``record``."""
    return SourceRef(
        journal_seq=record.seq,
        kind=record.kind,
        ts=record.ts,
        run_id=record.run_id or "",
        agent=record.agent or "",
        elements=tuple(record.elements),
    )


def _title(record: JournalEvent) -> str:
    """The row's one-liner: the name of the kind, as the journal spells it."""
    if record.kind.startswith("duty/action"):
        payload = record.payload
        title = (
            f"{payload['class']} {payload['subject']} ({record.kind.partition('/')[2]})"
        )
        if record.kind == "duty/action":
            title += f": {json.dumps(payload['before'], sort_keys=True)} → {json.dumps(payload['after'], sort_keys=True)}"
        return title
    _, _, name = record.kind.partition("/")
    return name.replace("_", " ").replace("-", " ")


def _recognised_by(record: JournalEvent) -> str:
    """The feature the incident was recognised by, or the kind that is all we
    have — an incident with no recognisable feature is still an incident."""
    found = _first(record.payload, _RECOGNISED_BY_KEYS)
    return found or record.kind


def _activity(kind: str) -> str:
    """Which of done/verified/released a kind is, or ``""`` for none of them."""
    if kind in DONE_KINDS:
        return "done"
    if kind in VERIFIED_KINDS:
        return "verified"
    if kind in RELEASED_KINDS:
        return "released"
    return ""


def _account_id(record: JournalEvent) -> str:
    """The affected account.

    A record that names the account takes its word for it; otherwise the route
    spells the id the way :mod:`provider_pipeline.model_registry` does for an
    account that declared none — ``"<provider>:<model>"``.
    """
    named = _first(record.payload, ("account_id", "account"))
    if named:
        return named
    provider = _text(record.payload.get("provider"))
    model = _text(record.payload.get("model"))
    if provider and model:
        return f"{provider}:{model}"
    return provider or model


def _limit_event(record: JournalEvent) -> str:
    """Whether the limit was hit, its window exhausted, or the pause lifted."""
    if record.kind == "provider/resumed":
        return "resumed"
    reason = _text(record.payload.get("reason"))
    if reason in EXHAUSTION_REASONS:
        return "exhaustion"
    return "hit"


@implements("COM-355")
def _origin(record: JournalEvent) -> str:
    """Who intervened: human, operator, the Ops role — or undetermined.

    Read in order of how much the record commits to: an origin field of the
    payload first, then the agent key that produced the record, then the kind
    itself. When none of the three says anything,
    :data:`ORIGIN_UNDETERMINED` is the answer — and the row stays.


    """
    for key in _ORIGIN_KEYS:
        origin = _origin_of(_text(record.payload.get(key)))
        if origin:
            return origin
    origin = _origin_of(record.agent or "")
    if origin:
        return origin
    origin = _origin_of(record.kind)
    return origin or ORIGIN_UNDETERMINED


def _origin_of(token: str) -> str:
    """One word mapped onto an origin, or ``""`` when it names none of them."""
    text = token.strip().lower()
    if not text:
        return ""
    if "operator" in text:
        return ORIGIN_OPERATOR
    if "ops" in text:
        return ORIGIN_OPS
    if any(word in text for word in ("human", "owner", "user", "person")):
        return ORIGIN_HUMAN
    return ""


def _first(payload: dict[str, Any], keys: Sequence[str]) -> str:
    """The first of ``keys`` the payload carries a non-empty scalar for."""
    for key in keys:
        value = _text(payload.get(key))
        if value:
            return value
    return ""


def _first_element(record: JournalEvent) -> str:
    """The first model element the record names, if it names one."""
    return record.elements[0] if record.elements else ""


def _text(value: Any) -> str:
    """One payload value as a row shows it; containers are not row material."""
    if value is None or isinstance(value, dict | list | tuple):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _ts(value: datetime | str) -> str:
    """One end of the interval in the journal's own spelling of a moment.

    The same spelling :func:`src.journal.models.now_ts` stamps — UTC,
    milliseconds, ``Z`` — so the interval compares as a plain string against
    the ``ts`` of a record.
    """
    if isinstance(value, str):
        return value
    return _iso(value)
