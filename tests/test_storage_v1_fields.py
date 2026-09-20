"""Tests for methodology-driven ``Element.attributes``.

Attributes replace the old hardcoded v1.1 fields (environment, signature,
occurrences, window, trace_ids, detected_by, change_request): they are
flat, top-level frontmatter keys whose classification (attribute vs.
relationship vs. core field) depends on the project's methodology schema
(``ParseSchema`` in ``src/storage/parser.py``).

Covers: parser round-trip with and without a schema, the legacy
string/list-of-string relationship-shorthand fallback (and the schema-aware
override of it), FilesystemStorage's merge-on-update + ``None``-clears-it
semantics, attribute/core-field and attribute/relationship-type collision
detection, and that ``ElementSummary`` (list_aspect, including after an
index rebuild) carries attributes.
"""

from pathlib import Path

import pytest

from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.storage.parser import (
    ParseSchema,
    frontmatter_to_element,
    parse_md_file,
    write_md_file,
)

# A schema that declares `kind` as an attribute of (implementation,
# environment), and `depends_on` as a relationship type — used by the
# classification tests below that need to distinguish "declared attribute"
# from "no schema at all" / "not declared for this element type".
SCHEMA = ParseSchema(
    relationship_types=frozenset({"depends_on"}),
    attributes_by_type={("implementation", "environment"): frozenset({"kind"})},
)

_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: environment
        title: Environment
        attributes:
          - name: kind
            type: string
            title: Kind
          - name: base_url
            type: string
            title: Base URL
      - name: code_artifact
        title: Code Artifact
    relationship_types:
      - name: depends_on
        title: Depends on
        source_aspects: [implementation]
        target_aspects: [implementation]
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
        attributes:
          - name: environment
            type: string
            title: Environment id
"""


def _project_with_methodology(tmp_path: Path) -> Path:
    (tmp_path / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    return tmp_path


class TestParserRoundTrip:
    """write_md_file / parse_md_file preserve Element.attributes."""

    def test_round_trip_without_schema_preserves_non_string_attributes(
        self, tmp_path: Path
    ):
        """dict/number/list-with-non-str-items always classify as
        attributes, schema or not — only bare strings and list-of-str are
        ambiguous (legacy relationship shorthand, see other tests below)."""
        el = Element(
            id="SRC-BUG-100",
            aspect="sources",
            element_type="source",
            title="Prod 500s spike",
            status=ElementStatus.REVIEWED,
            attributes={
                "occurrences": 7,
                "window": {
                    "first_seen": "2026-09-01T00:00:00Z",
                    "last_seen": "2026-09-18T00:00:00Z",
                },
            },
        )
        path = tmp_path / "el.md"
        write_md_file(path, el)
        loaded = parse_md_file(path)

        assert loaded.attributes["occurrences"] == 7
        assert loaded.attributes["window"] == {
            "first_seen": "2026-09-01T00:00:00Z",
            "last_seen": "2026-09-18T00:00:00Z",
        }
        assert loaded.relationships == {}

    def test_round_trip_with_schema_preserves_declared_string_attribute(
        self, tmp_path: Path
    ):
        el = Element(
            id="ENV-001",
            aspect="implementation",
            element_type="environment",
            title="Production",
            status=ElementStatus.REVIEWED,
            attributes={"kind": "prod"},
        )
        path = tmp_path / "env.md"
        write_md_file(path, el, schema=SCHEMA)
        loaded = parse_md_file(path, schema=SCHEMA)

        assert loaded.attributes["kind"] == "prod"
        assert loaded.relationships == {}

    def test_kind_declared_attribute_with_schema(self):
        """`kind: prod` on an `environment` element, WITH a schema that
        declares `kind` as an attribute of (implementation, environment):
        classified as an attribute, not a relationship."""
        fm = {
            "aspect": "implementation",
            "element_type": "environment",
            "id": "ENV-002",
            "title": "Staging",
            "status": "reviewed",
            "kind": "prod",
        }
        el = frontmatter_to_element(fm, "", schema=SCHEMA)
        assert el.attributes.get("kind") == "prod"
        assert el.relationships == {}

    def test_kind_undeclared_without_schema_becomes_relationship(self):
        """The SAME file, with no schema at all: `kind` is an unrecognized
        top-level key with a plain string value, so it falls back to the
        legacy relationship shorthand — exactly like `depends_on: [MOD-001]`
        would, and unlike the schema-aware case above."""
        fm = {
            "aspect": "implementation",
            "element_type": "environment",
            "id": "ENV-002",
            "title": "Staging",
            "status": "reviewed",
            "kind": "prod",
        }
        el = frontmatter_to_element(fm, "", schema=None)
        assert "kind" not in el.attributes
        assert el.relationships["kind"][0].target == "prod"

    def test_legacy_depends_on_shorthand_still_becomes_relationship(self):
        fm = {
            "aspect": "modules",
            "element_type": "module",
            "id": "MOD-002",
            "title": "Billing",
            "status": "draft",
            "depends_on": ["MOD-001"],
        }
        el = frontmatter_to_element(fm, "")
        assert el.attributes == {}
        assert el.relationships["depends_on"][0].target == "MOD-001"

    def test_ports_and_meta_parse_into_attributes_without_error(self):
        """A list with non-string items, and a dict, are unambiguous and
        always classify as attributes — no schema needed, and no crash on
        types the legacy relationship shorthand doesn't understand."""
        fm = {
            "aspect": "modules",
            "element_type": "module",
            "id": "MOD-003",
            "title": "Gateway",
            "status": "draft",
            "ports": [80, 443],
            "meta": {"a": 1},
        }
        el = frontmatter_to_element(fm, "")
        assert el.attributes["ports"] == [80, 443]
        assert el.attributes["meta"] == {"a": 1}
        assert el.relationships == {}

    def test_legacy_file_without_attributes_has_empty_attributes(
        self, tmp_path: Path
    ):
        path = tmp_path / "legacy.md"
        path.write_text(
            "---\n"
            "aspect: modules\n"
            "element_type: module\n"
            "id: MOD-900\n"
            "title: Legacy module\n"
            "status: draft\n"
            "---\n"
            "Legacy content\n",
            encoding="utf-8",
        )
        el = parse_md_file(path)
        assert el.attributes == {}


class TestFilesystemStorageAttributes:
    """FilesystemStorage.write_element / read_element / list_aspect for attributes."""

    def test_write_and_read_preserves_attributes(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod", "base_url": "https://x"},
            )
        )

        loaded = store.read_element("ENV-001")
        assert loaded.attributes["kind"] == "prod"
        assert loaded.attributes["base_url"] == "https://x"

    def test_list_aspect_summary_carries_attributes(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod"},
            )
        )

        summaries = store.list_aspect("implementation")
        match = [s for s in summaries if s.id == "ENV-001"]
        assert len(match) == 1
        assert match[0].attributes["kind"] == "prod"

    def test_attributes_survive_index_rebuild(self, tmp_path: Path):
        """Exercises the fast-path _fast_parse_file used on (re)index build,
        as opposed to the in-memory cache updated by write_element."""
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod"},
            )
        )

        store2 = FilesystemStorage(tmp_path)  # forces _rebuild_index from disk
        summaries = store2.list_aspect("implementation")
        match = [s for s in summaries if s.id == "ENV-001"]
        assert len(match) == 1
        assert match[0].attributes["kind"] == "prod"

    def test_update_preserves_attributes_when_omitted(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod", "base_url": "https://x"},
            )
        )

        # Simulate an agent updating just the status, omitting attributes.
        update = Element(
            id="ENV-001",
            aspect="implementation",
            element_type="environment",
            title="Production",
            status=ElementStatus.CONFIRMED,
        )
        store.write_element(update)

        reloaded = store.read_element("ENV-001")
        assert reloaded.status == ElementStatus.CONFIRMED
        assert reloaded.attributes["kind"] == "prod"
        assert reloaded.attributes["base_url"] == "https://x"

    def test_update_overwrites_attribute_when_incoming_provides_new_value(
        self, tmp_path: Path
    ):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod", "base_url": "https://x"},
            )
        )

        update = Element(
            id="ENV-001",
            aspect="implementation",
            element_type="environment",
            title="Production",
            status=ElementStatus.REVIEWED,
            attributes={"kind": "staging"},
        )
        store.write_element(update)

        reloaded = store.read_element("ENV-001")
        assert reloaded.attributes["kind"] == "staging"
        # Attribute not touched by the update is still preserved.
        assert reloaded.attributes["base_url"] == "https://x"

    def test_none_clears_attribute(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        store.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"kind": "prod", "base_url": "https://x"},
            )
        )

        update = Element(
            id="ENV-001",
            aspect="implementation",
            element_type="environment",
            title="Production",
            status=ElementStatus.REVIEWED,
            attributes={"base_url": None},
        )
        store.write_element(update)

        reloaded = store.read_element("ENV-001")
        assert "base_url" not in reloaded.attributes
        assert reloaded.attributes["kind"] == "prod"

    def test_collision_with_core_field_raises(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        with pytest.raises(ValueError):
            store.write_element(
                Element(
                    id="ENV-002",
                    aspect="implementation",
                    element_type="environment",
                    title="Staging",
                    status=ElementStatus.REVIEWED,
                    attributes={"status": "weird"},
                )
            )

    def test_collision_with_relationship_type_raises(self, tmp_path: Path):
        _project_with_methodology(tmp_path)
        store = FilesystemStorage(tmp_path)
        with pytest.raises(ValueError):
            store.write_element(
                Element(
                    id="ENV-003",
                    aspect="implementation",
                    element_type="environment",
                    title="QA",
                    status=ElementStatus.REVIEWED,
                    attributes={"depends_on": "ENV-001"},
                )
            )
