"""The role vector as it is stored, kept fresh, and searched over.

COM-107 states the coordinate in one line: «Role vector = vector of its skills +
embedding of the core of SOUL». :mod:`src.delegation.role_vector` holds that point in
the shape it is *read* in — a set of skill names and the embedding of the
SOUL core — and :mod:`src.delegation.role_space` measures between two of them
axis by axis. Neither gives the role one array to keep, and the selection of a
performer needs exactly that: «proximity (distance in the space of SOUL ×
skills)» is computed against every role of the tree, so the roles have to sit
in one index over one set of axes rather than be paired up one at a time.

Three things, in the order they are used:

:class:`SkillSpace`
    The skill axes: an ordered vocabulary of canonical skill ids. A role's
    skills are a *set*, so they become a multi-hot array over this vocabulary
    — one coordinate per known skill, 1.0 for held and 0.0 for not. A skill
    the vocabulary does not name has no axis to land on; it is not dropped
    quietly but carried on
    :attr:`StoredRoleVector.off_space_skills`, since two roles that differ
    only in skills nobody indexed would otherwise read as the same point.
:func:`build_role_vector`
    The concatenation itself: the multi-hot skill part followed by the SOUL
    core exactly as the embedder produced it. The result
    (:class:`~src.delegation.role_spec.StoredRoleVector`) is what the role
    record carries in ``agents.composed.yaml``.
:class:`RoleIndex`
    The search: every role's vector over one space, and
    :meth:`RoleIndex.nearest`, which ranks them by distance to a query point.

The fourth thing is what makes a stored vector trustworthy. A vector built
from skills the role no longer holds, or from a SOUL core a human has since
rewritten, is worse than no vector at all — it puts the role at a point it does
not occupy, and the selection would reuse it on that strength. So every
stored vector carries :attr:`~src.delegation.role_spec.StoredRoleVector.fingerprint`,
the digest of the three inputs it was built from (the space's axes, the role's
skill set, its SOUL core). :func:`is_role_vector_stale` compares that digest
against the inputs as they are now and :func:`recompute_role_vector` rebuilds
the record only when they differ — returning the very same role object when
they do not, so recomputing is idempotent and reordering a role's skills (a
vector is a set) invalidates nothing.

Pure: the space, the roles and the SOUL cores are data the caller passes in.
Embedding an identity belongs to whoever holds the embedder, persisting a
recomputed record to :mod:`src.delegation.role_store`.


"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.delegation.role_spec import RoleSpec, StoredRoleVector, normalise_skill
from src.delegation.role_vector import RoleVector, SkillVector
from src.tracing import implements, implements_module

implements_module("COM-107")


__all__ = [
    "NearestRole",
    "RoleIndex",
    "RoleIndexError",
    "SkillSpace",
    "build_role_index",
    "build_role_vector",
    "is_role_vector_stale",
    "recompute_role_vector",
    "role_vector_fingerprint",
    "stale_roles",
    "vector_distance",
]

#: Digits every distance is rounded to, for the same reason
#: :mod:`src.delegation.role_space` rounds its own: the caller compares the
#: number against a threshold and against zero, so two roles at one point must
#: come out at exactly 0 rather than at the float noise of a cosine.
_PRECISION = 12

#: How much of the digest is kept. A fingerprint is compared for equality and
#: read by a human out of a YAML file; 32 hex characters are past any
#: collision that matters here and still fit on one line.
_FINGERPRINT_LENGTH = 32


class RoleIndexError(Exception):
    """The index was given a vector it cannot compare with the ones it holds.

    Deliberately not a :class:`ValueError`, unlike the other errors of this
    package: the check runs inside a pydantic validator
    (:meth:`RoleIndex._comparable`), and pydantic folds a ``ValueError`` raised
    there into a ``ValidationError`` about a field — which would tell the
    caller that ``vectors`` is malformed rather than that two spaces were
    mixed. Raised the same way from :func:`vector_distance`, so one exception
    means one thing wherever the mismatch is noticed.
    """


@implements("COM-107")
class SkillSpace(BaseModel):
    """The skill axes of the space: an ordered vocabulary of skill ids.

    The order *is* the coordinate system — axis ``i`` means the same skill for
    every role in one index — so it is fixed when the space is built and enters
    :attr:`signature`, which is part of every fingerprint: a vocabulary that
    gained, lost or moved a skill makes every vector built over the old one
    stale rather than silently misread.


    """

    model_config = ConfigDict(frozen=True)

    #: The skills that have an axis, canonical, in axis order.
    skills: tuple[str, ...] = ()

    @field_validator("skills")
    @classmethod
    def _canonical(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        canonical = (normalise_skill(name) for name in value)
        return tuple(dict.fromkeys(name for name in canonical if name))

    @classmethod
    def of(cls, *skills: str) -> SkillSpace:
        """The space over ``skills`` — the shorthand callers read better with."""
        return cls(skills=skills)

    @classmethod
    @implements("COM-107")
    def from_roles(cls, roles: Iterable[RoleSpec]) -> SkillSpace:
        """The space spanned by the skills ``roles`` hold, in sorted order.

        Sorted rather than in encounter order on purpose: the axes of a space
        derived from a whole store must not depend on the order the store
        happened to load its records in, or the same project would build two
        incompatible spaces.


        """
        held = {skill for role in roles for skill in role.skill_names}
        return cls(skills=tuple(sorted(held)))

    @property
    def dimension(self) -> int:
        """How many skill axes the space has."""
        return len(self.skills)

    @property
    def signature(self) -> str:
        """The digest of the axes, in axis order — part of every fingerprint."""
        payload = "\n".join(self.skills)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:_FINGERPRINT_LENGTH]

    def axis(self, skill: str) -> int | None:
        """The index of ``skill``'s axis, or ``None`` when it has none."""
        canonical = normalise_skill(skill)
        for position, name in enumerate(self.skills):
            if name == canonical:
                return position
        return None

    def __contains__(self, skill: str) -> bool:
        return self.axis(skill) is not None


@implements("COM-107")
def role_vector_fingerprint(
    skills: Sequence[str],
    soul_core: Sequence[float],
    space: SkillSpace,
) -> str:
    """The digest of everything a role's vector is built from.

    Three inputs, because a vector goes stale when any of them moves: the
    axes of the space, the role's skill set and its SOUL core. The skills are
    digested sorted — a skill vector is a set, so attaching two skills in the
    other order is the same point and must not invalidate anything — while the
    SOUL core is digested in its own order, an embedding being a sequence.


    """
    canonical = sorted({normalise_skill(name) for name in skills} - {""})
    payload = "\n".join(
        (
            space.signature,
            ",".join(canonical),
            ",".join(format(value, ".12g") for value in soul_core),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:_FINGERPRINT_LENGTH]


@implements("COM-107")
def build_role_vector(role: RoleVector, space: SkillSpace) -> StoredRoleVector:
    """Assemble the role's point: its skill vector, then its SOUL core.

    The skill half is multi-hot over ``space`` — ``1.0`` on the axis of every
    skill the role holds, ``0.0`` elsewhere — and the SOUL half is the
    embedding as it was handed in, unscaled and untruncated. Concatenated in
    that order, which is why
    :attr:`~src.delegation.role_spec.StoredRoleVector.skill_dim` and
    :attr:`~src.delegation.role_spec.StoredRoleVector.soul_dim` are stored with
    the values: the two halves are read back apart.

    A skill with no axis in ``space`` contributes no coordinate and comes back
    on :attr:`~src.delegation.role_spec.StoredRoleVector.off_space_skills`, so
    a caller can widen the space instead of comparing roles on a competence
    the index cannot see.

    Pure, and a function of ``role``'s skills and SOUL core alone: neither the
    role's model nor its structural type (COM-110) takes part.


    """
    axes = [0.0] * space.dimension
    off_space: list[str] = []
    for skill in role.skills.skills:
        position = space.axis(skill)
        if position is None:
            off_space.append(normalise_skill(skill))
            continue
        axes[position] = 1.0

    return StoredRoleVector(
        values=(*axes, *role.soul_core),
        skill_dim=space.dimension,
        soul_dim=len(role.soul_core),
        fingerprint=role_vector_fingerprint(role.skills.skills, role.soul_core, space),
        off_space_skills=tuple(dict.fromkeys(off_space)),
    )


def _point(role: RoleSpec, soul_core: Sequence[float]) -> RoleVector:
    """``role`` as the point of COM-108, with the core the caller embedded."""
    return RoleVector(
        name=role.name,
        skills=SkillVector(skills=role.skill_names),
        soul_core=tuple(soul_core),
        model=role.llm.model,
        structural_type=role.structural_type,
    )


@implements("COM-107")
def is_role_vector_stale(
    role: RoleSpec,
    space: SkillSpace,
    *,
    soul_core: Sequence[float] = (),
) -> bool:
    """Whether ``role``'s stored vector no longer describes ``role``.

    True when the record carries no vector at all, and true as soon as one of
    the three inputs moved — the role gained or lost a skill, a human rewrote
    its SOUL description and the core was embedded again, or the space's axes
    changed. A role whose skills were merely reordered is *not* stale.


    """
    if role.vector.is_empty:
        return True
    current = role_vector_fingerprint(role.skill_names, soul_core, space)
    return role.vector.fingerprint != current


@implements("COM-107")
def recompute_role_vector(
    role: RoleSpec,
    space: SkillSpace,
    *,
    soul_core: Sequence[float] = (),
) -> RoleSpec:
    """Return ``role`` with its vector rebuilt, or ``role`` itself when it is fresh.

    The one door the stored vector is written through. It is checked before it
    is rebuilt (:func:`is_role_vector_stale`), so calling it over a whole store
    at startup costs one digest per role and changes nothing that did not move
    — and calling it twice in a row returns the identical object the second
    time, which is what lets a caller use identity to tell whether anything
    was recomputed at all.

    The SOUL core is passed in rather than derived: embedding
    :attr:`~src.delegation.role_spec.RoleSpec.soul_core_source` belongs to
    whoever holds the embedder. Passing none is a role positioned on its skills
    alone — an honest point, not a missing one.


    """
    if not is_role_vector_stale(role, space, soul_core=soul_core):
        return role
    return role.model_copy(
        update={"vector": build_role_vector(_point(role, soul_core), space)}
    )


@implements("COM-107")
def stale_roles(
    roles: Mapping[str, RoleSpec],
    space: SkillSpace,
    *,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
) -> tuple[str, ...]:
    """The roles of a store whose vector has to be rebuilt, in store order.

    What a caller asks before indexing: an index built over a stale vector
    ranks the role by a point it no longer occupies.


    """
    cores = soul_cores or {}
    return tuple(
        name
        for name, role in roles.items()
        if is_role_vector_stale(role, space, soul_core=cores.get(name, ()))
    )


@implements("COM-107")
def vector_distance(left: StoredRoleVector, right: StoredRoleVector) -> float:
    """The distance between two role vectors, in ``[0, 1]``.

    Cosine distance scaled as ``(1 - cos) / 2``, the convention
    :func:`src.delegation.role_space.soul_distance` already measures the SOUL
    axis under: symmetric, 0 for two vectors pointing the same way and 1 for
    two pointing against each other. Two vectors at the origin — a role with no
    indexed skill and no SOUL core — are equally empty rather than infinitely
    far apart, so they measure 0 against each other and 1 against anything
    else.

    Vectors of different dimensions are not comparable and are refused with
    :class:`RoleIndexError`: they were built over different spaces, and a
    number computed across them would rank roles by an accident of the
    vocabulary.


    """
    if left.dimension != right.dimension:
        raise RoleIndexError(
            f"vectors of {left.dimension} and {right.dimension} coordinates were "
            "built over different spaces and cannot be compared; rebuild them "
            "over one SkillSpace first"
        )
    a, b = left.values, right.values
    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0 if norm_a == norm_b else 1.0
    cosine = sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)
    return round(min(1.0, max(0.0, (1.0 - cosine) / 2.0)), _PRECISION)


@implements("COM-107")
class NearestRole(BaseModel):
    """One answer of the index: a role and how far it is from the query.

    :attr:`distance` is the «proximity» COM-107 records with the selection, so
    it is carried with the name rather than recomputed by whoever reads it.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    distance: float = Field(ge=0.0, le=1.0)


@implements("COM-107")
class RoleIndex(BaseModel):
    """Every role's vector over one space, searchable by distance.

    One entry per role name — a role added twice replaces itself, since the
    index holds the role as it stands now — and every entry of one dimension:
    a vector built over another space is refused on the way in
    (:class:`RoleIndexError`) rather than compared across vocabularies.

    Frozen like the rest of the package: :meth:`add` and :meth:`remove` return
    a new index, which is what lets a caller keep the one it searched with
    while rebuilding the next.


    """

    model_config = ConfigDict(frozen=True)

    #: The indexed vectors, keyed by canonical role name, in insertion order.
    vectors: dict[str, StoredRoleVector] = Field(default_factory=dict)

    @field_validator("vectors")
    @classmethod
    def _comparable(
        cls, value: dict[str, StoredRoleVector]
    ) -> dict[str, StoredRoleVector]:
        entries: dict[str, StoredRoleVector] = {}
        dimension: int | None = None
        for name, vector in value.items():
            canonical = normalise_skill(name)
            if not canonical:
                raise ValueError("an indexed role needs a name")
            if dimension is None:
                dimension = vector.dimension
            elif vector.dimension != dimension:
                raise RoleIndexError(
                    f"role {canonical!r} has {vector.dimension} coordinates and the "
                    f"index holds {dimension}: one index is over one SkillSpace"
                )
            entries[canonical] = vector
        return entries

    @property
    def dimension(self) -> int:
        """The number of coordinates every entry has; 0 for an empty index."""
        return next((item.dimension for item in self.vectors.values()), 0)

    @property
    def names(self) -> tuple[str, ...]:
        """The indexed role names, in insertion order."""
        return tuple(self.vectors)

    def get(self, name: str) -> StoredRoleVector | None:
        """The vector indexed under ``name``, matched canonically."""
        return self.vectors.get(normalise_skill(name))

    def add(self, name: str, vector: StoredRoleVector) -> RoleIndex:
        """The index with ``name`` at ``vector`` — replacing it if it was there."""
        return RoleIndex(vectors={**self.vectors, normalise_skill(name): vector})

    def remove(self, name: str) -> RoleIndex:
        """The index without ``name``; unchanged when it holds no such role."""
        canonical = normalise_skill(name)
        if canonical not in self.vectors:
            return self
        return RoleIndex(
            vectors={
                key: value for key, value in self.vectors.items() if key != canonical
            }
        )

    @implements("COM-107")
    def nearest(
        self,
        query: StoredRoleVector,
        *,
        limit: int = 1,
        exclude: Sequence[str] = (),
    ) -> tuple[NearestRole, ...]:
        """The roles closest to ``query``, nearest first.

        Ties are broken by name, so the same query over the same index always
        answers in the same order — the selection this feeds is journalled and
        has to be reproducible. ``exclude`` drops roles by name, which is how a
        role is kept from being its own nearest neighbour when the index is
        searched with a point already in it.


        """
        if limit <= 0:
            return ()
        skipped = {normalise_skill(name) for name in exclude}
        ranked = sorted(
            (
                NearestRole(name=name, distance=vector_distance(query, vector))
                for name, vector in self.vectors.items()
                if name not in skipped
            ),
            key=lambda item: (item.distance, item.name),
        )
        return tuple(ranked[:limit])


@implements("COM-107")
def build_role_index(
    roles: Mapping[str, RoleSpec],
    space: SkillSpace,
    *,
    soul_cores: Mapping[str, Sequence[float]] | None = None,
    recompute: bool = True,
) -> RoleIndex:
    """The index over ``roles``, recomputing the vectors that went stale.

    The door the store and the index meet at: the records come out of
    :func:`src.delegation.role_store.load_composed_roles`, the SOUL cores from
    whoever embedded them, and what goes in is one vector per role over one
    space. ``recompute=False`` indexes the stored vectors as they are, for a
    caller that has already refreshed them and does not want the digests taken
    twice.

    The recomputed records are *not* written back — persisting is
    :mod:`src.delegation.role_store`'s — so a caller that wants the file to
    hold the fresh vectors saves the result of
    :func:`recompute_role_vector` itself.


    """
    cores = soul_cores or {}
    vectors: dict[str, StoredRoleVector] = {}
    for name, role in roles.items():
        if recompute:
            role = recompute_role_vector(role, space, soul_core=cores.get(name, ()))
        vectors[name] = role.vector
    return RoleIndex(vectors=vectors)
