"""ENT-006: the ``estimate`` block every RequirementChange of an AnalysisDoc carries.

An analysis result that says *what* to build but not *how much of it* is not a
finished analysis: the delivery manager then has to guess the size of a task,
which modules it touches and whether it is risky, from prose. SRC-BUG-042 is
what that costs. This module is the missing declaration — the schema of the
estimate block, and the deterministic checks that stand in front of applying a
RequirementChange.

The block is four fields and nothing else::

    estimate:
      size: S | M            # FIE-023 — L is forbidden: split the requirement
      novelty: edit | new    # FIE-025 — edits an element, or creates one
      modules: [MOD-…/COM-…] # FIE-024 — exactly the links to the Modules aspect
      risk: low | high       # FIE-026

Three properties the rest of the engine relies on:

* **Mandatory, for create and for edit alike.** A RequirementChange with no
  block, or with any one of the four fields absent, is rejected by
  :func:`validate_estimate` with a message that names the absent field —
  :class:`EstimateError` carries that field in :attr:`EstimateError.field` so a
  caller can act on it without parsing prose.
* **Stored in the requirement, not beside it.** The estimate is not a separate
  object with its own lifecycle: it is persisted in the element's own
  frontmatter under :data:`ESTIMATE_KEY`, next to the acceptance criteria under
  :data:`ACCEPTANCE_KEY` — together they are the element's «how we will know it is
  done» section (:data:`DONE_SECTION_KEYS`), so the estimate is rendered
  and read back with the element and survives as a description of the scope of
  the behaviour once the requirement is implemented.
* **Deterministic, at apply time.** No LLM is asked and nothing is checked
  after the fact: every rule below is a pure function of the change being
  applied, and it runs before the element is written —
  ``src.agents.tools.write_element_tool`` is where a RequirementChange is
  applied. :func:`is_requirement_change` identifies source-traced requirements;
  the writer checks whether their content, title, acceptance or estimate changes.

:data:`ESTIMATE_ATTRIBUTE` is how the block enters the methodology schema:
:func:`declare_estimate` attaches it to every requirement element type of a
loaded methodology (``src.config.methodology.load_methodology``), so the
estimate is a methodology-declared attribute of the element rather than a
stowaway key — the aspects that hold no requirements
(:data:`NON_REQUIREMENT_ASPECTS`: the immutable sources, the code-trace
implementation aspect and the Modules decomposition a requirement points *at*)
are left alone.


"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.config.methodology import AttributeDef, Methodology
from src.methodology.module_linkage import MODULE_ID_RE
from src.tracing import implements, implements_module

implements_module("ENT-006")


#: Frontmatter key the estimate block is persisted under, inside the
#: requirement element itself (ENT-006).
ESTIMATE_KEY = "estimate"
#: Frontmatter key the acceptance criteria are persisted under. The estimate
#: sits next to it.
ACCEPTANCE_KEY = "acceptance"
#: The element's «how we will know it is done» section: the acceptance criteria
#: and the estimate of the behaviour they describe, in that order.
DONE_SECTION_KEYS: tuple[str, ...] = (ACCEPTANCE_KEY, ESTIMATE_KEY)
#: Title of that section, as the methodology names it.
DONE_SECTION_TITLE = "how we will know it is done"

#: The four fields of the block, in declaration order. All four are required.
REQUIRED_FIELDS: tuple[str, ...] = ("size", "novelty", "modules", "risk")

#: Aspects whose elements are not requirements and therefore carry no
#: estimate: ``sources`` (immutable originals), ``implementation`` (the trace
#: to code) and ``modules`` (the decomposition ``estimate.modules`` points at).
NON_REQUIREMENT_ASPECTS: frozenset[str] = frozenset(
    {"sources", "implementation", "modules"}
)

#: Prefix of a source element's id: a requirement traced to one is the result
#: of an analysis, which is what ENT-006 governs.
SOURCE_ID_PREFIX = "SRC-"


@implements("FIE-023")
class EstimateSize(StrEnum):
    """``estimate.size`` — how much behaviour the requirement is.

    Two values only: ``L`` is deliberately absent, because a requirement that
    would be large is a requirement that has to be split into ``S``/``M``
    children instead of handed over whole.


    """

    S = "S"
    M = "M"


@implements("FIE-025")
class EstimateNovelty(StrEnum):
    """``estimate.novelty`` — whether the change creates or edits an element."""

    EDIT = "edit"
    NEW = "new"


@implements("FIE-026")
class EstimateRisk(StrEnum):
    """``estimate.risk`` — whether the change is user-visible or spans modules."""

    LOW = "low"
    HIGH = "high"


#: Forbidden ``size`` value, kept as a name so the rejection can explain it
#: rather than only list what is allowed (FIE-023).
FORBIDDEN_SIZE = "L"

#: Above this many acceptance criteria a requirement may be ``M``; at or below
#: it, ``S`` is the only consistent size (FIE-023).
MAX_CRITERIA_FOR_SMALL = 2


class EstimateError(ValueError):
    """A RequirementChange rejected by the estimate rules.

    :attr:`field` names the offending field of the block — ``"estimate"``
    itself when the whole block is absent — so the caller reports *which*
    field, deterministically, instead of matching on the message.
    """

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        super().__init__(message)


@implements("ENT-006")
class RequirementEstimate(BaseModel):
    """The validated block, as it is persisted in the requirement element."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    size: EstimateSize
    novelty: EstimateNovelty
    modules: tuple[str, ...]
    risk: EstimateRisk

    def as_frontmatter(self) -> dict[str, Any]:
        """The block as it goes into the element's frontmatter, next to the
        acceptance criteria (ENT-006).
        """
        return {
            "size": self.size.value,
            "novelty": self.novelty.value,
            "modules": list(self.modules),
            "risk": self.risk.value,
        }


def _require_block(raw: Any) -> Mapping[str, Any]:
    """The block itself must be there, on a create as much as on an edit."""
    if raw is None:
        raise EstimateError(
            ESTIMATE_KEY,
            f"estimate: the block is required for every RequirementChange "
            f"(create and edit alike); missing field: {ESTIMATE_KEY} "
            f"({', '.join(REQUIRED_FIELDS)})",
        )
    if not isinstance(raw, Mapping):
        raise EstimateError(
            ESTIMATE_KEY,
            f"estimate: the block must be a mapping of "
            f"{', '.join(REQUIRED_FIELDS)}, got {type(raw).__name__}",
        )
    return raw


def _require_fields(block: Mapping[str, Any]) -> None:
    """Every one of the four fields, named one by one when absent."""
    for name in REQUIRED_FIELDS:
        value = block.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise EstimateError(
                name,
                f"estimate.{name}: required field is missing — the estimate "
                f"block must carry all of {', '.join(REQUIRED_FIELDS)}",
            )


@implements("FIE-023")
def _parse_size(value: Any, criteria_count: int | None) -> EstimateSize:
    """``size`` ∈ {S, M}, and consistent with the number of criteria."""
    text = str(value).strip()
    if text.upper() == FORBIDDEN_SIZE:
        raise EstimateError(
            "size",
            "estimate.size: 'L' is not allowed — split the requirement into "
            "child requirements, each with its own S/M estimate",
        )
    try:
        size = EstimateSize(text.upper())
    except ValueError:
        raise EstimateError(
            "size",
            f"estimate.size: {text!r} is not one of {[m.value for m in EstimateSize]}",
        ) from None
    if (
        criteria_count is not None
        and size is EstimateSize.M
        and criteria_count <= MAX_CRITERIA_FOR_SMALL
    ):
        raise EstimateError(
            "size",
            f"estimate.size: 'M' needs more than {MAX_CRITERIA_FOR_SMALL} "
            f"acceptance criteria, the requirement has {criteria_count} — "
            f"use 'S' or add criteria",
        )
    return size


@implements("FIE-025")
def _parse_novelty(value: Any, is_edit: bool | None) -> EstimateNovelty:
    """``novelty`` ∈ {edit, new}, and matching what the change actually does."""
    text = str(value).strip().lower()
    try:
        novelty = EstimateNovelty(text)
    except ValueError:
        raise EstimateError(
            "novelty",
            f"estimate.novelty: {text!r} is not one of "
            f"{[m.value for m in EstimateNovelty]}",
        ) from None
    if is_edit is not None:
        expected = EstimateNovelty.EDIT if is_edit else EstimateNovelty.NEW
        if novelty is not expected:
            does = "edits an existing" if is_edit else "creates a new"
            raise EstimateError(
                "novelty",
                f"estimate.novelty: the change {does} element, so novelty "
                f"must be {expected.value!r}, not {novelty.value!r}",
            )
    return novelty


@implements("FIE-026")
def _parse_risk(value: Any) -> EstimateRisk:
    """``risk`` ∈ {low, high}."""
    text = str(value).strip().lower()
    try:
        return EstimateRisk(text)
    except ValueError:
        raise EstimateError(
            "risk",
            f"estimate.risk: {text!r} is not one of {[m.value for m in EstimateRisk]}",
        ) from None


@implements("FIE-024", "COM-512", "REQ-015")
def _parse_modules(
    value: Any,
    known_ids: Iterable[str] | None,
) -> tuple[str, ...]:
    """``modules`` — the analyst's declaration of the Modules-aspect ids the
    change touches, checked for existence only (COM-512): empty is accepted,
    and each id must belong to the Modules aspect and either already exist in
    the project or be created in the same AnalysisDoc.




    """
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise EstimateError(
            "modules",
            f"estimate.modules: must be a list of MOD-*/COM-* ids, got "
            f"{type(value).__name__}",
        )
    ids = tuple(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))
    if not ids:
        # owner decision 2026-09-29 12:25 (SRC-BUG-175): the list may be empty --
        # a requirement's minimal links are its decomposition and cross-aspect
        # links; module links may appear later, especially for a new system.
        return ids
    known = set(known_ids) if known_ids is not None else None
    malformed = sorted(
        i
        for i in ids
        if not MODULE_ID_RE.match(i)
        and not (known is not None and i.isdigit() and i in known)
    )
    if malformed:
        raise EstimateError(
            "modules",
            f"estimate.modules: {malformed} are not Modules-aspect ids "
            f"(expected MOD-* or COM-*)",
        )
    if known is not None:
        unknown = sorted(i for i in ids if i not in known)
        if unknown:
            raise EstimateError(
                "modules",
                f"estimate.modules: {unknown} do not exist in the project — "
                f"create the module/component before referencing it",
            )
    return ids


@implements("ENT-006", "COM-512", "COM-513")
def validate_estimate(
    raw: Any,
    *,
    criteria_count: int | None = None,
    is_edit: bool | None = None,
    known_module_ids: Iterable[str] | None = None,
) -> RequirementEstimate:
    """The estimate of one RequirementChange, or :class:`EstimateError`.

    ``raw`` is the block as the AnalysisDoc carries it. The keyword arguments
    are the context the cross-field rules need; each is optional and the rule
    that needs it is skipped when it is not supplied, so a caller that only
    has the block still gets the presence and value checks:

    * ``criteria_count`` — how many acceptance criteria the requirement will
      have once this AnalysisDoc is applied, including any the document
      itself sets (FIE-023, COM-513);
    * ``is_edit`` — whether the change edits an existing element (FIE-025);
    * ``known_module_ids`` — the Modules-aspect ids that exist in the
      project or are created in the same document; ``estimate.modules`` is
      checked against them for existence only, not against the
      requirement's links (FIE-024, COM-512).

    Deterministic: same inputs, same verdict, same message.




    """
    block = _require_block(raw)
    unknown = sorted(k for k in block if k not in REQUIRED_FIELDS)
    if unknown:
        raise EstimateError(
            ESTIMATE_KEY,
            f"estimate: unknown field(s) {unknown} — the block is exactly "
            f"{', '.join(REQUIRED_FIELDS)}",
        )
    _require_fields(block)
    return RequirementEstimate(
        size=_parse_size(block["size"], criteria_count),
        novelty=_parse_novelty(block["novelty"], is_edit),
        modules=_parse_modules(block["modules"], known_module_ids),
        risk=_parse_risk(block["risk"]),
    )


def read_estimate(attributes: Mapping[str, Any] | None) -> RequirementEstimate | None:
    """The estimate stored in a requirement element, or ``None`` if it has
    none — the read-back half of persisting the block inside the element.
    """
    if not attributes:
        return None
    raw = attributes.get(ESTIMATE_KEY)
    if raw is None:
        return None
    return validate_estimate(raw)


def carries_estimate(aspect: str) -> bool:
    """Whether elements of ``aspect`` are requirements and so must carry an
    estimate (ENT-006).
    """
    return aspect not in NON_REQUIREMENT_ASPECTS


@implements("ENT-006")
def is_requirement_change(aspect: str, derived_from: Iterable[str] | None) -> bool:
    """Whether an element is a source-traced requirement from an analysis.

    Two conditions, both read off the change itself: the element is a
    requirement (:func:`carries_estimate`) and it is traced to a source
    element (``SRC-*``) — which is what an analysis produces and what nothing
    else does. A write with no source trace is not the result of an analysis
    (a module of the decomposition, a code artifact, an element a migration
    or a fixture puts in place), and ENT-006 governs analysis results.
    The writer requires an estimate only on creation or when the content,
    title, acceptance or estimate changes (COM-2099).


    """
    if not carries_estimate(aspect):
        return False
    return any(str(ref).startswith(SOURCE_ID_PREFIX) for ref in derived_from or ())


#: The estimate block as the methodology declares it on a requirement element
#: type — an object attribute, so it round-trips through the element's
#: frontmatter next to the acceptance criteria.
ESTIMATE_ATTRIBUTE = AttributeDef(
    name=ESTIMATE_KEY,
    type="object",
    title=(
        "Requirement assessment (mandatory): size (S|M), novelty (edit|new), "
        "modules ([MOD-*/COM-*]), risk (low|high) — part of the section "
        f"«{DONE_SECTION_TITLE}» next to the acceptance criteria"
    ),
)


@implements("ENT-006")
def declare_estimate(methodology: Methodology) -> Methodology:
    """Declare :data:`ESTIMATE_ATTRIBUTE` on every requirement element type of
    ``methodology``, in place.

    This is what puts the block into the methodology schema the engine applies
    a RequirementChange against: without it the attribute would be an unknown
    key and the element could not carry its own estimate. Idempotent, and a
    methodology that already declares ``estimate`` by hand keeps its own
    declaration.


    """
    for aspect in methodology.aspects:
        if not carries_estimate(aspect.name):
            continue
        for element_type in aspect.element_types:
            if any(attr.name == ESTIMATE_KEY for attr in element_type.attributes):
                continue
            element_type.attributes = [*element_type.attributes, ESTIMATE_ATTRIBUTE]
    return methodology
