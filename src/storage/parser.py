"""Parser for .md files with YAML frontmatter for requirements elements."""

from __future__ import (
    annotations,  # operator hotfix 20.10 (import cycle, Codex task 22)
)

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,  # operator hotfix 20.10 (import cycle, Codex task 22)
    Any,
)

import frontmatter
import yaml

from src.config import get_logger
from src.tracing import implements

_FAST_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _FastYAMLHandler(frontmatter.YAMLHandler):
    """Use libyaml CSafeLoader when available (~5-10x faster element parsing)."""

    def load(self, fm: str, **kwargs: Any) -> dict[str, Any]:
        return yaml.load(fm, Loader=_FAST_YAML_LOADER) or {}


_YAML_HANDLER = _FastYAMLHandler()

if TYPE_CHECKING:  # operator hotfix 20.10 (import cycle, Codex task 22): Methodology is only an annotation here; a runtime import closes a cycle via src.journal
    from src.config.methodology import Methodology
from src.storage.models import (
    Element,
    ElementStatus,
    Provenance,
    RelationshipEntry,
)

logger = get_logger(__name__)

# Fields stored in frontmatter as model fields (all except content and
# attributes, which are handled separately — see ParseSchema below).
_FRONTMATTER_FIELDS: tuple[str, ...] = (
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
)


@dataclass(frozen=True)
class ParseSchema:
    """Methodology-derived info the parser needs to classify frontmatter keys.

    - ``relationship_types``: every relationship type name declared anywhere
      in the methodology (classification doesn't depend on the element's own
      aspect/type — mirrors the pre-existing global lookup in
      ``get_relationship_type``).
    - ``attributes_by_type``: ``(aspect, element_type) -> {declared attribute
      names}``, used to recognize methodology-declared attributes.
    - ``common_attribute_names``: attribute names declared once in
      ``common_attributes`` (COM-537) and available on every element
      regardless of its aspect/element_type — e.g. ``operations``, ``trace``.
    """

    relationship_types: frozenset[str]
    attributes_by_type: Mapping[tuple[str, str], frozenset[str]]
    common_attribute_names: frozenset[str] = frozenset()

    @staticmethod
    def from_methodology(methodology: Methodology) -> ParseSchema:
        relationship_types: set[str] = set()
        attributes_by_type: dict[tuple[str, str], frozenset[str]] = {}
        for aspect in methodology.aspects:
            for rt in aspect.relationship_types:
                relationship_types.add(rt.name)
            for et in aspect.element_types:
                attributes_by_type[(aspect.name, et.name)] = frozenset(
                    attr.name for attr in et.attributes
                )
        common_attribute_names = frozenset(
            attr.name for attr in methodology.common_attributes
        )
        return ParseSchema(
            relationship_types=frozenset(relationship_types),
            attributes_by_type=attributes_by_type,
            common_attribute_names=common_attribute_names,
        )


def find_attribute_collisions(
    attributes: Mapping[str, Any], schema: ParseSchema | None = None
) -> list[str]:
    """Return the `attributes` keys that would corrupt another top-level
    frontmatter key if written flat: names that collide with a core Element
    field, or — when `schema` is given — with a declared relationship type.
    """
    core_fields = set(_FRONTMATTER_FIELDS)
    rel_types = schema.relationship_types if schema is not None else frozenset()
    return [key for key in attributes if key in core_fields or key in rel_types]


#: Frontmatter key of the element verification time (COM-2397); always an attribute.
TESTED_AT_ATTR = "tested_at"


def _is_attribute_key(
    key: str,
    value: Any,
    aspect: str,
    element_type: str,
    schema: ParseSchema | None,
) -> bool:
    """Classify a top-level frontmatter key (already known not to be a core
    field) as an attribute (True) or a relationship (False).

    Order:
    1. If `schema` declares `key` as a common attribute (COM-537, available
       on every element regardless of aspect/element_type): attribute.
    2. Else if `schema` declares `key` as an attribute of (aspect,
       element_type): attribute.
    3. Else if `schema` declares `key` as a relationship type name:
       relationship.
    4. Otherwise (no schema, or an unclassified key): legacy shorthand — a
       ``str`` or a ``list`` whose items are all ``str`` is a relationship
       (unchanged behavior for existing files); anything else (int, float,
       bool, dict, list with non-str items, None) is an attribute.
    """
    if schema is not None:
        if key in schema.common_attribute_names:
            return True
        declared = schema.attributes_by_type.get((aspect, element_type), frozenset())
        if key in declared:
            return True
        if key in schema.relationship_types:
            return False

    if isinstance(value, str):
        return False
    return not (isinstance(value, list) and all(isinstance(v, str) for v in value))


def parse_md_file(path: Path, schema: ParseSchema | None = None) -> Element:
    """Read a .md file and return an Element.

    Raises:
        FileNotFoundError: file not found
        ValueError: invalid YAML frontmatter or missing required fields
    """
    if not path.exists():
        raise FileNotFoundError(f"Element file not found: {path}")

    with open(path, encoding="utf-8") as f:
        post = frontmatter.load(f, handler=_YAML_HANDLER)

    fm = dict(post.metadata) if post.metadata else {}
    content = post.content or ""

    return frontmatter_to_element(fm, content, schema=schema)


def parse_md_text(text: str, schema: ParseSchema | None = None) -> Element:
    """Like :func:`parse_md_file`, but parses from an in-memory string.

    Used by ``src.diff`` to reconstruct an :class:`Element` from a stored
    blob's raw text (see ``src/storage/blobs.py``) without touching the
    filesystem — the same methodology-aware ``schema`` the storage uses is
    passed through so a diff classifies attributes/relationships exactly
    like the on-disk parse would.
    """
    post = frontmatter.loads(text, handler=_YAML_HANDLER)
    fm = dict(post.metadata) if post.metadata else {}
    content = post.content or ""
    return frontmatter_to_element(fm, content, schema=schema)


def write_md_file(
    path: Path, element: Element, schema: ParseSchema | None = None
) -> None:
    """Write an Element to a .md file with YAML frontmatter.

    Creates parent directories if needed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    fm_dict = element_to_frontmatter(element, schema=schema)
    post = frontmatter.Post(content=element.content, **fm_dict)

    with open(path, "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))


@implements("COM-2902", "COM-2967", "COM-3260")
def element_to_frontmatter(element: Element, schema: ParseSchema | None = None) -> dict:
    """Convert an Element to a dict for YAML frontmatter.

    Core model fields are written first (unchanged format). Any type-specific
    ``attributes`` are then written as flat top-level keys. A ``None`` value
    means "explicitly cleared" and is omitted from the file entirely. An
    attribute whose name collides with a core field or (when ``schema`` is
    available) a declared relationship type is dropped — with a warning —
    rather than silently corrupting that other key on the next read.
    """
    data: dict[str, Any] = {}

    data["aspect"] = element.aspect
    data["element_type"] = element.element_type
    data["id"] = element.id
    data["title"] = element.title
    data["status"] = element.status.value

    if element.parent is not None:
        data["parent"] = element.parent

    if element.children:
        data["children"] = element.children

    if element.relationships:
        # Serialize RelationshipEntry as dict
        data["relationships"] = {
            rel_type: [entry.model_dump() for entry in entries]
            for rel_type, entries in element.relationships.items()
        }

    if element.tags:
        data["tags"] = element.tags

    if element.provenance is not None:
        prov_data = element.provenance.model_dump()
        if not prov_data.get("sources"):
            prov_data.pop("sources", None)
        if not prov_data.get("symbol"):
            prov_data.pop("symbol", None)
        if not prov_data.get("symbols"):
            prov_data.pop("symbols", None)
        if not prov_data.get("origin_project"):
            prov_data.pop("origin_project", None)
        if not prov_data.get("origin_event"):
            prov_data.pop("origin_event", None)
        data["provenance"] = prov_data

    if element.derived_from:
        data["derived_from"] = element.derived_from

    if element.covered_by:
        data["covered_by"] = element.covered_by

    if element.implementation_architect is not None:
        data["implementation_architect"] = element.implementation_architect

    if element.attributes:
        collisions = set(find_attribute_collisions(element.attributes, schema))
        for key, value in element.attributes.items():
            if value is None:
                continue  # explicit clear -> persisted as absent
            if key in collisions:
                logger.warning(
                    "attribute_collision_skipped",
                    element_id=element.id,
                    attribute=key,
                )
                continue
            data[key] = value

    return data


@implements("COM-508")
def classify_frontmatter_keys(
    fm: dict, schema: ParseSchema | None = None
) -> tuple[dict[str, Any], dict]:
    """Classify frontmatter keys: attribute / relationship / shorthand relationship.


    Single rule set shared by ``frontmatter_to_element`` and the index fast
    path. Returns ``(attributes, relationships_raw)`` where relationships_raw
    maps rel type -> list of entry dicts (shorthand keys already normalized).
    """
    aspect = fm.get("aspect", "")
    element_type = fm.get("element_type", "")

    # Parse relationships — supports both formats:
    # 1. Dict: relationships: {relates_to: [{target: "ID"}]}
    # 2. List/str/dict: depends_on: [MOD-001]  (shorthand — classified below)
    relationships_raw: dict = dict(fm.get("relationships", {}) or {})
    attributes: dict[str, Any] = {}

    # SRC-BUG-1631: the verification time is an attribute, never a relationship;
    # a legacy ``relationships: {tested_at: [{target: <ts>}]}`` record becomes one.
    legacy_tested_at = relationships_raw.pop(TESTED_AT_ATTR, None)
    if legacy_tested_at:
        first = (
            legacy_tested_at[0]
            if isinstance(legacy_tested_at, list)
            else legacy_tested_at
        )
        stamp = first.get("target") if isinstance(first, dict) else first
        if stamp:
            attributes[TESTED_AT_ATTR] = stamp

    for key, value in fm.items():
        if key in _FRONTMATTER_FIELDS:
            continue
        if key == TESTED_AT_ATTR:
            attributes[key] = value
            continue
        if _is_attribute_key(key, value, aspect, element_type, schema):
            attributes[key] = value
            continue
        # Relationship shorthand — normalize to entry-dict list form; the
        # role defaults to the key so both parse paths build the same entry.
        if isinstance(value, dict):
            relationships_raw[key] = [{"role": key, **value}]
        elif isinstance(value, list):
            relationships_raw[key] = [
                {"role": key, **v}
                if isinstance(v, dict)
                else {"role": key, "target": v}
                for v in value
            ]
        elif isinstance(value, str):
            relationships_raw[key] = [{"role": key, "target": value}]
    return attributes, relationships_raw


@implements("COM-2348", "COM-2902", "COM-2967", "COM-3260")
def frontmatter_to_element(
    fm: dict, content: str, schema: ParseSchema | None = None
) -> Element:
    """Create an Element from a frontmatter dict and markdown body.


    An empty list key written without a value (YAML null) reads as [].
    """

    aspect = fm.get("aspect", "")
    element_type = fm.get("element_type", "")
    attributes, relationships_raw = classify_frontmatter_keys(fm, schema)

    relationships: dict[str, list[RelationshipEntry]] = {}
    if relationships_raw:
        for rel_type, entries in relationships_raw.items():
            if isinstance(entries, list):
                relationships[rel_type] = [
                    RelationshipEntry(**entry) if isinstance(entry, dict) else entry
                    for entry in entries
                ]

    # Parse provenance
    provenance_raw = fm.get("provenance")
    if provenance_raw:
        if isinstance(provenance_raw, dict):
            normalized = dict(provenance_raw)
            if "sources" in normalized and normalized.get("sources") is None:
                normalized["sources"] = []
            if "symbol" in normalized and normalized.get("symbol") is None:
                normalized["symbol"] = ""
            if "symbols" in normalized and normalized.get("symbols") is None:
                normalized["symbols"] = []
            if (
                "origin_project" in normalized
                and normalized.get("origin_project") is None
            ):
                normalized["origin_project"] = ""
            if "origin_event" in normalized and normalized.get("origin_event") is None:
                normalized["origin_event"] = ""
            provenance_raw = normalized
        provenance = Provenance(**provenance_raw)
    else:
        provenance = None

    # Parse implementation_architect decisions (optional structured block)
    impl_architect = fm.get("implementation_architect")

    return Element(
        aspect=aspect,
        element_type=element_type,
        id=fm.get("id", ""),
        title=fm.get("title", ""),
        status=ElementStatus(fm.get("status", "draft")),
        parent=fm.get("parent"),
        children=fm.get("children") or [],
        relationships=relationships,
        tags=fm.get("tags") or [],
        provenance=provenance,
        derived_from=fm.get("derived_from") or [],
        covered_by=fm.get("covered_by") or [],
        implementation_architect=impl_architect,
        attributes=attributes,
        content=content.strip(),
    )
