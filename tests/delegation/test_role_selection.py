"""The ``select`` step: the Agents-tree search and the composition it starts.

Covers MOD-015's second step — reuse of a role composed for the same task,
coverage by an existing role of the tree, the owner's switch keeping a role out
of the search, the decision between one more skill and a new role, the
composition itself under the catalog and prohibition rules, and the escalation
left when a required competence is refused. Nothing here writes a role: the
step reads the tree and hands back what it chose.


"""

from __future__ import annotations

import pytest

from src.delegation import (
    AgentsTree,
    DelegationOutcome,
    DelegationStep,
    EscalationReason,
    RoleCandidate,
    SelectionOutcome,
    Subtask,
    decompose,
    find_covering_role,
    nearest_candidate,
    select_role,
    select_step,
)
from src.delegation.performer_match import PerformerMatchConfig
from src.delegation.role_composer import (
    CompositionAction,
    RoleComposerConfig,
    compose_role,
)
from src.delegation.role_spec import (
    Author,
    RoleProvenance,
    RoleSpec,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    set_archived,
    set_owner_enabled,
)
from src.delegation.role_store import (
    COMPOSED_FILE_NAME,
    load_composed_roles,
    save_composed_roles,
)
from src.delegation.role_vector import SkillVector
from src.tracing import implements_module, verifies

implements_module("MOD-015")


def _entry(
    name: str,
    *tools: str,
    verdict: SkillScanVerdict = SkillScanVerdict.SAFE,
    quarantined: bool = False,
    approved: bool = False,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        tools=tools,
        verdict=verdict,
        quarantined=quarantined,
        approved=approved,
    )


CATALOG = SkillCatalog.of(
    _entry("physics", "Solver", "Read"),
    _entry("thermal", "Solver"),
    _entry("plotting", "Plot"),
    _entry("optics", "Solver"),
    _entry("deployer", "Bash", "Deploy"),
    _entry("shell_runner", "Bash", verdict=SkillScanVerdict.DANGEROUS, approved=True),
    _entry("scraper", "Fetch", quarantined=True),
)

TREE = AgentsTree.of(
    RoleCandidate.declared("analyst", ("physics", "thermal", "plotting", "deployer")),
    RoleCandidate.declared("Physics Modeller", ("physics", "thermal")),
)

FIRST = Subtask(
    id="ST-1",
    goal="compute the thermal regime",
    readiness_criteria=("the regime is computed", "the chart is attached"),
)


def _composed(
    name: str,
    *skills: str,
    task: str = "",
    purpose: str = "composed for the task",
) -> RoleSpec:
    """A composed record, built the way the composer builds one."""
    result = compose_role(
        skills,
        CATALOG,
        name=name,
        purpose=purpose,
        provenance=RoleProvenance(composed_by="project-manager", task=task),
    )
    assert result.role is not None
    return result.role


# ── the tree the step searches ─────────────────────────────────────────


def test_tree_holds_declared_and_composed_roles_and_the_record_wins_the_name() -> None:
    composed = _composed("analyst", "physics", task=FIRST.goal)
    tree = AgentsTree.from_roles(
        declared={"analyst": ("physics", "thermal"), "coder": ("deployer",)},
        composed={"analyst": composed},
    )

    assert [item.name for item in tree.candidates] == ["analyst", "coder"]
    analyst = tree.get("Analyst")
    assert analyst is not None
    assert analyst.origin.value == "composed"
    assert analyst.skills.skills == ("physics",)
    assert analyst.composed_for(FIRST.goal)


def test_tree_reads_a_registry_by_its_two_names() -> None:
    class _Role:
        def __init__(self, name: str, skills: tuple[str, ...]) -> None:
            self.name = name
            self.skills = list(skills)

    class _Registry:
        composed_roles = {"modeller": _composed("modeller", "thermal")}

        def list_roles(self) -> list[_Role]:
            return [_Role("analyst", ("physics",))]

    tree = AgentsTree.from_registry(_Registry())

    assert sorted(item.name for item in tree.candidates) == ["analyst", "modeller"]


def test_the_owners_switch_and_the_archive_flag_keep_a_role_out_of_the_search() -> None:
    off = set_owner_enabled(
        _composed("modeller", "physics", "thermal"), False, author=Author.HUMAN
    )
    archived = set_archived(
        _composed("analyst", "physics", "thermal"), True, author=Author.HUMAN
    )
    tree = AgentsTree.from_roles(composed={"modeller": off, "analyst": archived})

    required = SkillVector(skills=("physics", "thermal"))
    assert tree.selectable == ()
    assert find_covering_role(tree, required) is None
    assert nearest_candidate(tree, required) is None
    # Out of the search, still in the tree: the records are what the owner
    # switches back on.
    assert sorted(item.name for item in tree.candidates) == ["analyst", "modeller"]


# ── the owner's switch over the step (WID-042) ─────────────────────────


@verifies("WID-042")
def test_a_role_switched_off_takes_no_delegated_task_even_for_its_own_task() -> None:
    """"""
    composed = _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal)
    off = set_owner_enabled(composed, False, author=Author.HUMAN)
    tree = AgentsTree.from_roles(composed={"thermal_modeller": off})

    cycle, selection = select_step(
        decompose("compute the regime", (FIRST,)),
        tree,
        ("physics", "thermal"),
        catalog=CATALOG,
        composed_by="project-manager",
    )

    # Neither reused for the task it was composed for nor matched on coverage.
    assert selection.outcome is SelectionOutcome.COMPOSED
    assert selection.role != "thermal_modeller"
    assert cycle.current is not None
    assert cycle.current.role != "thermal_modeller"


@verifies("WID-042")
def test_an_archived_role_is_passed_over_by_the_search() -> None:
    """"""
    archived = set_archived(
        _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal),
        True,
        author=Author.HUMAN,
    )
    tree = AgentsTree.from_roles(composed={"thermal_modeller": archived})

    selection = select_role(
        ("physics", "thermal"), tree, catalog=CATALOG, task=FIRST.goal
    )

    assert selection.outcome is SelectionOutcome.COMPOSED
    assert selection.role != "thermal_modeller"


@verifies("COM-082")
def test_an_archived_role_is_out_of_the_search_but_readable_by_its_name() -> None:
    """Archiving hides a role from the selection, not from a reader.

    COM-082's «remains visible ... and can be restored»: the archived
    candidate is gone from what ``select`` picks over, and still answers under
    its own identifier — which is what a restoration looks it up by.


    """
    archived = set_archived(
        _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal),
        True,
        author=Author.HUMAN,
    )
    tree = AgentsTree.from_roles(
        declared={"analyst": ("physics",)},
        composed={"thermal_modeller": archived},
    )

    assert [item.name for item in tree.selectable] == ["analyst"]
    assert [item.name for item in tree.archived] == ["thermal_modeller"]

    candidate = tree.get("Thermal Modeller")
    assert candidate is not None
    assert candidate.archived is True
    assert candidate.selectable is False
    # Nothing was dropped on the way in: the skills and the provenance the
    # restoration brings back are the ones the record still holds.
    assert candidate.skills.skills == ("physics", "thermal")
    assert candidate.composed_for(FIRST.goal)


@verifies("WID-042")
def test_switching_the_role_back_on_returns_it_to_select_with_its_spec_intact() -> None:
    """"""
    composed = _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal)
    off = set_owner_enabled(composed, False, author=Author.HUMAN)
    back = set_owner_enabled(off, True, author=Author.HUMAN)

    # The switch is not a deletion: nothing had to be composed a second time.
    assert back == composed
    assert off.skill_names == composed.skill_names
    assert off.provenance == composed.provenance
    assert off.purpose == composed.purpose

    tree = AgentsTree.from_roles(composed={"thermal_modeller": back})
    selection = select_role(("physics", "thermal"), tree, task=FIRST.goal)

    assert selection.outcome is SelectionOutcome.REUSED
    assert selection.role == "thermal_modeller"


@verifies("WID-042")
def test_unarchiving_returns_the_role_to_select_with_its_spec_intact() -> None:
    """"""
    composed = _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal)
    archived = set_archived(composed, True, author=Author.HUMAN)
    back = set_archived(archived, False, author=Author.HUMAN)

    assert back == composed

    tree = AgentsTree.from_roles(composed={"thermal_modeller": back})
    assert [item.name for item in tree.selectable] == ["thermal_modeller"]

    cycle, selection = select_step(
        decompose("compute the regime", (FIRST,)), tree, ("physics", "thermal")
    )

    assert selection.outcome is SelectionOutcome.REUSED
    assert cycle.current is not None
    assert cycle.current.role == "thermal_modeller"


@verifies("WID-042")
def test_a_role_switched_off_is_not_the_nearest_role_a_skill_is_added_to() -> None:
    """"""
    off = set_owner_enabled(
        _composed("thermal_modeller", "physics", "thermal"), False, author=Author.HUMAN
    )
    tree = AgentsTree.from_roles(composed={"thermal_modeller": off})

    selection = select_role(("physics", "thermal", "plotting"), tree, catalog=CATALOG)

    assert selection.outcome is not SelectionOutcome.EXTEND_ROLE
    assert selection.role != "thermal_modeller"


# ── the search itself ──────────────────────────────────────────────────


def test_an_existing_role_of_the_tree_covers_the_requirement() -> None:
    selection = select_role(("Physics", "thermal"), TREE)

    assert selection.outcome is SelectionOutcome.MATCHED
    # The most specific covering role, not the first generalist in the tree.
    assert selection.role == "physics_modeller"
    assert selection.composed is None
    assert selection.gap is not None
    assert selection.gap.covered
    assert "physics_modeller" in selection.justification
    assert selection.escalation_reason is None
    assert not selection.needs_skill_added


def test_a_role_composed_for_the_same_task_is_reused_before_any_other() -> None:
    composed = _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal)
    tree = AgentsTree(
        candidates=(*TREE.candidates, RoleCandidate.from_composed(composed))
    )

    selection = select_role(("physics", "thermal"), tree, task=FIRST.goal)

    assert selection.outcome is SelectionOutcome.REUSED
    assert selection.role == "thermal_modeller"
    assert selection.composed is None
    assert "reused" in selection.justification


def test_a_small_gap_is_reported_as_a_skill_added_to_the_nearest_role() -> None:
    selection = select_role(("physics", "thermal", "optics"), TREE, catalog=CATALOG)

    assert selection.outcome is SelectionOutcome.EXTEND_ROLE
    # The nearest role by the size of the gap and then by its share: the
    # analyst lacks the same one skill the modeller does, over a wider vector.
    assert selection.role == "analyst"
    assert selection.decision is not None
    assert selection.decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert selection.gap is not None and selection.gap.missing == ("optics",)
    # Reported, never applied: the step composes nothing and edits no record.
    assert selection.composed is None
    assert selection.needs_skill_added


# The two roles lack the same one skill, so the gap alone cannot tell them
# apart: the wide one has the smaller share and the tight one the smaller
# distance, which is what COM-107's rule and COM-108's fallback disagree on.
VECTOR_TREE = AgentsTree.of(
    RoleCandidate.declared(
        "wide_analyst",
        ("physics", "thermal", "plotting", "deployer", "optics_2", "shell", "docs"),
    ),
    RoleCandidate.declared("tight_modeller", ("physics", "thermal", "plotting")),
)
VECTOR_REQUIREMENT = ("physics", "thermal", "plotting", "optics")


def test_the_role_above_the_coverage_threshold_at_the_smallest_distance_is_reused() -> (
    None
):
    selection = select_role(VECTOR_REQUIREMENT, VECTOR_TREE, catalog=CATALOG)

    assert selection.outcome is SelectionOutcome.EXTEND_ROLE
    # Both hold three quarters of the requirement; the nearer point takes it.
    assert selection.role == "tight_modeller"
    assert selection.match is not None
    assert selection.match.coverage == 0.75
    assert selection.match.distance == 0.25
    assert selection.match.missing == ("optics",)
    assert "threshold" in selection.justification


def test_the_coverage_threshold_is_configuration_of_the_step() -> None:
    selection = select_role(
        VECTOR_REQUIREMENT,
        VECTOR_TREE,
        catalog=CATALOG,
        match_config=PerformerMatchConfig(min_coverage=1.0),
    )

    # Nothing reaches the raised threshold, so the step falls back to the
    # smallest gap — and that is the other role.
    assert selection.role == "wide_analyst"
    assert selection.match is not None and selection.match.coverage == 0.75


def test_the_distance_the_caller_measured_over_the_space_is_the_one_recorded() -> None:
    selection = select_role(
        VECTOR_REQUIREMENT,
        VECTOR_TREE,
        catalog=CATALOG,
        distances={"wide_analyst": 0.05, "tight_modeller": 0.9},
    )

    assert selection.role == "wide_analyst"
    assert selection.match is not None and selection.match.distance == 0.05


def test_a_covering_role_is_recorded_with_its_coverage_and_its_distance() -> None:
    selection = select_role(("physics", "thermal"), TREE)

    assert selection.outcome is SelectionOutcome.MATCHED
    assert selection.match is not None
    assert selection.match.role == "physics_modeller"
    assert selection.match.coverage == 1.0
    assert selection.match.distance == 0.0


def test_a_gap_too_large_composes_a_new_role_under_the_rules() -> None:
    narrow = AgentsTree.of(RoleCandidate.declared("plotter", ("plotting",)))

    selection = select_role(
        ("physics", "thermal", "deployer"),
        narrow,
        catalog=CATALOG,
        task=FIRST.goal,
        project_prohibitions=("Bash",),
        composed_by="project-manager",
        composed_at="2026-09-24T12:00:00",
        config=RoleComposerConfig(max_missing_skills=1, max_missing_share=0.5),
    )

    assert selection.outcome is SelectionOutcome.COMPOSED
    role = selection.composed
    assert role is not None
    assert selection.role == role.name == "composed_physics_thermal_deployer"
    assert role.skill_names == ("physics", "thermal", "deployer")
    # The SOUL field stays the human's, the project's prohibition came down,
    # and the rights are the skills' tools less what the project forbids.
    assert role.identity == ""
    assert role.prohibitions == ("Bash",)
    assert role.permissions == ("Solver", "Read", "Deploy")
    assert role.withheld_tools == ("Bash",)
    assert role.provenance.composed_by == "project-manager"
    assert role.composed_for(FIRST.goal)
    assert role.purpose


def test_an_empty_tree_composes_without_a_composition_decision() -> None:
    selection = select_role(
        ("physics",), AgentsTree(), catalog=CATALOG, task=FIRST.goal
    )

    assert selection.outcome is SelectionOutcome.COMPOSED
    assert selection.decision is None
    assert selection.role == "composed_physics"


def test_a_composed_name_never_collides_with_a_role_already_in_the_tree() -> None:
    taken = AgentsTree.of(RoleCandidate.declared("composed_physics", ("plotting",)))

    selection = select_role(("physics",), taken, catalog=CATALOG)

    assert selection.role == "composed_physics_2"


@pytest.mark.parametrize(
    ("skill", "reason"),
    [
        ("shell_runner", EscalationReason.PROHIBITION),  # dangerous, approved
        ("scraper", EscalationReason.PROHIBITION),  # quarantined
        ("astro_navigation", EscalationReason.PERMISSION_CONFLICT),  # not in catalog
    ],
)
def test_a_refused_competence_leaves_no_performer_and_an_escalation_reason(
    skill: str, reason: EscalationReason
) -> None:
    selection = select_role(("physics", skill), AgentsTree(), catalog=CATALOG)

    assert selection.outcome is SelectionOutcome.BLOCKED
    assert not selection.has_performer
    assert selection.composed is None
    assert selection.blocked
    assert selection.escalation_reason is reason
    assert skill in selection.justification


def test_select_needs_the_requirement_and_a_catalog_to_compose_from() -> None:
    with pytest.raises(ValueError, match="empty required vector"):
        select_role((), TREE)
    with pytest.raises(ValueError, match="skills catalog"):
        select_role(("physics", "thermal", "deployer", "plotting"), AgentsTree())


# ── the step on the cycle ──────────────────────────────────────────────


def test_the_step_selects_the_role_and_records_why_on_the_transition() -> None:
    cycle, selection = select_step(
        decompose("compute the regime", (FIRST,)), TREE, ("physics", "thermal")
    )

    assert cycle.step is DelegationStep.SELECT
    assert cycle.current is not None
    assert cycle.current.role == "physics_modeller"
    assert cycle.current.subtask == FIRST
    assert selection.outcome is SelectionOutcome.MATCHED
    reason = cycle.transitions[-1].reason
    assert "physics_modeller" in reason
    assert str(SelectionOutcome.MATCHED) in reason
    assert selection.justification in reason


def test_the_step_defaults_the_task_to_the_subtasks_goal() -> None:
    cycle, selection = select_step(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics",),
        catalog=CATALOG,
        composed_by="project-manager",
    )

    assert selection.composed is not None
    assert selection.composed.composed_for(FIRST.goal)
    assert cycle.current is not None and cycle.current.role == selection.role


def test_a_prohibited_requirement_escalates_to_the_owner_with_its_reason() -> None:
    cycle, selection = select_step(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("shell_runner",),
        catalog=CATALOG,
    )

    assert cycle.step is DelegationStep.ESCALATE
    assert cycle.outcome is DelegationOutcome.ESCALATED
    assert cycle.escalation is not None
    assert cycle.escalation.reason is EscalationReason.PROHIBITION
    assert "ST-1" in cycle.escalation.justification
    assert "shell_runner" in cycle.escalation.justification
    assert selection.outcome is SelectionOutcome.BLOCKED


def test_the_step_refuses_a_subtask_that_is_not_pending() -> None:
    cycle = decompose("compute the regime", (FIRST,))
    with pytest.raises(ValueError, match="pending"):
        select_step(cycle, TREE, ("physics",), subtask_id="ST-9")


# ── the record the step hands on is the record the store keeps ─────────


def test_a_composed_role_round_trips_through_agents_composed_yaml(tmp_path) -> None:
    _, selection = select_step(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics", "thermal"),
        catalog=CATALOG,
        project_prohibitions=("Bash",),
        composed_by="project-manager",
    )
    assert selection.composed is not None

    # The step itself writes nothing — the store does.
    assert not (tmp_path / COMPOSED_FILE_NAME).exists()

    save_composed_roles(tmp_path, [selection.composed])
    stored = load_composed_roles(tmp_path, project_prohibitions=("Bash",))

    assert stored[selection.role] == selection.composed
