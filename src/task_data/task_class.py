"""The deterministic class key of a task, computed before the task starts.

The key is ``role × size × novelty × risk × domain``. It is derived from
what is already known when the attempt is planned — the plan task, the
analyst estimates and the task fingerprint — and from nothing else: no
model is called, no clock is read, no state is consulted. The same input
always produces the same key, byte for byte, whatever order the fields
arrived in, because every facet is read by name and every list is sorted
before it is used.

A facet that cannot be derived stays :data:`~src.task_data.task_record.UNKNOWN`.
That makes the key incomplete, and an incomplete key is a normal key: the
task starts on it, routed by the smoothed statistics of a higher level
(:mod:`src.task_data.run_metrics`), while the missing facets may later be filled in
as a side operation (:mod:`data.facet_labeller`). An unknown facet never
blocks a start.

Once written into the record at the start of the attempt the key is frozen
— :class:`~src.task_data.task_record.TaskRecordStore` will not let a later event
rewrite it.

"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from src.agents.role_alias import fold_role
from src.task_data.task_record import UNKNOWN, FacetSource, TaskClass
from src.tracing import implements, implements_module

implements_module('COM-090')


#: The facets of the key, in the one order the key is ever written in.
#: Fixing the order here is what makes the key independent of the order of
#: the fields it was computed from.
CLASS_FACETS: tuple[str, ...] = ("role", "size", "novelty", "risk", "domain")

#: Facets that live inside :class:`~src.task_data.task_record.TaskClass`; ``role``
#: is the one facet of the key kept outside it, in the identification group.
CLASS_FACETS_IN_CLASS: tuple[str, ...] = ("size", "novelty", "risk", "domain")

__all__ = [
    "CLASS_FACETS",
    "CLASS_FACETS_IN_CLASS",
    "assign_task_class",
    "class_key",
    "classify",
    "is_complete",
    "unknown_facets",
]


def _facet(value: Any) -> str:
    """One facet value, normalised so equal facts give an equal key."""

    text = " ".join(str(value).split()).lower() if value is not None else ""
    return text or UNKNOWN


def _facets(role: str, task_class: TaskClass) -> dict[str, str]:
    return {
        "role": fold_role(_facet(role)),
        "size": _facet(task_class.size),
        "novelty": _facet(task_class.novelty),
        "risk": _facet(task_class.risk),
        "domain": _facet(task_class.domain),
    }


def class_key(role: str, task_class: TaskClass) -> str:
    """The class key of ``role`` and ``task_class``.

    Pure and deterministic: no LLM, no clock, no randomness. Facets are
    emitted in :data:`CLASS_FACETS` order and normalised, so the result is
    byte-identical for inputs that differ only in case, surrounding
    whitespace or the order the facets were set in.
    """

    facets = _facets(role, task_class)
    return "|".join(f"{name}={facets[name]}" for name in CLASS_FACETS)


def unknown_facets(role: str, task_class: TaskClass) -> tuple[str, ...]:
    """The facets of the key that could not be derived, in key order."""

    facets = _facets(role, task_class)
    return tuple(name for name in CLASS_FACETS if facets[name] == UNKNOWN)


def is_complete(role: str, task_class: TaskClass) -> bool:
    """Whether every facet of the key is known."""

    return not unknown_facets(role, task_class)


def _first(*values: Any) -> Any:
    """The first value that is neither ``None`` nor empty."""

    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, list | tuple | dict) and not value:
            continue
        return value
    return None


def _string_list(value: Any) -> list[str]:
    """A sorted, deduplicated list of strings — order in, order out is fixed."""

    if value is None:
        return []
    if isinstance(value, str):
        items: Sequence[Any] = [value]
    elif isinstance(value, Mapping):
        items = list(value.keys())
    elif isinstance(value, Sequence):
        items = list(value)
    else:
        return []
    return sorted({str(item).strip() for item in items if str(item).strip()})


def _acceptance(plan_task: Mapping[str, Any]) -> tuple[int | None, list[str]]:
    """``(n_ac, ac_kinds)`` of a plan task.

    ``n_ac`` stays ``None`` when the plan carries no acceptance information
    at all: "nobody said" is not "zero criteria".
    """

    criteria = plan_task.get("acceptance")
    if isinstance(criteria, Sequence) and not isinstance(criteria, str):
        kinds = [
            str(item.get("kind")).strip()
            for item in criteria
            if isinstance(item, Mapping) and item.get("kind")
        ]
        return len(criteria), sorted(set(kinds))
    n_ac = plan_task.get("n_ac")
    counted = (
        int(n_ac)
        if isinstance(n_ac, int | float) and not isinstance(n_ac, bool)
        else None
    )
    return counted, _string_list(plan_task.get("ac_kinds"))


def _first_known(*values: Any) -> Any:
    """The first value that is neither ``None``, empty, nor ``UNKNOWN``."""

    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            cleaned = " ".join(value.split()).lower()
            if not cleaned or cleaned == UNKNOWN:
                continue
        if isinstance(value, list | tuple | dict) and not value:
            continue
        return value
    return None


@implements("COM-090", "COM-337")
def classify(
    *,
    role: str,
    plan_task: Mapping[str, Any] | None = None,
    analyst_estimate: Mapping[str, Any] | None = None,
    fingerprint: Mapping[str, Any] | None = None,
) -> TaskClass:
    """The class of a task, from plan data, analyst estimates and fingerprint.

    ``role`` is taken as given — it is the facet the caller already knows.
    ``size``, ``novelty`` and ``risk`` come from the analyst estimate, with
    the plan task as a fallback (reading ``risk_level`` when ``risk`` is
    absent); ``domain`` from the plan (methodology or project tags) or the
    fingerprint; ``modules`` from the fingerprint, which knows the paths the
    task touches. Anything that resolves is tagged
    :attr:`~src.task_data.task_record.FacetSource.DETERMINISTIC`; anything that does
    not stays unknown and is left untagged for :mod:`data.facet_labeller` to
    try.
    """

    plan = plan_task or {}
    estimate = analyst_estimate or {}
    marks = fingerprint or {}

    size = _facet(_first_known(estimate.get("size"), plan.get("size")))
    novelty = _facet(_first_known(estimate.get("novelty"), plan.get("novelty")))
    risk = _facet(
        _first_known(
            estimate.get("risk"),
            estimate.get("risk_level"),
            plan.get("risk"),
            plan.get("risk_level"),
        )
    )
    domain = _facet(
        _first_known(plan.get("domain"), marks.get("domain"), estimate.get("domain"))
    )
    n_ac, ac_kinds = _acceptance(plan)

    resolved = {"size": size, "novelty": novelty, "risk": risk, "domain": domain}
    sources = {
        name: FacetSource.DETERMINISTIC
        for name, value in resolved.items()
        if value != UNKNOWN
    }

    return TaskClass(
        size=size,
        novelty=novelty,
        risk=risk,
        modules=_string_list(_first(marks.get("modules"), estimate.get("modules"))),
        aspect=_first(plan.get("aspect"), marks.get("aspect")),
        element_type=_first(plan.get("element_type"), marks.get("element_type")),
        domain=domain,
        n_ac=n_ac,
        ac_kinds=ac_kinds,
        facet_sources=sources,
    )


def _has_estimate(analyst_estimate: Mapping[str, Any] | None) -> bool:
    """Whether the analysis wrote an estimate at all — ``null`` is none."""

    if not analyst_estimate:
        return False
    return any(
        _facet(analyst_estimate.get(name)) != UNKNOWN
        for name in (*CLASS_FACETS_IN_CLASS, "risk_level")
    )


@implements("COM-2609")
def assign_task_class(
    *,
    role: str,
    analyst_estimate: Mapping[str, Any] | None = None,
    neighbours: Iterable[tuple[float, Any]] = (),
    plan_task: Mapping[str, Any] | None = None,
    fingerprint: Mapping[str, Any] | None = None,
) -> TaskClass:
    """The class a planned task carries into its first attempt (COM-2609).

    The class comes from the element's analysis estimate. When the estimate
    is missing (``None``, empty, or every facet null) the facets it would
    have given are taken from the element's nearest *confirmed* neighbours:
    ``neighbours`` are ``(distance, record)`` pairs of
    :class:`~src.task_data.task_record.TaskRecord`; only records whose outcome was
    verified count, only those at the smallest distance are read, and each
    facet is their most common known value (ties break on the value). A
    facet stays unknown only when neither source gives it.
    """

    task_class = classify(
        role=role,
        plan_task=plan_task,
        analyst_estimate=analyst_estimate,
        fingerprint=fingerprint,
    )
    if _has_estimate(analyst_estimate):
        return task_class

    confirmed = [
        (float(distance), record)
        for distance, record in neighbours
        if getattr(record, "verify", None) is not None
    ]
    if not confirmed:
        return task_class
    nearest = min(distance for distance, _ in confirmed)
    closest = [record for distance, record in confirmed if distance == nearest]

    filled: dict[str, str] = {}
    for name in CLASS_FACETS_IN_CLASS:
        if getattr(task_class, name) != UNKNOWN:
            continue
        votes = Counter(
            value
            for record in closest
            if (value := _facet(getattr(record.task_class, name))) != UNKNOWN
        )
        if votes:
            top = max(votes.values())
            filled[name] = min(value for value, count in votes.items() if count == top)
    if not filled:
        return task_class
    return task_class.model_copy(
        update={
            **filled,
            "facet_sources": {
                **task_class.facet_sources,
                **dict.fromkeys(filled, FacetSource.DETERMINISTIC),
            },
        }
    )
