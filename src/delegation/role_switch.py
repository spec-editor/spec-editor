"""The owner's switch as a command: who may flip it, and what flipping it does.

WID-042 gives the owner a switch over every composed role — off takes the role
out of the ``delegate`` skill's ``select`` step without deleting it, archived
takes it out of the Agents tree as well — and says in one line who may use it:
«Agents cannot change the state of the switch — this action is available
only to the owner». :mod:`src.delegation.role_spec` holds that rule over the
*record* (:func:`~src.delegation.role_spec.set_owner_enabled` and
:func:`~src.delegation.role_spec.set_archived` refuse a non-human author with
:class:`~src.delegation.role_spec.OwnerOnlyError`); this module holds it over
the *command* — the one door through which a stored role's state changes, and
therefore the one place an agent's attempt has to be stopped.

:func:`set_composed_role_state` is that door. It refuses an agent author before
it reads the file, so a refused call leaves ``agents.composed.yaml`` exactly as
it was: nothing is loaded, nothing is copied, nothing is written. The refusal
is an explicit :class:`~src.delegation.role_spec.OwnerOnlyError` rather than a
quiet no-op — an agent (or a skill delegating on its behalf) that tried has to
see that it was not allowed, not that it apparently succeeded.

Who is calling is not taken on the caller's word about *authorship*: a surface
that only knows a caller identity — the MCP tool boundary, where agents and
the delegation skills reach the system — resolves it through
:func:`author_for_caller`, which is fail-closed. Only :data:`OWNER_CALLER`, the
identity the owner's own surfaces (the Agents screen's toggle, the CLI) pass,
is a human; every agent key, every anonymous or unnamed caller, is an agent and
is refused. A tool call therefore cannot become the owner's by leaving the
caller out.

Switching off and archiving are two of the four lifecycle events COM-082 has
the ``team/composed`` journal record, so this door journals as well as writes:
every flip that actually changes the stored record appends a
:class:`~src.delegation.composed_journal.ComposedJournalEntry` naming the
moment, the author, the role, the skills it held at that moment and why the
decision was taken. The order is the one the composing paths already use —
:func:`~src.delegation.composed_journal.append_entry` first, then
:func:`~src.delegation.role_store.save_composed_roles` — and that ordering *is*
the rollback COM-082 asks for: a journal line that cannot be written (a blank
justification, an unwritable file) raises before the composed file is touched,
so the role stays exactly as it was rather than changing state unrecorded.

The author of the decision is a manager, since COM-082 knows no other kind
(:class:`~src.delegation.composed_journal.ManagerRole`): the roster of composed
roles is the Product Manager's, so that is the role the flip is recorded under,
and :attr:`~src.delegation.composed_journal.DecisionAuthor.name` says who
actually acted in it — :data:`OWNER_CALLER` by default, the curator when its
periodic sweep archives a role for disuse (:data:`CURATOR_DECISION`).



"""

from __future__ import annotations

from pathlib import Path

from src.delegation.composed_journal import (
    ComposedAction,
    ComposedTrigger,
    DecisionAuthor,
    ManagerRole,
    append_entry,
    entry_for_role,
)
from src.delegation.role_spec import (
    Author,
    OwnerOnlyError,
    RoleSpec,
    normalise_skill,
    set_archived,
    set_owner_enabled,
)
from src.delegation.role_store import load_composed_roles, save_composed_roles
from src.tracing import implements, implements_module

implements_module("WID-042", "COM-082")


__all__ = [
    "CURATOR",
    "CURATOR_DECISION",
    "OWNER_CALLER",
    "OWNER_DECISION",
    "UnknownComposedRoleError",
    "author_for_caller",
    "decisions_taken",
    "default_justification",
    "set_composed_role_state",
]

#: The caller identity the owner's own surfaces pass; everyone else is an agent.
OWNER_CALLER = "owner"

#: The name the curator's periodic sweep over composed roles acts under.
CURATOR = "curator"

#: The owner's own flip, as COM-082 records it: the Product Manager's roster,
#: acted on by the owner — the only one WID-042 lets near the switch.
OWNER_DECISION = DecisionAuthor(role=ManagerRole.PRODUCT_MANAGER, name=OWNER_CALLER)

#: The same roster, acted on by the curator archiving a role for disuse.
CURATOR_DECISION = DecisionAuthor(role=ManagerRole.PRODUCT_MANAGER, name=CURATOR)


@implements("WID-042")
class UnknownComposedRoleError(LookupError):
    """The switch was aimed at a role ``agents.composed.yaml`` does not hold."""


@implements("WID-042")
def author_for_caller(caller: str | None) -> Author:
    """Resolve a caller identity into an author — the owner, or an agent.

    Fail-closed on purpose: the caller identity arrives from the tool
    boundary, where an agent names itself, so anything that is not exactly
    :data:`OWNER_CALLER` — an agent key, ``mcp-anonymous``, an empty string,
    ``None`` — is :attr:`~src.delegation.role_spec.Author.AGENT`. A call that
    simply omitted the caller is refused rather than assumed to be the
    owner's.


    """
    return (
        Author.HUMAN
        if (caller or "").strip().casefold() == OWNER_CALLER
        else Author.AGENT
    )


@implements("WID-042", "COM-082", "MOD-015")
def set_composed_role_state(
    project_path: str | Path,
    role_name: str,
    *,
    enabled: bool | None = None,
    archived: bool | None = None,
    author: Author,
    decided_by: DecisionAuthor = OWNER_DECISION,
    justification: str = "",
    decided_at: str = "",
) -> RoleSpec:
    """Flip the owner's switch (and/or the archive flag) on a stored role.

    The command behind WID-042's toggle: the role is read from
    ``agents.composed.yaml``, the flags the caller asked about are set on it,
    and the record is written back with every other field — purpose, skills,
    SOUL description, provenance, journal link — untouched, so a role switched
    off can be switched on again and is the same role when it is.

    ``author`` is checked first, before the file is even read: a call on behalf
    of an agent raises :class:`~src.delegation.role_spec.OwnerOnlyError` and
    changes nothing on disk. Callers that only know a caller identity resolve
    it through :func:`author_for_caller` rather than deciding for themselves.

    A flip that changes the record is journalled before it is stored (COM-082):
    one ``team/composed`` line per state that actually changed —
    :attr:`~src.delegation.composed_journal.ComposedAction.DISABLED` or
    :attr:`~src.delegation.composed_journal.ComposedAction.ARCHIVED` going out,
    :attr:`~src.delegation.composed_journal.ComposedAction.RESTORED` coming
    back — each carrying ``decided_by``, the role's name, the skills it holds
    and ``justification``. A caller that says nothing gets the default reason
    for that action (:func:`default_justification`), because the journal
    refuses a record that justifies nothing at all. ``decided_at`` pins the
    moment for a caller (or a test) that knows it.

    Because the journal is appended first, a failed record is a failed
    operation: the composed file is not rewritten and the role keeps the state
    it had, which is what makes «journal write failed → the operation
    is rolled back» true without a second write to undo.

    Leaving both flags out is a read: the stored role comes back unchanged, the
    file is not rewritten and nothing is journalled — a decision that changed
    nothing is not a decision. An unknown role raises
    :class:`UnknownComposedRoleError` — again without writing anything, since a
    switch aimed at nothing must not create a record for it.

    Archiving a composed role is this same door with ``archived=True``: MOD-015
    asks the module to provide it, and it provides it once — the role leaves
    the Agents tree and the cycle's ``select`` step
    (:func:`src.delegation.role_store.selectable_roles`) while every decision
    ever taken about it stays readable in ``team/composed``.




    """
    if author is not Author.HUMAN:
        raise OwnerOnlyError(
            f"the state of composed role {normalise_skill(role_name)!r} is changed "
            f"by the project owner only; a call by {author.value} is rejected and "
            f"the role is left as it was"
        )

    roles = load_composed_roles(project_path)
    name = normalise_skill(role_name)
    role = roles.get(name)
    if role is None:
        raise UnknownComposedRoleError(
            f"{project_path} holds no composed role {name!r}; "
            f"known roles: {', '.join(sorted(roles)) or 'none'}"
        )

    updated = role
    if enabled is not None:
        updated = set_owner_enabled(updated, enabled, author=author)
    if archived is not None:
        updated = set_archived(updated, archived, author=author)

    if updated == role:
        return updated

    for action, trigger in _decisions(role, updated):
        append_entry(
            project_path,
            entry_for_role(
                updated,
                action=action,
                author=decided_by,
                origin=updated.origin.value,
                justification=(
                    justification.strip() or default_justification(action, decided_by)
                ),
                ts=decided_at,
                # Archiving and taking back out of the archive are the journal's
                # third path (COM-080); the plain switch changes no membership
                # and claims no trigger. Neither touches the skills, so the diff
                # is left empty rather than reading as a recomposition.
                trigger=trigger,
            ),
        )
    save_composed_roles(project_path, [updated], author=author)
    return updated


@implements("COM-080")
def _decisions(
    before: RoleSpec, after: RoleSpec
) -> tuple[tuple[ComposedAction, ComposedTrigger | None], ...]:
    """The actions one flip amounts to, each with the trigger it was taken on.

    The two states are told apart here rather than from the action alone,
    because :attr:`~src.delegation.composed_journal.ComposedAction.RESTORED`
    says nothing about *which* state came back: a role switched on again is
    not an archival decision, a role taken out of the archive is. The plain
    switch claims no trigger — COM-080's paths are the two automatic team
    changes and archiving, and switching off is none of them.


    """
    decisions: list[tuple[ComposedAction, ComposedTrigger | None]] = []
    if before.owner_enabled != after.owner_enabled:
        decisions.append(
            (
                ComposedAction.RESTORED
                if after.owner_enabled
                else ComposedAction.DISABLED,
                None,
            )
        )
    if before.archived != after.archived:
        decisions.append(
            (
                ComposedAction.ARCHIVED if after.archived else ComposedAction.RESTORED,
                ComposedTrigger.ARCHIVAL,
            )
        )
    return tuple(decisions)


@implements("COM-082")
def decisions_taken(before: RoleSpec, after: RoleSpec) -> tuple[ComposedAction, ...]:
    """The ``team/composed`` actions one flip amounts to, in the order taken.

    A flip is up to two decisions — the owner's switch and the archive flag are
    separate states and a call may move both — and each is journalled on its
    own, since «disabling» and «archiving» are two of COM-082's events rather
    than one. The switch is recorded first: a role leaves ``select`` before it
    leaves the tree. Coming back either way is
    :attr:`~src.delegation.composed_journal.ComposedAction.RESTORED`, which is
    the same reversal in both directions — the record was never deleted, so it
    is only ever put back into play.


    """
    return tuple(action for action, _ in _decisions(before, after))


#: What each action means when the caller offers no reason of its own. Not a
#: stand-in for one: it says what the decision *does* to the role, so a journal
#: read back months later still explains why the role is out of ``select``.
_DEFAULT_JUSTIFICATIONS: dict[ComposedAction, str] = {
    ComposedAction.DISABLED: (
        "switched off: the record stays in agents.composed.yaml and the role is "
        "passed over by the delegate skill's select step until it is switched on"
    ),
    ComposedAction.ARCHIVED: (
        "archived as unused in delegation: the record is kept and the role leaves "
        "the Agents tree and select; archiving is reversible"
    ),
    ComposedAction.RESTORED: (
        "put back into play: the role is offered to the delegate skill's select "
        "step again"
    ),
}


@implements("COM-082")
def default_justification(action: ComposedAction, decided_by: DecisionAuthor) -> str:
    """The reason recorded for ``action`` when the caller gave none.

    Never blank, whichever action it is asked about: the journal refuses a
    record without a justification, and a flip the owner made without typing a
    reason still has to leave a line behind.


    """
    reason = _DEFAULT_JUSTIFICATIONS.get(action, f"the role was {action.value}")
    return f"{reason} (by {decided_by})"
