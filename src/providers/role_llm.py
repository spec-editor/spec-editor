"""Which model and which effort a role's LLM calls run at.

One model hardcoded for every role is what made a judge think as long as a
manager and an analyst think as little as a coder. The route of a call is
therefore *configuration*, keyed by the agent's role:

    roles:
      analysis-coordinator:
        llm: {model: <an id of llm.models>, effort: <a level that record declares>}

That section lives in ``agents.yaml`` and is overridden, entry by entry, by
the same section in ``local.yaml`` — the machine-local file wins, so one
project checkout can be run against cheaper models without editing the
shared configuration.

**Underneath both sits the registry, not a table in this file.** ``model``
is an id of ``config/llm.models.yaml`` and ``effort`` one of the levels
*that record* declares (ENT-008); a role no layer configures runs on the
cheapest record **of the default provider** the registry allows it, is
reported as a **fallback** — in :attr:`ResolvedRoleLLM.fallback`, in
:meth:`ResolvedRoleLLM.log_fields`, in a ``WARNING`` line naming the role and
in a ``llm/role-fallback`` journal record
(:func:`default_provider_fallback_record`) — and a role the registry allows
nothing is not routed at all (:class:`~model_router.ModelNotRoutableError`)
rather than routed to something this module happened to know. This module
therefore names no model, no provider and no effort level: it used to carry
a shipped table of both, which made it a second place to change a price or a
level, and the registry is the only one.

**The default provider is one setting for every role.** ``llm:
default_provider:`` of ``local.yaml`` (or ``default_provider:`` of the
registry, which the machine-local file overrides) names the provider — and
optionally the model and the effort — a role without its own profile runs
inside. Price then only orders the records *of that provider*: SRC-BUG-114 was
this module ranking every provider's records together, so a project paying a
flat subscription had its project manager resolved onto a metered record of
another provider that happened to be the cheapest thing in the file. A paid provider is
now reached only by being named — by ``roles.<role>.llm`` or by this setting.
The setting is required: a project whose registry exists while neither file
names a default provider **does not start**
(:func:`check_default_provider_configured`), because the alternative is
exactly the silent price-based choice the bug is about. There is no
cheapest-across-providers path left to fall back to (REQ-010: the old
behaviour is removed, not kept beside the new one).

The analyst author and the analyst validator are the one pair whose profiles
may not coincide: a second opinion produced by the same model at the same
effort is not a second opinion. The two carrying an identical profile is a
configuration error (:class:`RoleLLMConfigError`) raised while the
configuration is being loaded — at startup, not at the first call.

A role's model has exactly one place to be set: ``roles.<role>.llm``. The
same role also named in an agent's own ``llm:`` block or in ``coding:
model:`` is a second place stating the same thing, and the two are rejected
together at load time (:func:`_check_single_source`) rather than left to
disagree about which one the call actually used. And ``config/llm.models.yaml``
existing while *every* role resolves to the fallback is not "no one
configured a profile yet", it is the routing table sitting unread while
something else decides the model — :func:`check_no_role_universally_falls_back`
raises that at startup too, naming the roles.






"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
from collections.abc import Iterable, Sequence
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from src.agents.role_alias import (
    ROLE_ALIASES,
    canonical_role,
    canonical_role_keys,
    fold_role,
)
from src.config.unknown_fields import report_unknown_fields, split_unknown_fields
from src.journal.context import get_run_context
from src.providers import model_registry, model_registry_service
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-059", "COM-195", "COM-276", "COM-480", "ENT-008")


logger = logging.getLogger(__name__)

# The read side of the registry is available in every core installation.
_registry = model_registry
_registry_service = model_registry_service


def _registry_absent() -> tuple[type[BaseException], ...]:
    """The registry's own not-found error."""
    return (model_registry.ModelRegistryNotFoundError,)


#: The ``llm:`` key of the one default provider (the registry's own
#: ``DEFAULT_PROVIDER_KEY`` has the same value).
DEFAULT_PROVIDER_KEY = "default_provider"


#: An effort level is whatever the record it belongs to declares, so the
#: type is a plain string: a fixed vocabulary here would be a second place
#: that decides which levels exist (ENT-008).
Effort = str

__all__ = [
    "AGENTS_FILE",
    "ANALYST_AUTHOR_ROLE",
    "ANALYST_VALIDATOR_ROLE",
    "CONFIG_SECTION",
    "DEFAULT_PROVIDER_SETTING",
    "LOCAL_FILE",
    "ROLE_FALLBACK_EVENT",
    "Effort",
    "ProfileSource",
    "ResolvedRoleLLM",
    "RoleLLM",
    "RoleLLMConfig",
    "RoleLLMConfigError",
    "check_default_provider_configured",
    "check_no_role_universally_falls_back",
    "default_provider_fallback_record",
    "load_role_llm_config",
    "parse_default_provider_setting",
    "parse_role_llm_section",
]

#: Section both files hold the per-role routes in (``roles: <role>: llm:``).
CONFIG_SECTION = "roles"

#: The two files the section is read from, in increasing precedence.
AGENTS_FILE = "agents.yaml"
LOCAL_FILE = "local.yaml"

#: Where the one default-provider setting is written in ``local.yaml``:
#: ``llm: default_provider: {provider, model?, effort?}``. Spelled as the path
#: a human sees, because every message about it has to say where to go.
DEFAULT_PROVIDER_SETTING = f"llm.{DEFAULT_PROVIDER_KEY}"

#: The kind of the journal record one fallback resolution writes (also in
#: :data:`src.journal.models.KNOWN_KINDS`).
ROLE_FALLBACK_EVENT = "llm/role-fallback"

#: Error-level event of a fallback to a record costlier than the cheapest allowed.
COSTLY_FALLBACK_KIND = "llm/role-fallback-costly"
COSTLY_FALLBACK_SIGNATURE = "role-fallback-costly-record"

#: Value of the record's ``source`` field: this fallback came from the
#: project-wide default-provider setting and from nothing else.
DEFAULT_PROVIDER_SOURCE = "default_provider"

#: Roles of the two analysis passes (COM-043): the author writes the
#: AnalysisDoc, the validator cross-checks it and must not be the author's
#: profile twice over.
ANALYST_AUTHOR_ROLE = "analyst-author"
ANALYST_VALIDATOR_ROLE = "analyst-validator"


class RoleLLM(BaseModel):
    """One role's route: the model it calls and the effort it calls at.

    ``model`` is an id of the ``llm.models`` registry and ``effort`` one of
    the levels that record declares. ``effort`` left out means "the cheapest
    level that record declares" — the registry decides what that is, so a
    profile never has to repeat a level name to get the default one.

    ``model`` left out (the default, ``""``) is not a route at all — it is
    how a composed :class:`~src.delegation.role_spec.RoleSpec` states "no
    model of my own yet", the first rung
    :func:`~src.providers.composed_role_llm.resolve_composed_role_llm` skips
    when it finds nothing there. A per-role routing table entry
    (``roles.<role>.llm``) or a configured fallback/allowed profile is
    expected to always name one; nothing in this class enforces that, since
    the empty string has to remain constructible for the composed-role case.

    ``params`` carries the role's own generation parameters (e.g.
    ``temperature``) alongside the model and effort choice, unvalidated
    against the registry — the registry has no opinion on them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = ""
    effort: Effort = ""
    params: dict[str, Any] = Field(default_factory=dict)


class ProfileSource(StrEnum):
    """Which layer the resolved profile came from."""

    DEFAULT = "default"
    AGENTS = "agents.yaml"
    LOCAL = "local.yaml"
    FALLBACK = "fallback"


class RoleLLMConfigError(ValueError):
    """A ``roles: <role>: llm:`` section that cannot be accepted.

    A ``ValueError`` like every other registry validation error, so the
    startup path that already reports a broken ``agents.yaml`` reports this
    one the same way.
    """


class ResolvedRoleLLM(BaseModel):
    """The route one role's call is launched on, and where it came from.

    ``model`` is the registry id the profile names (what a routing policy
    and the journal call it); ``provider``/``provider_model`` is how the
    provider is actually asked for it, and ``max_cost_usd`` is the ceiling
    of one such call — all three read off the registry record, never stated
    here.
    """

    model_config = ConfigDict(frozen=True)

    role: str
    model: str
    effort: Effort
    source: ProfileSource
    fallback: bool = False
    provider: str = ""
    provider_model: str = ""
    max_cost_usd: float | None = None

    @property
    def profile(self) -> RoleLLM:
        """This resolution as a plain profile."""
        return RoleLLM(model=self.model, effort=self.effort)

    def log_fields(self) -> dict[str, Any]:
        """The routing block of a call log record (COM-062's ``role``,
        ``model`` and ``effort``, plus where the profile was resolved from)."""
        return {
            "role": self.role,
            "model": self.model,
            "effort": str(self.effort),
            "provider": self.provider,
            "profile_source": str(self.source),
            "fallback": self.fallback,
        }


class RoleLLMConfig(BaseModel):
    """The merged per-role routing table and each entry's origin.

    The table says which *record of the registry* a role uses; what that
    record costs, which levels it may be called at and whether the role is
    allowed it at all are read from the registry at resolution time, so an
    edit of ``config/llm.models.yaml`` reaches a running process without
    this table being rebuilt.
    """

    model_config = ConfigDict(frozen=True)

    profiles: dict[str, RoleLLM] = Field(default_factory=dict)
    sources: dict[str, ProfileSource] = Field(default_factory=dict)
    #: The project whose registry the profiles are resolved against; ``None``
    #: is the project this package is installed in.
    project_path: str | None = None
    #: The one provider every role without a profile runs inside; ``None``
    #: means neither file states it, which no role may be resolved against.
    default_provider: Any | None = None
    #: Which file :attr:`default_provider` was read from, for the message that
    #: has to tell a human where to look.
    default_provider_origin: str = ""
    #: Keys the loader did not know and skipped, as dotted paths per file
    #: name (``{"local.yaml": ("roles.qa.llm.temprature",)}``); each one is
    #: also logged once (:mod:`src.config.unknown_fields`).
    unknown_fields: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    #: Roles whose own ``llm:`` entry is unusable, with the reason; resolving
    #: one of them raises, every other role is unaffected.
    invalid_roles: dict[str, str] = Field(default_factory=dict)
    #: Role keys declared by config, methodology or plugins. A role outside
    #: this set falling back has an unknown key (REQ-167).
    known_roles: frozenset[str] = frozenset()

    #: One run's worth of already-resolved routes, keyed by role name — so
    #: ten calls of the same role resolve (and, for a role that falls back,
    #: journal :data:`ROLE_FALLBACK_EVENT`) once, not ten times (COM-480).
    #: A private attribute, not a field: it is per-instance mutable cache,
    #: never part of this table's own configuration, and dropped along with
    #: the instance a config-file edit causes :func:`load_role_llm_config`
    #: to build fresh (COM-195's live override keeps working — the cache
    #: never outlives the config it was resolved from).
    _cache: dict[str, ResolvedRoleLLM] = PrivateAttr(default_factory=dict)
    #: Fallback roles whose ``llm/role-fallback`` record this table already
    #: wrote: at most one per role, process and config version (the table is
    #: memoized per version by :func:`load_role_llm_config`).
    _journaled: set[str] = PrivateAttr(default_factory=set)
    _costly: dict[str, tuple[Any, Any]] = PrivateAttr(default_factory=dict)

    def models(self) -> Any:
        """The registry door this table resolves its models through."""
        return _registry_service.registry_service(self.project_path)

    def resolve(self, role: str, *, journal: bool = True) -> ResolvedRoleLLM:
        """The route ``role`` runs on.

        A role with no entry in any layer runs on the cheapest record **of
        the default provider** that the registry allows it, is marked
        ``fallback``, is logged as such and is written to the journal
        (:func:`default_provider_fallback_record`) — the requirement's
        "the system-wide default ... is recorded in the log as fallback". Which
        provider that is comes from the configuration; which record inside it
        is the cheapest comes from the registry. Nothing here ranks two
        providers against each other (SRC-BUG-114).

        Cached per role for the life of this instance (COM-480): a second
        call of the same role returns the first call's answer without
        touching the registry or, for a role that falls back, journalling
        :data:`ROLE_FALLBACK_EVENT` again. A config-file edit is picked up
        by resolving against a freshly built :class:`RoleLLMConfig`
        (:func:`load_role_llm_config`), not by this instance's cache
        changing its mind.

        Raises:
            RoleLLMConfigError: the role has no profile and no default
                provider is configured. Nothing is chosen by price instead —
                a startup with no default provider is a configuration to fix
                (:func:`check_default_provider_configured`), not a routing
                decision to improvise.
            ModelNotRoutableError: the profile names a model the registry
                does not declare (or does not allow this role), or the role
                has no profile and the default provider offers it nothing. An
                unroutable role is not quietly routed somewhere else.
        """
        name = canonical_role(
            str(role or ""), source="llm.resolve", project_path=self.project_path
        )
        if name in self.invalid_roles:
            raise RoleLLMConfigError(self.invalid_roles[name])
        cached = self._cache.get(name)
        if cached is not None:
            if journal and cached.fallback:
                self._journal_fallback(cached)
            return cached

        models = self.models()
        profile = self.profiles.get(name)

        if profile is None:
            resolved = self._resolve_by_default_provider(name, models)
            if name == REENGINEER_ROLE:
                resolved = _reengineer_route(resolved, models)
            self._cache[name] = resolved
            if journal:
                self._journal_fallback(resolved)
            return resolved

        record = models.entry(profile.model)
        if not record.allows(name):
            raise _registry_service.ModelNotRoutableError(
                f"role {name!r} is routed to model {record.id!r}, which "
                f"llm.models allows only for: {', '.join(record.allowed_roles)}"
            )
        effort = profile.effort.strip() or record.cheapest_effort
        record.effort_multiplier(effort)  # raises when the record has no such level
        resolved = _resolved(
            name,
            _registry_service.ModelProfile(
                model_id=record.id,
                provider=record.provider,
                model=record.model,
                effort=effort,
                cost_usd=record.reference_cost_usd(effort),
                max_cost_usd=record.max_cost_usd,
            ),
            self.sources.get(name, ProfileSource.DEFAULT),
        )
        if name == REENGINEER_ROLE:
            resolved = _reengineer_route(resolved, models)
        self._cache[name] = resolved
        return resolved

    @implements("COM-277", "ENT-008")
    def _resolve_by_default_provider(self, name: str, models: Any) -> ResolvedRoleLLM:
        """The fallback route of a role with no profile of its own.

        The candidates are the rungs of the default provider only — narrowed
        further by the model and the effort that setting names, when it names
        them — and the cheapest of *those* wins. The setting is read first, so
        a project without one raises before any price is looked at.



        """
        setting = self.default_provider
        if setting is None:
            raise RoleLLMConfigError(_missing_default_provider_message(name))

        candidates = [
            rung
            for rung in models.rungs_for(name)  # cheapest first
            if rung.provider == setting.provider
            and (not setting.model or rung.model == setting.model)
            and (not setting.effort or rung.effort == setting.effort)
        ]
        if not candidates:
            raise _registry_service.ModelNotRoutableError(
                f"role {name!r} has no llm profile and the default provider "
                f"({_setting_description(setting)}, from "
                f"{self.default_provider_origin or LOCAL_FILE}) offers it no "
                "record the llm.models registry allows it; give the role a "
                f"roles.{name}.llm profile, or allow it a record of that "
                "provider in the registry"
            )
        chosen = candidates[0]
        resolved = _resolved(name, chosen, ProfileSource.FALLBACK, fallback=True)
        cheapest = next(
            (r for r in models.rungs_for(name) if r.provider == setting.provider),
            chosen,
        )
        if chosen.cost_usd > cheapest.cost_usd:
            self._costly[name] = (cheapest, chosen)
        return resolved

    @implements("COM-480")
    def _journal_fallback(self, resolved: ResolvedRoleLLM) -> None:
        """Warn and journal ``llm/role-fallback`` once per role (COM-480).

        Called only when a role is resolved for an LLM call, so a role that
        never calls the LLM leaves no record.


        """
        name = resolved.role
        if name in self._journaled:
            return
        self._journaled.add(name)
        if name not in self.known_roles:
            _note_role_key_unknown(name, self.project_path)
        logger.warning(
            "role %r has no llm profile — falling back to the default "
            "provider %s (model=%s, effort=%s)",
            name,
            resolved.provider,
            resolved.model,
            resolved.effort,
        )
        if _claim_role_fallback_for_run(self.project_path, name):
            _emit_event(
                ROLE_FALLBACK_EVENT,
                default_provider_fallback_record(
                    resolved, origin=self.default_provider_origin
                ),
                project_path=self.project_path,
            )
            self._journal_costly_fallback(resolved)

    @implements("COM-277")
    def _journal_costly_fallback(self, resolved: ResolvedRoleLLM) -> None:
        """Journal a fallback to a record above the cheapest allowed one (COM-277).

        Error level, stable signature ``COSTLY_FALLBACK_SIGNATURE``; the payload
        carries the KPI ``role_fallback_strong_calls`` (one call, norm 0).


        """
        pair = self._costly.get(resolved.role)
        if not pair:
            return
        cheapest, chosen = pair
        emit_op_event(
            COSTLY_FALLBACK_KIND,
            "error",
            COSTLY_FALLBACK_SIGNATURE,
            {
                "signature": COSTLY_FALLBACK_SIGNATURE,
                "role": resolved.role,
                "chosen": chosen.model_id,
                "cheapest": cheapest.model_id,
                "kpi": "role_fallback_strong_calls",
                "role_fallback_strong_calls": 1,
                "norm": 0,
            },
            element_id="COM-277",
            delivery=True,
            operation=COSTLY_FALLBACK_KIND,
            project_path=self.project_path,
            outcome="error",
        )


_UNKNOWN_KEY_NOTED: set[str] = set()
_UNKNOWN_KEY_LOCK = Lock()


@implements("REQ-167")
def _note_role_key_unknown(role: str, project_path: Any) -> None:
    """Journal ``config/role-key-unknown`` once per process."""
    with _UNKNOWN_KEY_LOCK:
        if _UNKNOWN_KEY_NOTED:
            return
        _UNKNOWN_KEY_NOTED.add(role)
    emit_op_event(
        "config/role-key-unknown",
        "warning",
        "config/role-key-unknown",
        {"role": role, "source": "default_provider"},
        element_id="REQ-167",
        delivery=True,
        operation="config/role-key-unknown",
        project_path=project_path,
    )


@implements("COM-277")
def _emit_event(kind: str, payload: dict | None = None, **fields):
    """Write a role-fallback event through emit_op_event."""
    return emit_op_event(
        kind,
        "info",
        kind,
        payload,
        element_id="COM-277",
        delivery=True,
        **fields,
        operation=kind,
    )


@implements("COM-716")
def _claim_role_fallback_for_run(project_path: Any, role: str) -> bool:
    """True when this run has not yet journaled ``llm/role-fallback`` for ``role``.

    A role run spans several processes, each with its own registry cache, so
    the claim is a marker file created exclusively under ``runtime/``: the
    first process to create it writes the record, the rest skip. Outside a
    run (no ambient ``run_id``) or without a project path there is nothing to
    key on and the per-process cache alone applies.


    """
    ctx = get_run_context()
    run_id = ctx["parent_run_id"] or ctx["run_id"]
    root = project_path or ctx["project_path"] or os.environ.get("SPEC_EDITOR_PROJECT")
    if not run_id or not root:
        return True
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{run_id}.{role}")
    marker = Path(root) / "runtime" / "role_fallback" / safe
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    except OSError:
        return True
    return True


@implements("COM-278", "ENT-008")
def default_provider_fallback_record(
    resolved: ResolvedRoleLLM, *, origin: str = ""
) -> dict[str, Any]:
    """The ``llm/role-fallback`` payload of one default-provider resolution.

    A plain-JSON record (this module owns no journal): the role, the provider
    and the model it was routed to, the effort, and the two fields that say
    *why* — ``fallback: true`` and ``source: "default_provider"``, so a later
    reader can tell "nobody configured this role, the project-wide setting
    did" from a route a human wrote down. ``origin`` names the file the
    setting was read from when the caller knows it.



    """
    return {
        "role": resolved.role,
        "provider": resolved.provider,
        "model": resolved.model,
        "provider_model": resolved.provider_model,
        "effort": str(resolved.effort),
        "fallback": True,
        "source": DEFAULT_PROVIDER_SOURCE,
        "setting": DEFAULT_PROVIDER_SETTING,
        "origin": origin,
    }


def _setting_description(setting: Any) -> str:
    """How a message quotes the default-provider setting back to a human."""
    parts = [f"provider={setting.provider}"]
    if setting.model:
        parts.append(f"model={setting.model}")
    if setting.effort:
        parts.append(f"effort={setting.effort}")
    return ", ".join(parts)


def _missing_default_provider_message(role: str | None = None) -> str:
    """The one refusal a project with no default provider gets."""
    about = f"role {role!r} has no llm profile and " if role else ""
    return (
        f"{about}no default provider is configured: set "
        f"`{DEFAULT_PROVIDER_SETTING}` (provider, and optionally model/effort) "
        f"in {LOCAL_FILE}, or `{DEFAULT_PROVIDER_KEY}` in "
        f"{_registry.REGISTRY_FILE.as_posix()}; a role without its own profile is not "
        "routed by price across providers"
    )


#: The role whose run models a whole repository (COM-2656).
REENGINEER_ROLE = "reengineer"


@implements("COM-2656.select_reengineer_model")
def select_reengineer_model(rungs: Sequence[Any], chosen: Any) -> Any:
    """The rung a reengineer run calls: the dearest one of the chosen provider.

    ``rungs`` are the role's registry rungs, cheapest first; ``chosen`` is the
    route configuration gave it (a rung or a :class:`ResolvedRoleLLM`). A
    whole-repository task never runs on the fast low-effort arm, so the
    strongest record at its highest effort of the same provider wins; with no
    such rung the chosen route stands.
    """
    same = [r for r in rungs if r.provider == chosen.provider]
    return same[-1] if same else chosen


def _reengineer_route(resolved: ResolvedRoleLLM, models: Any) -> ResolvedRoleLLM:
    """``resolved`` moved to :func:`select_reengineer_model`'s rung."""
    top = select_reengineer_model(models.rungs_for(resolved.role), resolved)
    if top is resolved:
        return resolved
    return _resolved(resolved.role, top, resolved.source, fallback=resolved.fallback)


def _resolved(
    role: str,
    profile: Any,
    source: ProfileSource,
    *,
    fallback: bool = False,
) -> ResolvedRoleLLM:
    """One registry rung, as this module's answer about a role."""
    return ResolvedRoleLLM(
        role=role,
        model=profile.model_id,
        effort=profile.effort,
        source=source,
        fallback=fallback,
        provider=profile.provider,
        provider_model=profile.model,
        max_cost_usd=profile.max_cost_usd,
    )


def parse_role_llm_section(
    data: Any,
    *,
    origin: str,
    unknown: list[str] | None = None,
    invalid: dict[str, str] | None = None,
    project_path: str | Path | None = None,
) -> dict[str, RoleLLM]:
    """The ``llm:`` entries of one file's ``roles:`` section.

    Roles without an ``llm:`` key contribute nothing (the section carries
    role definitions too — see ``src/agents/registry.py``). A malformed
    ``llm:`` entry is a :class:`RoleLLMConfigError`: an unreadable route is
    not something to route a call around silently. ``origin`` names the file
    in that error.

    A key an ``llm:`` entry does not know is skipped, not refused — the file
    is read live by whichever build runs — and its dotted path
    (``roles.<role>.llm.<key>``) is appended to ``unknown`` for the caller to
    report (:mod:`src.config.unknown_fields`).

    With ``invalid`` given, a malformed entry is recorded there under its role
    (message as the error would carry it) instead of raised, so it fails only
    its own role (:meth:`RoleLLMConfig.resolve`).
    """
    section = data.get(CONFIG_SECTION) if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return {}

    profiles: dict[str, RoleLLM] = {}
    for role, raw in canonical_role_keys(
        section, source=origin, project_path=project_path
    ).items():
        if not isinstance(raw, dict) or "llm" not in raw:
            continue
        entry = raw["llm"]
        if not isinstance(entry, dict):
            message = (
                f"{origin}: roles.{role}.llm must be a mapping "
                "{model, effort}, got " + type(entry).__name__
            )
            if invalid is None:
                raise RoleLLMConfigError(message)
            invalid[str(role)] = message
            continue
        entry, skipped = split_unknown_fields(
            RoleLLM, entry, f"{CONFIG_SECTION}.{role}.llm"
        )
        if unknown is not None:
            unknown.extend(skipped)
        try:
            profiles[str(role)] = RoleLLM(**entry)
        except Exception as exc:
            message = f"{origin}: roles.{role}.llm is invalid: {exc}"
            if invalid is None:
                raise RoleLLMConfigError(message) from exc
            invalid[str(role)] = message
    return profiles


def parse_default_provider_setting(
    data: Any, *, origin: str = LOCAL_FILE, unknown: list[str] | None = None
) -> Any | None:
    """The ``llm: default_provider:`` setting of one file, or ``None``.

    ``None`` means the file does not state it — which is an answer only
    because the registry file may (see
    :func:`~model_router.registry.parse_default_provider`). A present but
    malformed setting is a :class:`RoleLLMConfigError`, never a silent
    ``None``: "the provider I wrote down is unreadable" must not become
    "every role picks by price". A key the setting does not know is skipped
    and its dotted path appended to ``unknown``.
    """
    llm = data.get("llm") if isinstance(data, dict) else None
    raw = llm.get(DEFAULT_PROVIDER_KEY) if isinstance(llm, dict) else None
    if raw is None:
        return None
    parse = _registry.parse_default_provider
    try:
        return parse(
            raw,
            (),
            f"{origin}: {DEFAULT_PROVIDER_SETTING}",
            unknown=unknown,
            prefix=DEFAULT_PROVIDER_SETTING,
        )
    except ValueError as exc:
        raise RoleLLMConfigError(str(exc)) from exc


@implements("COM-279")
def check_default_provider_configured(config: RoleLLMConfig) -> None:
    """Reject a project whose registry exists with no default provider named.

    The startup abort of SRC-BUG-114: a role without a profile has to be
    resolved inside *some* provider, and picking the one whose records happen
    to be cheapest is how a metered account got the work. The message names
    the key and both files it may be set in.

    A project with no registry file is left alone, the way every other
    startup check here is: it has no records to route to at all, and the same
    error is raised at :meth:`RoleLLMConfig.resolve` if it ever acquires one.

    Raises:
        RoleLLMConfigError: neither ``local.yaml`` nor the registry names a
            default provider, or the one they name is a provider the registry
            does not declare (no record of it exists, so no role could be
            resolved inside it).


    """
    try:
        registry = config.models().snapshot()
    except _registry_absent():
        return
    setting = config.default_provider
    if setting is None:
        raise RoleLLMConfigError(_missing_default_provider_message())
    if not registry.declares_provider(setting.provider):
        raise RoleLLMConfigError(
            f"{config.default_provider_origin or LOCAL_FILE}: "
            f"{DEFAULT_PROVIDER_SETTING}.provider is {setting.provider!r}, "
            f"which {_registry.REGISTRY_FILE.as_posix()} does not declare; declared "
            f"providers: {', '.join(registry.providers)}"
        )


def _validate(profiles: dict[str, RoleLLM]) -> None:
    """Reject a validator profile identical to the author's (COM-059)."""
    author = profiles.get(ANALYST_AUTHOR_ROLE)
    validator = profiles.get(ANALYST_VALIDATOR_ROLE)
    if author is not None and validator is not None and author == validator:
        raise RoleLLMConfigError(
            f"roles.{ANALYST_VALIDATOR_ROLE}.llm must differ from "
            f"roles.{ANALYST_AUTHOR_ROLE}.llm (both are model="
            f"{author.model!r}, effort={str(author.effort)!r}): the second "
            "analysis pass is only independent when its model or its effort "
            "differs from the author's"
        )


def _check_single_source(
    profiles: dict[str, RoleLLM],
    sources: dict[str, ProfileSource],
    *,
    agents_data: dict[str, Any],
    local_data: dict[str, Any],
) -> None:
    """Reject a role whose model is set in more than one place (COM-195).

    A role's profile has exactly one point of assignment: ``roles.<role>.llm``
    (this module's own section). Two other places name a model too — an
    agent's direct ``llm:`` block (the legacy per-agent route ``agents.yaml``
    carries alongside ``roles:``) and ``coding: model:`` (the coder's
    backend default) — and a role configured through one of *those* as well
    as through ``roles.<role>.llm`` is not "using the routing table", it is
    two humans (or a human and an old habit) disagreeing about which one
    wins, silently, at whichever the code happens to read first. SRC-BUG-100
    was exactly this: ``qa.llm`` and ``coding.model`` set the running model
    while ``roles.<role>.llm`` sat unread.
    """
    role_sources: dict[str, set[str]] = {}
    for role in profiles:
        role_sources.setdefault(role, set()).add(f"roles.{role}.llm ({sources[role]})")

    for data, origin in ((agents_data, AGENTS_FILE), (local_data, LOCAL_FILE)):
        if not isinstance(data, dict):
            continue
        agents = data.get("agents")
        if isinstance(agents, dict):
            for key, raw in agents.items():
                if not isinstance(raw, dict):
                    continue
                raw_role = raw.get("role")
                if raw_role and isinstance(raw.get("llm"), dict):
                    role_sources.setdefault(fold_role(str(raw_role)), set()).add(
                        f"agents.{key}.llm ({origin})"
                    )
        coding = data.get("coding")
        if isinstance(coding, dict) and coding.get("model"):
            role_sources.setdefault("coding", set()).add(f"coding.model ({origin})")

    conflicts = {role: srcs for role, srcs in role_sources.items() if len(srcs) > 1}
    if conflicts:
        detail = "; ".join(
            f"{role}: {', '.join(sorted(srcs))}"
            for role, srcs in sorted(conflicts.items())
        )
        raise RoleLLMConfigError(
            "a role's model must be set in exactly one place — "
            f"{detail} each name a model for the same role"
        )


def _read_yaml(path: Path) -> dict[str, Any]:
    """Parse one configuration file; an absent file contributes nothing.

    A file that exists but cannot be parsed is a configuration error — the
    alternative is routing every role of that project to the fallback and
    calling it a default.
    """
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RoleLLMConfigError(f"{path.name}: cannot be parsed: {exc}") from exc
    return data if isinstance(data, dict) else {}


def provider_configured_in_local(project_path: str | Path, provider: str) -> bool:
    """Whether ``local.yaml: llm`` names ``provider`` (COM-133).

    A provider is usable only when the machine-local file configures it: a
    key left in the environment or ``.env`` is not a configuration.
    """
    llm = _read_yaml(Path(project_path) / LOCAL_FILE).get("llm") or {}
    named = {llm.get("provider"), (llm.get("default_provider") or {}).get("provider")}
    named.update((m or {}).get("provider") for m in llm.get("models") or [])
    return provider in named


#: (key of the inputs) -> the table built from them. ``AgentRegistry.load``
#: runs on every task; without this each run built a fresh table, so the
#: per-instance route cache (COM-480) never outlived one task and every
#: fallback role was resolved and journaled again per task (~30 % of the
#: execution loop's CPU, ~30 % of the journal's bytes as ``llm/role-fallback``).
_CONFIG_CACHE: dict[tuple, RoleLLMConfig] = {}


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _data_key(data: dict[str, Any] | None) -> str | None:
    if data is None:
        return None
    import json

    return json.dumps(data, sort_keys=True, default=str)


@implements("COM-480")
def load_role_llm_config(
    project_path: str | Path | None = None,
    *,
    agents_data: dict[str, Any] | None = None,
    local_data: dict[str, Any] | None = None,
    require_default_provider: bool = True,
) -> RoleLLMConfig:
    """The project's per-role routing table, rebuilt only when its inputs change.

    Memoized per process on the parsed ``agents_data``/``local_data`` (when
    given) and the on-disk stamps of ``agents.yaml``, ``local.yaml`` and the
    model registry, so the same table — and with it the per-role route cache
    of :meth:`RoleLLMConfig.resolve` — serves every task until one of those
    files changes (COM-195's live override keeps working: an edit changes the
    key and builds a fresh table). See :func:`_load_role_llm_config` for the
    loading itself.


    """
    if project_path is None:
        return _load_role_llm_config(
            None,
            agents_data=agents_data,
            local_data=local_data,
            require_default_provider=require_default_provider,
        )
    root = Path(project_path).resolve()
    registry_stamp = _file_stamp(root / _registry.REGISTRY_FILE)
    key = (
        str(root),
        require_default_provider,
        _data_key(agents_data),
        _data_key(local_data),
        _file_stamp(root / AGENTS_FILE),
        _file_stamp(root / LOCAL_FILE),
        _file_stamp(root / "methodology.yaml"),
        registry_stamp,
    )
    cached = _CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    config = _load_role_llm_config(
        project_path,
        agents_data=agents_data,
        local_data=local_data,
        require_default_provider=require_default_provider,
    )
    _CONFIG_CACHE.clear()  # one live version per process is enough
    _CONFIG_CACHE[key] = config
    return config


def _load_role_llm_config(
    project_path: str | Path | None = None,
    *,
    agents_data: dict[str, Any] | None = None,
    local_data: dict[str, Any] | None = None,
    require_default_provider: bool = True,
) -> RoleLLMConfig:
    """Load and merge the per-role routing table of a project.

    ``require_default_provider=False`` skips
    :func:`check_default_provider_configured` — for a caller that never
    routes a role through the project's default provider at all, such as
    :mod:`src.providers.composed_role_llm`'s own three rungs (COM-221),
    which name their own fallback instead. Every other caller keeps the
    startup check.

    Layers, in increasing precedence: ``agents.yaml`` -> ``local.yaml``.
    Each layer overrides whole entries, not fields: a role redeclared in
    ``local.yaml`` gets exactly the profile written there. There is no layer
    below them — a role neither file mentions is answered by the default
    provider when it is resolved (:meth:`RoleLLMConfig.resolve`), so no
    default model or effort is stated here.

    The default provider itself is read here too, from ``llm:
    default_provider:`` of ``local.yaml`` and, when that file does not state
    it, from ``default_provider:`` of the registry — one setting for every
    role. A project whose registry exists while neither file names it does not
    load (:func:`check_default_provider_configured`).

    ``agents_data``/``local_data`` are already-parsed contents of those files
    (``AgentRegistry.load`` has the first one in hand and passing it avoids a
    second read); either one given replaces the corresponding file read, and
    ``project_path`` alone reads both from disk.

    Every configured profile is checked against the registry while it is
    loaded — at startup rather than at the first call — whenever the project
    has a registry to check it against; a project without one fails at
    routing time instead, with the same message.

    Raises:
        RoleLLMConfigError: an unparsable file, a malformed ``llm:`` entry,
            an analyst validator whose profile equals the author's, a profile
            the registry does not back, or a registry present while no
            default provider is configured.
    """
    root = Path(project_path) if project_path is not None else None

    if agents_data is None and root is not None:
        agents_data = _read_yaml(root / AGENTS_FILE)
    if local_data is None and root is not None:
        local_data = _read_yaml(root / LOCAL_FILE)

    profiles: dict[str, RoleLLM] = {}
    sources: dict[str, ProfileSource] = {}
    unknown: dict[str, list[str]] = {AGENTS_FILE: [], LOCAL_FILE: []}
    invalid: dict[str, str] = {}

    for data, file_name, origin in (
        (agents_data or {}, AGENTS_FILE, ProfileSource.AGENTS),
        (local_data or {}, LOCAL_FILE, ProfileSource.LOCAL),
    ):
        layer_invalid: dict[str, str] = {}
        parsed = parse_role_llm_section(
            data,
            origin=file_name,
            unknown=unknown[file_name],
            invalid=layer_invalid,
            project_path=root,
        )
        for role, profile in parsed.items():
            profiles[role] = profile
            sources[role] = origin
            invalid.pop(role, None)
        for role, message in layer_invalid.items():
            profiles.pop(role, None)
            sources.pop(role, None)
            invalid[role] = message

    _validate(profiles)
    _check_single_source(
        profiles, sources, agents_data=agents_data or {}, local_data=local_data or {}
    )
    default_provider = parse_default_provider_setting(
        local_data or {}, unknown=unknown[LOCAL_FILE]
    )
    default_origin = LOCAL_FILE if default_provider is not None else ""
    config = RoleLLMConfig(
        profiles=profiles,
        sources=sources,
        project_path=str(root) if root is not None else None,
        default_provider=default_provider,
        default_provider_origin=default_origin,
        unknown_fields=_report_unknown(root, unknown),
        invalid_roles=invalid,
        known_roles=_known_role_keys(root, agents_data, local_data),
    )
    if default_provider is None:
        config = config.model_copy(update=_default_provider_from_registry(config))
    if require_default_provider:
        check_default_provider_configured(config)
    _check_against_registry(config)
    _check_delegable_roles_not_strong_only(config, agents_data or {}, local_data or {})
    return config


def _known_role_keys(root: Path | None, *layers: Any) -> frozenset[str]:
    """A missing profile is distinct from a name no role source declares."""
    from src.agents.registry import _roles_from_methodology, _roles_from_plugins

    declared = (
        set(ROLE_ALIASES.values())
        | set(_roles_from_methodology(root))
        | set(_roles_from_plugins())
    )
    declared.update(
        fold_role(str(r))
        for d in layers
        if isinstance(d, dict) and isinstance(d.get(CONFIG_SECTION), dict)
        for r in d[CONFIG_SECTION]
    )
    declared.update(
        fold_role(str(raw["role"]))
        for d in layers
        if isinstance(d, dict) and isinstance(d.get("agents"), dict)
        for raw in d["agents"].values()
        if isinstance(raw, dict) and raw.get("role")
    )
    return frozenset(declared)


def _report_unknown(
    root: Path | None, unknown: dict[str, list[str]]
) -> dict[str, tuple[str, ...]]:
    """Log the skipped keys of both files once each; the non-empty lists, by file."""
    reported: dict[str, tuple[str, ...]] = {}
    for file_name, paths in unknown.items():
        file = root / file_name if root is not None else Path(file_name)
        kept = report_unknown_fields(file, paths, section="role_llm")
        if kept:
            reported[file_name] = kept
    return reported


def _default_provider_from_registry(config: RoleLLMConfig) -> dict[str, Any]:
    """The registry's own ``default_provider:``, when ``local.yaml`` has none.

    An absent (or unreadable) registry leaves the setting unset, which
    :func:`check_default_provider_configured` then judges — a missing file is
    not a provider.
    """
    try:
        registry = config.models().snapshot()
    except _registry_absent():
        return {}
    if registry.default_provider is None:
        return {}
    return {
        "default_provider": registry.default_provider,
        "default_provider_origin": _registry.REGISTRY_FILE.as_posix(),
    }


def _check_against_registry(config: RoleLLMConfig) -> None:
    """Reject a profile the ``llm.models`` registry does not back.

    A project that has no registry file yet is left alone: the same check
    runs again on every :meth:`RoleLLMConfig.resolve`, so the failure is
    reported either way — at startup when it can be, at the call when it
    cannot.
    """
    try:
        config.models().snapshot()
    except _registry_absent():
        return
    for role in config.profiles:
        try:
            config.resolve(role, journal=False)
        except (_registry_service.ModelNotRoutableError, ValueError) as exc:
            # a model the registry lacks or an effort it does not declare:
            # only this role fails, when it is resolved
            config.invalid_roles[role] = f"roles.{role}.llm: {exc}"


@implements("COM-877")
def routing_refusal(config: RoleLLMConfig) -> str:
    """The release configuration check's refusal text; ``""`` when every role is routable.

    One entry per role routed to a model ``llm.models`` does not allow it,
    each naming the remedy: remove the role's entry from ``local.yaml`` (when
    that file routes it) or add the role to the model's ``allowed_roles`` in
    ``llm.models``. Any other invalid role entry is reported with its reason.


    """
    try:
        models = config.models()
        models.snapshot()
    except _registry_absent():
        return "; ".join(config.invalid_roles.values())
    lines: list[str] = []
    refused: set[str] = set()
    for role, profile in config.profiles.items():
        try:
            record = models.entry(profile.model)
        except _registry_service.ModelNotRoutableError:
            continue  # reported through invalid_roles below
        if record.allows(role):
            continue
        refused.add(role)
        remedy = f"add {role!r} to allowed_roles of model {record.id!r} in llm.models"
        if config.sources.get(role) == ProfileSource.LOCAL:
            remedy = f"remove the roles.{role} entry from local.yaml, or {remedy}"
        lines.append(
            f"role {role!r} is routed to model {record.id!r}, which llm.models "
            f"allows only for: {', '.join(record.allowed_roles) or '(no role)'}; {remedy}"
        )
    lines.extend(r for role, r in config.invalid_roles.items() if role not in refused)
    return "; ".join(lines)


def _delegable_roles(*layers: dict[str, Any]) -> set[str]:
    """Roles of the agents some other agent's ``may_delegate_to`` patterns match."""
    agents: dict[str, Any] = {}
    for data in layers:
        section = data.get("agents") if isinstance(data, dict) else None
        if isinstance(section, dict):
            agents.update(
                {str(k): v for k, v in section.items() if isinstance(v, dict)}
            )
    patterns = {
        str(p)
        for key, raw in agents.items()
        for p in ((raw.get("delegation") or {}).get("may_delegate_to") or [])
        if isinstance(raw.get("delegation"), dict)
    }
    return {
        str(raw["role"])
        for key, raw in agents.items()
        if raw.get("role") and any(fnmatch.fnmatch(key, p) for p in patterns)
    }


@implements("COM-277", "ENT-008")
def _check_delegable_roles_not_strong_only(
    config: RoleLLMConfig, *layers: dict[str, Any]
) -> None:
    """Refuse a delegable role without a profile that only the strong record allows.

    Such a role resolves to the strongest (costliest) record because nothing
    cheaper is allowed it; the registry must allow it a cheaper record, or the
    role must get a ``roles.<role>.llm`` profile.

    Raises:
        RoleLLMConfigError: names the role and the record.



    """
    try:
        registry = config.models().snapshot()
    except _registry_absent():
        return
    strongest, cheapest = registry.strongest(), registry.cheapest()
    if strongest is None or cheapest is None or strongest.id == cheapest.id:
        return
    for role in sorted(_delegable_roles(*layers) - set(config.profiles)):
        allowed = {m.id for m in registry.for_role(role)}
        if allowed == {strongest.id}:
            raise RoleLLMConfigError(
                f"delegable role {role!r} has no roles.{role}.llm profile and "
                f"{_registry.REGISTRY_FILE.as_posix()} allows it only on the "
                f"strong record {strongest.id!r}; add {role!r} to allowed_roles "
                f"of {cheapest.id!r} or give the role a profile"
            )


def check_no_role_universally_falls_back(
    config: RoleLLMConfig, roles: Iterable[str]
) -> None:
    """Reject a registry present but unused by any of ``roles`` (COM-195).

    A single role with no ``roles.<role>.llm`` entry is an ordinary
    fallback: logged, and otherwise unremarkable — some roles never need a
    profile of their own. Every one of ``roles`` landing on the fallback at
    once is a different situation: ``config/llm.models.yaml`` exists and
    would happily route calls, yet not one role is actually configured
    through it, which means the process resolving this table is not the one
    actually deciding what a call runs on (SRC-BUG-100 — the running model
    came from ``qa.llm``/``coding.model`` while every ``resolve_role_llm``
    call quietly fell back). That is worth stopping the start for, not
    logging once per call.

    Left alone when there is no registry file yet, or an empty one — a
    project that hasn't adopted ``llm.models`` is not this error — when
    ``roles`` is empty, which has nothing to be universal about, and when the
    project has neither ``agents.yaml`` nor ``local.yaml``: with no role
    configuration at all there is nothing that could have been meant to route.

    Raises:
        RoleLLMConfigError: every role in ``roles`` resolves to the
            registry's fallback (or is not routable at all); names them.
    """
    names = sorted({str(role) for role in roles if str(role).strip()})
    if not names:
        return
    if config.project_path is not None:
        root = Path(config.project_path)
        if not (root / AGENTS_FILE).exists() and not (root / LOCAL_FILE).exists():
            return
    try:
        registry = config.models().snapshot()
    except _registry_absent():
        return
    if not registry.models:
        return

    unresolved: list[str] = []
    for role in names:
        try:
            resolved = config.resolve(role, journal=False)
        except _registry_service.ModelNotRoutableError:
            unresolved.append(role)
            continue
        if resolved.fallback:
            unresolved.append(role)
        else:
            return  # at least one role has a profile of its own

    raise RoleLLMConfigError(
        "config/llm.models.yaml is configured but no role resolves through "
        "roles.<role>.llm — every role falls back to the registry default: "
        f"{', '.join(unresolved)}; add a roles.<role>.llm entry (in "
        "agents.yaml or local.yaml) for at least one of them"
    )
