"""Product Manager: the decisions the manager takes about its own team.

The first of them is COM-080's domain analysis — at ``init`` the Product
Manager reads the project's domain out of four places (the selected
methodology, the project tags, the connected sources and the Modules aspect)
and turns them into one normalised required-skills profile. That profile is
what the starting team is composed against;
:mod:`src.agents.product_manager.domain_analysis` produces it and nothing
else — composing the roles themselves belongs to the composer
(:mod:`src.delegation.role_composer`).

:mod:`src.agents.product_manager.team_formation` is where the two meet the
project on disk: it reads the four inputs out of the project directory, runs
the analysis, and composes one role for every required skill no role of the
Agents tree holds — without asking the owner, and justifying each role in the
``team/composed`` journal.

The team formed at ``init`` is not the last word on it:
:mod:`src.agents.product_manager.team_revision` is COM-080's other half — when
the ``delegate`` skill's ``select`` step finds no role covering a required
skill, the Product Manager closes that gap straight away, by composing a new
role or by extending an existing role's skills, again without asking the owner
and again justified in ``team/composed``.


"""

from __future__ import annotations

from src.agents.product_manager.domain_analysis import (
    DEFAULT_DOMAIN_ANALYSIS_CONFIG,
    ConnectedSource,
    DomainAnalysisConfig,
    DomainAnalysisRequest,
    DomainAnalysisService,
    DomainSkillRule,
    ModuleSummary,
    RequiredSkillsProfile,
    SkillOrigin,
    SkillRequirement,
    SourceKind,
    analyze_domain,
    normalise_skill,
)
from src.agents.product_manager.team_formation import (
    PRODUCT_MANAGER,
    CoveredSkill,
    TeamFormation,
    domain_request,
    form_starting_team,
    load_skill_catalog,
)
from src.agents.product_manager.team_revision import (
    TeamRevision,
    TeamRevisionAction,
    revise_team_on_gap,
    select_with_team_revision,
)
from src.tracing import implements_module

implements_module("COM-080")


__all__ = [
    "DEFAULT_DOMAIN_ANALYSIS_CONFIG",
    "PRODUCT_MANAGER",
    "ConnectedSource",
    "CoveredSkill",
    "DomainAnalysisConfig",
    "DomainAnalysisRequest",
    "DomainAnalysisService",
    "DomainSkillRule",
    "ModuleSummary",
    "RequiredSkillsProfile",
    "SkillOrigin",
    "SkillRequirement",
    "SourceKind",
    "TeamFormation",
    "TeamRevision",
    "TeamRevisionAction",
    "analyze_domain",
    "domain_request",
    "form_starting_team",
    "load_skill_catalog",
    "normalise_skill",
    "revise_team_on_gap",
    "select_with_team_revision",
]
