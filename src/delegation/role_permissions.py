"""The rights a composed role actually runs with, as the runtime gets them.

ENT-007 ends on the one sentence about a composed role that is not a field of
the record: «Role permissions are derived automatically: a role has only
the tools of its skills and nothing more; project prohibitions are inherited by the role and cannot
be weakened at the level of RoleSpec». COM-110 says the same formula with
the inheritance spelled out: «role permissions are computed as the union of the permissions,
granted by its skills, minus inherited prohibitions (a prohibition inherited from a
parent role or structural type cannot be lifted by a skill)».

:mod:`src.delegation.role_spec` holds the first half over the *record* —
:attr:`~src.delegation.role_spec.RoleSpec.permissions` is derived from the
attached skills on every read and a stored ``permissions:`` list that claims
more is refused on load. This module is the effective-permission service: the
one place that answers "which tools may this role's run call", over every layer
that has a say, and the answer the runtime is handed instead of a list anybody
wrote down.

The formula, in the order the layers are applied.

grants
    The union of the tools the role's own catalog skills expose
    (:attr:`~src.delegation.role_spec.RoleSpec.granted_tools`). Only the
    role's skills grant: a parent role hands nothing down but its
    prohibitions, and a structural type hands nothing down at all.
inherited prohibitions
    Subtracted from the grants, whichever skill granted them
    (:func:`inherited_prohibitions`). Four sources, each recorded on the result
    as an :class:`InheritedProhibition` so a refusal can name where it came
    from: the record's own list, the parent chain, the structural type
    (:data:`STRUCTURAL_TYPE_PROHIBITIONS`) and the project's policy. None of
    them is liftable — a skill that grants a prohibited tool simply does not
    grant it here, which is COM-110's «cannot be lifted by a skill» as
    arithmetic rather than as a promise about how roles are written.

The layer COM-110 puts *after* this one — «methodology restrictions are applied
as a separate layer on top of the final permissions and can only narrow them» — is a separate
post-processing stage, :func:`restrict_by_methodology`: it never joins the four
layers :func:`inherited_prohibitions` collects, it narrows what comes out of
:func:`effective_permissions` once that formula is done, exactly the way
:meth:`RolePermissions.filter` narrows the runtime's tool surface — and the same
narrowing-only guarantee is asserted rather than merely documented.

Four functions, three of them pure.

:func:`inherited_prohibitions` collects the four layers with their provenance.

:func:`effective_permissions` is the formula itself, over data the caller
passes in — the role, the roles it hangs under, the project's list.

:func:`restrict_by_methodology` is the layer on top: given the set
:func:`effective_permissions` produced and a methodology's declared allow-list
for the role (or ``None`` when it declares none), it returns the same set
narrowed to that list — composable, since its result is again a
:class:`RolePermissions` that a second restriction can narrow further.

:func:`runtime_permissions` is that computation for a role the runtime is about
to launch, resolved off the project: the composed record and its parent chain
from ``agents.composed.yaml``
(:func:`~src.delegation.role_store.load_composed_roles`) and the prohibitions
from the project's skill policy
(:func:`~src.delegation.skill_catalog_service.load_policy`), narrowed by
``<project>/methodology.yaml``'s declared restriction for the role, if any.
All three are read off the project rather than trusted from the record, which
is what «cannot be weakened» means at run time — a record edited to drop
a prohibition, or one stored before the project or its parent added it, still
runs without the prohibited tool, because every layer is recomputed at the
launch. A name no composed record holds comes back as ``None`` — a *declared*
role (methodology, plugin, ``agents.yaml``) is not composed from catalog
skills and these rules say nothing about it.

The set this produces is what :func:`src.providers.mcp_access.build_mcp_access`
launches a composed role with, and what
:func:`src.delegation.role_composer.compose_role` states in the justification
it hands the ``team/composed`` journal, so the rights a composition reports and
the rights a launch gets are one computation rather than two.



"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.delegation.role_spec import RoleSpec, RoleStructuralType, normalise_skill
from src.delegation.role_store import load_composed_roles, resolve_role_name
from src.tracing import implements, implements_module

implements_module("ENT-007", "COM-110")


__all__ = [
    "STRUCTURAL_TYPE_PROHIBITIONS",
    "InheritedProhibition",
    "ProhibitionSource",
    "RolePermissions",
    "effective_permissions",
    "inherited_prohibitions",
    "parent_chain",
    "restrict_by_methodology",
    "runtime_permissions",
]

#: A running role carries the number of the slot it runs in — ``coder-2``,
#: ``analyst_3`` — while the composed record is stored under the role's own
#: name. The number is dropped before the record is looked up, so two slots of
#: one role run with one permission set rather than the second slot running
#: unrestricted because nothing was found under its name.
_SLOT_SUFFIX = re.compile(r"_\d+$")

#: What each structural type forbids the roles standing in it, whatever their
#: skills grant (COM-110). The type is a position in the graph over the space's
#: points, and these are the tools that position may not touch:
#:
#: * a **queue manager** hands work out and does not do it, so it writes
#:   neither files nor commands;
#: * an **executor** is the position the work is done in and forbids nothing of
#:   its own — what it may do is exactly what its skills grant;
#: * a **verifier** checks somebody else's work, so it may run it but may not
#:   edit it: a verifier able to fix what it found stops being a check on it
#:   (which is the same distance COM-109 keeps it at);
#: * an **analyst** reads the domain and writes what the work is about, not the
#:   code it is done in.
#:
#: Data rather than a rule in code: every function here takes the mapping as an
#: argument, so a project that places its types differently passes its own.
STRUCTURAL_TYPE_PROHIBITIONS: Mapping[RoleStructuralType, tuple[str, ...]] = {
    RoleStructuralType.QUEUE_MANAGER: ("Edit", "Write", "Bash"),
    RoleStructuralType.EXECUTOR: (),
    RoleStructuralType.VERIFIER: ("Edit", "Write"),
    RoleStructuralType.ANALYST: ("Edit", "Write", "Bash"),
}


@implements("COM-110")
class ProhibitionSource(StrEnum):
    """Where a prohibition the role runs under came from.

    Kept on every one of them (:class:`InheritedProhibition`) because a
    withheld tool is only actionable if the run log can say who withheld it:
    the project's own list is a decision the owner can revisit, a structural
    type's is a consequence of where the role stands, and a parent's belongs to
    the role above. None of the four is liftable by a skill — the distinction
    is about *who* would lift it, not about whether the deny wins.


    """

    #: Written on the record itself (ENT-007's inherited project list).
    ROLE = "role"
    #: Held by a role this one hangs under, through :attr:`RoleSpec.parent`.
    PARENT = "parent"
    #: Held by the position the role stands in
    #: (:data:`STRUCTURAL_TYPE_PROHIBITIONS`).
    STRUCTURAL_TYPE = "structural_type"
    #: The project's own list, read off its skill policy at the launch.
    PROJECT = "project"
    #: The methodology's declared restriction
    #: (:func:`restrict_by_methodology`) — applied after the other four,
    #: never among them.
    METHODOLOGY = "methodology"


@implements("COM-110")
class InheritedProhibition(BaseModel):
    """One prohibited tool and the layer it is prohibited by."""

    model_config = ConfigDict(frozen=True)

    #: The tool, spelled the way the tool is spelled.
    tool: str
    #: Which layer forbids it.
    source: ProhibitionSource
    #: Which member of that layer: the parent's role name, the structural
    #: type's value, the role's own name. Empty for the project, which has one.
    origin: str = ""

    @property
    def justification(self) -> str:
        """The prohibition as one line — what a run log or a refusal says."""
        where = f"{self.source.value} {self.origin}" if self.origin else "the project"
        return f"{self.tool} (prohibited by {where})"


@implements("ENT-007", "COM-110")
class RolePermissions(BaseModel):
    """The tools one composed role's run may call, and what was taken back.

    :attr:`allowed` is the computed set — the union of the skills' tools less
    every inherited prohibition — in the order the skills grant them. It is not
    a list anybody wrote: :func:`effective_permissions` computes it, and the
    record's own ``permissions:`` line is a copy checked back against the
    record's skills (:meth:`~src.delegation.role_spec.RoleSpec.from_yaml_dict`),
    never a source.

    :attr:`prohibited` is every prohibition that was applied, in layer order,
    and :attr:`inherited` is the same list with the layer each one came from.
    :attr:`withheld` are the tools a skill did grant and a prohibition took
    back — kept apart from "never granted" so a launch can say why a competence
    the role holds is not usable here.



    """

    model_config = ConfigDict(frozen=True)

    #: The composed role these rights belong to, canonically named.
    role: str
    #: Where that role stands in the graph — the layer it inherits from.
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR
    #: The tools the run may call: the skills' tools, less the prohibitions.
    allowed: tuple[str, ...] = ()
    #: Every prohibition that was applied, in layer order.
    prohibited: tuple[str, ...] = ()
    #: The same prohibitions with the layer each one came from.
    inherited: tuple[InheritedProhibition, ...] = ()
    #: Tools a skill grants that a prohibition took back.
    withheld: tuple[str, ...] = ()

    @implements("ENT-007")
    def allows(self, tool: str) -> bool:
        """Whether ``tool`` is one the role's run may call."""
        return tool.strip() in set(self.allowed)

    @implements("ENT-007")
    def filter(self, tools: Sequence[str]) -> tuple[str, ...]:
        """``tools`` narrowed to the ones this role may call, in their order.

        The runtime's own tool surface is the sequence passed in; what comes
        back is the intersection with the computed set, so a launch can only
        ever lose tools here and never gain one the skills do not grant.


        """
        granted = set(self.allowed)
        return tuple(tool for tool in tools if tool in granted)

    @implements("COM-110")
    def source_of(self, tool: str) -> InheritedProhibition | None:
        """Which layer forbids ``tool``, or ``None`` when nothing does.

        The first layer that names it, in the order they were applied — which
        is the one a refusal quotes, since no later layer could have lifted it.


        """
        stripped = tool.strip()
        for item in self.inherited:
            if item.tool == stripped:
                return item
        return None

    @property
    def justification(self) -> str:
        """The rights as one line — what a run log or a journal record says."""
        line = (
            f"role {self.role!r} ({self.structural_type.value}) runs with tools "
            f"[{', '.join(self.allowed) if self.allowed else 'none'}]"
        )
        withheld = [self.source_of(tool) for tool in self.withheld]
        if withheld:
            taken = ", ".join(
                item.justification for item in withheld if item is not None
            )
            line += f", withheld by prohibition [{taken}]"
        return line


@implements("COM-110")
def parent_chain(
    roles: Mapping[str, RoleSpec],
    role: RoleSpec,
) -> tuple[RoleSpec, ...]:
    """The roles ``role`` hangs under, nearest parent first.

    Walked through :func:`~src.delegation.role_store.resolve_role_name`, so a
    parent that deduplication merged away resolves to the point that now holds
    its skills (COM-109) instead of dropping its prohibitions with it. A name
    no record holds ends the chain — the graph is over the composed roles, and
    a parent that is a *declared* role has no record to inherit anything from.

    A chain that closes on itself (an edited file) stops at the record it came
    back to rather than looping.


    """
    chain: list[RoleSpec] = []
    seen = {role.name}
    current = role
    while current.parent:
        name = resolve_role_name(roles, current.parent)
        if name in seen:
            break
        parent = roles.get(name)
        if parent is None:
            break
        seen.add(name)
        chain.append(parent)
        current = parent
    return tuple(chain)


@implements("COM-110")
def inherited_prohibitions(
    role: RoleSpec,
    *,
    parents: Sequence[RoleSpec] = (),
    project_prohibitions: Sequence[str] = (),
    structural_prohibitions: Mapping[
        RoleStructuralType, Sequence[str]
    ] = STRUCTURAL_TYPE_PROHIBITIONS,
) -> tuple[InheritedProhibition, ...]:
    """Every prohibition ``role`` runs under, with the layer each came from.

    Four layers in one order — the record's own list, the parent chain nearest
    first, the structural type, the project — and a tool named by more than one
    is kept once, under the first layer that named it. The order is the order
    of the walk and nothing more: no layer overrides another, because none of
    them ever lifts a prohibition; they only add.

    Pure: the parents and the project's list are data the caller passes in.


    """
    collected: dict[str, InheritedProhibition] = {}

    def add(tools: Sequence[str], source: ProhibitionSource, origin: str) -> None:
        for tool in tools:
            name = tool.strip()
            if name:
                collected.setdefault(
                    name,
                    InheritedProhibition(tool=name, source=source, origin=origin),
                )

    add(role.prohibitions, ProhibitionSource.ROLE, role.name)
    for parent in parents:
        add(parent.prohibitions, ProhibitionSource.PARENT, parent.name)
        add(
            structural_prohibitions.get(parent.structural_type, ()),
            ProhibitionSource.PARENT,
            parent.name,
        )
    add(
        structural_prohibitions.get(role.structural_type, ()),
        ProhibitionSource.STRUCTURAL_TYPE,
        role.structural_type.value,
    )
    add(project_prohibitions, ProhibitionSource.PROJECT, "")
    return tuple(collected.values())


@implements("ENT-007", "COM-110")
def effective_permissions(
    role: RoleSpec,
    *,
    parents: Sequence[RoleSpec] = (),
    project_prohibitions: Sequence[str] = (),
    structural_prohibitions: Mapping[
        RoleStructuralType, Sequence[str]
    ] = STRUCTURAL_TYPE_PROHIBITIONS,
) -> RolePermissions:
    """COM-110's formula: the skills' union, less every inherited prohibition.

    The grant side is read from :attr:`~src.delegation.role_spec.RoleSpec.skills`
    alone, so the role holds nothing beyond what its own skills expose —
    ``parents`` contribute prohibitions and never a tool. The deny side is
    :func:`inherited_prohibitions`, and it wins outright: a tool any of the four
    layers names is out however many skills grant it, which is «prohibition,
    inherited from a parent role or structural type, cannot be
    lifted by a skill».

    Pure: the parent chain and the project's list are data the caller passes
    in; :func:`runtime_permissions` is the same computation resolved off a
    project.



    """
    applied = inherited_prohibitions(
        role,
        parents=parents,
        project_prohibitions=project_prohibitions,
        structural_prohibitions=structural_prohibitions,
    )
    banned = {item.tool for item in applied}
    granted = role.granted_tools
    return RolePermissions(
        role=role.name,
        structural_type=role.structural_type,
        allowed=tuple(tool for tool in granted if tool not in banned),
        prohibited=tuple(item.tool for item in applied),
        inherited=applied,
        withheld=tuple(tool for tool in granted if tool in banned),
    )


@implements("COM-110")
def restrict_by_methodology(
    permissions: RolePermissions,
    restriction: Sequence[str] | None,
    *,
    origin: str = "",
) -> RolePermissions:
    """COM-110's second layer: narrow a resolved permission set (T2).

    Applied *after* :func:`effective_permissions` (directly, or through
    :func:`runtime_permissions`) has already produced ``permissions`` — never
    folded into that formula's own four layers. ``restriction`` is the
    methodology's declared allow-list for the role; ``None`` means the
    methodology says nothing about it, and ``permissions`` passes through
    unchanged. A restriction naming tools the role never held cannot grant any
    of them — only the intersection with what ``permissions.allowed`` already
    held survives, which the ``assert`` below checks rather than merely
    documents: this layer is mathematically restricted to narrowing.

    Composable: the return type matches the input type, so a second
    methodology's restriction can narrow the first one's result further —
    ``restrict_by_methodology(restrict_by_methodology(rights, a), b)`` applies
    both, in order, and a restriction applied twice is idempotent.


    """
    if restriction is None:
        return permissions

    keep = {tool.strip() for tool in restriction if tool.strip()}
    narrowed = tuple(tool for tool in permissions.allowed if tool in keep)
    taken = tuple(tool for tool in permissions.allowed if tool not in keep)

    assert set(narrowed) <= set(permissions.allowed), (
        "restrict_by_methodology must only narrow the resolved permission "
        "set (COM-110): it may never grant a tool the role did not already "
        "hold"
    )

    added = tuple(
        InheritedProhibition(
            tool=tool, source=ProhibitionSource.METHODOLOGY, origin=origin
        )
        for tool in taken
    )
    return permissions.model_copy(
        update={
            "allowed": narrowed,
            "prohibited": permissions.prohibited + taken,
            "inherited": permissions.inherited + added,
            "withheld": permissions.withheld + taken,
        }
    )


@implements("COM-110")
def _methodology_restriction(
    project_path: Path, role_name: str
) -> tuple[Sequence[str] | None, str]:
    """The methodology's COM-110 restriction for ``role_name``, if any.

    Read off ``<project>/methodology.yaml`` the same way
    :func:`~src.agents.registry._roles_from_methodology` resolves a project's
    declared roles. An absent file, an unreadable one, or one whose ``roles:``
    says nothing about ``role_name`` all come back as "no restriction" — the
    restriction is optional, and most methodologies declare none.


    """
    method_path = project_path / "methodology.yaml"
    if not method_path.exists():
        return None, ""
    try:
        from src.config.methodology import load_methodology

        methodology = load_methodology(method_path)
    except Exception:
        return None, ""
    for role in methodology.roles:
        if role.name == role_name:
            return role.restricted_tools, methodology.name
    return None, ""


@implements("ENT-007", "COM-110")
def runtime_permissions(
    project_path: str | Path,
    role_name: str,
) -> RolePermissions | None:
    """The rights the runtime launches ``role_name`` with; ``None`` if declared.

    The composed records are read from ``agents.composed.yaml`` and the
    prohibitions from the project's ``skills.security.yaml``, so every layer of
    the computation comes from the project rather than from the caller: the
    role's own record, the parent chain above it (:func:`parent_chain`), the
    list its structural type carries and the project's own. A merged record is
    followed to the point that now holds its skills
    (:func:`~src.delegation.role_store.resolve_role_name`) — the work went
    there, so the rights are that role's. The result is then narrowed by
    ``<project>/methodology.yaml``'s declared restriction for the role, if any
    (:func:`_methodology_restriction`, :func:`restrict_by_methodology`) —
    COM-110's separate layer, applied on top rather than folded into the four
    above.

    ``None`` means the name is not a composed role: a declared role is not
    built out of catalog skills, so this derivation has nothing to say about it
    and the runtime keeps the tool surface it already had.



    """
    from src.delegation.skill_catalog_service import load_policy

    project = Path(project_path)
    # Read without the project's list rather than against it: a record that
    # dropped a prohibition must run narrowed, not make the launch fail.
    roles = load_composed_roles(project)
    if not roles:
        return None

    for candidate in _candidate_names(role_name):
        role = roles.get(resolve_role_name(roles, candidate))
        if role is not None:
            permissions = effective_permissions(
                role,
                parents=parent_chain(roles, role),
                project_prohibitions=load_policy(project).prohibitions,
            )
            restriction, origin = _methodology_restriction(project, role.name)
            return restrict_by_methodology(permissions, restriction, origin=origin)
    return None


@implements("ENT-007")
def _candidate_names(role_name: str) -> tuple[str, ...]:
    """The names a running role may be stored under: its own, then slot-less."""
    canonical = normalise_skill(role_name)
    if not canonical:
        return ()
    without_slot = _SLOT_SUFFIX.sub("", canonical)
    if without_slot and without_slot != canonical:
        return (canonical, without_slot)
    return (canonical,)
