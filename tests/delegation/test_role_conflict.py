"""The conflict half of the "new role, not a skill" rule (COM-108)."""

from __future__ import annotations

import pytest

from src.delegation.role_composer import (
    CompositionAction,
    CompositionCondition,
    RoleComposerConfig,
    decide_role_strategy,
)
from src.delegation.role_conflict import (
    DEFAULT_CONFLICT_POLICY,
    ConflictPolicy,
    ConflictReport,
    ConflictType,
    RequiredSkill,
    RoleCore,
    detect_skill_conflicts,
)
from src.delegation.role_spec import (
    AttachedSkill,
    RoleSpec,
    SkillCatalogEntry,
)
from src.delegation.role_vector import RoleVector, SkillVector


def _core(
    name: str = "tester",
    *,
    tools: tuple[str, ...] = (),
    prohibitions: tuple[str, ...] = (),
    stance: str = "",
    skills: tuple[str, ...] = (),
) -> RoleCore:
    return RoleCore(
        name=name,
        skills=skills,
        tools=tools,
        prohibitions=prohibitions,
        stance=stance,
    )


# ── the inputs ─────────────────────────────────────────────────────────


def test_required_skill_takes_the_catalog_entry_and_what_it_cannot_say() -> None:
    entry = SkillCatalogEntry(name="Load Tester", tools=("k6", "k6", " "))

    skill = RequiredSkill.from_catalog(
        entry, prohibits=("manual_qa",), stance="performance-first"
    )

    assert skill.name == "load_tester"
    assert skill.tools == ("k6",)
    assert skill.prohibits == ("manual_qa",)
    assert skill.stance == "performance-first"


def test_required_skill_needs_a_name() -> None:
    with pytest.raises(ValueError):
        RequiredSkill(name="  ")


def test_role_core_is_read_off_a_composed_role() -> None:
    role = RoleSpec(
        name="tester",
        purpose="checks the work",
        skills=(
            AttachedSkill(name="pytest", tools=("run_tests",)),
            AttachedSkill(name="linting", tools=("ruff", "run_tests")),
        ),
        prohibitions=("git_push",),
    )

    core = RoleCore.of_role(role, stance="waterfall")

    assert core.name == "tester"
    assert core.skills == ("pytest", "linting")
    assert core.tools == ("run_tests", "ruff")
    assert core.prohibitions == ("git_push",)
    assert core.stance == "waterfall"


def test_incompatible_pairs_are_unordered_and_deduplicated() -> None:
    policy = ConflictPolicy(
        incompatible_tools=(
            ("docker", "sandbox"),
            ("sandbox", "docker"),
            ("ruff", "ruff"),
            ("", "docker"),
        )
    )

    assert policy.incompatible_tools == (("docker", "sandbox"),)
    assert policy.counterparts("sandbox") == ("docker",)
    assert policy.counterparts("docker") == ("sandbox",)
    assert policy.counterparts("ruff") == ()


# ── the three conflicts ────────────────────────────────────────────────


def test_no_conflict_is_still_a_report() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="pytest", tools=("run_tests",))],
        _core(tools=("ruff",)),
    )

    assert not report.conflicted
    assert report.conflicts == ()
    assert report.role == "tester"
    assert report.justification == "no required skill conflicts with role tester"


def test_incompatible_tools_conflict_names_both_sides() -> None:
    policy = ConflictPolicy(incompatible_tools=(("docker", "sandbox"),))

    report = detect_skill_conflicts(
        [RequiredSkill(name="containers", tools=("docker", "compose"))],
        _core(tools=("sandbox", "ruff")),
        policy=policy,
    )

    assert report.conflicted
    (conflict,) = report.conflicts
    assert conflict.type is ConflictType.INCOMPATIBLE_TOOLS
    assert conflict.skill == "containers"
    assert conflict.role == "tester"
    assert conflict.required == ("docker",)
    assert conflict.held == ("sandbox",)
    assert "docker" in conflict.justification
    assert "sandbox" in conflict.justification


def test_tools_are_compatible_until_a_pair_is_declared() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="containers", tools=("docker",))],
        _core(tools=("sandbox",)),
        policy=DEFAULT_CONFLICT_POLICY,
    )

    assert not report.conflicted


def test_a_required_tool_the_role_is_forbidden_to_use_conflicts() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="releaser", tools=("git_push", "make"))],
        _core(tools=("make",), prohibitions=("git_push",)),
    )

    (conflict,) = report.conflicts
    assert conflict.type is ConflictType.CONTRADICTING_PROHIBITIONS
    assert conflict.required == ("git_push",)
    assert conflict.held == ("git_push",)
    assert "forbidden" in conflict.detail


def test_a_skill_forbidding_a_tool_the_role_holds_conflicts() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="manual_review", prohibits=("autofix",))],
        _core(tools=("autofix", "ruff")),
    )

    (conflict,) = report.conflicts
    assert conflict.type is ConflictType.CONTRADICTING_PROHIBITIONS
    assert conflict.required == ("autofix",)
    assert conflict.held == ("autofix",)
    assert "forbids" in conflict.detail


def test_a_different_methodological_position_conflicts() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="sprint_planner", stance="Scrum")],
        _core(stance="waterfall"),
    )

    (conflict,) = report.conflicts
    assert conflict.type is ConflictType.METHODOLOGY_STANCE
    assert conflict.required == ("Scrum",)
    assert conflict.held == ("waterfall",)


def test_the_same_position_spelled_differently_does_not_conflict() -> None:
    report = detect_skill_conflicts(
        [RequiredSkill(name="sprint_planner", stance="Waterfall")],
        _core(stance="waterfall"),
    )

    assert not report.conflicted


def test_an_unstated_position_is_not_a_difference() -> None:
    stated = detect_skill_conflicts(
        [RequiredSkill(name="sprint_planner", stance="scrum")],
        _core(stance=""),
    )
    unstated = detect_skill_conflicts(
        [RequiredSkill(name="sprint_planner")],
        _core(stance="waterfall"),
    )

    assert not stated.conflicted
    assert not unstated.conflicted


def test_every_conflict_is_reported_not_only_the_first() -> None:
    policy = ConflictPolicy(incompatible_tools=(("docker", "sandbox"),))
    required = [
        RequiredSkill(name="containers", tools=("docker", "git_push")),
        RequiredSkill(name="sprint_planner", stance="scrum"),
    ]

    report = detect_skill_conflicts(
        required,
        _core(tools=("sandbox",), prohibitions=("git_push",), stance="waterfall"),
        policy=policy,
    )

    assert report.types == (
        ConflictType.INCOMPATIBLE_TOOLS,
        ConflictType.CONTRADICTING_PROHIBITIONS,
        ConflictType.METHODOLOGY_STANCE,
    )
    assert report.skills == ("containers", "sprint_planner")
    assert len(report.conflicts) == 3
    assert report.justification.startswith("required skills conflict with role tester:")


# ── the conflict as a condition of the decision ────────────────────────


def test_a_conflict_makes_a_new_role_however_small_the_gap() -> None:
    task = SkillVector(skills=("pytest", "containers"))
    role = RoleVector(name="tester", skills=SkillVector(skills=("pytest", "ruff")))
    report = detect_skill_conflicts(
        [RequiredSkill(name="containers", tools=("docker",))],
        _core(tools=("sandbox",)),
        policy=ConflictPolicy(incompatible_tools=(("docker", "sandbox"),)),
    )

    decision = decide_role_strategy(task, role, conflict=report)

    assert decision.action is CompositionAction.CREATE_NEW_ROLE
    assert decision.condition is CompositionCondition.SKILL_CONFLICT
    assert decision.conflict == report
    assert "docker" in decision.justification
    assert "sandbox" in decision.justification
    assert decision.gap.missing == ("containers",)


def test_an_empty_report_leaves_the_thresholds_to_decide() -> None:
    task = SkillVector(skills=("pytest", "containers"))
    role = RoleVector(name="tester", skills=SkillVector(skills=("pytest", "ruff")))
    report = ConflictReport(role="tester")

    decision = decide_role_strategy(task, role, conflict=report)

    assert decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert decision.condition is CompositionCondition.WITHIN_THRESHOLDS
    assert decision.conflict == report


def test_a_conflict_outranks_a_gap_that_would_have_fired_on_its_own() -> None:
    task = SkillVector(skills=("a", "b", "c", "d", "e"))
    role = RoleVector(name="analyst", skills=SkillVector(skills=("a",)))
    report = detect_skill_conflicts(
        [RequiredSkill(name="sprint_planner", stance="scrum")],
        _core("analyst", stance="waterfall"),
    )

    decision = decide_role_strategy(
        task, role, config=RoleComposerConfig(), conflict=report
    )

    assert decision.condition is CompositionCondition.SKILL_CONFLICT
    assert decision.gap.size == 4


def test_the_rationale_describes_the_conflicts_it_fired_on() -> None:
    task = SkillVector(skills=("pytest", "containers"))
    role = RoleVector(name="tester", skills=SkillVector(skills=("pytest", "ruff")))
    report = detect_skill_conflicts(
        [RequiredSkill(name="containers", tools=("docker",))],
        _core(tools=("sandbox",)),
        policy=ConflictPolicy(incompatible_tools=(("docker", "sandbox"),)),
    )

    rationale = decide_role_strategy(task, role, conflict=report).rationale

    assert rationale.condition is CompositionCondition.SKILL_CONFLICT
    assert rationale.conflicts == tuple(
        conflict.justification for conflict in report.conflicts
    )
    assert "docker" in rationale.conflicts[0]
    assert "sandbox" in rationale.conflicts[0]
    # The gap's own numbers are recorded too, even though the conflict decided.
    assert rationale.gap_size == 1
    assert rationale.proximity > 0.0
