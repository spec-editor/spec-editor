"""Which LLM profile a *composed* role is activated on (COM-221).

:mod:`src.providers.role_llm` routes a call by the caller's role name, read
out of ``agents.yaml``/``local.yaml`` (COM-059). A composed role
(:class:`~src.delegation.role_spec.RoleSpec`, ENT-007) is not declared in
either file — it is assembled at runtime under a name nobody wrote down in
advance — so :meth:`~src.providers.role_llm.RoleLLMConfig.resolve` has
nothing of its own to find for it and the role is activated with no model at
all, which is the «Active model: —» SRC-BUG-102 observed.

This module is the extra rung COM-221 asks for: three sources, tried in
order, the first that names a model and an effort the ``llm.models``
registry (ENT-008) actually allows wins:

1. the role's own :attr:`~src.delegation.role_spec.RoleSpec.llm` — the
   composer's or the owner's explicit choice for this one role;
2. the per-role routing table (COM-059), on the small chance the role's
   name *was* given an explicit route in ``agents.yaml``/``local.yaml``;
3. :attr:`ComposedRoleLLMConfig.fallback` — the project's one named
   fallback for composed roles, resolved with
   :attr:`~src.providers.role_llm.ProfileSource.FALLBACK` so the choice is
   logged as one rather than looking like the role's own.

Every candidate is checked twice before it is accepted: against the
registry's own ``allowed_roles``/effort levels (the same check
:meth:`~src.providers.role_llm.RoleLLMConfig.resolve` makes for a declared
role), and against :attr:`ComposedRoleLLMConfig.allowed` — the allowed
model/effort set composed roles are held to *in addition* to whatever the
registry allows a role by name, since a dynamically-named role
(``developer-1``) can never appear in a static ``allowed_roles:`` list
written in advance. A candidate either check refuses is skipped, not
substituted — a role none of the three sources routes anywhere allowed
raises :class:`~model_router.registry_service.ModelNotRoutableError`
rather than being activated on something nobody permitted: COM-221's «A role
without an allowed model is not activated and does not take part in selecting a
performer».

:attr:`ComposedRoleLLMConfig.assignment_threshold_minutes` is COM-220's
other configured value — «configured threshold» the manager measures a
composed role's handoff against: how long a role may go without receiving
the task that caused it to be assembled before the assignment counts as
unfinished and is retried, then escalated. It is read from the same section
because both numbers govern the same handoff and a project changes them
together; nothing in this module measures time against it — that is the
handoff's own job.

Configuration lives in ``delegation.composed_role_llm`` of the project's
``local.yaml``, the same file and the same shape
:mod:`src.delegation.role_curator` reads its own threshold from. A section
that is present and unusable is reported rather than survived, for the same
reason: a composed role silently activated on a threshold or a fallback
nobody configured is not a role the owner can audit.



"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.config.unknown_fields import skip_unknown_fields
from src.delegation.role_spec import RoleSpec
from src.providers import model_registry_service
from src.providers.role_llm import (
    Effort,
    ProfileSource,
    ResolvedRoleLLM,
    RoleLLM,
    RoleLLMConfig,
)
from src.tracing import implements, implements_module

implements_module("COM-221", "COM-220")


logger = logging.getLogger(__name__)

# The model registry's service belongs to the plugin; names are looked up at
# use time, never at import.
_registry_service = model_registry_service

__all__ = [
    "CONFIG_FILE_NAME",
    "CONFIG_KEY",
    "CONFIG_SECTION",
    "DEFAULT_COMPOSED_ROLE_LLM_CONFIG",
    "MODEL_NOT_ALLOWED_REASON",
    "ComposedRoleLLMConfig",
    "ComposedRoleLLMConfigError",
    "composed_role_llm_config",
    "load_composed_role_llm_config",
    "resolve_composed_role_llm",
]

#: Where the section lives — the same file and the same ``delegation:``
#: top-level key :mod:`src.delegation.role_curator` and
#: :mod:`src.delegation.role_space` read their own thresholds from.
CONFIG_SECTION = "delegation"
CONFIG_KEY = "composed_role_llm"
CONFIG_FILE_NAME = "local.yaml"

#: COM-220's escalation reason for a composed role none of the three rungs
#: routes anywhere allowed — the literal text a task record and the owner
#: escalation both carry, so the cause reads the same wherever it is queried
#: from (:mod:`src.delegation.selection_record`).
MODEL_NOT_ALLOWED_REASON = "model not allowed"


class ComposedRoleLLMConfigError(ValueError):
    """The ``delegation.composed_role_llm`` section is present and unusable."""


@implements("COM-220", "COM-221")
class ComposedRoleLLMConfig(BaseModel):
    """The fallback, the allowed set and the threshold COM-220/COM-221 need.

    :attr:`fallback` is the resolution order's third rung: a plain
    ``{model, effort}`` profile, in the same shape a declared role's route
    is written in (:class:`~src.providers.role_llm.RoleLLM`). ``None`` —
    the default — means the project has named no fallback, so a composed
    role that carries no ``llm.model`` of its own and is not in the per-role
    table is left unroutable rather than guessed at.

    :attr:`allowed` is the model/effort pairs a composed role may *ever* be
    activated on, checked in addition to the ``llm.models`` registry's own
    ``allowed_roles``. It exists because ``allowed_roles`` is written
    against role names known in advance and a composed role's name never
    is; an empty tuple — the default — places no extra bound beyond the
    registry's own, which still applies.

    :attr:`assignment_threshold_minutes` is COM-220's «configured threshold»:
    how long, in minutes, the manager waits for the task that caused a
    role's assembly to actually reach it before the handoff counts as
    unfinished and is retried, then escalated.



    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fallback: RoleLLM | None = None
    allowed: tuple[RoleLLM, ...] = ()
    assignment_threshold_minutes: float = Field(default=30.0, gt=0.0)

    def permits(self, model: str, effort: Effort) -> bool:
        """Whether ``(model, effort)`` is inside the configured allowed set.

        The set is a filter, not an allowlist replacing the registry's own:
        an empty :attr:`allowed` — the default — permits everything, so a
        project that has not opted into the extra restriction is not
        silently narrowed by it.
        """
        if not self.allowed:
            return True
        return any(
            candidate.model == model
            and (not candidate.effort or candidate.effort == effort)
            for candidate in self.allowed
        )


#: The configuration in force when the project's ``local.yaml`` names none.
DEFAULT_COMPOSED_ROLE_LLM_CONFIG = ComposedRoleLLMConfig()


@implements("COM-220", "COM-221")
def composed_role_llm_config(values: Mapping[str, Any]) -> ComposedRoleLLMConfig:
    """Validate a raw ``composed_role_llm`` mapping into a config.

    Every rejection of the model — an unknown key, a fallback of the wrong
    shape, a threshold that is not a positive number — comes back as one
    :class:`ComposedRoleLLMConfigError` naming the section.



    """
    try:
        return ComposedRoleLLMConfig(**dict(values))
    except ValidationError as error:
        raise ComposedRoleLLMConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} is invalid: {error}"
        ) from error


@implements("COM-220", "COM-221")
def load_composed_role_llm_config(
    project_path: str | Path | None = None,
) -> ComposedRoleLLMConfig:
    """Read ``delegation.composed_role_llm`` from the project's ``local.yaml``.

    An absent file or an absent section means
    :data:`DEFAULT_COMPOSED_ROLE_LLM_CONFIG`. A section that is there and
    unusable — unreadable YAML, something other than a mapping, a value the
    model refuses — raises :class:`ComposedRoleLLMConfigError` instead of
    quietly falling back: a composed role activated on a fallback or a
    threshold nobody configured is not auditable.



    """
    path = Path(project_path or Path.cwd()) / CONFIG_FILE_NAME
    if not path.exists():
        return ComposedRoleLLMConfig()

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ComposedRoleLLMConfigError(
            f"{path} could not be read: {error}"
        ) from error

    if document is None:
        return ComposedRoleLLMConfig()
    if not isinstance(document, Mapping):
        raise ComposedRoleLLMConfigError(
            f"{path} is a mapping of sections, got {type(document).__name__}"
        )

    section = document.get(CONFIG_SECTION)
    if section is None:
        return ComposedRoleLLMConfig()
    if not isinstance(section, Mapping):
        raise ComposedRoleLLMConfigError(
            f"{CONFIG_SECTION!r} of {path} is a mapping, got {type(section).__name__}"
        )

    values = section.get(CONFIG_KEY)
    if values is None:
        return ComposedRoleLLMConfig()
    if not isinstance(values, Mapping):
        raise ComposedRoleLLMConfigError(
            f"{CONFIG_SECTION}.{CONFIG_KEY} of {path} is a mapping of settings, "
            f"got {type(values).__name__}"
        )

    # A key this section does not know is skipped and reported, not refused:
    # the file is read live by whichever build runs.
    values, _ = skip_unknown_fields(
        ComposedRoleLLMConfig,
        values,
        file=path,
        prefix=f"{CONFIG_SECTION}.{CONFIG_KEY}",
    )
    return composed_role_llm_config(values)


def _candidate(
    role_name: str,
    profile: RoleLLM,
    source: ProfileSource,
    config: ComposedRoleLLMConfig,
    models: Any,
    *,
    fallback: bool,
) -> ResolvedRoleLLM | None:
    """``profile`` as a resolution, or ``None`` if anything refuses it.

    Checked in order: the registry still declares the model, the registry
    allows *this* role the record, the record declares the effort (or the
    profile named none and the record's cheapest stands in), and the
    project's own :meth:`ComposedRoleLLMConfig.permits` allows the pair. The
    first refusal drops the candidate — the caller moves on to the next
    resolution rung rather than being told which check failed, since a rung
    that cannot be used is not a rung, whatever the reason.
    """
    try:
        record = models.entry(profile.model)
    except _registry_service.ModelNotRoutableError:
        return None
    if not record.allows(role_name):
        return None
    effort = profile.effort.strip() or record.cheapest_effort
    try:
        record.effort_multiplier(effort)
    except ValueError:
        return None
    if not config.permits(record.id, effort):
        return None
    return ResolvedRoleLLM(
        role=role_name,
        model=record.id,
        effort=effort,
        source=source,
        fallback=fallback,
        provider=record.provider,
        provider_model=record.model,
        max_cost_usd=record.max_cost_usd,
    )


@implements("COM-221")
def resolve_composed_role_llm(
    role: RoleSpec,
    role_llm: RoleLLMConfig,
    *,
    composed_config: ComposedRoleLLMConfig | None = None,
    models: Any | None = None,
) -> ResolvedRoleLLM:
    """The profile a composed role is activated on — COM-221's three rungs.

    Args:
        role: The composed role being instantiated.
        role_llm: The project's per-role routing table (COM-059), whose
            registry door (:meth:`~RoleLLMConfig.models`) is also used to
            check every candidate here.
        composed_config: The fallback/allowed-set/threshold section
            (:func:`load_composed_role_llm_config` by default).
        models: The registry read door (``role_llm.models()`` by default).

    Returns:
        The first candidate, in order, that the registry and
        :attr:`ComposedRoleLLMConfig.allowed` both permit — the role's own
        :attr:`~src.delegation.role_spec.RoleSpec.llm`, then the per-role
        table entry under the role's name, then
        :attr:`ComposedRoleLLMConfig.fallback` (returned with
        :attr:`~src.providers.role_llm.ResolvedRoleLLM.fallback` set, so the
        choice is logged as one — COM-221's «an explicit record fallback in the
        journal»).

    Raises:
        ModelNotRoutableError: none of the three rungs names a model and
            effort the registry and the allowed set both permit. The
            caller does not activate the role: COM-221's role «is not
            activated and does not take part in selecting a performer», and the
            manager escalates «model not allowed» instead of assigning
            it work.


    """
    config = composed_config or DEFAULT_COMPOSED_ROLE_LLM_CONFIG
    service = models if models is not None else role_llm.models()

    if role.llm.model:
        own = _candidate(
            role.name, role.llm, ProfileSource.DEFAULT, config, service, fallback=False
        )
        if own is not None:
            return own
        logger.warning(
            "composed role %r names llm.model=%r, which the registry or "
            "delegation.composed_role_llm.allowed does not permit it — "
            "trying the per-role routing table next",
            role.name,
            role.llm.model,
        )

    routed = role_llm.profiles.get(role.name)
    if routed is not None:
        table = _candidate(
            role.name,
            routed,
            role_llm.sources.get(role.name, ProfileSource.DEFAULT),
            config,
            service,
            fallback=False,
        )
        if table is not None:
            return table

    if config.fallback is not None:
        as_fallback = _candidate(
            role.name,
            config.fallback,
            ProfileSource.FALLBACK,
            config,
            service,
            fallback=True,
        )
        if as_fallback is not None:
            logger.warning(
                "composed role %r has no allowed profile of its own or in "
                "the per-role routing table — falling back to "
                "delegation.composed_role_llm.fallback (model=%s, effort=%s)",
                role.name,
                as_fallback.model,
                as_fallback.effort,
            )
            return as_fallback

    raise _registry_service.ModelNotRoutableError(
        f"composed role {role.name!r} has no allowed LLM profile: neither "
        "its own llm.model, nor the per-role routing table, nor "
        "delegation.composed_role_llm.fallback names a model and effort "
        "that the llm.models registry and delegation.composed_role_llm.allowed "
        "both permit for it"
    )
