"""The curator: composed roles nothing delegates to any more are archived.

COM-082's second paragraph, as a process. The journal beside it
(:mod:`src.delegation.composed_journal`) records why every composed role
exists; this module records when one stopped being used, and acts on it:
«The curator periodically checks the activity of composed-roles and archives roles,
not used in delegation within the configured threshold».

Three parts, and they are deliberately separable:

activity
    :func:`record_delegation` stamps
    :attr:`~src.delegation.role_spec.RoleSpec.last_delegated_at` on the role
    the ``delegate`` step just handed a subtask to
    (:func:`src.agents.project_manager.task_role.delegate_to_task_role`). It
    is the only thing written on the hot path, it is best-effort, and it is
    what the whole sweep is measured against — the handover is the *use* the
    requirement speaks of, so a role that keeps receiving work keeps moving
    its stamp forward and is never a candidate.

the sweep
    :func:`inactive_roles` is the decision, pure and over records already in
    memory: which roles have been idle longer than the configured threshold,
    and by how much. :func:`sweep` is the same decision acted on — each role
    archived through :func:`~src.delegation.role_switch.set_composed_role_state`,
    so archiving goes through WID-042's one door and leaves a ``team/composed``
    line naming :data:`~src.delegation.role_switch.CURATOR_DECISION` as who
    decided and how long the role had been idle.

the threshold
    Configuration, never a constant here (:class:`CuratorConfig`,
    :func:`load_curator_config`): the ``delegation.role_curator`` section of
    the project's ``local.yaml``, beside ``delegation.role_space``. A section
    that is present and unusable is reported rather than survived — a curator
    running on a silently defaulted threshold would archive roles the owner
    never meant it to.

:class:`RoleCurator` is the «periodically» — a daemon thread that runs
:func:`sweep` every :attr:`CuratorConfig.sweep_interval_hours` and can be
stopped. Nothing here starts it: a sweep is a write to the project, so who
runs it is the surface that owns the project, and everything the curator does
is reachable as a plain call for a CLI, a test or an operator who would rather
sweep once by hand.

Archiving is reversible and stays reversible — that is the requirement's own
word. Nothing is deleted: the :class:`~src.delegation.role_spec.RoleSpec` is
written back whole with :attr:`~src.delegation.role_spec.RoleSpec.archived`
set, so the role only leaves the Agents tree and the ``select`` step
(:func:`~src.delegation.role_store.selectable_roles`) while every decision
ever taken about it stays in the journal. :func:`restore_role` is the way
back, and it is the owner's: the caller has to resolve to a human
(:func:`~src.delegation.role_switch.author_for_caller`) and, when the record
names an owner of its own, to be that owner or the project's.

What the curator will *not* archive is as much of the rule as what it will:

* a role the owner switched off — that state is the owner's decision, and a
  curator that archived it on top would hide a role out of the tree the owner
  deliberately left in it;
* a role already archived, and a role deduplication merged away (COM-109) —
  neither is in play, so neither can be idle;
* a role whose idleness cannot be measured at all: no delegation stamp and no
  composition moment to fall back on. A role whose age is unknown is left
  alone rather than archived on a guess.


"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.config.unknown_fields import skip_unknown_fields
from src.delegation.composed_journal import (
    COMPOSED_JOURNAL_KIND,
    ComposedAction,
    ComposedJournalEntry,
    ComposedTrigger,
    append_entry,
)
from src.delegation.role_space import CONFIG_FILE_NAME, CONFIG_SECTION
from src.delegation.role_spec import (
    Author,
    OwnerOnlyError,
    RoleSpec,
    mark_delegated,
    normalise_skill,
)
from src.delegation.role_store import (
    COMPOSED_AGENTS_KEY,
    composed_roles_path,
    load_composed_roles,
    resolve_role_name,
    save_composed_roles,
    write_composed_file,
)
from src.delegation.role_switch import (
    CURATOR_DECISION,
    OWNER_CALLER,
    OWNER_DECISION,
    UnknownComposedRoleError,
    author_for_caller,
    default_justification,
    set_composed_role_state,
)
from src.journal.models import now_ts
from src.tracing import implements, implements_module

implements_module("COM-082")


logger = logging.getLogger(__name__)

__all__ = [
    "CONFIG_KEY",
    "DEFAULT_CURATOR_CONFIG",
    "CuratorConfig",
    "CuratorConfigError",
    "IdleRole",
    "RoleCurator",
    "curator_config",
    "idle_role",
    "inactive_roles",
    "load_curator_config",
    "record_delegation",
    "restore_role",
    "sweep",
]

#: Where the threshold lives: the ``role_curator`` key of the ``delegation``
#: section of the project's ``local.yaml`` — the file and section
#: :mod:`src.delegation.role_space` already reads its own thresholds from.
CONFIG_KEY = "role_curator"

#: Seconds in a day, as the idle measure counts them.
_SECONDS_PER_DAY = 86_400.0

#: How long :meth:`RoleCurator.stop` waits for the sweeping thread to end.
_JOIN_TIMEOUT_SECONDS = 5.0


class CuratorConfigError(ValueError):
    """The ``delegation.role_curator`` section is present and unusable."""


@implements("COM-082")
class CuratorConfig(BaseModel):
    """The curator's threshold, its period, and whether it runs at all.

    :attr:`inactive_after_days` is the requirement's «configured threshold»: a
    composed role that has not been delegated to for at least this long is
    archived. :attr:`sweep_interval_hours` is how often
    :class:`RoleCurator` looks, and is deliberately not the same number — the
    threshold is a policy about roles, the period is a property of the process
    checking it.

    :attr:`enabled` is the off switch. Archiving is reversible, but a project
    that would rather keep every role it ever composed should not have to set
    an absurd threshold to say so.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the sweep archives anything at all.
    enabled: bool = True
    #: Days without a delegation after which a role is archived.
    inactive_after_days: float = Field(default=30.0, gt=0.0)
    #: How often :class:`RoleCurator` runs the sweep.
    sweep_interval_hours: float = Field(default=24.0, gt=0.0)

    @property
    def sweep_interval_seconds(self) -> float:
        """The period as the thread's :meth:`threading.Event.wait` takes it."""
        return self.sweep_interval_hours * 3600.0


#: The threshold in force when no section configures one.
DEFAULT_CURATOR_CONFIG = CuratorConfig()


@implements("COM-082")
class IdleRole(BaseModel):
    """How long one composed role has gone without being delegated to.

    :attr:`since` is the moment the idleness is counted from — the role's last
    delegation, or the moment it was composed when nothing has ever been
    delegated to it — and :attr:`measured_from` says which of the two it is,
    so a role archived without ever having been used is not read back as one
    that was used and then abandoned.

    :attr:`days` is the measured idleness and :attr:`threshold_days` the bound
    it was compared against; both are carried on the record because the
    journal line the archiving writes quotes them, and a reader months later
    must not have to recompute a number against a threshold that has since
    been changed.


    """

    model_config = ConfigDict(frozen=True)

    name: str
    #: The moment idleness is counted from, ISO-8601; empty when unmeasurable.
    since: str = ""
    #: ``delegation`` or ``composition`` — which moment :attr:`since` is.
    measured_from: str = ""
    days: float = Field(default=0.0, ge=0.0)
    threshold_days: float = Field(default=0.0, ge=0.0)
    #: Origin recorded on the composed role/agent (e.g. plan/task id or RoleOrigin).
    origin: str = ""
    #: Explicit archival reason for non-idle archival (e.g. finished/gone plan).
    reason: str = ""

    @property
    def measurable(self) -> bool:
        """Whether the role's idleness could be measured at all."""
        return bool(self.since)

    @property
    def over_threshold(self) -> bool:
        """Whether the role has been idle for at least the configured threshold."""
        return self.measurable and self.days >= self.threshold_days

    @property
    @implements("COM-082")
    def justification(self) -> str:
        """Why the role was archived, as the ``team/composed`` line puts it.

        Never a bare "unused": it names the number, the threshold and which
        moment the count started from, since the journal is what the owner
        reads when deciding whether to restore the role.


        """
        if self.reason:
            origin_part = f" (origin {self.origin})" if self.origin else ""
            return (
                f"archived by the curator: {self.name}{origin_part} — {self.reason}; "
                "the record is kept and the role leaves the Agents tree and the "
                "delegate skill's select step until its owner restores it"
            )
        used = (
            "last delegated to"
            if self.measured_from == "delegation"
            else "composed and never delegated to, so counted from"
        )
        return (
            f"archived by the curator: {used} {self.since}, "
            f"{self.days:.1f} day(s) idle against a threshold of "
            f"{self.threshold_days:.1f}; the record is kept and the role leaves "
            "the Agents tree and the delegate skill's select step until its "
            "owner restores it"
        )


def _moment(ts: str) -> datetime | None:
    """``ts`` as an aware UTC datetime, or ``None`` when it is not a moment.

    Tolerant on purpose, and only here: an unreadable stamp makes the role
    unmeasurable, which leaves it alone. The alternative — treating a stamp
    nobody can parse as "idle forever" — would archive roles because of a
    typo in a hand-edited file.
    """
    text = (ts or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@implements("COM-082")
def idle_role(
    role: RoleSpec,
    *,
    threshold_days: float,
    now: str = "",
) -> IdleRole:
    """How long ``role`` has been idle, measured against ``threshold_days``.

    The last delegation is the measure; a role nothing has ever been delegated
    to is measured from the moment it was composed, because a role composed
    months ago and never used is exactly the disuse the requirement is about —
    while one composed minutes ago has simply not had its turn yet.

    A role with neither moment (or with a stamp that is not a moment) comes
    back unmeasurable — :attr:`IdleRole.over_threshold` is false, so it is
    never archived.

    Pure: no file, no clock of its own beyond ``now``, which defaults to the
    journal's UTC clock.


    """
    reference = _moment(now) or datetime.now(UTC)
    stamp = _moment(role.last_delegated_at)
    measured_from = "delegation"
    if stamp is None:
        stamp = _moment(role.provenance.composed_at)
        measured_from = "composition"
    if stamp is None:
        return IdleRole(
            name=role.name,
            threshold_days=threshold_days,
            origin=role.origin.value,
        )

    elapsed = (reference - stamp).total_seconds() / _SECONDS_PER_DAY
    return IdleRole(
        name=role.name,
        since=stamp.isoformat().replace("+00:00", "Z"),
        measured_from=measured_from,
        # A stamp in the future (a clock skew, an edited file) is idleness of
        # zero rather than a negative age the model would refuse.
        days=max(0.0, elapsed),
        threshold_days=threshold_days,
        origin=role.origin.value,
    )


@implements("COM-082")
def inactive_roles(
    roles: Mapping[str, RoleSpec],
    *,
    config: CuratorConfig = DEFAULT_CURATOR_CONFIG,
    now: str = "",
) -> tuple[IdleRole, ...]:
    """The roles the curator would archive, longest idle first.

    The decision, separated from acting on it: this reads records and writes
    nothing, so the same call answers «what will be archived» for a dry run
    and drives :func:`sweep` for the real one.

    Only roles actually in play are candidates — see the module docstring for
    why an archived, merged or switched-off role is passed over rather than
    counted as idle.


    """
    reference = now.strip() or now_ts()
    idle = [
        idle_role(role, threshold_days=config.inactive_after_days, now=reference)
        for role in roles.values()
        if role.selectable and not role.merged and not role.pinned
    ]
    return tuple(
        sorted(
            (entry for entry in idle if entry.over_threshold),
            key=lambda entry: (-entry.days, entry.name),
        )
    )


def _load_composed_document(project_path: str | Path) -> dict[str, Any]:
    path = composed_roles_path(project_path)
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _extract_task_scope(
    agent_key: str,
    raw: Mapping[str, Any],
    task_index: Mapping[str, Any],
) -> tuple[str, tuple[str, ...], str] | None:
    """Extract ``(plan_id, task_ids, origin)`` for a task-scoped composed agent.

    Returns ``None`` when the agent record is not scoped to a delivery plan.
    """
    origin_str = str(raw.get("origin") or "").strip()
    raw_for_tasks = [
        str(t).strip() for t in (raw.get("for_tasks") or []) if str(t).strip()
    ]
    raw_task_id = str(raw.get("task_id") or "").strip()
    indexed_keys = [
        str(k).strip()
        for k, v in task_index.items()
        if str(v).strip() == agent_key and str(k).strip()
    ]

    plan_id = ""
    task_ids: list[str] = []

    def _add_task(tid: str) -> None:
        cleaned = tid.strip()
        if cleaned and cleaned not in task_ids:
            task_ids.append(cleaned)

    for key in indexed_keys:
        if "::" in key:
            p, tid = key.split("::", 1)
            if p.strip() and not plan_id:
                plan_id = p.strip()
            _add_task(tid)

    if "::" in origin_str:
        p, tid = origin_str.split("::", 1)
        if p.strip() and not plan_id:
            plan_id = p.strip()
        _add_task(tid)
    elif origin_str.startswith("PLAN-"):
        parts = origin_str.split()
        if parts and not plan_id:
            plan_id = parts[0]
        if len(parts) >= 3 and parts[1].lower() == "task":
            _add_task(parts[2])
    elif (raw_for_tasks or raw_task_id) and origin_str and origin_str.lower() != "init":
        if not plan_id:
            plan_id = origin_str

    for item in [raw_task_id, *raw_for_tasks]:
        if not item:
            continue
        if "::" in item:
            p, tid = item.split("::", 1)
            if p.strip() and not plan_id:
                plan_id = p.strip()
            _add_task(tid)
        else:
            _add_task(item)

    if not plan_id:
        return None
    return plan_id, tuple(task_ids), origin_str or plan_id


def _load_delivery_plans(
    project_path: Path,
) -> tuple[dict[str, Any], Any] | None:
    """Load delivery plans and ``plan_task_status`` via ``plugin_symbol``."""
    from src.extensions.symbols import plugin_symbol

    try:
        load_plans = plugin_symbol("delivery.plans", "load_plans")
        plan_task_status = plugin_symbol("delivery.plans", "plan_task_status")
    except ImportError:
        return None
    return load_plans(project_path), plan_task_status


def _task_scoped_archive_reason(
    project_path: Path,
    plan_id: str,
    task_ids: tuple[str, ...],
    plans: Mapping[str, Any],
    plan_task_status: Any,
    status_cache: dict[str, dict[str, str]],
) -> str | None:
    """Return the archival reason if the plan is gone/closed/superseded or its tasks are done."""
    plan = plans.get(plan_id)
    if plan is None:
        return f"plan {plan_id} is gone"
    superseded_by = getattr(plan, "superseded_by", None)
    if superseded_by:
        return f"plan {plan_id} is superseded by {superseded_by}"
    if bool(getattr(plan, "terminal", False)):
        detail = getattr(plan, "terminal_reason", "") or "terminal"
        return f"plan {plan_id} is closed ({detail})"

    if plan_id not in status_cache:
        status_cache[plan_id] = plan_task_status(project_path, plan_id, plans=plans)
    statuses = status_cache[plan_id]
    if task_ids:
        if all(statuses.get(tid) == "done" for tid in task_ids):
            return f"task(s) {', '.join(task_ids)} of plan {plan_id} are done"
    else:
        plan_tasks = getattr(plan, "tasks", None) or ()
        if plan_tasks and all(statuses.get(t.id) == "done" for t in plan_tasks):
            return f"all tasks of plan {plan_id} are done"
    return None


@implements("COM-082")
def _sweep_task_scoped_agents(
    project_path: str | Path,
    *,
    reference: str,
) -> list[IdleRole]:
    """Archive task-scoped composed agents in ``agents.composed.yaml`` whose
    tasks are done or whose plan is closed, superseded or gone.
    """
    data = _load_composed_document(project_path)
    agents_raw = data.get(COMPOSED_AGENTS_KEY)
    if not isinstance(agents_raw, dict) or not agents_raw:
        return []
    task_index = data.get("composed_for_tasks")
    if not isinstance(task_index, dict):
        task_index = {}

    candidates: list[tuple[str, dict[str, Any], str, tuple[str, ...], str]] = []
    for agent_key, raw in agents_raw.items():
        if (
            not isinstance(raw, dict)
            or bool(raw.get("archived"))
            or bool(raw.get("pinned"))
        ):
            continue
        scope = _extract_task_scope(str(agent_key), raw, task_index)
        if scope is None:
            continue
        plan_id, task_ids, origin_str = scope
        candidates.append((str(agent_key), raw, plan_id, task_ids, origin_str))

    if not candidates:
        return []

    project_dir = Path(project_path)
    loaded = _load_delivery_plans(project_dir)
    if loaded is None:
        return []
    plans, plan_task_status = loaded
    status_cache: dict[str, dict[str, str]] = {}

    archived: list[IdleRole] = []
    for agent_key, raw, plan_id, task_ids, origin_str in candidates:
        reason = _task_scoped_archive_reason(
            project_dir,
            plan_id,
            task_ids,
            plans,
            plan_task_status,
            status_cache,
        )
        if reason is None:
            continue

        entry = IdleRole(name=agent_key, origin=origin_str, reason=reason)
        task_label = " ".join(task_ids) or str(raw.get("task_title") or "")
        skills = tuple(
            str(s)
            for s in (raw.get("skills") or ())
            if isinstance(s, str) and s.strip()
        )
        try:
            append_entry(
                project_path,
                ComposedJournalEntry(
                    ts=reference,
                    kind=COMPOSED_JOURNAL_KIND,
                    action=ComposedAction.ARCHIVED,
                    author=CURATOR_DECISION,
                    role_name=agent_key,
                    origin=origin_str,
                    task=task_label,
                    skills=skills,
                    justification=entry.justification,
                    trigger=ComposedTrigger.ARCHIVAL,
                ),
            )
            updated_raw = dict(raw)
            updated_raw["archived"] = True
            updated_raw["archived_at"] = reference
            updated_raw["archived_reason"] = reason
            write_composed_file(
                composed_roles_path(project_path),
                agents={agent_key: updated_raw},
            )
        except Exception:
            logger.warning(
                "The curator could not archive task-scoped composed agent %r; "
                "it is left in play and the next sweep will try again.",
                agent_key,
                exc_info=True,
            )
            continue
        archived.append(entry)
    return archived


@implements("COM-082")
def sweep(
    project_path: str | Path,
    *,
    config: CuratorConfig | None = None,
    now: str = "",
) -> tuple[IdleRole, ...]:
    """Archive every composed role idle past the threshold and every
    task-scoped composed agent whose tasks are done or whose plan is closed,
    superseded or gone; answer with them.

    One run of the curator: the roles are read, the idle ones are picked
    (:func:`inactive_roles`) and each is archived through
    :func:`~src.delegation.role_switch.set_composed_role_state` — the one door
    WID-042 allows the archive flag to move through, which journals the
    decision to ``team/composed`` *before* it rewrites the record. Each line
    names :data:`~src.delegation.role_switch.CURATOR_DECISION` as the author
    and :attr:`IdleRole.justification` as the reason, so the owner reading the
    journal sees how long the role had been idle and against which threshold.

    Task-scoped agents in ``agents.composed.yaml`` whose tasks are done or
    whose plan is closed, superseded or gone are archived in the same pass:
    their archival is journaled under ``COMPOSED_JOURNAL_KIND`` naming the
    role, its origin and the reason before the agent record is marked
    ``archived: true`` with its origin preserved.

    ``config`` defaults to the project's own (:func:`load_curator_config`).
    A curator switched off sweeps nothing and says so by answering empty,
    without reading a single record.

    Idempotent: a role archived by one sweep is no longer selectable, so the
    next sweep passes over it.

    A role that cannot be archived — an unwritable journal, a record that
    vanished between the read and the write — is logged and skipped rather
    than taking the rest of the sweep down with it; the roles it did archive
    are the ones that come back.


    """
    thresholds = config if config is not None else load_curator_config(project_path)
    if not thresholds.enabled:
        return ()

    reference = now.strip() or now_ts()
    roles = load_composed_roles(project_path)
    archived: list[IdleRole] = []
    for entry in inactive_roles(roles, config=thresholds, now=reference):
        try:
            set_composed_role_state(
                project_path,
                entry.name,
                archived=True,
                author=Author.HUMAN,
                decided_by=CURATOR_DECISION,
                justification=entry.justification,
                decided_at=reference,
            )
        except Exception:
            logger.warning(
                "The curator could not archive composed role %r; it is left in "
                "play and the next sweep will try again.",
                entry.name,
                exc_info=True,
            )
            continue
        archived.append(entry)
    archived.extend(_sweep_task_scoped_agents(project_path, reference=reference))
    return tuple(archived)


@implements("COM-082")
def restore_role(
    project_path: str | Path,
    role_name: str,
    *,
    caller: str = OWNER_CALLER,
    justification: str = "",
) -> RoleSpec:
    """Take a role back out of the archive — the owner's operation.

    The reversal COM-082 requires: nothing was deleted when the curator
    archived the role, so restoring it is one flag and the role is the same
    role, with the skills, the SOUL description and the provenance it had.
    It becomes visible in the Agents tree again and is offered to the
    ``delegate`` skill's ``select`` step again, and the restoration is itself a
    ``team/composed`` decision
    (:attr:`~src.delegation.composed_journal.ComposedAction.RESTORED`).

    Who may do it is WID-042's rule, unchanged: ``caller`` has to resolve to a
    human through :func:`~src.delegation.role_switch.author_for_caller`, which
    is fail-closed — an agent key, an anonymous or an unnamed caller is
    :class:`~src.delegation.role_spec.OwnerOnlyError` and writes nothing. The
    record's own :attr:`~src.delegation.role_spec.RoleSpec.owner` says who the
    role belongs to but is deliberately *not* read as an authorisation
    identity: caller identities arrive from the tool boundary, where an agent
    names itself, so a role owned by ``alice`` restored on the word of a
    caller calling itself ``alice`` would be the hole the fail-closed
    resolution exists to close. The owner reaches this through their own
    surfaces, as they do the switch beside it.

    A role that is not archived is left alone and answered with: restoring a
    role already in play is not a decision and leaves no journal line.


    """
    name = normalise_skill(role_name)
    author = author_for_caller(caller)
    if author is not Author.HUMAN:
        raise OwnerOnlyError(
            f"composed role {name!r} is restored by its owner only; a call by "
            f"{author.value} is rejected and the role stays archived"
        )

    roles = load_composed_roles(project_path)
    role = roles.get(name)
    if role is None:
        data = _load_composed_document(project_path)
        agents_raw = data.get(COMPOSED_AGENTS_KEY)
        if isinstance(agents_raw, dict):
            matched_key: str | None = None
            if role_name in agents_raw:
                matched_key = role_name
            else:
                for key in agents_raw:
                    if normalise_skill(str(key)) == name:
                        matched_key = str(key)
                        break
            if matched_key is not None and isinstance(agents_raw[matched_key], dict):
                raw_agent = agents_raw[matched_key]
                if not bool(raw_agent.get("archived")):
                    return dict(raw_agent)  # type: ignore[return-value]
                origin_str = str(raw_agent.get("origin") or "").strip()
                append_entry(
                    project_path,
                    ComposedJournalEntry(
                        kind=COMPOSED_JOURNAL_KIND,
                        action=ComposedAction.RESTORED,
                        author=OWNER_DECISION,
                        role_name=matched_key,
                        origin=origin_str,
                        skills=tuple(
                            str(s)
                            for s in (raw_agent.get("skills") or ())
                            if isinstance(s, str) and s.strip()
                        ),
                        justification=(
                            justification.strip()
                            or default_justification(
                                ComposedAction.RESTORED, OWNER_DECISION
                            )
                        ),
                        trigger=ComposedTrigger.ARCHIVAL,
                    ),
                )
                updated_agent = dict(raw_agent)
                updated_agent["archived"] = False
                updated_agent.pop("archived_at", None)
                updated_agent.pop("archived_reason", None)
                write_composed_file(
                    composed_roles_path(project_path),
                    agents={matched_key: updated_agent},
                )
                return updated_agent  # type: ignore[return-value]
        raise UnknownComposedRoleError(
            f"{project_path} holds no composed role {name!r}; "
            f"known roles: {', '.join(sorted(roles)) or 'none'}"
        )

    if not role.archived:
        return role

    return set_composed_role_state(
        project_path,
        name,
        archived=False,
        author=author,
        justification=justification,
    )


@implements("COM-082")
def record_delegation(
    project_path: str | Path,
    role_name: str,
    *,
    ts: str = "",
) -> RoleSpec | None:
    """Stamp a composed role as delegated to, now — the ``delegate`` step's write.

    What makes the curator's measure true: the handover records itself on the
    role it handed work to, so «was not used in delegation» is a fact
    read off the record rather than a guess from the project journal.

    A name that is not a composed role — one of the tree's declared roles, a
    name nothing is stored under — answers ``None`` and writes nothing: only
    composed roles are curated. A name deduplication merged away is followed
    to the surviving role (COM-109), which is the role the work actually went
    to and therefore the one that was used.

    The save is made on behalf of the agent that delegated
    (:attr:`~src.delegation.role_spec.Author.AGENT`) and carries the stored
    record otherwise unchanged, so it passes ENT-007's SOUL rule without the
    handover needing any rights over the role.


    """
    roles = load_composed_roles(project_path)
    name = resolve_role_name(roles, role_name)
    role = roles.get(name)
    if role is None:
        return None

    stamped = mark_delegated(role, ts.strip() or now_ts())
    save_composed_roles(project_path, [stamped], author=Author.AGENT)
    return stamped


@implements("COM-082")
def curator_config(values: Mapping[str, Any]) -> CuratorConfig:
    """Validate a raw ``role_curator`` mapping into a :class:`CuratorConfig`.

    Every rejection of the model — an unknown key, a threshold that is not a
    positive number — comes back as one :class:`CuratorConfigError` naming the
    section, which is what a caller holding an already-parsed config shows the
    owner.


    """
    try:
        return CuratorConfig(**dict(values))
    except ValidationError as error:
        raise CuratorConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} is invalid: {error}"
        ) from error


@implements("COM-082")
def load_curator_config(project_path: str | Path | None = None) -> CuratorConfig:
    """Read ``delegation.role_curator`` from the project's ``local.yaml``.

    An absent file or an absent section means :data:`DEFAULT_CURATOR_CONFIG`.
    A section that is there and unusable — unreadable YAML, something other
    than a mapping, a threshold the model refuses — raises
    :class:`CuratorConfigError` instead of quietly falling back: a curator
    running on a threshold nobody configured would archive roles the owner
    still wanted in play.


    """
    path = Path(project_path or Path.cwd()) / CONFIG_FILE_NAME
    if not path.exists():
        return CuratorConfig()

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise CuratorConfigError(f"{path} could not be read: {error}") from error

    if document is None:
        return CuratorConfig()
    if not isinstance(document, Mapping):
        raise CuratorConfigError(
            f"{path} is a mapping of sections, got {type(document).__name__}"
        )

    section = document.get(CONFIG_SECTION)
    if section is None:
        return CuratorConfig()
    if not isinstance(section, Mapping):
        raise CuratorConfigError(
            f"{CONFIG_SECTION!r} of {path} is a mapping, got {type(section).__name__}"
        )

    values = section.get(CONFIG_KEY)
    if values is None:
        return CuratorConfig()
    if not isinstance(values, Mapping):
        raise CuratorConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} of {path} is a mapping of settings, "
            f"got {type(values).__name__}"
        )

    # A key this section does not know is skipped and reported, not refused:
    # the file is read live by whichever build runs.
    values, _ = skip_unknown_fields(
        CuratorConfig, values, file=path, prefix=f"{CONFIG_SECTION}.{CONFIG_KEY}"
    )
    return curator_config(values)


@implements("COM-082")
class RoleCurator:
    """The «periodically» of COM-082: :func:`sweep` on a timer, in the background.

    A daemon thread that sweeps once on start and then every
    :attr:`CuratorConfig.sweep_interval_hours`, and stops within one wait when
    asked to. ``start()`` and ``stop()`` are idempotent and safe from any
    thread; the sweeping itself only ever runs on this instance's own thread,
    so two sweeps never overlap.

    The config is read once, when the curator is constructed, unless one is
    passed in — the period is the thread's own property and changing it under
    a running thread would mean a sweep on a schedule nobody asked for. A
    curator constructed while :attr:`CuratorConfig.enabled` is false starts
    nothing.

    A sweep that raises does not kill the curator: the failure is logged and
    the next period comes round as usual, since the alternative is a project
    whose roles silently stop being curated after one bad run.


    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        config: CuratorConfig | None = None,
    ) -> None:
        self._project_path = Path(project_path)
        self._config = (
            config if config is not None else load_curator_config(project_path)
        )
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def config(self) -> CuratorConfig:
        """The threshold and the period this curator runs under."""
        return self._config

    def start(self) -> None:
        """Start sweeping. A no-op when already running, or when switched off."""
        if not self._config.enabled:
            logger.debug(
                "The composed-role curator is switched off for %s; not starting.",
                self._project_path,
            )
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                name="composed-role-curator",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        """Stop sweeping and wait (bounded) for the thread to end."""
        with self._lock:
            stop_event = self._stop_event
            thread = self._thread
            self._thread = None
        stop_event.set()
        if thread is not None:
            thread.join(timeout=_JOIN_TIMEOUT_SECONDS)

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def sweep_once(self) -> tuple[IdleRole, ...]:
        """Run one sweep on the calling thread, under this curator's config."""
        return sweep(self._project_path, config=self._config)

    def _run(self) -> None:
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                archived = self.sweep_once()
            except Exception:
                logger.warning(
                    "A composed-role curator sweep over %s failed; the next one "
                    "runs as scheduled.",
                    self._project_path,
                    exc_info=True,
                )
            else:
                if archived:
                    logger.info(
                        "The curator archived %d unused composed role(s) in %s: %s",
                        len(archived),
                        self._project_path,
                        ", ".join(entry.name for entry in archived),
                    )
            stop_event.wait(self._config.sweep_interval_seconds)

    def __enter__(self) -> RoleCurator:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
