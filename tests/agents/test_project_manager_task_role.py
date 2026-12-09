"""COM-081: the Project Manager's specialised role for one task.

«Given a task that requires a competence no active role has,
Project Manager automatically assembles a specialised role for the subject-matter
specifics of the task … and delegates the task to it», «A repeated occurrence of a similar
task reuses the role already created, rather than creating a duplicate» and «If the
required skill is missing from the catalog or is blocked as dangerous, the role is not
created, and the task is escalated to the owner with the reason».

Four things are held here: the composition writes the record *and* its
justification; an active role holding the competence is used instead of a new
one; the same competence — however the task is worded the second time —
reuses the role composed the first time; and a refused competence composes no
role and goes to the owner with its reason.

Each of those three outcomes leaves a ``team/composed`` line carrying its
reason and the task it was taken over (COM-081) — including the reuse, which
writes no second record, and the escalation, which writes no record at all.

A fifth thing follows the composition rather than precedes it: the role it
stored is deduplicated (COM-109), so a point composed closer than the merge
threshold to an existing role collapses into it and the task goes to the union.



"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.agents.project_manager.task_role import (
    TASK_ROLE_DELEGATION,
    TASK_ROLE_MEMORY,
    TaskRoleOutcome,
    competence_signature,
    compose_role_for_task,
    delegate_to_task_role,
    derive_purpose,
)
from src.delegation import Subtask, decompose
from src.delegation.composed_journal import (
    ComposedAction,
    ComposedTrigger,
    ManagerRole,
    composed_journal_path,
    entries_for_role,
    entries_for_task,
    read_journal,
)
from src.delegation.role_spec import (
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    task_key,
)
from src.delegation.role_store import (
    COMPOSED_ROLES_KEY,
    composed_roles_path,
    load_composed_roles,
    resolve_role_name,
    selectable_roles,
)
from src.delegation.skill_catalog_service import (
    SkillCatalogService,
    SkillSecurityPolicy,
)
from src.delegation.types import EscalationReason
from src.tracing import implements_module, verifies

implements_module("COM-081", "COM-109")


PHYSICS_TASK = "model the thermal physics of the reactor vessel"
SAME_COMPETENCE_TASK = "recompute the physics of the vessel under a thermal load"
DESIGN_TASK = "draw design of the cabinet home page"


def _service(policy: SkillSecurityPolicy | None = None) -> SkillCatalogService:
    """A catalog holding two domain skills, with the project's marks over it."""
    return SkillCatalogService(
        source=SkillCatalog(
            entries=(
                SkillCatalogEntry(
                    name="physics",
                    description="physics modelling of thermal processes",
                    tools=("compute",),
                    verdict=SkillScanVerdict.SAFE,
                ),
                SkillCatalogEntry(
                    name="design",
                    description="visual design and page layout",
                    tools=("draw",),
                    verdict=SkillScanVerdict.SAFE,
                ),
            )
        ),
        policy=policy or SkillSecurityPolicy(),
    )


def _wide_service() -> SkillCatalogService:
    """A catalog holding four safe domain skills, for the deduplication case."""
    return SkillCatalogService(
        source=SkillCatalog(
            entries=tuple(
                SkillCatalogEntry(
                    name=name,
                    # Described by nothing the tasks below are worded with, so
                    # the skills they hold are the required ones and only them.
                    description=f"capability {index}",
                    tools=("compute",),
                    verdict=SkillScanVerdict.SAFE,
                )
                for index, name in enumerate(("physics", "design", "thermal", "vessel"))
            )
        ),
        policy=SkillSecurityPolicy(),
    )


def test_a_composed_role_within_the_merge_threshold_becomes_one_point(
    tmp_path: Path,
) -> None:
    """COM-109: the composed point is merged into the role it duplicates.

    The second task needs one competence more than the first, so nothing
    covers it and a role is composed — and that role lands closer to the first
    than the merge threshold. The two become one point: the surviving record
    holds the union of their skills, the collapsed record stays as a tombstone
    and every reference to it resolves to the survivor.
    """
    service = _wide_service()
    first = compose_role_for_task(
        tmp_path,
        "carry out the first duty of the reactor programme",
        required=("physics", "design", "thermal"),
        service=service,
        composed_at="2026-09-26T10:00:00Z",
    )
    second = compose_role_for_task(
        tmp_path,
        "carry out the second duty of the reactor programme",
        required=("physics", "design", "thermal", "vessel"),
        service=service,
        composed_at="2026-09-26T11:00:00Z",
    )

    assert second.outcome is TaskRoleOutcome.COMPOSED
    assert second.merge is not None
    assert second.merge.performed
    # The oldest record survives, and the task goes to it rather than to the
    # duplicate that was written a moment earlier.
    assert second.role_name == first.role_name
    assert second.role is not None
    assert set(second.role.skill_names) == {"physics", "design", "thermal", "vessel"}

    stored = load_composed_roles(tmp_path)
    assert set(selectable_roles(stored)) == {first.role_name}
    merged_away = second.merge.merged[0]
    assert stored[merged_away].merged_into == first.role_name
    assert resolve_role_name(stored, merged_away) == first.role_name

    assert [entry.action for entry in read_journal(tmp_path)] == [
        ComposedAction.CREATED,
        ComposedAction.CREATED,
        ComposedAction.MERGED,
        ComposedAction.UPDATED,
    ]


def test_composes_the_role_for_the_task_and_justifies_it(tmp_path: Path) -> None:
    """The competence nobody holds is composed, stored and journalled."""
    composition = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())

    assert composition.outcome is TaskRoleOutcome.COMPOSED
    role = composition.role
    assert role is not None
    assert role.skill_names == ("physics",)
    assert role.purpose == derive_purpose(PHYSICS_TASK)
    assert role.provenance.task == task_key(PHYSICS_TASK)
    assert role.provenance.composed_by == ManagerRole.PROJECT_MANAGER.value
    # llm/memory/delegation are set by the composer, not left to chance.
    assert role.delegation == TASK_ROLE_DELEGATION
    assert role.memory == TASK_ROLE_MEMORY
    assert role.llm.model == ""

    stored = load_composed_roles(tmp_path)
    assert stored[role.name].skill_names == ("physics",)

    entries = read_journal(tmp_path)
    assert [entry.action for entry in entries] == [ComposedAction.CREATED]
    assert entries[0].author.role is ManagerRole.PROJECT_MANAGER
    assert entries[0].role_name == role.name
    # The record points at the line that justifies it.
    assert role.journal.seq == entries[0].seq


@verifies("COM-081", "ENT-007")
def test_the_stored_record_holds_all_seven_fields_of_a_role_spec(
    tmp_path: Path,
) -> None:
    """A task of a domain nobody covers is written as a whole RoleSpec.

    COM-081's own acceptance: a task requiring a competence no active role
    holds — here the design domain — leaves a *new* record in
    ``agents.composed.yaml`` carrying every one of ENT-007's seven fields, and
    each of them says what the requirement has the Project Manager decide:
    ``purpose`` derived from the task's own wording, ``skills`` taken from the
    catalog and only from it, and ``llm``/``memory``/``delegation`` set rather
    than left out. ``identity`` is there and empty — the SOUL belongs to the
    human, and an agent that composed this role wrote none.



    """
    composition = compose_role_for_task(
        tmp_path, DESIGN_TASK, required=("design",), service=_service()
    )

    assert composition.outcome is TaskRoleOutcome.COMPOSED
    document = yaml.safe_load(composed_roles_path(tmp_path).read_text(encoding="utf-8"))
    record = document[COMPOSED_ROLES_KEY][composition.role_name]

    assert set(record) >= {
        "name",
        "purpose",
        "identity",
        "skills",
        "llm",
        "memory",
        "delegation",
    }
    assert record["name"] == composition.role_name
    # The purpose is the task's own statement, which is what a reader of the
    # file recognises the role by.
    assert record["purpose"] == derive_purpose(DESIGN_TASK)
    assert DESIGN_TASK in record["purpose"]
    assert record["identity"] == ""
    assert record["skills"] == [{"name": "design", "tools": ["draw"]}]
    assert record["llm"] == {"model": "", "effort": "", "params": {}}
    assert record["memory"] == {
        "personal": TASK_ROLE_MEMORY.personal,
        "customer": TASK_ROLE_MEMORY.customer,
        "episodic": TASK_ROLE_MEMORY.episodic,
    }
    # A role composed for one task executes it and passes none of it on.
    assert record["delegation"] == {
        "may_delegate_to": [],
        "max_depth": 0,
        "max_children": 0,
    }


def test_the_record_says_which_gap_it_closes_and_what_it_composed(
    tmp_path: Path,
) -> None:
    """The line carries the rationale as structure, not only as prose."""
    composition = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())

    (entry,) = read_journal(tmp_path)
    assert entry.justification
    assert "physics" in entry.justification
    # And the task it was taken over, as worded and canonically (COM-081).
    assert entry.task == PHYSICS_TASK
    assert entry.task_id == task_key(PHYSICS_TASK)
    # No active role held the competence: the task's own coverage gap.
    assert entry.trigger is ComposedTrigger.COVERAGE_GAP
    assert entry.required_skills == ("physics",)
    assert entry.skills == ("physics",)
    # Composed from nothing, so the diff is the whole role.
    assert entry.diff.added == ("physics",)
    assert entry.diff.removed == ()
    assert entry.ts.endswith("Z")
    assert composition.entry == entry


def test_the_same_task_again_reuses_the_role(tmp_path: Path) -> None:
    """«A repeated occurrence of a similar task … does not create a duplicate»."""
    first = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())
    second = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())

    assert second.outcome is TaskRoleOutcome.REUSED
    assert second.role_name == first.role_name
    assert len(load_composed_roles(tmp_path)) == 1
    # No second record — and the reuse itself is still a decision on record.
    assert [entry.action for entry in read_journal(tmp_path)] == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
    ]


def test_the_reuse_is_journalled_with_its_reason_and_its_task(tmp_path: Path) -> None:
    """The line says which role took the task again, and why (COM-081)."""
    first = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())
    second = compose_role_for_task(tmp_path, SAME_COMPETENCE_TASK, service=_service())

    entry = second.entry
    assert entry is not None
    assert entry.action is ComposedAction.REUSED
    assert entry.role_name == first.role_name
    assert entry.author.role is ManagerRole.PROJECT_MANAGER
    assert entry.task == SAME_COMPETENCE_TASK
    assert entry.task_id == task_key(SAME_COMPETENCE_TASK)
    assert "reused" in entry.justification
    # The role was not touched, so the line claims no change to its skills.
    assert entry.diff.is_empty
    assert entry.required_skills == ("physics",)

    # Both decisions about this role are readable together.
    history = entries_for_role(read_journal(tmp_path), first.role_name)
    assert [item.action for item in history] == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
    ]
    # And each task's own history is readable on its own.
    (reuse,) = entries_for_task(read_journal(tmp_path), SAME_COMPETENCE_TASK)
    assert reuse == entry


def test_another_wording_of_the_same_competence_reuses_it_too(tmp_path: Path) -> None:
    """The reuse key is the competence signature, not the task's wording."""
    first = compose_role_for_task(tmp_path, PHYSICS_TASK, service=_service())
    second = compose_role_for_task(tmp_path, SAME_COMPETENCE_TASK, service=_service())

    assert first.signature == second.signature == competence_signature(("physics",))
    assert second.outcome is TaskRoleOutcome.REUSED
    assert second.role_name == first.role_name
    assert len(load_composed_roles(tmp_path)) == 1


@verifies("COM-081")
def test_a_composed_role_covering_more_than_the_task_needs_is_reused(
    tmp_path: Path,
) -> None:
    """A narrower task goes back to the role composed for the wider one.

    The competence signatures differ — the role was composed for two domains
    and this task needs one of them — so the reuse key does not match, and
    the role still covers the task: «reuses the role already created, rather than
    creating a duplicate» holds through the coverage search as well, and the reuse
    is journalled like any other (COM-081, COM-082).


    """
    service = _wide_service()
    first = compose_role_for_task(
        tmp_path,
        "carry out the whole duty of the reactor programme",
        required=("physics", "design"),
        service=service,
    )
    second = compose_role_for_task(
        tmp_path,
        "recheck one duty of the reactor programme",
        required=("physics",),
        service=service,
    )

    assert first.outcome is TaskRoleOutcome.COMPOSED
    assert second.outcome is TaskRoleOutcome.REUSED
    assert second.role_name == first.role_name
    assert second.signature == competence_signature(("physics",))
    # No duplicate record, and the reuse is a decision on record.
    assert len(load_composed_roles(tmp_path)) == 1
    assert [entry.action for entry in read_journal(tmp_path)] == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
    ]
    assert second.entry is not None
    assert second.entry.role_name == first.role_name
    assert second.entry.diff.is_empty


def test_an_active_role_holding_the_competence_is_used_as_it_is(
    tmp_path: Path,
) -> None:
    """No role is composed for work an active role of the tree already does."""
    composition = compose_role_for_task(
        tmp_path,
        PHYSICS_TASK,
        service=_service(),
        declared={"physicist": ("physics",)},
    )

    assert composition.outcome is TaskRoleOutcome.COVERED
    assert composition.role_name == "physicist"
    assert not composed_roles_path(tmp_path).exists()
    assert not composed_journal_path(tmp_path).exists()


def test_a_dangerous_skill_escalates_and_composes_nothing(tmp_path: Path) -> None:
    """«Blocked as dangerous» — the role is not created, the task is escalated."""
    service = _service(SkillSecurityPolicy(dangerous=("physics",)))

    composition = compose_role_for_task(
        tmp_path, PHYSICS_TASK, required=("physics",), service=service
    )

    assert composition.outcome is TaskRoleOutcome.ESCALATED
    assert composition.role is None
    assert composition.blocked_skills_named("physics")
    escalation = composition.escalation
    assert escalation is not None
    assert escalation.reason is EscalationReason.PROHIBITION
    assert "physics" in escalation.justification
    assert not composed_roles_path(tmp_path).exists()


def test_the_escalation_is_journalled_with_its_reason_and_its_task(
    tmp_path: Path,
) -> None:
    """No role is composed and the refusal is still on record (COM-081)."""
    service = _service(SkillSecurityPolicy(dangerous=("physics",)))

    composition = compose_role_for_task(
        tmp_path, PHYSICS_TASK, required=("physics",), service=service
    )

    entry = composition.entry
    assert entry is not None
    assert entry.action is ComposedAction.ESCALATED
    assert entry.author.role is ManagerRole.PROJECT_MANAGER
    assert entry.task == PHYSICS_TASK
    assert entry.task_id == task_key(PHYSICS_TASK)
    assert "physics" in entry.justification
    # Nothing was composed, so the record names no role and holds no skills.
    assert entry.role_name == ""
    assert entry.skills == ()
    # The competence the owner is being escalated about is named.
    assert "physics" in entry.required_skills

    (stored,) = read_journal(tmp_path)
    assert stored == entry
    # An escalation belongs to no role, so no role's history picks it up.
    assert entries_for_role(read_journal(tmp_path), "composed_physics") == ()
    assert entries_for_task(read_journal(tmp_path), PHYSICS_TASK) == (entry,)


def test_a_skill_absent_from_the_catalog_escalates(tmp_path: Path) -> None:
    """«Skill missing from the catalog» — the owner is told which one."""
    composition = compose_role_for_task(
        tmp_path, PHYSICS_TASK, required=("astrology",), service=_service()
    )

    assert composition.outcome is TaskRoleOutcome.ESCALATED
    escalation = composition.escalation
    assert escalation is not None
    assert escalation.reason is EscalationReason.PERMISSION_CONFLICT
    assert "astrology" in escalation.justification
    assert not composed_roles_path(tmp_path).exists()


def test_the_task_is_delegated_to_the_role_composed_for_it(tmp_path: Path) -> None:
    """The role is composed and the subtask goes to it in the same call."""
    cycle = decompose(
        PHYSICS_TASK,
        (
            Subtask(
                id="S1",
                goal=PHYSICS_TASK,
                readiness_criteria=("the thermal model converges",),
            ),
        ),
    )

    moved, composition = delegate_to_task_role(
        cycle, tmp_path, service=_service(), materials=("MOD-015",)
    )

    assert composition.outcome is TaskRoleOutcome.COMPOSED
    assert moved.current is not None
    assert moved.current.role == composition.role_name
    assert moved.current.materials == ("MOD-015",)


def test_a_refused_competence_takes_the_cycle_to_the_owner(tmp_path: Path) -> None:
    """Nothing is composed and the cycle escalates with the reason."""
    cycle = decompose(
        PHYSICS_TASK,
        (
            Subtask(
                id="S1",
                goal=PHYSICS_TASK,
                readiness_criteria=("the thermal model converges",),
            ),
        ),
    )

    moved, composition = delegate_to_task_role(
        cycle,
        tmp_path,
        required=("physics",),
        service=_service(SkillSecurityPolicy(dangerous=("physics",))),
    )

    assert composition.outcome is TaskRoleOutcome.ESCALATED
    assert moved.escalation is not None
    assert moved.escalation.reason is EscalationReason.PROHIBITION
    assert not composed_roles_path(tmp_path).exists()


def test_a_task_without_a_statement_is_refused(tmp_path: Path) -> None:
    """The purpose and the reuse key are derived from the statement."""
    with pytest.raises(ValueError, match="composed for a task"):
        compose_role_for_task(tmp_path, "   ", service=_service())
