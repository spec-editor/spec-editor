"""The role vector, the "new role" rule (COM-108) and the composer (COM-080)."""

from __future__ import annotations

import pytest

from src.delegation.role_composer import (
    DEFAULT_ROLE_COMPOSER_CONFIG,
    CompositionAction,
    CompositionCondition,
    ProximityMetric,
    RoleComposerConfig,
    StrategyRationale,
    compose_role,
    decide_role_strategy,
)
from src.delegation.role_spec import (
    RoleDelegation,
    RoleLLM,
    RoleMemory,
    SkillBlockReason,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
)
from src.delegation.role_vector import (
    RoleVector,
    SkillVector,
    compute_missing_skills,
)


def _role(name: str, *skills: str, soul: tuple[float, ...] = ()) -> RoleVector:
    return RoleVector(name=name, skills=SkillVector(skills=skills), soul_core=soul)


def test_skill_vector_drops_blanks_and_duplicates() -> None:
    vector = SkillVector(skills=("pytest", " pytest ", "", "  ", "ruff"))

    assert vector.skills == ("pytest", "ruff")
    assert vector.size == 2
    assert "pytest" in vector
    assert "mypy" not in vector


def test_role_vector_keeps_both_coordinates() -> None:
    role = _role("tester", "pytest", soul=(0.1, -0.2))

    assert role.skills.skills == ("pytest",)
    assert role.soul_core == (0.1, -0.2)


def test_role_vector_needs_a_name() -> None:
    with pytest.raises(ValueError):
        RoleVector(name="   ")


def test_missing_skills_keep_task_vector_order() -> None:
    task = SkillVector(skills=("pytest", "playwright", "ruff", "docker"))

    gap = compute_missing_skills(task, _role("tester", "ruff", "pytest"))

    assert gap.missing == ("playwright", "docker")
    assert gap.role == "tester"
    assert gap.role_size == 2
    assert gap.size == 2
    assert gap.share == 1.0
    assert not gap.covered


def test_gap_is_empty_when_the_role_covers_the_task() -> None:
    task = SkillVector(skills=("pytest",))

    gap = compute_missing_skills(task, _role("tester", "pytest", "ruff"))

    assert gap.missing == ()
    assert gap.covered
    assert gap.share == 0.0


def test_share_goes_over_one_when_the_gap_outgrows_the_role() -> None:
    task = SkillVector(skills=("a", "b", "c", "d"))

    gap = compute_missing_skills(task, _role("narrow", "e", "f"))

    assert gap.size == 4
    assert gap.share == 2.0


def test_a_role_with_no_skills_is_all_gap() -> None:
    gap = compute_missing_skills(SkillVector(skills=("a",)), _role("blank"))

    assert gap.role_size == 0
    assert gap.share == 1.0


def test_small_gap_is_added_to_the_nearest_role() -> None:
    task = SkillVector(skills=("pytest", "ruff", "playwright"))
    role = _role("tester", "pytest", "ruff", "docker", "make")

    decision = decide_role_strategy(task, role)

    assert decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert decision.condition is CompositionCondition.WITHIN_THRESHOLDS
    assert decision.role == "tester"
    assert decision.gap.missing == ("playwright",)
    assert decision.config == DEFAULT_ROLE_COMPOSER_CONFIG


def test_gap_over_the_absolute_threshold_makes_a_new_role() -> None:
    # Four missing skills against an eight-skill role: over the absolute
    # threshold of three, but exactly at the share threshold of 0.5 — only
    # the size condition can fire here.
    task = SkillVector(skills=("a", "b", "c", "d", "w", "x", "y", "z"))
    role = _role("analyst", "a", "b", "c", "d", "e", "f", "g", "h")

    decision = decide_role_strategy(task, role)

    assert decision.action is CompositionAction.CREATE_NEW_ROLE
    assert decision.condition is CompositionCondition.GAP_SIZE
    assert decision.gap.size == 4
    assert decision.gap.share == 0.5


def test_gap_over_the_share_threshold_makes_a_new_role() -> None:
    task = SkillVector(skills=("a", "b", "c"))
    role = _role("analyst", "a", "d", "e")

    decision = decide_role_strategy(task, role)

    assert decision.action is CompositionAction.CREATE_NEW_ROLE
    assert decision.condition is CompositionCondition.GAP_SHARE
    assert decision.gap.size == 2
    assert decision.gap.share == pytest.approx(2 / 3)


def test_justification_carries_the_numbers_of_the_applied_condition() -> None:
    task = SkillVector(skills=("a", "b", "c", "d", "e"))
    role = _role("analyst", "a")

    decision = decide_role_strategy(task, role)

    assert decision.condition is CompositionCondition.GAP_SIZE
    assert "4" in decision.justification
    assert (
        str(DEFAULT_ROLE_COMPOSER_CONFIG.max_missing_skills) in decision.justification
    )
    assert "analyst" in decision.justification
    assert "b, c, d, e" in decision.justification


def test_configured_thresholds_reach_the_service() -> None:
    task = SkillVector(skills=("a", "b", "c", "d", "e", "f", "g", "h", "i", "j"))
    role = _role("generalist", "a", "b")
    permissive = RoleComposerConfig(max_missing_skills=10, max_missing_share=5.0)

    assert decide_role_strategy(task, role).action is CompositionAction.CREATE_NEW_ROLE

    relaxed = decide_role_strategy(task, role, config=permissive)

    assert relaxed.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert relaxed.condition is CompositionCondition.WITHIN_THRESHOLDS
    assert relaxed.config == permissive


def test_strict_config_creates_a_role_for_a_single_missing_skill() -> None:
    task = SkillVector(skills=("a", "b"))
    role = _role("tester", "a")
    strict = RoleComposerConfig(max_missing_skills=0, max_missing_share=0.0)

    decision = decide_role_strategy(task, role, config=strict)

    assert decision.action is CompositionAction.CREATE_NEW_ROLE
    assert decision.condition is CompositionCondition.GAP_SIZE


def test_gap_share_exactly_at_the_threshold_stays_the_default_branch() -> None:
    # Two missing skills against a four-skill role: share is exactly 0.5, the
    # default threshold, not over it — and the size is well under its own
    # bound, so neither condition can fire on this boundary.
    task = SkillVector(skills=("p", "q", "x", "y"))
    role = _role("tester", "p", "q", "r", "s")

    decision = decide_role_strategy(task, role)

    assert decision.gap.size == 2
    assert decision.gap.share == pytest.approx(0.5)
    assert decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert decision.condition is CompositionCondition.WITHIN_THRESHOLDS


def test_a_covered_role_never_triggers_a_new_role() -> None:
    task = SkillVector(skills=("a",))
    role = _role("tester", "a")
    strict = RoleComposerConfig(max_missing_skills=0, max_missing_share=0.0)

    decision = decide_role_strategy(task, role, config=strict)

    assert decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert decision.gap.covered


# ── the rationale the decision is fixed with (COM-108) ─────────────────


def test_the_rationale_carries_the_applied_condition_and_its_arguments() -> None:
    task = SkillVector(skills=("a", "b", "c", "d", "e"))
    role = _role("analyst", "a")

    rationale = decide_role_strategy(task, role).rationale

    assert rationale.action is CompositionAction.CREATE_NEW_ROLE
    assert rationale.condition is CompositionCondition.GAP_SIZE
    assert rationale.role == "analyst"
    assert rationale.gap_size == 4
    assert rationale.gap_share == 4.0
    assert rationale.missing == ("b", "c", "d", "e")
    assert rationale.role_size == 1
    assert rationale.max_missing_skills == (
        DEFAULT_ROLE_COMPOSER_CONFIG.max_missing_skills
    )
    assert rationale.max_missing_share == DEFAULT_ROLE_COMPOSER_CONFIG.max_missing_share
    assert rationale.conflicts == ()
    assert rationale.justification == decide_role_strategy(task, role).justification


def test_the_rationale_measures_how_near_the_role_is() -> None:
    task = SkillVector(skills=("pytest", "ruff", "playwright"))
    role = _role("tester", "pytest", "ruff", "docker", "make")

    decision = decide_role_strategy(task, role)

    # Jaccard over the skill axis: two shared of five distinct.
    assert decision.proximity == pytest.approx(0.6)
    assert decision.proximity_metric is ProximityMetric.SKILL_JACCARD
    assert decision.rationale.proximity == pytest.approx(0.6)
    assert "proximity 0.60 (skill_jaccard)" in decision.justification


def test_a_caller_that_measured_the_whole_space_keeps_its_number() -> None:
    task = SkillVector(skills=("a", "b"))
    role = _role("analyst", "a")

    decision = decide_role_strategy(task, role, proximity=0.25)

    assert decision.proximity == pytest.approx(0.25)
    assert decision.proximity_metric is ProximityMetric.ROLE_SPACE
    assert "proximity 0.25 (role_space)" in decision.justification


def test_the_rationale_serialises_and_reads_back() -> None:
    task = SkillVector(skills=("a", "b", "c"))
    role = _role("analyst", "a", "d", "e")

    rationale = decide_role_strategy(task, role).rationale
    stored = rationale.to_json_dict()

    assert stored["condition"] == "gap_share"
    assert stored["gap_size"] == 2
    assert stored["missing"] == ["b", "c"]
    assert stored["max_missing_share"] == DEFAULT_ROLE_COMPOSER_CONFIG.max_missing_share
    assert stored["proximity_metric"] == "skill_jaccard"
    assert StrategyRationale.from_json_dict(stored) == rationale


def test_a_rationale_with_an_unknown_key_is_refused() -> None:
    task = SkillVector(skills=("a", "b", "c"))
    stored = decide_role_strategy(task, _role("analyst", "a")).rationale.to_json_dict()

    with pytest.raises(ValueError):
        StrategyRationale.from_json_dict({**stored, "coverage": 0.5})


# ── composing the role itself (COM-080) ────────────────────────────────


def _catalog_entry(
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


DOMAIN_CATALOG = SkillCatalog.of(
    _catalog_entry("physics", "Solver", "Read"),
    _catalog_entry("plotting", "Plot"),
    _catalog_entry("deployer", "Bash", "Deploy"),
    _catalog_entry(
        "shell_runner", "Bash", verdict=SkillScanVerdict.DANGEROUS, approved=True
    ),
    _catalog_entry("scraper", "Fetch", quarantined=True),
    _catalog_entry("telemetry", "Post", verdict=SkillScanVerdict.UNSCANNED),
)


def test_compose_role_attaches_the_required_catalog_skills() -> None:
    result = compose_role(
        ("Physics", "plotting"),
        DOMAIN_CATALOG,
        name="Physics Modeller",
        purpose="model the physics of the domain",
    )

    assert result.composed
    assert result.role is not None
    assert result.role.name == "physics_modeller"
    assert result.role.skill_names == ("physics", "plotting")
    assert result.role.permissions == ("Solver", "Read", "Plot")
    assert "physics_modeller" in result.justification


def test_compose_role_takes_a_skill_vector_too() -> None:
    result = compose_role(
        SkillVector(skills=("physics",)),
        DOMAIN_CATALOG,
        name="physics_modeller",
    )

    assert result.composed
    assert result.role is not None
    assert result.role.skill_names == ("physics",)


def test_compose_role_never_writes_the_soul_field() -> None:
    result = compose_role(("physics",), DOMAIN_CATALOG, name="physics_modeller")

    assert result.role is not None
    assert result.role.identity == ""


def test_compose_role_inherits_the_project_prohibitions() -> None:
    result = compose_role(
        ("physics", "deployer"),
        DOMAIN_CATALOG,
        name="physics_modeller",
        project_prohibitions=("Bash",),
    )

    assert result.role is not None
    assert result.role.prohibitions == ("Bash",)
    assert result.role.permissions == ("Solver", "Read", "Deploy")
    assert "inherited prohibitions [Bash]" in result.justification


def test_compose_role_refuses_a_skill_outside_the_catalog() -> None:
    result = compose_role(("physics", "astro_navigation"), DOMAIN_CATALOG, name="nav")

    assert not result.composed
    assert result.role is None
    assert result.blocked_skills == ("astro_navigation",)
    assert result.blocked[0].reason is SkillBlockReason.NOT_IN_CATALOG
    assert "astro_navigation" in result.justification


def test_compose_role_refuses_a_dangerous_skill_despite_the_approval() -> None:
    result = compose_role(("shell_runner",), DOMAIN_CATALOG, name="operator")

    assert not result.composed
    assert result.blocked[0].reason is SkillBlockReason.DANGEROUS


def test_compose_role_refuses_a_skill_the_scan_has_not_run_on() -> None:
    result = compose_role(("telemetry",), DOMAIN_CATALOG, name="reporter")

    assert not result.composed
    assert result.blocked[0].reason is SkillBlockReason.UNSCANNED


def test_compose_role_attaches_the_catalogs_tools_not_the_callers() -> None:
    # The skills list is resolved against the catalog and nowhere else
    # (SRC-BUG-036): a skill named in a way the catalog does not hold is
    # refused rather than attached under the caller's spelling of it.
    result = compose_role(("Physics",), DOMAIN_CATALOG, name="modeller")

    assert result.role is not None
    assert result.role.skills[0].name == "physics"
    assert result.role.skills[0].tools == ("Solver", "Read")


def test_compose_role_refuses_everything_when_the_catalog_is_empty() -> None:
    result = compose_role(("physics",), SkillCatalog(), name="modeller")

    assert not result.composed
    assert result.blocked[0].reason is SkillBlockReason.NOT_IN_CATALOG


def test_compose_role_refuses_a_skill_still_in_quarantine() -> None:
    result = compose_role(("scraper",), DOMAIN_CATALOG, name="collector")

    assert not result.composed
    assert result.blocked[0].reason is SkillBlockReason.QUARANTINED


def test_compose_role_refuses_a_skill_the_project_prohibits_entirely() -> None:
    result = compose_role(
        ("deployer",),
        DOMAIN_CATALOG,
        name="releaser",
        project_prohibitions=("Bash", "Deploy"),
    )

    assert not result.composed
    assert result.blocked[0].reason is SkillBlockReason.PROHIBITED_TOOLS


def test_compose_role_carries_its_llm_memory_and_delegation() -> None:
    result = compose_role(
        ("physics",),
        DOMAIN_CATALOG,
        name="physics_modeller",
        llm=RoleLLM(model="claude-sonnet-5", params={"temperature": 0.2}),
        memory=RoleMemory(customer="none", episodic=False),
        delegation=RoleDelegation(may_delegate_to=("coder-1",), max_depth=2),
    )

    assert result.role is not None
    assert result.role.llm.model == "claude-sonnet-5"
    assert result.role.memory.customer == "none"
    assert result.role.delegation.may_delegate_to == ("coder-1",)
