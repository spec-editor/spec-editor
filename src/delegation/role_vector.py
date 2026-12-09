"""A role as one point of the SOUL × skills space, and the gap to a task.

The composer never compares roles by name: a role is a point with coordinates
— the skills it holds (:class:`SkillVector`), its SOUL core and the model it
runs on — and a task carries a required skill vector of its own. What the composer then
needs is the *missing subset*: the skills the task requires and the role does
not hold, sized both absolutely and as a share of the role's own vector.
:func:`compute_missing_skills` computes that subset and :class:`SkillGap`
carries it with both numbers, which are the numeric arguments the decision of
:mod:`src.delegation.role_composer` is justified with.

A point also carries one thing that is *not* a coordinate: COM-110's
structural type (:attr:`RoleVector.structural_type`), which says where the
role stands in the graph drawn over the points. It rides along with the point
because whoever reads the graph reads it off the same value, and it is kept
out of both coordinates deliberately — the SOUL core is folded from the role's
identity alone and the skill vector is built from its skills alone, so two
roles of different structural types with the same soul, model and skills are
one point.

Pure: no catalog lookup, no IO. Nothing here decides anything — sizing the gap
and acting on its size are deliberately separate.



"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator

from src.delegation.role_spec import RoleStructuralType
from src.tracing import implements, implements_module

implements_module("COM-108", "COM-110")


__all__ = [
    "RoleVector",
    "SkillGap",
    "SkillVector",
    "compute_missing_skills",
]


def _normalised(names: tuple[str, ...]) -> tuple[str, ...]:
    """Strip the names, drop the empty ones, keep the first of each duplicate."""
    seen: dict[str, None] = {}
    for name in names:
        stripped = name.strip()
        if stripped:
            seen.setdefault(stripped, None)
    return tuple(seen)


@implements("COM-108")
class SkillVector(BaseModel):
    """The skill coordinate of the space: a set of skill names.

    Order is the order it was built with — a vector is a set, so the order
    only decides how the missing subset reads back. Duplicates and blanks are
    dropped on construction, so :attr:`size` is always the number of distinct
    skills.


    """

    model_config = ConfigDict(frozen=True)

    skills: tuple[str, ...] = ()

    @field_validator("skills")
    @classmethod
    def _distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalised(value)

    @property
    def size(self) -> int:
        """How many distinct skills the vector holds."""
        return len(self.skills)

    def __contains__(self, skill: str) -> bool:
        return skill.strip() in set(self.skills)


@implements("COM-108", "COM-110")
class RoleVector(BaseModel):
    """A role as one point of the SOUL × skills space.

    :attr:`skills` is the skills the role holds and :attr:`soul_core` the
    embedding of its SOUL core — the role's position along the SOUL axis,
    computed elsewhere and carried here. :attr:`model` is the third axis,
    which only distance reads (:mod:`src.delegation.role_space`): COM-109's
    independence rule is satisfied by another SOUL core *or* another model, so
    the model has to be part of the point. Only the skill coordinate takes
    part in :func:`compute_missing_skills`.

    :attr:`structural_type` is the fourth field and the only one that is not a
    coordinate: COM-110's position of the role in the graph over the points,
    carried with the point and read by nothing that measures it.



    """

    model_config = ConfigDict(frozen=True)

    name: str
    skills: SkillVector = SkillVector()
    #: The embedding of the role's SOUL core, empty when it was not computed.
    #: Folded from the role's identity alone — never from the structural type.
    soul_core: tuple[float, ...] = ()
    #: The model the role runs on, empty when none is configured.
    model: str = ""
    #: Where the role stands in the graph over the points. Metadata of the
    #: graph, not a coordinate: no distance and no gap reads it.
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a role vector needs the name of its role")
        return stripped

    @field_validator("model")
    @classmethod
    def _stripped(cls, value: str) -> str:
        return value.strip()


@implements("COM-108")
class SkillGap(BaseModel):
    """The missing subset of skills between a task vector and a role, sized.

    Two sizes, because the rule may be stated either way: :attr:`size`, the
    absolute number of skills the role lacks, and :attr:`share`, that number
    against the role's own vector. Both are recorded with the decision.


    """

    model_config = ConfigDict(frozen=True)

    role: str
    #: The required skills the role does not hold, in task-vector order.
    missing: tuple[str, ...] = ()
    #: How many skills the role holds — the denominator of :attr:`share`.
    role_size: int = 0

    @field_validator("role_size")
    @classmethod
    def _non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("a role cannot hold a negative number of skills")
        return value

    @property
    def size(self) -> int:
        """The absolute size of the gap."""
        return len(self.missing)

    @property
    def share(self) -> float:
        """The gap against the role's own vector.

        Above 1.0 when the task needs more new skills than the role already
        holds. A role with no skills of its own is nothing but gap, so an
        empty role scores 1.0 for any non-empty gap and 0.0 for none.
        """
        if not self.missing:
            return 0.0
        if self.role_size == 0:
            return 1.0
        return self.size / self.role_size

    @property
    def covered(self) -> bool:
        """Whether the role already holds every required skill."""
        return not self.missing


@implements("COM-108", "COM-110")
def compute_missing_skills(task_skills: SkillVector, role: RoleVector) -> SkillGap:
    """Return the skills ``task_skills`` requires and ``role`` does not hold.

    Pure function. The subset keeps the task vector's order, so the same task
    and role always produce the same record; the role's SOUL coordinate is not
    read here — only its skills can close a skill gap. Neither is its
    structural type: a verifier and an executor holding the same skills have
    the same gap, since the type places the role in the graph and grants it no
    competence of its own.



    """
    held = set(role.skills.skills)
    return SkillGap(
        role=role.name,
        missing=tuple(skill for skill in task_skills.skills if skill not in held),
        role_size=role.skills.size,
    )
