"""The read side of the ``llm.models`` registry — one door, and no defaults.

:mod:`src.providers.model_registry` loads and validates the file. This module is
what every other part of the system asks for a model parameter, so that the
parameters keep coming from the one place a human writes them (ENT-008). It
answers four questions and owns no value of its own:

* :meth:`ModelRegistryService.lookup` — the record of ``(provider, model)``;
* :meth:`ModelRegistryService.list_for_role` — the records a role may use;
* :meth:`ModelRegistryService.price_for` — what a record charges at an effort;
* :meth:`ModelRegistryService.max_cost` — the ceiling of one call on it.

A ``(provider, model)`` pair the registry does not carry is **not available
for routing**: :meth:`~ModelRegistryService.lookup` answers ``None`` and
:meth:`~ModelRegistryService.require` raises :class:`ModelNotRoutableError`.
Neither ever substitutes another record, a default price or a default
ceiling — a default here would spend money the human never authorised, and
it would put a model name back into the code, which is exactly what the
registry exists to prevent.

Prices, effort levels and ceilings are read from the record as it stands on
disk *now*, which is why :meth:`~ModelRegistryService.price_for` and
:meth:`~ModelRegistryService.max_cost` take an entry and resolve it again
rather than trusting the copy the caller is holding.

Hot reload. Every call re-reads the registry when the file changed
underneath — the load is cached on the file's identity, size and mtime, so an
unchanged file costs one ``stat`` and a changed one is parsed once. An edit
therefore takes effect in a running process with no code change, no rebuild
and no restart. :attr:`~ModelRegistryService.version` is the configuration
version that edit produces: a fingerprint of the effective registry plus a
revision counter, so a caller that caches anything derived from the registry
can tell "same configuration" from "the human changed it" by comparing two
versions. A reformatted file with the same effective content keeps its
version; a changed price does not.

A file that stopped parsing does not silently keep serving the last good
registry either — the load error propagates, the same way it would at
startup. Half a registry, or a stale one nobody can see, would change which
model a task runs on without anyone saying so.

Derived answers, not new values. The questions the rest of the system used
to answer with constants of its own — "which effort levels exist", "what
does this role run on by default", "what does it escalate to", "how many
rungs are there at all" — are answered here
(:meth:`~ModelRegistryService.effort_levels`,
:meth:`~ModelRegistryService.profile_for`,
:meth:`~ModelRegistryService.strongest_profile_for`,
:meth:`~ModelRegistryService.ladder_for`) by ordering the registry's own
records and effort levels by what they cost. Every one of them is a
*derivation* of the file: this module states no level, no price, no ceiling
and no role of its own, so an answer changes when the human edits the
registry and at no other time.

:func:`registry_service` is how a caller that has only a project path — the
older provider-side code that is being moved off its own constants — reaches
that door without building (and caching) a service of its own.



"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from src.providers.model_registry import (
    ModelRecord,
    ModelRegistry,
    ModelRegistryError,
    PricePerMillion,
    load_registry,
)
from src.tracing import implements, implements_module

implements_module("ENT-008", "MOD-016")


#: The project the registry is read from when a caller names none — the tree
#: this package is installed in, so a process started anywhere still finds the
#: one file a human edits.
_DEFAULT_PROJECT = Path(__file__).resolve().parents[2]

__all__ = [
    "ModelNotRoutableError",
    "ModelProfile",
    "ModelRegistryService",
    "RegistryVersion",
    "registry_service",
]


@dataclass(frozen=True)
@implements("ENT-008")
class ModelProfile:
    """One model, at one of the effort levels its record declares.

    The pair the rest of the system used to spell out as two constants: what
    to call and how hard to think. ``model_id`` is the registry id (what a
    routing policy refers to), ``provider``/``model`` is how the provider is
    actually asked, and ``effort`` is one of the levels *that record*
    declares — never a level named anywhere else.


    """

    model_id: str
    provider: str
    model: str
    effort: str
    #: What this pair costs on the registry's reference call, USD — the
    #: number the rungs are ordered by, and nothing else.
    cost_usd: float
    #: The record's ceiling for ONE call, USD, as the registry states it.
    max_cost_usd: float

    @property
    def key(self) -> str:
        """``"<model id>/<effort>"`` — how a rung is named in the journal."""
        return f"{self.model_id}/{self.effort}"


class ModelNotRoutableError(ModelRegistryError):
    """The registry carries no such record, so nothing may be routed to it.

    Raised instead of returning a default — the absence of a record is a
    statement ("this model is not available for routing"), not a gap for the
    code to fill in.
    """


@dataclass(frozen=True)
class RegistryVersion:
    """Which configuration the service is answering from.

    ``format`` is the file's own ``version:``; ``fingerprint`` is a hash of
    the effective registry (providers and records, not comments or layout);
    ``revision`` counts how often that fingerprint changed since the service
    was created, starting at 1 for the first registry it read. Two versions
    that compare equal mean the same model parameters, so a caller may cache
    against a version and drop the cache when it moves.
    """

    format: int
    revision: int
    fingerprint: str


@implements("ENT-008")
class ModelRegistryService:
    """Reads model parameters out of the ``llm.models`` registry, and nowhere else.

    Built on a project directory (or on the registry file directly). The
    service holds no parameters of its own and keeps no copy a reader could
    go stale on: every method resolves against the registry as it is on disk
    at the moment of the call.


    """

    def __init__(self, project_path: str | Path) -> None:
        self._path = Path(project_path)
        self._registry: ModelRegistry | None = None
        self._version = RegistryVersion(format=0, revision=0, fingerprint="")

    # -- the registry itself ------------------------------------------------

    @property
    def path(self) -> Path:
        """The project directory or registry file this service was built on."""
        return self._path

    def snapshot(self) -> ModelRegistry:
        """The current registry, re-read when the file changed underneath.

        Returns the very same object as the previous call while the file is
        unchanged, so a caller may compare snapshots by identity.

        Raises:
            ModelRegistryNotFoundError: there is no readable registry file.
            ModelRegistrySchemaError: the file no longer describes a usable
                registry. The last good registry is *not* served instead.
        """
        return self._adopt(load_registry(self._path))

    def reload(self) -> ModelRegistry:
        """Re-read and re-validate the file even if it looks unchanged.

        The automatic re-read of :meth:`snapshot` is what makes an edit take
        effect; this is for the caller that must not depend on the file's
        mtime having moved (a restored copy, a same-size overwrite).
        """
        return self._adopt(load_registry(self._path, use_cache=False))

    @property
    def version(self) -> RegistryVersion:
        """The configuration version of the registry as it is right now."""
        self.snapshot()
        return self._version

    # -- reading a model's parameters ---------------------------------------

    @implements("ENT-008", note="raw ids and tier names resolve through one map.")
    def lookup(self, provider: str, model: str) -> ModelRecord | None:
        """The record routing ``(provider, model)``, or ``None``.

        ``None`` means the registry declares no such model, and therefore
        that it is not available for routing. The caller may not pick
        another record instead; :meth:`require` is the same question asked
        where an answer is mandatory.

        Two records may carry the same ``(provider, model)`` with different
        effort levels or ceilings; the first in file order wins, because the
        file's order is the human's statement of preference.
        """

        return self.snapshot().canonical(model, provider=provider)

    def require(self, provider: str, model: str) -> ModelRecord:
        """The record routing ``(provider, model)``.

        Raises:
            ModelNotRoutableError: the registry declares no such model.
        """
        record = self.lookup(provider, model)
        if record is None:
            registry = self.snapshot()
            raise self._not_routable(
                f"{provider.strip()}/{model.strip()}",
                sorted({f"{r.provider}/{r.model}" for r in registry.models}),
                registry,
            )
        return record

    def list_for_role(self, role: str) -> tuple[ModelRecord, ...]:
        """Every record ``role`` may be routed to, in file order.

        Empty means the registry allows this role no model at all — again a
        statement, not a gap: a role with no allowed model is not routed,
        rather than routed to some model the code chose.
        """
        return self.snapshot().for_role(role.strip())

    def entry(self, entry: ModelRecord | str) -> ModelRecord:
        """The record ``entry`` names, as the registry declares it *now*.

        Takes a record or a registry id, and resolves either against the
        current registry: a record the human has since edited is returned
        with its new parameters, and one the human has since removed is no
        longer routable.

        Raises:
            ModelNotRoutableError: the registry no longer declares it.
        """
        model_id = entry.id if isinstance(entry, ModelRecord) else str(entry).strip()
        registry = self.snapshot()
        record = registry.get(model_id)
        if record is None:
            raise self._not_routable(
                f"model {model_id!r}",
                [r.id for r in registry.models],
                registry,
            )
        return record

    def price_for(self, entry: ModelRecord | str, effort: str) -> PricePerMillion:
        """What ``entry`` charges at ``effort``: USD per 1,000,000 tokens.

        The record's declared price scaled by the multiplier its ``efforts``
        maps ``effort`` to — the registry states both, so the two are never
        combined anywhere else.

        Raises:
            ModelNotRoutableError: the registry no longer declares ``entry``.
            ModelRegistryError: the record does not declare ``effort``. An
                undeclared level is not approximated by a neighbouring one.
        """
        record = self.entry(entry)
        multiplier = record.effort_multiplier(effort.strip())
        return PricePerMillion(
            input_per_m=record.price.input_per_m * multiplier,
            output_per_m=record.price.output_per_m * multiplier,
            cache_read_per_m=record.price.cache_read_per_m * multiplier,
            cache_write_per_m=record.price.cache_write_per_m * multiplier,
        )

    def max_cost(self, entry: ModelRecord | str) -> float:
        """The ceiling of ONE call on ``entry``, USD.

        Raises:
            ModelNotRoutableError: the registry no longer declares ``entry``.
        """
        return self.entry(entry).max_cost_usd

    def allows(self, provider: str, model: str, role: str) -> bool:
        """Whether ``role`` may be routed to ``(provider, model)``.

        False both for a role the record's ``allowed_roles`` leaves out and
        for a ``(provider, model)`` the registry does not declare at all: a
        model that is not in the registry is not available to anybody.
        """
        record = self.lookup(provider, model)
        return record is not None and record.allows(role.strip())

    # -- what the registry says a role may run on ---------------------------

    def effort_levels(self) -> tuple[str, ...]:
        """Every effort level the registry declares, cheapest first.

        The union over all records, ordered by the multiplier the records
        give the level (averaged where they disagree) — so "is this level
        stronger than that one" is answered by the file too, not by an
        order some module wrote down.
        """
        weights: dict[str, list[float]] = {}
        for record in self.snapshot().models:
            for level, multiplier in record.efforts.items():
                weights.setdefault(level, []).append(multiplier)
        return tuple(
            sorted(weights, key=lambda level: sum(weights[level]) / len(weights[level]))
        )

    @implements("ENT-008")
    def rungs_for(self, role: str) -> tuple[ModelProfile, ...]:
        """Every model+effort pair ``role`` may be routed to, cheapest first.

        One rung per (record, declared effort level), ordered by what the
        pair costs on the registry's reference call. Records the registry
        does not allow the role contribute nothing, and a role the registry
        allows nothing gets an empty ladder — which is a refusal to route,
        not an invitation to pick something.


        """
        name = role.strip()
        profiles = [
            ModelProfile(
                model_id=record.id,
                provider=record.provider,
                model=record.model,
                effort=level,
                cost_usd=record.reference_cost_usd(level),
                max_cost_usd=record.max_cost_usd,
            )
            for record in self.snapshot().for_role(name)
            for level in record.effort_levels
        ]
        return tuple(sorted(profiles, key=lambda profile: profile.cost_usd))

    @implements("ENT-008")
    def ladder_for(self, role: str) -> tuple[ModelProfile, ...]:
        """The rungs ``role`` climbs, one per model, cheapest first.

        :meth:`rungs_for` thinned to one rung per record — its cheapest
        level — plus the strongest level of the strongest record as the last
        rung, because the top of a ladder is "the most this role may spend",
        which is a level and not only a model. A ladder is therefore as long
        as the registry allows the role and no longer.


        """
        ladder: list[ModelProfile] = []
        seen: set[str] = set()
        for profile in self.rungs_for(role):
            if profile.model_id in seen:
                continue
            seen.add(profile.model_id)
            ladder.append(profile)
        top = self.strongest_profile_for(role)
        if top is not None and (not ladder or ladder[-1].key != top.key):
            ladder.append(top)
        return tuple(ladder)

    def profile_for(self, role: str) -> ModelProfile | None:
        """The cheapest way ``role`` may run — its route when nothing says otherwise.

        ``None`` when the registry allows the role no model at all.
        """
        rungs = self.rungs_for(role)
        return rungs[0] if rungs else None

    def strongest_profile_for(self, role: str) -> ModelProfile | None:
        """The most this role may spend on one call: the dearest rung it has.

        ``None`` when the registry allows the role no model at all.
        """
        rungs = self.rungs_for(role)
        return rungs[-1] if rungs else None

    def supports(self, model_id: str, effort: str) -> bool:
        """Whether the registry declares ``effort`` for the record ``model_id``."""
        record = self.snapshot().get(model_id.strip())
        return record is not None and record.supports_effort(effort.strip())

    # -- internals ----------------------------------------------------------

    def _adopt(self, registry: ModelRegistry) -> ModelRegistry:
        """Take ``registry`` as current, moving the version when it differs."""
        if registry is self._registry:
            return registry
        fingerprint = _fingerprint(registry)
        if fingerprint != self._version.fingerprint:
            self._version = RegistryVersion(
                format=registry.version,
                revision=self._version.revision + 1,
                fingerprint=fingerprint,
            )
        self._registry = registry
        return registry

    def _not_routable(
        self, what: str, known: Iterable[str], registry: ModelRegistry
    ) -> ModelNotRoutableError:
        """The one refusal this service gives, phrased so a human can fix it."""
        candidates = ", ".join(known) or "(the registry declares none)"
        return ModelNotRoutableError(
            f"{what} is not available for routing: the llm.models registry "
            f"{registry.path} declares no such record; declared: {candidates}"
        )


#: One service per project, so the parse cache and the revision counter are
#: shared by every caller of :func:`registry_service` rather than restarted
#: per call site.
_SERVICES: dict[Path, ModelRegistryService] = {}


@implements("ENT-008")
def registry_service(project_path: str | Path | None = None) -> ModelRegistryService:
    """The shared read door onto ``project_path``'s registry.

    ``None`` means the project this package is installed in. The service is
    reused between calls (it re-reads the file by itself when a human edits
    it), so a caller may ask for it as often as it likes.


    """
    path = Path(project_path) if project_path is not None else _DEFAULT_PROJECT
    resolved = path.expanduser().resolve()
    service = _SERVICES.get(resolved)
    if service is None:
        service = ModelRegistryService(resolved)
        _SERVICES[resolved] = service
    return service


def _fingerprint(registry: ModelRegistry) -> str:
    """A short hash of the effective registry — where it lives is not part of it."""
    payload = registry.model_dump_json(exclude={"path"})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@implements("ENT-008", "REQ-010", "REQ-376")
def canonical_model_id(
    raw: str | None,
    project_path: str | Path | None = None,
    *,
    provider: str | None = None,
) -> str | None:
    """The registry id of ``raw`` (any spelling), or ``None`` when unresolved.

    Never raises: a broken or absent registry leaves the model unset.




    """
    # A client that is not a real provider (a test double) may hand over a
    # model that is not a string at all; it names no registry record.
    if not raw or not isinstance(raw, str):
        return None
    try:
        record = (
            registry_service(project_path).snapshot().canonical(raw, provider=provider)
        )
    except (ModelRegistryError, OSError):
        return None
    return None if record is None else record.id
