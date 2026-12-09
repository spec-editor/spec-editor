"""The ``llm.models`` registry — the one file a human edits, read strictly.

The registry (``config/llm.models.yaml``) is the single place where the
prices, the effort levels, the role restrictions and the per-call cost
ceiling of a model are declared. Nothing else in the router declares them,
and — this is the point of the entity — **this module contains no model or
provider name at all**: a name exists for the router only if the registry
file says it exists. An empty registry therefore routes nothing; it never
falls back to something the code happened to know.

The file is machine-read but human-written, so the loader is strict about
what it knows: a missing price, an effort multiplier of zero, a duplicated
record id or a record pointing at a provider the file never declared all fail
the load with a message that names the file, the record and the field. A
registry that half-loads is worse than one that does not load — half of it
would silently change which model a task runs on.

A key the loader does not know is the one exception: it is skipped, not
refused, because the file is read live by whichever build is running and a
newer build's field must not stop an older one (SRC-BUG-303 / SRC-BUG-307 —
two new price fields stopped every provider decision twice). The skipped
keys are logged once each and kept on the loaded registry as
:attr:`ModelRegistry.unknown_fields` (see :mod:`src.config.unknown_fields`);
a typo of a *required* field still fails, as that field is then missing.

Shape::

    version: 1
    providers:              # every provider the records may point at
      <provider-key>: {}    # value reserved for future settings; may be null
    default_provider:       # the provider every role without its own profile
      provider: <provider-key>   # runs inside (SRC-BUG-114); optional here
      model: <the provider's own model id>   # optional
      effort: <level>                        # optional
    models:
      - id: <registry id>   # unique inside this file
        provider: <provider-key>
        model: <the provider's own model id>
        price: {input_per_m: <USD per 1M in>, output_per_m: <USD per 1M out>,
                cache_read_per_m: <USD per 1M cache read>,
                cache_write_per_m: <USD per 1M cache write>}
        efforts: {<level>: <cost multiplier>, ...}
        allowed_roles: [<role>, ...]   # empty/absent = no role (not routable)
        vision: <true|false>           # absent = false, i.e. no vision
        max_cost_usd: <ceiling of ONE call>   # required, > 0

``providers:`` may also be written as a plain list of keys.

``vision:`` is the record's own statement that the model can be given images
(FIE-035). It is a capability, not a price, and it is declared here for the
same reason the prices are: whoever needs an image-capable model asks the
registry for one, and no part of the code recognises a model by its name. A
record that says nothing says ``false``, and a registry in which *no* record
declares vision fails the load with
:class:`ModelRegistryNoVisionError` — a project that cannot run an
image-bearing check at all is a configuration to fix, not a reason to quietly
send such a check to a model without eyes.

``default_provider:`` is the project-wide answer to "which provider does a
role with no ``roles.<role>.llm`` profile of its own run on" — one setting for
every role, read by :mod:`src.providers.role_llm` and overridden by
``llm: default_provider:`` of ``local.yaml``. It is optional *here* because
the machine-local file may be the one that states it; what is not optional is
that one of the two does (SRC-BUG-114).

Loading is cached per file and invalidated by the file's own identity and
mtime/size, so a registry edited between two calls is re-read while an
unchanged one is parsed once — the router asks for the registry on every
routing decision and must not pay for a parse each time.

Accounts and credentials are a different concern and stay where they are
(``local.yaml`` and the installed credential provider): this file holds no
secret, which is why it is committed while the account pool is not.




"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from src.config.unknown_fields import report_unknown_fields, split_unknown_fields
from src.tracing import implements, implements_module

implements_module("ENT-008", "FIE-035", "MOD-016")


#: Where the registry lives, relative to the project root.
REGISTRY_FILE = Path("config") / "llm.models.yaml"

#: Registry file formats this loader understands.
SUPPORTED_VERSIONS = frozenset({1})

#: Keys the registry file may hold; anything else is skipped and reported.
_TOP_LEVEL_KEYS = ("version", "providers", "default_provider", "models")

#: The key ``default_provider`` is written under, here and (nested in ``llm:``)
#: in ``local.yaml`` — named once so both readers and every error message
#: spell it the same way.
DEFAULT_PROVIDER_KEY = "default_provider"

#: The call two records are compared on when one of them has to be called
#: "cheaper" or "stronger" than the other. The mix is a convention — one
#: agent turn reads far more than it writes — and it exists only to put the
#: two rates of a record on one scale; it is never billed and never spent.
REFERENCE_INPUT_TOKENS = 20_000
REFERENCE_OUTPUT_TOKENS = 2_000

__all__ = [
    "DEFAULT_PROVIDER_KEY",
    "REFERENCE_INPUT_TOKENS",
    "REFERENCE_OUTPUT_TOKENS",
    "REGISTRY_FILE",
    "SUPPORTED_VERSIONS",
    "DefaultProvider",
    "ModelRecord",
    "ModelRegistry",
    "ModelRegistryError",
    "ModelRegistryNoVisionError",
    "ModelRegistryNotFoundError",
    "ModelRegistrySchemaError",
    "PricePerMillion",
    "clear_registry_cache",
    "load_registry",
    "parse_default_provider",
    "registry_path",
]


class ModelRegistryError(ValueError):
    """The registry could not be used as written."""


class ModelRegistryNotFoundError(ModelRegistryError):
    """There is no registry file to read — routing has no names at all."""


class ModelRegistrySchemaError(ModelRegistryError):
    """The registry file exists but does not describe a usable registry."""


@implements("FIE-035")
class ModelRegistryNoVisionError(ModelRegistrySchemaError):
    """No record of the registry declares ``vision: true`` (FIE-035).

    A configuration error, said out loud at load time: work that has to look
    at an image has nowhere to run, and the alternative — sending it to a
    record without vision because that is the only thing declared — is the
    silent wrong answer this check exists to prevent.


    """


@implements("ENT-008")
class PricePerMillion(BaseModel):
    """What one model costs, USD per 1,000,000 tokens.

    Input and output rates are required and positive. The cache read and
    cache write rates are optional: a record without them gets 10 % (read) and
    125 % (write) of its input rate, derived once in ``_derive_cache_rates``;
    explicit values are kept. Cache tokens are billed at these rates, never at
    the input rate. A model billed some other way is still amortised into a
    per-token rate here, because this is the only place a rate may be stated.


    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_per_m: float = Field(gt=0.0)
    output_per_m: float = Field(gt=0.0)
    cache_read_per_m: float = Field(gt=0.0)
    cache_write_per_m: float = Field(gt=0.0)

    @model_validator(mode="before")
    @classmethod
    @implements("FIE-036")
    def _derive_cache_rates(cls, data: Any) -> Any:
        """Fill a missing cache rate: read 10 %, write 125 % of input."""
        if not isinstance(data, Mapping):
            return data
        data = dict(data)
        input_rate = data.get("input_per_m")
        if not isinstance(input_rate, (int, float)) or isinstance(input_rate, bool):
            return data
        if data.get("cache_read_per_m") is None:
            data["cache_read_per_m"] = input_rate * 0.10
        if data.get("cache_write_per_m") is None:
            data["cache_write_per_m"] = input_rate * 1.25
        return data

    def cost_usd(
        self,
        input_tokens: float,
        output_tokens: float,
        cache_read_tokens: float = 0.0,
        cache_write_tokens: float = 0.0,
    ) -> float:
        """What a call of that many tokens costs at these rates, USD.

        ``input_tokens`` excludes the cache tokens, which are billed only at
        their own rates.
        """
        return (
            input_tokens * self.input_per_m
            + output_tokens * self.output_per_m
            + cache_read_tokens * self.cache_read_per_m
            + cache_write_tokens * self.cache_write_per_m
        ) / 1_000_000.0


@implements("ENT-008", "FIE-035", "REQ-374")
class ModelRecord(BaseModel):
    """One registry record: a model the router is allowed to choose.

    ``id`` identifies the record inside the registry (it is what a routing
    policy refers to), ``provider`` names one of the providers the file
    declares and ``model`` is that provider's own model id. ``efforts``
    maps every effort level this record may be called at to its cost
    multiplier, in declared order. ``allowed_roles`` empty means no role —
    a record that names no role is routable for nobody (COM-133).
    ``vision`` says whether the model may be given images, and is
    the only statement anywhere about that capability (FIE-035); left out it
    is ``False``, because a capability nobody declared is one nothing may
    rely on. ``max_cost_usd`` is the ceiling of a single call and is
    required: a record without one would leave the ceiling to be invented
    elsewhere, and the registry is the only place a ceiling is stated.



    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    provider: str
    model: str
    price: PricePerMillion
    efforts: dict[str, float]
    allowed_roles: tuple[str, ...] = ()
    #: Whether this model can be given images; absent in the file = no vision.
    vision: bool = False
    max_cost_usd: float = Field(gt=0.0)
    #: The one name this model is shown under; absent = the record ``id``.
    display_name: str
    #: Other spellings (tier aliases) that mean this record.
    aliases: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    @implements("ENT-008")
    def _default_display_name(cls, data: Any) -> Any:
        """Every spelling shares one display name."""
        if isinstance(data, Mapping):
            data = dict(data)
            if data.get("display_name") is None:
                data["display_name"] = data.get("id")
        return data

    @field_validator("id", "provider", "model", "display_name")
    @classmethod
    def _required_name(cls, value: str) -> str:
        """A name is a name: blank is a missing value, not an empty one."""
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("aliases")
    @classmethod
    @implements("ENT-008")
    def _named_aliases(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Tier names are explicit, nonempty registry names."""
        names = tuple(alias.strip() for alias in value)
        if any(not name for name in names):
            raise ValueError("alias must not be empty")
        return tuple(dict.fromkeys(names))

    @field_validator("efforts")
    @classmethod
    def _usable_efforts(cls, value: dict[str, float]) -> dict[str, float]:
        """At least one effort level, each named and each priced above zero."""
        if not value:
            raise ValueError("must list at least one effort level")
        for level, multiplier in value.items():
            if not str(level).strip():
                raise ValueError("effort level must be named")
            if multiplier <= 0.0:
                raise ValueError(
                    f"cost multiplier of effort {level!r} must be greater than 0"
                )
        return {str(level).strip(): float(m) for level, m in value.items()}

    @field_validator("allowed_roles")
    @classmethod
    def _named_roles(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Every restriction names a role, once.

        The router knows no role list of its own — which roles exist is the
        methodology's business — so what is checked here is that a
        restriction is sayable: a blank entry restricts to nothing, and a
        repeated one hides a typo in the list it was meant to join.
        """
        roles: list[str] = []
        for role in value:
            name = role.strip()
            if not name:
                raise ValueError("role must not be empty")
            if name in roles:
                raise ValueError(f"duplicate role {name!r}")
            roles.append(name)
        return tuple(roles)

    @property
    @implements("ENT-008")
    def names(self) -> tuple[str, ...]:
        """Canonical, raw and tier names, including provider qualification."""
        names = (self.id, self.model, *self.aliases)
        return tuple(dict.fromkeys((*names, *(f"{self.provider}/{n}" for n in names))))

    @property
    def effort_levels(self) -> tuple[str, ...]:
        """Every effort level this record may be called at, as declared."""
        return tuple(self.efforts)

    @property
    def cheapest_effort(self) -> str:
        """The declared level with the smallest multiplier (file order breaks ties)."""
        return min(self.efforts, key=lambda level: self.efforts[level])

    @property
    def strongest_effort(self) -> str:
        """The declared level with the largest multiplier (file order breaks ties)."""
        return max(self.efforts, key=lambda level: self.efforts[level])

    @implements("ENT-008")
    def reference_cost_usd(self, effort: str | None = None) -> float:
        """What this record costs on the reference call at ``effort``.

        ``effort`` defaults to :attr:`cheapest_effort`, so the plain call
        answers "what does the cheapest way to use this model cost". The
        number is comparable between records and nothing else: it prices the
        same invented call everywhere (:data:`REFERENCE_INPUT_TOKENS` /
        :data:`REFERENCE_OUTPUT_TOKENS`) and so orders records without
        claiming to predict any real call.


        """
        level = effort if effort is not None else self.cheapest_effort
        base = self.price.cost_usd(REFERENCE_INPUT_TOKENS, REFERENCE_OUTPUT_TOKENS)
        return base * self.effort_multiplier(level)

    def peak_cost_usd(self) -> float:
        """The reference cost at :attr:`strongest_effort` — how strong it gets."""
        return self.reference_cost_usd(self.strongest_effort)

    def allows(self, role: str) -> bool:
        """Whether ``role`` may be routed to this record."""
        return role in self.allowed_roles

    def supports_effort(self, effort: str) -> bool:
        """Whether ``effort`` is one of this record's declared levels."""
        return effort in self.efforts

    def effort_multiplier(self, effort: str) -> float:
        """The cost multiplier of ``effort``.

        Raises:
            ModelRegistryError: ``effort`` is not declared for this record.
                An undeclared level is never approximated by another one —
                that would spend a budget the registry never granted.
        """
        try:
            return self.efforts[effort]
        except KeyError:
            raise ModelRegistryError(
                f"model {self.id!r} has no effort level {effort!r}; "
                f"declared: {', '.join(self.effort_levels)}"
            ) from None


@implements("ENT-008")
class DefaultProvider(BaseModel):
    """The provider every role without a profile of its own runs inside.

    ``provider`` is one of the providers the registry declares and is the
    whole point of the setting: a role with no ``roles.<role>.llm`` entry is
    routed *within* this provider, never to whatever record happens to be
    cheapest across all of them (SRC-BUG-114 — a project on a flat-rate
    subscription had its project manager resolved onto a metered record of
    another provider that nobody chose).

    ``model`` and ``effort`` are optional narrowings of that provider: the
    provider's own model id, and one of the effort levels the record
    declares. Left out, the provider's cheapest record (and its cheapest
    level) for the role is used — the choice by price still happens, but only
    among records of this one provider.


    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    model: str = ""
    effort: str = ""

    @field_validator("provider")
    @classmethod
    def _named_provider(cls, value: str) -> str:
        """A blank provider is a missing setting, not a wildcard."""
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("model", "effort")
    @classmethod
    def _optional_name(cls, value: str) -> str:
        return value.strip()


class ModelRegistry(BaseModel):
    """A loaded, validated ``llm.models`` registry.

    Records keep the order the file wrote them in — the file is the human's
    statement of preference, and every listing below preserves it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    path: Path
    providers: tuple[str, ...]
    models: tuple[ModelRecord, ...]
    #: The project-wide default provider, when this file is where it is
    #: stated; ``None`` means ``local.yaml`` is (see :class:`DefaultProvider`).
    default_provider: DefaultProvider | None = None
    #: Dotted paths of the keys the loader did not know and skipped (e.g.
    #: ``models[0].price.cache_hit_per_m``), in file order; empty when the
    #: file holds none. Each one is also logged once (see
    #: :func:`src.config.unknown_fields.report_unknown_fields`).
    unknown_fields: tuple[str, ...] = ()

    def get(self, model_id: str) -> ModelRecord | None:
        """The record with ``model_id``, or ``None`` when there is none."""
        return next((m for m in self.models if m.id == model_id), None)

    @implements("ENT-008")
    def canonical(
        self, raw: str | None, *, provider: str | None = None
    ) -> ModelRecord | None:
        """The record any spelling of a model names, or ``None``.

        ``raw`` may be the record id, the provider's own model id,
        ``"<provider>/<model>"`` or a declared alias, optionally at an effort;
        ``provider`` scopes names shared by different providers. All map
        to the same record, so a journal event can carry ``record.id``
        instead of whatever the caller held.


        """
        if not raw:
            return None
        raw = raw.strip()
        records = tuple(
            r for r in self.models if provider is None or r.provider == provider.strip()
        )
        # A canonical id takes precedence over another record's raw spelling.
        for record in records:
            if raw == record.id:
                return record
        for record in records:
            if raw in record.names:
                return record
        name, separator, effort = raw.rpartition("/")
        for record in records:
            if separator and name in record.names and record.supports_effort(effort):
                return record
        return None

    def require(self, model_id: str) -> ModelRecord:
        """The record with ``model_id``.

        Raises:
            ModelRegistryError: no record carries that id. A model absent
                from the registry is not routable, full stop.
        """
        record = self.get(model_id)
        if record is None:
            raise ModelRegistryError(
                f"{_where(self.path)}: no model with id {model_id!r}; "
                f"known ids: {', '.join(m.id for m in self.models)}"
            )
        return record

    def for_role(self, role: str) -> tuple[ModelRecord, ...]:
        """Every record ``role`` may be routed to, in registry order."""
        return tuple(m for m in self.models if m.allows(role))

    @implements("FIE-035")
    def vision_models(self, role: str | None = None) -> tuple[ModelRecord, ...]:
        """Every record declaring ``vision: true``, in registry order.

        ``role`` given narrows them to the records that role may be routed
        to. Whoever needs to look at an image asks this question; the answer
        comes from what the records declare and never from a model name.


        """
        records = self.models if role is None else self.for_role(role)
        return tuple(m for m in records if m.vision)

    def has_vision_model(self) -> bool:
        """Whether any record at all declares vision (FIE-035)."""
        return any(m.vision for m in self.models)

    @implements("ENT-008", "COM-473")
    def by_cost(
        self,
        role: str | None = None,
        *,
        strongest_first: bool = False,
        provider: str | None = None,
    ) -> tuple[ModelRecord, ...]:
        """The records allowed for ``role``, ordered by what they cost.

        Ascending by :meth:`ModelRecord.reference_cost_usd` — cheapest way
        to use each model — or, with ``strongest_first``, descending by
        :meth:`ModelRecord.peak_cost_usd`. Price is the registry's only
        statement about a model, so "strongest" here means "costs the most
        when pushed", not a separately declared capability; a record that
        should outrank another says so by being priced above it. Sorting is
        stable, so records that cost the same keep the order the human wrote
        them in.

        ``role`` omitted means every record. ``provider`` given narrows the
        candidates to that provider's records before they are ranked, so a
        cheaper record of another provider never enters the comparison
        (COM-473) — price only ever orders records within the one provider
        the caller allows.



        """
        records = self.models if role is None else self.for_role(role)
        if provider is not None:
            records = tuple(m for m in records if m.provider == provider)
        if strongest_first:
            return tuple(sorted(records, key=lambda m: -m.peak_cost_usd()))
        return tuple(sorted(records, key=lambda m: m.reference_cost_usd()))

    def cheapest(self, role: str | None = None) -> ModelRecord | None:
        """The cheapest record ``role`` may use, or ``None`` when it may use none."""
        ordered = self.by_cost(role)
        return ordered[0] if ordered else None

    def strongest(self, role: str | None = None) -> ModelRecord | None:
        """The strongest record ``role`` may use, or ``None`` when it may use none."""
        ordered = self.by_cost(role, strongest_first=True)
        return ordered[0] if ordered else None

    def declares_provider(self, provider: str) -> bool:
        """Whether ``provider`` is one of the providers this file declares."""
        return provider in self.providers


def registry_path(project_path: str | Path) -> Path:
    """Where ``project_path`` keeps its registry."""
    return Path(project_path) / REGISTRY_FILE


#: Parsed registries, keyed by file, with the file identity they were read
#: at — see :func:`load_registry`.
_CACHE: dict[Path, tuple[tuple[int, int, int], ModelRegistry]] = {}


def load_registry(path: str | Path, *, use_cache: bool = True) -> ModelRegistry:
    """Read and validate the registry at ``path``.

    Args:
        path: the registry file, or a project directory holding one at
            :data:`REGISTRY_FILE`.
        use_cache: when false, re-read and re-validate even if the file has
            not changed since the last load. The fresh result still
            replaces the cached one.

    Returns:
        The validated registry. Repeated loads of an unchanged file return
        the very same (immutable) object; a file whose identity, size or
        mtime changed is parsed again.

    Raises:
        ModelRegistryNotFoundError: there is no readable file at ``path``.
        ModelRegistrySchemaError: the file is not valid YAML, or does not
            describe a usable registry — the message names the file, the
            record and the field.
    """
    file = _resolve(path)
    if not file.is_file():
        raise ModelRegistryNotFoundError(
            f"llm.models registry not found: {file} — create it (see "
            f"{REGISTRY_FILE.as_posix()}); the router has no model names of its own"
        )
    stat = file.stat()
    signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    if use_cache:
        cached = _CACHE.get(file)
        if cached is not None and cached[0] == signature:
            return cached[1]
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ModelRegistryNotFoundError(
            f"llm.models registry unreadable: {file} ({exc.strerror or exc})"
        ) from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ModelRegistrySchemaError(
            f"{_where(file)}: not valid YAML: {exc}"
        ) from exc
    registry = _parse(raw, file)
    _CACHE[file] = (signature, registry)
    return registry


def clear_registry_cache() -> None:
    """Forget every parsed registry; the next load re-reads from disk."""
    _CACHE.clear()


def _resolve(path: str | Path) -> Path:
    """The registry file ``path`` means — itself, or the one it contains."""
    candidate = Path(path)
    return candidate / REGISTRY_FILE if candidate.is_dir() else candidate


def _where(file: Path) -> str:
    """How every message below names the file it is complaining about."""
    return f"invalid llm.models registry {file}"


def _fail(file: Path, problem: str) -> ModelRegistrySchemaError:
    """One load failure, phrased so the human can fix the file from it."""
    return ModelRegistrySchemaError(f"{_where(file)}: {problem}")


def _parse(raw: Any, file: Path) -> ModelRegistry:
    """Validate the YAML of ``file`` into a :class:`ModelRegistry`."""
    if raw is None:
        raise _fail(
            file, "the file is empty; it must declare `providers:` and `models:`"
        )
    if not isinstance(raw, Mapping):
        raise _fail(file, f"the registry must be a mapping, got {_kind(raw)}")
    # A key this loader does not know is skipped and reported, never a load
    # failure: the file is read live by whichever build runs (SRC-BUG-307).
    unknown = [str(key) for key in raw if str(key) not in _TOP_LEVEL_KEYS]
    version = _parse_version(raw, file)
    providers = _parse_providers(raw.get("providers"), file)
    models = _parse_models(raw.get("models"), providers, file, unknown=unknown)
    _require_vision_record(models, file)
    default_provider = _parse_default_provider(
        raw.get(DEFAULT_PROVIDER_KEY), providers, file, unknown=unknown
    )
    return ModelRegistry(
        version=version,
        path=file,
        providers=providers,
        models=models,
        default_provider=default_provider,
        unknown_fields=report_unknown_fields(file, unknown),
    )


def _parse_version(raw: Mapping[str, Any], file: Path) -> int:
    """``version:`` — required, so a later format can be told apart."""
    if "version" not in raw:
        raise _fail(
            file,
            "missing required key `version`; "
            f"supported: {', '.join(str(v) for v in sorted(SUPPORTED_VERSIONS))}",
        )
    version = raw["version"]
    if not isinstance(version, int) or isinstance(version, bool):
        raise _fail(file, f"`version` must be an integer, got {_kind(version)}")
    if version not in SUPPORTED_VERSIONS:
        raise _fail(
            file,
            f"unsupported registry version {version}; "
            f"supported: {', '.join(str(v) for v in sorted(SUPPORTED_VERSIONS))}",
        )
    return version


def _parse_providers(raw: Any, file: Path) -> tuple[str, ...]:
    """``providers:`` — the closed set of providers records may point at."""
    if raw is None:
        raise _fail(file, "missing required key `providers`")
    if isinstance(raw, Mapping):
        names = list(raw.keys())
        for name, options in raw.items():
            if options is not None and not isinstance(options, Mapping):
                raise _fail(
                    file,
                    f"providers.{name}: must be a mapping or empty, "
                    f"got {_kind(options)}",
                )
    elif _is_list(raw):
        names = list(raw)
    else:
        raise _fail(
            file,
            "`providers` must be a mapping or a list of provider keys, "
            f"got {_kind(raw)}",
        )

    declared: list[str] = []
    for index, name in enumerate(names):
        if not isinstance(name, str) or not name.strip():
            raise _fail(
                file, f"providers[{index}]: provider key must be a non-empty string"
            )
        key = name.strip()
        if key in declared:
            raise _fail(file, f"providers: duplicate provider key {key!r}")
        declared.append(key)
    if not declared:
        raise _fail(file, "`providers` declares no provider, so no model is routable")
    return tuple(declared)


def parse_default_provider(
    raw: Any,
    providers: Iterable[str],
    where: str,
    *,
    unknown: list[str] | None = None,
    prefix: str = DEFAULT_PROVIDER_KEY,
) -> DefaultProvider:
    """Validate one ``default_provider`` mapping, wherever it was written.

    Shared by the registry file and by ``llm: default_provider:`` of
    ``local.yaml`` (:mod:`src.providers.role_llm`), so the same mistake is
    refused the same way in both — ``where`` names the file in the message.

    A key the setting does not know is skipped; its dotted path (under
    ``prefix``, the setting's own path in its file) is appended to
    ``unknown`` for the caller to report.

    Raises:
        ModelRegistrySchemaError: not a mapping, a blank provider, or a
            provider ``providers:`` does not declare.
    """
    if not isinstance(raw, Mapping):
        raise ModelRegistrySchemaError(
            f"{where}: `{DEFAULT_PROVIDER_KEY}` must be a mapping "
            "{provider, model?, effort?}, got " + _kind(raw)
        )
    known, skipped = split_unknown_fields(DefaultProvider, dict(raw), prefix)
    if unknown is not None:
        unknown.extend(skipped)
    try:
        setting = DefaultProvider.model_validate(known)
    except ValidationError as exc:
        raise ModelRegistrySchemaError(
            f"{where}: `{DEFAULT_PROVIDER_KEY}`: {_format_errors(exc)}"
        ) from exc
    declared = tuple(providers)
    if declared and setting.provider not in declared:
        raise ModelRegistrySchemaError(
            f"{where}: `{DEFAULT_PROVIDER_KEY}.provider` is "
            f"{setting.provider!r}, which the llm.models registry does not "
            f"declare; declared providers: {', '.join(declared)}"
        )
    return setting


def _parse_default_provider(
    raw: Any,
    providers: tuple[str, ...],
    file: Path,
    *,
    unknown: list[str] | None = None,
) -> DefaultProvider | None:
    """``default_provider:`` — optional here, since ``local.yaml`` may state it."""
    if raw is None:
        return None
    return parse_default_provider(raw, providers, _where(file), unknown=unknown)


def _parse_models(
    raw: Any,
    providers: tuple[str, ...],
    file: Path,
    *,
    unknown: list[str] | None = None,
) -> tuple[ModelRecord, ...]:
    """``models:`` — every record, validated against the declared providers.

    A key a record (or its ``price``) does not know is skipped and its dotted
    path appended to ``unknown``.
    """
    if raw is None:
        raise _fail(file, "missing required key `models`")
    if not _is_list(raw):
        raise _fail(file, f"`models` must be a list of records, got {_kind(raw)}")
    if not raw:
        raise _fail(file, "`models` is empty, so no model is routable")

    records: list[ModelRecord] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        locator = _locator(index, entry)
        if not isinstance(entry, Mapping):
            raise _fail(file, f"{locator}: must be a mapping, got {_kind(entry)}")
        known, skipped = split_unknown_fields(
            ModelRecord, dict(entry), f"models[{index}]"
        )
        if unknown is not None:
            unknown.extend(skipped)
        try:
            record = ModelRecord.model_validate(known)
        except ValidationError as exc:
            raise _fail(file, f"{locator}: {_format_errors(exc)}") from exc
        if record.provider not in providers:
            raise _fail(
                file,
                f"{locator}: unknown provider {record.provider!r}; "
                f"declared providers: {', '.join(providers)}",
            )
        if record.id in seen:
            raise _fail(file, f"{locator}: duplicate model id {record.id!r}")
        seen.add(record.id)
        records.append(record)
    return tuple(records)


def _require_vision_record(models: tuple[ModelRecord, ...], file: Path) -> None:
    """At least one record has to declare ``vision: true`` (FIE-035).

    Raises:
        ModelRegistryNoVisionError: no record declares it — which would leave
            every piece of work that has to look at an image with nowhere to
            run. The message names the file and every record it read, because
            the fix is a ``vision: true`` on one of them.
    """
    if any(record.vision for record in models):
        return
    raise ModelRegistryNoVisionError(
        f"{_where(file)}: no record declares `vision: true`, so no model can "
        f"be given an image; mark the image-capable record(s) with "
        f"`vision: true` — records read: "
        f"{', '.join(record.id for record in models)}"
    )


def _locator(index: int, entry: Any) -> str:
    """How a message points at one record: by position, and by id when it has one."""
    ident = entry.get("id") if isinstance(entry, Mapping) else None
    return (
        f"models[{index}] (id={ident!r})"
        if isinstance(ident, str) and ident.strip()
        else f"models[{index}]"
    )


def _format_errors(exc: ValidationError) -> str:
    """A pydantic failure as one line a human can act on."""
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or 'record'}: {error['msg']}"
        for error in exc.errors()
    )


def _is_list(value: Any) -> bool:
    """Whether ``value`` is a YAML sequence (a string is not one)."""
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _kind(value: Any) -> str:
    """The type name a message quotes back to the human."""
    if value is None:
        return "nothing"
    if isinstance(value, Mapping):
        return "a mapping"
    if _is_list(value) or isinstance(value, Iterable) and not isinstance(value, str):
        return "a list"
    return f"a {type(value).__name__}"
