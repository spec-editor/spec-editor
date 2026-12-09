"""The two numbers a performer is chosen on, and the rule they decide.

COM-107 states the choice of a performer as arithmetic rather than as a
search: «when choosing a performer two quantities are computed: coverage (what share of the
required skills the role has) and proximity (distance in the SOUL ×
skills space). If a role exists with coverage not below the threshold and the minimal
distance, it is reused.» This module is those two quantities and
that rule, and nothing else.

**Coverage** (:func:`skill_coverage`) is the share of the requirement a role
already holds. It is a share of the *weight*, not of the count, whenever the
caller passes COM-107's own
:class:`~src.delegation.required_vector.RequiredSkillVector`: that vector says
how the requirement is distributed over skills, so a role missing the skill the
acceptance criteria asked for loses more coverage than one missing the skill
the domain merely suggested. A plain
:class:`~src.delegation.role_vector.SkillVector` or a list of names weighs
every skill the same, which is the same formula with equal weights.

**Proximity** (:attr:`RoleMatch.distance`) is the distance between the
requirement and the role in the SOUL × skills space. The whole space is only
measurable by a caller that holds the roles' SOUL cores — it builds the
vectors over one :class:`~src.delegation.role_index.SkillSpace` and measures
them with :func:`~src.delegation.role_index.vector_distance` — so the distance
may be handed in per role, and the metric it was measured under travels with
the number (:class:`~src.delegation.role_composer.ProximityMetric`), exactly as
it does on COM-108's decision. A caller that hands in nothing gets the skill
axis alone, as the Jaccard distance of
:func:`~src.delegation.role_space.skill_distance`.

**The rule** (:func:`select_performer`) is then one line: of the roles whose
coverage reaches :attr:`PerformerMatchConfig.min_coverage`, the one at the
smallest distance is reused; ties are broken by coverage and then by name, so
the same requirement over the same tree always reuses the same role and the
record of the choice is reproducible. When no role reaches the threshold the
answer is no role at all — :attr:`PerformerSelection.match` is ``None`` and the
uncovered gap is closed one of COM-107's other two ways, which belongs to the
caller.

The threshold is configuration, never a constant:
:func:`load_performer_match_config` reads it from the
``delegation.performer_match`` section of the project's ``local.yaml`` beside
COM-109's thresholds, and :data:`DEFAULT_PERFORMER_MATCH_CONFIG` is what an
absent file or an absent section leaves in force. A section that *is* present
is validated rather than patched: an unknown key or a threshold outside
``[0, 1]`` raises :class:`PerformerMatchConfigError`, because a threshold
nobody applied is the difference between reusing a role that fits and
composing a second one beside it.

Pure: the roles are data the caller passes in, no record is written and no
journal line appended. Recording the coverage and the distance on the
selection is :mod:`src.delegation.role_selection`'s.


"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.config.unknown_fields import skip_unknown_fields
from src.delegation.required_vector import RequiredSkillVector
from src.delegation.role_composer import ProximityMetric
from src.delegation.role_space import skill_distance
from src.delegation.role_spec import normalise_skill
from src.delegation.role_vector import RoleVector, SkillVector
from src.tracing import implements, implements_module

implements_module("COM-107")


__all__ = [
    "CONFIG_FILE_NAME",
    "CONFIG_KEY",
    "CONFIG_SECTION",
    "DEFAULT_PERFORMER_MATCH_CONFIG",
    "PerformerMatchConfig",
    "PerformerMatchConfigError",
    "PerformerSelection",
    "RoleMatch",
    "load_performer_match_config",
    "measure_match",
    "performer_match_config",
    "rank_matches",
    "select_performer",
    "skill_coverage",
]

#: Where the threshold lives: the ``performer_match`` key of the
#: ``delegation`` section of the project's ``local.yaml``.
CONFIG_SECTION = "delegation"
CONFIG_KEY = "performer_match"
CONFIG_FILE_NAME = "local.yaml"

#: Digits coverage and distance are rounded to, for the reason every other
#: number of the space is rounded: both are compared against a threshold and
#: against each other, so a role holding exactly three quarters of the
#: requirement must come out at 0.75 rather than at the noise below it.
_PRECISION = 12

#: The name the requirement is measured from, since a point needs one.
_REQUIRED_POINT = "required"


class PerformerMatchConfigError(ValueError):
    """The ``delegation.performer_match`` section is present and unusable."""


@implements("COM-107")
class PerformerMatchConfig(BaseModel):
    """The configurable threshold of COM-107's reuse rule.

    One number: the coverage a role has to reach before it may be reused at
    all. The bound is inclusive — «coverage not below the threshold» — so a role holding
    exactly the threshold's share of the requirement is reused.

    The default asks a role to already hold three quarters of what the work
    needs. Lower it and a broad generalist takes work it only partly fits;
    raise it to ``1.0`` and only a role covering the requirement outright is
    ever reused, and every partial fit becomes a new point in the space.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The smallest coverage a role may be reused at, inclusive.
    min_coverage: float = Field(default=0.75, ge=0.0, le=1.0)


#: The threshold in force when no section configures it.
DEFAULT_PERFORMER_MATCH_CONFIG = PerformerMatchConfig()


def _required_weights(
    required: RequiredSkillVector | SkillVector | Sequence[str],
) -> tuple[tuple[str, float], ...]:
    """The requirement as ``(skill, weight)`` pairs, canonical and deduplicated.

    COM-107's weighted vector keeps its weights; anything else weighs every
    skill the same, which is the same formula with equal terms. A skill named
    twice is one skill whose weights are summed, so no requirement can inflate
    its own coverage by repeating itself.
    """
    if isinstance(required, RequiredSkillVector):
        pairs = [(entry.skill, entry.weight) for entry in required.entries]
    elif isinstance(required, SkillVector):
        pairs = [(skill, 1.0) for skill in required.skills]
    else:
        pairs = [(skill, 1.0) for skill in required]

    weights: dict[str, float] = {}
    for name, weight in pairs:
        canonical = normalise_skill(name)
        if canonical:
            weights[canonical] = weights.get(canonical, 0.0) + weight
    return tuple(weights.items())


@implements("COM-107")
def skill_coverage(
    required: RequiredSkillVector | SkillVector | Sequence[str],
    role: RoleVector | SkillVector | Sequence[str],
) -> float:
    """The share of the requirement ``role`` already holds, in ``[0, 1]``.

    The weighted share when the requirement carries weights, the plain share of
    the skill count otherwise. A requirement nothing is asked of has nothing to
    cover and scores 0.0: the rule has no requirement to reuse a role for, and
    a vacuous 1.0 would hand the first role in the tree any work at all.

    Pure, and a function of the skill axis alone — the role's SOUL core answers
    the *other* question, how far away it sits.


    """
    weights = _required_weights(required)
    total = sum(weight for _, weight in weights)
    if total <= 0.0:
        return 0.0
    held = _held_skills(role)
    covered = sum(weight for skill, weight in weights if skill in held)
    return round(min(1.0, max(0.0, covered / total)), _PRECISION)


def _held_skills(role: RoleVector | SkillVector | Sequence[str]) -> set[str]:
    """The skills a role holds, canonical."""
    if isinstance(role, RoleVector):
        names: Sequence[str] = role.skills.skills
    elif isinstance(role, SkillVector):
        names = role.skills
    else:
        names = tuple(role)
    return {name for name in (normalise_skill(item) for item in names) if name}


@implements("COM-107")
class RoleMatch(BaseModel):
    """One role measured against the requirement: its coverage and its distance.

    Both numbers travel together with the skills they were computed over, since
    this is what a selection record shows when it has to say why a role was
    reused — or why the one next to it was not.


    """

    model_config = ConfigDict(frozen=True)

    role: str
    #: The share of the requirement the role holds.
    coverage: float = Field(ge=0.0, le=1.0)
    #: How far the role sits from the requirement.
    distance: float = Field(ge=0.0, le=1.0)
    #: Which metric :attr:`distance` was measured under.
    metric: ProximityMetric = ProximityMetric.SKILL_JACCARD
    #: The required skills the role holds, in the requirement's order.
    held: tuple[str, ...] = ()
    #: The required skills it does not, in the same order.
    missing: tuple[str, ...] = ()

    @property
    def covers_all(self) -> bool:
        """Whether the role holds every required skill."""
        return not self.missing

    def reusable(
        self, config: PerformerMatchConfig = DEFAULT_PERFORMER_MATCH_CONFIG
    ) -> bool:
        """Whether the coverage reaches the threshold — the bound is inclusive."""
        return self.coverage >= config.min_coverage

    @property
    def rank_key(self) -> tuple[float, float, str]:
        """The order matches are ranked in: nearest, then best covered, then name.

        The distance decides, which is the rule itself; the other two only make
        it total, so that the same tree always answers with the same role.
        """
        return (self.distance, -self.coverage, self.role)


@implements("COM-107")
def measure_match(
    required: RequiredSkillVector | SkillVector | Sequence[str],
    role: RoleVector,
    *,
    distance: float | None = None,
) -> RoleMatch:
    """Measure ``role`` against ``required``: coverage and proximity.

    ``distance`` is COM-107's «distance in the space SOUL × skills» when
    the caller has measured the whole space — it holds the SOUL cores, this
    module does not — and the metric is recorded as
    :attr:`~src.delegation.role_composer.ProximityMetric.ROLE_SPACE`. Passing
    none measures the skill axis alone, as the Jaccard distance, and says so.


    """
    weights = _required_weights(required)
    held_by_role = _held_skills(role)
    if distance is None:
        measured = round(
            skill_distance(
                RoleVector(
                    name=_REQUIRED_POINT,
                    skills=SkillVector(skills=tuple(name for name, _ in weights)),
                ),
                role,
            ),
            _PRECISION,
        )
        metric = ProximityMetric.SKILL_JACCARD
    else:
        measured = round(min(1.0, max(0.0, distance)), _PRECISION)
        metric = ProximityMetric.ROLE_SPACE

    return RoleMatch(
        role=role.name,
        coverage=skill_coverage(required, role),
        distance=measured,
        metric=metric,
        held=tuple(name for name, _ in weights if name in held_by_role),
        missing=tuple(name for name, _ in weights if name not in held_by_role),
    )


@implements("COM-107")
def rank_matches(
    required: RequiredSkillVector | SkillVector | Sequence[str],
    roles: Sequence[RoleVector],
    *,
    distances: Mapping[str, float] | None = None,
) -> tuple[RoleMatch, ...]:
    """Every role measured against ``required``, nearest first.

    ``distances`` names the roles whose distance the caller measured over the
    whole space, by role name; a role it does not name is measured on the skill
    axis, so a caller with cores for some roles only still gets one ranking.


    """
    measured = distances or {}
    matches = [
        measure_match(required, role, distance=measured.get(normalise_skill(role.name)))
        for role in roles
    ]
    return tuple(sorted(matches, key=lambda item: item.rank_key))


@implements("COM-107")
class PerformerSelection(BaseModel):
    """Whether a role is reused, which one, and on which two numbers.

    :attr:`match` is the reused role — ``None`` when no role reached the
    threshold, which is the case COM-107 closes with a new point or with a
    skill fetched for an existing one. :attr:`considered` keeps every role that
    was measured, ranked, so the record of the choice shows the runner-up and
    its numbers rather than only the winner.


    """

    model_config = ConfigDict(frozen=True)

    #: The role the rule reuses; ``None`` when none is above the threshold.
    match: RoleMatch | None = None
    #: The coverage threshold the decision was taken under.
    threshold: float = Field(ge=0.0, le=1.0)
    #: Every measured role, nearest first.
    considered: tuple[RoleMatch, ...] = ()
    #: The decision in one line, always naming the two numbers it rests on.
    reason: str

    @property
    def reused(self) -> bool:
        """Whether the rule found a role to reuse at all."""
        return self.match is not None

    @property
    def role(self) -> str:
        """The reused role's name, or the empty string when there is none."""
        return "" if self.match is None else self.match.role


@implements("COM-107")
def select_performer(
    required: RequiredSkillVector | SkillVector | Sequence[str],
    roles: Sequence[RoleVector],
    *,
    distances: Mapping[str, float] | None = None,
    config: PerformerMatchConfig = DEFAULT_PERFORMER_MATCH_CONFIG,
) -> PerformerSelection:
    """COM-107's reuse rule: the nearest role whose coverage reaches the threshold.

    The threshold filters, the distance chooses: a role covering the whole
    requirement does not win against a closer one that also clears the
    threshold, because both can do the work and the nearer role is the one the
    space already has for it. An empty ``roles`` and a tree in which nothing
    clears the threshold answer the same way — no match — and the reason says
    which of the two it was.

    Pure: the roles are data, nothing is written, and the caller decides what
    to do with a requirement no role was found for.


    """
    if not _required_weights(required):
        raise ValueError(
            "the reuse rule needs the competences the work requires: coverage "
            "cannot be computed against an empty required vector"
        )

    ranked = rank_matches(required, roles, distances=distances)
    reusable = [item for item in ranked if item.reusable(config)]
    threshold = config.min_coverage

    if reusable:
        best = reusable[0]
        return PerformerSelection(
            match=best,
            threshold=threshold,
            considered=ranked,
            reason=(
                f"role {best.role!r} covers {best.coverage:.2f} of the required "
                f"competences (threshold {threshold:.2f}) at distance "
                f"{best.distance:.2f} ({best.metric}) — the nearest role above "
                "the threshold, so it is reused"
            ),
        )

    if not ranked:
        return PerformerSelection(
            threshold=threshold,
            reason=(
                "no role was measured against the requirement, so none can be "
                f"reused at coverage {threshold:.2f} or above"
            ),
        )

    closest = max(ranked, key=lambda item: (item.coverage, -item.distance))
    return PerformerSelection(
        threshold=threshold,
        considered=ranked,
        reason=(
            f"no role reaches the coverage threshold of {threshold:.2f}: the best "
            f"covered is {closest.role!r} at {closest.coverage:.2f}, missing "
            f"[{', '.join(closest.missing)}]"
        ),
    )


@implements("COM-107")
def performer_match_config(values: Mapping[str, Any]) -> PerformerMatchConfig:
    """Validate a raw ``performer_match`` mapping into a :class:`PerformerMatchConfig`.

    Every rejection of the model — an unknown key, a threshold outside
    ``[0, 1]``, a value that is not a number — comes back as one
    :class:`PerformerMatchConfigError` naming the section, because this is what
    a caller holding an already-parsed config shows the owner.


    """
    try:
        return PerformerMatchConfig(**dict(values))
    except ValidationError as error:
        raise PerformerMatchConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} is invalid: {error}"
        ) from error


@implements("COM-107")
def load_performer_match_config(
    project_path: str | Path | None = None,
) -> PerformerMatchConfig:
    """Read ``delegation.performer_match`` from the project's ``local.yaml``.

    An absent file or an absent section means the default threshold. A section
    that is there and unusable — unreadable YAML, something other than a
    mapping, a value the threshold refuses — raises
    :class:`PerformerMatchConfigError` instead of quietly falling back: a
    threshold the owner set and nobody applied decides which role the work goes
    to.


    """
    path = Path(project_path or Path.cwd()) / CONFIG_FILE_NAME
    if not path.exists():
        return PerformerMatchConfig()

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise PerformerMatchConfigError(f"{path} could not be read: {error}") from error

    if document is None:
        return PerformerMatchConfig()
    if not isinstance(document, Mapping):
        raise PerformerMatchConfigError(
            f"{path} is a mapping of sections, got {type(document).__name__}"
        )

    section = document.get(CONFIG_SECTION)
    if section is None:
        return PerformerMatchConfig()
    if not isinstance(section, Mapping):
        raise PerformerMatchConfigError(
            f"{CONFIG_SECTION!r} of {path} is a mapping, got {type(section).__name__}"
        )

    values = section.get(CONFIG_KEY)
    if values is None:
        return PerformerMatchConfig()
    if not isinstance(values, Mapping):
        raise PerformerMatchConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} of {path} is a mapping of thresholds, "
            f"got {type(values).__name__}"
        )

    # A key this section does not know is skipped and reported, not refused:
    # the file is read live by whichever build runs.
    values, _ = skip_unknown_fields(
        PerformerMatchConfig, values, file=path, prefix=f"{CONFIG_SECTION}.{CONFIG_KEY}"
    )
    return performer_match_config(values)
