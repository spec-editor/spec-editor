"""The one role-pause state — read by the slots and by ``delivery_status``.

A provider limit pauses a role (COM-088): the manager writes the pause to
``<project>/.spec-editor/provider_pauses.json`` — provider, model, reason,
the ``reset_at`` the provider gave and the ``resume_at`` that is
``reset_at`` plus the guard margin. That file is the state; this module is
the *only* way anything outside the manager reads it.

Two callers, one answer:

* the task-claim side of the worker/slot manager asks
  :func:`claims_allowed` before it touches the role's stream — ``False``
  parks every slot of the role: no ``XREADGROUP``, no task taken, no
  provider CLI run started, the queue left exactly as it was (COM-263);
* ``delivery_status`` asks :func:`pause_status_by_role` for the pause it
  shows — the same record, not a second, independently kept count
  (COM-265).

The pause lifts by the clock alone: once ``resume_at`` is in the past
:func:`claims_allowed` is ``True`` again on the very next poll, so the
slots resume claiming without an operator command and without a restart.
A run already in flight is never consulted here — nothing in this module
can stop one, which is exactly COM-263 clause 4.

Nothing here raises: a missing, unreadable or corrupt state file means no
pause, because a worker that cannot read the state must keep working
rather than park forever.

**The second reason the slots park: an environment incident** (COM-336).
One and the same error signature (:mod:`data.error_signatures`) seen on ``N``
or more tasks inside ``M`` minutes is not ``N`` failed tasks — it is one
breakage of the environment, and it is qualified as such here:
:func:`record_signature_failure` opens exactly one
:class:`EnvironmentIncident` for the signature, carrying the affected tasks,
the signature and the first and the last time it was seen. While that
incident stands :func:`claims_allowed` is ``False`` for every role — no new
task is handed to a slot — the attempts of the affected tasks are not spent
(:func:`attempt_chargeable`), and the owner gets exactly one escalation
(:func:`claim_environment_escalation`). A confirmed repair
(:func:`resolve_environment_incident`) both resumes the handing out of tasks
and answers with the tasks to re-queue, so the held tasks are retried
automatically rather than by an operator command. ``N``, ``M`` and the
location of the signature memory the sightings are counted out of are
configuration — ``delivery.environment_incident`` of ``local.yaml``, read by
:func:`load_environment_incident_config`.

@implements COM-263
@implements COM-265
@implements COM-336
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from data.error_signatures import ERROR_SIGNATURE_STATE_FILE
from src.utils.timeutil import _iso, _now, to_utc

#: Where the manager keeps the pauses, relative to the project root. The
#: single definition of that location — the delivery manager that writes a
#: pause imports this very constant rather than spelling the path again.
PAUSE_STATE_FILE = Path(".spec-editor") / "provider_pauses.json"

#: Where the environment incidents of COM-336 are kept, beside the pauses.
ENVIRONMENT_INCIDENT_STATE_FILE = Path(".spec-editor") / "environment_incidents.json"

#: The section and the key of ``local.yaml`` ``N`` and ``M`` are read from.
CONFIG_SECTION = "delivery"
ENVIRONMENT_INCIDENT_CONFIG_KEY = "environment_incident"

#: What an incident id starts with, so it is recognisable in an escalation
#: text or a journal payload without being looked up.
ENVIRONMENT_INCIDENT_PREFIX = "env-incident"

__all__ = [
    "CONFIG_SECTION",
    "ENVIRONMENT_INCIDENT_CONFIG_KEY",
    "ENVIRONMENT_INCIDENT_PREFIX",
    "ENVIRONMENT_INCIDENT_STATE_FILE",
    "PAUSE_STATE_FILE",
    "EnvironmentEscalationClaim",
    "EnvironmentIncident",
    "EnvironmentIncidentConfig",
    "EnvironmentIncidentResolution",
    "EnvironmentIncidentStore",
    "EnvironmentIncidentUpdate",
    "RolePauseState",
    "SignatureSighting",
    "active_role_pause",
    "attempt_chargeable",
    "claim_environment_escalation",
    "claims_allowed",
    "environment_incident_for_task",
    "held_pushes",
    "load_environment_incident_config",
    "load_role_pauses",
    "open_environment_incidents",
    "pause_status",
    "pause_status_by_role",
    "paused_environment_incident",
    "record_signature_failure",
    "resolve_environment_incident",
]


@dataclass(frozen=True, slots=True)
class RolePauseState:
    """One role waiting out one provider limit, as stored.

    ``reset_at`` is what the provider said; ``resume_at`` is that plus the
    guard margin of COM-088 — the instant the slots may claim again.
    """

    role: str
    provider: str
    model: str
    reason: str
    reset_at: datetime
    resume_at: datetime

    def active(self, now: datetime | None = None) -> bool:
        """Whether the pause still stands at ``now``."""
        return _now(now) < self.resume_at

    def remaining_seconds(self, now: datetime | None = None) -> float:
        """Seconds left until the role resumes — never negative, and it
        decreases between calls, which is the countdown COM-265 shows."""
        return max(0.0, (self.resume_at - _now(now)).total_seconds())

    def as_status(self, now: datetime | None = None) -> dict[str, Any]:
        """The pause as ``delivery_status`` reports it: the provider, the
        model, the reason, ``reset_at`` in UTC and the countdown."""
        return {
            "paused": True,
            "provider": self.provider,
            "model": self.model,
            "reason": self.reason,
            "reset_at": _iso(self.reset_at),
            "resume_at": _iso(self.resume_at),
            "remaining_seconds": round(self.remaining_seconds(now), 3),
        }


def load_role_pauses(project_path: str | Path) -> dict[str, RolePauseState]:
    """Every recorded pause, by role — including ones whose ``resume_at``
    has passed (they are simply not *active*; see :func:`active_role_pause`).

    Never raises: no file, unreadable file or a record missing its times
    is no pause at all.
    """
    path = Path(project_path) / PAUSE_STATE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    pauses: dict[str, RolePauseState] = {}
    for role, entry in raw.items():
        state = _state_from(str(role), entry)
        if state is not None:
            pauses[str(role)] = state
    return pauses


def active_role_pause(
    project_path: str | Path, role: str, now: datetime | None = None
) -> RolePauseState | None:
    """``role``'s pause while it still stands, else ``None``."""
    pause = load_role_pauses(project_path).get(role)
    if pause is None or not pause.active(now):
        return None
    return pause


def held_pushes(
    project_path: str | Path, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Every push a standing role pause holds: ``role``, ``task_id``,
    ``element_ids`` and the pause's ``resume_at`` (ISO, UTC).

    Read off the ``deferred`` list of each active pause, so the delivery
    board can show the held tasks in their role's lane (COM-1469). Never
    raises: unreadable state holds nothing.

    @implements COM-1469
    """
    pauses = load_role_pauses(project_path)
    try:
        raw = json.loads((Path(project_path) / PAUSE_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    held: list[dict[str, Any]] = []
    for role, pause in pauses.items():
        entry = raw.get(role) if isinstance(raw, dict) else None
        if not pause.active(now) or not isinstance(entry, dict):
            continue
        for push in entry.get("deferred") or []:
            if not isinstance(push, dict):
                continue
            raw_payload = push.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            held.append(
                {
                    "role": role,
                    "task_id": str(push.get("task_id") or payload.get("task_id") or ""),
                    "element_ids": [str(e) for e in payload.get("element_ids") or []],
                    "resume_at": _iso(pause.resume_at),
                }
            )
    return held


def claims_allowed(
    project_path: str | Path, role: str, now: datetime | None = None
) -> bool:
    """Whether ``role``'s slots may claim right now.

    ``False`` for exactly as long as the role's pause stands — the gate the
    claim side consults before reading the role's stream (COM-263 clauses
    1–2) — and ``True`` again by the clock once ``resume_at`` has passed,
    with no operator command and no restart in between (clause 3).

    ``False`` as well, for every role, while an environment incident stands:
    a breakage of the environment stops the handing out of new tasks until it
    is confirmed repaired (COM-336). That pause does not lift by the clock —
    only :func:`resolve_environment_incident` lifts it.

    @implements COM-263
    @implements COM-336
    """
    try:
        if active_role_pause(project_path, role, now) is not None:
            return False
        return paused_environment_incident(project_path) is None
    except Exception:  # pragma: no cover - the loaders already guard
        return True


def pause_status(
    project_path: str | Path, role: str, now: datetime | None = None
) -> dict[str, Any] | None:
    """``role``'s pause for ``delivery_status``, or ``None`` when it is not
    paused — ``None`` being distinguishable from a countdown of zero.

    @implements COM-265
    """
    pause = active_role_pause(project_path, role, now)
    return None if pause is None else pause.as_status(now)


def pause_status_by_role(
    project_path: str | Path,
    roles: list[str] | tuple[str, ...],
    now: datetime | None = None,
) -> dict[str, dict[str, Any] | None]:
    """:func:`pause_status` for several roles off a single state read —
    what a per-role status table needs.

    @implements COM-265
    """
    try:
        pauses = load_role_pauses(project_path)
    except Exception:  # pragma: no cover - load_role_pauses already guards
        pauses = {}
    moment = _now(now)
    out: dict[str, dict[str, Any] | None] = {}
    for role in roles:
        pause = pauses.get(role)
        out[role] = (
            pause.as_status(moment)
            if pause is not None and pause.active(moment)
            else None
        )
    return out


def _state_from(role: str, entry: Any) -> RolePauseState | None:
    """One stored record as a :class:`RolePauseState`, or ``None`` when it
    is not one (wrong shape, unparsable timestamps)."""
    if not isinstance(entry, dict):
        return None
    reset_at = _parse(entry.get("reset_at"))
    resume_at = _parse(entry.get("resume_at"))
    if reset_at is None or resume_at is None:
        return None
    return RolePauseState(
        role=str(entry.get("role") or role),
        provider=str(entry.get("provider") or ""),
        model=str(entry.get("model") or ""),
        reason=str(entry.get("reason") or ""),
        reset_at=reset_at,
        resume_at=resume_at,
    )


def _parse(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return to_utc(value)
    try:
        return to_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return None


# ──────────────────────────────────────────────────────────────────────────
# The environment incident: one signature on N tasks inside M minutes
# (COM-336)
# ──────────────────────────────────────────────────────────────────────────


class EnvironmentIncidentConfig(BaseModel):
    """``N`` and ``M`` of COM-336 — configuration, not constants.

    Read from ``delivery.environment_incident`` of the project's
    ``local.yaml`` by :func:`load_environment_incident_config`.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    #: ``N``: how many distinct tasks sharing one signature are an incident of
    #: the environment rather than that many failures of their own.
    min_tasks: int = Field(default=3, ge=2)
    #: ``M``: the window those tasks have to fall inside, in minutes.
    window_minutes: int = Field(default=10, ge=1)
    #: Where the signature memory of COM-333 — the records the qualification
    #: counts the sightings of — is kept, relative to the project root. One
    #: section configures the memory and the incident together, because the
    #: incident is nothing but ``N`` signatures out of that memory.
    signature_memory_file: str = Field(
        default=str(ERROR_SIGNATURE_STATE_FILE), min_length=1
    )

    @property
    def window(self) -> timedelta:
        """``M`` as a span, which is how the qualification uses it."""
        return timedelta(minutes=self.window_minutes)


def load_environment_incident_config(
    project_path: str | Path | None = None,
) -> EnvironmentIncidentConfig:
    """``delivery.environment_incident`` of ``local.yaml``, or the defaults.

    An absent, unreadable or invalid section leaves the defaults — a broken
    config must never be the reason an environment breakage goes unqualified.

    @implements COM-336
    """
    path = Path(project_path or Path.cwd()) / "local.yaml"
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        mtime = None
    cached = _INCIDENT_CONFIG_CACHE.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    config = _read_environment_incident_config(path)
    _INCIDENT_CONFIG_CACHE[path] = (mtime, config)
    return config


#: ``local.yaml`` path -> (mtime_ns, parsed config): the file is re-parsed
#: only when it changes (``claims_allowed`` runs on every claim).
_INCIDENT_CONFIG_CACHE: dict[Path, tuple[int | None, EnvironmentIncidentConfig]] = {}


def _read_environment_incident_config(path: Path) -> EnvironmentIncidentConfig:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        delivery = data.get(CONFIG_SECTION) if isinstance(data, dict) else None
        section = (
            delivery.get(ENVIRONMENT_INCIDENT_CONFIG_KEY)
            if isinstance(delivery, dict)
            else None
        )
        if not isinstance(section, dict):
            return EnvironmentIncidentConfig()
        return EnvironmentIncidentConfig(**section)
    except Exception:
        return EnvironmentIncidentConfig()


class SignatureSighting(BaseModel):
    """One task seen failing with one signature, at one moment.

    The sightings are what the window is measured over: only those inside
    ``M`` minutes of the newest one count towards ``N``.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True)

    task_id: str
    seen_at: datetime

    @field_validator("seen_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        """Every moment stored here is UTC, so two of them compare."""
        return to_utc(value)


class EnvironmentIncident(BaseModel):
    """One breakage of the environment, as COM-336 has it recorded.

    One record per signature: the affected tasks in the order they joined,
    the signature itself and the first and the last time it was seen. While
    ``resolved_at`` is ``None`` the incident stands — the handing out of new
    tasks is paused and the attempts of its tasks are not spent.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True)

    signature: str
    #: The tasks this one breakage failed, the first one included.
    task_ids: tuple[str, ...] = ()
    first_seen: datetime
    last_seen: datetime
    #: When the one escalation to the owner was granted; ``None`` while none
    #: was — what makes "exactly one escalation per incident" a fact.
    escalated_at: datetime | None = None
    #: When the repair was confirmed, and by whom. Set once; it is the only
    #: thing that resumes the handing out of tasks.
    resolved_at: datetime | None = None
    resolved_by: str = ""

    @field_validator("first_seen", "last_seen", "escalated_at", "resolved_at")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        """Every moment stored here is UTC, so two of them compare."""
        return None if value is None else to_utc(value)

    @property
    def incident_id(self) -> str:
        """``env-incident::<signature>`` — one id for one signature."""
        return f"{ENVIRONMENT_INCIDENT_PREFIX}::{self.signature}"

    @property
    def open(self) -> bool:
        """Whether the breakage is still standing."""
        return self.resolved_at is None

    @property
    def escalated(self) -> bool:
        """Whether this incident's one escalation has already gone out."""
        return self.escalated_at is not None

    @property
    def escalation_text(self) -> str:
        """How the one escalation names the incident to the owner.

        @implements COM-336
        """
        tasks = ", ".join(self.task_ids) or "—"
        return (
            f"Environment incident {self.incident_id}: the same signature "
            f"{self.signature} was seen in {len(self.task_ids)} tasks "
            f"({tasks}); first seen {_iso(self.first_seen)}, last seen "
            f"{_iso(self.last_seen)}. Issuing new tasks is paused, "
            "the affected tasks' attempts are not charged; once the cause "
            "is confirmed fixed, the tasks will be retried automatically."
        )

    def with_task(self, task_id: str, seen_at: datetime) -> EnvironmentIncident:
        """This incident with one more appearance merged into it.

        Never a second incident for the same signature: the task joins the
        list (once) and ``last_seen`` moves, which is COM-336's "exactly one
        incident".
        """
        task_ids = self.task_ids
        if task_id and task_id not in task_ids:
            task_ids = (*task_ids, task_id)
        moment = to_utc(seen_at)
        return self.model_copy(
            update={
                "task_ids": task_ids,
                "last_seen": max(self.last_seen, moment),
            }
        )


class EnvironmentIncidentUpdate(BaseModel):
    """What one recorded failure came to.

    ``created`` is ``True`` only on the failure that qualified the breakage,
    so "one incident per signature" is observable rather than promised;
    ``incident`` is ``None`` while the signature has not reached ``N`` tasks
    inside ``M`` minutes and the failure is still a failure of its own task.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True)

    incident: EnvironmentIncident | None = None
    created: bool = False
    #: Distinct tasks seen with this signature inside the window.
    tasks_in_window: int = 0

    @property
    def qualified(self) -> bool:
        """Whether this failure is part of a standing environment incident."""
        return self.incident is not None and self.incident.open


class EnvironmentEscalationClaim(BaseModel):
    """Whether the caller is the one that escalates this incident.

    ``granted`` is ``True`` for exactly one caller per incident and ``False``
    for every later one, however many tasks the breakage went on to fail.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True)

    incident: EnvironmentIncident
    granted: bool

    @property
    def escalation_text(self) -> str:
        """The text the granted claim tells the owner, empty when refused."""
        return self.incident.escalation_text if self.granted else ""


class EnvironmentIncidentResolution(BaseModel):
    """What a confirmed repair came to.

    ``resumed`` is ``True`` for exactly the call that closed the incident,
    and ``requeue_task_ids`` are the held tasks to hand back to the queue —
    the automatic retry of COM-336, with no attempt spent on the failure that
    was the environment's.

    @implements COM-336
    """

    model_config = ConfigDict(frozen=True)

    incident: EnvironmentIncident | None = None
    resumed: bool = False
    requeue_task_ids: tuple[str, ...] = ()


class EnvironmentIncidentStore:
    """The environment incidents of one project, in one JSON file.

    The file keeps both halves of the qualification: the sightings of every
    signature (pruned to the window on every write) and the incidents they
    qualified, keyed by signature — which is what makes "one incident and one
    escalation per signature" hold across engine cycles and restarts rather
    than only inside one process.

    Reading never raises, in the shape of :func:`load_role_pauses`: an
    unreadable state file is no incident, because a pipeline that cannot read
    it must keep working.

    @implements COM-336
    """

    def __init__(
        self,
        project_path: str | Path | None = None,
        config: EnvironmentIncidentConfig | None = None,
    ) -> None:
        root = Path(project_path or Path.cwd())
        self.path = root / ENVIRONMENT_INCIDENT_STATE_FILE
        self.config = config or load_environment_incident_config(root)

    # ── reading ──

    def incidents(self) -> tuple[EnvironmentIncident, ...]:
        """Every incident, resolved ones included, in signature order."""
        _, incidents = self._read()
        return tuple(incidents[key] for key in sorted(incidents))

    def open_incidents(self) -> tuple[EnvironmentIncident, ...]:
        """Every incident still standing, in signature order."""
        return tuple(one for one in self.incidents() if one.open)

    def incident_of(self, signature: str) -> EnvironmentIncident | None:
        """The incident of ``signature``, resolved or not, else ``None``."""
        _, incidents = self._read()
        return incidents.get(signature)

    def incident_for_task(self, task_id: str) -> EnvironmentIncident | None:
        """The standing incident holding ``task_id``, or ``None``."""
        for incident in self.open_incidents():
            if task_id in incident.task_ids:
                return incident
        return None

    # ── writing ──

    def record_sighting(
        self, signature: str, task_id: str, *, now: datetime | None = None
    ) -> EnvironmentIncidentUpdate:
        """Record one task failing with ``signature`` and qualify the breakage.

        The sighting is added, the sightings older than ``M`` minutes are
        dropped, and the distinct tasks left are counted: ``N`` or more of
        them open the signature's one incident — or join the one it already
        has. Below ``N`` nothing is opened and the failure stays the task's
        own.

        @implements COM-336
        """
        moment = _now(now)
        sightings, incidents = self._read()
        if not signature:
            return EnvironmentIncidentUpdate()

        seen = [
            one
            for one in sightings.get(signature, ())
            if one.task_id != task_id and moment - one.seen_at <= self.config.window
        ]
        seen.append(SignatureSighting(task_id=task_id, seen_at=moment))
        sightings[signature] = seen

        existing = incidents.get(signature)
        update: EnvironmentIncidentUpdate
        if existing is not None and existing.open:
            incident = existing.with_task(task_id, moment)
            incidents[signature] = incident
            update = EnvironmentIncidentUpdate(
                incident=incident, created=False, tasks_in_window=len(seen)
            )
        elif len(seen) >= self.config.min_tasks:
            incident = EnvironmentIncident(
                signature=signature,
                task_ids=tuple(one.task_id for one in seen),
                first_seen=min(one.seen_at for one in seen),
                last_seen=moment,
            )
            incidents[signature] = incident
            update = EnvironmentIncidentUpdate(
                incident=incident, created=True, tasks_in_window=len(seen)
            )
        else:
            update = EnvironmentIncidentUpdate(tasks_in_window=len(seen))

        self._write(sightings, incidents)
        return update

    def open_incident(
        self, signature: str, *, now: datetime | None = None
    ) -> EnvironmentIncidentUpdate:
        """Open ``signature``'s one incident outright, with no task behind it.

        For a breakage recognised as such the moment it is seen — every pool
        record rejected at start (COM-297) — rather than counted out of
        ``N`` failed tasks. A standing incident of ``signature`` is answered
        as it is, so opening it twice is still one incident.

        @implements COM-336
        @implements COM-297
        """
        moment = _now(now)
        sightings, incidents = self._read()
        existing = incidents.get(signature)
        if existing is not None and existing.open:
            return EnvironmentIncidentUpdate(incident=existing, created=False)
        incident = EnvironmentIncident(
            signature=signature, first_seen=moment, last_seen=moment
        )
        incidents[signature] = incident
        self._write(sightings, incidents)
        return EnvironmentIncidentUpdate(incident=incident, created=True)

    def claim_escalation(
        self, signature: str, *, now: datetime | None = None
    ) -> EnvironmentEscalationClaim | None:
        """Ask whether this caller is the one that escalates to the owner.

        The claim is written down before it is answered, so the second and
        the tenth caller are refused — one incident, one escalation. ``None``
        when there is no standing incident for ``signature`` to escalate.

        @implements COM-336
        """
        sightings, incidents = self._read()
        incident = incidents.get(signature)
        if incident is None or not incident.open:
            return None
        if incident.escalated:
            return EnvironmentEscalationClaim(incident=incident, granted=False)
        escalated = incident.model_copy(update={"escalated_at": _now(now)})
        incidents[signature] = escalated
        self._write(sightings, incidents)
        return EnvironmentEscalationClaim(incident=escalated, granted=True)

    def resolve(
        self,
        signature: str,
        *,
        confirmed_by: str = "",
        now: datetime | None = None,
    ) -> EnvironmentIncidentResolution:
        """Close the incident of ``signature`` on a confirmed repair.

        Answers with the held tasks so the caller re-queues them: the
        automatic retry of COM-336. The tasks come back exactly once — a
        second confirmation of the same repair resumes nothing and re-queues
        nothing, so a repair confirmed twice does not run the tasks twice.

        @implements COM-336
        """
        sightings, incidents = self._read()
        incident = incidents.get(signature)
        if incident is None or not incident.open:
            return EnvironmentIncidentResolution(incident=incident)
        resolved = incident.model_copy(
            update={"resolved_at": _now(now), "resolved_by": confirmed_by}
        )
        incidents[signature] = resolved
        # The window starts empty again: the next incident of this signature
        # needs N fresh tasks, not the ones this repair already covered.
        sightings.pop(signature, None)
        self._write(sightings, incidents)
        return EnvironmentIncidentResolution(
            incident=resolved, resumed=True, requeue_task_ids=resolved.task_ids
        )

    # ── persistence ──

    def _read(
        self,
    ) -> tuple[dict[str, list[SignatureSighting]], dict[str, EnvironmentIncident]]:
        """The state file, or empty state for anything unreadable."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}, {}
        if not isinstance(raw, dict):
            return {}, {}
        sightings: dict[str, list[SignatureSighting]] = {}
        for signature, entries in (raw.get("sightings") or {}).items():
            seen: list[SignatureSighting] = []
            for entry in entries if isinstance(entries, list) else ():
                try:
                    seen.append(SignatureSighting.model_validate(entry))
                except ValueError:
                    continue
            if seen:
                sightings[str(signature)] = seen
        incidents: dict[str, EnvironmentIncident] = {}
        for signature, entry in (raw.get("incidents") or {}).items():
            try:
                incidents[str(signature)] = EnvironmentIncident.model_validate(
                    {"signature": str(signature), **entry}
                )
            except (ValueError, TypeError):
                continue
        return sightings, incidents

    def _write(
        self,
        sightings: dict[str, list[SignatureSighting]],
        incidents: dict[str, EnvironmentIncident],
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "sightings": {
                        key: [one.model_dump(mode="json") for one in sightings[key]]
                        for key in sorted(sightings)
                    },
                    "incidents": {
                        key: incidents[key].model_dump(mode="json")
                        for key in sorted(incidents)
                    },
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )


def record_signature_failure(
    signature: str,
    task_id: str,
    *,
    project_path: str | Path | None = None,
    config: EnvironmentIncidentConfig | None = None,
    now: datetime | None = None,
) -> EnvironmentIncidentUpdate:
    """One task's failure with ``signature``, qualified against ``N``/``M``.

    @implements COM-336
    """
    return EnvironmentIncidentStore(project_path, config).record_sighting(
        signature, task_id, now=now
    )


def paused_environment_incident(
    project_path: str | Path | None = None,
) -> EnvironmentIncident | None:
    """The incident that has the handing out of new tasks paused, if any.

    The gate :func:`claims_allowed` consults for every role: while this
    answers with an incident no slot is given a new task (COM-336).

    @implements COM-336
    """
    incidents = EnvironmentIncidentStore(project_path).open_incidents()
    return incidents[0] if incidents else None


def open_environment_incidents(
    project_path: str | Path | None = None,
) -> tuple[EnvironmentIncident, ...]:
    """Every standing environment incident, in signature order.

    @implements COM-336
    """
    return EnvironmentIncidentStore(project_path).open_incidents()


def environment_incident_for_task(
    task_id: str, project_path: str | Path | None = None
) -> EnvironmentIncident | None:
    """The standing incident ``task_id`` is held by, or ``None``.

    @implements COM-336
    """
    return EnvironmentIncidentStore(project_path).incident_for_task(task_id)


def attempt_chargeable(task_id: str, project_path: str | Path | None = None) -> bool:
    """Whether this failure of ``task_id`` may spend one of its attempts.

    ``False`` while the task is held by a standing environment incident: the
    environment failed, not the task, so its retry budget is left alone
    (COM-336) — the same rule a drained restart follows (COM-256).

    @implements COM-336
    """
    return environment_incident_for_task(task_id, project_path) is None


def claim_environment_escalation(
    signature: str,
    *,
    project_path: str | Path | None = None,
    now: datetime | None = None,
) -> EnvironmentEscalationClaim | None:
    """The one escalation of ``signature``'s incident, granted once.

    @implements COM-336
    """
    return EnvironmentIncidentStore(project_path).claim_escalation(signature, now=now)


def resolve_environment_incident(
    signature: str,
    *,
    project_path: str | Path | None = None,
    confirmed_by: str = "",
    now: datetime | None = None,
) -> EnvironmentIncidentResolution:
    """Confirm the repair: resume the handing out and retry the held tasks.

    @implements COM-336
    """
    return EnvironmentIncidentStore(project_path).resolve(
        signature, confirmed_by=confirmed_by, now=now
    )
