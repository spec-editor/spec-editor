"""The numbers behind the difficulty estimate — in the policy, not in the code.

:mod:`data.task_difficulty` reads a task's own records and turns five features
into a score and a band (COM-337). *What* each feature weighs and *where* one
band ends and the next begins are not properties of that arithmetic: they are
the project's current opinion about its own tasks, and an opinion that lives in
a constant cannot be revised by evidence without a code change.

So they live in the ``difficulty:`` section of ``delivery/routing.yaml`` — the
same committed, machine-read file the routing rules, the budget guarantees and
the size-calibration thresholds already share, each component strict about its
own section and silent about the others'::

    difficulty:
      thresholds_version: 1
      size_weights: {xs: 0, s: 0, m: 1, l: 2, xl: 3}
      module_weights: [{up_to: 1, weight: 0}, {up_to: 3, weight: 1}]
      module_weight_above: 2
      no_path_weight: 1
      no_tests_weight: 1
      past_failure_weight: 2
      risk_level_weights: {low: 0, medium: 0, high: 1, critical: 2}
      verification_method_weights: {analysis: 0, inspection: 0, demonstration: 1, test: 0}
      min_outcomes: 10
      cheap_outcome_turns_max: 12
      bands:
        - {band: low, max_score: 1, success_floor: 0.9}
        - {band: medium, max_score: 4, success_floor: 0.6}

``thresholds_version`` is the revision of *these numbers*, separate from the
``policy_version`` of the routing rules: it is journalled with every version
the calibrator computes (:func:`data.routing_calibrator.recalibrate_difficulty`)
and is what a rollback names.

There is deliberately **no default here**. A missing or unreadable section
fails the load instead of falling back to a constant, because a constant in
this module would be a second source the policy file could not correct — which
is the one thing the policy exists to prevent.

``success_floor`` is the only number the bands carry that the estimate itself
never reads: it is what the calibrator recomputes the boundaries *against* —
the share of confirmed attempts at a score that must have succeeded for that
score still to count as that band. Nothing here learns anything, reads a
clock, calls a model or writes a file: this module is the schema and the
arithmetic of the section, and the recomputation belongs to the calibrator
that already recomputes the rest of the policy.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.task_data.task_record import DifficultyBand
from src.tracing import implements, implements_module

implements_module('COM-340')


#: Where the policy lives, relative to the project root. This module owns only
#: its ``difficulty:`` section; ``rules``, ``budget`` and ``size_calibration``
#: belong to their own components.
POLICY_FILE = Path("delivery") / "routing.yaml"

#: Policy file formats this loader understands.
SUPPORTED_VERSIONS = frozenset({1})

#: The section of the policy file this module owns.
SECTION = "difficulty"

#: Keys the section may hold; anything else is a typo, not an extension.
_SECTION_KEYS = (
    "thresholds_version",
    "size_weights",
    "module_weights",
    "module_weight_above",
    "no_path_weight",
    "no_tests_weight",
    "past_failure_weight",
    "risk_level_weights",
    "verification_method_weights",
    "min_outcomes",
    "cheap_outcome_turns_max",
    "bands",
)

__all__ = [
    "POLICY_FILE",
    "SECTION",
    "SUPPORTED_VERSIONS",
    "DifficultyBandPolicy",
    "DifficultyPolicy",
    "DifficultyPolicyError",
    "DifficultyPolicySchemaError",
    "ModuleWeight",
    "difficulty_policy_path",
    "difficulty_section",
    "load_difficulty_policy",
    "write_difficulty_policy",
]


class DifficultyPolicyError(ValueError):
    """The difficulty policy could not be used as written."""


class DifficultyPolicySchemaError(DifficultyPolicyError):
    """The policy file does not describe a usable difficulty policy."""


@implements('COM-340')
class ModuleWeight(BaseModel):
    """What a task touching at most ``up_to`` modules adds to the score.

    A step function rather than a factor: the jump from one module to three is
    what costs, not the count itself, and the steps are read in ascending
    ``up_to`` order with :attr:`DifficultyPolicy.module_weight_above` paying
    for everything past the last one.

    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    up_to: int = Field(ge=0)
    weight: int = Field(ge=0)


@implements('COM-340')
class DifficultyBandPolicy(BaseModel):
    """One band, the highest score it holds, and the evidence it claims.

    ``success_floor`` is the share of confirmed attempts at a score that must
    have succeeded for the score to belong to this band. The estimate never
    reads it; the calibrator recomputes ``max_score`` against it.

    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    band: DifficultyBand
    max_score: int = Field(ge=0)
    success_floor: float = Field(gt=0.0, le=1.0)


@implements('COM-340')
class DifficultyPolicy(BaseModel):
    """Every number the pre-start difficulty estimate is computed with.

    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    thresholds_version: int = Field(ge=1)
    size_weights: Mapping[str, int]
    module_weights: tuple[ModuleWeight, ...] = Field(min_length=1)
    module_weight_above: int = Field(ge=0)
    no_path_weight: int = Field(ge=0)
    no_tests_weight: int = Field(ge=0)
    past_failure_weight: int = Field(ge=0)
    #: What each `risk_level` value of a requirement (COM-559) adds to the
    #: score. A level the policy has no opinion about, or no level at all,
    #: weighs nothing — the same rule :meth:`size_weight` follows.
    risk_level_weights: Mapping[str, int]
    #: What each `verification_method` value of a requirement (COM-559) adds
    #: to the score, the same way `risk_level_weights` does.
    verification_method_weights: Mapping[str, int]
    min_outcomes: int = Field(gt=0)
    #: Turns at or below which a *finished* attempt looks like one a cheap rung
    #: could have run — the number the accuracy measure of COM-339 calls an
    #: overestimate by, and the only one of these the estimate itself never
    #: reads. It is here and not in
    #: :mod:`data.difficulty_accuracy` for the reason the rest are: a code
    #: constant would be a second source this file could not correct.
    cheap_outcome_turns_max: int = Field(gt=0)
    bands: tuple[DifficultyBandPolicy, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered_and_open_ended(self) -> DifficultyPolicy:
        """The steps ascend, the bands ascend, and the top band is open-ended.

        The last band's ``max_score`` is a boundary, not a ceiling: anything
        above it is :attr:`~src.task_data.task_record.DifficultyBand.HIGH`, which is
        why ``high`` may not be one of the listed bands — it would claim a
        ceiling it does not have.
        """

        steps = [step.up_to for step in self.module_weights]
        if steps != sorted(set(steps)):
            raise ValueError(
                "module_weights must ascend by `up_to`, each count named once, "
                f"got {steps}"
            )
        boundaries = [band.max_score for band in self.bands]
        if boundaries != sorted(set(boundaries)):
            raise ValueError(
                f"bands must ascend by `max_score`, each named once, got {boundaries}"
            )
        named = [band.band for band in self.bands]
        if len(set(named)) != len(named):
            raise ValueError(f"a band is listed twice: {[b.value for b in named]}")
        if DifficultyBand.HIGH in named:
            raise ValueError(
                f"`{DifficultyBand.HIGH.value}` is everything above the last band "
                f"and must not be listed with a max_score of its own"
            )
        return self

    # ── what the estimate asks it ──

    def size_weight(self, size: str) -> int:
        """What one size costs. A size the policy has no opinion about is 0."""

        return self.size_weights.get(size, 0)

    def risk_level_weight(self, risk_level: str) -> int:
        """What one requirement `risk_level` costs. Unopinionated is 0."""

        return self.risk_level_weights.get(risk_level, 0)

    def verification_method_weight(self, verification_method: str) -> int:
        """What one requirement `verification_method` costs. Unopinionated is 0."""

        return self.verification_method_weights.get(verification_method, 0)

    def module_weight(self, count: int) -> int:
        """What touching ``count`` modules costs, by the steps in order."""

        if count < 0:
            raise DifficultyPolicyError(f"modules do not go negative, got {count}")
        for step in self.module_weights:
            if count <= step.up_to:
                return step.weight
        return self.module_weight_above

    def band_of(self, score: int) -> DifficultyBand:
        """The band a score falls in; above the last boundary it is ``high``."""

        for band in self.bands:
            if score <= band.max_score:
                return band.band
        return DifficultyBand.HIGH

    # ── what the calibrator asks it ──

    def with_boundaries(self, boundaries: Sequence[int]) -> DifficultyPolicy:
        """The same policy at new band boundaries, one revision on.

        ``thresholds_version`` is bumped only when a boundary actually moves:
        a recalibration that lands on the numbers already in force is not a
        new revision and has nothing to explain.
        """

        if len(boundaries) != len(self.bands):
            raise DifficultyPolicyError(
                f"expected one boundary per band ({len(self.bands)}), "
                f"got {len(boundaries)}"
            )
        if list(boundaries) == [band.max_score for band in self.bands]:
            return self
        return self.model_copy(
            update={
                "thresholds_version": self.thresholds_version + 1,
                "bands": tuple(
                    band.model_copy(update={"max_score": boundary})
                    for band, boundary in zip(self.bands, boundaries, strict=True)
                ),
            }
        )


def difficulty_policy_path(project_path: str | Path) -> Path:
    """Where ``project_path`` keeps the policy this section belongs to."""

    return Path(project_path) / POLICY_FILE


def load_difficulty_policy(path: str | Path) -> DifficultyPolicy:
    """Read the ``difficulty:`` section of the routing policy at ``path``.

    Args:
        path: the policy file, or a project directory holding one at
            :data:`POLICY_FILE`.

    Returns:
        The validated policy, with every number taken from the file.

    Raises:
        DifficultyPolicySchemaError: there is no file, no section, or the
            section does not state usable numbers. The message names the file
            and the field, because there is no default to fall back on.
    """

    file = _resolve(path)
    if not file.is_file():
        raise DifficultyPolicySchemaError(
            f"no routing policy at {file}; `{SECTION}` states the weights and "
            f"thresholds of the difficulty estimate and has no default in code"
        )
    try:
        raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DifficultyPolicySchemaError(
            f"routing policy unreadable: {file} ({exc.strerror or exc})"
        ) from exc
    except yaml.YAMLError as exc:
        raise DifficultyPolicySchemaError(
            f"{_where(file)}: not valid YAML: {exc}"
        ) from exc
    return _parse(raw, file)


def difficulty_section(policy: DifficultyPolicy) -> dict[str, Any]:
    """The section as the file states it — keys in the one order below.

    Deterministic: two calls on the same policy produce the same mapping, so
    an accepted version written back to ``delivery/routing.yaml`` is a diff of
    the numbers and of nothing else.
    """

    return {
        "thresholds_version": policy.thresholds_version,
        "size_weights": dict(policy.size_weights),
        "module_weights": [
            {"up_to": step.up_to, "weight": step.weight}
            for step in policy.module_weights
        ],
        "module_weight_above": policy.module_weight_above,
        "no_path_weight": policy.no_path_weight,
        "no_tests_weight": policy.no_tests_weight,
        "past_failure_weight": policy.past_failure_weight,
        "risk_level_weights": dict(policy.risk_level_weights),
        "verification_method_weights": dict(policy.verification_method_weights),
        "min_outcomes": policy.min_outcomes,
        "cheap_outcome_turns_max": policy.cheap_outcome_turns_max,
        "bands": [
            {
                "band": band.band.value,
                "max_score": band.max_score,
                "success_floor": band.success_floor,
            }
            for band in policy.bands
        ],
    }


def write_difficulty_policy(policy: DifficultyPolicy, path: str | Path) -> Path:
    """Replace the ``difficulty:`` section of the file, leaving the rest as is.

    The sections other components own are read first and written back
    untouched, in their existing order: an accepted revision of these
    thresholds may not reset another component's numbers.
    """

    file = _resolve(path)
    document: dict[str, Any] = {}
    if file.is_file():
        loaded = yaml.safe_load(file.read_text(encoding="utf-8"))
        if isinstance(loaded, Mapping):
            document = dict(loaded)
    document[SECTION] = difficulty_section(policy)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        yaml.safe_dump(
            document, sort_keys=False, allow_unicode=True, default_flow_style=False
        ),
        encoding="utf-8",
    )
    return file


def _resolve(path: str | Path) -> Path:
    """The policy file ``path`` means — itself, or the one it contains."""

    candidate = Path(path)
    return candidate / POLICY_FILE if candidate.is_dir() else candidate


def _where(file: Path) -> str:
    """How every message below names the file it is complaining about."""

    return f"invalid routing policy {file}"


def _fail(file: Path, problem: str) -> DifficultyPolicySchemaError:
    """One load failure, phrased so the human can fix the file from it."""

    return DifficultyPolicySchemaError(f"{_where(file)}: {problem}")


def _parse(raw: Any, file: Path) -> DifficultyPolicy:
    """Validate the ``difficulty:`` section of ``file``."""

    if not isinstance(raw, Mapping):
        raise _fail(file, f"the policy must be a mapping, got {_kind(raw)}")
    _check_version(raw, file)
    section = raw.get(SECTION)
    if section is None:
        raise _fail(
            file,
            f"no `{SECTION}` section; it must state "
            f"{', '.join(_SECTION_KEYS)} — these have no default in code",
        )
    if not isinstance(section, Mapping):
        raise _fail(file, f"`{SECTION}` must be a mapping, got {_kind(section)}")
    unknown = [str(key) for key in section if str(key) not in _SECTION_KEYS]
    if unknown:
        raise _fail(
            file,
            f"unknown key(s) under `{SECTION}`: {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(_SECTION_KEYS)}",
        )
    try:
        return DifficultyPolicy.model_validate(dict(section))
    except ValidationError as exc:
        raise _fail(file, f"{SECTION}: {_format_errors(exc)}") from exc


def _check_version(raw: Mapping[str, Any], file: Path) -> None:
    """``version:`` — optional, but a version we cannot read is not ignored."""

    if "version" not in raw:
        return
    version = raw["version"]
    if not isinstance(version, int) or isinstance(version, bool):
        raise _fail(file, f"`version` must be an integer, got {_kind(version)}")
    if version not in SUPPORTED_VERSIONS:
        raise _fail(
            file,
            f"unsupported routing policy version {version}; "
            f"supported: {', '.join(str(v) for v in sorted(SUPPORTED_VERSIONS))}",
        )


def _format_errors(exc: ValidationError) -> str:
    """A pydantic failure as one line a human can act on."""

    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or SECTION}: {error['msg']}"
        for error in exc.errors()
    )


def _kind(value: Any) -> str:
    """The type name a message quotes back to the human."""

    if value is None:
        return "nothing"
    if isinstance(value, Mapping):
        return "a mapping"
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return "a list"
    if isinstance(value, Iterable) and not isinstance(value, str):
        return "a list"
    return f"a {type(value).__name__}"
