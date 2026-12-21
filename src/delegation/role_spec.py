"""The composed role as it is stored: ENT-007's RoleSpec and its four rules.

A composed role is the record the managers write when no existing role covers
the work: a name, what it is for, the skills it holds and the rights those
skills imply. This module is that record — :class:`RoleSpec` — together with
the gate its skills have to pass (:class:`SkillCatalog`,
:func:`check_skill`) and the rules that keep the record from granting more
than it may:

SOUL is human-only
    :attr:`RoleSpec.identity` is the role's SOUL description and the one
    field an agent may not write. It is flagged in
    :data:`RoleSpec.HUMAN_ONLY_FIELDS`, the composer never fills it, and the
    only writer is :func:`set_identity`, which refuses any author that is not
    a human with :class:`SoulWriteError`. The rule is not left to that one
    door: :func:`assert_soul_write_allowed` holds it over the whole write
    path, so a record an agent built with a SOUL description of its own — or
    with a human's changed or wiped out — is refused on the way to the file
    (:func:`src.delegation.role_store.save_composed_roles`) rather than only
    when the setter is used. The refusal names which role, whether the write
    would have created a SOUL description or changed one
    (:class:`SoulWriteAction`) and who attempted it, because it is audited
    under :data:`SOUL_WRITE_REJECTED_KIND`.
skills come from the catalog, through quarantine and scan
    A skill that is not in the catalog cannot be attached; neither can one
    that was never scanned, nor one sitting in quarantine without a human
    approval. A skill scanned ``dangerous`` is refused first of all and no
    approval lifts that — the verdict is checked before the approval flag is
    read.
rights are exactly the tools of the skills
    :attr:`RoleSpec.permissions` is derived, never stored as a grant of its
    own: the union of the attached skills' tools and nothing besides. A file
    that writes a wider ``permissions:`` list back is refused on load with
    :class:`RightsWidenedError`.
project prohibitions are inherited and never weakened
    :attr:`RoleSpec.prohibitions` carries the project's own prohibitions down
    onto the role; a prohibited tool is subtracted from
    :attr:`RoleSpec.permissions` whatever skill grants it, and a role that
    dropped one of them fails :meth:`RoleSpec.assert_inherits`.

Two more fields belong to the record for COM-081's sake, where the composer
is the Project Manager building a role for one task: :attr:`RoleSpec.provenance`
says which manager composed it, for which task and when — which is what makes
"the same task again reuses the role rather than composing a duplicate"
checkable against the file — and :attr:`RoleSpec.owner_enabled` is the owner's
switch over a machine-composed role. The record's id is :attr:`RoleSpec.name`
(:attr:`RoleSpec.id` is the same value under the schema's name), and the
inherited project prohibitions are :attr:`RoleSpec.prohibitions`
(:attr:`RoleSpec.inherited_prohibitions`).

Three fields exist for WID-042, where the Agents tree shows composed roles
beside the preset ones: :attr:`RoleSpec.origin` is the ``composed`` mark the
tree puts on the role, :attr:`RoleSpec.journal` points at the ``team/composed``
record that justifies its creation, and :attr:`RoleSpec.archived` is what the
tree hides by default. The owner's switch and the archive flag are the owner's
alone — :data:`RoleSpec.OWNER_ONLY_FIELDS`, written through
:func:`set_owner_enabled` and :func:`set_archived`, which refuse an agent
author with :class:`OwnerOnlyError`. Turning a role off is a state change and
never a deletion: the record stays in the file, keeps every field it had, and
:func:`set_owner_enabled` turns it back on.

COM-110 adds the one attribute that is deliberately *not* a coordinate:
:attr:`RoleSpec.structural_type` — queue manager, executor, verifier or
analyst — says where the role sits in the graph drawn over the points of the
role space. It is stored with the record like any other field
(:data:`RoleSpec.YAML_KEYS`), and it is kept out of both coordinates on
purpose: out of the SOUL core, which is folded from :attr:`RoleSpec.identity`
alone (:attr:`RoleSpec.soul_core_source`), and out of the skill vector, which
is built from :attr:`RoleSpec.skill_names` alone
(:func:`src.delegation.role_space.role_point`). Two roles of different
structural types therefore sit at the same point when their SOUL, model and
skills agree — which is what makes the structural type a graph *over* the
space rather than a fourth axis inside it.

The other edge of that graph is :attr:`RoleSpec.parent`: the role this one was
derived from, and therefore the role whose prohibitions come down onto it.
Like the structural type it is metadata of the graph rather than a coordinate,
and like the structural type it is read by the effective-permission service
(:func:`src.delegation.role_permissions.effective_permissions`) rather than
folded into this record — a prohibition held live at the parent cannot be
lifted by editing the child, which is COM-110's «prohibition inherited from
the parent role … cannot be lifted by a skill».

COM-082 makes the archive flag reversible by somebody in particular:
:attr:`RoleSpec.owner` is who the role belongs to and therefore who may take
it back out of the archive. It is written by the owner alone, like the flag
itself, and an older record without it reads back as owned by nobody in
particular — the project's owner — rather than failing to load.

COM-082 also has a curator archive the roles nothing delegates to any more,
which needs the record to say when something last did:
:attr:`RoleSpec.last_delegated_at` is that moment, stamped by the ``delegate``
step (:func:`~src.delegation.role_curator.record_delegation`) through
:func:`mark_delegated`. It is the machine's field rather than the owner's —
the handover writes it, nobody decides it — and a record that has never been
delegated to carries it empty, which the curator measures from the moment the
role was composed instead.

The record is stored in ``agents.composed.yaml``; reading and writing that
file is :mod:`src.delegation.role_store`'s work, composing a new record is
:func:`~src.delegation.role_composer.compose_role`'s, and this module is
neither — it holds the entity, its serialisation and its rules, with no IO.
Reading a record back is where the schema is enforced: an unknown key, a
section of the wrong shape or a field of the wrong type raises
:class:`RoleSchemaError` instead of being dropped on the floor.

Not to be confused with :class:`src.agents.registry.RoleSpec`, which is the
registry's view of a *declared* role (methodology, plugins, ``agents.yaml``).
This one is the machine-composed role of ENT-007.

COM-107 adds the one section that is derived rather than decided:
:attr:`RoleSpec.vector` (:class:`StoredRoleVector`), the role's point in the
SOUL × skills space — the multi-hot vector of :attr:`RoleSpec.skill_names`
concatenated with the embedding of :attr:`RoleSpec.soul_core_source`. It is
stored so the search for the nearest role reads one array per role, and it
carries the fingerprint of the inputs it was built from so a copy left behind
by a changed skill set or a rewritten SOUL core is recognised as stale.
Building and rebuilding it is :mod:`src.delegation.role_index`'s.








"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from src.providers.role_llm import RoleLLM
from src.tracing import implements, implements_module

implements_module(
    "ENT-007", "COM-080", "COM-081", "COM-082", "COM-107", "COM-110", "WID-042"
)


__all__ = [
    "COMPOSED_JOURNAL_KIND",
    "SOUL_WRITE_REJECTED_KIND",
    "AttachedSkill",
    "Author",
    "BlockedSkill",
    "OwnerOnlyError",
    "RightsWidenedError",
    "RoleDelegation",
    "RoleJournalRef",
    "RoleLLM",
    "RoleMemory",
    "RoleOrigin",
    "RoleProvenance",
    "RoleSchemaError",
    "RoleSpec",
    "RoleStructuralType",
    "SkillBlockReason",
    "SkillCatalog",
    "SkillCatalogEntry",
    "SkillScanVerdict",
    "SoulWriteAction",
    "SoulWriteError",
    "StoredRoleVector",
    "assert_soul_write_allowed",
    "check_skill",
    "mark_delegated",
    "normalise_skill",
    "set_archived",
    "set_identity",
    "set_owner",
    "set_owner_enabled",
    "task_key",
]

#: The journal kind a composed role's justification is written under.
COMPOSED_JOURNAL_KIND = "team/composed"

#: The journal kind a refused agent write to the SOUL field is audited under.
#: The attempt is a permission violation, not a decision about a role, so it
#: goes to the project journal rather than to ``team/composed``.
SOUL_WRITE_REJECTED_KIND = "delegation/soul-write-rejected"

_WORD_SPLIT = re.compile(r"[^0-9a-z\u0430-\u044f\u0451]+", re.IGNORECASE)


@implements("COM-080")
def normalise_skill(name: str) -> str:
    """Return the canonical form of a skill name.

    Lower case, words joined by single underscores, everything else dropped:
    ``"System Analyst"``, ``"system-analyst"`` and ``"  system_analyst "``
    are all ``"system_analyst"``. A name with no word characters at all
    normalises to the empty string, which is how blanks are recognised and
    dropped rather than kept as a skill nobody can hold.


    """
    return _canonicalise(name)


def _canonicalise(value: str) -> str:
    """Lower case, words joined by single underscores, everything else dropped."""
    return "_".join(word for word in _WORD_SPLIT.split(value.lower()) if word)


@implements("COM-081")
def task_key(task: str) -> str:
    """The canonical form of a task reference, for matching one task to another.

    The same normalisation skill names get, applied to whatever identifies the
    task — its id or its one-line statement. It is what
    :attr:`RoleProvenance.task` is stored under, so «repeated occurrence of
    a similar task» can find the role already composed for it instead of
    composing a second one under a slightly different spelling.


    """
    return _canonicalise(task)


def _distinct(values: Iterable[str]) -> tuple[str, ...]:
    """Strip the values, drop the blanks, keep the first of each duplicate."""
    seen: dict[str, None] = {}
    for value in values:
        stripped = value.strip()
        if stripped:
            seen.setdefault(stripped, None)
    return tuple(seen)


# ── the catalog and its gate ───────────────────────────────────────────


class SkillScanVerdict(StrEnum):
    """What the security scan said about a catalog skill.

    A skill is attachable only under :attr:`SAFE`: :attr:`UNSCANNED` means the
    scan has not run yet, :attr:`SUSPICIOUS` means the scan found a weaker
    signal worth a human's look but stopped short of :attr:`DANGEROUS`, and
    :attr:`DANGEROUS` is final — it is read before any approval, so no
    approval and no setting lifts it. :attr:`SUSPICIOUS`, like :attr:`SAFE`,
    still needs a human's explicit approval out of quarantine before it is
    attachable (COM-052) — the difference is only what the approval board
    question shows them.
    """

    #: Scanned, nothing found — the only verdict a composed role may hold.
    SAFE = "safe"
    #: Scanned, a weaker signal found — held for human review, not refused.
    SUSPICIOUS = "suspicious"
    #: Scanned and refused for good: exfiltration, injection, destruction.
    DANGEROUS = "dangerous"
    #: In the catalog, but the scan has not run on it yet.
    UNSCANNED = "unscanned"


class SkillBlockReason(StrEnum):
    """Why a required skill did not make it onto the role."""

    #: No catalog entry under that name — skills come only from the catalog.
    NOT_IN_CATALOG = "not_in_catalog"
    #: Scanned ``dangerous``; never attached, whatever else is set.
    DANGEROUS = "dangerous"
    #: Sitting in quarantine with no human approval on it.
    QUARANTINED = "quarantined"
    #: In the catalog, but never scanned.
    UNSCANNED = "unscanned"
    #: Every tool the skill would grant is prohibited by the project, so
    #: attaching it would grant the role nothing it may actually use.
    PROHIBITED_TOOLS = "prohibited_tools"


@implements("COM-080", "COM-052")
class SkillCatalogEntry(BaseModel):
    """One skill of the catalog, with everything the gate reads on it.

    ``tools`` is taken literally: the tools this skill grants, and the only
    rights it can contribute to a role. An entry with no tools is a
    prompt-only skill — it contributes competence but no new right, which is
    deliberately not the same as "all tools".


    """

    model_config = ConfigDict(frozen=True)

    name: str
    description: str = ""
    #: The tools the skill grants, in declaration order.
    tools: tuple[str, ...] = ()
    verdict: SkillScanVerdict = SkillScanVerdict.UNSCANNED
    #: Whether the skill is in quarantine awaiting a human decision.
    quarantined: bool = False
    #: Whether a human approved it out of quarantine.
    approved: bool = False
    #: Whether this is an external candidate held in the project's skills
    #: lock file rather than a skill of its own catalog. For one of those the
    #: lock file — written by COM-052's scan and its activation gateway alone
    #: — is authoritative: the project's security marks may harden the entry
    #: but never soften it
    #: (:meth:`~src.delegation.skill_catalog_service.SkillSecurityPolicy.applied_to`).
    #:
    #:
    external: bool = False

    @field_validator("name")
    @classmethod
    def _canonical(cls, value: str) -> str:
        canonical = normalise_skill(value)
        if not canonical:
            raise ValueError("a catalog entry needs a skill name")
        return canonical

    @field_validator("tools")
    @classmethod
    def _tools_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)

    @property
    def block_reason(self) -> SkillBlockReason | None:
        """Why this entry may not be attached, or ``None`` when it may.

        The order is the rule: the ``dangerous`` verdict is read before the
        approval flag, so an approved dangerous skill is still refused.
        """
        if self.verdict is SkillScanVerdict.DANGEROUS:
            return SkillBlockReason.DANGEROUS
        if self.verdict is SkillScanVerdict.UNSCANNED:
            return SkillBlockReason.UNSCANNED
        if self.quarantined and not self.approved:
            return SkillBlockReason.QUARANTINED
        return None


@implements("COM-080")
class SkillCatalog(BaseModel):
    """The skills a composed role may be built from, and nothing else."""

    model_config = ConfigDict(frozen=True)

    entries: tuple[SkillCatalogEntry, ...] = ()

    @classmethod
    def of(cls, *entries: SkillCatalogEntry) -> SkillCatalog:
        """The catalog of ``entries`` — the shorthand callers read better with."""
        return cls(entries=entries)

    def get(self, name: str) -> SkillCatalogEntry | None:
        """The entry under ``name``, matched canonically; ``None`` if absent."""
        canonical = normalise_skill(name)
        for entry in self.entries:
            if entry.name == canonical:
                return entry
        return None

    def __contains__(self, name: str) -> bool:
        return self.get(name) is not None


@implements("COM-080")
class BlockedSkill(BaseModel):
    """A required skill the gate refused, with the reason it gives back."""

    model_config = ConfigDict(frozen=True)

    skill: str
    reason: SkillBlockReason
    #: The reason in plain words — what a journal entry or an escalation says.
    detail: str

    @property
    def justification(self) -> str:
        """The refusal as one line."""
        return f"{self.skill}: {self.detail}"


@implements("COM-080")
def check_skill(
    name: str,
    catalog: SkillCatalog,
    *,
    prohibitions: Sequence[str] = (),
) -> BlockedSkill | None:
    """Run ``name`` through the catalog gate; ``None`` means it may be attached.

    The four refusals, in the order they are taken: absent from the catalog,
    scanned ``dangerous``, never scanned, still in quarantine. A fifth
    follows from the project: a skill whose every tool the project prohibits
    grants the role nothing it may use, so it is refused too.

    Pure: the catalog is data the caller passes in.


    """
    canonical = normalise_skill(name)
    entry = catalog.get(canonical)
    if entry is None:
        return BlockedSkill(
            skill=canonical or name.strip(),
            reason=SkillBlockReason.NOT_IN_CATALOG,
            detail=(
                "not in the skills catalog — a composed role holds catalog skills only"
            ),
        )

    reason = entry.block_reason
    details = {
        SkillBlockReason.DANGEROUS: (
            "the security scan marked it dangerous; no approval lifts that verdict"
        ),
        SkillBlockReason.UNSCANNED: (
            "the security scan has not run on it yet, so it stays out of the role"
        ),
        SkillBlockReason.QUARANTINED: (
            "it is in quarantine and no human has approved it"
        ),
    }
    if reason is not None:
        return BlockedSkill(skill=canonical, reason=reason, detail=details[reason])

    banned = set(_distinct(prohibitions))
    if entry.tools and all(tool in banned for tool in entry.tools):
        return BlockedSkill(
            skill=canonical,
            reason=SkillBlockReason.PROHIBITED_TOOLS,
            detail=(
                "every tool it grants is prohibited by the project: "
                f"{', '.join(entry.tools)}"
            ),
        )
    return None


# ── the role and its rules ─────────────────────────────────────────────


@implements("COM-080")
class AttachedSkill(BaseModel):
    """A catalog skill as it sits on a role: its name and the tools it grants.

    The tools are copied from the catalog when the role is composed, so the
    role's rights can be derived — and checked — without the catalog at hand.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    tools: tuple[str, ...] = ()

    @classmethod
    def from_catalog(cls, entry: SkillCatalogEntry) -> AttachedSkill:
        """The attachable half of a catalog entry."""
        return cls(name=entry.name, tools=entry.tools)

    @field_validator("name")
    @classmethod
    def _canonical(cls, value: str) -> str:
        canonical = normalise_skill(value)
        if not canonical:
            raise ValueError("an attached skill needs a name")
        return canonical

    @field_validator("tools")
    @classmethod
    def _tools_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)


@implements("ENT-007", "COM-080")
class RoleMemory(BaseModel):
    """The role's memory configuration — same shape as the registry's policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    personal: bool = True
    customer: Literal["none", "read", "write"] = "read"
    episodic: bool = True


@implements("ENT-007", "COM-080")
class RoleDelegation(BaseModel):
    """Who the role may delegate to, and how deep.

    The targets are role names, kept in declaration order with the blanks
    dropped and the duplicates collapsed — a target nobody can name is not a
    target. The two limits are counts, so a negative one is a schema error
    rather than a rule that silently never fires: ``max_depth: 0`` is the way
    to say "this role delegates to nobody".



    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The roles this one may hand work to, in declaration order.
    may_delegate_to: tuple[str, ...] = ()
    #: How many levels of delegation may hang below this role; 0 is none.
    max_depth: int = Field(default=1, ge=0)
    #: How many subtasks it may have out at one level.
    max_children: int = Field(default=2, ge=0)

    @field_validator("may_delegate_to")
    @classmethod
    def _targets_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)


@implements("COM-107")
class StoredRoleVector(BaseModel):
    """The role's point in the SOUL × skills space, as it is stored.

    COM-107's «role vector = vector of its skills + embedding of the core of SOUL», kept
    with the record so a search over the whole store is arithmetic over one
    array per role rather than a walk over pairs. :attr:`values` is the
    concatenation in that order — the multi-hot skill part first,
    :attr:`skill_dim` coordinates of it, then the SOUL core,
    :attr:`soul_dim` of it — which is why both halves are sized here: the
    values alone could not be read back apart.

    :attr:`fingerprint` is what makes the stored copy trustworthy: the digest
    of the three inputs the vector was built from (the axes of the space, the
    role's skill set, its SOUL core), so a vector built before any of them
    moved is recognised as stale rather than believed. Building it, comparing
    it and rebuilding it are
    :mod:`src.delegation.role_index`'s — this module only holds the field.

    An empty record (no values, no fingerprint) is a role whose vector has
    never been computed, which is the state every role stored before COM-107
    reads back in.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The skill part followed by the SOUL core, one array.
    values: tuple[float, ...] = ()
    #: How many leading coordinates are the multi-hot skill vector.
    skill_dim: int = Field(default=0, ge=0)
    #: How many trailing coordinates are the SOUL core embedding.
    soul_dim: int = Field(default=0, ge=0)
    #: The digest of the space, the skill set and the SOUL core it was built
    #: from; empty when the vector was never computed.
    fingerprint: str = ""
    #: Skills the role holds that the space has no axis for — carried rather
    #: than dropped, since they are competences the index cannot see.
    off_space_skills: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sized(self) -> StoredRoleVector:
        if len(self.values) != self.skill_dim + self.soul_dim:
            raise ValueError(
                f"a role vector of {len(self.values)} coordinates cannot be "
                f"{self.skill_dim} skill and {self.soul_dim} SOUL ones: the two "
                "halves are what the values are read back apart by"
            )
        return self

    @property
    def dimension(self) -> int:
        """How many coordinates the vector has in total."""
        return len(self.values)

    @property
    def is_empty(self) -> bool:
        """Whether the vector was never computed for this role."""
        return not self.fingerprint

    @property
    def skill_part(self) -> tuple[float, ...]:
        """The multi-hot skill half of the vector."""
        return self.values[: self.skill_dim]

    @property
    def soul_part(self) -> tuple[float, ...]:
        """The SOUL core half of the vector."""
        return self.values[self.skill_dim :]


@implements("COM-081")
class RoleProvenance(BaseModel):
    """Where a composed role came from: who composed it, for what, and when.

    ``task`` is kept canonical (:func:`task_key`), because it is what a later
    task is matched against when the manager asks whether a role for this work
    already exists. An empty ``task`` means the role was not composed for one
    particular task and so is never matched by that route.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The manager that composed the role, e.g. ``"delivery-coordinator"``.
    composed_by: str = ""
    #: The task the role was composed for, canonicalised by :func:`task_key`.
    task: str = ""
    #: When it was composed, ISO-8601, as written.
    composed_at: str = ""

    @field_validator("task")
    @classmethod
    def _canonical_task(cls, value: str) -> str:
        return task_key(value)

    @implements("COM-081")
    def matches_task(self, task: str) -> bool:
        """Whether this role was composed for ``task``."""
        key = task_key(task)
        return bool(key) and self.task == key


@implements("WID-042")
class RoleOrigin(StrEnum):
    """Where a role came from — the mark the Agents tree reads off the record.

    :attr:`COMPOSED` is a role a manager built; :attr:`DECLARED` is one the
    methodology, a plugin or ``agents.yaml`` declares. Only the first is kept
    in ``agents.composed.yaml``, which is why a record there that says
    otherwise is a schema error rather than a role shown without its mark.


    """

    #: Built by a manager — shown in the tree with the ``composed`` mark.
    COMPOSED = "composed"
    #: Declared by the methodology, a plugin or ``agents.yaml``.
    DECLARED = "declared"


@implements("COM-110")
class RoleStructuralType(StrEnum):
    """Where a role stands in the graph over the points of the role space.

    Four positions, and a role holds exactly one of them: the manager of a
    queue hands work out, the executor does it, the verifier checks it, the
    analyst reads the domain. The type says nothing about *what* the role can
    do — that is its skills — only about the edges it takes part in, which is
    why it is a graph over the points and not a coordinate of one: it is
    folded neither into the SOUL core nor into the skill vector.


    """

    #: Holds a queue and hands the work in it out.
    QUEUE_MANAGER = "queue-manager"
    #: Does the work it is handed.
    EXECUTOR = "executor"
    #: Checks somebody else's work (COM-109 keeps it at a distance).
    VERIFIER = "verifier"
    #: Reads the domain and writes what the work is about.
    ANALYST = "analyst"


@implements("WID-042")
class RoleJournalRef(BaseModel):
    """The ``team/composed`` record that justifies a composed role's creation.

    The address of a journal record is its ``seq``
    (:class:`src.journal.models.JournalEvent`), so that is what is stored; the
    kind is kept beside it so a reader of the file knows what it points at
    without consulting this module. An empty ref (``seq`` unset) is a role
    whose journal entry is not known — an older record, or one composed before
    the entry was written — and reads back as no link rather than a broken one.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The journal kind the justification was written under.
    kind: str = COMPOSED_JOURNAL_KIND
    #: The record's sequence number, or ``None`` when there is no link.
    seq: int | None = Field(default=None, ge=1)

    @property
    def is_set(self) -> bool:
        """Whether the ref points at a journal record."""
        return self.seq is not None

    def __str__(self) -> str:
        """The link as one token, e.g. ``team/composed#12``; ``""`` when unset."""
        return f"{self.kind}#{self.seq}" if self.seq is not None else ""


class Author(StrEnum):
    """Who is writing — the distinction the SOUL field is protected by."""

    HUMAN = "human"
    AGENT = "agent"


@implements("ENT-007")
class SoulWriteAction(StrEnum):
    """What an agent's refused write to the SOUL field would have done.

    The distinction the audit record keeps: :attr:`CREATE` is an agent filling
    in a SOUL description where there was none — which is how a composed role
    would acquire an identity nobody wrote — and :attr:`MODIFY` is an agent
    changing (or wiping out) one a human had already written.


    """

    #: The role had no SOUL description and the write would have given it one.
    CREATE = "create"
    #: The role had one and the write would have changed or emptied it.
    MODIFY = "modify"


@implements("ENT-007", "COM-054", "COM-101", "COM-483")
class SoulWriteError(PermissionError):
    """An agent tried to write a role's SOUL, which only a human may write.

    The one exception every refused SOUL write raises — the role-spec
    ``identity`` field, the composed-roles file and the SOUL identity file
    on disk all go through this single class rather than each keeping its
    own — so whoever journals the refusal (:data:`SOUL_WRITE_REJECTED_KIND`,
    also the one journal event kind every refusal produces, through
    :func:`~src.delegation.role_store.audit_soul_rejection`) does not have to
    branch on where the write came from. It carries what the audit record
    needs — :attr:`role_name`, :attr:`action`, :attr:`author` and, when the
    write targets a file on disk, :attr:`path` — so the auditor does not have
    to parse the message back.





    """

    def __init__(
        self,
        message: str,
        *,
        role_name: str = "",
        action: SoulWriteAction = SoulWriteAction.MODIFY,
        author: Author = Author.AGENT,
        path: str = "",
    ) -> None:
        super().__init__(message)
        #: The composed role whose SOUL field the write was aimed at.
        self.role_name = role_name
        #: Whether the write would have created a SOUL description or changed one.
        self.action = action
        #: Who attempted it — never a human, or it would not have been refused.
        self.author = author
        #: The SOUL file path the write was aimed at, when there is one on disk.
        self.path = path


@implements("WID-042")
class OwnerOnlyError(PermissionError):
    """An agent tried to write a field only the owner may write.

    The owner's switch over a composed role and its archive flag: an agent
    cannot turn a role it dislikes off, nor archive one out of the tree.


    """


class RightsWidenedError(ValueError):
    """A stored role claimed more than its skills grant, or dropped a prohibition."""


#: What each required field is for, quoted back when one is left out.
_REQUIRED_FIELD_HELP: dict[str, str] = {
    "name": "'name' is the role's unique id and the key it is stored under",
    "purpose": "'purpose' states in one line what the role is for",
}


@implements("ENT-007")
def _missing_required(values: dict[str, Any]) -> tuple[str, ...]:
    """The required fields of ``values`` that are absent or blank.

    A value of the wrong type is not "missing" — ``purpose: 123`` has been
    filled in, badly — so it is left to the model's own validation to report
    as a type error rather than being called an omission here.


    """
    return tuple(
        field
        for field, value in values.items()
        if value is None or (isinstance(value, str) and not value.strip())
    )


@implements("ENT-007", "COM-081")
class RoleSchemaError(ValueError):
    """A stored record does not match the RoleSpec schema.

    An unknown key, a section that is not a mapping, a field of the wrong
    type. Raised rather than tolerated: ``agents.composed.yaml`` is written by
    the managers, so a record that does not fit the schema is a defect, not an
    older spelling to be guessed at.



    """


@implements(
    "ENT-007",
    "COM-080",
    "COM-081",
    "COM-082",
    "COM-107",
    "COM-109",
    "COM-110",
    "WID-042",
)
class RoleSpec(BaseModel):
    """ENT-007's composed role: the record kept in ``agents.composed.yaml``.

    Seven fields, of which one is the human's (:attr:`identity`) and one is
    not a field at all: :attr:`permissions` is derived from the attached
    skills every time it is read, so a role cannot hold a right no skill of
    its own grants. :attr:`prohibitions` comes down from the project and is
    subtracted from that derivation, which is why inheriting a prohibition
    can only ever narrow the role.

    Two of the seven are required of a *stored* record — :attr:`name`, which
    the file is keyed by, and :attr:`purpose`, without which nobody reading
    the file can tell what the role is for. They are
    :attr:`REQUIRED_YAML_KEYS`, checked by :meth:`assert_storable` on the way
    out and by :meth:`from_yaml_dict` on the way in.

    :attr:`provenance` and :attr:`owner_enabled` come from COM-081: the first
    records which manager composed the role for which task, so the same task
    reuses it instead of composing a duplicate; the second is the owner's
    switch, on by default and never flipped by an agent.

    :attr:`origin`, :attr:`journal` and :attr:`archived` come from WID-042 and
    are what the Agents tree shows: the ``composed`` mark, the link to the
    ``team/composed`` record justifying the role, and the flag the tree hides
    by default. Together with :attr:`owner_enabled` they make
    :attr:`selectable` — a role the ``delegate`` skill's ``select`` step may
    still choose.

    :attr:`structural_type` and :attr:`parent` come from COM-110 and are the
    stored attributes that are not coordinates: they place the role in the
    graph over the points of the space (:data:`NON_COORDINATE_FIELDS`), which
    is why the SOUL core is folded from :attr:`soul_core_source` — the identity
    alone — and the skill vector is built from :attr:`skill_names` alone. Both
    are also where a prohibition the role cannot lift comes from: the
    effective-permission service
    (:func:`src.delegation.role_permissions.effective_permissions`) reads the
    parent chain and the structural type's own list and subtracts them from
    what the skills grant.

    :attr:`owner` comes from COM-082 and names who the role belongs to, since
    archiving is reversible «by the owner»: the flag is set on a record that
    keeps every other field, and the owner is who may set it back.

    :attr:`vector` comes from COM-107 and is the only *derived* section of the
    record: the role's point in the SOUL × skills space
    (:class:`StoredRoleVector`), built from :attr:`skills` and
    :attr:`soul_core_source` and rebuilt whenever either of them moves. It is
    stored because a search for the nearest role reads every role's point at
    once, and it carries the fingerprint of its own inputs so a copy that went
    stale is recognised instead of believed.

    :attr:`merged_into` comes from COM-109 and is the record's tombstone: the
    role two points closer than the merge threshold were collapsed into. It is
    empty on every role that is a point of its own, and a record that carries
    it keeps everything else it had while leaving :attr:`selectable` — the work
    goes to the surviving point, and a reference stored against the old name
    resolves through the tombstone
    (:func:`src.delegation.role_store.resolve_role_name`).

    Frozen, like everything else in this package: a change is a new record
    (:meth:`inherit`, :func:`set_identity`, :func:`set_owner_enabled`,
    :func:`set_archived`), which is also what makes the ``team/composed``
    journal able to quote the record it decided on.









    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The fields an agent may never write — the SOUL description.
    HUMAN_ONLY_FIELDS: ClassVar[tuple[str, ...]] = ("identity",)

    #: The fields that are stored with the role and take no part in its
    #: position in the SOUL × model × skills space: the structural type is
    #: metadata of the graph drawn over the points (COM-110).
    NON_COORDINATE_FIELDS: ClassVar[tuple[str, ...]] = ("structural_type", "parent")

    #: The fields only the owner may write — the switch, the archive flag and
    #: the owner of the role itself (COM-082).
    OWNER_ONLY_FIELDS: ClassVar[tuple[str, ...]] = (
        "owner_enabled",
        "archived",
        "owner",
    )

    #: Every key a stored record may carry; anything else is a schema error.
    #: ``permissions`` is derived, written out for the reader and checked back
    #: on load rather than assigned from.
    YAML_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "name",
            "purpose",
            "identity",
            "skills",
            "llm",
            "memory",
            "delegation",
            "prohibitions",
            "permissions",
            "provenance",
            "owner_enabled",
            "origin",
            "journal",
            "archived",
            "pinned",
            "owner",
            "last_delegated_at",
            "structural_type",
            "parent",
            "vector",
            "merged_into",
        }
    )

    #: The keys a stored record cannot leave out. Everything else has a
    #: defensible default; these two do not — an unnamed record has no place
    #: in the file's mapping and a purposeless one says nothing about itself.
    REQUIRED_YAML_KEYS: ClassVar[tuple[str, ...]] = ("name", "purpose")

    #: The role's unique id, canonical like a skill name.
    name: str
    #: What the role is for, in one line.
    purpose: str = ""
    #: The SOUL description. Written by a human only, through
    #: :func:`set_identity`; the composer always leaves it empty.
    identity: str = Field(default="", json_schema_extra={"human_only": True})
    skills: tuple[AttachedSkill, ...] = ()
    llm: RoleLLM = RoleLLM()
    memory: RoleMemory = RoleMemory()
    delegation: RoleDelegation = RoleDelegation()
    #: The project's prohibitions, inherited. Never weakened here.
    prohibitions: tuple[str, ...] = ()
    #: Who composed the role, for which task, and when.
    provenance: RoleProvenance = RoleProvenance()
    #: The owner's switch over a machine-composed role. Owner-only: off keeps
    #: the record and only takes the role out of ``select`` and delegation.
    owner_enabled: bool = True
    #: Where the role came from; ``composed`` for every record in this file.
    origin: RoleOrigin = RoleOrigin.COMPOSED
    #: The ``team/composed`` record justifying the role's creation.
    journal: RoleJournalRef = RoleJournalRef()
    #: Archived roles are hidden from the tree unless asked for. Owner-only.
    archived: bool = False
    #: Pinned roles are protected from automatic archival by the curator.
    pinned: bool = False
    #: Who the role belongs to and may therefore archive it or bring it back.
    #: Empty means nobody in particular — the project's owner. Owner-only.
    owner: str = ""
    #: When the ``delegate`` step last handed a subtask to this role, ISO-8601
    #: UTC; empty on a role nothing has been delegated to yet. Written by the
    #: handover (:func:`mark_delegated`), read by COM-082's curator as the
    #: activity the inactivity threshold is measured against.
    last_delegated_at: str = ""
    #: Where the role stands in the graph over the space's points. Stored with
    #: the record, never folded into the SOUL core and never a coordinate of
    #: the skill vector. A record stored without it is an executor — the role
    #: that only does the work it is handed.
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR
    #: COM-110's edge of that same graph: the role this one was derived from,
    #: canonical like any other role name, empty when the role hangs under
    #: nothing. It grants nothing — competences come from :attr:`skills` alone
    #: — and only ever narrows: the parent's prohibitions come down onto this
    #: role and no skill of its own lifts them
    #: (:func:`src.delegation.role_permissions.effective_permissions`).
    parent: str = ""
    #: COM-107's point of the role in the SOUL × skills space: the skill
    #: vector and the SOUL core embedding, concatenated. Derived from
    #: :attr:`skills` and :attr:`soul_core_source`, so it is rebuilt whenever
    #: either moves (:func:`src.delegation.role_index.recompute_role_vector`)
    #: and is empty until it is computed the first time.
    vector: StoredRoleVector = StoredRoleVector()
    #: COM-109's tombstone: the role this one was merged into, canonical like
    #: any other role name. Empty for every role that is a point of its own;
    #: filled on the records deduplication collapsed, which keep every field
    #: they had and stop being selectable, so a reference stored against the
    #: old name still resolves (:func:`src.delegation.role_store.resolve_role_name`)
    #: instead of pointing at nothing.
    merged_into: str = ""

    @field_validator("parent")
    @classmethod
    @implements("COM-110")
    def _canonical_parent(cls, value: str, info: ValidationInfo) -> str:
        """The parent's name, canonical; a role is never its own parent.

        A record pointing at itself would make the prohibition chain a loop
        and, read carelessly, a role that inherits nothing — so it is a schema
        error rather than an edge the resolver has to survive.


        """
        parent = normalise_skill(value)
        if parent and parent == info.data.get("name"):
            raise ValueError(
                f"role {parent!r} cannot be its own parent: the prohibitions it "
                "would inherit are the ones it already holds"
            )
        return parent

    @field_validator("merged_into")
    @classmethod
    def _canonical_merge_target(cls, value: str, info: ValidationInfo) -> str:
        target = normalise_skill(value)
        if target and target == info.data.get("name"):
            raise ValueError(
                f"role {target!r} cannot be merged into itself: a tombstone "
                "pointing at its own record resolves to nothing"
            )
        return target

    @field_validator("name")
    @classmethod
    def _canonical(cls, value: str) -> str:
        canonical = normalise_skill(value)
        if not canonical:
            raise ValueError("a composed role needs a name")
        return canonical

    @field_validator("skills")
    @classmethod
    def _skills_distinct(
        cls, value: tuple[AttachedSkill, ...]
    ) -> tuple[AttachedSkill, ...]:
        seen: dict[str, AttachedSkill] = {}
        for skill in value:
            seen.setdefault(skill.name, skill)
        return tuple(seen.values())

    @field_validator("prohibitions")
    @classmethod
    def _prohibitions_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct(value)

    # ── the schema's other names for two fields ────────────────────────

    @property
    @implements("COM-081")
    def id(self) -> str:
        """The role's id — :attr:`name`, which is what the file is keyed by."""
        return self.name

    @property
    @implements("COM-081")
    def inherited_prohibitions(self) -> tuple[str, ...]:
        """The project prohibitions this role carries — :attr:`prohibitions`."""
        return self.prohibitions

    @property
    @implements("COM-110")
    def soul_core_source(self) -> str:
        """The prose the role's SOUL core is folded from: :attr:`identity`, alone.

        Whoever embeds the core embeds this and nothing else. The structural
        type is deliberately not part of it: it places the role in the graph
        over the points, so folding it into the core would move the role along
        the SOUL axis and make two verifiers of different souls look alike —
        or, worse, let COM-109's independence rule be satisfied by a job title.


        """
        return self.identity

    @property
    @implements("WID-042")
    def is_composed(self) -> bool:
        """Whether the role carries the ``composed`` mark the tree shows."""
        return self.origin is RoleOrigin.COMPOSED

    @property
    @implements("WID-042")
    def journal_ref(self) -> str:
        """The ``team/composed`` link as one token, ``""`` when there is none.

        What the tree renders beside the role: ``team/composed#12``.


        """
        return str(self.journal)

    @property
    @implements("COM-109")
    def merged(self) -> bool:
        """Whether this record was collapsed into another role by COM-109.

        A merged record is a tombstone: it keeps every field it had — so the
        history of what it was stays readable — and names the point it became
        part of in :attr:`merged_into`.


        """
        return bool(self.merged_into)

    @property
    @implements("WID-042", "COM-109")
    def selectable(self) -> bool:
        """Whether ``select`` may still choose this role.

        A role the owner switched off — or archived — takes no delegated work,
        while its record stays in the file untouched. Neither does a role
        deduplication merged away (COM-109): the work goes to the point it was
        merged into, which is where its skills now are.



        """
        return self.owner_enabled and not self.archived and not self.merged

    @implements("COM-081")
    def composed_for(self, task: str) -> bool:
        """Whether this role was composed for ``task``, however it is spelled.

        The reuse test: a manager holding a new task asks the loaded roles
        this before composing anything, and a role that answers yes is
        delegated to instead of a second one being written.


        """
        return self.provenance.matches_task(task)

    # ── derived rights ─────────────────────────────────────────────────

    @property
    def skill_names(self) -> tuple[str, ...]:
        """The names of the attached skills, in attachment order."""
        return tuple(skill.name for skill in self.skills)

    @property
    def granted_tools(self) -> tuple[str, ...]:
        """Every tool the attached skills grant, before prohibitions."""
        return _distinct(tool for skill in self.skills for tool in skill.tools)

    @property
    def permissions(self) -> tuple[str, ...]:
        """The role's rights: the skills' tools, less the prohibitions.

        Derived on every read rather than stored, which is what makes "only
        the tools of its skills and nothing beyond" a property of the record
        instead of a promise about how it was written.
        """
        banned = set(self.prohibitions)
        return tuple(tool for tool in self.granted_tools if tool not in banned)

    @property
    def withheld_tools(self) -> tuple[str, ...]:
        """Tools a skill grants that a prohibition takes back."""
        banned = set(self.prohibitions)
        return tuple(tool for tool in self.granted_tools if tool in banned)

    def may_use(self, tool: str) -> bool:
        """Whether ``tool`` is among the role's derived permissions."""
        return tool.strip() in set(self.permissions)

    # ── the prohibition rule ───────────────────────────────────────────

    @implements("COM-080")
    def inherit(self, project_prohibitions: Sequence[str]) -> RoleSpec:
        """Return the role with ``project_prohibitions`` added to its own.

        Union, never replacement: inheriting can only narrow a role, so a
        project that adds a prohibition adds it to every composed role and no
        role can hand it back.


        """
        return self.model_copy(
            update={
                "prohibitions": _distinct((*self.prohibitions, *project_prohibitions))
            }
        )

    def missing_prohibitions(
        self, project_prohibitions: Sequence[str]
    ) -> tuple[str, ...]:
        """The project prohibitions this role does not carry, in project order."""
        held = set(self.prohibitions)
        return tuple(
            item for item in _distinct(project_prohibitions) if item not in held
        )

    @implements("COM-080")
    def assert_inherits(self, project_prohibitions: Sequence[str]) -> None:
        """Raise :class:`RightsWidenedError` if a project prohibition was dropped."""
        missing = self.missing_prohibitions(project_prohibitions)
        if missing:
            raise RightsWidenedError(
                f"role {self.name!r} dropped project prohibitions: {', '.join(missing)}"
            )

    # ── serialisation ──────────────────────────────────────────────────

    @implements("ENT-007")
    def assert_storable(self) -> None:
        """Raise :class:`RoleSchemaError` unless every required field is filled.

        The same rule :meth:`from_yaml_dict` reads a record under, applied
        before one is written: a record the store would refuse to load back
        never reaches the file in the first place.


        """
        missing = _missing_required({"name": self.name, "purpose": self.purpose})
        if missing:
            raise RoleSchemaError(
                f"composed role {self.name!r} cannot be stored without "
                f"{', '.join(missing)}: "
                + "; ".join(_REQUIRED_FIELD_HELP[field] for field in missing)
            )

    @implements("ENT-007", "COM-080", "COM-107", "COM-110")
    def to_yaml_dict(self) -> dict[str, Any]:
        """The role as it is written into ``agents.composed.yaml``.

        ``permissions`` is written out with the record even though it is
        derived: a reader of the file should see the rights without having to
        recompute them, and :meth:`from_yaml_dict` checks the list back
        against the skills rather than trusting it.

        ``vector`` is written out the same way and for the same reason
        ``permissions`` is: it is derived, and a reader of the file should see
        the point the role occupies — and the fingerprint that says what it was
        derived from — without recomputing it (COM-107).





        """
        return {
            "name": self.name,
            "purpose": self.purpose,
            "identity": self.identity,
            "skills": [
                {"name": skill.name, "tools": list(skill.tools)}
                for skill in self.skills
            ],
            "llm": {
                "model": self.llm.model,
                "effort": self.llm.effort,
                "params": dict(self.llm.params),
            },
            "memory": {
                "personal": self.memory.personal,
                "customer": self.memory.customer,
                "episodic": self.memory.episodic,
            },
            "delegation": {
                "may_delegate_to": list(self.delegation.may_delegate_to),
                "max_depth": self.delegation.max_depth,
                "max_children": self.delegation.max_children,
            },
            "prohibitions": list(self.prohibitions),
            "permissions": list(self.permissions),
            "provenance": {
                "composed_by": self.provenance.composed_by,
                "task": self.provenance.task,
                "composed_at": self.provenance.composed_at,
            },
            "owner_enabled": self.owner_enabled,
            "origin": self.origin.value,
            "journal": {"kind": self.journal.kind, "seq": self.journal.seq},
            "archived": self.archived,
            "pinned": self.pinned,
            "owner": self.owner,
            "last_delegated_at": self.last_delegated_at,
            "structural_type": self.structural_type.value,
            "parent": self.parent,
            "vector": {
                "values": list(self.vector.values),
                "skill_dim": self.vector.skill_dim,
                "soul_dim": self.vector.soul_dim,
                "fingerprint": self.vector.fingerprint,
                "off_space_skills": list(self.vector.off_space_skills),
            },
            "merged_into": self.merged_into,
        }

    @classmethod
    @implements(
        "ENT-007",
        "COM-080",
        "COM-081",
        "COM-082",
        "COM-107",
        "COM-109",
        "COM-110",
        "WID-042",
    )
    def from_yaml_dict(
        cls, data: dict[str, Any], *, name: str | None = None
    ) -> RoleSpec:
        """Read a role back, refusing a ``permissions:`` list that was widened.

        ``name`` is the mapping key the record was stored under; it wins over
        a ``name:`` inside the record, since the key is what the file is
        indexed by. A stored ``permissions:`` list that does not match the one
        the skills derive raises :class:`RightsWidenedError` — editing the file is
        not a way to grant a role a tool none of its skills hold.

        Everything else the record gets wrong raises :class:`RoleSchemaError`:
        an unknown key, a required key left out, a section that is not a
        mapping, a skill that is not a mapping, a field of the wrong type.
        Each of those says which key it is about, because the file is edited
        by hand as often as it is written by a manager.

        WID-042's three keys are the migration path for a file written before
        them: ``origin`` defaults to ``composed`` (which is what every record
        of this file is), ``journal`` to no link and ``archived`` to false, so
        an older ``agents.composed.yaml`` loads unchanged and gains the
        defaults the next time it is written. COM-082's ``owner`` and
        ``last_delegated_at`` are read the same way — absent means owned by
        nobody in particular and never delegated to, which is what every
        record written before the curator existed is — and so is
        COM-110's ``structural_type``, absent meaning ``executor``. A
        ``structural_type`` that is present and names no structural type is a
        schema error like any other bad value: a role placed nowhere in the
        graph is a defect of the file, not a role to be quietly re-placed.
        COM-110's ``parent`` is absent on every role that hangs under nothing,
        which is what a file written before the graph had edges reads back as.
        COM-107's ``vector`` is read the same way — absent means a point that
        was never computed, which is what every record written before it reads
        back as, and :mod:`src.delegation.role_index` computes on first use.
        COM-109's ``merged_into`` too: absent means a role that is a point of
        its own, which every record written before deduplication existed is.









        """
        if not isinstance(data, dict):
            raise RoleSchemaError("a composed role is a mapping")

        unknown = [key for key in data if key not in cls.YAML_KEYS]
        if unknown:
            raise RoleSchemaError(
                f"composed role {name or data.get('name') or '?'!r} has unknown "
                f"keys: {', '.join(sorted(map(str, unknown)))}; "
                f"the schema is: {', '.join(sorted(cls.YAML_KEYS))}"
            )

        missing = _missing_required(
            {
                "name": name if name is not None else data.get("name"),
                "purpose": data.get("purpose"),
            }
        )
        if missing:
            raise RoleSchemaError(
                f"composed role {name or data.get('name') or '?'!r} is missing "
                f"{', '.join(missing)}: "
                + "; ".join(_REQUIRED_FIELD_HELP[field] for field in missing)
            )

        raw_skills = data.get("skills") or []
        if not isinstance(raw_skills, list):
            raise RoleSchemaError("'skills' is a list of mappings")
        for raw in raw_skills:
            if not isinstance(raw, dict):
                raise RoleSchemaError(f"'skills' holds a non-mapping entry: {raw!r}")

        origin = data.get("origin", RoleOrigin.COMPOSED.value)
        if origin != RoleOrigin.COMPOSED.value:
            raise RoleSchemaError(
                f"composed role {name or data.get('name') or '?'!r} is stored with "
                f"origin {origin!r}; the composed file holds "
                f"{RoleOrigin.COMPOSED.value!r} roles only"
            )

        try:
            skills = tuple(
                AttachedSkill(
                    name=raw.get("name", ""),
                    tools=tuple(raw.get("tools") or ()),
                )
                for raw in raw_skills
            )
            role = cls(
                name=name or data.get("name", ""),
                purpose=data.get("purpose", "") or "",
                identity=data.get("identity", "") or "",
                skills=skills,
                llm=RoleLLM(**_section(data, "llm")),
                memory=RoleMemory(**_section(data, "memory")),
                delegation=RoleDelegation(**_section(data, "delegation")),
                prohibitions=tuple(data.get("prohibitions") or ()),
                provenance=RoleProvenance(**_section(data, "provenance")),
                owner_enabled=data.get("owner_enabled", True),
                origin=RoleOrigin(origin),
                journal=RoleJournalRef(**_section(data, "journal")),
                archived=data.get("archived", False),
                pinned=data.get("pinned", False),
                owner=data.get("owner", "") or "",
                last_delegated_at=data.get("last_delegated_at", "") or "",
                structural_type=data.get("structural_type")
                or RoleStructuralType.EXECUTOR,
                parent=data.get("parent", "") or "",
                vector=StoredRoleVector(**_section(data, "vector")),
                merged_into=data.get("merged_into", "") or "",
            )
        except ValidationError as exc:
            raise RoleSchemaError(
                f"composed role {name or data.get('name') or '?'!r} does not match "
                f"the RoleSpec schema: {exc}"
            ) from exc

        stored = data.get("permissions")
        if stored is not None:
            claimed = _distinct(stored)
            if claimed != role.permissions:
                extra = [tool for tool in claimed if tool not in role.permissions]
                raise RightsWidenedError(
                    f"role {role.name!r} claims permissions its skills do not "
                    f"grant: {', '.join(extra) if extra else 'a different set'}"
                )
        return role


@implements("COM-081")
def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    """The ``key`` sub-mapping of a stored record, ``{}`` when it is absent.

    A present section of any other shape is a schema error — silently reading
    it as empty would turn a broken record into a role with defaults.


    """
    section = data.get(key)
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise RoleSchemaError(f"{key!r} is a mapping, got {type(section).__name__}")
    return section


@implements("ENT-007", "COM-080")
def set_identity(role: RoleSpec, identity: str, *, author: Author) -> RoleSpec:
    """Write the role's SOUL description — only ever on behalf of a human.

    The one writer of :attr:`RoleSpec.identity`. An agent author is refused
    with :class:`SoulWriteError` rather than silently ignored, so the
    attempt is visible to whoever journals it.



    """
    written = role.model_copy(update={"identity": identity})
    assert_soul_write_allowed(written, stored_identity=role.identity, author=author)
    return written


@implements("ENT-007", "COM-483")
def assert_soul_write_allowed(
    role: RoleSpec,
    *,
    stored_identity: str | None,
    author: Author,
    path: str = "",
) -> None:
    """Refuse an agent-originated create or change of a role's SOUL description.

    The rule of ENT-007 held over the *write path* rather than over one setter:
    whatever built the record, a save by an agent may carry only the SOUL
    description that is already stored. ``stored_identity`` is what the file
    holds for this role — ``None`` when there is no record yet, which makes any
    non-empty ``identity`` a creation — and an agent that leaves it exactly as
    it is writes the rest of the record freely, since a manager extending a
    role's skills is not touching its soul.

    Emptying a human's SOUL description counts as changing it: a role an agent
    could blank out is a role an agent could then fill in.

    A human (the owner, or a person editing through the UI) is not checked at
    all — the field is theirs.



    """
    if author is Author.HUMAN:
        return
    previous = stored_identity or ""
    if role.identity == previous:
        return
    action = SoulWriteAction.MODIFY if previous else SoulWriteAction.CREATE
    verb = "change the" if previous else "create a"
    raise SoulWriteError(
        f"identity (SOUL) of role {role.name!r} is written by a human only; "
        f"a write by {author.value} that would {verb} SOUL description is "
        f"rejected",
        role_name=role.name,
        action=action,
        author=author,
        path=path,
    )


@implements("WID-042")
def _assert_owner(role: RoleSpec, field: str, author: Author) -> None:
    """Refuse a write to an owner-only field by anyone but the owner."""
    if author is not Author.HUMAN:
        raise OwnerOnlyError(
            f"{field} of role {role.name!r} is set by the owner only; "
            f"a write by {author.value} is rejected"
        )


@implements("WID-042")
def set_owner_enabled(role: RoleSpec, enabled: bool, *, author: Author) -> RoleSpec:
    """Flip the owner's switch over a composed role — the owner's write only.

    Turning a role off is not a deletion: the record comes back with every
    other field it had, so the owner can turn it on again and nothing about
    the role had to be composed a second time. What the switch does change is
    :attr:`RoleSpec.selectable` — an off role is passed over by the
    ``delegate`` skill's ``select`` step and takes no delegated task.


    """
    _assert_owner(role, "the owner switch", author)
    return role.model_copy(update={"owner_enabled": enabled})


@implements("WID-042")
def set_archived(role: RoleSpec, archived: bool, *, author: Author) -> RoleSpec:
    """Archive a composed role, or bring it back — the owner's write only.

    Archiving hides the role from the Agents tree (which shows the archived
    ones only under their own filter) and takes it out of ``select``, again
    without touching the record itself.


    """
    _assert_owner(role, "the archive flag", author)
    return role.model_copy(update={"archived": archived})


@implements("COM-082")
def mark_delegated(role: RoleSpec, ts: str) -> RoleSpec:
    """Stamp the moment the ``delegate`` step handed a subtask to ``role``.

    The one writer of :attr:`RoleSpec.last_delegated_at`, and the only field
    of the record that is neither decided nor owned: the handover happened, so
    the stamp is a fact rather than a decision, and no author is checked. What
    reads it is COM-082's curator, which archives a role nothing has delegated
    to for longer than the configured threshold — so a handover that did not
    leave this stamp is a role drifting towards an archiving it did not earn.

    A blank ``ts`` is refused rather than silently read as "never delegated":
    the empty value is what an untouched record already carries, and writing
    it over a real moment would age a role that was just handed work.


    """
    stamp = ts.strip()
    if not stamp:
        raise ValueError(
            f"the delegation stamp of role {role.name!r} is a moment; an empty "
            "one is what a role nothing was ever delegated to carries, so it is "
            "not written over the moment the role was last handed work"
        )
    return role.model_copy(update={"last_delegated_at": stamp})


@implements("COM-082")
def set_owner(role: RoleSpec, owner: str, *, author: Author) -> RoleSpec:
    """Say who the role belongs to — the owner's write only.

    The owner is who an archived role can be restored by, so an agent that
    could name it could name itself and archive or restore at will; the write
    is refused with :class:`OwnerOnlyError` like the two flags beside it.


    """
    _assert_owner(role, "the owner", author)
    return role.model_copy(update={"owner": owner.strip()})
