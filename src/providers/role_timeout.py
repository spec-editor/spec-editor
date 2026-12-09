"""Adaptive timeout of a single role call: base by role class, corrected by load.

One fixed timeout for every role is what let an ``analysis-coordinator`` call die
after 180s on a machine whose load average was 12 (SRC-BUG-075). The timeout
of a call is therefore computed right before the call is launched:

* the **base** comes from the *class* of the role — a manager thinks shorter
  than an analyst or a judge does (180s vs 600s by default);
* the **class** itself comes from a deterministic mapping of the role's
  *name*, also configuration: an exact name (``pipeline:plan`` is the
  manager-side plan call, not an anonymous "other") first, then the class
  stems (``…-manager``, ``judge``, ``analyst``). A name no rule maps never
  falls into the default class silently — the fallback is journalled with
  the name and the class actually applied;
* the **load correction** multiplies that base once the machine's load
  average passes its core count, growing with the overload ratio up to an
  explicit ceiling. A load average that could not be read (or read as
  ``0``) is not silently a coefficient of ``1.0`` either: the reason is
  journalled and the plain base is applied;
* the bases, the name→class mapping, the coefficient's growth and its
  ceiling are all *configuration* (``role_timeout:`` in ``local.yaml``),
  never constants frozen into a call site.

This module is the **only** implementation of that computation: every path
that launches a role call — the provider's own and the delivery engine's —
resolves its timeout here, from this one configuration section.

The result is one :class:`RoleCallTimeout` value that carries the applied
timeout **and everything it was computed from** — role class, base, load
average, core count, applied coefficient. That same value is what goes into
the call log (:meth:`RoleCallTimeout.log_fields`), into the failure message
(:meth:`RoleCallTimeout.timeout_message`) and into the task record
(:meth:`RoleCallTimeout.task_record_fields`), so an investigation reads one
effective timeout in all three places instead of guessing at a default.

Running out of that timeout is an *infrastructure* failure
(:data:`TIMEOUT_CATEGORY`) — the machine was too slow, the executor did not
do anything wrong — which is what makes such an attempt eligible for the
infrastructure retry policy rather than for the attempt ladder. The
attribution catalog sees it through the ``call_timeout`` feature
(``attribution.features``), fed by the very ``failure_reason`` this
module writes into the task record.





"""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.config import get_logger
from src.tracing import implements, implements_module

implements_module("COM-167", "COM-274", "COM-275", "COM-168")


logger = get_logger(__name__)

#: Expiry of a role call's timeout is never the executor's fault.
TIMEOUT_CATEGORY = "infrastructure"

#: ``failure_reason`` the attribution catalog reads as the ``call_timeout`` feature.
TIMEOUT_FAILURE_REASON = "call_timeout"

__all__ = [
    "CONFIG_SECTION",
    "DEFAULT_CONFIG",
    "DEFAULT_ROLE_CLASSES",
    "LOAD_UNAVAILABLE_EVENT",
    "LOAD_UNREADABLE_REASON",
    "LOAD_ZERO_REASON",
    "TIMEOUT_CATEGORY",
    "TIMEOUT_FAILURE_REASON",
    "UNMAPPED_ROLE_EVENT",
    "LoadReading",
    "RoleCallTimeout",
    "RoleCallTimeoutError",
    "RoleClass",
    "RoleClassMapping",
    "RoleTimeoutConfig",
    "classify_role",
    "init_role_timeout_section",
    "load_coefficient_for",
    "load_ratio",
    "load_role_timeout_config",
    "map_role_class",
    "normalize_role_name",
    "read_load",
    "compute_role_timeout",
]

#: Section of ``local.yaml`` holding the configuration below.
CONFIG_SECTION = "role_timeout"

#: Journal event: the role name matched no mapping rule, so the fallback
#: class was applied — never silently (COM-274).
UNMAPPED_ROLE_EVENT = "role_timeout_role_class_unmapped"
#: Journal event: the machine's load could not be used, so the plain base
#: was applied instead of a correction (COM-275).
LOAD_UNAVAILABLE_EVENT = "role_timeout_load_unavailable"
#: ``os.getloadavg`` is missing or refused to answer on this platform.
LOAD_UNREADABLE_REASON = "load_average_unreadable"
#: The load average read back as ``0`` — no pressure reading, not an idle one.
LOAD_ZERO_REASON = "load_average_zero"


class RoleClass(StrEnum):
    """Classes of role a base timeout is configured per."""

    MANAGER = "manager"
    ANALYST = "analyst"
    JUDGE = "judge"
    #: A pass over the whole repository (``reengineer``) — far longer than any
    #: single-artefact call (COM-274).
    WHOLE_REPOSITORY = "whole_repository"
    OTHER = "other"


#: Role-name stems that mean "this is a manager", checked before the analyst
#: stem so that ``analysis-coordinator`` classifies as a manager, not an analyst.
_MANAGER_STEMS: tuple[str, ...] = ("manager", "coordinator", "supervisor")
_JUDGE_STEMS: tuple[str, ...] = ("judge", "arbiter")
_ANALYST_STEMS: tuple[str, ...] = ("analyst", "analysis")

#: Role names mapped to a class by *name*, before any stem is tried — the
#: manager-side calls whose name carries no class stem of its own.
#: ``pipeline:plan`` is the plan call the manager side makes: it is a
#: manager, and used to time out after the 180s of class ``other``
#: (SRC-BUG-089). Overridable through ``role_timeout.role_classes:``.
DEFAULT_ROLE_CLASSES: dict[str, RoleClass] = {
    "pipeline:plan": RoleClass.MANAGER,
    "pipeline:manager": RoleClass.MANAGER,
    "delivery:plan": RoleClass.MANAGER,
    "reengineer": RoleClass.WHOLE_REPOSITORY,
}


def normalize_role_name(role: str) -> str:
    """The role name in the one spelling the mapping is keyed by.

    Lowercase, ``_``/spaces unified to ``-``, a trailing ``-<n>`` slot
    number dropped — so ``Analyst_2`` and ``analyst`` are one name.
    """
    name = str(role or "").strip().lower().replace("_", "-").replace(" ", "-")
    head, _, tail = name.rpartition("-")
    if head and tail.isdigit():
        name = head
    return name


class RoleTimeoutConfig(BaseModel):
    """Bases, the name→class mapping, load coefficient and its ceiling.

    ``role_classes`` is the deterministic name→class mapping COM-274 asks
    for, consulted before the class stems and overlaid on
    :data:`DEFAULT_ROLE_CLASSES`; ``unmapped_class`` is the class applied
    when neither matches — applied loudly, see :func:`compute_role_timeout`.

    ``load_coefficient`` is how much of the *overload* ratio reaches the
    timeout: with 1.0 a load average of twice the core count doubles the
    base. ``max_coefficient`` is the explicit ceiling COM-167 asks for — no
    load, however high, stretches a call past ``base * max_coefficient``.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    manager_base_s: int = Field(default=180, gt=0)
    analyst_base_s: int = Field(default=600, gt=0)
    judge_base_s: int = Field(default=600, gt=0)
    #: Base of the whole-repository class: a full reengineer pass, above 180s.
    whole_repository_base_s: int = Field(default=1800, gt=0)
    other_base_s: int = Field(default=180, gt=0)
    load_coefficient: float = Field(default=1.0, ge=0.0)
    max_coefficient: float = Field(default=4.0, ge=1.0)
    role_classes: dict[str, RoleClass] = Field(
        default_factory=lambda: dict(DEFAULT_ROLE_CLASSES)
    )
    manager_stems: tuple[str, ...] = _MANAGER_STEMS
    judge_stems: tuple[str, ...] = _JUDGE_STEMS
    analyst_stems: tuple[str, ...] = _ANALYST_STEMS
    unmapped_class: RoleClass = RoleClass.OTHER

    @field_validator("role_classes", mode="after")
    @classmethod
    def _normalise_names(cls, value: dict[str, RoleClass]) -> dict[str, RoleClass]:
        # A configured name is matched in the same spelling a live role name
        # is normalised to, so `Pipeline:Plan` in local.yaml still maps. A
        # configured map is an overlay on the defaults, not a replacement:
        # configuring one name must not quietly drop `pipeline:plan` back
        # into the fallback class (SRC-BUG-089).
        merged = dict(DEFAULT_ROLE_CLASSES)
        merged.update({normalize_role_name(name): cls_ for name, cls_ in value.items()})
        return merged

    def base_for(self, role_class: RoleClass) -> int:
        """Base timeout, in seconds, of ``role_class``."""
        return {
            RoleClass.MANAGER: self.manager_base_s,
            RoleClass.ANALYST: self.analyst_base_s,
            RoleClass.JUDGE: self.judge_base_s,
            RoleClass.WHOLE_REPOSITORY: self.whole_repository_base_s,
            RoleClass.OTHER: self.other_base_s,
        }[role_class]

    def stems_for(self, role_class: RoleClass) -> tuple[str, ...]:
        """Name stems that mean ``role_class``, empty for the fallback class."""
        return {
            RoleClass.MANAGER: tuple(self.manager_stems),
            RoleClass.JUDGE: tuple(self.judge_stems),
            RoleClass.ANALYST: tuple(self.analyst_stems),
            RoleClass.WHOLE_REPOSITORY: (),
            RoleClass.OTHER: (),
        }[role_class]


@implements("COM-274")
def init_role_timeout_section() -> dict[str, Any]:
    """The ``role_timeout:`` section ``init`` writes into ``local.yaml``.

    Carries the name→class mapping and the whole-repository limit so they are
    visible in the project configuration (COM-274).


    """
    return {
        "whole_repository_base_s": DEFAULT_CONFIG.whole_repository_base_s,
        "role_classes": {n: str(c) for n, c in DEFAULT_ROLE_CLASSES.items()},
    }


#: Used when no project configuration is found or it cannot be read.
DEFAULT_CONFIG = RoleTimeoutConfig()


class RoleCallTimeout(BaseModel):
    """One resolved call timeout, with the inputs it was computed from."""

    model_config = ConfigDict(frozen=True)

    role: str
    role_class: RoleClass
    base_timeout_s: int
    load_average: float
    cores: int
    applied_coefficient: float
    effective_timeout_s: int
    #: Which mapping rule chose :attr:`role_class` — ``name``/``stem:<stem>``,
    #: or ``""`` when nothing matched and the fallback class was applied.
    role_class_rule: str = ""
    #: Why the load average could not correct this timeout, ``""`` when it did.
    load_unavailable_reason: str = ""

    @property
    def load_available(self) -> bool:
        """Was the load average usable for a correction at all?"""
        return not self.load_unavailable_reason

    def log_fields(self) -> dict[str, Any]:
        """The timeout block of the call-log record (COM-168)."""
        return {
            "effective_timeout_s": self.effective_timeout_s,
            "role_class": str(self.role_class),
            "role_class_rule": self.role_class_rule,
            "base_timeout_s": self.base_timeout_s,
            "load_average": self.load_average,
            "cores": self.cores,
            "applied_coefficient": self.applied_coefficient,
            "load_unavailable_reason": self.load_unavailable_reason,
        }

    def task_record_fields(self) -> dict[str, Any]:
        """What the task record of a timed-out call keeps (COM-168).

        The same ``effective_timeout_s`` the error message quotes, plus the
        failure's reason and category, so the retry policy reads the
        infrastructure verdict off the record without re-deriving it.
        """
        return {
            **self.log_fields(),
            "failure_reason": TIMEOUT_FAILURE_REASON,
            "failure_category": str(TIMEOUT_CATEGORY),
        }

    def timeout_message(self, detail: str = "") -> str:
        """The failure message, quoting the timeout that was actually applied."""
        suffix = f" {detail}" if detail else ""
        return (
            f"role call timed out after {self.effective_timeout_s}s "
            f"(role={self.role!r}, role_class={self.role_class}, "
            f"base={self.base_timeout_s}s, load_average={self.load_average} "
            f"on {self.cores} cores, coefficient={self.applied_coefficient})"
            f"{suffix}"
        )


class RoleCallTimeoutError(RuntimeError):
    """A role call that ran out of its computed timeout.

    Carries the resolution, so the handler that writes the task record and
    the message the human reads quote one and the same effective timeout.
    """

    def __init__(self, timeout: RoleCallTimeout, detail: str = "") -> None:
        super().__init__(timeout.timeout_message(detail))
        self.timeout = timeout
        self.category = TIMEOUT_CATEGORY

    def task_record_fields(self) -> dict[str, Any]:
        """The task-record block of this failure (see
        :meth:`RoleCallTimeout.task_record_fields`)."""
        return self.timeout.task_record_fields()


class RoleClassMapping(BaseModel):
    """The class a role name maps to, and the rule that decided it."""

    model_config = ConfigDict(frozen=True)

    role: str
    role_class: RoleClass
    #: ``name`` (exact match in ``role_classes``), ``stem:<stem>``, or ``""``
    #: when no rule matched and the fallback class was applied.
    rule: str

    @property
    def mapped(self) -> bool:
        """Did a rule decide this class, rather than the fallback?"""
        return bool(self.rule)


@implements("COM-274")
def map_role_class(
    role: str, config: RoleTimeoutConfig | None = None
) -> RoleClassMapping:
    """Map ``role``'s *name* to its timeout class, deterministically (COM-274).

    Order, all of it configuration: the exact name in
    :attr:`RoleTimeoutConfig.role_classes` first (this is what makes
    ``pipeline:plan`` a manager), then the class stems — manager before
    judge before analyst, so ``analysis-coordinator`` is a manager. Nothing
    matched leaves :attr:`RoleTimeoutConfig.unmapped_class` and an empty
    :attr:`RoleClassMapping.rule`, which the caller journals.


    """
    settings = config or DEFAULT_CONFIG
    name = normalize_role_name(role)
    by_name = settings.role_classes.get(name)
    if by_name is not None:
        return RoleClassMapping(role=name, role_class=by_name, rule="name")
    for role_class in (RoleClass.MANAGER, RoleClass.JUDGE, RoleClass.ANALYST):
        for stem in settings.stems_for(role_class):
            if stem and stem in name:
                return RoleClassMapping(
                    role=name, role_class=role_class, rule=f"stem:{stem}"
                )
    return RoleClassMapping(role=name, role_class=settings.unmapped_class, rule="")


def classify_role(role: str, config: RoleTimeoutConfig | None = None) -> RoleClass:
    """The timeout class of ``role`` (see :func:`map_role_class`)."""
    return map_role_class(role, config).role_class


@implements("COM-275", "COM-2909")
def load_ratio(load_average: float, cores: int) -> float:
    """1-minute load average per CPU core."""
    return float(load_average) / max(1, int(cores))


@implements("COM-275", "COM-2909")
class LoadReading(BaseModel):
    """What the machine answered when asked how loaded it is."""

    model_config = ConfigDict(frozen=True)

    load_average: float
    cores: int
    #: Why this reading cannot correct a timeout, ``""`` when it can.
    reason: str = ""

    @property
    def available(self) -> bool:
        """Is this a usable pressure reading?"""
        return not self.reason

    @property
    def ratio(self) -> float:
        """1-minute load average per CPU core."""
        return load_ratio(self.load_average, self.cores)


@implements("COM-275", "COM-2909")
def read_load() -> LoadReading:
    """The load average and core count of this machine, right now.

    The 1-minute load average is the one that reflects the pressure the call
    is about to meet. A platform without ``getloadavg`` — or one that
    answers ``0`` — yields no correction, but says so
    (:attr:`LoadReading.reason`) instead of passing an idle machine off as a
    fact: a silent ``1.0`` coefficient is exactly what let a 180s call die
    on a load average of 30 (SRC-BUG-089).


    """
    reason = ""
    try:
        load_average = float(os.getloadavg()[0])
    except (OSError, AttributeError):  # pragma: no cover - platform-dependent
        load_average, reason = 0.0, LOAD_UNREADABLE_REASON
    if not reason and load_average <= 0.0:
        reason = LOAD_ZERO_REASON
    return LoadReading(
        load_average=round(load_average, 2),
        cores=max(1, os.cpu_count() or 1),
        reason=reason,
    )


@implements("COM-275")
def load_coefficient_for(
    load_average: float, cores: int, config: RoleTimeoutConfig
) -> float:
    """The multiplier ``load_average`` on ``cores`` cores earns.

    ``1.0`` while the machine is not oversubscribed; above that it is
    strictly greater than ``1.0``, grows with the overload ratio and stops
    at ``config.max_coefficient`` (30 on 10 cores: ratio 3 → ``1 + 2`` → 3).


    """
    ratio = load_ratio(load_average, cores)
    overload = max(0.0, ratio - 1.0)
    coefficient = 1.0 + overload * config.load_coefficient
    return round(min(coefficient, config.max_coefficient), 3)


@implements(
    "COM-167.compute_role_timeout",
    "COM-167",
    "COM-274",
    "COM-275",
    note="): every path that",
)
def compute_role_timeout(
    role: str,
    *,
    config: RoleTimeoutConfig | None = None,
    load_average: float | None = None,
    cores: int | None = None,
    override_s: int | None = None,
) -> RoleCallTimeout:
    """Compute the timeout of one upcoming call of ``role``.

    This is the single implementation COM-167 asks for
    (
    launches a role call resolves its timeout here, reading only the
    ``role_timeout:`` section.

    ``load_average``/``cores`` are read from the machine unless given (tests
    and replays pass them to stay deterministic). ``override_s`` is an
    explicit per-call timeout from the caller: it replaces the class base and
    takes no load correction — the observed load is still recorded, since the
    call log documents the conditions of the launch either way.

    Two things are never decided silently, both journalled here rather than
    left for an investigator to infer from a bare timeout:

    * a role name no mapping rule covers (:data:`UNMAPPED_ROLE_EVENT`) —
      logged with the name and the class actually applied (COM-274);
    * a load average that could not be used (:data:`LOAD_UNAVAILABLE_EVENT`)
      — logged with its own reason, the plain base applied (COM-275).




    """
    settings = config or DEFAULT_CONFIG
    mapping = map_role_class(role, settings)

    reading = read_load() if (load_average is None or cores is None) else None
    load = (
        round(float(load_average), 2)
        if load_average is not None
        else reading.load_average  # type: ignore[union-attr]  # reading is set whenever load_average is None
    )
    core_count = (
        max(1, int(cores)) if cores is not None else reading.cores  # type: ignore[union-attr]  # reading is set whenever cores is None
    )
    # A positive load average is usable however it arrived; a zero one is a
    # missing reading, not an idle machine.
    if load > 0.0:
        load_reason = ""
    elif reading is not None and reading.reason:
        load_reason = reading.reason
    else:
        load_reason = LOAD_ZERO_REASON

    if override_s is not None:
        base = max(1, int(override_s))
        coefficient = 1.0
    else:
        base = settings.base_for(mapping.role_class)
        coefficient = (
            1.0 if load_reason else load_coefficient_for(load, core_count, settings)
        )

    resolved = RoleCallTimeout(
        role=str(role or ""),
        role_class=mapping.role_class,
        base_timeout_s=base,
        load_average=load,
        cores=core_count,
        applied_coefficient=coefficient,
        effective_timeout_s=max(1, round(base * coefficient)),
        role_class_rule=mapping.rule,
        load_unavailable_reason=load_reason,
    )

    if not mapping.mapped:
        logger.warning(
            UNMAPPED_ROLE_EVENT,
            role=resolved.role,
            applied_role_class=str(resolved.role_class),
            applied_base_s=resolved.base_timeout_s,
            effective_timeout_s=resolved.effective_timeout_s,
        )
    if load_reason:
        logger.warning(
            LOAD_UNAVAILABLE_EVENT,
            role=resolved.role,
            reason=load_reason,
            cores=resolved.cores,
            applied_base_s=resolved.base_timeout_s,
            effective_timeout_s=resolved.effective_timeout_s,
        )
    return resolved


@implements("COM-168", "COM-168.record_effective_timeout")
def record_effective_timeout(timeout: RoleCallTimeout) -> dict[str, dict[str, Any]]:
    """The operation ``record_effective_timeout`` of COM-168.

    One resolved timeout, three views: the call-log block (effective timeout,
    role class, base, load average, cores, coefficient), the task-record
    block and the failure message — all read off the same value, so they
    never disagree. The provider logs every role call through it.



    """
    return {
        "log": timeout.log_fields(),
        "task_record": timeout.task_record_fields(),
        "message": {"text": timeout.timeout_message()},
    }


def load_role_timeout_config(
    project_path: str | Path | None = None,
) -> RoleTimeoutConfig:
    """Read the ``role_timeout:`` section of the project's ``local.yaml``.

    An absent, unreadable or invalid section leaves :data:`DEFAULT_CONFIG` —
    a malformed config must not stop a call from being launched.
    """
    path = Path(project_path or Path.cwd()) / "local.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get(CONFIG_SECTION) if isinstance(data, dict) else None
        if not isinstance(section, dict):
            return DEFAULT_CONFIG
        return RoleTimeoutConfig(**section)
    except Exception:
        return DEFAULT_CONFIG
