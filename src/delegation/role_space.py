"""The role space: three axes, one distance, and the thresholds read off it.

COM-108 gave a role two coordinates; COM-109 needs a *number* between two of
them, because both of its rules are stated as distances. Deduplication keeps
the space sparse — two roles closer than the merge threshold are one point,
not two — and the validator rule keeps it independent: a verifier whose
distance to the performer is under the independence threshold cannot take the
job, since a role that close checks its own work with its own eyes.

Three axes, because a role is three things:

* the **SOUL core** — :attr:`~src.delegation.role_vector.RoleVector.soul_core`,
  compared as an embedding when both sides carry one and as an identity
  otherwise (:func:`soul_distance`);
* the **model** — :attr:`~src.delegation.role_vector.RoleVector.model`, a
  discrete axis: the same model or another one (:func:`model_distance`);
* the **skill vector** — Jaccard distance over the skills the roles hold
  (:func:`skill_distance`).

:func:`distance` is their weighted mean, the weights normalised so the result
lands in ``[0, 1]`` whatever the caller configured — this is the «distribution of
axes» the space is measured under, and the per-axis numbers survive on
:class:`RoleDistance` because COM-109's independence rule asks not only how far
apart two roles are but *along which axis*: «a different core SOUL or a different
model», never skills alone. A verifier the rule refuses is refused twice
over, in prose and as an :class:`IndependenceViolation` — a
:class:`IndependenceCode`, the axes that failed to differ and the threshold
that was missed — so the assignment API, the delegation journal and the UI all
carry the same cause without parsing a sentence
(:mod:`src.delegation.validator_assignment`).

The properties the rules depend on hold by construction and are tested:
the distance is non-negative, symmetric, zero for two roles at the same point,
and bounded by 1. It measures coordinates, not names — two roles with
different names and the same three coordinates sit at distance 0, which is
exactly the duplicate the merge threshold is there to catch.

Both thresholds are configuration, never constants:
:func:`load_role_space_config` reads them from the ``delegation.role_space``
section of the project's ``local.yaml``, and :data:`DEFAULT_ROLE_SPACE_CONFIG`
is what an absent file or an absent section leaves in force. A section that
*is* present is validated rather than patched: an unknown key, a threshold
outside ``[0, 1]``, a non-numeric value or a merge threshold above the
independence threshold raises :class:`RoleSpaceConfigError`. A silently
defaulted threshold here would either merge two roles that must stay apart or
let a verifier grade its own performer, so a broken section is reported, not
survived.

Three axes and no fourth: COM-110's structural type is carried on the point
(:attr:`~src.delegation.role_vector.RoleVector.structural_type`) and read by
none of the three distances. It labels the graph drawn over the points, so two
roles that differ only in it sit at distance 0 and are the same point — the
type is what the graph's edges are about, not what the space measures. The
same exclusion holds on the way in: :func:`role_point` folds the SOUL core
from the role's identity alone (passed in, see
:attr:`~src.delegation.role_spec.RoleSpec.soul_core_source`) and builds the
skill vector from the role's skills alone.

Pure apart from that one read: no registry, no journal, no IO in the metric
itself. Acting on a verdict — merging the two records, redirecting the
references to the merged role, refusing the verifier assignment — belongs to
the caller.



"""

from __future__ import annotations

import math
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.config.unknown_fields import skip_unknown_fields
from src.delegation.role_spec import RoleSpec, normalise_skill
from src.delegation.role_vector import RoleVector, SkillVector
from src.tracing import implements, implements_module

implements_module("COM-109", "COM-110")


__all__ = [
    "CONFIG_FILE_NAME",
    "CONFIG_KEY",
    "CONFIG_SECTION",
    "DEFAULT_ROLE_SPACE_CONFIG",
    "IndependenceCode",
    "IndependenceVerdict",
    "IndependenceViolation",
    "RoleDistance",
    "RoleSpaceConfig",
    "RoleSpaceConfigError",
    "check_validator_independence",
    "distance",
    "load_role_space_config",
    "model_distance",
    "role_point",
    "role_space_config",
    "should_merge",
    "skill_distance",
    "soul_distance",
]

#: Where the thresholds live: the ``role_space`` key of the ``delegation``
#: section of the project's ``local.yaml``.
CONFIG_SECTION = "delegation"
CONFIG_KEY = "role_space"
CONFIG_FILE_NAME = "local.yaml"

#: Digits every distance is rounded to. Not presentation: the rules compare
#: the number against a threshold and against zero, so two roles at the same
#: point must be at exactly 0 rather than at the float noise of a cosine.
_PRECISION = 12


class RoleSpaceConfigError(ValueError):
    """The ``delegation.role_space`` section is present and unusable."""


@implements("COM-109")
class RoleSpaceConfig(BaseModel):
    """The thresholds of COM-109 and the weight of each axis.

    :attr:`merge_threshold` is the deduplication bound: two roles strictly
    closer than it are the same point and are merged.
    :attr:`independence_threshold` is the validator bound: a verifier at least
    that far from the performer may be assigned.

    The two are ordered — a merge threshold above the independence threshold
    would make every surviving pair of roles automatically independent and
    leave the validator rule with nothing to refuse — so a section that
    inverts them is rejected rather than applied.

    The three weights are relative: only their proportion matters, since
    :func:`distance` normalises them. Leaving one at ``0.0`` drops that axis
    from the distance; dropping all three is refused, because a space with no
    axes has no distances.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Below this distance two roles are one point and are merged.
    merge_threshold: float = Field(default=0.15, ge=0.0, le=1.0)
    #: Below this distance a role may not verify the performer's work.
    independence_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    #: How much the SOUL core counts, relative to the other two axes.
    soul_weight: float = Field(default=1.0, ge=0.0)
    #: How much running another model counts.
    model_weight: float = Field(default=1.0, ge=0.0)
    #: How much holding other skills counts.
    skill_weight: float = Field(default=1.0, ge=0.0)

    @model_validator(mode="after")
    def _usable(self) -> RoleSpaceConfig:
        if self.independence_threshold < self.merge_threshold:
            raise ValueError(
                f"independence_threshold ({self.independence_threshold}) must not be "
                f"below merge_threshold ({self.merge_threshold}): roles closer than "
                "the merge threshold are the same point, so an independence "
                "threshold under it can never refuse a verifier"
            )
        if self.total_weight <= 0.0:
            raise ValueError(
                "at least one of soul_weight, model_weight and skill_weight must "
                "be above zero: a space with no axes has no distances"
            )
        return self

    @property
    def total_weight(self) -> float:
        """The sum the three weights are normalised by."""
        return self.soul_weight + self.model_weight + self.skill_weight


#: The thresholds in force when no section configures them.
DEFAULT_ROLE_SPACE_CONFIG = RoleSpaceConfig()


@implements("COM-109")
class RoleDistance(BaseModel):
    """The distance between two roles, kept per axis as well as in total.

    :attr:`total` is the weighted mean the thresholds are compared against;
    the three axis numbers are kept because COM-109's independence rule reads
    them separately — the difference that makes a verifier independent has to
    be another SOUL core or another model, not another set of skills.


    """

    model_config = ConfigDict(frozen=True)

    #: The roles compared, in the order they were given.
    left: str = ""
    right: str = ""
    soul: float = Field(ge=0.0, le=1.0)
    model: float = Field(ge=0.0, le=1.0)
    skills: float = Field(ge=0.0, le=1.0)
    #: The weighted mean of the three, in ``[0, 1]``.
    total: float = Field(ge=0.0, le=1.0)
    #: The weights the mean was taken under.
    config: RoleSpaceConfig = DEFAULT_ROLE_SPACE_CONFIG

    @property
    def same_point(self) -> bool:
        """Whether the two roles sit at the very same point of the space."""
        return self.total == 0.0

    @property
    def axes(self) -> tuple[tuple[str, float], ...]:
        """The three axis distances by name, in axis order."""
        return (("soul", self.soul), ("model", self.model), ("skills", self.skills))

    @property
    def differing_axes(self) -> tuple[str, ...]:
        """The axes the two roles are apart on, in axis order."""
        return tuple(name for name, value in self.axes if value > 0.0)

    @property
    def shared_axes(self) -> tuple[str, ...]:
        """The axes the two roles coincide on, in axis order.

        The complement of :attr:`differing_axes`, and what a refused verifier
        assignment names: these are the coordinates that would have to move
        before the same pair could be assigned again.
        """
        return tuple(name for name, value in self.axes if value == 0.0)

    @property
    def differs_on_soul_or_model(self) -> bool:
        """Whether the roles differ on one of COM-109's two deciding axes."""
        return self.soul > 0.0 or self.model > 0.0


@implements("COM-109", "COM-110")
def role_point(role: RoleSpec, *, soul_core: tuple[float, ...] = ()) -> RoleVector:
    """The point of the space a stored :class:`RoleSpec` occupies.

    The skills and the model come off the record; the SOUL core is passed in,
    since :attr:`~src.delegation.role_spec.RoleSpec.identity` is prose and
    embedding it belongs to whoever holds the embedder — and what it embeds is
    that identity alone (:attr:`~src.delegation.role_spec.RoleSpec.soul_core_source`).

    The structural type comes off the record too, but as metadata rather than
    as a coordinate: the skill vector is built from
    :attr:`~src.delegation.role_spec.RoleSpec.skill_names` and nothing else, so
    a role's position in the graph neither moves it along the skill axis nor
    reaches the SOUL core the caller folded.



    """
    return RoleVector(
        name=role.name,
        skills=SkillVector(skills=role.skill_names),
        soul_core=soul_core,
        model=role.llm.model,
        structural_type=role.structural_type,
    )


@implements("COM-109")
def soul_distance(left: RoleVector, right: RoleVector) -> float:
    """The distance along the SOUL axis, in ``[0, 1]``.

    Two comparable embeddings are compared as directions — cosine distance
    scaled into ``[0, 1]``, so two cores pointing the same way are at 0
    whatever their magnitude. Anything else falls back to the identity of the
    coordinate: cores of different lengths come from different embedders and
    an empty core is not comparable to a filled one, so both count as another
    SOUL core rather than as an unknown. Conservative on purpose — the
    independence rule must not be satisfied by a missing embedding.


    """
    a, b = left.soul_core, right.soul_core
    if a and b and len(a) == len(b):
        return _cosine_distance(a, b)
    return 0.0 if a == b else 1.0


def _cosine_distance(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """``(1 - cos) / 2``: symmetric, in ``[0, 1]``, and 0 for one direction.

    Rounded to :data:`_PRECISION`, because the rules read the number against a
    threshold and against zero: a cosine of ``1 - 1e-16`` between two cores
    that are the same direction must come out as the 0 the merge rule expects,
    not as a distance nothing is ever equal to.
    """
    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0 if a == b else 1.0
    cosine = sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)
    return round(min(1.0, max(0.0, (1.0 - cosine) / 2.0)), _PRECISION)


@implements("COM-109")
def model_distance(left: RoleVector, right: RoleVector) -> float:
    """The distance along the model axis: 0 for the same model, 1 for another.

    A discrete axis — there is no "half another model". The names are
    canonicalised, so ``"Claude-Opus-5"`` and ``"claude_opus_5"`` are one
    model, and a role with no model configured differs from one that has it.


    """
    return 0.0 if normalise_skill(left.model) == normalise_skill(right.model) else 1.0


@implements("COM-109")
def skill_distance(left: RoleVector, right: RoleVector) -> float:
    """The Jaccard distance between the two skill vectors, in ``[0, 1]``.

    ``1 - |A ∩ B| / |A ∪ B|``: 0 when the roles hold the same skills, 1 when
    they share none. Two roles holding no skills at all are at 0 — they are
    equally empty, not infinitely far apart.


    """
    a = {normalise_skill(skill) for skill in left.skills.skills}
    b = {normalise_skill(skill) for skill in right.skills.skills}
    union = a | b
    if not union:
        return 0.0
    return 1.0 - len(a & b) / len(union)


@implements("COM-109")
def distance(
    role_a: RoleVector,
    role_b: RoleVector,
    *,
    config: RoleSpaceConfig = DEFAULT_ROLE_SPACE_CONFIG,
) -> RoleDistance:
    """The distance between two roles in the SOUL × model × skills space.

    The weighted mean of the three axis distances, each of them in ``[0, 1]``,
    under the weights of ``config`` normalised to sum to 1 — so the total is
    in ``[0, 1]`` too and can be compared against either threshold directly.

    Non-negative, symmetric, and 0 exactly when both roles sit at the same
    point; names take no part in it, which is what lets the merge threshold
    recognise a duplicate composed under a second name.

    Pure: no catalog, no registry, no IO.


    """
    soul = soul_distance(role_a, role_b)
    model = model_distance(role_a, role_b)
    skills = skill_distance(role_a, role_b)
    total = (
        config.soul_weight * soul
        + config.model_weight * model
        + config.skill_weight * skills
    ) / config.total_weight

    return RoleDistance(
        left=role_a.name,
        right=role_b.name,
        soul=soul,
        model=model,
        skills=skills,
        # Guard the float arithmetic against leaving the declared bound, and
        # round it for the same reason the axes are rounded.
        total=round(min(1.0, max(0.0, total)), _PRECISION),
        config=config,
    )


@implements("COM-109")
def should_merge(
    role_a: RoleVector,
    role_b: RoleVector,
    *,
    config: RoleSpaceConfig = DEFAULT_ROLE_SPACE_CONFIG,
) -> bool:
    """Whether the two roles are one point and must be deduplicated.

    The bound is strict: roles *closer than* ``merge_threshold`` merge, so a
    threshold of 0 merges only exact duplicates. Performing the merge — the
    union of the two skill sets, the references redirected to the surviving
    role — is the caller's, since it writes records.


    """
    return distance(role_a, role_b, config=config).total < config.merge_threshold


@implements("COM-109")
class IndependenceCode(StrEnum):
    """The machine-readable cause of a refused verifier assignment.

    Two causes, because COM-109 states two conditions: the verifier sits
    closer to the performer than ``independence_threshold``
    (:attr:`VALIDATOR_TOO_CLOSE`), or it is far enough by the weighted
    distance but shares both deciding axes with it
    (:attr:`VALIDATOR_SHARES_SOUL_AND_MODEL`). A caller branches on these
    rather than on the prose of the reason, which is why they are an
    enumeration and not an error message.


    """

    #: The distance to the performer is under the independence threshold.
    VALIDATOR_TOO_CLOSE = "validator_too_close"
    #: Same SOUL core and same model: no deciding axis differs at all.
    VALIDATOR_SHARES_SOUL_AND_MODEL = "validator_shares_soul_and_model"


@implements("COM-109")
class IndependenceViolation(BaseModel):
    """A refused verifier assignment, in the form a machine reads it.

    :attr:`code` is what a caller branches on, :attr:`axes` names the
    coordinates the refusal is about — the ones the two roles failed to differ
    on — and :attr:`threshold` with :attr:`measured` are the bound and the
    number that missed it. :attr:`message` is the same thing in words, so an
    API answer and a journal line say one thing rather than two.


    """

    model_config = ConfigDict(frozen=True)

    code: IndependenceCode
    #: The axes the rule was violated on, in axis order; empty when the two
    #: roles differ everywhere and are still closer than the threshold.
    axes: tuple[str, ...] = ()
    #: The independence threshold in force when the assignment was refused.
    threshold: float = Field(ge=0.0, le=1.0)
    #: The distance actually measured between the two roles.
    measured: float = Field(ge=0.0, le=1.0)
    #: The refusal in one line, naming the axis or the threshold it broke.
    message: str = ""


@implements("COM-109")
class IndependenceVerdict(BaseModel):
    """Whether a role may verify another's work, and why not when it may not.

    A refusal never comes bare: :attr:`reason` names the distance, the
    threshold it fell under or the axes the two roles failed to differ on, so
    the blocked assignment can be explained without recomputing anything, and
    :attr:`violation` carries the same refusal as a code, a set of axes and a
    threshold for the caller that has to act on it rather than print it.

    The two halves cannot disagree: a verdict is independent exactly when it
    carries no violation.


    """

    model_config = ConfigDict(frozen=True)

    independent: bool
    performer: str
    validator: str
    distance: RoleDistance
    #: Why the verifier was allowed, or the explicit cause of the block.
    reason: str
    #: The machine-readable refusal; ``None`` on an allowed assignment.
    violation: IndependenceViolation | None = None

    @model_validator(mode="after")
    def _refusal_is_explained(self) -> IndependenceVerdict:
        if self.independent is (self.violation is not None):
            raise ValueError(
                "an independence verdict carries a violation exactly when it is "
                f"not independent: independent={self.independent}, "
                f"violation={'set' if self.violation else 'unset'}"
            )
        return self

    @property
    def code(self) -> str:
        """The refusal's code, or the empty string on an allowed assignment."""
        return "" if self.violation is None else self.violation.code.value


@implements("COM-109")
def check_validator_independence(
    performer: RoleVector,
    validator: RoleVector,
    *,
    config: RoleSpaceConfig = DEFAULT_ROLE_SPACE_CONFIG,
) -> IndependenceVerdict:
    """Decide whether ``validator`` may verify ``performer``'s work.

    Two conditions, both of COM-109. The distance between the roles must reach
    ``independence_threshold``, and the roles must differ on one of the two
    deciding axes — another SOUL core or another model. Skills alone are not
    enough: a verifier running the same model with the same SOUL makes the
    same mistakes however differently stocked its skill vector is.

    The first failing condition is the one reported, and the verdict carries
    the distance it was taken on either way. A refusal is reported twice over:
    as the prose of :attr:`IndependenceVerdict.reason` and as the
    :class:`IndependenceViolation` a caller branches on.


    """
    apart = distance(performer, validator, config=config)

    if apart.total < config.independence_threshold:
        message = (
            f"validator {validator.name!r} is {apart.total:.2f} from performer "
            f"{performer.name!r}, under the independence threshold of "
            f"{config.independence_threshold:.2f}"
        )
        return IndependenceVerdict(
            independent=False,
            performer=performer.name,
            validator=validator.name,
            distance=apart,
            reason=message,
            violation=IndependenceViolation(
                code=IndependenceCode.VALIDATOR_TOO_CLOSE,
                axes=apart.shared_axes,
                threshold=config.independence_threshold,
                measured=apart.total,
                message=message,
            ),
        )

    if not apart.differs_on_soul_or_model:
        message = (
            f"validator {validator.name!r} shares both the SOUL core and the "
            f"model of performer {performer.name!r}: independence needs a "
            "difference on one of those axes, skills alone do not give it"
        )
        return IndependenceVerdict(
            independent=False,
            performer=performer.name,
            validator=validator.name,
            distance=apart,
            reason=message,
            violation=IndependenceViolation(
                code=IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL,
                axes=("soul", "model"),
                threshold=config.independence_threshold,
                measured=apart.total,
                message=message,
            ),
        )

    return IndependenceVerdict(
        independent=True,
        performer=performer.name,
        validator=validator.name,
        distance=apart,
        reason=(
            f"validator {validator.name!r} is {apart.total:.2f} from performer "
            f"{performer.name!r} (threshold {config.independence_threshold:.2f}) "
            f"and differs on [{', '.join(apart.differing_axes)}]"
        ),
    )


@implements("COM-109")
def role_space_config(values: Mapping[str, Any]) -> RoleSpaceConfig:
    """Validate a raw ``role_space`` mapping into a :class:`RoleSpaceConfig`.

    Every rejection of the model — an unknown key, a threshold outside
    ``[0, 1]``, a value that is not a number, inverted thresholds — comes back
    as one :class:`RoleSpaceConfigError` naming the section, because this is
    what a caller holding an already-parsed config shows the owner.


    """
    try:
        return RoleSpaceConfig(**dict(values))
    except ValidationError as error:
        raise RoleSpaceConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} is invalid: {error}"
        ) from error


@implements("COM-109")
def load_role_space_config(
    project_path: str | Path | None = None,
) -> RoleSpaceConfig:
    """Read ``delegation.role_space`` from the project's ``local.yaml``.

    An absent file or an absent section means the defaults of
    :data:`DEFAULT_ROLE_SPACE_CONFIG`. A section that is there and unusable —
    unreadable YAML, something other than a mapping, a value the thresholds
    refuse — raises :class:`RoleSpaceConfigError` instead of quietly falling
    back: a threshold nobody applied is the difference between merging two
    roles that must stay apart and letting a role verify its own work.


    """
    path = Path(project_path or Path.cwd()) / CONFIG_FILE_NAME
    if not path.exists():
        return RoleSpaceConfig()

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise RoleSpaceConfigError(f"{path} could not be read: {error}") from error

    if document is None:
        return RoleSpaceConfig()
    if not isinstance(document, Mapping):
        raise RoleSpaceConfigError(
            f"{path} is a mapping of sections, got {type(document).__name__}"
        )

    section = document.get(CONFIG_SECTION)
    if section is None:
        return RoleSpaceConfig()
    if not isinstance(section, Mapping):
        raise RoleSpaceConfigError(
            f"{CONFIG_SECTION!r} of {path} is a mapping, got {type(section).__name__}"
        )

    values = section.get(CONFIG_KEY)
    if values is None:
        return RoleSpaceConfig()
    if not isinstance(values, Mapping):
        raise RoleSpaceConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} of {path} is a mapping of thresholds, "
            f"got {type(values).__name__}"
        )

    # A key this section does not know is skipped and reported, not refused:
    # the file is read live by whichever build runs.
    values, _ = skip_unknown_fields(
        RoleSpaceConfig, values, file=path, prefix=f"{CONFIG_SECTION}.{CONFIG_KEY}"
    )
    return role_space_config(values)
