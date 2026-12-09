"""``GateDecision``: the record of one gate decision, and its journal.

Per ENT-013 a gate decision is written down exactly once per decision, and
that record is the only source of truth about who closed a gate and on what
grounds. Two halves live here, and nothing else:

- :class:`GateDecision` — the closed schema of one decision: ``id``,
  ``gate_type``, ``target``, ``risk_class``, ``product_visible``,
  ``verdict``, ``by``, ``author_role``, ``verifier_role``, ``rationale``,
  ``evidence_refs``, ``rounds`` and ``created_at``. ``extra="forbid"``, so a
  field this schema does not name is a ``ValidationError`` rather than a
  payload key nobody reads; ``rationale`` may not be empty, because a
  decision with no grounds is what ENT-013 exists to make impossible.
- :class:`GateDecisionJournal` — append and read that record through the
  project journal (``gate/decision``, already a known kind — see
  :data:`src.journal.models.KNOWN_KINDS`), so a decision lands in the same
  append-only log as the runs and the tester verdicts it cites, and the
  ``task_records`` projection keeps folding it with no change.

Records are written for *every* decision, not only for the ones that close a
gate: a refusal on the self-review ban (:data:`REASON_SELF_REVIEW_FORBIDDEN`)
and an escalation to a human are decisions too, and
:meth:`GateDecisionJournal.append` is the only door for all of them.

The one invariant the schema itself enforces is the data half of COM-145's
self-review ban: a consensus verdict of ``approved`` whose ``verifier_role``
is the artifact's ``author_role`` cannot be constructed at all. The record
that *does* belong in the journal for that situation is the refusal — a
``blocked``/``escalated`` verdict carrying ``reason=self_review_forbidden``
— which is exactly what :func:`self_review_forbidden` builds.

Which verifier a gate picks, how many rounds mediation gets and when a gate
waits for a human are COM-145..COM-149's business; this module holds no gate
logic and reads no policy.


"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.journal import get_journal
from src.journal.models import JournalEvent, now_ts
from src.journal.reader import JournalReader
from src.methodology.risk_class import OVERRIDE_BY_RE, RiskClass
from src.tracing import implements, implements_module

implements_module("ENT-013")


#: The journal kind every gate decision is written under.
GATE_DECISION_KIND = "gate/decision"

#: ``by`` for a decision no role was asked for: risk A/B, decided by the
#: deterministic checks alone.
BY_AUTO = "auto"

#: The consensus scopes ENT-013 names, one per gate type.
BY_CONSENSUS_ANALYSTS = "consensus:analysts"
BY_CONSENSUS_PLAN_REVIEW = "consensus:plan-review"
BY_CONSENSUS_RELEASE_REVIEW = "consensus:release-review"

#: The reason of a decision refused because the only available verifier is
#: the author of the artefact (COM-145).
REASON_SELF_REVIEW_FORBIDDEN = "self_review_forbidden"

_BY_RE = re.compile(r"^(auto|consensus:[a-z][a-z0-9-]{0,39}|human:[^\s]{1,63})$")

#: A role identity, as ``author_role``/``verifier_role`` spell one. Shared with
#: :class:`src.methodology.gate_verifier.RoleIdentity`, so a role the verifier
#: may pick is a role the journal accepts.
ROLE_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def by_human(actor: str) -> str:
    """``by`` for a decision a human made: ``human:<id>``."""
    return f"human:{actor}"


def new_decision_id() -> str:
    """A fresh decision id (``GD-<hex>``)."""
    return f"GD-{uuid4().hex[:12]}"


class GateType(StrEnum):
    """The gates a decision can be about (ENT-013)."""

    REVIEW = "review"
    PLAN = "plan"
    RELEASE = "release"


class GateVerdict(StrEnum):
    """What one decision did to the gate (ENT-013).

    ``approved``/``rejected`` close it, ``blocked`` leaves it shut without a
    verifier having ruled on the artefact, ``escalated`` hands it to a human.
    """

    APPROVED = "approved"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    ESCALATED = "escalated"


@implements("ENT-013")
class GateDecision(BaseModel):
    """One decision on one gate — the whole of ENT-013's schema."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=new_decision_id)
    gate_type: GateType
    #: The artefact or batch decided on (an element id, a plan id, a wave).
    target: str
    risk_class: RiskClass
    product_visible: bool
    #: Who overrode the automatic classification of ``risk_class`` /
    #: ``product_visible``, when one did (COM-149): ``human:<id>`` or a role
    #: identity. ``None`` when the class travelling with this decision is the
    #: one :func:`src.methodology.risk_class.classify_change` computed.
    risk_override_by: str | None = None
    verdict: GateVerdict
    #: ``auto`` | ``consensus:<scope>`` | ``human:<id>``.
    by: str
    #: The role that authored the artefact under the gate.
    author_role: str | None
    #: The role that verified it — ``None`` when none was asked (``auto``) or
    #: none could be (the refusal this module's ban produces).
    verifier_role: str | None
    #: Why, in words. Never empty.
    rationale: str
    #: The evidence cited: tester verdicts, deploy manifest, stand hash, NFR
    #: measurements — ids and references, not their contents.
    evidence_refs: tuple[str, ...] = ()
    #: Mediation rounds spent before this decision (0 when none were).
    rounds: int = 0
    #: A code for a decision that is not a ruling on the artefact, e.g.
    #: :data:`REASON_SELF_REVIEW_FORBIDDEN`.
    reason: str | None = None
    created_at: str = Field(default_factory=now_ts)

    @field_validator("id", "target", "rationale")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("by")
    @classmethod
    def _validate_by(cls, value: str) -> str:
        text = value.strip()
        if not _BY_RE.match(text):
            raise ValueError(
                f"{value!r} is not a valid `by`: expected 'auto', "
                "'consensus:<scope>' or 'human:<id>'"
            )
        return text

    @field_validator("author_role", "verifier_role")
    @classmethod
    def _validate_role(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not ROLE_RE.match(text):
            raise ValueError(f"{value!r} is not a valid role identity")
        return text

    @field_validator("risk_override_by")
    @classmethod
    def _validate_override_author(cls, value: str | None) -> str | None:
        """A manual classification is never anonymous (COM-149)."""
        if value is None:
            return None
        text = value.strip()
        if not OVERRIDE_BY_RE.match(text):
            raise ValueError(
                f"{value!r} is not a valid override author: expected "
                "'human:<id>' or a role identity"
            )
        return text

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not _REASON_RE.match(text):
            raise ValueError(f"{value!r} is not a valid reason code")
        return text

    @field_validator("rounds")
    @classmethod
    def _validate_rounds(cls, value: int) -> int:
        if value < 0:
            raise ValueError("rounds must not be negative")
        return int(value)

    @model_validator(mode="after")
    def _no_self_approval(self) -> GateDecision:
        """A consensus ``approved`` by the artefact's own author is not a record.

        The data half of COM-145: the author never verifies itself, so the
        journal must not be able to hold a line that says it did. The refusal
        (:func:`self_review_forbidden`) is what gets written instead.
        """
        if (
            self.verdict is GateVerdict.APPROVED
            and self.by.startswith("consensus:")
            and self.verifier_role is not None
            and self.verifier_role == self.author_role
        ):
            raise ValueError(
                f"verifier_role {self.verifier_role!r} is the author of "
                f"{self.target!r}: a consensus gate cannot be approved by the "
                f"author ({REASON_SELF_REVIEW_FORBIDDEN})"
            )
        return self

    def to_payload(self) -> dict[str, object]:
        """This record as the journal payload of a ``gate/decision`` event."""
        return self.model_dump(mode="json")


def self_review_forbidden(
    *,
    gate_type: GateType,
    target: str,
    risk_class: RiskClass,
    product_visible: bool,
    author_role: str,
    by: str,
    rationale: str,
    verdict: GateVerdict = GateVerdict.ESCALATED,
    evidence_refs: Iterable[str] = (),
    rounds: int = 0,
) -> GateDecision:
    """The record of a gate not closed because only the author could verify it.

    ``verifier_role`` is the author — that *is* the fact being recorded — and
    ``reason`` is :data:`REASON_SELF_REVIEW_FORBIDDEN`, so the refusal is
    findable in the journal without reading anybody's prose.
    """
    return GateDecision(
        gate_type=gate_type,
        target=target,
        risk_class=risk_class,
        product_visible=product_visible,
        verdict=verdict,
        by=by,
        author_role=author_role,
        verifier_role=author_role,
        rationale=rationale,
        evidence_refs=tuple(evidence_refs),
        rounds=rounds,
        reason=REASON_SELF_REVIEW_FORBIDDEN,
    )


class GateDecisionJournalError(RuntimeError):
    """Raised when a decision could not be written to the journal."""


@implements("ENT-013")
class GateDecisionJournal:
    """Appends and reads :class:`GateDecision` records of one project.

    Writing is *not* best-effort (unlike :func:`src.journal.context.emit`): a
    decision that never reached the journal is a gate closed with no record
    of who closed it, which ENT-013 forbids, so a disabled or unwritable
    journal raises :class:`GateDecisionJournalError` instead of being
    swallowed. Reading skips a line that no longer validates as a
    ``GateDecision``, the same way every other journal reader tolerates a
    damaged line rather than letting it hide the rest of the log.


    """

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)

    @property
    def project_path(self) -> Path:
        return self._project_path

    def append(
        self,
        decision: GateDecision,
        *,
        run_id: str | None = None,
        agent: str | None = None,
        elements: Iterable[str] | None = None,
    ) -> JournalEvent:
        """Append ``decision`` as one ``gate/decision`` event. Returns it.

        ``elements`` defaults to the decision's ``target``, so a decision is
        reachable from the artefact it is about; ``run_id`` ties it back to
        the run whose transcript produced the verdict.
        """
        writer = get_journal(self._project_path)
        if writer is None:
            raise GateDecisionJournalError(
                f"journal unavailable for {self._project_path}: gate decision "
                f"{decision.id} for {decision.target} was not recorded"
            )
        try:
            return writer.append(
                GATE_DECISION_KIND,
                decision.to_payload(),
                run_id=run_id,
                agent=agent,
                elements=(
                    list(elements) if elements is not None else [decision.target]
                ),
                ts=decision.created_at,
            )
        except OSError as exc:
            raise GateDecisionJournalError(
                f"gate decision {decision.id} for {decision.target} was not "
                f"recorded: {exc}"
            ) from exc

    def read(
        self,
        *,
        gate_type: GateType | None = None,
        target: str | None = None,
        verdict: GateVerdict | None = None,
        reason: str | None = None,
        since_ts: str | None = None,
    ) -> list[GateDecision]:
        """Every recorded decision matching the filters, oldest first."""
        return list(
            self.iter_decisions(
                gate_type=gate_type,
                target=target,
                verdict=verdict,
                reason=reason,
                since_ts=since_ts,
            )
        )

    def iter_decisions(
        self,
        *,
        gate_type: GateType | None = None,
        target: str | None = None,
        verdict: GateVerdict | None = None,
        reason: str | None = None,
        since_ts: str | None = None,
    ) -> Iterator[GateDecision]:
        """Stream of recorded decisions matching the filters, oldest first."""
        reader = JournalReader(self._project_path)
        for event in reader.iter_events(
            kinds=[GATE_DECISION_KIND],
            element=target,
            since_ts=since_ts,
        ):
            decision = _decision_from_payload(event.payload)
            if decision is None:
                continue
            if gate_type is not None and decision.gate_type != gate_type:
                continue
            if target is not None and decision.target != target:
                continue
            if verdict is not None and decision.verdict != verdict:
                continue
            if reason is not None and decision.reason != reason:
                continue
            yield decision

    def last_for(
        self, target: str, *, gate_type: GateType | None = None
    ) -> GateDecision | None:
        """The most recent decision recorded for ``target``, if any."""
        last: GateDecision | None = None
        for decision in self.iter_decisions(target=target, gate_type=gate_type):
            last = decision
        return last


@implements("COM-180")
def _decision_from_payload(payload: dict[str, object]) -> GateDecision | None:
    """``payload`` as a :class:`GateDecision`, or ``None`` if it is not one.

    A ``gate/decision`` line written before ENT-013 (or by a hand edit) is
    skipped rather than raised on — one unreadable line never hides the
    decisions around it.
    """
    try:
        # The journal stamps its own envelope (project, copy, writer_id,
        # build_revision, ...) onto every payload; only ENT-013's fields are
        # the decision.
        decision = {k: v for k, v in payload.items() if k in GateDecision.model_fields}
        return GateDecision.model_validate(decision)
    except Exception:
        return None


__all__ = [
    "BY_AUTO",
    "BY_CONSENSUS_ANALYSTS",
    "BY_CONSENSUS_PLAN_REVIEW",
    "BY_CONSENSUS_RELEASE_REVIEW",
    "GATE_DECISION_KIND",
    "REASON_SELF_REVIEW_FORBIDDEN",
    "ROLE_RE",
    "GateDecision",
    "GateDecisionJournal",
    "GateDecisionJournalError",
    "GateType",
    "GateVerdict",
    "by_human",
    "new_decision_id",
    "self_review_forbidden",
]
