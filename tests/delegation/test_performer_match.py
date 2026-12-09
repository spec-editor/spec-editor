"""COM-107's two numbers and the rule they decide: coverage, distance, reuse.

Covers the share of the requirement a role holds (weighted when the caller
passes the weighted vector), the distance it sits at — measured on the skill
axis here and handed in by the caller there — and the rule itself: of the roles
whose coverage reaches the configured threshold the nearest is reused, the
bound is inclusive, and a tree in which nothing reaches it reuses nothing. The
threshold is configuration, so the section it is read from is covered too.


"""

from __future__ import annotations

import pytest

from src.delegation.performer_match import (
    DEFAULT_PERFORMER_MATCH_CONFIG,
    PerformerMatchConfig,
    PerformerMatchConfigError,
    load_performer_match_config,
    measure_match,
    performer_match_config,
    rank_matches,
    select_performer,
    skill_coverage,
)
from src.delegation.required_vector import RequiredSkill, RequiredSkillVector
from src.delegation.role_composer import ProximityMetric
from src.delegation.role_vector import RoleVector, SkillVector
from src.tracing import implements_module

implements_module("COM-107")


REQUIRED = ("physics", "thermal", "optics", "plotting")


def _role(name: str, *skills: str) -> RoleVector:
    return RoleVector(name=name, skills=SkillVector(skills=skills))


# ── the two numbers ────────────────────────────────────────────────────


def test_coverage_is_the_share_of_the_requirement_the_role_holds() -> None:
    role = _role("analyst", "physics", "thermal", "optics", "deployer")

    assert skill_coverage(REQUIRED, role) == 0.75
    assert skill_coverage(REQUIRED, _role("empty")) == 0.0
    assert skill_coverage(REQUIRED, _role("full", *REQUIRED)) == 1.0
    # Names are matched canonically, and a skill repeated is one skill.
    assert skill_coverage(("Physics", "physics", "thermal"), role) == 1.0


def test_a_weighted_requirement_is_covered_by_weight_not_by_count() -> None:
    required = RequiredSkillVector(
        entries=(
            RequiredSkill(skill="physics", weight=0.8, raw_weight=1.0),
            RequiredSkill(skill="plotting", weight=0.2, raw_weight=0.25),
        )
    )

    assert skill_coverage(required, _role("modeller", "physics")) == 0.8
    assert skill_coverage(required, _role("plotter", "plotting")) == 0.2


def test_nothing_required_covers_nothing() -> None:
    assert skill_coverage((), _role("analyst", "physics")) == 0.0


def test_proximity_is_the_skill_axis_unless_the_caller_measured_the_space() -> None:
    role = _role("modeller", *REQUIRED)

    measured = measure_match(REQUIRED, role)
    assert measured.distance == 0.0
    assert measured.metric is ProximityMetric.SKILL_JACCARD
    assert measured.covers_all and measured.missing == ()
    assert measured.held == REQUIRED

    handed_in = measure_match(REQUIRED, role, distance=0.42)
    assert handed_in.distance == 0.42
    assert handed_in.metric is ProximityMetric.ROLE_SPACE


def test_a_match_keeps_the_skills_both_numbers_were_computed_over() -> None:
    match = measure_match(REQUIRED, _role("analyst", "physics", "thermal", "deployer"))

    assert match.coverage == 0.5
    assert match.held == ("physics", "thermal")
    assert match.missing == ("optics", "plotting")
    # |A ∩ B| = 2 over |A ∪ B| = 5.
    assert match.distance == pytest.approx(0.6)


# ── the rule: the threshold ────────────────────────────────────────────


def test_the_threshold_is_inclusive_a_role_exactly_on_it_is_reused() -> None:
    roles = (_role("analyst", "physics", "thermal", "optics"),)

    selection = select_performer(
        REQUIRED, roles, config=PerformerMatchConfig(min_coverage=0.75)
    )

    assert selection.reused
    assert selection.role == "analyst"
    assert selection.match is not None and selection.match.coverage == 0.75
    assert "0.75" in selection.reason


def test_a_role_just_under_the_threshold_is_not_reused() -> None:
    roles = (_role("analyst", "physics", "thermal", "optics"),)

    selection = select_performer(
        REQUIRED, roles, config=PerformerMatchConfig(min_coverage=0.76)
    )

    assert not selection.reused
    assert selection.match is None
    # The role was still measured, and the record says what it lacked.
    assert selection.considered and selection.considered[0].role == "analyst"
    assert "plotting" in selection.reason


def test_the_threshold_comes_from_the_configuration() -> None:
    roles = (_role("analyst", "physics", "thermal"),)

    assert not select_performer(REQUIRED, roles).reused
    assert select_performer(
        REQUIRED, roles, config=PerformerMatchConfig(min_coverage=0.5)
    ).reused
    assert DEFAULT_PERFORMER_MATCH_CONFIG.min_coverage == 0.75


# ── the rule: the tie-break on distance ────────────────────────────────


def test_among_the_roles_above_the_threshold_the_nearest_one_is_reused() -> None:
    tight = _role("modeller", *REQUIRED)
    wide = _role("analyst", *REQUIRED, "deployer", "scraper", "shell_runner")

    selection = select_performer(REQUIRED, (wide, tight))

    # Both cover the requirement outright; the closer point takes the work.
    assert selection.role == "modeller"
    assert selection.match is not None and selection.match.distance == 0.0
    assert [item.role for item in selection.considered] == ["modeller", "analyst"]


def test_a_better_covered_role_does_not_beat_a_nearer_one_above_the_threshold() -> None:
    nearer = _role("modeller", "physics", "thermal", "optics")
    broader = _role("analyst", *REQUIRED, "deployer", "scraper")

    selection = select_performer(
        REQUIRED, (broader, nearer), config=PerformerMatchConfig(min_coverage=0.75)
    )

    assert selection.role == "modeller"
    assert selection.match is not None
    assert selection.match.coverage == 0.75
    assert selection.match.distance < selection.considered[1].distance


def test_the_distance_the_caller_measured_over_the_space_decides_the_tie() -> None:
    first = _role("modeller", *REQUIRED)
    second = _role("analyst", *REQUIRED)

    selection = select_performer(
        REQUIRED, (first, second), distances={"analyst": 0.1, "modeller": 0.9}
    )

    assert selection.role == "analyst"
    assert selection.match is not None
    assert selection.match.distance == 0.1
    assert selection.match.metric is ProximityMetric.ROLE_SPACE


def test_two_roles_at_one_distance_are_ranked_by_name_so_the_choice_repeats() -> None:
    first = _role("zeta", *REQUIRED)
    second = _role("alpha", *REQUIRED)

    assert select_performer(REQUIRED, (first, second)).role == "alpha"
    assert select_performer(REQUIRED, (second, first)).role == "alpha"
    assert [item.role for item in rank_matches(REQUIRED, (first, second))] == [
        "alpha",
        "zeta",
    ]


# ── the rule: no suitable role ─────────────────────────────────────────


def test_no_role_above_the_threshold_reuses_nothing_and_names_the_closest() -> None:
    roles = (_role("plotter", "plotting"), _role("deployer_role", "deployer"))

    selection = select_performer(REQUIRED, roles)

    assert not selection.reused
    assert selection.match is None and selection.role == ""
    assert selection.threshold == 0.75
    assert "plotter" in selection.reason and "0.75" in selection.reason
    assert len(selection.considered) == 2


def test_an_empty_tree_has_no_role_to_reuse_at_all() -> None:
    selection = select_performer(REQUIRED, ())

    assert not selection.reused
    assert selection.considered == ()
    assert "no role was measured" in selection.reason


def test_the_rule_refuses_an_empty_requirement() -> None:
    with pytest.raises(ValueError, match="empty required vector"):
        select_performer((), (_role("analyst", "physics"),))


# ── the threshold as configuration ─────────────────────────────────────


def test_the_section_is_validated_rather_than_patched() -> None:
    assert performer_match_config({"min_coverage": 0.4}).min_coverage == 0.4

    with pytest.raises(PerformerMatchConfigError, match="performer_match"):
        performer_match_config({"min_coverage": 1.5})
    with pytest.raises(PerformerMatchConfigError, match="performer_match"):
        performer_match_config({"minimum_coverage": 0.4})


def test_the_threshold_is_read_from_the_projects_local_yaml(tmp_path) -> None:
    assert load_performer_match_config(tmp_path).min_coverage == 0.75

    (tmp_path / "local.yaml").write_text(
        "delegation:\n  performer_match:\n    min_coverage: 0.4\n", encoding="utf-8"
    )
    assert load_performer_match_config(tmp_path).min_coverage == 0.4


def test_an_unusable_section_is_reported_not_survived(tmp_path) -> None:
    (tmp_path / "local.yaml").write_text(
        "delegation:\n  performer_match: 0.4\n", encoding="utf-8"
    )

    with pytest.raises(PerformerMatchConfigError, match="mapping of thresholds"):
        load_performer_match_config(tmp_path)
