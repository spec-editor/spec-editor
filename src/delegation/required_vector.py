"""The required skill vector of a task: what the work asks the performer for.

The selection of a performer starts before any role is looked at. A task
carries its own point on the skill axis of the SOUL × skills space, and this
module computes it — COM-107's «computes for the task the required vector of
skills, deriving it from the acceptance criteria, the touched modules and the subject
area».

Three sources of evidence, weighted differently because they say different
things. An acceptance criterion states what the work has to produce and is
read first (:attr:`RequiredVectorConfig.acceptance_weight`); the modules the
task touches say where it lands (:attr:`~RequiredVectorConfig.module_weight`);
the domain says what kind of work it is at all
(:attr:`~RequiredVectorConfig.domain_weight`). What turns any of them into a
skill id is the :class:`SkillLexicon` the caller passes: keyword rules read
over the criteria, module rules and domain rules matched by id.
:data:`DEFAULT_SKILL_LEXICON` is a starting set, not the truth — a project
with its own catalog passes its own lexicon.

The vector is a set of ``(skill id, weight)`` pairs
(:class:`RequiredSkill`), normalised so the weights sum to 1: the vector says
how the requirement is *distributed* over skills, so that two tasks with the
same shape and different amounts of evidence compare directly. Every entry
keeps the evidence it was built from, which is what a selection record shows
when it has to say why a skill was required at all.

Deterministic by construction, since the same task must always route to the
same role:

* every skill id goes through :func:`~src.delegation.role_spec.normalise_skill`,
  so ``"E2E Testing"`` and ``"e2e_testing"`` are one skill;
* a rule contributes at most once per criterion, so repeating a word inside
  one criterion does not inflate the weight;
* contributions are summed in sorted order and the normalised weight is
  rounded to :attr:`~RequiredVectorConfig.precision` digits, so the floats do
  not depend on the order the evidence arrived in;
* entries come out ordered by weight, ties broken by skill id.

What no evidence matched is not swallowed: :attr:`RequiredSkillVector.unmatched_modules`
and :attr:`~RequiredSkillVector.unmatched_domain` carry the gaps of the
lexicon back to the caller.

Pure: no catalog lookup, no embedding, no model call, no IO. Sizing the gap
against a role and deciding what to do about it stay where they are —
:mod:`src.delegation.role_vector` and :mod:`src.delegation.role_composer`.


"""

from __future__ import annotations

import re
from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.delegation.role_spec import normalise_skill
from src.delegation.role_vector import SkillVector
from src.tracing import implements, implements_module

implements_module("COM-107")


__all__ = [
    "DEFAULT_REQUIRED_VECTOR_CONFIG",
    "DEFAULT_SKILL_LEXICON",
    "EvidenceKind",
    "KeywordRule",
    "MatchRule",
    "RequiredSkill",
    "RequiredSkillVector",
    "RequiredVectorConfig",
    "SkillEvidence",
    "SkillLexicon",
    "TaskProfile",
    "compute_required_vector",
]

_WORDS = re.compile(r"\W+", re.UNICODE)


def _tokens(text: str) -> tuple[str, ...]:
    """The text as lower-case word tokens — the form both sides are matched in."""
    return tuple(word for word in _WORDS.split(text.lower()) if word)


def _contains(tokens: Sequence[str], phrase: Sequence[str]) -> bool:
    """Whether ``phrase`` appears in ``tokens`` as a contiguous run."""
    if not phrase or len(phrase) > len(tokens):
        return False
    span = len(phrase)
    return any(
        tuple(tokens[start : start + span]) == tuple(phrase)
        for start in range(len(tokens) - span + 1)
    )


def _key(value: str) -> str:
    """The canonical form a module id or a domain is matched under."""
    return "_".join(_tokens(value))


class EvidenceKind(StrEnum):
    """Which of COM-107's three sources put a skill into the vector."""

    #: An acceptance criterion of the task named the work.
    ACCEPTANCE_CRITERION = "acceptance_criterion"
    #: A module the task touches asked for the skill.
    MODULE = "module"
    #: The domain of the task asked for it.
    DOMAIN = "domain"


@implements("COM-107")
class SkillEvidence(BaseModel):
    """One reason a skill is in the vector, with what it contributed.

    Kept on the entry so the selection record can be read back: the skill, the
    source it came from and the raw weight that source added before
    normalisation.


    """

    model_config = ConfigDict(frozen=True)

    kind: EvidenceKind
    #: The criterion text, the module id or the domain, as it was given.
    source: str
    #: What this piece of evidence added to the raw weight of the skill.
    weight: float

    @property
    def sort_key(self) -> tuple[str, str, float]:
        """The order evidence is stored in, so the record is stable."""
        return (str(self.kind), self.source, self.weight)


@implements("COM-107")
class MatchRule(BaseModel):
    """A module id or a domain that evidences skills.

    ``key`` is matched canonically, so ``"MOD-015"``, ``"mod 015"`` and
    ``"mod_015"`` are the same module.


    """

    model_config = ConfigDict(frozen=True)

    key: str
    #: The skills this module or domain evidences, canonicalised.
    skills: tuple[str, ...] = ()
    #: How strongly it evidences them, multiplied by the weight of its kind.
    weight: float = Field(default=1.0, gt=0.0)

    @field_validator("key")
    @classmethod
    def _canonical_key(cls, value: str) -> str:
        key = _key(value)
        if not key:
            raise ValueError("a match rule needs the module id or domain it matches")
        return key

    @field_validator("skills")
    @classmethod
    def _canonical_skills(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        skills = (normalise_skill(item) for item in value)
        return tuple(dict.fromkeys(item for item in skills if item))


@implements("COM-107")
class KeywordRule(BaseModel):
    """Words in an acceptance criterion that evidence a skill.

    A rule fires at most once per criterion however many of its keywords the
    criterion holds: the criterion is the unit of evidence, not the word. A
    keyword of several words matches only as a contiguous run, so ``"unit
    test"`` does not fire on "unit of the test plan".


    """

    model_config = ConfigDict(frozen=True)

    skill: str
    #: The keywords, each of them one or more words.
    keywords: tuple[str, ...] = ()
    #: How strongly a hit evidences the skill, multiplied by the kind weight.
    weight: float = Field(default=1.0, gt=0.0)

    @field_validator("skill")
    @classmethod
    def _canonical_skill(cls, value: str) -> str:
        skill = normalise_skill(value)
        if not skill:
            raise ValueError("a keyword rule needs the skill it evidences")
        return skill

    @field_validator("keywords")
    @classmethod
    def _tokenised(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        keywords = (" ".join(_tokens(item)) for item in value)
        return tuple(dict.fromkeys(item for item in keywords if item))

    def matches(self, tokens: Sequence[str]) -> bool:
        """Whether any keyword of the rule appears in ``tokens``."""
        return any(_contains(tokens, keyword.split(" ")) for keyword in self.keywords)


@implements("COM-107")
class SkillLexicon(BaseModel):
    """The mapping from evidence to skill ids — the data half of the vector.

    Nothing here is inferred: a module or a domain the lexicon does not name
    contributes nothing, and the caller is told about it through
    :attr:`RequiredSkillVector.unmatched_modules` and
    :attr:`~RequiredSkillVector.unmatched_domain` rather than having a skill
    invented for it.


    """

    model_config = ConfigDict(frozen=True)

    keywords: tuple[KeywordRule, ...] = ()
    modules: tuple[MatchRule, ...] = ()
    domains: tuple[MatchRule, ...] = ()

    def module(self, key: str) -> MatchRule | None:
        """The rule for module ``key``, matched canonically; ``None`` if absent."""
        return _find(self.modules, key)

    def domain(self, key: str) -> MatchRule | None:
        """The rule for domain ``key``, matched canonically; ``None`` if absent."""
        return _find(self.domains, key)


def _find(rules: Sequence[MatchRule], key: str) -> MatchRule | None:
    canonical = _key(key)
    for rule in rules:
        if rule.key == canonical:
            return rule
    return None


#: A starting lexicon, deliberately small: the skills a delivery task of this
#: project is usually about. A project with its own catalog passes its own.
DEFAULT_SKILL_LEXICON = SkillLexicon(
    keywords=(
        KeywordRule(
            skill="testing",
            keywords=(
                "test",
                "tests",
                "pytest",
                "\u0442\u0435\u0441\u0442",
                "\u0442\u0435\u0441\u0442\u044b",
                "\u044e\u043d\u0438\u0442",
                "unit test",
            ),
        ),
        KeywordRule(
            skill="e2e_testing",
            keywords=(
                "e2e",
                "playwright",
                "screenshot",
                "\u0441\u043a\u0440\u0438\u043d\u0448\u043e\u0442",
                "\u0431\u0440\u0430\u0443\u0437\u0435\u0440",
            ),
        ),
        KeywordRule(
            skill="python",
            keywords=(
                "python",
                "\u043f\u0438\u0442\u043e\u043d",
                "\u043c\u043e\u0434\u0443\u043b\u044c",
                "module",
                "\u0441\u0435\u0440\u0432\u0438\u0441",
                "service",
            ),
            weight=0.5,
        ),
        KeywordRule(
            skill="frontend",
            keywords=(
                "ui",
                "react",
                "tsx",
                "\u043a\u043e\u043c\u043f\u043e\u043d\u0435\u043d\u0442 \u044d\u043a\u0440\u0430\u043d\u0430",
                "\u0432\u0451\u0440\u0441\u0442\u043a\u0430",
                "css",
            ),
        ),
        KeywordRule(
            skill="requirements_analysis",
            keywords=(
                "\u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u0435",
                "\u0442\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u044f",
                "\u043a\u0440\u0438\u0442\u0435\u0440\u0438\u0439 \u043f\u0440\u0438\u0451\u043c\u043a\u0438",
                "\u043a\u0440\u0438\u0442\u0435\u0440\u0438\u0438 \u043f\u0440\u0438\u0451\u043c\u043a\u0438",
                "requirement",
                "acceptance criteria",
            ),
        ),
        KeywordRule(
            skill="documentation",
            keywords=(
                "\u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442\u0430\u0446\u0438\u044f",
                "docs",
                "readme",
                "changelog",
            ),
        ),
        KeywordRule(
            skill="security_review",
            keywords=(
                "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d",
                "\u0441\u043a\u0430\u043d \u0431\u0435\u0437\u043e\u043f\u0430\u0441\u043d\u043e\u0441\u0442\u0438",
                "security",
                "quarantine",
            ),
        ),
    ),
    modules=(),
    domains=(
        MatchRule(key="delivery", skills=("python", "delivery_engine")),
        MatchRule(key="frontend", skills=("frontend", "e2e_testing")),
        MatchRule(key="requirements", skills=("requirements_analysis",)),
    ),
)


@implements("COM-107")
class RequiredVectorConfig(BaseModel):
    """How much each source of evidence weighs, and how weights are rounded.

    The order of the three defaults is the requirement's own reading: the
    acceptance criteria say what must be produced, the modules say where, the
    domain only says what kind of work it is.


    """

    model_config = ConfigDict(frozen=True)

    acceptance_weight: float = Field(default=1.0, gt=0.0)
    module_weight: float = Field(default=0.6, gt=0.0)
    domain_weight: float = Field(default=0.3, gt=0.0)
    #: Digits the normalised weight is rounded to — part of determinism, not
    #: of presentation: two equal tasks must produce equal floats.
    precision: int = Field(default=6, ge=1)

    def weight_of(self, kind: EvidenceKind) -> float:
        """The weight of one source of evidence."""
        if kind is EvidenceKind.ACCEPTANCE_CRITERION:
            return self.acceptance_weight
        if kind is EvidenceKind.MODULE:
            return self.module_weight
        return self.domain_weight


#: The weights used when a caller passes none.
DEFAULT_REQUIRED_VECTOR_CONFIG = RequiredVectorConfig()


@implements("COM-107")
class TaskProfile(BaseModel):
    """The three things about a task the vector is derived from."""

    model_config = ConfigDict(frozen=True)

    id: str = ""
    #: What "done" means for the task, in the order it was written.
    acceptance_criteria: tuple[str, ...] = ()
    #: The modules the task touches, by id.
    modules: tuple[str, ...] = ()
    #: The subject area of the task — one value, possibly empty.
    domain: str = ""

    @field_validator("acceptance_criteria", "modules")
    @classmethod
    def _distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        items = (item.strip() for item in value)
        return tuple(dict.fromkeys(item for item in items if item))

    @field_validator("domain")
    @classmethod
    def _stripped(cls, value: str) -> str:
        return value.strip()


@implements("COM-107")
class RequiredSkill(BaseModel):
    """One skill the task requires, with its share of the requirement.

    :attr:`weight` is the normalised number — the share of the whole vector —
    and :attr:`raw_weight` is what the evidence added before normalisation,
    kept because it is the only way to tell a small vector from a weakly
    evidenced one.


    """

    model_config = ConfigDict(frozen=True)

    skill: str
    weight: float = Field(ge=0.0)
    raw_weight: float = Field(ge=0.0)
    #: Why the skill is required, in stable order.
    evidence: tuple[SkillEvidence, ...] = ()

    @field_validator("skill")
    @classmethod
    def _canonical(cls, value: str) -> str:
        skill = normalise_skill(value)
        if not skill:
            raise ValueError("a required skill needs a name")
        return skill


@implements("COM-107")
class RequiredSkillVector(BaseModel):
    """The task's point on the skill axis: weighted skill ids, normalised.

    Entries are ordered by weight, ties broken by skill id, and the weights
    sum to 1 (up to the rounding of
    :attr:`RequiredVectorConfig.precision`) unless the vector is empty. The
    evidence the lexicon could not read is carried alongside rather than
    dropped.


    """

    model_config = ConfigDict(frozen=True)

    entries: tuple[RequiredSkill, ...] = ()
    #: Modules of the task no rule of the lexicon named.
    unmatched_modules: tuple[str, ...] = ()
    #: The domain of the task when no rule named it; empty otherwise.
    unmatched_domain: str = ""

    @property
    def skills(self) -> tuple[str, ...]:
        """The required skill ids, in the vector's own order."""
        return tuple(entry.skill for entry in self.entries)

    @property
    def is_empty(self) -> bool:
        """Whether no evidence produced a single skill."""
        return not self.entries

    @property
    def total_weight(self) -> float:
        """The sum of the normalised weights — 1.0, or 0.0 when empty."""
        return round(sum(sorted(entry.weight for entry in self.entries)), 12)

    def weight(self, skill: str) -> float:
        """The normalised weight of ``skill``; 0.0 when the task does not need it."""
        canonical = normalise_skill(skill)
        for entry in self.entries:
            if entry.skill == canonical:
                return entry.weight
        return 0.0

    def as_skill_vector(self) -> SkillVector:
        """The unweighted vector, for the gap sizing of COM-108."""
        return SkillVector(skills=self.skills)

    def __contains__(self, skill: str) -> bool:
        return normalise_skill(skill) in set(self.skills)


@implements("COM-107")
def compute_required_vector(
    task: TaskProfile,
    *,
    lexicon: SkillLexicon = DEFAULT_SKILL_LEXICON,
    config: RequiredVectorConfig = DEFAULT_REQUIRED_VECTOR_CONFIG,
) -> RequiredSkillVector:
    """Derive the required skill vector of ``task``.

    Reads the three sources in COM-107's order — acceptance criteria, then
    affected modules, then domain — collecting one :class:`SkillEvidence` per
    rule that fired, sums the contributions of each skill and normalises the
    sums to 1.

    Pure and deterministic: the result depends on ``task``, ``lexicon`` and
    ``config`` and on nothing else, and two profiles carrying the same
    evidence in a different order produce the same vector, floats included.


    """
    collected: dict[str, list[SkillEvidence]] = {}

    def record(skill: str, kind: EvidenceKind, source: str, weight: float) -> None:
        canonical = normalise_skill(skill)
        if not canonical or weight <= 0.0:
            return
        collected.setdefault(canonical, []).append(
            SkillEvidence(kind=kind, source=source, weight=weight)
        )

    for criterion in task.acceptance_criteria:
        tokens = _tokens(criterion)
        for rule in lexicon.keywords:
            if rule.matches(tokens):
                record(
                    rule.skill,
                    EvidenceKind.ACCEPTANCE_CRITERION,
                    criterion,
                    config.acceptance_weight * rule.weight,
                )

    unmatched_modules: list[str] = []
    for module in task.modules:
        module_rule = lexicon.module(module)
        if module_rule is None or not module_rule.skills:
            unmatched_modules.append(module)
            continue
        for skill in module_rule.skills:
            record(
                skill,
                EvidenceKind.MODULE,
                module,
                config.module_weight * module_rule.weight,
            )

    unmatched_domain = ""
    if task.domain:
        domain_rule = lexicon.domain(task.domain)
        if domain_rule is None or not domain_rule.skills:
            unmatched_domain = task.domain
        else:
            for skill in domain_rule.skills:
                record(
                    skill,
                    EvidenceKind.DOMAIN,
                    task.domain,
                    config.domain_weight * domain_rule.weight,
                )

    return RequiredSkillVector(
        entries=_normalise(collected, config),
        unmatched_modules=tuple(unmatched_modules),
        unmatched_domain=unmatched_domain,
    )


def _normalise(
    collected: dict[str, list[SkillEvidence]],
    config: RequiredVectorConfig,
) -> tuple[RequiredSkill, ...]:
    """Sum the evidence per skill and scale the sums to 1.

    Both sums are taken over sorted values, and the share is rounded, so the
    floats are a function of the multiset of contributions and not of the
    order they were collected in.
    """
    raw = {
        skill: round(sum(sorted(item.weight for item in evidence)), config.precision)
        for skill, evidence in collected.items()
    }
    total = sum(sorted(raw.values()))
    if total <= 0.0:
        return ()

    entries = [
        RequiredSkill(
            skill=skill,
            weight=round(weight / total, config.precision),
            raw_weight=weight,
            evidence=tuple(sorted(collected[skill], key=lambda item: item.sort_key)),
        )
        for skill, weight in raw.items()
    ]
    entries.sort(key=lambda entry: (-entry.weight, entry.skill))
    return tuple(entries)
