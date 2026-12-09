"""Revising the team when ``select`` finds a coverage gap — automatically.

COM-080's second paragraph: «Team revision runs automatically when
a coverage gap is found: if, at the ``select`` step of the skill delegate no
existing role covers the required skill, Product Manager the Product Manager extends
the team with a new role or widens the skills of an existing one». This module is that
revision, and it is the one place where the ``select`` step's *decision* becomes
a change to the team on disk.

The split with :mod:`src.delegation.role_selection` is kept: the step decides
and writes nothing, this module writes what the step decided. It is given the
:class:`~src.delegation.role_selection.RoleSelection` the step produced and
answers with a :class:`TeamRevision` in one of four shapes
(:class:`TeamRevisionAction`):

``none``
    A role of the tree covered the requirement (or one composed for this very
    task was reused): there is no gap, so nothing is composed, nothing is
    extended and no file is touched.
``role_composed``
    Nothing covered the requirement and the gap was too large for one more
    skill, so the composer's new role is stored in ``agents.composed.yaml`` and
    the decision is written to the ``team/composed`` journal as ``created``.
``skills_extended``
    The gap to the nearest role was within COM-108's thresholds, so that role
    gains exactly the missing skills — through the composer, which is what
    keeps the catalog gate, the derived rights and the project's prohibitions
    in force — and the decision is journalled as ``updated``.
``blocked``
    The catalog gate refused a required skill, so the team cannot be revised to
    cover it. Nothing is written: the caller escalates with
    :attr:`TeamRevision.blocked` in hand.

Three properties of the operation are deliberate and are what the tests hold:

* **No owner confirmation.** There is no prompt, no callback and no approval
  flag anywhere in this module — the revision is applied the moment the gap is
  found, and the revised role is selectable immediately. The owner's own fields
  (the switch, the archive flag, the owner) are never written here, so the one
  thing the owner *does* control keeps working exactly as before.
* **Every decision is justified in ``team/composed``.** The journal line is
  appended before the record is stored and carries the gap it closes, so a role
  can never appear in ``agents.composed.yaml`` without the line that says why.
  The line says it as structure too — trigger ``coverage-gap``, the skills the
  step required, the diff the decision made to the role and COM-108's applied
  condition with the numbers it fired on
  (:class:`~src.delegation.role_composer.StrategyRationale`) — so a reader does
  not have to parse the prose to tell an extension from a composition, nor to
  check either against the thresholds that were in force.
  A role composed without a journal ref of its own is linked back to that line
  (:class:`~src.delegation.role_spec.RoleJournalRef`).
* **Extending goes through the composer too.** The extended role is composed
  from its current skills *plus* the missing ones, so a skill that has since
  been quarantined, left unscanned or marked ``dangerous`` blocks the extension
  rather than surviving on a role that is being rewritten anyway. Everything
  else about an existing record — its purpose, its human-written SOUL, its
  provenance, the owner's fields — is carried over untouched.

A declared role of the tree can be extended as well: the extension is stored as
a composed record under the same name, which is how the Agents tree reads it
back (a composed record wins the name, «since the record *is* that role as it
stands now»). The file the methodology or ``agents.yaml`` declares the role in
is never edited — machines write ``agents.composed.yaml`` only.


"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.agents.product_manager.team_formation import PRODUCT_MANAGER
from src.config import get_logger
from src.delegation.composed_journal import (
    ComposedAction,
    ComposedJournalEntry,
    ComposedTrigger,
    DecisionAuthor,
    append_entry,
    entry_for_role,
)
from src.delegation.cycle import DelegationCycle
from src.delegation.required_vector import RequiredSkillVector
from src.delegation.role_composer import RoleComposition, compose_role
from src.delegation.role_selection import (
    AgentsTree,
    RoleSelection,
    SelectionOutcome,
    select_step,
)
from src.delegation.role_spec import (
    Author,
    BlockedSkill,
    RoleJournalRef,
    RoleProvenance,
    RoleSpec,
    RoleStructuralType,
    SkillCatalog,
)
from src.delegation.role_store import (
    load_composed_roles,
    resolve_role_name,
    save_composed_roles,
)
from src.delegation.role_vector import SkillVector
from src.journal.models import now_ts
from src.providers import model_registry_service
from src.providers.composed_role_llm import (
    MODEL_NOT_ALLOWED_REASON,
    load_composed_role_llm_config,
    resolve_composed_role_llm,
)
from src.providers.role_llm import ResolvedRoleLLM, load_role_llm_config
from src.tracing import implements, implements_module

implements_module("COM-080")


logger = get_logger(__name__)

__all__ = [
    "TeamRevision",
    "TeamRevisionAction",
    "revise_team_on_gap",
    "select_with_team_revision",
]


@implements("COM-080")
class TeamRevisionAction(StrEnum):
    """What the revision did to the team."""

    #: An existing role covered the requirement: nothing was changed.
    NONE = "none"
    #: A new role was composed into the team and stored.
    ROLE_COMPOSED = "role_composed"
    #: An existing role gained the missing skills.
    SKILLS_EXTENDED = "skills_extended"
    #: A required skill was refused by the catalog gate: nothing was changed.
    BLOCKED = "blocked"


@implements("COM-080")
class TeamRevision(BaseModel):
    """The revision: what was decided, what was stored, and why.

    :attr:`role` is the record as it was written — the composed role or the
    extended one — and :attr:`entry` the ``team/composed`` line justifying it,
    with the ``seq`` the file gave it. Both are ``None`` when nothing was
    changed, which is the case both for a requirement the tree already covered
    and for one the catalog refused to staff.


    """

    model_config = ConfigDict(frozen=True)

    action: TeamRevisionAction
    #: The selection the revision was taken on.
    selection: RoleSelection
    #: The stored record, when one was written.
    role: RoleSpec | None = None
    #: The ``team/composed`` record justifying the decision, as stored.
    entry: ComposedJournalEntry | None = None
    #: The skills the catalog gate refused, when the revision was blocked.
    blocked: tuple[BlockedSkill, ...] = ()
    justification: str = ""

    @property
    def changed(self) -> bool:
        """Whether the team was actually changed — a role written, that is."""
        return self.role is not None

    @property
    def role_name(self) -> str:
        """The role the revision is about; empty when there is none."""
        return self.role.name if self.role is not None else self.selection.role


@implements("COM-080")
def revise_team_on_gap(
    project_path: str | Path,
    selection: RoleSelection,
    tree: AgentsTree,
    *,
    catalog: SkillCatalog,
    project_prohibitions: Sequence[str] = (),
    composed_at: str = "",
    author: DecisionAuthor = PRODUCT_MANAGER,
) -> TeamRevision:
    """Close the coverage gap ``selection`` found, without asking the owner.

    The entry point of COM-080's revision. A selection that found a performer
    in the tree leaves the team alone; one that could not be staffed at all
    leaves it alone too, and says which skills were refused. The two gap
    outcomes are applied: the composed role is stored as it came out of the
    composer, and the extended role is recomposed from its own skills plus the
    missing ones so the catalog gate and the project's prohibitions decide the
    result.

    ``author`` is the manager whose decision this is — the Product Manager,
    since COM-080 gives the revision to nobody else — and ``composed_at`` is
    when the decision was taken, now unless a caller (or a test) pins it.

    Nothing is confirmed and nothing is queued: the write happens here.


    """
    stamp = composed_at or now_ts()
    if selection.outcome in (SelectionOutcome.MATCHED, SelectionOutcome.REUSED):
        return TeamRevision(
            action=TeamRevisionAction.NONE,
            selection=selection,
            justification=(
                f"no coverage gap to revise the team for: {selection.justification}"
            ),
        )

    if selection.outcome is SelectionOutcome.BLOCKED:
        return TeamRevision(
            action=TeamRevisionAction.BLOCKED,
            selection=selection,
            blocked=selection.blocked,
            justification=(
                f"the team cannot be revised to cover the gap: "
                f"{selection.justification}"
            ),
        )

    if selection.composed is not None:
        # The ``composed`` outcome, and the only one that carries a role: the
        # composer built it under COM-080's rules and the step re-checked them,
        # so storing it is all that is left.
        return _apply(
            project_path,
            selection.composed,
            selection=selection,
            action=TeamRevisionAction.ROLE_COMPOSED,
            journalled=ComposedAction.CREATED,
            author=author,
            ts=stamp,
            justification=(
                f"team revised on a coverage gap: {selection.justification}"
            ),
            # Composed for the gap, so it held nothing before it.
            previous_skills=(),
        )

    extended, composition, held = _extend_role(
        project_path,
        selection,
        tree,
        catalog=catalog,
        project_prohibitions=project_prohibitions,
        composed_at=stamp,
    )
    if extended is None:
        return TeamRevision(
            action=TeamRevisionAction.BLOCKED,
            selection=selection,
            blocked=composition.blocked,
            justification=(
                f"role {selection.role!r} was not extended: {composition.justification}"
            ),
        )
    missing = ", ".join(selection.gap.missing) if selection.gap else ""
    return _apply(
        project_path,
        extended,
        selection=selection,
        action=TeamRevisionAction.SKILLS_EXTENDED,
        journalled=ComposedAction.UPDATED,
        author=author,
        ts=stamp,
        justification=(
            f"team revised on a coverage gap: role {extended.name!r} gained "
            f"[{missing or 'none'}] — {selection.justification}"
        ),
        # What the role held before it was extended, so the journal's diff is
        # exactly the skills the gap added rather than the role's whole vector.
        previous_skills=held,
    )


@implements("COM-080")
def _extend_role(
    project_path: str | Path,
    selection: RoleSelection,
    tree: AgentsTree,
    *,
    catalog: SkillCatalog,
    project_prohibitions: Sequence[str],
    composed_at: str,
) -> tuple[RoleSpec | None, RoleComposition, tuple[str, ...]]:
    """The nearest role with the missing skills attached, or why it has none.

    The role's current skills are read from its stored record when it has one
    and from the tree otherwise, and the union goes through
    :func:`~src.delegation.role_composer.compose_role`: the extension is a
    composition like any other, so a refused skill stops it instead of landing
    on the record. An existing record keeps everything but its skills — its
    purpose, the human's SOUL, its provenance and the owner's fields — which is
    why the composed result is merged into it rather than replacing it.

    The skills the role held before the extension come back as the third
    element: the journal's diff is taken against them, so the record says what
    the gap added instead of repeating the role's whole vector.


    """
    name = selection.role
    roles = load_composed_roles(project_path, project_prohibitions=project_prohibitions)
    stored = roles.get(name)
    candidate = tree.get(name)
    held: tuple[str, ...] = ()
    if stored is not None:
        held = stored.skill_names
    elif candidate is not None:
        held = candidate.skills.skills
    missing = selection.gap.missing if selection.gap is not None else ()

    composition = compose_role(
        tuple(dict.fromkeys((*held, *missing))),
        catalog,
        name=name,
        purpose=(
            stored.purpose
            if stored is not None
            else (
                f"role {name} of the Agents tree, extended by the Product Manager "
                f"to cover [{', '.join(missing) or 'none'}]"
            )
        ),
        project_prohibitions=project_prohibitions,
        provenance=(
            stored.provenance
            if stored is not None
            else RoleProvenance(
                composed_by=PRODUCT_MANAGER.role.value, composed_at=composed_at
            )
        ),
        structural_type=(
            stored.structural_type
            if stored is not None
            else RoleStructuralType.EXECUTOR
        ),
        # The role keeps where it hangs, so the rights the composition reports
        # are narrowed by the same parent the launch will read (COM-110).
        parent=(
            roles.get(resolve_role_name(roles, stored.parent))
            if stored is not None and stored.parent
            else None
        ),
    )
    if composition.role is None:
        return None, composition, held

    if stored is None:
        return composition.role, composition, held
    return (
        stored.model_copy(update={"skills": composition.role.skills}).inherit(
            project_prohibitions
        ),
        composition,
        held,
    )


@implements("COM-080", "COM-108")
def _apply(
    project_path: str | Path,
    role: RoleSpec,
    *,
    selection: RoleSelection,
    action: TeamRevisionAction,
    journalled: ComposedAction,
    author: DecisionAuthor,
    ts: str,
    justification: str,
    previous_skills: Sequence[str] | None = None,
) -> TeamRevision:
    """Journal the decision, then store the record it is about.

    In that order, and it matters: the journal line is what the record's
    :class:`~src.delegation.role_spec.RoleJournalRef` points at, so a role that
    does not carry one yet is linked to the line just written before it reaches
    ``agents.composed.yaml``. An interrupted revision therefore leaves a
    justified decision without a record rather than a record nobody justified.

    The line carries the structured half of the rationale as well: the trigger
    is always ``coverage-gap`` here — this module is only ever entered because
    ``select`` found one — the required skills are the ones the step asked for,
    and the diff is taken against ``previous_skills``, the role's skills before
    the decision (empty for a role composed for the gap). COM-108's rule comes
    along as it was applied
    (:attr:`~src.delegation.role_selection.RoleSelection.rationale`): which
    condition made this a new role rather than one more skill on the nearest
    one, and the gap, share, thresholds and proximity it fired on.



    """
    entry = append_entry(
        project_path,
        entry_for_role(
            role,
            action=journalled,
            author=author,
            justification=justification,
            ts=ts,
            trigger=ComposedTrigger.COVERAGE_GAP,
            required_skills=selection.required.skills,
            previous_skills=previous_skills,
            decision=selection.rationale,
        ),
    )
    stored = (
        role
        if role.journal.is_set
        else role.model_copy(update={"journal": RoleJournalRef(seq=entry.seq)})
    )
    # The revision is a manager's, so the record goes in as an agent write: an
    # extended role keeps the SOUL description the file holds for it, and one
    # that arrived with a different identity is refused (ENT-007).
    save_composed_roles(project_path, [stored], author=Author.AGENT)
    return TeamRevision(
        action=action,
        selection=selection,
        role=stored,
        entry=entry,
        justification=justification,
    )


@implements("COM-080", "COM-107", "COM-220", "COM-221")
def select_with_team_revision(
    cycle: DelegationCycle,
    tree: AgentsTree,
    required: SkillVector | RequiredSkillVector | Sequence[str],
    *,
    project_path: str | Path,
    catalog: SkillCatalog,
    subtask_id: str | None = None,
    task: str = "",
    project_prohibitions: Sequence[str] = (),
    composed_at: str = "",
    author: DecisionAuthor = PRODUCT_MANAGER,
    **options: Any,
) -> tuple[DelegationCycle, RoleSelection, TeamRevision]:
    """Run ``select`` and revise the team straight away when it found a gap.

    This is the tie COM-080 asks for: the ``delegate`` skill's ``select`` step
    and the Product Manager's revision in one call, so a requirement no role
    covers leaves the step with a performer *and* leaves the team holding the
    role that performer is. The cycle, the selection and the revision all come
    back, since the caller records the first and reports the last.

    The composed role's provenance names the Product Manager, which is what the
    journal's author says as well.

    Every selection this call makes — reused, matched, extended, composed or
    blocked — is also written to COM-107's own selection record
    (:func:`~src.delegation.selection_record.append_selection_record`) and
    logged, so the coverage and the distance the choice was made on outlive
    this call whether or not the team was actually revised.

    A ``composed``/``reused`` selection also has COM-221's own profile
    resolved against it (:func:`resolve_composed_role_llm`) and written to
    that same record: which model, effort and rung the role was activated on,
    or — when none of the three rungs names an allowed model — COM-220's own
    escalation text, «model not allowed». Composing the role and journalling
    it (COM-080) is never gated on this: a role earns its place in the team by
    coverage, and a missing profile is the owner's to configure, not a reason
    to leave the coverage gap unclosed. It is COM-221's own resolver
    (:func:`resolve_composed_role_llm`) that a caller *activating* the role
    for a run — not this one — must consult before treating it as an
    executor, and it is that call which refuses the role, never this one.





    """
    stamp = composed_at or now_ts()
    revised_cycle, selection = select_step(
        cycle,
        tree,
        required,
        subtask_id=subtask_id,
        task=task,
        catalog=catalog,
        project_prohibitions=project_prohibitions,
        composed_by=author.role.value,
        composed_at=stamp,
        **options,
    )
    revision = revise_team_on_gap(
        project_path,
        selection,
        tree,
        catalog=catalog,
        project_prohibitions=project_prohibitions,
        composed_at=stamp,
        author=author,
    )
    llm, llm_escalation_reason = _resolve_composed_llm(project_path, selection)
    _record_selection(
        project_path, selection, llm=llm, llm_escalation_reason=llm_escalation_reason
    )
    return revised_cycle, selection, revision


@implements("COM-221")
def _resolve_composed_llm(
    project_path: str | Path, selection: RoleSelection
) -> tuple[ResolvedRoleLLM | None, str]:
    """COM-221's profile for the composed role ``selection`` is about.

    Only a composed role is checked: ``matched`` lands on a declared role,
    which COM-059's own routing table governs, so this answers ``(None, "")``
    for it and for every other outcome that names no composed role at all.
    ``composed`` carries the role straight from the composer; ``reused``
    names one already on disk, read back through
    :func:`~src.delegation.role_store.load_composed_roles`.

    ``(None, reason)`` — COM-220's own text, «model not allowed» — is the
    answer when none of :func:`resolve_composed_role_llm`'s three rungs
    names an allowed model; the caller does not activate the role on that
    answer.


    """
    role = selection.composed
    if role is None and selection.outcome is SelectionOutcome.REUSED and selection.role:
        role = load_composed_roles(project_path).get(selection.role)
    if role is None:
        return None, ""

    # COM-221's three rungs never fall back to the project's default
    # provider (that is COM-059's own routing, unrelated) — a composed role
    # with its own `llm.model` or a configured `composed_role_llm.fallback`
    # must resolve on a project with none configured.
    role_llm = load_role_llm_config(project_path, require_default_provider=False)
    composed_config = load_composed_role_llm_config(project_path)
    ModelNotRoutableError = model_registry_service.ModelNotRoutableError
    try:
        resolved = resolve_composed_role_llm(
            role, role_llm, composed_config=composed_config
        )
        return resolved, ""
    except ModelNotRoutableError:
        logger.warning(
            "composed_role_llm_not_allowed",
            role=role.name,
            reason=MODEL_NOT_ALLOWED_REASON,
        )
        return None, MODEL_NOT_ALLOWED_REASON


@implements("COM-107", "COM-220", "COM-221")
def _record_selection(
    project_path: str | Path,
    selection: RoleSelection,
    *,
    llm: ResolvedRoleLLM | None = None,
    llm_escalation_reason: str = "",
) -> None:
    """Persist and log COM-107's record of ``selection``, regardless of outcome.

    A record that could not be written is logged and swallowed rather than
    raised: the cycle already moved (or escalated) by the time this runs, and
    losing the bookkeeping about *why* is the lesser failure next to losing the
    handover itself.

    ``llm``/``llm_escalation_reason`` are COM-221's half of the record —
    the resolved profile or the refusal that stopped the role's activation —
    passed straight through to
    :func:`~src.delegation.selection_record.record_for_selection`.




    """
    from src.delegation.selection_record import (
        SelectionRecordError,
        append_selection_record,
        record_for_selection,
    )

    record = record_for_selection(
        selection, llm=llm, llm_escalation_reason=llm_escalation_reason
    )
    try:
        stored = append_selection_record(project_path, record)
    except SelectionRecordError:
        logger.warning("delegation_selection_record_failed", exc_info=True)
        return
    logger.info(
        "delegation_selection_recorded",
        task_id=stored.task_id,
        role=stored.role,
        outcome=stored.outcome.value,
        method=None if stored.method is None else stored.method.value,
        coverage=stored.coverage,
        distance=stored.distance,
        llm_model=stored.llm_model,
        llm_effort=str(stored.llm_effort),
        llm_source=None if stored.llm_source is None else stored.llm_source.value,
        escalation_reason=stored.escalation_reason,
    )
