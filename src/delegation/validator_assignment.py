"""Assigning a task's verifier, with COM-109's independence at the door.

:mod:`src.delegation.role_space` answers the question — «a verifier role for
a task cannot be assigned if its distance to the performer role is below
the independence threshold» — as a pure verdict over two points. This module is
where that verdict is *applied* to a project: the two roles are read out of
``agents.composed.yaml``, measured under the project's own thresholds
(``delegation.role_space``), and the assignment either happens or is refused.

A refusal is the point of the module, so it is never a bare ``False``:
:attr:`ValidatorAssignment.violation` carries the
:class:`~src.delegation.role_space.IndependenceCode` a caller branches on, the
axes the two roles failed to differ on and the threshold the distance missed.
The same values go into the journal line
(:data:`VALIDATOR_BLOCKED_KIND`) as flat scalars, which is how they reach the
web UI: the journal is tailed and republished over SSE
(:mod:`src.mcp.sse_journal`), and only scalar payload fields survive that trip.
The assignment API — ``spec_editor_system``'s ``assign_task_validator``
(:func:`src.mcp.system_tools.handle_system_command`) — answers with the same
code, so the tool answer, the journal and the UI say one thing.

Both outcomes are journalled, not only the refusal: a verifier that *was*
assigned is the other half of the audit, and a project where nothing was ever
blocked is then distinguishable from one where nothing was ever checked.

Names are resolved through COM-109's tombstones
(:func:`~src.delegation.role_store.resolve_role_name`) before anything is
measured, so a role that deduplication merged away is checked at the point its
work actually goes to — otherwise the merged record's stale coordinates would
decide an independence question about a role that no longer exists. A name the
store does not hold at all raises
:class:`~src.delegation.role_switch.UnknownComposedRoleError` rather than
answering, since an assignment aimed at nothing is not a refusal to explain.

The SOUL cores are the caller's, as everywhere else in the package: embedding a
role's identity belongs to whoever holds the embedder, and an absent core is an
honest point on the two remaining axes (and, by
:func:`~src.delegation.role_space.soul_distance`, a conservative one — a
missing embedding never buys independence).

Pure of everything but those two reads and the journal line: nothing here
writes a role record, and what the caller does with an assignment it was
granted is the caller's.


"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.delegation.role_space import (
    IndependenceVerdict,
    IndependenceViolation,
    RoleSpaceConfig,
    check_validator_independence,
    load_role_space_config,
    role_point,
)
from src.delegation.role_spec import RoleSpec, normalise_skill, task_key
from src.delegation.role_store import load_composed_roles, resolve_role_name
from src.delegation.role_switch import UnknownComposedRoleError
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-109")


__all__ = [
    "VALIDATOR_ASSIGNED_KIND",
    "VALIDATOR_BLOCKED_KIND",
    "UnknownComposedRoleError",
    "ValidatorAssignment",
    "assign_task_validator",
    "check_assignment",
]

#: The journal kind a granted verifier assignment is written under.
VALIDATOR_ASSIGNED_KIND = "delegation/validator-assigned"

#: The journal kind a refused one is written under. The UI reads the code, the
#: axes and the threshold straight off this line's payload.
VALIDATOR_BLOCKED_KIND = "delegation/validator-blocked"


@implements("COM-109")
class ValidatorAssignment(BaseModel):
    """The answer to «may this role verify that role's work on this task?».

    :attr:`assigned` is the decision and :attr:`verdict` is everything it was
    taken on — the per-axis distances, the thresholds, and the refusal when
    there is one. The role names are the ones the assignment actually holds,
    which is to say the ones the tombstones resolved to, not necessarily the
    ones the caller asked with.


    """

    model_config = ConfigDict(frozen=True)

    #: Whether the verifier may take the job.
    assigned: bool
    #: The task the verifier was being assigned to, and its canonical key.
    task: str = ""
    task_id: str = ""
    #: The role that did the work, after tombstone resolution.
    performer: str
    #: The role that would check it, after tombstone resolution.
    validator: str
    verdict: IndependenceVerdict

    @property
    def violation(self) -> IndependenceViolation | None:
        """The machine-readable refusal; ``None`` when the assignment stands."""
        return self.verdict.violation

    @property
    def code(self) -> str:
        """The refusal's code, or the empty string when nothing was refused."""
        return self.verdict.code

    @property
    def reason(self) -> str:
        """Why the assignment was granted, or the explicit cause of the block."""
        return self.verdict.reason


def _resolved_role(roles: Mapping[str, RoleSpec], name: str, *, part: str) -> RoleSpec:
    """The live record ``name`` names, through the tombstones, or a raise."""
    canonical = normalise_skill(name)
    if canonical not in roles:
        raise UnknownComposedRoleError(
            f"the {part} role {canonical or name!r} is not a composed role of this "
            f"project; known roles: {', '.join(sorted(roles)) or 'none'}"
        )
    return roles[resolve_role_name(roles, canonical)]


@implements("COM-109")
def check_assignment(
    roles: Mapping[str, RoleSpec],
    *,
    performer: str,
    validator: str,
    config: RoleSpaceConfig,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
) -> IndependenceVerdict:
    """The independence verdict for two roles of ``roles``, and nothing else.

    The pure half of :func:`assign_task_validator`: the tombstones are
    resolved, the two points are built and
    :func:`~src.delegation.role_space.check_validator_independence` decides.
    No journal, no file — a caller that only wants to know whether a pairing
    would be refused (an API listing the verifiers a task may have, say) asks
    here and writes nothing.


    """
    performer_role = _resolved_role(roles, performer, part="performer")
    validator_role = _resolved_role(roles, validator, part="validator")
    performer_core, validator_core = _soul_cores(
        performer_role, validator_role, soul_cores or {}
    )
    return check_validator_independence(
        role_point(performer_role, soul_core=performer_core),
        role_point(validator_role, soul_core=validator_core),
        config=config,
    )


@implements("COM-109")
def _soul_cores(
    performer: RoleSpec,
    validator: RoleSpec,
    cores: Mapping[str, Sequence[float]],
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """The two SOUL cores the pair is measured with.

    The caller's embeddings when it has them. When it has none for either
    side — the assignment API holds no embedder — the cores are read off the
    roles' identities (:attr:`~src.delegation.role_spec.RoleSpec.soul_core_source`)
    as a discrete axis, the way the model axis always is: two stated identities
    that differ are antipodal cores, anything else is one shared core. Without
    this a verifier given another SOUL could never be told apart from its
    performer through the API, and the rule's SOUL half would be unreachable.
    Still conservative: an empty identity never buys independence.


    """
    performer_core = tuple(cores.get(performer.name, ()))
    validator_core = tuple(cores.get(validator.name, ()))
    if performer_core or validator_core:
        return performer_core, validator_core

    performer_soul = " ".join(performer.soul_core_source.split())
    validator_soul = " ".join(validator.soul_core_source.split())
    if performer_soul and validator_soul and performer_soul != validator_soul:
        return (1.0,), (-1.0,)
    return (), ()


@implements("COM-109")
def assign_task_validator(
    project_path: str | Path,
    task: str,
    *,
    performer: str,
    validator: str,
    config: RoleSpaceConfig | None = None,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
) -> ValidatorAssignment:
    """Assign ``validator`` to check ``performer``'s work on ``task``, or refuse.

    COM-109's independence rule as an operation. The composed roles are read,
    both names are resolved through the tombstones, the project's own
    thresholds are loaded unless the caller pins them, and the verdict decides:
    an independent verifier is assigned and journalled under
    :data:`VALIDATOR_ASSIGNED_KIND`, a dependent one is refused and journalled
    under :data:`VALIDATOR_BLOCKED_KIND` with the code, the axes and the
    threshold on the line.

    The refusal is returned rather than raised — a blocked verifier is an
    ordinary answer the caller has to relay to an API, a UI and a manager
    choosing the next candidate, not an exceptional state. What *is* raised is
    a role the project does not hold
    (:class:`~src.delegation.role_switch.UnknownComposedRoleError`) and a
    ``delegation.role_space`` section that cannot be read
    (:class:`~src.delegation.role_space.RoleSpaceConfigError`): a threshold
    nobody could apply must not come back as an assignment that stands.

    Nothing about the task itself is stored here. The assignment is the
    caller's to record on its own task; this door decides whether it may.


    """
    statement = " ".join(task.split())
    if not statement:
        raise ValueError(
            "a verifier is assigned to a task: the task's statement is what the "
            "assignment is journalled against"
        )

    roles = load_composed_roles(project_path)
    thresholds = config or load_role_space_config(project_path)
    verdict = check_assignment(
        roles,
        performer=performer,
        validator=validator,
        config=thresholds,
        soul_cores=soul_cores,
    )

    assignment = ValidatorAssignment(
        assigned=verdict.independent,
        task=statement,
        task_id=task_key(statement),
        performer=verdict.performer,
        validator=verdict.validator,
        verdict=verdict,
    )
    _journal(project_path, assignment)
    return assignment


@implements("COM-109")
def _journal(project_path: str | Path, assignment: ValidatorAssignment) -> None:
    """Write the decision to the delegation journal, as flat scalars.

    Flat on purpose: the bridge that republishes the journal over SSE keeps
    only scalar top-level fields (:mod:`src.mcp.sse_journal`), so a nested
    violation object would reach the UI as nothing at all. The distance and the
    threshold are numbers rather than a formatted string for the same reason —
    the UI compares them, the ``reason`` is what it shows.


    """
    violation = assignment.violation
    payload = {
        "task_id": assignment.task_id,
        "task": assignment.task,
        "performer": assignment.performer,
        "validator": assignment.validator,
        "assigned": assignment.assigned,
        "code": assignment.code,
        # Joined rather than listed: a list is dropped on the way to the UI.
        "axes": ", ".join(
            violation.axes
            if violation is not None
            else assignment.verdict.distance.differing_axes
        ),
        "distance": assignment.verdict.distance.total,
        "threshold": assignment.verdict.distance.config.independence_threshold,
        "reason": assignment.reason,
    }
    # No ``elements``: the task key is a canonicalised statement, not an
    # element id, and an element-scoped read must not pick this line up as one.
    emit_op_event(
        VALIDATOR_ASSIGNED_KIND if assignment.assigned else VALIDATOR_BLOCKED_KIND,
        "info",
        VALIDATOR_ASSIGNED_KIND if assignment.assigned else VALIDATOR_BLOCKED_KIND,
        payload,
        project_path=project_path,
        element_id="COM-109",
        delivery=True,
        operation=VALIDATOR_ASSIGNED_KIND
        if assignment.assigned
        else VALIDATOR_BLOCKED_KIND,
        outcome="ok",
    )
