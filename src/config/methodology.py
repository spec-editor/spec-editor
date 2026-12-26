"""Loading and validation of methodology (methodology.yaml)."""

from src.native_policy import source_policy as _native_source_policy
from src.tracing import implements


def _native_journal_iter(reader, **filters):
    from src.journal.native_streams import iter_events

    return iter_events(reader, **filters)


import copy
import logging
from collections.abc import Iterable, Mapping
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from src.config.unknown_fields import report_unknown_fields, split_unknown_fields

logger = logging.getLogger(__name__)

#: Top-level sections of ``methodology.yaml`` that other loaders read from the
#: same file (the channel registry, the implementation patterns); this schema
#: does not declare them, but they are not unknown, so they are not reported.
SECTIONS_READ_ELSEWHERE: frozenset[str] = frozenset({"channels", "implementation"})

# Core Element/frontmatter fields an ``AttributeDef.name`` must not shadow —
# mirrors ``src.storage.parser._FRONTMATTER_FIELDS``. Duplicated (not
# imported) to avoid a circular import: src.storage.parser already imports
# Methodology from this module. Keep the two lists in sync by hand.
_CORE_ELEMENT_FIELDS: frozenset[str] = frozenset(
    {
        "aspect",
        "element_type",
        "id",
        "title",
        "status",
        "parent",
        "children",
        "relationships",
        "tags",
        "provenance",
        "derived_from",
        "covered_by",
        "implementation_architect",
    }
)


class AttributeDef(BaseModel):
    """Definition of an additional element attribute."""

    name: str
    type: str = "string"  # "string", "number", "boolean", "object", "list"
    title: str
    when_absent: str | None = Field(
        default=None,
        description=(
            "REQ-488: stated meaning of this attribute when absent from an "
            "element, taken from the element's facts. Required for every host "
            "attribute read by pool placement (PLACEMENT_ATTRIBUTES)."
        ),
    )
    required: bool = Field(
        default=False,
        description=(
            "REQ-086: run_validate reports an element of the type that lacks "
            "this attribute, or whose value is outside ``values``, as an error."
        ),
    )
    values: list[str] | None = Field(
        default=None,
        description=(
            "Allowed values for this attribute, or None for no restriction "
            "(COM-559). run_validate reports a value outside this list as a "
            "defect naming the element and the attribute."
        ),
    )


@implements("COM-845", note="relationship types declared on the element type")
class ElementTypeDef(BaseModel):
    """Definition of an element type within an aspect.

    ``parent`` is optional and has three possible states, only two of
    which are distinguishable by value alone:

    - absent from the YAML entirely -> "undeclared" (value ``None``,
      *not* in ``model_fields_set``). The aspect's hierarchy falls back
      to the legacy declaration-order heuristic (see ``get_hierarchy``).
    - ``parent: null`` in the YAML -> explicitly declared as a *root*
      type (value ``None``, but present in ``model_fields_set``).
    - ``parent: <type name>`` -> explicitly declared child of that type.

    Distinguishing "explicit root" from "undeclared" requires more than
    the field's value (both are ``None``), so this uses Pydantic v2's
    ``model_fields_set`` — the set of field names that were actually
    present in the input mapping at validation time — via
    ``has_declared_parent()`` below, rather than a sentinel value.
    """

    name: str
    title: str
    parent: str | None = Field(default=None)
    attributes: list[AttributeDef] = Field(default_factory=list)

    # itself (e.g. source.depends_on); AspectDef folds them into its own
    # relationship_types so every consumer sees them.
    relationship_types: list["RelationshipTypeDef"] = Field(default_factory=list)

    def has_declared_parent(self) -> bool:
        """True if `parent:` was explicitly present for this element type.

        True for both ``parent: null`` (explicit root) and
        ``parent: <type>`` (explicit child) — false only when the
        ``parent`` key was absent altogether (undeclared).
        """
        return "parent" in self.model_fields_set


@implements("FIE-011", "COM-3048", "COM-3048.declare_required_cross_aspect_links")
class RelationshipTypeDef(BaseModel):
    """Definition of a relationship type between elements."""

    name: str
    title: str
    source_aspects: list[str] = Field(
        description="Aspects from which the relationship can originate",
    )
    target_aspects: list[str] = Field(
        description="Aspects to which the relationship can lead",
    )
    cardinality: str = Field(
        default="many-to-many",
        description="1-to-1, 1-to-many, many-to-many",
    )
    required: bool = Field(
        default=False,
        description=(
            "REQ-015: whether an element of ``source_aspects`` must carry at "
            "least one relationship of this type before an AnalysisDoc "
            "change to it is accepted. False (the default) means the "
            "methodology does not mandate this link."
        ),
    )
    accepts_code_binding: bool = Field(
        default=False,
        description=(
            "COM-3048 / REQ-015: whether an @implements code binding "
            "(src/code_index/bindings.py) is accepted in place of an "
            "explicit relationship of this type when code is the natural "
            "target for the source aspect."
        ),
    )


ElementTypeDef.model_rebuild()


class VisualEmbedDef(BaseModel):
    """Child elements drawn inside a node (``child`` type, ``rows`` attributes)."""

    child: str
    rows: list[str] = Field(default_factory=list)


class VisualEdgeDef(BaseModel):
    """Relationship ``rel`` drawn as an edge, optionally labelled by an attribute."""

    rel: str
    label: str | None = None


@implements("COM-1104", "COM-1107", note="lanes collapse above this many participants")
class VisualGraphDef(BaseModel):
    """How an aspect is drawn as a graph."""

    nodes: list[str] = Field(default_factory=list)
    embed: VisualEmbedDef | None = None
    edges: list[VisualEdgeDef] = Field(default_factory=list)
    flow: str | None = None
    lanes: str | None = None

    max_lanes: int | None = None
    layout: str | None = None


@implements("COM-1104")
class VisualDef(BaseModel):
    """Optional visual hints of an aspect."""

    graph: VisualGraphDef | None = None


@implements("FIE-015", "FIE-016", "COM-1104")
class AspectDef(BaseModel):
    """Definition of an aspect in the methodology."""

    name: str
    title: str
    description: str = ""
    default_diagram: str | None = None

    element_types: list[ElementTypeDef] = Field(default_factory=list)

    relationship_types: list[RelationshipTypeDef] = Field(default_factory=list)

    visual: VisualDef | None = None

    @model_validator(mode="after")
    @implements("COM-845", note="add element-type-level relationship types")
    def _fold_element_type_relationships(self) -> "AspectDef":
        """
        to the aspect's list (by name, first declaration wins)."""
        names = {rt.name for rt in self.relationship_types}
        for et in self.element_types:
            for rt in et.relationship_types:
                if rt.name not in names:
                    self.relationship_types.append(rt)
                    names.add(rt.name)
        return self


@implements("COM-110")
class RoleDef(BaseModel):
    """Definition of an agent role declared by the methodology.

    Roles connect the methodology's domain vocabulary (``aspects``) to the
    agent registry (``src/agents/registry.py``'s ``RoleSpec`` mirrors this
    shape, tagged with a ``source``). ``skills`` name entries from
    the ``SKILL.md`` catalogs (``data/skills/``, ``<project>/skills/``) —
    resolved at runtime, and a name not (yet) defined there is *not* an
    error here (a catalog may define it later, or a project may add it); see
    ``Methodology._validate_roles`` below for what IS validated (role name
    uniqueness and that every ``aspects`` entry names an aspect of this
    same methodology). ``restricted_tools`` is COM-110's separate
    methodology-restriction layer, applied on top of a composed role's
    resolved permissions rather than folded into how they're derived.


    """

    name: str
    title: str
    description: str = ""
    skills: list[str] = Field(default_factory=list)
    aspects: list[str] = Field(default_factory=list)
    llm_profile: str | None = None
    analysis: bool = Field(
        default=False,
        description=("Participates in the analytical supervisor's rounds."),
    )
    tools: list[str] = Field(default_factory=list)
    restricted_tools: list[str] | None = Field(
        default=None,
        description=(
            "COM-110's methodology-restriction layer: applied after a "
            "composed role's own permissions are resolved "
            "(src.delegation.role_permissions.effective_permissions), it "
            "narrows the role's resolved tools to at most this list and "
            "never adds one. `None` (absent from the YAML) means this "
            "methodology declares no restriction for the role and its "
            "resolved permissions pass through unchanged."
        ),
    )


# ------------------------------------------------------------------
# Requirement-form checks — parameters declared by the methodology
# ------------------------------------------------------------------


def qualified_type(aspect: str, element_type: str) -> str:
    """The ``aspect.element_type`` name the methodology uses to address one
    element type (``modules.component``).

    Qualified, not bare, because an element type name is only unique inside
    its aspect (``consists_of``, ``host`` and ``requirement`` all
    recur) and because a parent may legitimately live in another aspect —
    a code artifact hangs under a ``modules.module``.
    """
    return f"{aspect}.{element_type}"


@implements("COM-287")
class RequirementFormDefect(StrEnum):
    """The defect types the requirement-form checks of ``run_validate``
    (``src/mcp/validator.py``) report.

    Names only: the *level* of each defect, the volume thresholds and the
    allowed parent types are all methodology data
    (:class:`RequirementFormRules`), never constants here — changing a
    threshold in the methodology changes the validation result without a
    code change.


    """

    #: An acceptance criterion whose expected result is empty (COM-288).
    ACCEPTANCE_EXPECTED_EMPTY = "acceptance_expected_empty"
    #: A requirement element with no acceptance criteria at all (COM-289).
    REQUIREMENT_WITHOUT_ACCEPTANCE = "requirement_without_acceptance"
    #: More acceptance criteria than ``max_acceptance_criteria`` (COM-290).
    ACCEPTANCE_COUNT_OVER_THRESHOLD = "acceptance_count_over_threshold"
    #: Longer requirement text than ``max_content_length`` (COM-290).
    CONTENT_LENGTH_OVER_THRESHOLD = "content_length_over_threshold"
    #: Parent of a type that is not allowed for this type (COM-291).
    PARENT_TYPE_NOT_ALLOWED = "parent_type_not_allowed"
    #: An element left over from the old separate test-case system (COM-291).
    LEGACY_TEST_CASE_ELEMENT = "legacy_test_case_element"
    #: A modules/implementation element whose text carries no reference to a
    #: place in the code (COM-441).
    MISSING_CODE_REFERENCE = "missing_code_reference"
    #: A `<element>.<operation>` reference that does not resolve to an
    #: existing operation of an existing element (COM-538).
    OPERATION_REFERENCE_UNRESOLVED = "operation_reference_unresolved"
    #: An operation whose name is not a verb (Product/naming-conventions.md,
    #: COM-539).
    OPERATION_NAMING = "operation_naming"
    #: A modules/implementation element with a code reference that declares
    #: no operation and no explicit `operations: []` with a reason
    #: (COM-540).
    OPERATION_COVERAGE_MISSING = "operation_coverage_missing"
    #: A malformed entry of the `operations` attribute (COM-484).
    OPERATION_ENTRY_FORM = "operation_entry_form"
    #: A model operation with no `@implements` registration in the code, or
    #: an `@implements` operation address in the code with no matching
    #: operation in the model (COM-550).
    IMPLEMENTS_COVERAGE_MISMATCH = "implements_coverage_mismatch"
    #: A model-declared operation with no code, on an element with no open
    #: plan (COM-2566).
    PLANNED_OPERATION_WITHOUT_PLAN = "planned_operation_without_plan"
    #: A ring of `derived_from` / `violates` links among non-source elements
    #: (COM-783); always reported at the error level.
    DERIVATION_RING = "derivation_ring"


@implements("COM-287")
class DefectLevel(StrEnum):
    """Severity a methodology assigns to a defect type — the two levels the
    existing validation report already has (``ValidationReport.errors`` /
    ``.warnings``).


    """

    ERROR = "error"
    WARNING = "warning"


@implements("COM-287")
class RequirementFormThresholds(BaseModel):
    """Volume thresholds of a requirement, as declared by the methodology.

    ``None`` means *this methodology declares no threshold*, and the
    corresponding check does not run: the numbers live in the methodology
    file, so there is deliberately no default to fall back to here.


    """

    max_acceptance_criteria: int | None = Field(
        default=None,
        description="Maximum acceptance criteria one requirement may carry",
    )
    max_content_length: int | None = Field(
        default=None,
        description="Maximum length, in characters, of a requirement's text",
    )


@implements("COM-287")
class RequirementFormRules(BaseModel):
    """The ``requirement_form:`` block of a methodology — every parameter of
    the deterministic requirement-form checks in ``run_validate``.

    Four groups, all data:

    - ``thresholds`` — the volume limits (:class:`RequirementFormThresholds`).
    - ``levels`` — error or warning, per :class:`RequirementFormDefect`. A
      defect type absent from the mapping has no declared level and is
      therefore not checked.
    - ``requirement_element_types`` — which element types are requirements
      and so carry acceptance criteria, as ``aspect.element_type`` names
      (:func:`qualified_type`). A source document or a code artifact is not
      one, and asking it for acceptance criteria would be a false defect.
    - ``allowed_parents`` — per element type, the types its ``parent`` may
      have. An element with no parent is not judged by this rule (the
      methodology declares no "parent is mandatory" rule), and a type
      absent from the mapping is not judged either.


    """

    thresholds: RequirementFormThresholds = Field(
        default_factory=RequirementFormThresholds
    )
    levels: dict[RequirementFormDefect, DefectLevel] = Field(default_factory=dict)
    requirement_element_types: list[str] = Field(default_factory=list)
    allowed_parents: dict[str, list[str]] = Field(default_factory=dict)

    def level_for(self, defect: RequirementFormDefect) -> DefectLevel | None:
        """Declared level of `defect`, or ``None`` when this methodology
        declares none (the check does not run).
        """
        return self.levels.get(defect)

    def is_requirement_type(self, aspect: str, element_type: str) -> bool:
        """True if the methodology counts this element type as a requirement."""
        return qualified_type(aspect, element_type) in self.requirement_element_types

    def allowed_parent_types(self, aspect: str, element_type: str) -> list[str] | None:
        """Qualified parent types allowed for this element type, or ``None``
        when the methodology declares nothing for it.
        """
        return self.allowed_parents.get(qualified_type(aspect, element_type))


@implements("COM-3005")
class PlanDeadlineKind(StrEnum):
    """How a plan lifecycle state's liveness deadline is determined."""

    JOURNAL_MAX = "journal_max"
    FIXED = "fixed"
    NONE = "none"


@implements("COM-3005")
class PlanDeadlineDef(BaseModel):
    """Deadline definition for a plan lifecycle state."""

    kind: PlanDeadlineKind = PlanDeadlineKind.JOURNAL_MAX
    seconds: int | None = Field(
        default=None,
        ge=1,
        description="Fixed deadline in seconds (required when kind='fixed').",
    )
    description: str = ""

    @model_validator(mode="after")
    def _validate_deadline(self) -> "PlanDeadlineDef":
        if self.kind == PlanDeadlineKind.FIXED and self.seconds is None:
            raise ValueError("PlanDeadlineDef with kind='fixed' must declare 'seconds'")
        if self.kind == PlanDeadlineKind.NONE and self.seconds is not None:
            raise ValueError(
                "PlanDeadlineDef with kind='none' must not declare 'seconds'"
            )
        return self


@implements("COM-3005")
class PlanTransitionDef(BaseModel):
    """One allowed outgoing transition from a plan lifecycle state."""

    to: str
    trigger_event: str
    description: str = ""

    @model_validator(mode="after")
    def _validate_transition(self) -> "PlanTransitionDef":
        if not self.to.strip():
            raise ValueError("PlanTransitionDef.to must be non-empty")
        if not self.trigger_event.strip():
            raise ValueError("PlanTransitionDef.trigger_event must be non-empty")
        return self


@implements("COM-3005")
class PlanStateDef(BaseModel):
    """One declared state in the plan lifecycle state machine."""

    name: str
    title: str = ""
    owner_role: str
    pending_action: str | None = Field(
        default=None,
        description="Action that must be pending while a plan is in this state (None for terminal states).",
    )
    terminal: bool = False
    deadline: PlanDeadlineDef = Field(default_factory=PlanDeadlineDef)
    transitions: list[PlanTransitionDef] = Field(default_factory=list)
    description: str = ""

    @property
    def allowed_transitions(self) -> tuple[str, ...]:
        """Target state names allowed from this state."""
        return tuple(tr.to for tr in self.transitions)

    @model_validator(mode="after")
    def _validate_state(self) -> "PlanStateDef":
        if not self.name.strip():
            raise ValueError("PlanStateDef.name must be non-empty")
        if not self.owner_role.strip():
            raise ValueError(
                f"Plan state '{self.name}' must declare a non-empty owner_role"
            )
        if self.terminal:
            if self.transitions:
                raise ValueError(
                    f"Terminal plan state '{self.name}' must not declare outgoing transitions"
                )
        else:
            if not (self.pending_action or "").strip():
                raise ValueError(
                    f"Non-terminal plan state '{self.name}' must declare a non-empty pending_action"
                )
            if not self.transitions:
                raise ValueError(
                    f"Non-terminal plan state '{self.name}' must declare at least one outgoing transition"
                )
        seen: set[tuple[str, str]] = set()
        for tr in self.transitions:
            key = (tr.to, tr.trigger_event)
            if key in seen:
                raise ValueError(
                    f"Plan state '{self.name}' declares duplicate transition "
                    f"to '{tr.to}' on trigger '{tr.trigger_event}'"
                )
            seen.add(key)
        return self


@implements("COM-3005")
class PlanLifecycleDef(BaseModel):
    """Declarative plan lifecycle state machine table in a methodology."""

    initial_state: str = "analysis_applied"
    states: list[PlanStateDef] = Field(default_factory=list)

    @property
    def states_by_name(self) -> dict[str, PlanStateDef]:
        return {st.name: st for st in self.states}

    def get_state(self, name: str) -> PlanStateDef | None:
        return self.states_by_name.get(name)

    def allowed_transitions(self, from_state: str) -> frozenset[str]:
        state = self.get_state(from_state)
        return (
            frozenset(state.allowed_transitions) if state is not None else frozenset()
        )

    def allows_transition(
        self, from_state: str, to_state: str, trigger_event: str | None = None
    ) -> bool:
        state = self.get_state(from_state)
        if state is None:
            return False
        for tr in state.transitions:
            if tr.to == to_state and (
                trigger_event is None or tr.trigger_event == trigger_event
            ):
                return True
        return False

    def transition_table(self) -> dict[str, tuple[str, ...]]:
        return {st.name: st.allowed_transitions for st in self.states}

    def validate_integrity(self) -> "PlanLifecycleDef":
        names = [st.name for st in self.states]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"Duplicate plan lifecycle state(s): {dupes}")
        known = set(names)
        if known and self.initial_state not in known:
            raise ValueError(
                f"Plan lifecycle initial_state '{self.initial_state}' is not "
                f"a declared state. Declared states: {sorted(known)}"
            )
        for st in self.states:
            for tr in st.transitions:
                if tr.to not in known:
                    raise ValueError(
                        f"Plan state '{st.name}' declares transition to "
                        f"unknown state '{tr.to}'. Declared states: {sorted(known)}"
                    )
        return self

    @model_validator(mode="after")
    def _validate_lifecycle(self, info: ValidationInfo) -> "PlanLifecycleDef":
        names = [st.name for st in self.states]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"Duplicate plan lifecycle state(s): {dupes}")
        if not (info.context and info.context.get("defer_plan_lifecycle_targets")):
            self.validate_integrity()
        return self


@implements("COM-3093")
class MethodologyModuleMetadata(BaseModel):
    """Packaging, industry, and pricing/entitlement metadata for a methodology module."""

    module_id: str = Field(
        default="",
        description="Unique module identifier (defaults to methodology name/stem when omitted).",
    )
    industry: str = Field(
        default="",
        description="Target industry (e.g. medicine, fintech, games, internal_systems).",
    )
    paid: bool = Field(
        default=False,
        description="Whether this methodology module is a paid/partner module.",
    )
    price_usd: float = Field(
        default=0.0,
        ge=0.0,
        description="List price in USD (0.0 for free/bundled modules).",
    )
    entitlement: str | None = Field(
        default=None,
        description="Entitlement or license key required for this paid module.",
    )
    provider: str = Field(
        default="",
        description="Publisher or partner providing this methodology module.",
    )

    @field_validator("price_usd", mode="before")
    @classmethod
    def _reject_bool_price(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("price_usd must be a non-negative number")
        return value

    @model_validator(mode="after")
    def _sync_paid_flag(self) -> "MethodologyModuleMetadata":
        if self.price_usd > 0 and not self.paid:
            self.paid = True
        return self


@implements(
    "ENT-003", "FIE-014", "FIE-017", "COM-3005", "COM-3026", "COM-3079", "COM-3093"
)
class Methodology(BaseModel):
    """Methodology — full description of the requirements structure."""

    name: str
    version: str = "1.0"
    modification: int = Field(
        default=1,
        ge=1,
        description=(
            "Positive integer modification number identifying the methodology "
            "schema revision (aspects and relationship types) that versioned "
            "requirements modules bind to."
        ),
    )
    description: str = ""
    domain: str = ""
    tags: list[str] = Field(default_factory=list)

    aspects: list[AspectDef] = Field(default_factory=list)

    skills: list[str] = Field(default_factory=list)
    roles: list[RoleDef] = Field(default_factory=list)
    requirement_form: RequirementFormRules | None = Field(
        default=None,
        description=(
            "Parameters of the requirement-form checks in run_validate "
            "(COM-287). Absent means this methodology declares none and "
            "those checks do not run."
        ),
    )
    kpi_templates: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "@implements COM-1156.declare_kpi_templates — starting `kpi` "
            "elements per aspect, proposed at project init."
        ),
    )
    check_templates: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Architecture check templates for common ecosystems, each defining "
            "a deterministic check command producing an exit code and JSON list "
            "of {file, line, rule} violations."
        ),
    )
    common_attributes: list[AttributeDef] = Field(
        default_factory=list,
        description=(
            "@implements COM-537 — attributes available on every element "
            "regardless of its aspect/element_type, declared once instead "
            "of duplicated per element type. The kernel declares "
            "`operations` here: an element's operations (name, inputs, "
            "outputs, errors, pre-/post-conditions, `trace` flag), each "
            "addressed together with the owning element "
            "(`COM-294.classify_limit`), never split into a separate "
            "catalog or registry."
        ),
    )
    plan_lifecycle: PlanLifecycleDef | None = Field(
        default=None,
        description=(
            "Declarative plan lifecycle state machine table: states, owner roles, "
            "pending actions, deadline definitions, and allowed outgoing transitions "
            "with trigger events (COM-3005)."
        ),
    )
    module: MethodologyModuleMetadata | None = Field(
        default=None,
        description=(
            "Optional modular industry methodology metadata including industry, "
            "pricing, and entitlement details (COM-3093)."
        ),
    )

    #: Keys :func:`load_methodology` did not know and skipped, as dotted
    #: paths in file order — not part of the methodology itself.
    _unknown_fields: tuple[str, ...] = PrivateAttr(default=())

    #: ``(aspect, item)`` pairs :func:`add_missing_kernel_items` merged in.
    _kernel_added: tuple[tuple[str, str], ...] = PrivateAttr(default=())

    @field_validator("modification", mode="before")
    @classmethod
    def _reject_bool_modification(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Methodology modification must be a positive integer")
        return value

    @property
    def unknown_fields(self) -> tuple[str, ...]:
        """Dotted paths of the keys the loader skipped (empty when none)."""
        return self._unknown_fields

    @model_validator(mode="after")
    def _validate_declared_parents(self) -> "Methodology":
        """A declared ``parent`` must name an element type of the SAME aspect.

        Only aspects that opt into explicit declarations (i.e. at least one
        element type declares ``parent``, per ``has_declared_parent()``) are
        checked — aspects that rely on the legacy heuristic have no
        ``parent`` values to validate.
        """
        for aspect in self.aspects:
            if not any(et.has_declared_parent() for et in aspect.element_types):
                continue
            names = {et.name for et in aspect.element_types}
            for et in aspect.element_types:
                if (
                    et.has_declared_parent()
                    and et.parent is not None
                    and et.parent not in names
                ):
                    raise ValueError(
                        f"Element type '{et.name}' in aspect '{aspect.name}' "
                        f"declares parent='{et.parent}', which is not an "
                        f"element type of that aspect. Valid types: "
                        f"{sorted(names)}"
                    )
        return self

    @model_validator(mode="after")
    def _drop_core_field_collisions(self) -> "Methodology":
        """Drop any declared attribute whose name shadows a core Element
        field (``_CORE_ELEMENT_FIELDS``), with a warning.

        Such an attribute would silently corrupt that core field if ever
        written flat to frontmatter — already enforced at *write* time by
        ``src.storage.parser.find_attribute_collisions`` /
        ``FilesystemStorage.write_element``. A methodology.yaml that still
        declares one is necessarily a *legacy* project that predates a
        methodology author renaming it away from the collision (e.g.
        ``component.status`` -> ``component.deploy_status``) — hard
        failing every load for that project would be worse than the
        collision itself, so this drops the offending attribute (it is
        already unusable, per the write-time check) and logs a warning
        instead. ``spec-editor migrate`` offers a real rename fix.
        """
        for aspect in self.aspects:
            for et in aspect.element_types:
                if not et.attributes:
                    continue
                kept = []
                for attr in et.attributes:
                    if attr.name in _CORE_ELEMENT_FIELDS:
                        logger.warning(
                            "Methodology attribute '%s' on aspect '%s' "
                            "element_type '%s' collides with a core Element "
                            "field and will be ignored (it can never be "
                            "stored). Run `spec-editor migrate` to rename it.",
                            attr.name,
                            aspect.name,
                            et.name,
                        )
                        continue
                    kept.append(attr)
                et.attributes = kept
        return self

    @model_validator(mode="after")
    def _dedupe_skills(self) -> "Methodology":
        """Drop duplicate entries in the top-level ``skills:`` list, with a
        warning — a hand-edited methodology.yaml can accumulate a repeated
        skill name (see ``data/methodologies/waterfall*.yaml`` history);
        this keeps the *first* occurrence and logs the rest rather than
        failing the whole load.
        """
        seen: list[str] = []
        for name in self.skills:
            if name in seen:
                logger.warning(
                    "Methodology '%s' declares skill '%s' more than once "
                    "in `skills:` — duplicate ignored.",
                    self.name,
                    name,
                )
                continue
            seen.append(name)
        self.skills = seen
        return self

    @model_validator(mode="after")
    @implements("COM-287")
    def _validate_requirement_form(self) -> "Methodology":
        """Every ``aspect.element_type`` named by ``requirement_form:`` must
        be an element type of THIS methodology (error, like ``roles``'
        aspects): a typo there would silently switch a check off for the
        type it was meant to cover.


        """
        rules = self.requirement_form
        if rules is None:
            return self

        known = {
            qualified_type(aspect.name, et.name)
            for aspect in self.aspects
            for et in aspect.element_types
        }
        named = [
            *rules.requirement_element_types,
            *rules.allowed_parents,
            *(
                parent
                for parents in rules.allowed_parents.values()
                for parent in parents
            ),
        ]
        unknown = sorted({name for name in named if name not in known})
        if unknown:
            raise ValueError(
                f"`requirement_form:` references element type(s) {unknown} "
                f"that are not declared in this methodology. Use "
                f"aspect.element_type names, e.g. {sorted(known)[:3]}"
            )
        return self

    @model_validator(mode="after")
    def _validate_roles(self) -> "Methodology":
        """Role names must be unique, and every role's ``aspects`` must
        name an aspect of THIS methodology (error — unlike ``skills``,
        which are allowed to reference names not yet declared anywhere,
        since the ``SKILL.md`` catalogs may define them).
        """
        names = [role.name for role in self.roles]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"Duplicate role name(s) in `roles:`: {dupes}")

        aspect_names = {aspect.name for aspect in self.aspects}
        for role in self.roles:
            unknown = sorted(a for a in role.aspects if a not in aspect_names)
            if unknown:
                raise ValueError(
                    f"Role '{role.name}' references aspect(s) {unknown} "
                    f"that are not declared in this methodology. Valid "
                    f"aspects: {sorted(aspect_names)}"
                )
        return self

    @implements("COM-3026", "COM-3026.load_check_templates")
    def load_check_templates(self) -> list[dict[str, Any]]:
        """Return validated architecture check templates shipped in this methodology."""
        templates: list[dict[str, Any]] = []
        for raw in self.check_templates:
            if not isinstance(raw, dict):
                raise ValueError("Each check_templates entry must be a mapping")
            entry = copy.deepcopy(raw)
            name = str(entry.get("name") or entry.get("id") or "").strip()
            tool = str(entry.get("tool") or "").strip()
            command = str(entry.get("command") or "").strip()
            if not name:
                raise ValueError(
                    "Architecture check template must declare a non-empty 'name'"
                )
            if not tool:
                raise ValueError(
                    f"Architecture check template '{name}' must declare a non-empty 'tool'"
                )
            if not command:
                raise ValueError(
                    f"Architecture check template '{name}' must declare a non-empty 'command'"
                )
            output_format = entry.get("output_format")
            if isinstance(output_format, dict):
                fields = set(output_format.get("fields") or ())
                if not {"file", "line", "rule"}.issubset(fields):
                    raise ValueError(
                        f"Architecture check template '{name}' output_format.fields "
                        "must include {'file', 'line', 'rule'}"
                    )
            templates.append(entry)
        return templates


# ------------------------------------------------------------------
# Loading and helper functions
# ------------------------------------------------------------------

_HUMAN_TEXT_FIELDS: frozenset[str] = frozenset(
    {"title", "description", "label", "when_absent"}
)


def _is_language_layer(data: Any) -> bool:
    """True when ``data`` is a path-keyed language text layer rather than a full methodology."""
    if not isinstance(data, dict) or "aspects" in data:
        return False
    if isinstance(data.get("texts"), dict) or isinstance(data.get("base"), str):
        return True
    if (
        "name" not in data
        and data
        and all(
            isinstance(k, str)
            and (k == "language" or k.rsplit(".", 1)[-1] in _HUMAN_TEXT_FIELDS)
            for k in data
        )
    ):
        return True
    return False


def _resolve_language_base_path(path: Path, layer_data: dict[str, Any]) -> Path:
    """Locate the single base structure file for a language layer."""
    from src.config._data_path import data_path
    from src.config.languages import SUPPORTED_LANGUAGES

    base_ref = layer_data.get("base")
    if isinstance(base_ref, str) and base_ref.strip():
        ref = base_ref.strip()
        for root in (
            path.parent,
            data_path("methodologies"),
            *_plugin_methodology_dirs(),
        ):
            candidate = root / ref
            if candidate.is_file():
                return candidate
            if not ref.endswith(".yaml"):
                alt = root / f"{ref}.yaml"
                if alt.is_file():
                    return alt
        raise FileNotFoundError(
            f"Base methodology file not found for language layer {path}: {path.parent / ref}"
        )

    base_stem, sep, lang = path.stem.rpartition("-")
    if sep and base_stem and lang in SUPPORTED_LANGUAGES and lang != "en":
        for root in (
            path.parent,
            data_path("methodologies"),
            *_plugin_methodology_dirs(),
        ):
            candidate = root / f"{base_stem}.yaml"
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(
            f"Base methodology file not found for language layer {path}: {path.parent / f'{base_stem}.yaml'}"
        )

    raise ValueError(
        f"Language layer {path} must declare 'base' or follow '<base>-<lang>.yaml' naming"
    )


def _apply_text_path(root: dict[str, Any], dotted_path: str, value: str) -> bool:
    """Overlay one path-keyed human text onto ``root`` in place."""
    parts = dotted_path.split(".")
    leaf = parts[-1]
    if leaf not in _HUMAN_TEXT_FIELDS:
        raise ValueError(
            f"Language layer path '{dotted_path}' targets non-text field '{leaf}'"
        )

    current: Any = root
    for segment in parts[:-1]:
        if isinstance(current, dict):
            if segment not in current:
                return False
            current = current[segment]
        elif isinstance(current, list):
            match = None
            for item in current:
                if isinstance(item, dict) and (
                    item.get("name") == segment or item.get("id") == segment
                ):
                    match = item
                    break
            if match is None:
                return False
            current = match
        else:
            return False

    if isinstance(current, dict):
        current[leaf] = value
        return True
    return False


@implements("COM-3042", "COM-3042.merge_language_layer")
def merge_language_layer(
    base_data: dict[str, Any], layer_data: dict[str, Any]
) -> dict[str, Any]:
    """Merge path-keyed human texts from ``layer_data`` onto ``base_data``.

    Returns a deep copy of ``base_data`` with every present text path
    overridden by ``layer_data``. Any text omitted from ``layer_data`` retains
    its English value from ``base_data``. Structural fields cannot be modified.
    """
    if not isinstance(base_data, dict):
        raise ValueError("Base methodology data must be a mapping")
    if not isinstance(layer_data, dict):
        raise ValueError("Language layer data must be a mapping")

    merged = copy.deepcopy(base_data)

    raw_texts = layer_data.get("texts")
    if raw_texts is not None:
        if not isinstance(raw_texts, dict):
            raise ValueError("Language layer 'texts' must be a mapping")
        texts = raw_texts
    else:
        texts = {k: v for k, v in layer_data.items() if k not in ("base", "language")}

    for path_key, text_val in texts.items():
        if text_val is None:
            continue
        if not isinstance(path_key, str) or not path_key.strip():
            raise ValueError(f"Invalid language layer path key: {path_key!r}")
        if not isinstance(text_val, str):
            raise ValueError(
                f"Language layer text at '{path_key}' must be a string, got {type(text_val).__name__}"
            )
        _apply_text_path(merged, path_key, text_val)

    language = layer_data.get("language")
    if isinstance(language, str):
        lang_code = language.strip().lower()
        if lang_code and lang_code != "en":
            tags = merged.get("tags")
            if isinstance(tags, list):
                if lang_code not in tags:
                    tags.append(lang_code)
            elif tags is None:
                merged["tags"] = [lang_code]

    return merged


def _resolve_and_merge_layer(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Resolve the base methodology file for a language layer and merge texts."""
    from src.config.languages import SUPPORTED_LANGUAGES

    base_path = _resolve_language_base_path(path, data)
    with open(base_path, encoding="utf-8") as bf:
        base_data = yaml.load(bf, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if not isinstance(base_data, dict):
        raise ValueError(f"Base methodology file is empty or malformed: {base_path}")
    if _is_language_layer(base_data):
        raise ValueError(
            f"Base methodology file cannot be a language layer: {base_path}"
        )
    effective_layer = data
    if "language" not in data:
        _, sep, lang = path.stem.rpartition("-")
        if sep and lang in SUPPORTED_LANGUAGES and lang != "en":
            effective_layer = {**data, "language": lang}
    return merge_language_layer(base_data, effective_layer)


def _record_key(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for field in ("name", "id"):
        val = item.get(field)
        if isinstance(val, str) and val:
            return val
    return None


def _extract_language_texts(
    base: Any, translated: Any, path: str = ""
) -> dict[str, str]:
    """Extract path-keyed human texts from ``translated`` that differ from ``base``."""
    texts: dict[str, str] = {}
    if isinstance(base, dict) and isinstance(translated, dict):
        for key, base_val in base.items():
            if key not in translated:
                continue
            tr_val = translated[key]
            full_path = f"{path}.{key}" if path else str(key)
            if key in _HUMAN_TEXT_FIELDS:
                if isinstance(tr_val, str) and tr_val != base_val:
                    texts[full_path] = tr_val
            else:
                texts.update(_extract_language_texts(base_val, tr_val, full_path))
    elif isinstance(base, list) and isinstance(translated, list):
        if base and all(_record_key(item) is not None for item in base):
            tr_by_key = {
                k: item for item in translated if (k := _record_key(item)) is not None
            }
            for base_item in base:
                item_key = _record_key(base_item)
                if item_key is not None and item_key in tr_by_key:
                    texts.update(
                        _extract_language_texts(
                            base_item,
                            tr_by_key[item_key],
                            f"{path}.{item_key}" if path else item_key,
                        )
                    )
    return texts


def _normalize_methodology_dump(obj: Any) -> Any:
    """Normalize named record lists to mappings for order-independent comparison."""
    if isinstance(obj, dict):
        return {k: _normalize_methodology_dump(v) for k, v in obj.items()}
    if isinstance(obj, list):
        if obj and all(_record_key(item) is not None for item in obj):
            return {
                _record_key(item): _normalize_methodology_dump(item) for item in obj
            }
        return [_normalize_methodology_dump(item) for item in obj]
    return obj


@implements("COM-3043", "COM-3043.migrate_methodology_translations")
def migrate_methodology_translations(methodologies_dir: Path) -> list[Path]:
    """Convert the nine bundled waterfall translations into path-keyed text layers.

    For each non-English language in ``SUPPORTED_LANGUAGES`` (named by
    ``methodology_filename``), extracts all human text fields differing from
    the English base file, writes a path-keyed language layer, and verifies
    that ``load_methodology`` on the migrated file equals the pre-migration
    methodology. Restores the original file and raises ``ValueError`` if
    equivalence fails.
    """
    from src.config.languages import SUPPORTED_LANGUAGES, methodology_filename

    base_name = methodology_filename("en")
    base_path = methodologies_dir / base_name
    if not base_path.is_file():
        raise FileNotFoundError(f"Base methodology file not found: {base_path}")
    with open(base_path, encoding="utf-8") as f:
        base_raw = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if not isinstance(base_raw, dict) or _is_language_layer(base_raw):
        raise ValueError(f"Base methodology file is malformed: {base_path}")

    migrated: list[Path] = []
    for lang in SUPPORTED_LANGUAGES:
        if lang == "en":
            continue
        lang_path = methodologies_dir / methodology_filename(lang)
        if not lang_path.is_file():
            raise FileNotFoundError(
                f"Translation methodology file not found: {lang_path}"
            )
        original_bytes = lang_path.read_bytes()
        tr_raw = yaml.load(
            original_bytes.decode("utf-8"),
            Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
        )
        if not isinstance(tr_raw, dict):
            raise ValueError(f"Translation file is empty or malformed: {lang_path}")
        if _is_language_layer(tr_raw):
            continue

        before = load_methodology(lang_path)
        texts = _extract_language_texts(base_raw, tr_raw)
        layer: dict[str, Any] = {
            "base": base_name,
            "language": lang,
            "texts": texts,
        }
        layer_yaml = yaml.safe_dump(
            layer,
            allow_unicode=True,
            sort_keys=False,
            width=120,
        )
        lang_path.write_text(layer_yaml, encoding="utf-8")
        try:
            after = load_methodology(lang_path)
            if _normalize_methodology_dump(
                before.model_dump()
            ) != _normalize_methodology_dump(after.model_dump()):
                raise ValueError(
                    f"Migrated methodology {lang_path.name} does not match pre-migration load"
                )
        except Exception:
            lang_path.write_bytes(original_bytes)
            raise
        migrated.append(lang_path)

    return migrated


@implements("COM-3005", "COM-3042", "COM-3079")
def load_methodology(path: Path) -> Methodology:
    """Load methodology from a YAML file.

    Raises:
        FileNotFoundError: file not found
        ValueError: invalid YAML or structure
    """
    if not path.exists():
        raise FileNotFoundError(f"Methodology file not found: {path}")

    with open(path, encoding="utf-8") as f:
        # The C loader parses a full methodology ~10x faster (COM-515 card load).
        data = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

    if data is None:
        raise ValueError(f"Methodology file is empty: {path}")

    if _is_language_layer(data):
        data = _resolve_and_merge_layer(path, data)

    # Coerce version to string (YAML parses "1.0" as float, but model expects str)
    if "version" in data and not isinstance(data["version"], str):
        data["version"] = str(data["version"])

    is_kernel = path.stem.startswith("_")
    validate_ctx = None if is_kernel else {"defer_plan_lifecycle_targets": True}
    methodology = Methodology.model_validate(data, context=validate_ctx)
    # A key the schema does not know is skipped (pydantic's default), and —
    # since the file is read live by whichever build runs — said out loud.
    _, skipped = split_unknown_fields(Methodology, data)
    methodology._unknown_fields = report_unknown_fields(
        path,
        [
            field
            for field in skipped
            if field.split(".", 1)[0].split("[", 1)[0] not in SECTIONS_READ_ELSEWHERE
        ],
    )

    # ENT-006: every requirement element type declares the mandatory
    # `estimate` block, so the schema the engine applies a RequirementChange
    # against knows the attribute and the element can carry its own estimate
    # next to its acceptance criteria. Imported here, not at module level:
    # src.methodology.estimate builds its AttributeDef from this module.
    from src.methodology.estimate import declare_estimate

    declare_estimate(methodology)

    # Kernel check (6.5a) — a warning, never a load failure. Skipped for
    # the kernel file itself (and any other "_"-prefixed methodology,
    # e.g. future partials) to avoid loading _kernel.yaml re-entrantly.
    if not is_kernel:
        add_missing_kernel_items(methodology, path)
        declare_source_kind(methodology)
        declare_milestone_type(methodology)
        if methodology.plan_lifecycle is not None:
            methodology.plan_lifecycle.validate_integrity()
        report_missing_kernel_item(methodology, path, check_kernel(methodology))
        log_translation_drift(path)

    return methodology


@implements("COM-3005", "COM-3005.load_plan_lifecycle")
def load_plan_lifecycle(source: Path | Methodology | None = None) -> PlanLifecycleDef:
    """Load and validate the declared plan lifecycle state machine table.

    Accepts a :class:`Methodology`, a ``Path`` to a methodology YAML file or
    project directory containing ``methodology.yaml``, or ``None`` to load the
    kernel's default plan lifecycle table.
    """
    if source is None:
        kernel = _load_kernel()
        if kernel is None or kernel.plan_lifecycle is None:
            raise ValueError(
                "Kernel methodology does not declare a plan_lifecycle table"
            )
        return kernel.plan_lifecycle.model_copy(deep=True)

    if isinstance(source, Methodology):
        methodology = source
    else:
        path = Path(source)
        if path.is_dir():
            path = path / "methodology.yaml"
        methodology = load_methodology(path)

    if methodology.plan_lifecycle is None:
        raise ValueError(
            f"Methodology '{methodology.name}' does not declare a plan_lifecycle table"
        )
    return methodology.plan_lifecycle.validate_integrity().model_copy(deep=True)


_DRIFT_WARNED: set[str] = set()


@implements("COM-2321.report_translation_drift", note="the start-time check;")
def log_translation_drift(path: Path) -> list[str]:
    """Log, once per process, language-version drift next to ``path`` and bundled.


    cached by file mtime, so an unchanged repeated start re-reads nothing.
    """
    from src.config.translation_parity import translation_drift_warnings

    warnings = translation_drift_warnings(path.parent)
    for warning in warnings:
        if warning not in _DRIFT_WARNED:
            _DRIFT_WARNED.add(warning)
            logger.warning(warning)
    return warnings


_KERNEL_WARNED: set[tuple[str, str]] = set()


@implements("COM-1193")
def add_missing_kernel_items(
    methodology: Methodology, path: Path
) -> list[tuple[str, str]]:
    """Add the kernel-mandatory items `methodology` lacks; journal each once.


    Only adds (aspects, element types, relationship types, common
    attributes, element-type attributes and declared parent rules); never removes or redefines. Returns the (aspect, item)
    pairs added to this load.
    """
    kernel = _load_kernel()
    if kernel is None:
        return []
    added: list[tuple[str, str]] = []
    have = {a.name for a in methodology.common_attributes}
    for attr in kernel.common_attributes:
        if attr.name not in have:
            methodology.common_attributes.append(attr.model_copy(deep=True))
            added.append(("", f"common_attribute:{attr.name}"))
    for k_aspect in kernel.aspects:
        aspect = get_aspect(methodology, k_aspect.name)
        if aspect is None:
            methodology.aspects.append(k_aspect.model_copy(deep=True))
            added.append((k_aspect.name, "aspect"))
            continue
        ets = {et.name for et in aspect.element_types}
        for et in k_aspect.element_types:
            if et.name not in ets:
                aspect.element_types.append(et.model_copy(deep=True))
                added.append((k_aspect.name, f"element_type:{et.name}"))
            else:
                existing = next(
                    item for item in aspect.element_types if item.name == et.name
                )
                attr_by_name = {attr.name: attr for attr in existing.attributes}
                for attr in et.attributes:
                    if attr.name not in attr_by_name:
                        existing.attributes.append(attr.model_copy(deep=True))
                        added.append(
                            (k_aspect.name, f"attribute:{et.name}.{attr.name}")
                        )
                    else:
                        existing_attr = attr_by_name[attr.name]
                        if (
                            existing_attr.when_absent is None
                            and attr.when_absent is not None
                        ):
                            existing_attr.when_absent = attr.when_absent
                        if attr.values:
                            if not existing_attr.values:
                                existing_attr.values = list(attr.values)
                            else:
                                missing_vals = [
                                    v
                                    for v in attr.values
                                    if v not in existing_attr.values
                                ]
                                if missing_vals:
                                    existing_attr.values = [
                                        *existing_attr.values,
                                        *missing_vals,
                                    ]
        rts = {rt.name for rt in aspect.relationship_types}
        for rt in k_aspect.relationship_types:
            if rt.name not in rts:
                aspect.relationship_types.append(rt.model_copy(deep=True))
                added.append((k_aspect.name, f"relationship_type:{rt.name}"))
    if methodology.requirement_form is not None and kernel.requirement_form is not None:
        for name, parents in kernel.requirement_form.allowed_parents.items():
            if name not in methodology.requirement_form.allowed_parents:
                methodology.requirement_form.allowed_parents[name] = list(parents)
                aspect_name, type_name = name.split(".", 1)
                added.append((aspect_name, f"allowed_parents:{type_name}"))
    if kernel.plan_lifecycle is not None:
        if methodology.plan_lifecycle is None:
            methodology.plan_lifecycle = kernel.plan_lifecycle.model_copy(deep=True)
            for st in kernel.plan_lifecycle.states:
                added.append(("", f"plan_lifecycle:{st.name}"))
        else:
            existing_states = {st.name for st in methodology.plan_lifecycle.states}
            for st in kernel.plan_lifecycle.states:
                if st.name not in existing_states:
                    methodology.plan_lifecycle.states.append(st.model_copy(deep=True))
                    added.append(("", f"plan_lifecycle:{st.name}"))
            if not methodology.plan_lifecycle.initial_state:
                methodology.plan_lifecycle.initial_state = (
                    kernel.plan_lifecycle.initial_state
                )
    methodology._kernel_added = (*methodology._kernel_added, *added)
    if added:
        _journal_kernel_items(methodology, path, added)
    return added


def _read_raw_methodology(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if not isinstance(data, dict):
        raise ValueError(f"Methodology file is empty or malformed: {path}")
    if _is_language_layer(data):
        return _resolve_and_merge_layer(path, data)
    return data


def _read_template_text(path: Path) -> str:
    """Read a methodology template as full YAML text, materializing language layers."""
    text = path.read_text(encoding="utf-8")
    parsed = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if _is_language_layer(parsed):
        merged = _resolve_and_merge_layer(path, parsed)
        return yaml.safe_dump(merged, allow_unicode=True, sort_keys=False)
    return text


def _plugin_methodology_dirs() -> list[Path]:
    """Discover optional methodology directories supplied by installed plugins."""
    plugins_dir = Path(__file__).resolve().parents[2] / "plugins"
    if not plugins_dir.is_dir():
        return []
    return sorted(
        p / "methodologies"
        for p in plugins_dir.iterdir()
        if p.is_dir() and (p / "methodologies").is_dir()
    )


def _template_for(
    project_raw: dict[str, Any], templates_dir: Path, language: str | None
) -> Path:
    """The product template of the project's methodology name and language."""
    from src.config._data_path import data_path

    name = str(project_raw.get("name", ""))
    search_dirs = [templates_dir]
    try:
        if templates_dir.resolve() == data_path("methodologies").resolve():
            search_dirs.extend(_plugin_methodology_dirs())
    except OSError:
        pass
    if language:
        for base in search_dirs:
            candidate = base / f"{name}-{language}.yaml"
            if not candidate.is_file() and language == "en":
                candidate = base / f"{name}.yaml"
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(
            f"No template of methodology '{name}' for language '{language}'"
        )
    # No language given: take the template whose aspect titles match the copy best.
    titles = {str(a.get("title")) for a in project_raw.get("aspects", [])}
    best: tuple[int, Path] | None = None
    for base in search_dirs:
        for candidate in sorted(base.glob(f"{name}*.yaml")):
            if candidate.stem != name and not candidate.stem.startswith(f"{name}-"):
                continue
            raw = _read_raw_methodology(candidate)
            if raw.get("name") != name:
                continue
            score = len(titles & {str(a.get("title")) for a in raw.get("aspects", [])})
            if best is None or score > best[0]:
                best = (score, candidate)
    if best is None:
        raise FileNotFoundError(
            f"No product template of methodology '{name}' in {templates_dir}"
        )
    return best[1]


@implements(
    "COM-2096",
    "COM-1156",
    "COM-559",
    "COM-569",
    "COM-2744",
    "REQ-010",
    note="add declarations without touching existing types or ids.",
)
def upgrade_project_methodology(
    project_path: Path,
    templates_dir: Path | None = None,
    language: str | None = None,
) -> list[tuple[str, str, str]]:
    """Merge missing type and attribute declarations into the project copy.


    Adds missing element and relationship types and, per existing element
    type, every attribute the template declares and the
    project's methodology.yaml lacks; never removes or redefines what the
    copy already declares. Returns the merged (aspect, element type,
    attribute) triples; an empty list means the copy is current, and a
    repeat run changes nothing.
    """
    if templates_dir is None:
        from src.config._data_path import data_path

        templates_dir = data_path("methodologies")
    target = project_path / "methodology.yaml"
    project_raw = _read_raw_methodology(target)
    template_path = _template_for(project_raw, templates_dir, language)
    template_text = _read_template_text(template_path)
    project_text = target.read_bytes().decode("utf-8")
    template_root = yaml.compose(template_text)
    project_root = yaml.compose(project_text)
    t_lines = template_text.splitlines(keepends=True)
    p_lines = project_text.splitlines(keepends=True)
    merged: list[tuple[str, str, str]] = []
    inserts: list[tuple[int, list[str]]] = []
    p_aspects = {
        _scalar(_node_get(a, "name")): a
        for a in _node_items(_node_get(project_root, "aspects"))
    }
    for t_aspect in _node_items(_node_get(template_root, "aspects")):
        a_name = _scalar(_node_get(t_aspect, "name"))
        p_aspect = p_aspects.get(a_name)
        if p_aspect is None:
            continue
        p_types = {
            _scalar(_node_get(et, "name")): et
            for et in _node_items(_node_get(p_aspect, "element_types"))
        }
        for t_type in _node_items(_node_get(t_aspect, "element_types")):
            et_name = _scalar(_node_get(t_type, "name"))
            p_type = p_types.get(et_name)
            if p_type is None:
                continue
            p_attrs = _node_get(p_type, "attributes")
            have = {_scalar(_node_get(x, "name")) for x in _node_items(p_attrs)}
            missing = [
                x
                for x in _node_items(_node_get(t_type, "attributes"))
                if _scalar(_node_get(x, "name")) not in have
            ]
            if not missing:
                continue
            if p_attrs is not None and getattr(p_attrs, "flow_style", False):
                raise ValueError(
                    f"Cannot merge into flow-style attributes of {a_name}.{et_name}"
                )
            t_attrs = _node_get(t_type, "attributes")
            t_dash = t_attrs.start_mark.column
            block: list[str] = []
            for x in missing:
                end = _content_end(t_lines, x.end_mark.line, x.start_mark.line)
                for line in t_lines[x.start_mark.line : end]:
                    block.append(
                        line[t_dash:] if line[:t_dash].strip() == "" else line.lstrip()
                    )
                merged.append(
                    (a_name or "", et_name or "", _scalar(_node_get(x, "name")) or "")
                )
            if p_attrs is not None and p_attrs.value:
                pad = " " * p_attrs.start_mark.column
                at = _content_end(
                    p_lines, p_attrs.end_mark.line, p_attrs.start_mark.line
                )
                block = [pad + b for b in block]
            elif p_attrs is None:
                key_col = p_type.start_mark.column
                at = _content_end(p_lines, p_type.end_mark.line, p_type.start_mark.line)
                pad = " " * (key_col + 2)
                block = [" " * key_col + "attributes:\n"] + [pad + b for b in block]
            else:
                raise ValueError(
                    f"Cannot merge into empty attributes of {a_name}.{et_name}"
                )
            if at > 0 and not p_lines[at - 1].endswith(("\n", "\r")):
                p_lines[at - 1] += "\n"
            inserts.append((at, block))
    for kind in ("element_types", "relationship_types"):
        for a_name, p_aspect, t_items, missing in _missing_declaration_nodes(
            project_root, template_root, kind
        ):
            p_items = _node_get(p_aspect, kind)
            if p_items is not None and (p_items.flow_style or not p_items.value):
                raise ValueError(
                    f"Cannot merge {kind} into aspect {a_name}: "
                    f"its {kind} is empty or flow-style"
                )
            t_dash = t_items.start_mark.column
            block = []
            for x in missing:
                end = _content_end(t_lines, x.end_mark.line, x.start_mark.line)
                for line in t_lines[x.start_mark.line : end]:
                    block.append(
                        line[t_dash:] if line[:t_dash].strip() == "" else line.lstrip()
                    )
                merged.append((a_name or "", kind, _scalar(_node_get(x, "name")) or ""))
            node = p_aspect if p_items is None else p_items
            at = _content_end(p_lines, node.end_mark.line, node.start_mark.line)
            if p_items is None:
                key_col = p_aspect.start_mark.column
                block = [" " * key_col + f"{kind}:\n"] + [
                    " " * (key_col + 2) + b for b in block
                ]
            else:
                block = [" " * p_items.start_mark.column + b for b in block]
            if at > 0 and not p_lines[at - 1].endswith(("\n", "\r")):
                p_lines[at - 1] += "\n"
            inserts.append((at, block))
    if merged:
        _update_version_line(p_lines, project_root, template_root)
    # At one position the later block (an aspect key) goes in first, so it
    # ends up after the earlier one (an element type's attributes).
    for _, (at, block) in sorted(
        enumerate(inserts), key=lambda i: (i[1][0], i[0]), reverse=True
    ):
        p_lines[at:at] = block
    if merged:
        target.write_bytes("".join(p_lines).encode("utf-8"))
    return merged


def _update_version_line(
    p_lines: list[str], project_root: Any, template_root: Any
) -> None:
    """Update the top-level version scalar line in place to match the template."""
    p_ver = _node_get(project_root, "version")
    t_ver = _node_get(template_root, "version")
    if not isinstance(p_ver, yaml.ScalarNode) or not isinstance(t_ver, yaml.ScalarNode):
        return
    t_val = _scalar(t_ver)
    if not t_val or _scalar(p_ver) == t_val:
        return
    if p_ver.start_mark.line != p_ver.end_mark.line:
        return
    line_idx = p_ver.start_mark.line
    line = p_lines[line_idx]
    if p_ver.style == "'" and "'" not in t_val:
        rendered = f"'{t_val}'"
    elif '"' not in t_val:
        rendered = f'"{t_val}"'
    else:
        rendered = yaml.safe_dump(t_val).strip()
    p_lines[line_idx] = (
        line[: p_ver.start_mark.column] + rendered + line[p_ver.end_mark.column :]
    )


def _missing_declaration_nodes(
    project_root: Any, template_root: Any, kind: str
) -> list[Any]:
    """Per aspect of both files: (aspect, project node, template seq, template items the project lacks)."""
    p_aspects = {
        _scalar(_node_get(a, "name")): a
        for a in _node_items(_node_get(project_root, "aspects"))
    }
    found = []
    for t_aspect in _node_items(_node_get(template_root, "aspects")):
        a_name = _scalar(_node_get(t_aspect, "name"))
        p_aspect = p_aspects.get(a_name)
        t_rels = _node_get(t_aspect, kind)
        if p_aspect is None or t_rels is None:
            continue
        p_rels = _node_get(p_aspect, kind)
        have = {_scalar(_node_get(x, "name")) for x in _node_items(p_rels)}
        missing = [
            x for x in _node_items(t_rels) if _scalar(_node_get(x, "name")) not in have
        ]
        if missing:
            found.append((a_name, p_aspect, t_rels, missing))
    return found


@implements("COM-2744.guard_reengineer_methodology", "COM-2744")
def refuse_reengineer_methodology(project_path: Path) -> str:
    """Why a reengineer run must not start on this methodology, journalled; "" when it may."""
    try:
        missing = missing_reengineer_types(project_path)
    except (FileNotFoundError, ValueError):
        return ""  # a custom methodology has no product template to compare with
    if not missing:
        return ""
    names = ", ".join(f"{aspect}.{name}" for aspect, name in missing)
    refusal = (
        f"methodology.yaml does not declare the types {names}; "
        "repair with: spec-editor methodology upgrade"
    )
    from src.tracing import emit_op_event

    emit_op_event(
        "reengineer/refused",
        "error",
        refusal,
        {"refusal": refusal},
        project_path=str(project_path),
        element_id="COM-2744",
        delivery=True,
        operation="guard_reengineer_methodology",
        outcome="error",
    )
    return refusal


@implements("COM-2743", "COM-2744")
def missing_reengineer_types(
    project_path: Path,
    templates_dir: Path | None = None,
    language: str | None = None,
) -> list[tuple[str, str]]:
    """Missing template element and relationship types needed by reengineer."""
    if templates_dir is None:
        from src.config._data_path import data_path

        templates_dir = data_path("methodologies")
    project_raw = _read_raw_methodology(project_path / "methodology.yaml")
    template = _template_for(project_raw, templates_dir, language)
    project_root = yaml.compose(
        (project_path / "methodology.yaml").read_text(encoding="utf-8")
    )
    template_root = yaml.compose(_read_template_text(template))
    return [
        (a_name or "", _scalar(_node_get(x, "name")) or "")
        for kind in ("element_types", "relationship_types")
        for a_name, _p, _t, missing in _missing_declaration_nodes(
            project_root, template_root, kind
        )
        for x in missing
    ]


def _node_get(node: Any, key: str) -> Any:
    """Value node of `key` in a YAML mapping node; None when absent."""
    if not isinstance(node, yaml.MappingNode):
        return None
    for k, v in node.value:
        if getattr(k, "value", None) == key:
            return v
    return None


def _node_items(node: Any) -> list[Any]:
    return list(node.value) if isinstance(node, yaml.SequenceNode) else []


def _scalar(node: Any) -> str | None:
    return getattr(node, "value", None)


def _content_end(lines: list[str], end: int, start: int) -> int:
    """Line index after the last content line of a node (no trailing blank/comment lines)."""
    end = min(end, len(lines))
    while end > start + 1 and (
        not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")
    ):
        end -= 1
    return end


def _dump_def(model: BaseModel, *always: str) -> dict[str, Any]:
    """``exclude_unset`` dump of a methodology def, plus the `always` keys."""
    out = model.model_dump(mode="json", exclude_unset=True)
    for key in always:
        out.setdefault(key, getattr(model, key))
    return out


@implements("COM-1156.export_effective_methodology")
def _export_effective_methodology_added(methodology: Methodology) -> dict[str, Any]:
    """Export the loaded methodology, kernel merged in, as plain data.


    Built from the pydantic models with ``exclude_unset``. Lists element-type
    attributes (name, title, type, required, values), relationship types
    (allowed source/target aspects, cardinality), common attributes and visual
    hints, and marks ``kernelAdded`` per aspect (the items the kernel merge
    added; common attributes are listed under the empty aspect name).
    """
    added: dict[str, list[str]] = {}
    for aspect, item in methodology._kernel_added:
        added.setdefault(aspect, []).append(item)
    attr_keys = ("name", "title", "type", "required", "values")
    aspects = []
    for asp in methodology.aspects:
        data = _dump_def(asp, "name", "title")
        data["elementTypes"] = [
            {
                **_dump_def(et, "name", "title"),
                "attributes": [_dump_def(a, *attr_keys) for a in et.attributes],
            }
            for et in asp.element_types
        ]
        data.pop("element_types", None)
        data["relationshipTypes"] = [
            _dump_def(
                rt, "name", "title", "source_aspects", "target_aspects", "cardinality"
            )
            for rt in asp.relationship_types
        ]
        data.pop("relationship_types", None)
        if asp.visual is not None:
            data["visual"] = asp.visual.model_dump(mode="json", exclude_unset=True)
        data["kernelAdded"] = added.get(asp.name, [])
        aspects.append(data)
    return {
        "name": methodology.name,
        "version": methodology.version,
        "commonAttributes": [
            _dump_def(a, *attr_keys) for a in methodology.common_attributes
        ],
        "aspects": aspects,
        "kernelAdded": added.get("", []),
    }


def _journal_kernel_items(
    methodology: Methodology, path: Path, added: list[tuple[str, str]]
) -> None:
    """Journal each addition once per project (never per load)."""
    project = path.parent
    if not (project / "project.yaml").is_file():
        return
    try:
        from src.journal import get_journal
        from src.journal.reader import JournalReader

        writer = get_journal(project)
        if writer is None:
            return
        kind = "methodology/kernel-item-added"
        seen = {
            (e.payload.get("aspect"), e.payload.get("item"))
            for e in _native_journal_iter(JournalReader(project), kinds=[kind])
            if e.payload.get("methodology") == methodology.name
        }
        for aspect, item in added:
            if (aspect, item) not in seen:
                writer.append(
                    kind,
                    {"methodology": methodology.name, "aspect": aspect, "item": item},
                )
    except Exception:  # bookkeeping must never fail a load
        logger.debug("kernel-item-added journalling failed", exc_info=True)


@implements("COM-1194")
def report_missing_kernel_item(
    methodology: Methodology, path: Path, missing: list[str]
) -> None:
    """Warn about missing kernel items at most once per process.


    The once-guard is also honoured by subprocesses of a run through the
    SPEC_EDITOR_KERNEL_WARNED env var. An item the code reads (a host
    attribute) is needed by a feature and is raised as an incident.
    """
    import os

    if not missing:
        return
    key = (str(path), "; ".join(missing))
    needed = [m for m in missing if m.startswith("host attribute")]
    if needed:
        try:
            from src.tracing import emit_op_event

            emit_op_event(
                "incident/kernel-item-missing",
                "error",
                "incident/kernel-item-missing",
                {"methodology": methodology.name, "items": needed},
                project_path=str(path.parent),
                element_id="COM-1194",
                delivery=True,
                operation="incident/kernel-item-missing",
                outcome="error",
            )
        except Exception:
            logger.debug("kernel incident emit failed", exc_info=True)
    if key in _KERNEL_WARNED or os.environ.get("SPEC_EDITOR_KERNEL_WARNED"):
        return
    _KERNEL_WARNED.add(key)
    os.environ["SPEC_EDITOR_KERNEL_WARNED"] = "1"
    logger.warning(
        "Methodology '%s' (%s) is missing kernel item(s) that "
        "spec-editor's own code depends on: %s. See "
        "data/methodologies/_kernel.yaml.",
        methodology.name,
        path,
        "; ".join(missing),
    )


_HOST_ATTRS_READ: set[str] = set()
#: Host attributes the stand placement reads; every methodology's host type declares them.
_PLACEMENT_ATTRS_READ: set[str] = set()


@implements(
    "REQ-488",
    note="the stand placement names the host attributes it reads; the methodology lint checks them",
)
def placement_attrs(*names: str) -> tuple[str, ...]:
    """Record ``names`` as host attributes the stand placement reads.

    :func:`check_kernel` then fails a methodology whose host type does not
    declare one of them, and the kernel itself (as for :func:`host_attr`).
    """
    _HOST_ATTRS_READ.update(names)
    _PLACEMENT_ATTRS_READ.update(names)
    return names


@implements("REQ-112", note="the code names a host attribute through this")
def host_attr(name: str) -> str:
    """Return host attribute `name` after checking the kernel declares it.


    call; the name is recorded so :func:`check_kernel` fails when the kernel
    host type does not declare it. Raises ``ValueError`` when the kernel is
    loadable and does not declare `name`.
    """
    kernel = _load_kernel()
    if kernel is not None and name not in _kernel_host_attrs(kernel):
        raise ValueError(f"host attribute '{name}' is not declared by the kernel")
    _HOST_ATTRS_READ.add(name)
    return name


def _kernel_host_attrs(kernel: Methodology) -> set[str]:
    return {
        a.name
        for asp in kernel.aspects
        for et in asp.element_types
        if et.name == "host"
        for a in et.attributes
    }


@implements(
    "REQ-488",
    "REQ-511",
    "COM-3039",
    "COM-3046",
    "COM-3046.declare_source_kind",
    "COM-3202",
    "COM-3202.ship_oss_lean_methodology",
    note="a name the placement reads must be declared with a stated absent-case meaning",
)
def check_kernel(methodology: Methodology) -> list[str]:
    """Return the kernel items (``data/methodologies/_kernel.yaml``) that
    `methodology` is missing.

    The kernel is the invariant part of the methodology spec-editor's own
    code depends on by name (aspects ``sources``/``implementation`` and
    the element/relationship types within them, plus ``common_attributes``
    such as ``operations`` (COM-537) — see
    ``data/methodologies/_kernel.yaml``). Every entry (aspect,
    element_type, relationship_type, common_attribute) declared there is
    expected to be present, by name, in `methodology`. Returns a list of
    human-readable descriptions of what's missing (empty list = kernel
    fully present, or the kernel file itself couldn't be loaded — never
    raises).
    """
    kernel = _load_kernel()
    if kernel is None:
        return []

    missing: list[str] = []
    declared_host = _kernel_host_attrs(kernel)
    for name in sorted(_HOST_ATTRS_READ - declared_host):
        missing.append(f"host attribute '{name}' is read by the code but not declared")
    own_host = [
        et
        for asp in methodology.aspects
        for et in asp.element_types
        if et.name == "host"
    ]
    if own_host:
        own = {a.name: a for et in own_host for a in et.attributes}
        for name in sorted(_PLACEMENT_ATTRS_READ):
            if name not in own:
                missing.append(
                    f"host attribute '{name}' is read by the stand placement but not declared by the methodology"
                )
            elif not (own[name].when_absent or "").strip():
                missing.append(
                    f"host attribute '{name}' is read by the stand placement but declares no absent-case meaning (when_absent)"
                )
    common_names = {a.name for a in methodology.common_attributes}
    for k_attr in kernel.common_attributes:
        if k_attr.name not in common_names:
            missing.append(f"common_attribute '{k_attr.name}' is missing")

    for k_aspect in kernel.aspects:
        aspect = get_aspect(methodology, k_aspect.name)
        if aspect is None:
            missing.append(f"aspect '{k_aspect.name}' is missing entirely")
            continue

        et_names = {et.name for et in aspect.element_types}
        for et in k_aspect.element_types:
            if et.name not in et_names:
                missing.append(
                    f"aspect '{k_aspect.name}': element_type '{et.name}' is missing"
                )

        rt_names = {rt.name for rt in aspect.relationship_types}
        for rt in k_aspect.relationship_types:
            if rt.name not in rt_names:
                missing.append(
                    f"aspect '{k_aspect.name}': relationship_type '{rt.name}' "
                    "is missing"
                )

    source_et = get_element_type(methodology, SOURCE_ASPECT, SOURCE_ELEMENT_TYPE)
    if source_et is not None:
        s_attrs = {a.name: a for a in source_et.attributes}
        s_kind_attr = s_attrs.get("kind")
        if s_kind_attr is None:
            missing.append(
                f"aspect '{SOURCE_ASPECT}': element_type '{SOURCE_ELEMENT_TYPE}' attribute 'kind' is missing"
            )
        else:
            declared_source_kinds = set(s_kind_attr.values or ())
            missing_source_kinds = [
                k for k in SOURCE_KINDS if k not in declared_source_kinds
            ]
            if missing_source_kinds:
                missing.append(
                    f"aspect '{SOURCE_ASPECT}': element_type '{SOURCE_ELEMENT_TYPE}' attribute 'kind' is missing values {missing_source_kinds}"
                )

    milestone_et = get_element_type(
        methodology, MILESTONE_ASPECT, MILESTONE_ELEMENT_TYPE
    )
    if milestone_et is not None:
        m_attrs = {a.name: a for a in milestone_et.attributes}
        kind_attr = m_attrs.get("kind")
        if kind_attr is None:
            missing.append(
                f"aspect '{MILESTONE_ASPECT}': element_type '{MILESTONE_ELEMENT_TYPE}' attribute 'kind' is missing"
            )
        else:
            if not kind_attr.required:
                missing.append(
                    f"aspect '{MILESTONE_ASPECT}': element_type '{MILESTONE_ELEMENT_TYPE}' attribute 'kind' must be required"
                )
            declared_kinds = set(kind_attr.values or ())
            missing_kinds = [k for k in MILESTONE_KINDS if k not in declared_kinds]
            if missing_kinds:
                missing.append(
                    f"aspect '{MILESTONE_ASPECT}': element_type '{MILESTONE_ELEMENT_TYPE}' attribute 'kind' is missing values {missing_kinds}"
                )
        if "target" not in m_attrs:
            missing.append(
                f"aspect '{MILESTONE_ASPECT}': element_type '{MILESTONE_ELEMENT_TYPE}' attribute 'target' is missing"
            )

    return missing


SOURCE_ASPECT = "sources"
SOURCE_ELEMENT_TYPE = "source"
SOURCE_KINDS: tuple[str, ...] = ("feature", "bug", "technical", "check")


@implements("COM-3046", "COM-3046.declare_source_kind")
def declare_source_kind(methodology: Methodology) -> Methodology:
    """Ensure `methodology` declares `kind` with allowed values on `sources.source`.

    Idempotent: preserves existing declarations and completes any missing
    allowed values (`feature`, `bug`, `technical`, `check`).
    """
    sources = get_aspect(methodology, SOURCE_ASPECT)
    if sources is None:
        sources = AspectDef(
            name=SOURCE_ASPECT,
            title="Source Requirements",
            description="Original requirements and traceability anchors.",
        )
        methodology.aspects.append(sources)

    existing_et = next(
        (et for et in sources.element_types if et.name == SOURCE_ELEMENT_TYPE),
        None,
    )
    kind_def = AttributeDef(
        name="kind",
        type="string",
        values=list(SOURCE_KINDS),
        title="Source kind: feature, bug, technical or check",
    )
    if existing_et is None:
        sources.element_types.append(
            ElementTypeDef(
                name=SOURCE_ELEMENT_TYPE,
                title="Source Requirement",
                parent=None,
                attributes=[kind_def],
            )
        )
    else:
        existing_kind = next(
            (a for a in existing_et.attributes if a.name == "kind"),
            None,
        )
        if existing_kind is None:
            existing_et.attributes.append(kind_def)
        elif not existing_kind.values:
            existing_kind.values = list(SOURCE_KINDS)
        else:
            missing_vals = [k for k in SOURCE_KINDS if k not in existing_kind.values]
            if missing_vals:
                existing_kind.values = [*existing_kind.values, *missing_vals]

    return methodology


MILESTONE_ASPECT = "sources"
MILESTONE_ELEMENT_TYPE = "milestone"
MILESTONE_INCLUDES_REL = "includes"
MILESTONE_KINDS: tuple[str, ...] = ("release", "beta", "demo", "checkpoint")
MILESTONE_DEFAULT_TARGET_ASPECTS: tuple[str, ...] = (
    "sources",
    "modules",
    "user_scenarios",
    "user_interface",
    "data_entities",
    "non_functional",
    "implementation",
    "metrics",
)
RELEASE_2_0_MILESTONE_ID = "M-2.0"
RELEASE_2_0_SCOPE: dict[str, tuple[str, ...]] = {
    "full_test_suite": ("REQ-294",),
    "screencasts_and_gallery": ("REQ-284", "REQ-285", "REQ-201", "REQ-286"),
    "native_core_benchmark": ("COM-2000",),
    "vscode_extension": ("COM-2021", "COM-2022", "COM-2024", "COM-2026"),
    "final_checks": ("COM-2054", "COM-642", "COM-2025"),
}


@implements("COM-3039")
class MilestoneGateResult(BaseModel):
    """Outcome of evaluating a milestone's acceptance gate."""

    milestone_id: str
    passed: bool
    included_total: int
    confirmed_ids: list[str] = Field(default_factory=list)
    unconfirmed_ids: list[str] = Field(default_factory=list)
    missing_ids: list[str] = Field(default_factory=list)
    own_checks_passed: bool = True
    failed_checks: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


def _milestone_attributes() -> list[AttributeDef]:
    return [
        AttributeDef(
            name="kind",
            type="string",
            required=True,
            values=list(MILESTONE_KINDS),
            title="Milestone kind: release, beta, demo or checkpoint",
        ),
        AttributeDef(
            name="target",
            type="string",
            title="Target date or condition for the milestone",
        ),
        AttributeDef(
            name="acceptance",
            type="list",
            title="Milestone acceptance checks that must pass for its gate",
        ),
    ]


@implements("COM-3039", "COM-3039.declare_milestone_type")
def declare_milestone_type(methodology: Methodology) -> Methodology:
    """Ensure `methodology` declares the `milestone` type and `includes` link in `sources`.

    Idempotent: preserves existing declarations and completes any missing
    milestone attributes (`kind`, `target`, `acceptance`), the `includes`
    relationship type, and `requirement_form.allowed_parents["sources.milestone"]`.
    """
    sources = get_aspect(methodology, MILESTONE_ASPECT)
    if sources is None:
        sources = AspectDef(
            name=MILESTONE_ASPECT,
            title="Source Requirements",
            description="Original requirements and milestone scope anchors.",
        )
        methodology.aspects.append(sources)

    existing_et = next(
        (et for et in sources.element_types if et.name == MILESTONE_ELEMENT_TYPE),
        None,
    )
    if existing_et is None:
        sources.element_types.append(
            ElementTypeDef(
                name=MILESTONE_ELEMENT_TYPE,
                title="Milestone",
                parent=None,
                attributes=_milestone_attributes(),
            )
        )
    else:
        existing_attrs = {a.name: a for a in existing_et.attributes}
        for attr in _milestone_attributes():
            if attr.name not in existing_attrs:
                existing_et.attributes.append(attr)
            elif attr.name == "kind":
                existing_kind = existing_attrs["kind"]
                existing_kind.required = True
                if not existing_kind.values:
                    existing_kind.values = list(MILESTONE_KINDS)

    target_aspects = list(MILESTONE_DEFAULT_TARGET_ASPECTS)
    for asp in methodology.aspects:
        if asp.name not in target_aspects:
            target_aspects.append(asp.name)

    if not any(rt.name == MILESTONE_INCLUDES_REL for rt in sources.relationship_types):
        sources.relationship_types.append(
            RelationshipTypeDef(
                name=MILESTONE_INCLUDES_REL,
                title="Milestone includes an element required for its scope (COM-3039)",
                source_aspects=[MILESTONE_ASPECT],
                target_aspects=target_aspects,
                cardinality="many-to-many",
            )
        )

    if methodology.requirement_form is not None:
        key = qualified_type(MILESTONE_ASPECT, MILESTONE_ELEMENT_TYPE)
        if key not in methodology.requirement_form.allowed_parents:
            methodology.requirement_form.allowed_parents[key] = []

    return methodology


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_milestone_includes(milestone: Any) -> list[str]:
    rels = _field(milestone, "relationships") or {}
    entries = rels.get(MILESTONE_INCLUDES_REL, []) if isinstance(rels, Mapping) else []
    targets: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if isinstance(entry, str):
            target = entry
        elif isinstance(entry, Mapping):
            target = str(entry.get("target") or "")
        else:
            target = str(getattr(entry, "target", "") or "")
        if target and target not in seen:
            seen.add(target)
            targets.append(target)
    return targets


def _build_element_lookup(
    elements: Mapping[str, Any] | Iterable[Any] | Any,
) -> tuple[Mapping[str, Any] | None, Any | None]:
    if isinstance(elements, Mapping):
        return elements, None
    if hasattr(elements, "read_element") and callable(elements.read_element):
        return None, elements
    if isinstance(elements, Iterable):
        lookup: dict[str, Any] = {}
        for el in elements:
            el_id = str(_field(el, "id", "") or "")
            if el_id:
                lookup[el_id] = el
        return lookup, None
    return {}, None


def _element_status_value(element: Any) -> str:
    raw = _field(element, "status", "")
    if hasattr(raw, "value"):
        return str(raw.value)
    return str(raw)


def _evaluate_own_checks(
    milestone: Any,
    own_checks_passed: bool | Mapping[str, bool] | None,
) -> tuple[bool, list[str]]:
    attrs = _field(milestone, "attributes") or {}
    raw_criteria = attrs.get("acceptance") if isinstance(attrs, Mapping) else None
    criteria = list(raw_criteria) if isinstance(raw_criteria, list) else []
    declared_ids = [
        str(c.get("id") or f"AC-{idx}") if isinstance(c, Mapping) else f"AC-{idx}"
        for idx, c in enumerate(criteria, start=1)
    ]

    if isinstance(own_checks_passed, bool):
        if own_checks_passed:
            return True, []
        return False, declared_ids or ["acceptance"]

    if isinstance(own_checks_passed, Mapping):
        failed: list[str] = []
        for cid in declared_ids:
            if not bool(own_checks_passed.get(cid, False)):
                failed.append(cid)
        for cid, ok in own_checks_passed.items():
            key = str(cid)
            if not bool(ok) and key not in failed:
                failed.append(key)
        return (len(failed) == 0), failed

    if not criteria:
        return True, []

    failed = []
    for cid, entry in zip(declared_ids, criteria):
        if isinstance(entry, Mapping):
            passed_flag = entry.get("passed")
            status_val = str(entry.get("status") or "").lower()
            if passed_flag is True or status_val == "passed":
                continue
        failed.append(cid)
    return (len(failed) == 0), failed


@implements("COM-3039", "COM-3039.evaluate_milestone_gate")
def evaluate_milestone_gate(
    milestone: Any,
    elements: Mapping[str, Any] | Iterable[Any] | Any,
    *,
    own_checks_passed: bool | Mapping[str, bool] | None = None,
) -> MilestoneGateResult:
    """Evaluate a milestone's acceptance gate.

    Passes only when `milestone` is a milestone element, every element linked
    via `includes` exists and has status `confirmed`, and the milestone's own
    acceptance checks have passed.
    """
    milestone_id = str(_field(milestone, "id", "") or "")
    element_type = str(_field(milestone, "element_type", "") or "")
    reasons: list[str] = []

    if element_type != MILESTONE_ELEMENT_TYPE:
        reasons.append(
            f"element '{milestone_id}' has type '{element_type}', expected '{MILESTONE_ELEMENT_TYPE}'"
        )

    included_ids = _extract_milestone_includes(milestone)
    lookup, storage = _build_element_lookup(elements)

    confirmed_ids: list[str] = []
    unconfirmed_ids: list[str] = []
    missing_ids: list[str] = []

    for target_id in included_ids:
        if lookup is not None:
            target = lookup.get(target_id)
        elif storage is not None:
            try:
                target = storage.read_element(target_id)
            except (KeyError, FileNotFoundError):
                target = None
        else:
            target = None
        if target is None:
            missing_ids.append(target_id)
            reasons.append(f"included element '{target_id}' is missing")
            continue
        status = _element_status_value(target)
        if status == "confirmed":
            confirmed_ids.append(target_id)
        else:
            unconfirmed_ids.append(target_id)
            reasons.append(
                f"included element '{target_id}' is '{status}', expected 'confirmed'"
            )

    own_ok, failed_checks = _evaluate_own_checks(milestone, own_checks_passed)
    if not own_ok:
        reasons.append(
            f"milestone own acceptance checks failed: {', '.join(failed_checks)}"
        )

    return MilestoneGateResult(
        milestone_id=milestone_id,
        passed=len(reasons) == 0,
        included_total=len(included_ids),
        confirmed_ids=confirmed_ids,
        unconfirmed_ids=unconfirmed_ids,
        missing_ids=missing_ids,
        own_checks_passed=own_ok,
        failed_checks=failed_checks,
        reasons=reasons,
    )


@implements("REQ-516")
def build_release_2_0_milestone() -> Any:
    """Build the canonical M-2.0 release milestone element holding release 2.0 scope."""
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    included: list[RelationshipEntry] = [
        RelationshipEntry(role=MILESTONE_INCLUDES_REL, target=eid)
        for group_ids in RELEASE_2_0_SCOPE.values()
        for eid in group_ids
    ]
    return Element(
        id=RELEASE_2_0_MILESTONE_ID,
        aspect=MILESTONE_ASPECT,
        element_type=MILESTONE_ELEMENT_TYPE,
        title="Release 2.0",
        status=ElementStatus.REVIEWED,
        attributes={
            "kind": "release",
            "target": "Release 2.0",
        },
        relationships={MILESTONE_INCLUDES_REL: included},
        content=(
            "Release 2.0 milestone scope covering the full test suite (REQ-294), "
            "the two screencasts and the release gallery (REQ-284, REQ-285, REQ-201, REQ-286), "
            "the native core benchmark (COM-2000), the VS Code extension "
            "(COM-2021, COM-2022, COM-2024, COM-2026), and the final release checks "
            "(COM-2054, COM-642, COM-2025)."
        ),
    )


@implements("REQ-516")
def ensure_release_2_0_milestone(storage: Any) -> Any:
    """Return M-2.0 from `storage`, writing the canonical milestone if absent."""
    try:
        existing = storage.read_element(RELEASE_2_0_MILESTONE_ID)
    except (KeyError, FileNotFoundError):
        existing = None
    if existing is not None:
        return existing
    milestone = build_release_2_0_milestone()
    storage.write_element(milestone)
    return milestone


def load_kernel() -> Methodology | None:
    """Public wrapper around :func:`_load_kernel` — the kernel methodology
    object (``data/methodologies/_kernel.yaml``), for callers outside this
    module that need the actual kernel aspects/types (not just
    :func:`check_kernel`'s missing-items diff), e.g.
    ``src.config.methodology_gen.MethodologyGenerator`` (contract 6.5c),
    which merges the kernel's own aspects into a generated methodology.
    """
    return _load_kernel()


@lru_cache(maxsize=1)
def _load_kernel() -> Methodology | None:
    """Load and cache ``data/methodologies/_kernel.yaml``.

    Returns ``None`` (rather than raising) if the kernel file is absent or
    invalid — ``check_kernel`` then reports nothing missing, since without
    a kernel to compare against there is nothing meaningful to check.
    """
    from src.config._data_path import data_path

    kernel_path = data_path("methodologies") / "_kernel.yaml"
    if not kernel_path.exists():
        return None
    try:
        with open(kernel_path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict):
            return None
        if "version" in data and not isinstance(data["version"], str):
            data["version"] = str(data["version"])
        return Methodology(**data)
    except Exception:
        logger.warning(
            "Could not load kernel methodology from %s", kernel_path, exc_info=True
        )
        return None


def get_aspect(methodology: Methodology, name: str) -> AspectDef | None:
    """Find an aspect by name."""
    for aspect in methodology.aspects:
        if aspect.name == name:
            return aspect
    return None


def get_relationship_type(
    methodology: Methodology, name: str
) -> RelationshipTypeDef | None:
    """Find a relationship type by name (search across all aspects)."""
    for aspect in methodology.aspects:
        for rt in aspect.relationship_types:
            if rt.name == name:
                return rt
    return None


@implements("COM-3048", "COM-3048.declare_required_cross_aspect_links")
def get_required_cross_aspect_relationships(
    methodology: Methodology, aspect_name: str
) -> list[RelationshipTypeDef]:
    """Return required cross-aspect relationship types applicable to ``aspect_name``.

    A relationship type applies when ``rt.required`` is True, ``aspect_name``
    is in ``rt.source_aspects``, and ``rt.target_aspects`` includes at least
    one aspect other than ``aspect_name``.
    """
    return [
        rt
        for aspect in methodology.aspects
        for rt in aspect.relationship_types
        if rt.required
        and aspect_name in rt.source_aspects
        and any(target != aspect_name for target in rt.target_aspects)
    ]


def get_root_types(methodology: Methodology) -> set[str]:
    """Return all element types that are root-level (no parent required).

    Derived from :func:`get_hierarchy` per aspect: a type is root-level
    when its hierarchy entry maps to parent ``None`` — either because the
    methodology author declared it a root explicitly (``parent: null``),
    or because the aspect has no declared parents at all and it's the
    first element_type in declaration order (the legacy heuristic
    ``get_hierarchy`` itself falls back to). This honors an aspect's
    declared hierarchy instead of re-deriving a third, independent notion
    of "root" here.
    """
    roots: set[str] = set()
    for aspect in methodology.aspects:
        hierarchy = get_hierarchy(methodology, aspect.name)
        roots.update(
            type_name for type_name, parent in hierarchy.items() if parent is None
        )
    return roots


def get_leaf_types(methodology: Methodology, aspect_name: str) -> set[str]:
    """Element types in ``aspect_name`` that no other type is a child of.

    The mirror of :func:`get_root_types`, and derived the same way: from
    the aspect's own :func:`get_hierarchy`, so the methodology stays the
    single place where structure is declared. For the bundled waterfall
    methodology this yields ``component`` (modules), ``step``
    (user_scenarios), ``control`` (user_interface), ``field``
    (data_entities) and ``requirement`` (non_functional).

    This exists because "trace and measure coverage against leaves, not
    intermediate nodes" is a real rule of the product that had been
    encoded, in one consumer only, as an ``id.startswith("MOD-")`` test.
    An id prefix cannot express it: on the spec-editor project's own
    specification that test reached 12 of the 107 intermediate elements,
    while the hierarchy the methodology already declares identifies all
    of them. Consumers that need the rule should ask here rather than
    re-derive a fourth notion of "leaf".
    """
    hierarchy = get_hierarchy(methodology, aspect_name)
    parents = {parent for parent in hierarchy.values() if parent}
    return {type_name for type_name in hierarchy if type_name not in parents}


def get_hierarchy(methodology: Methodology, aspect_name: str) -> dict[str, str | None]:
    """Return parent→child hierarchy for an aspect.

    Two modes, chosen per-aspect:

    - **Declared**: if ANY element type in the aspect declares ``parent``
      (explicitly, including ``parent: null``), the hierarchy is built
      ONLY from those declarations. Undeclared types (no ``parent`` key
      at all) are treated as roots (``None``). This is the methodology
      author stating the hierarchy directly — nothing is inferred.
    - **Heuristic** (backward compatible): if NO element type in the
      aspect declares ``parent``, fall back to the legacy behavior —
      the first element_type is top-level, and each subsequent type is
      the child of the previous one in declaration order.

    Returns dict: {child_type: parent_type_or_None}
    e.g. for user_interface: {"screen": "section", "widget": "screen", "control": "widget", "section": None}
    """
    aspect = get_aspect(methodology, aspect_name)
    if not aspect:
        return {}

    if any(et.has_declared_parent() for et in aspect.element_types):
        return {et.name: et.parent for et in aspect.element_types}

    # All element types start as potential top-level
    hierarchy: dict[str, str | None] = {et.name: None for et in aspect.element_types}

    # Heuristic: element types are listed top-down in methodology
    types_in_order = [et.name for et in aspect.element_types]
    for i in range(1, len(types_in_order)):
        parent_type = types_in_order[i - 1]
        child_type = types_in_order[i]
        if hierarchy.get(child_type) is None:
            hierarchy[child_type] = parent_type

    return hierarchy


def get_element_type(
    methodology: Methodology, aspect_name: str, type_name: str
) -> ElementTypeDef | None:
    """Find an element type in the specified aspect."""
    aspect = get_aspect(methodology, aspect_name)
    if aspect is None:
        return None
    for et in aspect.element_types:
        if et.name == type_name:
            return et
    return None


def format_methodology(methodology: Methodology) -> str:
    """Format methodology into readable text for agent prompts."""

    lines = [
        f"Methodology: {methodology.name} v{methodology.version}",
        f"Description: {methodology.description}" if methodology.description else "",
        "",
    ]

    for aspect in methodology.aspects:
        lines.append(f"## Aspect: {aspect.title} ({aspect.name})")
        if aspect.description:
            lines.append(f"  {aspect.description}")
            lines.append("")
        if aspect.element_types:
            lines.append("  Element types:")
            for et in aspect.element_types:
                lines.append(f"    - {et.name}: {et.title}")
                for attr in et.attributes:
                    lines.append(f"      • {attr.name} ({attr.type}): {attr.title}")

        if aspect.relationship_types:
            lines.append("  Relationship types:")
            for rt in aspect.relationship_types:
                src = ", ".join(rt.source_aspects)
                tgt = ", ".join(rt.target_aspects)
                lines.append(
                    f"    - {rt.name}: {rt.title} [{rt.cardinality}] {src} → {tgt}"
                )
        lines.append("")

    if methodology.skills:
        lines.append(f"Agent skills: {', '.join(methodology.skills)}")

    if methodology.roles:
        lines.append("")
        lines.append("Roles:")
        for role in methodology.roles:
            marker = " [analysis]" if role.analysis else ""
            skills_part = f" — skills: {', '.join(role.skills)}" if role.skills else ""
            lines.append(f"  - {role.name} ({role.title}){marker}{skills_part}")

    return "\n".join(lines)


def _export_attribute(attr: AttributeDef) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": attr.name,
        "title": attr.title,
        "type": attr.type,
        "required": attr.required,
        "values": attr.values,
    }
    if attr.when_absent is not None:
        out["when_absent"] = attr.when_absent
    return out


@implements("MOD-005")
def export_effective_methodology(methodology: Methodology) -> dict[str, Any]:
    """Export the loaded methodology, kernel already merged in, as plain data.


    Lists element-type attributes, relationship types (allowed source/target
    aspects, cardinality), common attributes and visual hints (dumped from the
    pydantic models with ``exclude_unset``), and marks ``kernelAdded`` per
    aspect: True when the aspect is declared by the kernel.
    """
    kernel = _load_kernel()
    kernel_aspects = {a.name for a in kernel.aspects} if kernel is not None else set()
    aspects: list[dict[str, Any]] = []
    for aspect in methodology.aspects:
        aspects.append(
            {
                "name": aspect.name,
                "title": aspect.title,
                "defaultDiagram": aspect.default_diagram,
                "kernelAdded": aspect.name in kernel_aspects,
                "elementTypes": [
                    {
                        "name": et.name,
                        "title": et.title,
                        "parent": et.parent,
                        "attributes": [_export_attribute(a) for a in et.attributes],
                    }
                    for et in aspect.element_types
                ],
                "relationshipTypes": [
                    {
                        "name": rt.name,
                        "title": rt.title,
                        "sourceAspects": list(rt.source_aspects),
                        "targetAspects": list(rt.target_aspects),
                        "cardinality": rt.cardinality,
                    }
                    for rt in aspect.relationship_types
                ],
                "visual": (
                    aspect.visual.model_dump(exclude_unset=True, exclude_none=True)
                    if aspect.visual is not None
                    else None
                ),
            }
        )
    return {
        "name": methodology.name,
        "version": methodology.version,
        "commonAttributes": [
            _export_attribute(a) for a in methodology.common_attributes
        ],
        "aspects": aspects,
    }


# ------------------------------------------------------------------
# Methodology Manager — discover and list available methodologies
# ------------------------------------------------------------------


@implements("COM-3093")
class MethodologyManager:
    """Discovers and manages installed methodologies and methodology modules.

    Scans the methodologies/ directory for YAML files, optional modular
    packages under methodologies/modules/ and any configured ``modules_dirs``,
    and the built-in methodology.yaml in the project root.
    """

    def __init__(
        self,
        methodologies_dir: Path | None = None,
        modules_dirs: Iterable[Path] | None = None,
    ):
        if methodologies_dir is None:
            from src.config._data_path import data_path

            methodologies_dir = data_path("methodologies")
        self._methodologies_dir = Path(methodologies_dir)
        self._modules_dirs: tuple[Path, ...] = tuple(
            Path(d) for d in (modules_dirs or ())
        )

    @property
    def methodologies_dir(self) -> Path:
        return self._methodologies_dir

    @property
    def modules_dirs(self) -> tuple[Path, ...]:
        return self._modules_dirs

    def _module_roots(self) -> list[Path]:
        roots: list[Path] = []
        bundled_modules = self._methodologies_dir / "modules"
        if bundled_modules.is_dir():
            roots.append(bundled_modules)
        for mod_dir in self._modules_dirs:
            if mod_dir.is_dir() and mod_dir not in roots:
                roots.append(mod_dir)
        return roots

    def is_module_path(self, path: Path) -> bool:
        """Return True if ``path`` was discovered inside a methodology modules root."""
        resolved = path.resolve()
        for root in self._module_roots():
            try:
                resolved.relative_to(root.resolve())
                return True
            except ValueError:
                continue
        return False

    def _discover_files(self) -> dict[str, Path]:
        discovered: dict[str, Path] = {}
        if self._methodologies_dir.is_dir():
            for path in sorted(self._methodologies_dir.glob("*.yaml")):
                if path.stem.startswith("_"):
                    continue
                discovered[path.stem] = path

        try:
            from src.config._data_path import data_path

            is_default_dir = (
                self._methodologies_dir.resolve()
                == data_path("methodologies").resolve()
            )
        except OSError:
            is_default_dir = False
        if is_default_dir:
            for plugin_dir in _plugin_methodology_dirs():
                for path in sorted(plugin_dir.glob("*.yaml")):
                    if path.stem.startswith("_"):
                        continue
                    discovered.setdefault(path.stem, path)

        for root in self._module_roots():
            for entry in sorted(root.iterdir()):
                if entry.name.startswith("_"):
                    continue
                if entry.is_file() and entry.suffix == ".yaml":
                    discovered.setdefault(entry.stem, entry)
                elif entry.is_dir():
                    for yaml_file in sorted(entry.glob("*.yaml")):
                        if yaml_file.stem.startswith("_"):
                            continue
                        if yaml_file.stem == "methodology":
                            key = entry.name
                        elif yaml_file.stem.startswith("methodology-"):
                            suffix = yaml_file.stem[len("methodology-") :]
                            key = f"{entry.name}-{suffix}"
                        else:
                            key = yaml_file.stem
                        discovered.setdefault(key, yaml_file)

        return discovered

    def list_available(self) -> list[str]:
        """List all discovered methodology names.

        Returns names like ['waterfall', 'agile', 'api_first']. Files
        whose stem starts with ``_`` (e.g. ``_kernel.yaml``) are internal
        building blocks, not selectable methodologies, and are excluded.
        """
        return list(self._discover_files().keys())

    def find(self, name: str) -> Path | None:
        """Find a methodology file by name (without .yaml extension).

        Searches:
        1. methodologies/{name}.yaml and discovered module packages
        2. methodology.yaml in project root (for 'waterfall' default)

        Returns the Path if found, None otherwise.
        """
        discovered = self._discover_files()
        if name in discovered:
            return discovered[name]

        # Fallback: root methodology.yaml or bundled 'software' alias for 'waterfall'
        if name == "waterfall":
            root_candidate = self._methodologies_dir.parent / "methodology.yaml"
            if root_candidate.is_file():
                return root_candidate
            if "software" in discovered:
                return discovered["software"]

        return None

    def load(self, name: str) -> Methodology:
        """Load a methodology by name.

        Raises:
            FileNotFoundError: methodology not found
            ValueError: invalid YAML structure
        """
        path = self.find(name)
        if path is None:
            available = ", ".join(self.list_available())
            raise FileNotFoundError(
                f"Methodology '{name}' not found. Available: {available}"
            )
        return load_methodology(path)

    @implements("COM-3203")
    def get_default(self) -> Methodology:
        """Load the software OSS default methodology."""
        return self.load(OSS_DEFAULT_METHODOLOGY)


OSS_DEFAULT_METHODOLOGY = "software"
COMMERCIAL_SPEC_PACK_METHODOLOGIES: tuple[str, ...] = (
    "waterfall",
    "archimate",
    "1c",
    "trlc",
)


@implements("COM-3203")
def resolve_oss_methodology_bundle(
    methodologies_dir: Path | None = None,
    modules_dirs: Iterable[Path] | None = None,
) -> dict[str, Any]:
    """Resolve the OSS methodology bundle and commercial Spec-Pack paths.

    Returns the kernel path, the lean OSS default methodology name and path,
    and any heavyweight methodologies (waterfall, archimate, 1c, trlc)
    discovered as Spec-Packs under ``modules_dirs``.
    """
    mgr = MethodologyManager(
        methodologies_dir=methodologies_dir,
        modules_dirs=modules_dirs,
    )
    kernel_path = mgr.methodologies_dir / "_kernel.yaml"
    default_path = mgr.find(OSS_DEFAULT_METHODOLOGY)
    discovered = mgr._discover_files()
    spec_packs: dict[str, Path] = {}
    for name, path in discovered.items():
        if name in COMMERCIAL_SPEC_PACK_METHODOLOGIES and mgr.is_module_path(path):
            spec_packs[name] = path
    return {
        "kernel": kernel_path if kernel_path.is_file() else None,
        "default_methodology": OSS_DEFAULT_METHODOLOGY,
        "default_path": default_path,
        "spec_packs": spec_packs,
        "heavyweight_methodologies": COMMERCIAL_SPEC_PACK_METHODOLOGIES,
    }


# Reviewed storage-read seams; policy remains in the functions above.
_native_source_policy(
    _journal_kernel_items,
    "07ba0c07361ec945b41fc96a6ca172a33072a43517332852276390feec41592e",
    "04c04d65737c192fdffd7456b0ea17edcecd59b0545ee5946329e6d757a9e2ca",
)

from src.config.requirements_module import (  # noqa: E402, F401
    RequirementsModule,
    RequirementsModuleElement,
    RequirementsModuleReferenceCode,
    RequirementsModuleValidationError,
    RequirementsModuleValidationResult,
    load_requirements_module,
    validate_requirements_module,
)
