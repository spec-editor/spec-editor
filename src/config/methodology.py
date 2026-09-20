"""Loading and validation of methodology (methodology.yaml)."""

import logging
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

logger = logging.getLogger(__name__)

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

    def has_declared_parent(self) -> bool:
        """True if `parent:` was explicitly present for this element type.

        True for both ``parent: null`` (explicit root) and
        ``parent: <type>`` (explicit child) — false only when the
        ``parent`` key was absent altogether (undeclared).
        """
        return "parent" in self.model_fields_set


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


class AspectDef(BaseModel):
    """Definition of an aspect in the methodology."""

    name: str
    title: str
    description: str = ""
    default_diagram: str | None = None
    element_types: list[ElementTypeDef] = Field(default_factory=list)
    relationship_types: list[RelationshipTypeDef] = Field(default_factory=list)


class RoleDef(BaseModel):
    """Definition of an agent role declared by the methodology.

    Roles connect the methodology's domain vocabulary (``aspects``) to the
    agent registry (``src/agents/registry.py``'s ``RoleSpec`` mirrors this
    shape, tagged with a ``source``). ``skills`` name entries from
    ``skills.yaml``/``data/skills/*.yaml`` — resolved at runtime, and a
    name not (yet) defined there is *not* an error here (skills.yaml may
    define it later, or a project may add it); see
    ``Methodology._validate_roles`` below for what IS validated (role name
    uniqueness and that every ``aspects`` entry names an aspect of this
    same methodology).
    """

    name: str
    title: str
    description: str = ""
    skills: list[str] = Field(default_factory=list)
    aspects: list[str] = Field(default_factory=list)
    llm_profile: str | None = None
    analysis: bool = Field(
        default=False,
        description=(
            "Participates in the analytical supervisor's rounds "
            "(src/agents/supervisor_graph.py rule 3)."
        ),
    )
    tools: list[str] = Field(default_factory=list)


class Methodology(BaseModel):
    """Methodology — full description of the requirements structure."""

    name: str
    version: str = "1.0"
    description: str = ""
    domain: str = ""
    tags: list[str] = Field(default_factory=list)
    aspects: list[AspectDef] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    roles: list[RoleDef] = Field(default_factory=list)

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
        ``deployment.status`` -> ``deployment.deploy_status``) — hard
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
    def _validate_roles(self) -> "Methodology":
        """Role names must be unique, and every role's ``aspects`` must
        name an aspect of THIS methodology (error — unlike ``skills``,
        which are allowed to reference names not yet declared anywhere,
        since ``skills.yaml``/``data/skills/*.yaml`` may define them).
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


# ------------------------------------------------------------------
# Loading and helper functions
# ------------------------------------------------------------------


def load_methodology(path: Path) -> Methodology:
    """Load methodology from a YAML file.

    Raises:
        FileNotFoundError: file not found
        ValueError: invalid YAML or structure
    """
    if not path.exists():
        raise FileNotFoundError(f"Methodology file not found: {path}")

    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if data is None:
        raise ValueError(f"Methodology file is empty: {path}")

    # Coerce version to string (YAML parses "1.0" as float, but model expects str)
    if "version" in data and not isinstance(data["version"], str):
        data["version"] = str(data["version"])

    methodology = Methodology(**data)

    # Kernel check (6.5a) — a warning, never a load failure. Skipped for
    # the kernel file itself (and any other "_"-prefixed methodology,
    # e.g. future partials) to avoid loading _kernel.yaml re-entrantly.
    if not path.stem.startswith("_"):
        missing = check_kernel(methodology)
        if missing:
            logger.warning(
                "Methodology '%s' (%s) is missing kernel item(s) that "
                "spec-editor's own code depends on: %s. See "
                "data/methodologies/_kernel.yaml.",
                methodology.name,
                path,
                "; ".join(missing),
            )

    return methodology


def check_kernel(methodology: Methodology) -> list[str]:
    """Return the kernel items (``data/methodologies/_kernel.yaml``) that
    `methodology` is missing.

    The kernel is the invariant part of the methodology spec-editor's own
    code depends on by name (aspects ``sources``/``implementation`` and
    the element/relationship types within them — see
    ``data/methodologies/_kernel.yaml``). Every entry (aspect,
    element_type, relationship_type) declared there is expected to be
    present, by name, in `methodology`. Returns a list of human-readable
    descriptions of what's missing (empty list = kernel fully present, or
    the kernel file itself couldn't be loaded — never raises).
    """
    kernel = _load_kernel()
    if kernel is None:
        return []

    missing: list[str] = []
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

    return missing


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
        logger.warning("Could not load kernel methodology from %s", kernel_path, exc_info=True)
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


# ------------------------------------------------------------------
# Methodology Manager — discover and list available methodologies
# ------------------------------------------------------------------


class MethodologyManager:
    """Discovers and manages installed methodologies.

    Scans the methodologies/ directory for YAML files and the built-in
    methodology.yaml in the project root.
    """

    def __init__(self, methodologies_dir: Path | None = None):
        if methodologies_dir is None:
            from src.config._data_path import data_path

            methodologies_dir = data_path("methodologies")
        self._methodologies_dir = methodologies_dir

    @property
    def methodologies_dir(self) -> Path:
        return self._methodologies_dir

    def list_available(self) -> list[str]:
        """List all discovered methodology names.

        Returns names like ['waterfall', 'agile', 'api_first']. Files
        whose stem starts with ``_`` (e.g. ``_kernel.yaml``) are internal
        building blocks, not selectable methodologies, and are excluded.
        """
        names: list[str] = []
        if self._methodologies_dir.is_dir():
            for path in sorted(self._methodologies_dir.glob("*.yaml")):
                if path.stem.startswith("_"):
                    continue
                names.append(path.stem)
        return names

    def find(self, name: str) -> Path | None:
        """Find a methodology file by name (without .yaml extension).

        Searches:
        1. methodologies/{name}.yaml
        2. methodology.yaml in project root (for 'waterfall' default)

        Returns the Path if found, None otherwise.
        """
        # Check methodologies/ directory
        candidate = self._methodologies_dir / f"{name}.yaml"
        if candidate.is_file():
            return candidate

        # Fallback: root methodology.yaml for 'waterfall'
        if name == "waterfall":
            root_candidate = self._methodologies_dir.parent / "methodology.yaml"
            if root_candidate.is_file():
                return root_candidate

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

    def get_default(self) -> Methodology:
        """Load the default methodology (waterfall)."""
        return self.load("waterfall")
