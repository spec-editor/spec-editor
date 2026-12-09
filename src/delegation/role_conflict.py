"""The conflict half of COM-108: required skills against a role and its SOUL core.

COM-108 gives the composer two conditions for making a new point in the
SOUL × skills space instead of hanging one more skill on the nearest existing
role. :mod:`src.delegation.role_composer` decides the first one — the missing
subset is too large. This module decides the second: «the required skills
conflict with the current skills or the SOUL core of the role (incompatible
tools, contradictory prohibitions, a different methodological position)».

The three conflicts are exactly those three, and each is checked against
something the role actually carries rather than against a guess:

``incompatible_tools``
    A tool a required skill grants cannot sit beside a tool the role already
    holds. Which pairs are incompatible is not a property of a tool, so it is
    not invented here: the caller declares the pairs in
    :class:`ConflictPolicy`, and a caller that declares none gets no conflict
    of this kind.
``contradicting_prohibitions``
    Both directions of the same contradiction. The required skill needs a tool
    the role is forbidden to use, or the skill's own practice forbids a tool
    the role is built on. Either way, one of the two would have to be given up
    — and a prohibition is never given up (see
    :meth:`~src.delegation.role_spec.RoleSpec.inherit`), so it is the role
    that has to be a different one.
``methodology_stance``
    The required skill works from another methodological position than the
    role's SOUL core does. Stances are compared canonically, and an unstated
    stance on either side is not a difference — only two stated and different
    positions conflict.

What comes back is structured, not prose: :class:`SkillConflict` carries the
type and both sides of the clash (:attr:`~SkillConflict.required` and
:attr:`~SkillConflict.held`), so the justification the decision is fixed with
can name the elements that conflicted instead of only asserting that something
did. :class:`ConflictReport` collects them per role and is what
:func:`~src.delegation.role_composer.decide_role_strategy` reads.

Pure, like the rest of the package: the policy, the required skills and the
role's core are all data the caller passes in; nothing is looked up and
nothing is written.


"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

from src.delegation.role_spec import RoleSpec, SkillCatalogEntry, normalise_skill
from src.tracing import implements, implements_module

implements_module("COM-108")


__all__ = [
    "DEFAULT_CONFLICT_POLICY",
    "ConflictPolicy",
    "ConflictReport",
    "ConflictType",
    "RequiredSkill",
    "RoleCore",
    "SkillConflict",
    "detect_skill_conflicts",
]


def _distinct(values: Iterable[str]) -> tuple[str, ...]:
    """Strip the values, drop the blanks, keep the first of each duplicate."""
    seen: dict[str, None] = {}
    for value in values:
        stripped = value.strip()
        if stripped:
            seen.setdefault(stripped, None)
    return tuple(seen)


@implements("COM-108")
class ConflictType(StrEnum):
    """Which of COM-108's three conflicts was found."""

    #: A required skill's tool cannot sit beside a tool the role holds.
    INCOMPATIBLE_TOOLS = "incompatible_tools"
    #: A required skill and the role's prohibitions contradict each other.
    CONTRADICTING_PROHIBITIONS = "contradicting_prohibitions"
    #: The skill works from another methodological position than the SOUL core.
    METHODOLOGY_STANCE = "methodology_stance"


@implements("COM-108")
class ConflictPolicy(BaseModel):
    """The declared tool incompatibilities the detector reads.

    A pair is unordered: declaring ``("docker", "sandbox")`` makes the two
    incompatible in both directions. Pairs are normalised on construction —
    stripped, deduplicated, and a pair of one tool with itself dropped, since
    a tool is never incompatible with itself.


    """

    model_config = ConfigDict(frozen=True)

    #: The tool pairs that may not be held at once, in declaration order.
    incompatible_tools: tuple[tuple[str, str], ...] = ()

    @field_validator("incompatible_tools")
    @classmethod
    def _pairs(cls, value: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        seen: dict[tuple[str, str], tuple[str, str]] = {}
        for left, right in value:
            first, second = left.strip(), right.strip()
            if not first or not second or first == second:
                continue
            key = (first, second) if first < second else (second, first)
            seen.setdefault(key, (first, second))
        return tuple(seen.values())

    def counterparts(self, tool: str) -> tuple[str, ...]:
        """The tools ``tool`` may not be held together with."""
        wanted = tool.strip()
        found: list[str] = []
        for left, right in self.incompatible_tools:
            if left == wanted:
                found.append(right)
            elif right == wanted:
                found.append(left)
        return _distinct(found)


#: The policy used when a caller passes none: no tool pair is incompatible.
DEFAULT_CONFLICT_POLICY = ConflictPolicy()


@implements("COM-108")
class RequiredSkill(BaseModel):
    """One skill the work requires, with everything a conflict is read off.

    :attr:`tools` is what the skill would grant the role, :attr:`prohibits`
    what its own practice refuses to work with, and :attr:`stance` the
    methodological position it works from. The last two are not fields of the
    skills catalog (:class:`~src.delegation.role_spec.SkillCatalogEntry`), so
    :meth:`from_catalog` takes them beside the entry rather than inventing
    them from it.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    #: The tools the skill grants, in declaration order.
    tools: tuple[str, ...] = ()
    #: The tools the skill's own practice refuses to work with.
    prohibits: tuple[str, ...] = ()
    #: The methodological position the skill works from; empty when unstated.
    stance: str = ""

    @field_validator("name")
    @classmethod
    def _canonical(cls, value: str) -> str:
        canonical = normalise_skill(value)
        if not canonical:
            raise ValueError("a required skill needs a name")
        return canonical

    @field_validator("tools", "prohibits")
    @classmethod
    def _tools_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)

    @field_validator("stance")
    @classmethod
    def _stripped(cls, value: str) -> str:
        return value.strip()

    @classmethod
    def from_catalog(
        cls,
        entry: SkillCatalogEntry,
        *,
        prohibits: Sequence[str] = (),
        stance: str = "",
    ) -> RequiredSkill:
        """The required skill a catalog entry stands for, plus what it cannot say."""
        return cls(
            name=entry.name,
            tools=entry.tools,
            prohibits=tuple(prohibits),
            stance=stance,
        )


@implements("COM-108")
class RoleCore(BaseModel):
    """The role side of the comparison: its current skills and its SOUL core.

    :attr:`tools` is what the role is built on today and :attr:`prohibitions`
    what it may not do; :attr:`stance` is the methodological position of its
    SOUL core, which — like a required skill's — is prose nobody can derive
    from the record, so :meth:`of_role` takes it from the caller.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    #: The skills the role holds, in attachment order.
    skills: tuple[str, ...] = ()
    #: The tools those skills grant, before prohibitions.
    tools: tuple[str, ...] = ()
    #: What the role may not do, whatever its skills grant.
    prohibitions: tuple[str, ...] = ()
    #: The methodological position of the role's SOUL core; empty when unstated.
    stance: str = ""

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a role core needs the name of its role")
        return stripped

    @field_validator("skills", "tools", "prohibitions")
    @classmethod
    def _distinct_values(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)

    @field_validator("stance")
    @classmethod
    def _stripped(cls, value: str) -> str:
        return value.strip()

    @classmethod
    def of_role(cls, role: RoleSpec, *, stance: str = "") -> RoleCore:
        """The core of a composed role: its skills, their tools, its prohibitions."""
        return cls(
            name=role.name,
            skills=role.skill_names,
            tools=role.granted_tools,
            prohibitions=role.prohibitions,
            stance=stance,
        )


@implements("COM-108")
class SkillConflict(BaseModel):
    """One conflict, with its type and the elements on both sides of it.

    :attr:`required` is what the required skill brings and :attr:`held` what
    the role already carries — the two sides that cannot hold at once. Both
    are kept rather than folded into :attr:`detail`, because the justification
    of COM-108's decision has to name the conflicting elements and a reader of
    the journal has to be able to check them.


    """

    model_config = ConfigDict(frozen=True)

    type: ConflictType
    #: The required skill the conflict was found on.
    skill: str
    #: The role it conflicts with.
    role: str
    #: The conflicting elements the required skill brings.
    required: tuple[str, ...] = ()
    #: The conflicting elements the role already holds.
    held: tuple[str, ...] = ()
    #: The conflict in plain words, naming both sides.
    detail: str

    @property
    def justification(self) -> str:
        """The conflict as one line, as a journal entry reads it."""
        return f"{self.skill} vs role {self.role}: {self.detail}"


@implements("COM-108")
class ConflictReport(BaseModel):
    """Every conflict found between a required skill set and one role.

    Empty means the second condition of COM-108 did not fire — never that it
    was not checked, which is why the report is returned even when nothing
    conflicts and carries a justification saying so.


    """

    model_config = ConfigDict(frozen=True)

    role: str
    conflicts: tuple[SkillConflict, ...] = ()

    @property
    def conflicted(self) -> bool:
        """Whether anything conflicted — COM-108's second condition."""
        return bool(self.conflicts)

    @property
    def types(self) -> tuple[ConflictType, ...]:
        """The kinds of conflict found, in the order they were found."""
        seen: dict[ConflictType, None] = {}
        for conflict in self.conflicts:
            seen.setdefault(conflict.type, None)
        return tuple(seen)

    @property
    def skills(self) -> tuple[str, ...]:
        """The required skills that conflicted, in required order."""
        return _distinct(conflict.skill for conflict in self.conflicts)

    @property
    def justification(self) -> str:
        """The report as the line a decision is recorded with."""
        if not self.conflicts:
            return f"no required skill conflicts with role {self.role}"
        return f"required skills conflict with role {self.role}: " + "; ".join(
            conflict.justification for conflict in self.conflicts
        )


@implements("COM-108")
def detect_skill_conflicts(
    required: Sequence[RequiredSkill],
    role: RoleCore,
    *,
    policy: ConflictPolicy = DEFAULT_CONFLICT_POLICY,
) -> ConflictReport:
    """Detect COM-108's conflicts between ``required`` and ``role``.

    Every required skill is checked against the role in the same order —
    incompatible tools, contradicting prohibitions, then the methodological
    stance — and every conflict found is reported: the detector never stops at
    the first one, since the justification is better for naming all of them.
    A skill the role already holds is checked like any other, because holding
    a skill is not what the conflict is about — the tools, the prohibitions
    and the stance are.

    Pure: ``policy``, ``required`` and ``role`` are data, and the report is
    the only thing that comes out.


    """
    conflicts: list[SkillConflict] = []
    held_tools = set(role.tools)
    prohibited = set(role.prohibitions)
    role_stance = normalise_skill(role.stance)

    for skill in required:
        conflicts.extend(_tool_conflicts(skill, role, policy=policy, held=held_tools))
        conflicts.extend(
            _prohibition_conflicts(skill, role, prohibited=prohibited, held=held_tools)
        )
        stance_conflict = _stance_conflict(skill, role, role_stance=role_stance)
        if stance_conflict is not None:
            conflicts.append(stance_conflict)

    return ConflictReport(role=role.name, conflicts=tuple(conflicts))


def _tool_conflicts(
    skill: RequiredSkill,
    role: RoleCore,
    *,
    policy: ConflictPolicy,
    held: set[str],
) -> list[SkillConflict]:
    """The declared incompatibilities between the skill's tools and the role's."""
    brought: list[str] = []
    clashing: list[str] = []
    for tool in skill.tools:
        counterparts = [item for item in policy.counterparts(tool) if item in held]
        if counterparts:
            brought.append(tool)
            clashing.extend(counterparts)
    if not brought:
        return []
    clashing = list(_distinct(clashing))
    return [
        SkillConflict(
            type=ConflictType.INCOMPATIBLE_TOOLS,
            skill=skill.name,
            role=role.name,
            required=tuple(brought),
            held=tuple(clashing),
            detail=(
                f"tools [{', '.join(brought)}] are declared incompatible with the "
                f"role's [{', '.join(clashing)}]"
            ),
        )
    ]


def _prohibition_conflicts(
    skill: RequiredSkill,
    role: RoleCore,
    *,
    prohibited: set[str],
    held: set[str],
) -> list[SkillConflict]:
    """Both directions of a contradicting prohibition, each reported on its own."""
    found: list[SkillConflict] = []

    banned = tuple(tool for tool in skill.tools if tool in prohibited)
    if banned:
        found.append(
            SkillConflict(
                type=ConflictType.CONTRADICTING_PROHIBITIONS,
                skill=skill.name,
                role=role.name,
                required=banned,
                held=banned,
                detail=(
                    f"it needs tools [{', '.join(banned)}] the role is forbidden to use"
                ),
            )
        )

    refused = tuple(tool for tool in skill.prohibits if tool in held)
    if refused:
        found.append(
            SkillConflict(
                type=ConflictType.CONTRADICTING_PROHIBITIONS,
                skill=skill.name,
                role=role.name,
                required=refused,
                held=refused,
                detail=(
                    f"it forbids tools [{', '.join(refused)}] the role's skills grant"
                ),
            )
        )

    return found


def _stance_conflict(
    skill: RequiredSkill,
    role: RoleCore,
    *,
    role_stance: str,
) -> SkillConflict | None:
    """The methodological positions, when both are stated and they differ."""
    skill_stance = normalise_skill(skill.stance)
    if not skill_stance or not role_stance or skill_stance == role_stance:
        return None
    return SkillConflict(
        type=ConflictType.METHODOLOGY_STANCE,
        skill=skill.name,
        role=role.name,
        required=(skill.stance,),
        held=(role.stance,),
        detail=(
            f"it works from the {skill.stance!r} position, the role's SOUL core "
            f"from {role.stance!r}"
        ),
    )
