"""The ``delegate`` skill as both managers' default profile — MOD-015's wiring.

:mod:`src.delegation.cycle` is the loop and
:mod:`src.delegation.role_selection` is its ``select`` step; neither of them
says *who carries the skill*. The requirement does: «The skill is connected by
default to both managers — Product Manager and Project Manager — and runs
without asking the owner for confirmation». This module is that sentence as data,
kept in one place so that the role registry
(:func:`src.agents.registry._build_roles`), the default agents
(:data:`src.agents.registry.DEFAULT_AGENTS`) and the shipped skills catalog
(``data/skills/delegate/SKILL.md``) attach the same skill to the same two
roles.

Two facts and nothing else:

:data:`DELEGATE_SKILL`
    The catalog name of the skill. One name — a manager's default profile and
    the catalog entry have to agree on it, or the manager would be composed
    with a competence the catalog cannot supply.

:data:`REQUIRES_OWNER_CONFIRMATION`
    ``False``, and not a setting. The cycle has no confirm step, no pending
    state and no approval flag along it: it runs decompose → select →
    delegate → accept by itself and reaches the owner only through
    ``escalate``, always with a justification. The constant exists so the flag
    can be *read* — by the catalog entry, by a test — never so it can be
    turned on.

A manager is recognised by role name rather than by agent key, because the two
managers appear under several names across the registry's sources:
``analysis-coordinator``/``product-manager`` is the Product Manager, who at ``init``
initiates the team of roles for the domain (COM-080), and ``delivery-coordinator``
is the one who composes a specialised role for a task (COM-081) — each also
spelled with an underscore by the methodologies' ``roles:`` lists.

Attaching is :func:`with_delegate_skill`, which appends rather than replaces:
a manager keeps whatever skills its role or the project already gave it, and
the default is added once, at the end, however many sources ask for it.

Pure: no IO, no registry import, no config.


"""

from __future__ import annotations

from collections.abc import Iterable

from src.tracing import implements, implements_module

implements_module("MOD-015")


__all__ = [
    "DELEGATE_SKILL",
    "MANAGER_AGENT_KEYS",
    "MANAGER_ROLE_NAMES",
    "REQUIRES_OWNER_CONFIRMATION",
    "REQUIRES_OWNER_CONFIRMATION_KEY",
    "is_manager_role",
    "with_delegate_skill",
]

#: The catalog name of the skill both managers carry by default.
DELEGATE_SKILL = "delegate"

#: Whether the cycle stops for the owner before it runs. It does not — see the
#: module docstring; :mod:`src.delegation.cycle` has no state that could.
REQUIRES_OWNER_CONFIRMATION = False

#: How the flag above is spelled in ``data/skills/delegate/SKILL.md`` and in the
#: MCP/registry payloads that carry a skill out to a client.
REQUIRES_OWNER_CONFIRMATION_KEY = "requiresOwnerConfirmation"

#: Every name the two managers are declared under. ``analysis-coordinator`` is the
#: Product Manager's role in the default registry, ``product-manager`` the
#: name :class:`~src.delegation.composed_journal.ManagerRole` records it under,
#: and the underscored spellings are the methodologies' ``roles:`` entries.
MANAGER_ROLE_NAMES: frozenset[str] = frozenset(
    {
        "analysis-coordinator",
        "analyst_manager",
        "product-manager",
        "product_manager",
        "delivery-coordinator",
        "project_manager",
    }
)

#: The two default agents that hold those roles — the Product Team's manager
#: and the Project Team's.
MANAGER_AGENT_KEYS: tuple[str, ...] = ("product-mgr", "project-mgr")


@implements("MOD-015")
def is_manager_role(name: str) -> bool:
    """Whether ``name`` is one of the two managers' roles.

    Case- and separator-insensitive, since the same role travels through the
    registry as ``delivery-coordinator`` and through a methodology as
    ``project_manager``.


    """
    return name.strip().lower().replace("_", "-") in {
        known.replace("_", "-") for known in MANAGER_ROLE_NAMES
    }


@implements("MOD-015")
def with_delegate_skill(skills: Iterable[str]) -> list[str]:
    """``skills`` with :data:`DELEGATE_SKILL` guaranteed present, once.

    Order is preserved and the default goes last: a manager's own skills stay
    where the role put them, and re-applying this is a no-op, so the registry
    may run it over every role source without the skill piling up.


    """
    result = list(skills)
    if DELEGATE_SKILL not in result:
        result.append(DELEGATE_SKILL)
    return result
