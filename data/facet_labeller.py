"""Filling the unknown class facets with a cheap model — as a side operation.

When the deterministic key (:mod:`data.task_class`) comes out incomplete,
the facets it could not derive may be labelled by a model. That labelling
is deliberately the weakest part of the pipeline:

* it runs on a **cheap** model taken from the ``llm.models`` registry
  (ENT-008), chosen by price and separate from the model that will run the
  task;
* it is **cached** by the hash of ``goal + element titles + role``, so the
  same task never pays for the same label twice — a cache hit makes no
  call at all;
* it is **non-blocking**: a timeout, an unavailable provider or a
  malformed answer leaves the facet unknown and the task starts anyway, on
  the smoothed statistics of a higher level;
* every facet it does fill is tagged
  :attr:`~data.task_record.FacetSource.LLM` in the record, so statistics
  never quietly average an analyst's estimate with a model's guess.

The call itself is injected (:data:`FacetLabelFn`) rather than made here:
this module owns when to call, which model to call and what to do when the
call does not come back, not how to talk to a provider. The callee is told
the deadline through :attr:`FacetLabelRequest.timeout_s` and is expected to
raise — ``TimeoutError`` or anything else — rather than hang.

@implements REQ-018
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from math import inf
from typing import Any

from pydantic import BaseModel, ConfigDict

from data.task_class import CLASS_FACETS_IN_CLASS, unknown_facets
from data.task_record import UNKNOWN, FacetSource, TaskClass

#: An entry of the model registry (COM-639), which a plugin provides. The core
#: labeller only reads an entry's attributes and never imports the plugin.
#: @implements COM-609
ModelRegistryEntry = Any

_logger = logging.getLogger(__name__)

#: Registry role a model must allow to be usable for labelling. Labelling is
#: not the task, so it is routed as its own role rather than the task's.
AUXILIARY_ROLE = "auxiliary"

#: How long the labelling call may take before the facets stay unknown.
DEFAULT_TIMEOUT_S = 20.0

__all__ = [
    "AUXILIARY_ROLE",
    "DEFAULT_TIMEOUT_S",
    "FacetLabelFn",
    "FacetLabelRequest",
    "FacetLabeller",
    "cheapest_model",
    "facet_cache_key",
]


def facet_cache_key(goal: str, element_titles: Sequence[str], role: str) -> str:
    """The cache key of one labelling call: a hash of goal, titles and role.

    Whitespace is normalised so that a reflowed goal is still the same
    input, and the three parts are separated by a character that cannot
    occur in them, so no concatenation can collide with another.
    """

    parts = [
        " ".join(role.split()).lower(),
        " ".join(goal.split()),
        *(" ".join(title.split()) for title in element_titles),
    ]
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


def _price(entry: ModelRegistryEntry) -> float:
    """The registry price of ``entry``, as one comparable number.

    Prices are per token, input plus output. An entry that declares no
    price is treated as infinitely expensive rather than free — a missing
    price must never win the "cheapest model" comparison.
    """

    price = getattr(entry, "price", None)
    if not isinstance(price, Mapping):
        return inf
    total = 0.0
    seen = False
    for field in ("input", "output"):
        value = price.get(field)
        if isinstance(value, int | float) and not isinstance(value, bool):
            total += float(value)
            seen = True
    return total if seen else inf


def cheapest_model(
    entries: Sequence[ModelRegistryEntry], *, role: str = AUXILIARY_ROLE
) -> ModelRegistryEntry | None:
    """The cheapest registry entry ``role`` is allowed to use, or ``None``.

    Ties break on the account id and then the model name, so the choice
    does not depend on the order the registry happened to be written in.
    """

    allowed = [entry for entry in entries if entry.allows(role)]
    if not allowed:
        return None
    return min(allowed, key=lambda e: (_price(e), e.account_id, e.model))


class FacetLabelRequest(BaseModel):
    """Everything the injected call needs, and nothing it may decide itself."""

    model_config = ConfigDict(extra="forbid")

    entry: ModelRegistryEntry
    role: str
    goal: str
    element_titles: list[str]
    missing: list[str]
    timeout_s: float


#: The injected call. Returns a mapping of facet name to value; may raise —
#: :class:`FacetLabeller` treats any exception as "no labels this time".
FacetLabelFn = Callable[[FacetLabelRequest], Mapping[str, str]]


class FacetLabeller:
    """Labels the unknown facets of a class, at most once per distinct input.

    ``cache`` maps :func:`facet_cache_key` to the labels a call returned; a
    caller that wants the cache to outlive the process passes its own
    mapping. Only successful calls are cached — a timeout is not a result,
    and retrying a task later should be allowed to succeed.
    """

    def __init__(
        self,
        *,
        models: Sequence[ModelRegistryEntry],
        label_fn: FacetLabelFn,
        cache: MutableMapping[str, Mapping[str, str]] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        role: str = AUXILIARY_ROLE,
    ) -> None:
        self._models = list(models)
        self._label_fn = label_fn
        self._cache: MutableMapping[str, Mapping[str, str]] = (
            {} if cache is None else cache
        )
        self._timeout_s = timeout_s
        self._auxiliary_role = role
        self._calls = 0

    @property
    def calls(self) -> int:
        """How many times the injected call was actually made."""

        return self._calls

    def label(
        self,
        task_class: TaskClass,
        *,
        role: str,
        goal: str,
        element_titles: Sequence[str] = (),
    ) -> TaskClass:
        """``task_class`` with its unknown facets filled in where possible.

        Never raises and never mutates its argument: on any failure the
        original class comes back unchanged, still unknown, and the task
        starts on it.
        """

        missing = [
            facet
            for facet in unknown_facets(role, task_class)
            if facet in CLASS_FACETS_IN_CLASS
        ]
        if not missing:
            return task_class

        entry = cheapest_model(self._models, role=self._auxiliary_role)
        if entry is None:
            _logger.debug("No auxiliary model in the registry; facets stay unknown.")
            return task_class

        titles = list(element_titles)
        cache_key = facet_cache_key(goal, titles, role)
        labels = self._cache.get(cache_key)
        if labels is None:
            request = FacetLabelRequest(
                entry=entry,
                role=role,
                goal=goal,
                element_titles=titles,
                missing=missing,
                timeout_s=self._timeout_s,
            )
            self._calls += 1
            try:
                labels = self._label_fn(request)
            except Exception:
                _logger.debug(
                    "Facet labelling for role %s did not come back; "
                    "facets %s stay unknown.",
                    role,
                    ", ".join(missing),
                    exc_info=True,
                )
                return task_class
            if not isinstance(labels, Mapping):
                return task_class
            self._cache[cache_key] = dict(labels)

        return _apply_labels(task_class, missing, labels)


def _apply_labels(
    task_class: TaskClass, missing: Sequence[str], labels: Mapping[str, str]
) -> TaskClass:
    """A copy of ``task_class`` with the labelled facets set and tagged."""

    updates: dict[str, str] = {}
    sources = dict(task_class.facet_sources)
    for facet in missing:
        value = labels.get(facet)
        text = " ".join(str(value).split()).lower() if value is not None else ""
        if not text or text == UNKNOWN:
            continue
        updates[facet] = text
        sources[facet] = FacetSource.LLM
    if not updates:
        return task_class
    return task_class.model_copy(update={**updates, "facet_sources": sources})
