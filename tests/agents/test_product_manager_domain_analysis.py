"""Tests for the Product Manager's domain analysis at ``init`` (COM-080).

One group per input the requirement names — methodology, project tags,
connected sources, the Modules aspect — plus the normalisation of the profile
itself and the empty/partial requests.
"""

from __future__ import annotations

import pytest

from src.agents.product_manager import (
    ConnectedSource,
    DomainAnalysisConfig,
    DomainAnalysisRequest,
    DomainAnalysisService,
    DomainSkillRule,
    ModuleSummary,
    SkillOrigin,
    SourceKind,
    analyze_domain,
    normalise_skill,
)
from src.config.methodology import Methodology, RoleDef

# ── normalisation ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("system_analyst", "system_analyst"),
        ("System Analyst", "system_analyst"),
        ("  system-analyst ", "system_analyst"),
        ("UI Navigator", "ui_navigator"),
        ("   ", ""),
        ("--", ""),
    ],
)
def test_skill_names_normalise_to_one_canonical_form(raw: str, expected: str) -> None:
    assert normalise_skill(raw) == expected


# ── input 1: the selected methodology ──────────────────────────────────


def test_methodology_skills_are_required_verbatim() -> None:
    request = DomainAnalysisRequest(
        methodology_name="waterfall",
        methodology_skills=("system_analyst", "Scenario Decomposer"),
    )

    profile = analyze_domain(request)

    assert profile.skills == ("system_analyst", "scenario_decomposer")
    assert profile.origins_of("system_analyst") == (SkillOrigin.METHODOLOGY,)
    assert "declared by waterfall" in profile.justification()


def test_methodology_domain_and_tags_go_through_the_keyword_rules() -> None:
    request = DomainAnalysisRequest(
        methodology_name="mobile_banking",
        methodology_domain_text="mobile banking compliance",
    )

    profile = analyze_domain(request)

    assert set(profile.skills) == {"ui_navigator", "traceability_checker"}
    assert profile.origins_of("ui_navigator") == (SkillOrigin.METHODOLOGY,)


def test_from_methodology_collects_top_level_and_role_skills() -> None:
    methodology = Methodology(
        name="waterfall",
        domain="metrics heavy reporting",
        tags=["devops"],
        skills=["system_analyst"],
        roles=[
            RoleDef(name="developer", title="Developer", skills=["coding_agent"]),
            RoleDef(name="analyst", title="Analyst", skills=["system_analyst"]),
        ],
    )

    request = DomainAnalysisRequest.from_methodology(methodology)

    assert request.methodology_name == "waterfall"
    assert request.methodology_skills == (
        "system_analyst",
        "coding_agent",
        "system_analyst",
    )
    assert request.methodology_domain_text == "metrics heavy reporting devops"

    profile = analyze_domain(request)

    # The duplicate declaration is one requirement, not two.
    assert profile.skills.count("system_analyst") == 1
    assert set(profile.skills) == {
        "system_analyst",
        "coding_agent",
        "metrics_linker",
        "devops",
    }


def test_from_methodology_without_a_methodology_keeps_the_other_inputs() -> None:
    request = DomainAnalysisRequest.from_methodology(
        None,
        project_tags=("devops",),
    )

    assert request.methodology_skills == ()
    assert request.methodology_name == ""
    assert analyze_domain(request).skills == ("devops",)


# ── input 2: the project tags ──────────────────────────────────────────


def test_project_tags_ask_for_the_skills_of_the_rules_they_fire() -> None:
    request = DomainAnalysisRequest(project_tags=("frontend", "analytics"))

    profile = analyze_domain(request)

    assert set(profile.skills) == {"ui_navigator", "metrics_linker"}
    assert profile.origins_of("ui_navigator") == (SkillOrigin.TAGS,)
    assert "project tag 'frontend'" in profile.justification()


def test_a_rule_asking_for_several_skills_asks_for_all_of_them() -> None:
    profile = analyze_domain(DomainAnalysisRequest(project_tags=("legacy",)))

    assert set(profile.skills) == {"reengineer", "structure_analyzer"}


def test_tags_matching_no_rule_ask_for_nothing() -> None:
    profile = analyze_domain(DomainAnalysisRequest(project_tags=("specific", "ciao")))

    assert profile.is_empty
    assert profile.inputs_read == (SkillOrigin.TAGS,)


def test_keywords_match_whole_words_only() -> None:
    # "ci" is a devops keyword; "specific" merely contains those letters.
    assert analyze_domain(DomainAnalysisRequest(project_tags=("specific",))).is_empty
    assert analyze_domain(DomainAnalysisRequest(project_tags=("ci/cd",))).skills == (
        "devops",
    )


# ── input 3: the connected sources ─────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (SourceKind.CHAT, ("bug_ingestor",)),
        (SourceKind.TRACKER, ("bug_ingestor",)),
        (SourceKind.LOG, ("log_analyzer",)),
        (SourceKind.DOCUMENT, ("system_analyst",)),
        (SourceKind.CODE, ("structure_analyzer",)),
        (SourceKind.OTHER, ()),
    ],
)
def test_each_source_kind_asks_for_its_own_skill(
    kind: SourceKind, expected: tuple[str, ...]
) -> None:
    request = DomainAnalysisRequest(
        sources=(ConnectedSource(name="acme", kind=kind),),
    )

    profile = analyze_domain(request)

    assert profile.skills == expected
    if expected:
        assert profile.origins_of(expected[0]) == (SkillOrigin.SOURCES,)


def test_source_tags_also_go_through_the_keyword_rules() -> None:
    request = DomainAnalysisRequest(
        sources=(ConnectedSource(name="jira", kind=SourceKind.TRACKER, tags=("api",)),),
    )

    profile = analyze_domain(request)

    assert set(profile.skills) == {"bug_ingestor", "api_extractor"}
    assert "connected tracker source 'jira'" in profile.justification()


def test_two_sources_of_the_same_kind_are_one_requirement() -> None:
    request = DomainAnalysisRequest(
        sources=(
            ConnectedSource(name="telegram", kind=SourceKind.CHAT),
            ConnectedSource(name="slack", kind=SourceKind.CHAT),
        ),
    )

    profile = analyze_domain(request)

    assert profile.skills == ("bug_ingestor",)
    assert profile.requirements[0].rationale == (
        "connected chat source 'telegram'",
        "connected chat source 'slack'",
    )


def test_a_source_needs_a_name() -> None:
    with pytest.raises(ValueError):
        ConnectedSource(name="  ", kind=SourceKind.CHAT)


# ── input 4: the Modules aspect ────────────────────────────────────────


def test_a_non_empty_modules_aspect_asks_for_the_baseline_skill() -> None:
    request = DomainAnalysisRequest(
        modules=(ModuleSummary(id="MOD-001", title="Core"),),
    )

    profile = analyze_domain(request)

    assert profile.skills == ("system_analyst",)
    assert profile.origins_of("system_analyst") == (SkillOrigin.MODULES,)
    assert "the Modules aspect holds 1 element(s)" in profile.justification()


def test_module_title_text_and_tags_all_feed_the_keyword_rules() -> None:
    request = DomainAnalysisRequest(
        modules=(
            ModuleSummary(id="MOD-001", title="Payment workflow"),
            ModuleSummary(id="MOD-002", text="Exposes a public API"),
            ModuleSummary(id="MOD-003", tags=("dashboard",)),
        ),
    )

    profile = analyze_domain(request)

    assert set(profile.skills) == {
        "system_analyst",
        "scenario_decomposer",
        "api_extractor",
        "metrics_linker",
    }
    assert "module MOD-002" in profile.justification()


def test_a_module_summary_needs_its_element_id() -> None:
    with pytest.raises(ValueError):
        ModuleSummary(id="", title="nameless")


# ── the profile: normalisation across inputs ───────────────────────────


def test_one_skill_asked_for_by_several_inputs_is_one_requirement() -> None:
    request = DomainAnalysisRequest(
        methodology_name="waterfall",
        methodology_skills=("System Analyst",),
        sources=(ConnectedSource(name="readme.md", kind=SourceKind.DOCUMENT),),
        modules=(ModuleSummary(id="MOD-001", title="Core"),),
    )

    profile = analyze_domain(request)

    assert profile.skills == ("system_analyst",)
    assert profile.origins_of("system_analyst") == (
        SkillOrigin.METHODOLOGY,
        SkillOrigin.SOURCES,
        SkillOrigin.MODULES,
    )
    assert len(profile.requirements[0].rationale) == 3


def test_inputs_are_read_in_a_fixed_order_so_the_profile_is_deterministic() -> None:
    request = DomainAnalysisRequest(
        methodology_name="waterfall",
        methodology_skills=("project_manager",),
        project_tags=("frontend",),
        sources=(ConnectedSource(name="logs", kind=SourceKind.LOG),),
        modules=(ModuleSummary(id="MOD-001", title="Core"),),
    )

    profile = analyze_domain(request)

    assert profile.skills == (
        "project_manager",
        "ui_navigator",
        "log_analyzer",
        "system_analyst",
    )
    assert profile.inputs_read == (
        SkillOrigin.METHODOLOGY,
        SkillOrigin.TAGS,
        SkillOrigin.SOURCES,
        SkillOrigin.MODULES,
    )
    assert analyze_domain(request) == profile


def test_the_profile_hands_a_skill_vector_to_the_composer() -> None:
    request = DomainAnalysisRequest(methodology_skills=("system_analyst", "devops"))

    vector = analyze_domain(request).vector

    assert vector.skills == ("system_analyst", "devops")
    assert "devops" in vector


def test_blank_skill_names_are_dropped_rather_than_required() -> None:
    request = DomainAnalysisRequest(methodology_skills=("system_analyst", "  ", "--"))

    assert analyze_domain(request).skills == ("system_analyst",)


# ── empty and partial input ────────────────────────────────────────────


def test_an_empty_request_produces_an_empty_profile() -> None:
    request = DomainAnalysisRequest()

    assert request.is_empty

    profile = analyze_domain(request)

    assert profile.is_empty
    assert profile.skills == ()
    assert profile.inputs_read == ()
    assert profile.vector.size == 0
    assert "empty" in profile.justification()


@pytest.mark.parametrize(
    ("request_", "expected_inputs"),
    [
        (
            DomainAnalysisRequest(methodology_skills=("devops",)),
            (SkillOrigin.METHODOLOGY,),
        ),
        (DomainAnalysisRequest(project_tags=("api",)), (SkillOrigin.TAGS,)),
        (
            DomainAnalysisRequest(
                sources=(ConnectedSource(name="app.log", kind=SourceKind.LOG),)
            ),
            (SkillOrigin.SOURCES,),
        ),
        (
            DomainAnalysisRequest(modules=(ModuleSummary(id="MOD-001"),)),
            (SkillOrigin.MODULES,),
        ),
    ],
)
def test_a_partial_request_is_read_for_what_it_holds(
    request_: DomainAnalysisRequest, expected_inputs: tuple[SkillOrigin, ...]
) -> None:
    profile = analyze_domain(request_)

    assert not request_.is_empty
    assert profile.inputs_read == expected_inputs
    assert not profile.is_empty


def test_an_empty_modules_aspect_asks_for_nothing() -> None:
    request = DomainAnalysisRequest(project_tags=("api",), modules=())

    profile = analyze_domain(request)

    assert profile.skills == ("api_extractor",)
    assert profile.inputs_read == (SkillOrigin.TAGS,)


# ── the service and its configuration ──────────────────────────────────


def test_the_service_is_callable_and_matches_the_module_level_function() -> None:
    request = DomainAnalysisRequest(project_tags=("workflow",))
    service = DomainAnalysisService()

    assert service(request) == service.analyze(request) == analyze_domain(request)


def test_rules_are_configuration_a_caller_may_replace() -> None:
    config = DomainAnalysisConfig(
        tag_rules=(
            DomainSkillRule(
                keywords=("telecom",),
                skills=("billing_analyst",),
                rationale="the domain is telecom billing",
            ),
        ),
        source_skills={SourceKind.CHAT: ("support_triage",)},
        module_baseline_skills=(),
    )
    request = DomainAnalysisRequest(
        project_tags=("telecom", "frontend"),
        sources=(ConnectedSource(name="tg", kind=SourceKind.CHAT),),
        modules=(ModuleSummary(id="MOD-001"),),
    )

    profile = analyze_domain(request, config=config)

    # Only the caller's rules fired: the default "frontend" rule is gone, and
    # so is the default Modules baseline.
    assert profile.skills == ("billing_analyst", "support_triage")


def test_a_rule_needs_both_keywords_and_skills() -> None:
    with pytest.raises(ValueError):
        DomainSkillRule(keywords=(), skills=("devops",), rationale="none")
    with pytest.raises(ValueError):
        DomainSkillRule(keywords=("ci",), skills=("  ",), rationale="none")
