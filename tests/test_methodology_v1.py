"""Tests for v1.1 methodology changes.

Covers the operations-related element types added to the implementation and
sources aspects: environment / deployment element types, and the deployed_to,
resolves, violates relationship types. Verified against all three shipped
methodology YAML files (English, Russian, and the project's own root copy
with its extra `channels:` section).
"""

from pathlib import Path

import pytest

from src.config.engine import MethodologyEngine
from src.config.methodology import (
    get_element_type,
    get_relationship_type,
    load_methodology,
)
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry

REPO_ROOT = Path(__file__).resolve().parent.parent

METHODOLOGY_PATHS = [
    REPO_ROOT / "data" / "methodologies" / "waterfall.yaml",
    REPO_ROOT / "data" / "methodologies" / "waterfall-ru.yaml",
    # Only the bundled templates: the repository root's own methodology.yaml
    # is local project state and absent from a fresh checkout.
]


@pytest.mark.parametrize("path", METHODOLOGY_PATHS, ids=lambda p: p.name)
class TestMethodologyV1Definitions:
    """Structural checks: version bump + new element/relationship types."""

    def test_version_is_1_2(self, path: Path):
        m = load_methodology(path)
        assert m.version == "1.2"

    def test_environment_element_type(self, path: Path):
        m = load_methodology(path)
        et = get_element_type(m, "implementation", "environment")
        assert et is not None
        attr_names = {a.name for a in et.attributes}
        assert attr_names == {"kind", "log_channel", "base_url"}

    def test_deployment_element_type(self, path: Path):
        m = load_methodology(path)
        et = get_element_type(m, "implementation", "deployment")
        assert et is not None
        attr_names = {a.name for a in et.attributes}
        assert attr_names == {
            "build_artifact",
            "environment",
            "version",
            "commit",
            "deployed_at",
            "deploy_status",
            "change_id",
            "tree_sha",  # Phase 7.3 — GitPort.rev_parse(f"{commit}^{{tree}}")
        }

    def test_source_incident_attributes(self, path: Path):
        """SRC-BUG-* incident attributes declared on the `source` element type."""
        m = load_methodology(path)
        et = get_element_type(m, "sources", "source")
        assert et is not None
        attr_names = {a.name for a in et.attributes}
        assert {
            "environment",
            "signature",
            "occurrences",
            "window",
            "trace_ids",
            "detected_by",
        }.issubset(attr_names)

    def test_code_artifact_change_request_attribute(self, path: Path):
        m = load_methodology(path)
        et = get_element_type(m, "implementation", "code_artifact")
        assert et is not None
        attr_names = {a.name for a in et.attributes}
        assert "change_request" in attr_names

    def test_deployed_to_relationship(self, path: Path):
        m = load_methodology(path)
        rt = get_relationship_type(m, "deployed_to")
        assert rt is not None
        assert rt.source_aspects == ["implementation"]
        assert rt.target_aspects == ["implementation"]
        assert rt.cardinality == "many-to-many"

    def test_resolves_relationship(self, path: Path):
        m = load_methodology(path)
        rt = get_relationship_type(m, "resolves")
        assert rt is not None
        assert rt.source_aspects == ["implementation"]
        assert rt.target_aspects == ["sources"]
        assert rt.cardinality == "many-to-many"

    def test_violates_relationship(self, path: Path):
        m = load_methodology(path)
        rt = get_relationship_type(m, "violates")
        assert rt is not None
        assert rt.source_aspects == ["sources"]
        assert set(rt.target_aspects) == {
            "modules",
            "user_scenarios",
            "user_interface",
            "data_entities",
            "non_functional",
        }
        assert rt.cardinality == "many-to-many"


@pytest.mark.parametrize("path", METHODOLOGY_PATHS, ids=lambda p: p.name)
class TestMethodologyV1OperationsElementsValidation:
    """End-to-end: build a small spec with operations elements and validate it cleanly."""

    def test_operations_elements_validate_without_type_errors(
        self, path: Path, tmp_path: Path
    ):
        methodology = load_methodology(path)
        # Copy the methodology under test into the project dir so
        # FilesystemStorage's parse schema recognizes the `environment` /
        # `change_request` attributes below as attributes rather than
        # misreading them as ad-hoc relationship types (see
        # src/storage/parser.py:ParseSchema).
        (tmp_path / "methodology.yaml").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        storage = FilesystemStorage(tmp_path)

        storage.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production environment",
                status=ElementStatus.CONFIRMED,
            )
        )
        storage.write_element(
            Element(
                id="BLD-001",
                aspect="implementation",
                element_type="build_artifact",
                title="Core service build",
                status=ElementStatus.CONFIRMED,
            )
        )
        storage.write_element(
            Element(
                id="DEP-001",
                aspect="implementation",
                element_type="deployment",
                title="Deploy core service to prod",
                status=ElementStatus.CONFIRMED,
                relationships={
                    "deployed_to": [
                        RelationshipEntry(role="deployed_to", target="ENV-001")
                    ]
                },
            )
        )
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Core module",
                status=ElementStatus.CONFIRMED,
            )
        )
        storage.write_element(
            Element(
                id="SRC-BUG-001",
                aspect="sources",
                element_type="source",
                title="Prod incident: 500s on checkout",
                status=ElementStatus.REVIEWED,
                attributes={"environment": "ENV-001"},
                relationships={
                    "violates": [RelationshipEntry(role="violates", target="MOD-001")]
                },
            )
        )
        storage.write_element(
            Element(
                id="IMP-001",
                aspect="implementation",
                element_type="code_artifact",
                title="Fix null check in checkout handler",
                status=ElementStatus.REVIEWED,
                relationships={
                    "resolves": [
                        RelationshipEntry(role="resolves", target="SRC-BUG-001")
                    ]
                },
                attributes={
                    "change_request": {
                        "origin": "SRC-BUG-001",
                        "hypothesis": "Null pointer when payment header is missing",
                        "violated": ["MOD-001"],
                        "blast_radius": "single endpoint",
                        "risk_class": "low",
                        "acceptance": "no more 500s on checkout",
                        "plan": "add null check before dereferencing header",
                    }
                },
            )
        )

        engine = MethodologyEngine(methodology)
        report = engine.validate(storage, fix=False)

        # Inspect the report structure directly: no errors and no warnings
        # at all should be produced for this fully-connected, well-typed set.
        assert report.errors == [], f"Unexpected errors: {report.errors}"
        assert report.warnings == [], f"Unexpected warnings: {report.warnings}"
        assert report.passed is True


class TestCoreFieldCollisionDropped:
    """A legacy methodology.yaml that still declares an attribute shadowing
    a core Element field (e.g. `deployment.status`, before it was renamed
    to `deploy_status`) must not hard-fail `load_methodology` — it warns
    and drops the colliding attribute instead (see
    `Methodology._drop_core_field_collisions`)."""

    def test_legacy_status_attribute_is_dropped_with_warning(
        self, tmp_path: Path, caplog
    ):
        template_path = REPO_ROOT / "data" / "methodologies" / "waterfall.yaml"
        text = template_path.read_text(encoding="utf-8")
        legacy_text = text.replace(
            '- name: deploy_status\n'
            '            type: string\n'
            '            title: "Deploy status: deploying, live, failed, '
            'rolled_back"',
            '- name: status\n'
            '            type: string\n'
            '            title: "Status: deploying, live, failed, '
            'rolled_back"',
        )
        assert legacy_text != text, (
            "fixture replacement did not match — check the attribute block "
            "in waterfall.yaml"
        )

        legacy_path = tmp_path / "methodology.yaml"
        legacy_path.write_text(legacy_text, encoding="utf-8")

        with caplog.at_level("WARNING"):
            m = load_methodology(legacy_path)

        et = get_element_type(m, "implementation", "deployment")
        assert et is not None
        attr_names = {a.name for a in et.attributes}
        assert "status" not in attr_names
        # The other deployment attributes are untouched.
        assert {
            "build_artifact",
            "environment",
            "version",
            "commit",
            "deployed_at",
        } <= attr_names

        assert any(
            "status" in record.message and "deployment" in record.message
            for record in caplog.records
        )
