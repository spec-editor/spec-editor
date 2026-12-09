"""The values the ``delegate`` cycle is made of.

Five steps, three escalation reasons and four records — everything the cycle
moves between :mod:`src.delegation.cycle` transitions over. All of it is data:
frozen models, no clock, no queue, no provider, and no owner prompt anywhere.
The owner is reached only through :class:`Escalation`, which is the cycle's one
owner-facing exit and always carries a justification.


"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from src.tracing import implements, implements_module

implements_module("MOD-015")


__all__ = [
    "AcceptanceResult",
    "CycleTransition",
    "DelegationContext",
    "DelegationOutcome",
    "DelegationStep",
    "Escalation",
    "EscalationReason",
    "Subtask",
]


class DelegationStep(StrEnum):
    """The steps of the ``delegate`` cycle, in the order they run.

    The order is the requirement's own: decompose → select → delegate →
    accept → escalate. Which of them may follow which is
    :data:`~src.delegation.cycle.ALLOWED_STEP_TRANSITIONS`.
    """

    DECOMPOSE = "decompose"
    SELECT = "select"
    DELEGATE = "delegate"
    ACCEPT = "accept"
    ESCALATE = "escalate"


class DelegationOutcome(StrEnum):
    """Where a cycle stands: still running, or finished one of two ways."""

    IN_PROGRESS = "in_progress"
    #: Every subtask was accepted against its readiness criteria.
    ACCEPTED = "accepted"
    #: The cycle left for the owner with a reason and a justification.
    ESCALATED = "escalated"


@implements("MOD-015")
class Subtask(BaseModel):
    """One subtask of the decomposition, with its readiness criteria.

    The criteria are the whole point of the step: a subtask with no criterion
    cannot be handed over (``delegate`` has nothing to pass as acceptance
    criteria) and cannot be accepted (``accept`` has nothing to check), so an
    empty list is refused here rather than later.


    """

    model_config = ConfigDict(frozen=True)

    id: str
    goal: str
    #: What "done" means for this subtask, in decomposition order. Doubles as
    #: the acceptance criteria handed to the assignee at the delegate step.
    readiness_criteria: tuple[str, ...]

    @field_validator("id", "goal")
    @classmethod
    def _required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a subtask needs both an id and a goal")
        return stripped

    @field_validator("readiness_criteria")
    @classmethod
    def _criteria_explicit(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        criteria = tuple(item.strip() for item in value if item.strip())
        if not criteria:
            raise ValueError("a subtask must carry at least one readiness criterion")
        if len(set(criteria)) != len(criteria):
            raise ValueError("readiness criteria must be distinct")
        return criteria


@implements("MOD-015")
class DelegationContext(BaseModel):
    """What the assignee is handed: the subtask, the context and the criteria.

    One attempt of one subtask with one role. A rework is a new context with
    :attr:`attempt` raised and :attr:`rework_brief` set, which is how the
    ``accept`` → ``delegate`` edge stays visible in the state.


    """

    model_config = ConfigDict(frozen=True)

    subtask: Subtask
    #: The role the subtask goes to — an existing role of the Agents tree, or
    #: one the composer produced for it.
    role: str
    #: The context handed over with the subtask: element ids, artefacts, notes.
    materials: tuple[str, ...] = ()
    #: 1 for the first handover, 2 for the first rework, and so on.
    attempt: int = 1
    #: Set on a rework: the unmet criteria the assignee is asked to finish.
    rework_brief: str = ""

    @field_validator("role")
    @classmethod
    def _role_named(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a delegation needs the role it goes to")
        return stripped

    @field_validator("attempt")
    @classmethod
    def _attempt_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("attempts are counted from 1")
        return value

    @property
    def acceptance_criteria(self) -> tuple[str, ...]:
        """The criteria the assignee is accepted against — the subtask's own.

        Never a separate list: the criteria written at ``decompose`` are the
        criteria handed over at ``delegate`` and checked at ``accept``.
        """
        return self.subtask.readiness_criteria


@implements("MOD-015")
class AcceptanceResult(BaseModel):
    """The acceptance check of one attempt: which criteria stayed unmet.

    Acceptance is the absence of unmet criteria, not a separate flag, so a
    result cannot claim to be accepted while naming what is missing.


    """

    model_config = ConfigDict(frozen=True)

    subtask_id: str
    #: The readiness criteria the result did not satisfy, in subtask order.
    unmet_criteria: tuple[str, ...] = ()
    #: Free-text note of the check, kept beside the verdict.
    note: str = ""

    @field_validator("unmet_criteria")
    @classmethod
    def _strip_criteria(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(item.strip() for item in value if item.strip())

    @property
    def accepted(self) -> bool:
        """Whether the result met every readiness criterion."""
        return not self.unmet_criteria


class EscalationReason(StrEnum):
    """Why a cycle goes to the owner. The requirement names three."""

    #: The same subtask failed acceptance again after a rework.
    REPEATED_FAILURE = "repeated_failure"
    #: The subtask needs rights the chosen role cannot hold, or two roles
    #: claim rights over it that cannot both apply.
    PERMISSION_CONFLICT = "permission_conflict"
    #: An inherited prohibition covers the subtask — a blocked skill, a
    #: project-level ban. A prohibition is never lifted by delegating.
    PROHIBITION = "prohibition"


@implements("MOD-015")
class Escalation(BaseModel):
    """The cycle's one owner-facing exit: a reason plus a justification."""

    model_config = ConfigDict(frozen=True)

    reason: EscalationReason
    #: Why the owner is being asked — the requirement's «with a justification».
    justification: str
    subtask_id: str = ""
    role: str = ""
    #: How many attempts the subtask had spent when it was escalated.
    attempts: int = 0

    @field_validator("justification")
    @classmethod
    def _justified(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("an escalation must carry its justification")
        return stripped


@implements("MOD-015")
class CycleTransition(BaseModel):
    """One step of the cycle, recorded so it can be journalled.

    Every transition the machine makes produces exactly one of these, in
    order; writing them to the journal is the journalling component's work,
    not this module's.


    """

    model_config = ConfigDict(frozen=True)

    #: The step left behind; ``None`` on the transition that starts a cycle.
    from_step: DelegationStep | None
    to_step: DelegationStep
    #: Why the machine moved — the rule that fired, in plain words.
    reason: str
    subtask_id: str = ""
    role: str = ""

    @model_validator(mode="after")
    def _reason_given(self) -> CycleTransition:
        if not self.reason.strip():
            raise ValueError(
                f"transition to {self.to_step} must say why it happened, "
                "since it is journalled"
            )
        return self
