"""The role-space metric and its thresholds (COM-109)."""

from __future__ import annotations

from itertools import combinations
from pathlib import Path

import pytest
import yaml

from src.delegation.role_space import (
    DEFAULT_ROLE_SPACE_CONFIG,
    IndependenceCode,
    RoleSpaceConfig,
    RoleSpaceConfigError,
    check_validator_independence,
    distance,
    load_role_space_config,
    model_distance,
    role_point,
    role_space_config,
    should_merge,
    skill_distance,
    soul_distance,
)
from src.delegation.role_spec import (
    AttachedSkill,
    RoleLLM,
    RoleSpec,
    RoleStructuralType,
)
from src.delegation.role_vector import RoleVector, SkillVector, compute_missing_skills


def _role(
    name: str,
    *skills: str,
    soul: tuple[float, ...] = (),
    model: str = "",
) -> RoleVector:
    return RoleVector(
        name=name,
        skills=SkillVector(skills=skills),
        soul_core=soul,
        model=model,
    )


#: A spread of points chosen to exercise every axis: empty and filled skill
#: vectors, present and absent SOUL cores, comparable and incomparable ones,
#: two models and none.
_POINTS = (
    _role("empty"),
    _role("tester", "pytest", "playwright", soul=(1.0, 0.0), model="opus"),
    _role("coder", "python", "pytest", soul=(0.0, 1.0), model="sonnet"),
    _role("twin_of_coder", "pytest", "python", soul=(0.0, 2.0), model="sonnet"),
    _role("analyst", "requirements_analysis", soul=(-1.0, 0.0), model="opus"),
    _role("no_soul", "python", model="sonnet"),
    _role("short_soul", "python", soul=(0.5,), model="sonnet"),
)


# ── the properties of the metric ───────────────────────────────────────


def test_distance_is_never_negative() -> None:
    for left, right in combinations(_POINTS, 2):
        apart = distance(left, right)

        assert apart.total >= 0.0
        assert apart.soul >= 0.0
        assert apart.model >= 0.0
        assert apart.skills >= 0.0


def test_distance_is_symmetric() -> None:
    for left, right in combinations(_POINTS, 2):
        there = distance(left, right)
        back = distance(right, left)

        assert there.total == back.total
        assert (there.soul, there.model, there.skills) == (
            back.soul,
            back.model,
            back.skills,
        )


def test_distance_to_itself_is_zero() -> None:
    for point in _POINTS:
        apart = distance(point, point)

        assert apart.total == 0.0
        assert apart.same_point
        assert apart.differing_axes == ()


def test_identical_roles_under_different_names_are_one_point() -> None:
    left = _role("first", "pytest", "python", soul=(0.3, -0.7), model="opus")
    right = _role("second", "python", "pytest", soul=(0.3, -0.7), model="opus")

    assert distance(left, right).total == 0.0


def test_distance_never_leaves_the_unit_interval() -> None:
    for left, right in combinations(_POINTS, 2):
        assert distance(left, right).total <= 1.0


def test_roles_apart_on_every_axis_are_at_the_far_end() -> None:
    left = _role("a", "python", soul=(1.0, 0.0), model="opus")
    right = _role("b", "playwright", soul=(-1.0, 0.0), model="sonnet")

    apart = distance(left, right)

    assert apart.total == 1.0
    assert apart.differing_axes == ("soul", "model", "skills")


def test_weights_redistribute_the_axes() -> None:
    left = _role("a", "python", soul=(1.0, 0.0), model="opus")
    right = _role("b", "python", soul=(1.0, 0.0), model="sonnet")
    skills_only = RoleSpaceConfig(soul_weight=1.0, model_weight=0.0, skill_weight=1.0)

    assert distance(left, right).total == pytest.approx(1 / 3)
    assert distance(left, right, config=skills_only).total == 0.0


# ── the axes themselves ────────────────────────────────────────────────


def test_soul_cores_pointing_the_same_way_are_one_core() -> None:
    assert (
        soul_distance(_role("a", soul=(1.0, 2.0)), _role("b", soul=(2.0, 4.0))) == 0.0
    )


def test_opposite_soul_cores_are_a_whole_axis_apart() -> None:
    assert (
        soul_distance(_role("a", soul=(1.0, 0.0)), _role("b", soul=(-1.0, 0.0))) == 1.0
    )


def test_an_absent_soul_core_never_passes_for_a_shared_one() -> None:
    filled = _role("a", soul=(1.0, 0.0))

    assert soul_distance(filled, _role("b")) == 1.0
    assert soul_distance(_role("b"), _role("c")) == 0.0
    # Cores of different lengths come from different embedders.
    assert soul_distance(filled, _role("d", soul=(1.0, 0.0, 0.0))) == 1.0


def test_the_model_axis_is_discrete_and_canonical() -> None:
    assert (
        model_distance(
            _role("a", model="Claude-Opus-5"), _role("b", model="claude_opus_5")
        )
        == 0.0
    )
    assert model_distance(_role("a", model="opus"), _role("b", model="sonnet")) == 1.0
    assert model_distance(_role("a", model="opus"), _role("b")) == 1.0


def test_skill_distance_is_the_jaccard_distance() -> None:
    left = _role("a", "python", "pytest")
    right = _role("b", "pytest", "playwright")

    assert skill_distance(left, right) == pytest.approx(1 - 1 / 3)
    assert skill_distance(left, left) == 0.0
    assert skill_distance(_role("a"), _role("b")) == 0.0
    assert skill_distance(left, _role("c", "docker")) == 1.0


def test_role_point_reads_the_axes_off_a_stored_role() -> None:
    role = RoleSpec(
        name="tester",
        purpose="runs the suite",
        skills=(AttachedSkill(name="pytest"),),
        llm=RoleLLM(model="claude-opus-5"),
    )

    point = role_point(role, soul_core=(0.1, 0.2))

    assert point.name == "tester"
    assert point.skills.skills == ("pytest",)
    assert point.model == "claude-opus-5"
    assert point.soul_core == (0.1, 0.2)


# ── the merge threshold ────────────────────────────────────────────────


def test_duplicates_merge_and_distinct_roles_do_not() -> None:
    left = _role("first", "pytest", soul=(1.0, 0.0), model="opus")
    duplicate = _role("second", "pytest", soul=(1.0, 0.0), model="opus")
    other = _role("third", "docker", soul=(-1.0, 0.0), model="sonnet")

    assert should_merge(left, duplicate)
    assert not should_merge(left, other)


def test_the_merge_bound_is_strict() -> None:
    left = _role("a", "python", model="opus")
    right = _role("b", "python", model="sonnet")
    config = RoleSpaceConfig(
        merge_threshold=0.5,
        independence_threshold=0.5,
        soul_weight=0.0,
    )

    # Exactly at the threshold: the model axis apart, the skills identical.
    assert distance(left, right, config=config).total == 0.5
    assert not should_merge(left, right, config=config)


def test_a_raised_merge_threshold_merges_the_near_pair() -> None:
    left = _role("a", "python", "pytest", soul=(1.0, 0.0), model="opus")
    right = _role(
        "b", "python", "pytest", "ruff", "mypy", soul=(1.0, 0.0), model="opus"
    )
    generous = RoleSpaceConfig(merge_threshold=0.2, independence_threshold=0.5)

    # Half the union of skills shared, the other two axes identical.
    assert distance(left, right).total == pytest.approx(1 / 6)
    assert not should_merge(left, right)
    assert should_merge(left, right, config=generous)


# ── the independence threshold ─────────────────────────────────────────


def test_a_far_validator_on_another_model_is_independent() -> None:
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("tester", "playwright", soul=(-1.0, 0.0), model="sonnet")

    verdict = check_validator_independence(performer, validator)

    assert verdict.independent
    assert verdict.distance.total == 1.0
    assert "tester" in verdict.reason and "coder" in verdict.reason


def test_a_near_validator_is_blocked_with_the_numbers_in_the_reason() -> None:
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("coder_twin", "python", "ruff", soul=(1.0, 0.0), model="opus")

    verdict = check_validator_independence(performer, validator)

    assert not verdict.independent
    assert "0.50" in verdict.reason
    assert f"{verdict.distance.total:.2f}" in verdict.reason


def test_skills_alone_never_make_a_validator_independent() -> None:
    performer = _role("coder", "python", "pytest", soul=(1.0, 0.0), model="opus")
    validator = _role("other", "docker", "terraform", soul=(1.0, 0.0), model="opus")
    skills_only = RoleSpaceConfig(soul_weight=0.0, model_weight=0.0, skill_weight=1.0)

    verdict = check_validator_independence(performer, validator, config=skills_only)

    assert verdict.distance.total == 1.0
    assert not verdict.independent
    assert "skills alone" in verdict.reason


def test_another_soul_core_alone_satisfies_the_axis_rule() -> None:
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("reviewer", "python", soul=(-1.0, 0.0), model="opus")
    soul_only = RoleSpaceConfig(soul_weight=1.0, model_weight=0.0, skill_weight=0.0)

    verdict = check_validator_independence(performer, validator, config=soul_only)

    assert verdict.independent
    assert verdict.distance.differing_axes == ("soul",)


def test_another_model_alone_satisfies_the_axis_rule() -> None:
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("reviewer", "python", soul=(1.0, 0.0), model="sonnet")
    model_only = RoleSpaceConfig(soul_weight=0.0, model_weight=1.0, skill_weight=0.0)

    verdict = check_validator_independence(performer, validator, config=model_only)

    assert verdict.independent
    assert verdict.violation is None
    assert verdict.distance.differing_axes == ("model",)


def test_the_independence_bound_is_strict() -> None:
    """Reaching the threshold is enough; falling under it by a hair is not."""
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("reviewer", "python", soul=(1.0, 0.0), model="sonnet")
    # The model axis apart and nothing else: a third of the space under the
    # default weights.
    measured = distance(performer, validator).total
    assert measured == pytest.approx(1 / 3)

    at_the_bound = check_validator_independence(
        performer, validator, config=RoleSpaceConfig(independence_threshold=measured)
    )
    under_it = check_validator_independence(
        performer,
        validator,
        config=RoleSpaceConfig(independence_threshold=measured + 1e-6),
    )

    assert at_the_bound.independent
    assert not under_it.independent
    violation = under_it.violation
    assert violation is not None
    assert violation.code is IndependenceCode.VALIDATOR_TOO_CLOSE
    assert violation.measured == measured
    assert violation.threshold == measured + 1e-6


def test_a_shared_soul_and_model_is_refused_at_the_threshold() -> None:
    """The axis rule bites even where the weighted distance is sufficient."""
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("other", "docker", soul=(1.0, 0.0), model="opus")
    # Skills carry half the space here, so two roles sharing both deciding
    # axes still reach the independence threshold on skills alone.
    skill_heavy = RoleSpaceConfig(skill_weight=2.0)

    verdict = check_validator_independence(performer, validator, config=skill_heavy)

    assert verdict.distance.total == 0.5 >= skill_heavy.independence_threshold
    assert not verdict.independent
    violation = verdict.violation
    assert violation is not None
    assert violation.code is IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL
    assert violation.axes == ("soul", "model")
    assert violation.measured == 0.5
    assert violation.threshold == skill_heavy.independence_threshold


def test_two_roles_without_soul_cores_still_share_the_soul_axis() -> None:
    """An absent embedding never buys the difference the axis rule wants."""
    performer = _role("coder", "python", model="opus")
    validator = _role("other", "docker", model="opus")

    verdict = check_validator_independence(
        performer, validator, config=RoleSpaceConfig(skill_weight=2.0)
    )

    assert verdict.distance.soul == 0.0
    assert not verdict.independent
    assert verdict.code == IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL.value


def test_a_refusal_under_the_threshold_names_the_threshold_it_missed() -> None:
    """No axis is shared here, so the bound alone is the machine-readable cause."""
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")
    validator = _role("reviewer", "docker", soul=(0.95, 0.05), model="sonnet")
    # A SOUL axis heavy enough that two nearly-aligned cores hold the pair
    # under the threshold although all three axes differ.
    soul_heavy = RoleSpaceConfig(soul_weight=8.0)

    verdict = check_validator_independence(performer, validator, config=soul_heavy)

    assert verdict.distance.differing_axes == ("soul", "model", "skills")
    violation = verdict.violation
    assert violation is not None
    assert violation.code is IndependenceCode.VALIDATOR_TOO_CLOSE
    assert violation.axes == ()
    assert violation.threshold == soul_heavy.independence_threshold
    assert violation.measured == verdict.distance.total < 0.5


def test_a_role_can_never_verify_itself() -> None:
    performer = _role("coder", "python", soul=(1.0, 0.0), model="opus")

    verdict = check_validator_independence(performer, performer)

    assert not verdict.independent
    assert verdict.distance.total == 0.0


# ── the configuration ──────────────────────────────────────────────────


def test_the_defaults_are_in_force_without_a_config(tmp_path: Path) -> None:
    assert load_role_space_config(tmp_path) == DEFAULT_ROLE_SPACE_CONFIG
    assert DEFAULT_ROLE_SPACE_CONFIG.merge_threshold == 0.15
    assert DEFAULT_ROLE_SPACE_CONFIG.independence_threshold == 0.5


def test_an_absent_section_leaves_the_defaults(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text("project_slug: demo\n", encoding="utf-8")

    assert load_role_space_config(tmp_path) == DEFAULT_ROLE_SPACE_CONFIG

    (tmp_path / "local.yaml").write_text("delegation:\n  other: 1\n", encoding="utf-8")

    assert load_role_space_config(tmp_path) == DEFAULT_ROLE_SPACE_CONFIG


def test_configured_thresholds_reach_the_metric(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "delegation": {
                    "role_space": {
                        "merge_threshold": 0.4,
                        "independence_threshold": 0.9,
                        "skill_weight": 2.0,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    config = load_role_space_config(tmp_path)

    assert config.merge_threshold == 0.4
    assert config.independence_threshold == 0.9
    assert config.skill_weight == 2.0
    # The loaded thresholds are the ones the rules are decided under.
    left = _role("a", "python", model="opus")
    right = _role("b", "python", model="sonnet")
    assert should_merge(left, right, config=config)


@pytest.mark.parametrize(
    "values",
    [
        {"merge_threshold": -0.1},
        {"merge_threshold": 1.5},
        {"independence_threshold": "far"},
        {"soul_weight": -1.0},
        {"merge_threshold": 0.8, "independence_threshold": 0.2},
        {"soul_weight": 0.0, "model_weight": 0.0, "skill_weight": 0.0},
        {"unknown_threshold": 0.5},
    ],
)
def test_invalid_thresholds_are_refused(values: dict[str, object]) -> None:
    with pytest.raises(RoleSpaceConfigError):
        role_space_config(values)


def test_an_invalid_section_is_reported_not_swallowed(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text(
        "delegation:\n  role_space:\n    merge_threshold: 2.0\n", encoding="utf-8"
    )

    with pytest.raises(RoleSpaceConfigError):
        load_role_space_config(tmp_path)


def test_a_section_of_the_wrong_shape_is_reported(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text(
        "delegation:\n  role_space: 0.5\n", encoding="utf-8"
    )

    with pytest.raises(RoleSpaceConfigError):
        load_role_space_config(tmp_path)


def test_unreadable_yaml_is_reported(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text("delegation: [unclosed\n", encoding="utf-8")

    with pytest.raises(RoleSpaceConfigError):
        load_role_space_config(tmp_path)


# ── the structural type is a graph over the points, not an axis (COM-110) ──


def test_two_roles_differing_only_in_structural_type_are_one_point() -> None:
    executor = _role("executor", "pytest", soul=(1.0, 0.0), model="opus")
    verifier = executor.model_copy(
        update={
            "name": "verifier",
            "structural_type": RoleStructuralType.VERIFIER,
        }
    )

    apart = distance(executor, verifier)

    assert apart.total == 0.0
    assert apart.differing_axes == ()
    assert should_merge(executor, verifier)


def test_role_point_carries_the_structural_type_beside_the_axes() -> None:
    role = RoleSpec(
        name="reviewer",
        purpose="checks the work",
        skills=(AttachedSkill(name="pytest"),),
        llm=RoleLLM(model="claude-opus-5"),
        structural_type=RoleStructuralType.VERIFIER,
    )

    point = role_point(role, soul_core=(0.1, 0.2))

    assert point.structural_type is RoleStructuralType.VERIFIER
    assert point.skills.skills == ("pytest",)
    assert point.soul_core == (0.1, 0.2)


def test_a_structural_type_closes_no_skill_gap() -> None:
    verifier = _role("verifier", "pytest").model_copy(
        update={"structural_type": RoleStructuralType.VERIFIER}
    )
    executor = _role("executor", "pytest")

    required = SkillVector(skills=("pytest", "playwright"))

    assert compute_missing_skills(required, verifier).missing == ("playwright",)
    assert compute_missing_skills(required, executor).missing == ("playwright",)


# ── skill choice, end to end (COM-107) ─────────────────────────────────


def _journalled_choices(project: Path) -> list[dict[str, object]]:
    import json

    from src.delegation.skill_choice_journal import SKILL_CHOICE_KIND
    from src.journal.store import export_jsonl

    lines = [
        json.loads(line)
        for path in export_jsonl(project)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [item["payload"] for item in lines if item["kind"] == SKILL_CHOICE_KIND]


def _choice_catalog():
    from src.delegation.role_spec import (
        SkillCatalog,
        SkillCatalogEntry,
        SkillScanVerdict,
    )

    return SkillCatalog.of(
        *(
            SkillCatalogEntry(name=name, tools=("Read",), verdict=SkillScanVerdict.SAFE)
            for name in ("physics", "thermal", "optics", "plotting")
        )
    )


def test_skill_choice_e2e_role_lacks_skill_and_one_is_added(tmp_path: Path) -> None:
    from src.delegation import AgentsTree, RoleCandidate, select_role
    from src.delegation.skill_choice_journal import journal_skill_choice

    tree = AgentsTree.of(
        RoleCandidate.declared("modeller", ("physics", "thermal", "optics"))
    )
    selection = select_role(
        ("physics", "thermal", "optics", "plotting"),
        tree,
        catalog=_choice_catalog(),
        task="T-2",
    )
    journal_skill_choice(tmp_path, selection)

    (payload,) = _journalled_choices(tmp_path)
    assert payload["task"] == "T-2"
    assert "plotting" in payload["added_skills"]
    assert set(payload["chosen_skills"]) >= {"physics", "plotting"}


def test_skill_choice_e2e_covered_role_journals_without_added_skill(
    tmp_path: Path,
) -> None:
    from src.delegation import AgentsTree, RoleCandidate, select_role
    from src.delegation.skill_choice_journal import journal_skill_choice

    tree = AgentsTree.of(RoleCandidate.declared("modeller", ("physics", "plotting")))
    selection = select_role(("physics",), tree, task="T-3")
    journal_skill_choice(tmp_path, selection)

    (payload,) = _journalled_choices(tmp_path)
    assert payload["added_skills"] == []
    assert payload["chosen_skills"] == ["physics"]
    assert payload["score"]["coverage"] == 1.0


def test_skill_choice_e2e_unknown_skill_is_journalled_with_nothing_chosen(
    tmp_path: Path,
) -> None:
    from src.delegation import AgentsTree, SelectionOutcome, select_role
    from src.delegation.skill_choice_journal import journal_skill_choice

    selection = select_role(
        ("telepathy",), AgentsTree.of(), catalog=_choice_catalog(), task="T-4"
    )
    journal_skill_choice(tmp_path, selection)

    (payload,) = _journalled_choices(tmp_path)
    assert selection.outcome is SelectionOutcome.BLOCKED
    assert payload["chosen_skills"] == []
    assert payload["added_skills"] == []
