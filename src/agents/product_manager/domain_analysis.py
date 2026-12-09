"""The domain analysis the Product Manager runs at ``init``, as one service.

COM-080 gives the analysis four inputs and one output. The inputs are the
project's four descriptions of its own domain — the selected methodology, the
project tags, the connected sources and the content of the Modules aspect —
and the output is a *normalised required-skills profile*: the set of skills
the starting team has to cover, each one carrying the inputs that asked for it
and the reason they did. The profile is what the team is then composed
against; composing it is :mod:`src.delegation.role_composer`'s work, and
nothing here creates, edits or even names a role.

The four inputs are read differently on purpose:

methodology
    The one input that names skills outright. Every ``skills:`` entry of the
    methodology — the top-level list and each role's own — is a required
    skill verbatim, because a methodology that declares a role declares the
    work that role does. Its ``domain`` and ``tags`` additionally go through
    the keyword rules, since they describe the domain in prose.
tags
    The project's own tags, through the keyword rules of
    :class:`DomainAnalysisConfig`.
sources
    By kind, not by name: a tracker or a chat needs someone who can turn a
    report into a requirement, a log needs someone who can read one. What a
    source *contains* is not known at ``init`` — only that it is connected.
modules
    The Modules aspect describes the system as it is now, so its titles, text
    and tags go through the same keyword rules, and a non-empty Modules aspect
    by itself asks for the baseline skill that keeps that model current.

Normalisation is the output's other half: ``"System Analyst"``,
``"system-analyst"`` and ``" system_analyst "`` are one skill
(:func:`~src.delegation.role_spec.normalise_skill`, shared with the composer
so a required skill and a catalog entry are named alike, and re-exported
here), each skill appears once, and a skill asked for by
three inputs is one requirement carrying three origins rather than three
requirements. :attr:`RequiredSkillsProfile.vector` hands the result straight
to :func:`~src.delegation.role_vector.compute_missing_skills`, which is how
the same profile also answers the coverage-gap question at ``select``.

Empty in, empty out: a project that says nothing about its domain requires no
skills, and a partial input is read for what it holds rather than refused.

Pure: no catalog lookup, no registry, no journal, no IO and no owner prompt —
the operation needs no confirmation, and the justification every decision is
journalled with is carried on the profile itself
(:attr:`SkillRequirement.rationale`).


"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, field_validator

from src.delegation.role_spec import normalise_skill
from src.delegation.role_vector import SkillVector
from src.tracing import implements, implements_module

implements_module("COM-080")


if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.config.methodology import Methodology

__all__ = [
    "DEFAULT_DOMAIN_ANALYSIS_CONFIG",
    "DEFAULT_MODULE_BASELINE_SKILLS",
    "DEFAULT_SOURCE_SKILLS",
    "DEFAULT_TAG_RULES",
    "ConnectedSource",
    "DomainAnalysisConfig",
    "DomainAnalysisRequest",
    "DomainAnalysisService",
    "DomainSkillRule",
    "ModuleSummary",
    "RequiredSkillsProfile",
    "SkillOrigin",
    "SkillRequirement",
    "SourceKind",
    "analyze_domain",
    "normalise_skill",
]

_WORD_SPLIT = re.compile(r"[^0-9a-z\u0430-\u044f\u0451]+", re.IGNORECASE)


def _normalise_text(text: str) -> str:
    """Return ``text`` as single-spaced lower-case words, padded with spaces.

    The padding is what makes a keyword match whole words: ``" ci "`` is in
    ``" ci cd pipeline "`` but not in ``" specific "``.
    """
    words = [word for word in _WORD_SPLIT.split(text.lower()) if word]
    return f" {' '.join(words)} " if words else ""


class SkillOrigin(StrEnum):
    """Which of COM-080's four inputs asked for a skill."""

    #: The selected methodology — its ``skills:`` lists, domain and tags.
    METHODOLOGY = "methodology"
    #: The project's own tags.
    TAGS = "tags"
    #: A connected source, by its kind.
    SOURCES = "sources"
    #: The content of the Modules aspect.
    MODULES = "modules"


#: The order the inputs are read in, which is also the order requirements come
#: back in — the analysis is deterministic, so two identical requests always
#: produce the same profile and the same justification.
ORIGIN_ORDER: tuple[SkillOrigin, ...] = (
    SkillOrigin.METHODOLOGY,
    SkillOrigin.TAGS,
    SkillOrigin.SOURCES,
    SkillOrigin.MODULES,
)


class SourceKind(StrEnum):
    """What kind of thing a connected source is.

    Mirrors the channel taxonomy (``chat | tracker | log``) and adds the two
    non-channel sources a project connects at ``init``: documents and code.
    """

    CHAT = "chat"
    TRACKER = "tracker"
    LOG = "log"
    DOCUMENT = "document"
    CODE = "code"
    #: A source whose kind is not one of the above; contributes no skill by
    #: itself, but its tags still go through the keyword rules.
    OTHER = "other"


@implements("COM-080")
class DomainSkillRule(BaseModel):
    """One keyword rule: the words that fire it and the skills it asks for.

    Rules are data, not code, so a project may replace them wholesale through
    :class:`DomainAnalysisConfig` without touching the analysis. The
    ``rationale`` is the prose half of the justification; the matched keyword
    is added to it by the service, so a decision read back from the journal
    says which word it fired on.


    """

    model_config = ConfigDict(frozen=True)

    #: The words that fire the rule, matched whole against the input text.
    keywords: tuple[str, ...]
    #: The skills the rule asks for, in the order they are recorded.
    skills: tuple[str, ...]
    rationale: str

    @field_validator("keywords", "skills")
    @classmethod
    def _non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        items = tuple(item.strip() for item in value if item.strip())
        if not items:
            raise ValueError("a rule needs both keywords and skills")
        return items

    def matches(self, text: str) -> str:
        """Return the first keyword of the rule found in ``text``, or ``""``.

        ``text`` is expected already normalised by :func:`_normalise_text`.
        """
        for keyword in self.keywords:
            normalised = _normalise_text(keyword)
            if normalised and normalised in text:
                return keyword
        return ""


#: The keyword rules used when a caller passes none. Deliberately small: each
#: rule names a kind of work the domain implies, not a technology.
DEFAULT_TAG_RULES: tuple[DomainSkillRule, ...] = (
    DomainSkillRule(
        keywords=(
            "ui",
            "ux",
            "frontend",
            "web",
            "mobile",
            "\u0438\u043d\u0442\u0435\u0440\u0444\u0435\u0439\u0441",
        ),
        skills=("ui_navigator",),
        rationale="the domain names a user interface",
    ),
    DomainSkillRule(
        keywords=("metrics", "analytics", "kpi", "dashboard", "reporting"),
        skills=("metrics_linker",),
        rationale="the domain is measured and reported on",
    ),
    DomainSkillRule(
        keywords=("devops", "infrastructure", "ci", "cd", "deployment", "kubernetes"),
        skills=("devops",),
        rationale="the domain covers how the system is built and run",
    ),
    DomainSkillRule(
        keywords=("api", "integration", "protocol", "sdk"),
        skills=("api_extractor",),
        rationale="the domain exposes or consumes interfaces",
    ),
    DomainSkillRule(
        keywords=("legacy", "migration", "brownfield", "reengineering"),
        skills=("reengineer", "structure_analyzer"),
        rationale="the domain has an existing system to recover the model from",
    ),
    DomainSkillRule(
        keywords=("scenario", "process", "workflow", "bpmn"),
        skills=("scenario_decomposer",),
        rationale="the domain is described as processes to decompose",
    ),
    DomainSkillRule(
        keywords=("compliance", "regulation", "audit", "security"),
        skills=("traceability_checker",),
        rationale="the domain has to be traceable to its rules",
    ),
)

#: What each kind of connected source asks for. A tracker and a chat both need
#: someone who turns a report into a requirement; a log needs someone who can
#: read one.
DEFAULT_SOURCE_SKILLS: dict[SourceKind, tuple[str, ...]] = {
    SourceKind.CHAT: ("bug_ingestor",),
    SourceKind.TRACKER: ("bug_ingestor",),
    SourceKind.LOG: ("log_analyzer",),
    SourceKind.DOCUMENT: ("system_analyst",),
    SourceKind.CODE: ("structure_analyzer",),
    SourceKind.OTHER: (),
}

#: What a non-empty Modules aspect asks for whatever it says: somebody has to
#: keep that model matching the system as it is now.
DEFAULT_MODULE_BASELINE_SKILLS: tuple[str, ...] = ("system_analyst",)


@implements("COM-080")
class DomainAnalysisConfig(BaseModel):
    """The rules the analysis is run with — configuration, not constants."""

    model_config = ConfigDict(frozen=True)

    #: Applied to the project tags, the methodology's domain and tags, and the
    #: Modules aspect content.
    tag_rules: tuple[DomainSkillRule, ...] = DEFAULT_TAG_RULES
    #: What each kind of connected source asks for. A kind missing from the
    #: mapping asks for nothing.
    source_skills: dict[SourceKind, tuple[str, ...]] = DEFAULT_SOURCE_SKILLS
    #: Asked for by any non-empty Modules aspect.
    module_baseline_skills: tuple[str, ...] = DEFAULT_MODULE_BASELINE_SKILLS


#: The rules used when a caller passes none.
DEFAULT_DOMAIN_ANALYSIS_CONFIG = DomainAnalysisConfig()


@implements("COM-080")
class ConnectedSource(BaseModel):
    """A source connected to the project, as the analysis sees it at ``init``.

    Only the kind and the tags are read: at ``init`` a source is connected but
    not yet ingested, so its content cannot be part of the analysis.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    kind: SourceKind = SourceKind.OTHER
    tags: tuple[str, ...] = ()

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a connected source needs a name")
        return stripped


@implements("COM-080")
class ModuleSummary(BaseModel):
    """One element of the Modules aspect, flattened to the text of its domain."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str = ""
    text: str = ""
    tags: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _identified(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a module summary needs the id of its element")
        return stripped

    @property
    def domain_text(self) -> str:
        """Everything the module says about the domain, as one string."""
        return " ".join((self.title, self.text, *self.tags))


@implements("COM-080")
class DomainAnalysisRequest(BaseModel):
    """COM-080's four inputs, each of which may be absent.

    Built by the caller from whatever ``init`` has at hand;
    :meth:`from_methodology` does the methodology half, which is the only
    input with a model of its own.


    """

    model_config = ConfigDict(frozen=True)

    #: The name of the selected methodology, carried for the justification.
    methodology_name: str = ""
    #: Every ``skills:`` entry of the methodology — the top-level list and
    #: each role's own — in declaration order.
    methodology_skills: tuple[str, ...] = ()
    #: The methodology's ``domain`` and ``tags``, read as prose.
    methodology_domain_text: str = ""
    #: The project's own tags.
    project_tags: tuple[str, ...] = ()
    sources: tuple[ConnectedSource, ...] = ()
    #: The content of the Modules aspect.
    modules: tuple[ModuleSummary, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Whether the project said nothing at all about its domain."""
        return not (
            self.methodology_skills
            or self.methodology_domain_text.strip()
            or self.project_tags
            or self.sources
            or self.modules
        )

    @classmethod
    @implements("COM-080")
    def from_methodology(
        cls,
        methodology: Methodology | None,
        *,
        project_tags: tuple[str, ...] = (),
        sources: tuple[ConnectedSource, ...] = (),
        modules: tuple[ModuleSummary, ...] = (),
    ) -> DomainAnalysisRequest:
        """Build a request around the selected methodology, if there is one.

        Role skills follow the top-level list, and both keep declaration
        order; ``None`` means the project has no methodology yet, which is a
        partial input rather than an error.


        """
        if methodology is None:
            return cls(project_tags=project_tags, sources=sources, modules=modules)

        skills: list[str] = list(methodology.skills)
        for role in methodology.roles:
            skills.extend(role.skills)

        return cls(
            methodology_name=methodology.name,
            methodology_skills=tuple(skills),
            methodology_domain_text=" ".join(
                (methodology.domain, *methodology.tags)
            ).strip(),
            project_tags=project_tags,
            sources=sources,
            modules=modules,
        )


@implements("COM-080")
class SkillRequirement(BaseModel):
    """One required skill, with every input that asked for it and why.

    A skill asked for by three inputs is one requirement with three origins,
    never three requirements — that is what makes the profile normalised.


    """

    model_config = ConfigDict(frozen=True)

    #: The canonical skill name, as :func:`normalise_skill` returns it.
    skill: str
    #: Which inputs asked for it, in the order they were read.
    origins: tuple[SkillOrigin, ...]
    #: One line per piece of evidence — the journal's «justification».
    rationale: tuple[str, ...]

    @property
    def justification(self) -> str:
        """The requirement as one line, evidence and all."""
        return f"{self.skill}: " + "; ".join(self.rationale)


@implements("COM-080")
class RequiredSkillsProfile(BaseModel):
    """The normalised profile: what the starting team has to cover."""

    model_config = ConfigDict(frozen=True)

    requirements: tuple[SkillRequirement, ...] = ()
    #: Which of the four inputs the request actually carried, in read order.
    inputs_read: tuple[SkillOrigin, ...] = ()

    @property
    def skills(self) -> tuple[str, ...]:
        """The required skills, distinct and in discovery order."""
        return tuple(item.skill for item in self.requirements)

    @property
    def vector(self) -> SkillVector:
        """The profile as a skill vector, ready for the composer's gap sizing."""
        return SkillVector(skills=self.skills)

    @property
    def is_empty(self) -> bool:
        """Whether nothing in the project's domain asked for a skill."""
        return not self.requirements

    def origins_of(self, skill: str) -> tuple[SkillOrigin, ...]:
        """Which inputs asked for ``skill``; empty when it is not required."""
        canonical = normalise_skill(skill)
        for item in self.requirements:
            if item.skill == canonical:
                return item.origins
        return ()

    def justification(self) -> str:
        """The whole profile as prose, one required skill per line.

        This is what the decision is journalled with — the requirement asks
        for a justification beside every decision, and an empty profile says
        so rather than saying nothing.
        """
        if not self.requirements:
            return "no required skills: the project's domain description is empty"
        return "\n".join(item.justification for item in self.requirements)


@implements("COM-080")
class DomainAnalysisService:
    """The callable service COM-080's analysis is exposed as.

    Stateless and pure: one :class:`DomainAnalysisRequest` in, one
    :class:`RequiredSkillsProfile` out, with the rules of
    :class:`DomainAnalysisConfig` in between. Instances are callable, so the
    service can be passed around as a plain function.


    """

    def __init__(
        self, config: DomainAnalysisConfig = DEFAULT_DOMAIN_ANALYSIS_CONFIG
    ) -> None:
        self.config = config

    def __call__(self, request: DomainAnalysisRequest) -> RequiredSkillsProfile:
        return self.analyze(request)

    @implements("COM-080")
    def analyze(self, request: DomainAnalysisRequest) -> RequiredSkillsProfile:
        """Turn the four inputs into one normalised required-skills profile.

        The inputs are read in :data:`ORIGIN_ORDER`, so the profile and its
        justification are deterministic for a given request.


        """
        collector = _Collector()

        self._read_methodology(request, collector)
        self._read_tags(request, collector)
        self._read_sources(request, collector)
        self._read_modules(request, collector)

        return RequiredSkillsProfile(
            requirements=collector.requirements(),
            inputs_read=self._inputs_read(request),
        )

    # ── the four inputs ────────────────────────────────────────────────

    def _read_methodology(
        self, request: DomainAnalysisRequest, collector: _Collector
    ) -> None:
        """Declared skills verbatim, domain and tags through the rules."""
        named = request.methodology_name or "the methodology"
        for skill in request.methodology_skills:
            collector.add(
                skill,
                SkillOrigin.METHODOLOGY,
                f"declared by {named}",
            )
        self._apply_rules(
            request.methodology_domain_text,
            SkillOrigin.METHODOLOGY,
            f"{named}'s domain",
            collector,
        )

    def _read_tags(self, request: DomainAnalysisRequest, collector: _Collector) -> None:
        for tag in request.project_tags:
            self._apply_rules(tag, SkillOrigin.TAGS, f"project tag {tag!r}", collector)

    def _read_sources(
        self, request: DomainAnalysisRequest, collector: _Collector
    ) -> None:
        for source in request.sources:
            for skill in self.config.source_skills.get(source.kind, ()):
                collector.add(
                    skill,
                    SkillOrigin.SOURCES,
                    f"connected {source.kind.value} source {source.name!r}",
                )
            for tag in source.tags:
                self._apply_rules(
                    tag,
                    SkillOrigin.SOURCES,
                    f"tag {tag!r} of source {source.name!r}",
                    collector,
                )

    def _read_modules(
        self, request: DomainAnalysisRequest, collector: _Collector
    ) -> None:
        if not request.modules:
            return
        for skill in self.config.module_baseline_skills:
            collector.add(
                skill,
                SkillOrigin.MODULES,
                f"the Modules aspect holds {len(request.modules)} element(s)",
            )
        for module in request.modules:
            self._apply_rules(
                module.domain_text,
                SkillOrigin.MODULES,
                f"module {module.id}",
                collector,
            )

    # ── shared machinery ───────────────────────────────────────────────

    def _apply_rules(
        self,
        text: str,
        origin: SkillOrigin,
        where: str,
        collector: _Collector,
    ) -> None:
        """Fire every keyword rule that matches ``text``."""
        normalised = _normalise_text(text)
        if not normalised:
            return
        for rule in self.config.tag_rules:
            keyword = rule.matches(normalised)
            if not keyword:
                continue
            for skill in rule.skills:
                collector.add(
                    skill,
                    origin,
                    f"{where} matched {keyword!r} — {rule.rationale}",
                )

    @staticmethod
    def _inputs_read(request: DomainAnalysisRequest) -> tuple[SkillOrigin, ...]:
        """Which inputs the request carried anything in, in read order."""
        present = {
            SkillOrigin.METHODOLOGY: bool(
                request.methodology_skills or request.methodology_domain_text.strip()
            ),
            SkillOrigin.TAGS: bool(request.project_tags),
            SkillOrigin.SOURCES: bool(request.sources),
            SkillOrigin.MODULES: bool(request.modules),
        }
        return tuple(origin for origin in ORIGIN_ORDER if present[origin])


class _Collector:
    """Accumulates requirements in discovery order, merging repeats."""

    def __init__(self) -> None:
        self._origins: dict[str, list[SkillOrigin]] = {}
        self._rationale: dict[str, list[str]] = {}

    def add(self, skill: str, origin: SkillOrigin, rationale: str) -> None:
        canonical = normalise_skill(skill)
        if not canonical:
            return
        origins = self._origins.setdefault(canonical, [])
        if origin not in origins:
            origins.append(origin)
        reasons = self._rationale.setdefault(canonical, [])
        if rationale not in reasons:
            reasons.append(rationale)

    def requirements(self) -> tuple[SkillRequirement, ...]:
        return tuple(
            SkillRequirement(
                skill=skill,
                origins=tuple(origins),
                rationale=tuple(self._rationale[skill]),
            )
            for skill, origins in self._origins.items()
        )


@implements("COM-080")
def analyze_domain(
    request: DomainAnalysisRequest,
    *,
    config: DomainAnalysisConfig = DEFAULT_DOMAIN_ANALYSIS_CONFIG,
) -> RequiredSkillsProfile:
    """Run the domain analysis with ``config`` — the service as a function."""
    return DomainAnalysisService(config).analyze(request)
