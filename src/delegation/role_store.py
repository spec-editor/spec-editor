"""``agents.composed.yaml``'s ``roles:`` section — where composed roles live.

ENT-007 keeps composed roles in ``agents.composed.yaml``, the machine-owned
file the registry already writes its composed *agents* into
(:meth:`src.agents.registry.AgentRegistry.save_composed`). Roles go into the
same file under their own top-level ``roles:`` key, keyed by role name, so
one file holds the whole machine-composed side of the team and neither half
disturbs the other: the registry loads the file whole and dumps it back, and
so does this module.

Three doors, all taking the project directory rather than the file:
:func:`load_composed_roles` reads the section back — checking, while it does,
that every record matches the schema and none dropped a project prohibition —
:func:`save_composed_roles` merges records into it by name, and
:func:`find_role_for_task` answers COM-081's reuse question against what was
loaded. The file is machine-owned, so merging in memory and rewriting it whole
is safe; the one field a human owns, ``identity``, is read from the file and
written back unchanged unless the caller itself changed it through
:func:`~src.delegation.role_spec.set_identity`.

Who is writing is therefore part of the save: :func:`save_composed_roles` takes
an :class:`~src.delegation.role_spec.Author`, and a save made on behalf of an
agent may carry only the ``identity`` the file already holds
(:func:`~src.delegation.role_spec.assert_soul_write_allowed`). A record whose
SOUL description an agent created, changed or emptied is refused with
:class:`~src.delegation.role_spec.SoulWriteError` before anything is written,
and the refused attempt is audited to the project journal under
:data:`~src.delegation.role_spec.SOUL_WRITE_REJECTED_KIND` — a rule that only
threw the write away would leave nobody able to tell that an agent had tried.
The two manager paths that compose roles pass
:attr:`~src.delegation.role_spec.Author.AGENT`; the default is a human, since
the other callers are the owner's — the CLI, the UI and the migration that
rewrites the file's own records.

The rewrite is atomic: the whole document goes to a temporary file in the same
directory, is flushed to disk, and is then moved over the real one with
:func:`os.replace`. A composer interrupted mid-write therefore leaves the
previous file intact rather than a half-written one — this file is read at
every startup (:meth:`src.agents.registry.AgentRegistry.load`), and a truncated
one would take the whole project's composed team down with it.

WID-042 reads the same section from two sides: :func:`visible_roles` is the
Agents tree's view, which hides the archived roles unless the tree's filter
asks for them, and :func:`selectable_roles` is the ``delegate`` skill's, which
passes over every role the owner switched off or archived. Neither drops a
record — the switch is a field, so a disabled role keeps its place in the file
and comes back the moment the owner turns it on. A file written before those
fields existed — or before COM-110's ``structural_type``, which is stored
beside them as the role's place in the graph over the space's points — is
brought up to date by :func:`migrate_composed_roles`.

Journalling the decision behind a record is ``team/composed``'s work, not
this module's: :mod:`src.delegation.composed_journal` keeps that in its own
append-only file beside this one. The split is deliberate — this file holds
each role once, as it is now, and the journal holds every decision ever taken
about it, which is how an archived role can vanish from the tree and stay
visible in the journal.

COM-107's ``vector`` — the role's point in the SOUL × skills space — is stored
in the same records, so this file is also what the nearest-role index is built
over (:func:`src.delegation.role_index.build_role_index`). It is derived, so
nothing here computes it: the store keeps whatever the record carries, and the
index rebuilds a point whose fingerprint no longer matches the role's skills
and SOUL core.

COM-109's deduplication writes through the same two doors and adds a third
thing to the file: a role merged into another keeps its record and gains
``merged_into``, so nothing is deleted and every reference stored against the
old name resolves through :func:`resolve_role_name` — the one resolver a task
assignment, a line of delegation history or a key of a role's adaptive memory
is read back through. The references this file itself holds are migrated with
the records rather than after them: :func:`save_composed_roles` takes the
``redirect`` mapping and rewrites them (:func:`redirect_stored_references`)
inside the one atomic write, which is what makes a merge a transaction.
Deciding what merges with what is :mod:`src.delegation.role_merge`'s.









"""

from __future__ import annotations

import fcntl
import logging
import os
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from src.delegation.role_spec import (
    SOUL_WRITE_REJECTED_KIND,
    Author,
    RoleSchemaError,
    RoleSpec,
    SoulWriteError,
    assert_soul_write_allowed,
    normalise_skill,
)
from src.tracing import implements, implements_module

implements_module(
    "ENT-007",
    "COM-080",
    "COM-081",
    "COM-082",
    "COM-107",
    "COM-109",
    "COM-110",
    "WID-042",
)


logger = logging.getLogger(__name__)

__all__ = [
    "COMPOSED_AGENTS_KEY",
    "COMPOSED_FILE_NAME",
    "COMPOSED_ROLES_KEY",
    "audit_soul_rejection",
    "composed_roles_path",
    "find_role_for_task",
    "live_roles",
    "load_composed_roles",
    "migrate_composed_roles",
    "redirect_stored_references",
    "resolve_role_name",
    "save_composed_roles",
    "selectable_roles",
    "visible_roles",
    "write_atomic",
    "write_composed_file",
]

#: The machine-owned file composed agents and composed roles share.
COMPOSED_FILE_NAME = "agents.composed.yaml"
#: The top-level key the roles live under, beside ``agents:`` and ``teams:``.
COMPOSED_ROLES_KEY = "roles"

#: The keys WID-042, COM-082, COM-110, COM-107 and COM-109 added; a record
#: missing any of them is migrated — ``archived`` to false, ``owner`` to nobody
#: in particular, ``last_delegated_at`` to never (which the curator measures
#: from the role's composition instead), ``structural_type`` to ``executor``,
#: ``parent`` to empty, which is a role hanging under nothing and therefore
#: inheriting no prohibition from above, ``vector`` to the empty
#: point, which :mod:`src.delegation.role_index` computes on first use, and
#: ``merged_into`` to empty, which is a role that is a point of its own.
_MIGRATED_KEYS = frozenset(
    {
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

#: The top-level key composed *agents* live under. Read here for one reason
#: only: an agent record names the role it was instantiated from, so a role
#: merged away by COM-109 is a reference this file itself holds.
COMPOSED_AGENTS_KEY = "agents"

#: The keys of an agent record that hold a role name.
_AGENT_ROLE_KEYS = ("role", "role_ref")


def composed_roles_path(project_path: str | Path) -> Path:
    """The path of the composed file inside ``project_path``."""
    return Path(project_path) / COMPOSED_FILE_NAME


@contextmanager
def _composed_file_lock(path: Path):
    """Hold the interprocess lock beside ``path`` (``<path>.lock``).

    ``fcntl.flock`` blocks until the previous holder releases it, so a busy
    writer is waited for instead of raced.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with open(lock_path, "w", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@implements("COM-080", "COM-482")
def write_composed_file(
    path: str | Path,
    roles: Mapping[str, Any] | None = None,
    *,
    agents: Mapping[str, Any] | None = None,
    remove_agents: Sequence[str] = (),
    redirect: Mapping[str, str] | None = None,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    """The one writer of ``agents.composed.yaml``: merge under a lock, replace atomically.

    ``path`` is the file itself. Under ``fcntl.flock`` on ``<path>.lock`` —
    shared by every process — this reads the current content, runs ``check``
    on the stored ``roles:`` section, merges the given ``roles`` (a role of the
    same name is replaced, the others are kept; ``agents`` and ``remove_agents``
    do the same for the ``agents:`` section), applies ``redirect`` to stored
    references and writes a temporary file swapped in with ``os.replace``.
    Read, merge and replace all happen inside one lock acquisition, so two
    concurrent writers each keep the other's entries.




    """
    path = Path(path)
    with _composed_file_lock(path):
        data = _load_file(path)
        existing = data.get(COMPOSED_ROLES_KEY)
        section: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
        if check is not None:
            check(section)
        if roles:
            section.update(roles)
        if roles is not None or COMPOSED_ROLES_KEY in data:
            data[COMPOSED_ROLES_KEY] = section
        if agents or remove_agents:
            raw = data.get(COMPOSED_AGENTS_KEY)
            agent_section: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
            agent_section.update(agents or {})
            for key in remove_agents:
                agent_section.pop(key, None)
            data[COMPOSED_AGENTS_KEY] = agent_section
        if redirect:
            redirect_stored_references(data, redirect)
        write_atomic(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return path


def _load_file(path: Path) -> dict[str, Any]:
    """The whole YAML document, or an empty one when there is nothing to read."""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


@implements("ENT-007", "COM-080", "COM-482", "COM-081")
def load_composed_roles(
    project_path: str | Path,
    *,
    project_prohibitions: Sequence[str] = (),
) -> dict[str, RoleSpec]:
    """Read the ``roles:`` section of ``agents.composed.yaml``, keyed by name.

    This is the startup read: the registry calls it while loading a project,
    so every composed role is in memory — and has been checked — before any
    manager asks for one.

    An absent file or an absent section means "no composed roles" rather than
    an error: the file is optional. A section that is present but malformed is
    not tolerated, and neither is a record that widened its own rights or
    dropped a prohibition —
    :meth:`~src.delegation.role_spec.RoleSpec.from_yaml_dict` raises
    :class:`~src.delegation.role_spec.RoleSchemaError` on a record that does
    not match the schema and
    :class:`~src.delegation.role_spec.RightsWidenedError` on one that claims
    more than its skills grant, and ``project_prohibitions`` (when given) is
    checked against every record, so an edited file cannot quietly weaken what
    the project forbids.

    Names are unique across the section. Two keys that name the same role —
    ``Physics Modeller`` and ``physics_modeller`` are one name once
    canonicalised — would leave one record shadowing the other, so the second
    one raises :class:`~src.delegation.role_spec.RoleSchemaError` instead of
    quietly winning.





    """
    data = _load_file(composed_roles_path(project_path))
    raw_roles = data.get(COMPOSED_ROLES_KEY) or {}
    if not isinstance(raw_roles, dict):
        raise RoleSchemaError(
            f"{COMPOSED_ROLES_KEY!r} of {composed_roles_path(project_path)} is a "
            f"mapping of role name to record, got {type(raw_roles).__name__}"
        )

    roles: dict[str, RoleSpec] = {}
    keys: dict[str, str] = {}
    for key, raw in raw_roles.items():
        role = RoleSpec.from_yaml_dict(raw, name=str(key))
        if role.name in roles:
            raise RoleSchemaError(
                f"{composed_roles_path(project_path)} holds two records for role "
                f"{role.name!r} ({keys[role.name]!r} and {str(key)!r}); a composed "
                f"role's name is unique"
            )
        if project_prohibitions:
            role.assert_inherits(project_prohibitions)
        roles[role.name] = role
        keys[role.name] = str(key)
    return roles


@implements("COM-081", "COM-109", "WID-042")
def find_role_for_task(
    roles: Mapping[str, RoleSpec],
    task: str,
    *,
    enabled_only: bool = True,
) -> RoleSpec | None:
    """The role already composed for ``task``, or ``None`` when there is none.

    COM-081's reuse rule read off the store: a manager holding a task asks
    this before composing anything, and delegates to the role it gets back
    instead of writing a second record for the same work. A role the owner
    switched off (``owner_enabled: false``) or archived is not reused unless
    the caller explicitly asks for those too — the switch would otherwise be
    worked around by the next task that matched it.

    A role deduplication merged away is never handed back either: its record
    still says which task it was composed for, so the lookup follows the
    tombstone to the point that now holds its skills (COM-109) rather than
    delegating to a name nothing works under any more.




    """
    for role in roles.values():
        if not role.composed_for(task):
            continue
        if role.merged:
            surviving = roles.get(resolve_role_name(roles, role.name))
            if surviving is None or (enabled_only and not surviving.selectable):
                continue
            return surviving
        if enabled_only and not role.selectable:
            continue
        return role
    return None


@implements("COM-109")
def resolve_role_name(roles: Mapping[str, RoleSpec], name: str) -> str:
    """The name ``name``'s work goes to now, following COM-109's tombstones.

    The one door every stored reference to a role is read through — a task
    assignment, a line of delegation history, a key of a role's adaptive
    memory. Deduplication does not delete the record it collapses: it leaves it
    in place with :attr:`~src.delegation.role_spec.RoleSpec.merged_into` set, so
    a reference written against the old name is redirected here instead of
    dangling, and a store that was never deduplicated answers with the name it
    was given.

    The chain is followed to its end — a role merged into a role that was
    itself merged resolves to the surviving point in one call — and a chain
    that closes on itself (an edited file) stops at the name it came back to
    rather than looping.


    """
    current = normalise_skill(name)
    seen: set[str] = set()
    while current not in seen:
        seen.add(current)
        role = roles.get(current)
        if role is None or not role.merged:
            return current
        current = role.merged_into
    return current


@implements("COM-109")
def live_roles(roles: Mapping[str, RoleSpec]) -> dict[str, RoleSpec]:
    """The roles that are still points of their own — the tombstones dropped.

    What deduplication measures distances over: a merged record sits at the
    point it was merged into and must not be compared, merged or counted a
    second time.


    """
    return {name: role for name, role in roles.items() if not role.merged}


@implements("WID-042")
def visible_roles(
    roles: Mapping[str, RoleSpec],
    *,
    include_archived: bool = False,
) -> dict[str, RoleSpec]:
    """The composed roles the Agents tree shows, in the order they were loaded.

    Archived roles are hidden by default and come back under the tree's own
    filter (``include_archived=True``); a role the owner merely switched off
    stays in the list, since the tree is where the owner turns it on again.


    """
    return {
        name: role
        for name, role in roles.items()
        if include_archived or not role.archived
    }


@implements("WID-042")
def selectable_roles(roles: Mapping[str, RoleSpec]) -> dict[str, RoleSpec]:
    """The composed roles the ``delegate`` skill's ``select`` step may choose.

    The other half of the owner's switch: a disabled or archived role is not
    offered to ``select`` and so receives no delegated task, while its record
    stays exactly where it was.


    """
    return {name: role for name, role in roles.items() if role.selectable}


@implements("ENT-007", "COM-080", "COM-482", "COM-081", "COM-109")
def save_composed_roles(
    project_path: str | Path,
    roles: Iterable[RoleSpec],
    *,
    author: Author = Author.HUMAN,
    redirect: Mapping[str, str] | None = None,
) -> Path:
    """Merge ``roles`` into the ``roles:`` section by name and return the path.

    Merging by name is also what keeps a role from being written twice: a
    record composed again for the same work replaces the one already there
    under that name rather than joining it.

    Everything else in the file — the registry's ``agents:`` and ``teams:``
    sections, any role not being written — is loaded and written back
    untouched, and the write itself is atomic (:func:`write_atomic`).

    ``author`` says on whose behalf the save is made, and it is what ENT-007's
    SOUL rule is enforced against: a save by
    :attr:`~src.delegation.role_spec.Author.AGENT` may carry only the
    ``identity`` already in the file, so an agent can compose and extend roles
    but can neither give one a SOUL description nor touch the one a human
    wrote. The refusal is a :class:`~src.delegation.role_spec.SoulWriteError`
    and is audited (:func:`audit_soul_rejection`) before it is raised. A human
    author — the owner editing a role — is not checked: the field is theirs.

    Every record is checked before anything is written
    (:meth:`~src.delegation.role_spec.RoleSpec.assert_storable`, then the SOUL
    rule): a role :func:`load_composed_roles` would refuse to read back never
    reaches the file, and since the checks run over the whole batch first, a
    bad record late in it does not leave the good ones half-written — nor does
    a refused SOUL write let the records beside it through.

    ``redirect`` is COM-109's reference migration: a mapping of merged role
    name to the role it was merged into, applied to every reference the file
    itself holds — the ``may_delegate_to`` list of every stored role, the
    merged ones and the untouched ones alike, and the role each composed agent
    was instantiated from. It happens inside this one write, so the records and
    the references that name them move together or not at all: an interrupted
    merge leaves the previous file, never a role merged with half the file
    still pointing at the name it was merged out of.






    """
    path = composed_roles_path(project_path)
    written = list(roles)

    def _check(section: dict[str, Any]) -> None:
        stored_identities = _stored_identities(section)
        for role in written:
            role.assert_storable()
            try:
                assert_soul_write_allowed(
                    role,
                    stored_identity=stored_identities.get(role.name),
                    author=author,
                )
            except SoulWriteError as error:
                audit_soul_rejection(project_path, error)
                raise

    # ``name`` stays inside the record as well as being its key: ENT-007
    # counts it among the seven fields a RoleSpec holds, so a record read on
    # its own is still a whole RoleSpec. The entry is written under its own
    # name, so key and field can never disagree.
    return write_composed_file(
        path,
        {role.name: role.to_yaml_dict() for role in written},
        redirect=redirect,
        check=_check,
    )


@implements("COM-109")
def redirect_stored_references(
    document: dict[str, Any], redirect: Mapping[str, str]
) -> tuple[str, ...]:
    """Point every reference in ``document`` at the role it was merged into.

    Two kinds of reference live in this file and both are rewritten in place:
    the ``may_delegate_to`` list of a stored role and the ``role`` /
    ``role_ref`` of a composed agent. A name the mapping does not mention is
    left exactly as it is, so a redirect only ever moves the roles it names.

    A role that could delegate to one of the roles it has now become would be
    left pointing at itself, so a target that resolves to the record's own name
    is dropped from the list rather than written down as a self-delegation.

    The reference paths that changed come back, in document order — what the
    merge logs and journals as the migration it performed.


    """
    moved = {
        normalise_skill(key): normalise_skill(value) for key, value in redirect.items()
    }
    changed: list[str] = []

    section = document.get(COMPOSED_ROLES_KEY)
    if isinstance(section, dict):
        for key, raw in section.items():
            if not isinstance(raw, dict):
                continue
            delegation = raw.get("delegation")
            if not isinstance(delegation, dict):
                continue
            targets = delegation.get("may_delegate_to")
            if not isinstance(targets, list):
                continue
            owner = normalise_skill(str(key))
            updated: list[str] = []
            for target in targets:
                canonical = normalise_skill(str(target))
                resolved: Any = moved.get(canonical, target)  # str or the raw entry
                if normalise_skill(str(resolved)) == owner:
                    continue
                if resolved not in updated:
                    updated.append(resolved)
            if updated != targets:
                delegation["may_delegate_to"] = updated
                changed.append(f"{COMPOSED_ROLES_KEY}.{key}.delegation.may_delegate_to")

    agents = document.get(COMPOSED_AGENTS_KEY)
    if isinstance(agents, dict):
        for key, raw in agents.items():
            if not isinstance(raw, dict):
                continue
            for field in _AGENT_ROLE_KEYS:
                value = raw.get(field)
                if not isinstance(value, str):
                    continue
                target = moved.get(normalise_skill(value))
                if target is None or target == value:
                    continue
                raw[field] = target
                changed.append(f"{COMPOSED_AGENTS_KEY}.{key}.{field}")

    return tuple(changed)


@implements("ENT-007")
def _stored_identities(section: Mapping[str, Any]) -> dict[str, str]:
    """The ``identity`` each stored record holds, keyed by canonical role name.

    Read off the raw section rather than off loaded records on purpose: the
    SOUL rule has to hold even when another record in the file is malformed,
    and a save that refused an agent's write only after the whole file parsed
    would be a rule with a hole in it. A record whose ``identity`` is absent or
    is not a string counts as no SOUL description at all, which is the reading
    that refuses the most.


    """
    identities: dict[str, str] = {}
    for key, raw in section.items():
        if not isinstance(raw, dict):
            continue
        value = raw.get("identity")
        identities[normalise_skill(str(key))] = value if isinstance(value, str) else ""
    return identities


@implements("ENT-007", "COM-054", "COM-101", "COM-483")
def audit_soul_rejection(
    project_path: str | Path,
    error: SoulWriteError,
    *,
    elements: Sequence[str] = ("ENT-007",),
) -> None:
    """Record a refused SOUL write in the journal — the one auditor every path uses.

    Every path that refuses a SOUL write — composing a role, editing
    ``identity`` directly, writing the SOUL identity file to disk — calls
    this one function rather than keeping an auditor of its own (COM-483), so
    the refusal is journaled the same way regardless of where the write came
    from: one :data:`~src.delegation.role_spec.SOUL_WRITE_REJECTED_KIND` event
    naming the role, whether the write would have created or changed the SOUL
    description, and who made it. The attempted text itself is deliberately not
    written down: the point of the record is the attempt, not its content.
    ``elements`` lets each caller keep naming the requirement its own path is
    accountable to, without needing a second auditor to do it.

    Best-effort, like every other journal producer: a project without a journal
    (or one that cannot be appended to) still gets the refusal — the caller's
    :class:`~src.delegation.role_spec.SoulWriteError` is raised either way, and
    a failing audit must not replace it with an error about the journal.





    """
    from src.tracing import emit_op_event

    payload: dict[str, Any] = {
        "role": error.role_name,
        "action": error.action.value,
        "author": error.author.value,
        "reason": str(error),
    }
    if error.path:
        payload["path"] = error.path
    try:
        emit_op_event(
            SOUL_WRITE_REJECTED_KIND,
            "warn",
            SOUL_WRITE_REJECTED_KIND,
            payload,
            project_path=project_path,
            elements=list(elements),
            element_id="COM-054",
            delivery=True,
            operation=SOUL_WRITE_REJECTED_KIND,
        )
    except Exception:
        logger.warning(
            "Could not journal the refused SOUL write on role %r.",
            error.role_name,
            exc_info=True,
        )


@implements("COM-082", "COM-107", "COM-110", "WID-042")
def migrate_composed_roles(project_path: str | Path) -> tuple[str, ...]:
    """Write the current schema's defaults into records stored without them.

    A file written before ``origin``, ``journal``, ``archived`` (WID-042),
    ``owner`` and ``last_delegated_at`` (COM-082), ``structural_type`` and
    ``parent`` (COM-110) and ``vector``
    (COM-107) existed already loads —
    :meth:`~src.delegation.role_spec.RoleSpec.from_yaml_dict` defaults
    them, an existing role becoming ``archived: false``, owned by nobody in
    particular, standing in the graph as an ``executor`` under no parent and
    holding no computed point yet — so this is not
    needed to read one; it is what makes the file
    itself say what the loaded roles say, for whoever reads or edits it by
    hand. Idempotent: a file already carrying the keys is left alone and an
    empty (or absent) one is not created, so it can be run at every startup.
    The names of the migrated roles come back, in file order.





    """
    path = composed_roles_path(project_path)
    raw_roles = _load_file(path).get(COMPOSED_ROLES_KEY)
    if not isinstance(raw_roles, dict):
        return ()

    stale = [
        normalise_skill(str(key))
        for key, raw in raw_roles.items()
        if isinstance(raw, dict) and not set(raw) >= _MIGRATED_KEYS
    ]
    if not stale:
        return ()

    roles = load_composed_roles(project_path)
    migrated = tuple(name for name in stale if name in roles)
    save_composed_roles(project_path, [roles[name] for name in migrated])
    return migrated


@implements("COM-081")
def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` so a reader sees either the old file or the new.

    The temporary file is created in ``path``'s own directory, which is what
    makes :func:`os.replace` a rename within one filesystem and therefore
    atomic; it is flushed and fsynced first, so a crash after the rename
    cannot leave the new name pointing at unwritten bytes. The temporary file
    is removed if anything fails before the rename.


    """
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
