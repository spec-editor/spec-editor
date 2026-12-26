"""Tests for methodology management: loading, validation, listing."""

from pathlib import Path

import pytest
import yaml

from src.config._data_path import data_path
from src.config.methodology import (
    Methodology,
    MethodologyManager,
    get_aspect,
    get_element_type,
    load_methodology,
)
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module(
    "REQ-280",
    "COM-3181",
    "COM-3182",
    note="methodology acceptance checks used by the Python install check.",
)


# ======================================================================
# Data: sample methodologies for testing
# ======================================================================


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, default_flow_style=False)


MINIMAL_METHODOLOGY = {
    "name": "minimal",
    "version": "1.0",
    "description": "Minimal methodology for testing",
    "aspects": [
        {
            "name": "features",
            "title": "Features",
            "description": "Feature list",
            "element_types": [
                {
                    "name": "feature",
                    "title": "Feature",
                    "attributes": [
                        {"name": "priority", "type": "string", "title": "Priority"}
                    ],
                }
            ],
            "relationship_types": [],
        }
    ],
    "skills": [],
}


AGILE_METHODOLOGY = {
    "name": "agile",
    "version": "1.0",
    "description": "Agile/Scrum backlog methodology: epics, user stories, acceptance criteria",
    "aspects": [
        {
            "name": "backlog",
            "title": "Sprint Backlog",
            "description": "Backlog hierarchy: epic → user_story → acceptance_criteria",
            "element_types": [
                {
                    "name": "epic",
                    "title": "Epic",
                    "attributes": [
                        {
                            "name": "business_value",
                            "type": "string",
                            "title": "Business value",
                        },
                    ],
                },
                {
                    "name": "user_story",
                    "title": "User Story",
                    "attributes": [
                        {"name": "as_a", "type": "string", "title": "As a (role)"},
                        {"name": "i_want", "type": "string", "title": "I want (goal)"},
                        {
                            "name": "so_that",
                            "type": "string",
                            "title": "So that (benefit)",
                        },
                        {
                            "name": "story_points",
                            "type": "number",
                            "title": "Story points",
                        },
                        {
                            "name": "priority",
                            "type": "string",
                            "title": "Priority (P0-P4)",
                        },
                    ],
                },
                {
                    "name": "acceptance_criteria",
                    "title": "Acceptance Criterion",
                    "attributes": [
                        {
                            "name": "given",
                            "type": "string",
                            "title": "Given (precondition)",
                        },
                        {"name": "when", "type": "string", "title": "When (action)"},
                        {
                            "name": "then",
                            "type": "string",
                            "title": "Then (expected result)",
                        },
                    ],
                },
            ],
            "relationship_types": [
                {
                    "name": "consists_of",
                    "title": "Epic consists of user stories",
                    "source_aspects": ["backlog"],
                    "target_aspects": ["backlog"],
                    "cardinality": "1-to-many",
                },
                {
                    "name": "verified_by",
                    "title": "User story verified by acceptance criteria",
                    "source_aspects": ["backlog"],
                    "target_aspects": ["backlog"],
                    "cardinality": "1-to-many",
                },
            ],
        }
    ],
    "skills": ["product_owner", "scrum_master"],
}


API_FIRST_METHODOLOGY = {
    "name": "api_first",
    "version": "1.0",
    "description": "API-First contract development: OpenAPI-oriented methodology",
    "aspects": [
        {
            "name": "api",
            "title": "API Design",
            "description": "Service → endpoint → schema hierarchy",
            "element_types": [
                {
                    "name": "service",
                    "title": "API Service",
                    "attributes": [
                        {"name": "base_url", "type": "string", "title": "Base URL"},
                        {"name": "version", "type": "string", "title": "API version"},
                    ],
                },
                {
                    "name": "endpoint",
                    "title": "API Endpoint",
                    "attributes": [
                        {"name": "method", "type": "string", "title": "HTTP method"},
                        {"name": "path", "type": "string", "title": "URL path"},
                        {"name": "summary", "type": "string", "title": "Summary"},
                    ],
                },
                {
                    "name": "schema",
                    "title": "Data Schema",
                    "attributes": [
                        {
                            "name": "schema_type",
                            "type": "string",
                            "title": "Schema type (object, array)",
                        },
                    ],
                },
                {
                    "name": "auth_scheme",
                    "title": "Authentication Scheme",
                    "attributes": [
                        {
                            "name": "auth_type",
                            "type": "string",
                            "title": "Type (bearer, oauth2, apikey)",
                        },
                        {
                            "name": "scopes",
                            "type": "string",
                            "title": "Required scopes",
                        },
                    ],
                },
            ],
            "relationship_types": [
                {
                    "name": "exposes",
                    "title": "Service exposes endpoint",
                    "source_aspects": ["api"],
                    "target_aspects": ["api"],
                    "cardinality": "1-to-many",
                },
                {
                    "name": "uses_schema",
                    "title": "Endpoint uses schema",
                    "source_aspects": ["api"],
                    "target_aspects": ["api"],
                    "cardinality": "many-to-many",
                },
                {
                    "name": "secured_by",
                    "title": "Endpoint secured by auth scheme",
                    "source_aspects": ["api"],
                    "target_aspects": ["api"],
                    "cardinality": "many-to-many",
                },
            ],
        }
    ],
    "skills": ["api_designer", "backend_developer"],
}


# ======================================================================
# Tests
# ======================================================================


class TestMethodologyLoader:
    """Loading and validating methodology YAML files."""

    def test_load_minimal_methodology(self, tmp_path):
        path = tmp_path / "minimal.yaml"
        _write_yaml(path, MINIMAL_METHODOLOGY)

        m = load_methodology(path)
        assert m.name == "minimal"
        assert m.version == "1.0"
        assert {a.name for a in m.aspects} == {
            m.aspects[0].name,
            "sources",
            "implementation",
            "metrics",
        }

    def test_load_agile_methodology(self, tmp_path):
        path = tmp_path / "agile.yaml"
        _write_yaml(path, AGILE_METHODOLOGY)

        m = load_methodology(path)
        assert m.name == "agile"
        assert {a.name for a in m.aspects} == {
            m.aspects[0].name,
            "sources",
            "implementation",
            "metrics",
        }
        backlog = m.aspects[0]
        assert backlog.name == "backlog"

        # Element types
        et_names = [et.name for et in backlog.element_types]
        assert "epic" in et_names
        assert "user_story" in et_names
        assert "acceptance_criteria" in et_names

    def test_load_api_first_methodology(self, tmp_path):
        path = tmp_path / "api_first.yaml"
        _write_yaml(path, API_FIRST_METHODOLOGY)

        m = load_methodology(path)
        assert m.name == "api_first"
        api = m.aspects[0]
        assert api.name == "api"

        et_names = [et.name for et in api.element_types]
        assert "service" in et_names
        assert "endpoint" in et_names
        assert "schema" in et_names
        assert "auth_scheme" in et_names

    def test_load_nonexistent_file_raises(self):
        with pytest.raises(FileNotFoundError):
            load_methodology(Path("/nonexistent/methodology.yaml"))

    def test_load_empty_file_raises(self, tmp_path):
        path = tmp_path / "empty.yaml"
        path.write_text("")
        with pytest.raises(ValueError):
            load_methodology(path)

    def test_waterfall_methodology_exists(self):
        """Verify the bundled lean methodology loads and optional waterfall loads when installed."""
        path = MethodologyManager().find("waterfall")
        if path is None:
            pytest.skip("waterfall methodology pack not installed")
        m = load_methodology(path)
        assert m.name == "waterfall"
        assert (
            len(m.aspects) == 8
        )  # sources, modules, user_scenarios, user_interface, data_entities, non_functional, implementation, metrics (kernel)


class TestMethodologyQueries:
    """Querying aspects and element types from a methodology."""

    def test_get_aspect_found(self, tmp_path):
        path = tmp_path / "agile.yaml"
        _write_yaml(path, AGILE_METHODOLOGY)
        m = load_methodology(path)

        aspect = get_aspect(m, "backlog")
        assert aspect is not None
        assert aspect.title == "Sprint Backlog"

    def test_get_aspect_not_found(self, tmp_path):
        path = tmp_path / "agile.yaml"
        _write_yaml(path, AGILE_METHODOLOGY)
        m = load_methodology(path)

        assert get_aspect(m, "nonexistent") is None

    def test_get_element_type_found(self, tmp_path):
        path = tmp_path / "api_first.yaml"
        _write_yaml(path, API_FIRST_METHODOLOGY)
        m = load_methodology(path)

        et = get_element_type(m, "api", "endpoint")
        assert et is not None
        assert et.title == "API Endpoint"

    def test_get_element_type_wrong_aspect(self, tmp_path):
        path = tmp_path / "api_first.yaml"
        _write_yaml(path, API_FIRST_METHODOLOGY)
        m = load_methodology(path)

        assert get_element_type(m, "nonexistent", "endpoint") is None

    def test_agile_user_story_has_attributes(self, tmp_path):
        path = tmp_path / "agile.yaml"
        _write_yaml(path, AGILE_METHODOLOGY)
        m = load_methodology(path)

        story = get_element_type(m, "backlog", "user_story")
        assert story is not None
        attr_names = [a.name for a in story.attributes]
        assert "as_a" in attr_names
        assert "i_want" in attr_names
        assert "so_that" in attr_names
        assert "story_points" in attr_names

    def test_api_first_relationships(self, tmp_path):
        path = tmp_path / "api_first.yaml"
        _write_yaml(path, API_FIRST_METHODOLOGY)
        m = load_methodology(path)

        api = get_aspect(m, "api")
        assert api is not None
        rel_names = [rt.name for rt in api.relationship_types]
        assert "exposes" in rel_names
        assert "uses_schema" in rel_names
        assert "secured_by" in rel_names


class TestMethodologyValidation:
    """Validation of methodology YAML structure."""

    def test_methodology_requires_name(self):
        bad = dict(MINIMAL_METHODOLOGY)
        del bad["name"]
        with pytest.raises(ValueError):
            Methodology(**bad)

    def test_methodology_defaults_aspects(self):
        """Missing 'aspects' defaults to empty list (Pydantic default_factory)."""
        bad = dict(MINIMAL_METHODOLOGY)
        del bad["aspects"]
        m = Methodology(**bad)
        assert m.aspects == []

    def test_aspect_requires_name(self):
        bad = dict(MINIMAL_METHODOLOGY)
        bad["aspects"] = [{"title": "No Name"}]
        with pytest.raises(ValueError):
            Methodology(**bad)

    def test_methodology_defaults_are_sensible(self):
        m = Methodology(name="test", aspects=[])
        assert m.version == "1.0"
        assert m.description == ""
        assert m.skills == []


# ======================================================================
# MethodologyManager tests
# ======================================================================


class TestMethodologyManager:
    """Discovering and loading methodologies via the manager."""

    def test_list_available_real(self):
        """Real methodologies directory contains lean OSS default."""
        mgr = MethodologyManager()
        names = mgr.list_available()
        assert "lean" in names

    def test_list_available_custom_dir(self, tmp_path):
        _write_yaml(tmp_path / "catalog" / "custom.yaml", MINIMAL_METHODOLOGY)
        mgr = MethodologyManager(methodologies_dir=tmp_path / "catalog")
        assert mgr.list_available() == ["custom"]

    def test_list_available_empty_dir(self, tmp_path):
        catalog = tmp_path / "catalog"
        catalog.mkdir()
        mgr = MethodologyManager(methodologies_dir=catalog)
        assert mgr.list_available() == []

    def test_find_existing(self):
        mgr = MethodologyManager()
        path = mgr.find("software")
        assert path is not None
        assert path.name == "software.yaml"

    def test_find_nonexistent(self):
        mgr = MethodologyManager()
        assert mgr.find("nonexistent") is None

    def test_load_waterfall(self):
        mgr = MethodologyManager()
        path = mgr.find("waterfall")
        if path is None:
            pytest.skip("waterfall methodology pack not installed")
        m = mgr.load("waterfall")
        assert m.name == "waterfall"
        assert (
            len(m.aspects) == 8
        )  # sources, modules, user_scenarios, user_interface, data_entities, non_functional, implementation, metrics (kernel)

    def test_load_agile(self, tmp_path):
        """Load agile from test data (paid, moved out of OSS repo)."""
        _write_yaml(tmp_path / "agile.yaml", AGILE_METHODOLOGY)
        mgr = MethodologyManager(methodologies_dir=tmp_path)
        m = mgr.load("agile")
        assert m.name == "agile"
        assert {a.name for a in m.aspects} == {
            m.aspects[0].name,
            "sources",
            "implementation",
            "metrics",
        }
        assert m.aspects[0].name == "backlog"

    def test_load_api_first(self, tmp_path):
        """Load api_first from test data (paid, moved out of OSS repo)."""
        _write_yaml(tmp_path / "api_first.yaml", API_FIRST_METHODOLOGY)
        mgr = MethodologyManager(methodologies_dir=tmp_path)
        m = mgr.load("api_first")
        assert m.name == "api_first"
        assert {a.name for a in m.aspects} == {
            m.aspects[0].name,
            "sources",
            "implementation",
            "metrics",
        }
        assert m.aspects[0].name == "api"

    def test_load_nonexistent_raises(self):
        mgr = MethodologyManager()
        with pytest.raises(FileNotFoundError, match="Methodology"):
            mgr.load("nonexistent")

    def test_get_default(self):
        mgr = MethodologyManager()
        m = mgr.get_default()
        assert m.name == "software"
        assert {a.name for a in m.aspects} == {
            "sources",
            "modules",
            "user_scenarios",
            "user_interface",
            "data_entities",
            "non_functional",
            "implementation",
            "metrics",
        }


# ======================================================================
# COM-559 / COM-561 / COM-562: acceptance entry points
# ======================================================================


class TestRiskLevelVerificationMethod:
    """COM-559.validate_attributes: risk_level / verification_method enums."""

    @staticmethod
    async def _validate(tmp_path: Path, attributes: dict) -> list[str]:
        from src.agents.tools import run_validate_tool
        from src.storage.filesystem import FilesystemStorage
        from src.storage.models import Element, ElementStatus

        path = SAMPLE_METHODOLOGY_PATH
        (tmp_path / "methodology.yaml").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="COM-900",
                aspect="modules",
                element_type="component",
                title="Requirement",
                status=ElementStatus.REVIEWED,
                attributes=attributes,
            )
        )
        report = await run_validate_tool(storage, load_methodology(path))
        return [w["message"] for w in report["warnings"]]

    async def test_risk_level_verification_method_optional(self, tmp_path: Path):
        messages = await self._validate(tmp_path, {})
        assert not any(m.startswith("attribute_value") for m in messages)

    async def test_risk_level_value_outside_enum_is_defect(self, tmp_path: Path):
        messages = await self._validate(tmp_path, {"risk_level": "bogus"})
        assert any(
            m.startswith("attribute_value") and "COM-900" in m and "risk_level" in m
            for m in messages
        )

    async def test_verification_method_value_outside_enum_is_defect(
        self, tmp_path: Path
    ):
        messages = await self._validate(tmp_path, {"verification_method": "bogus"})
        assert any("COM-900" in m and "verification_method" in m for m in messages)

    async def test_risk_level_verification_method_valid(self, tmp_path: Path):
        messages = await self._validate(
            tmp_path, {"risk_level": "high", "verification_method": "test"}
        )
        assert not any(m.startswith("attribute_value") for m in messages)


def test_validate_links_strict_drift_gate(tmp_path: Path):
    """COM-561.validate_links: strict fails on drift, soft mode exits 0."""
    from src.link_drift import validate_links

    (tmp_path / "aspects" / "modules").mkdir(parents=True)
    (tmp_path / "aspects" / "modules" / "COM-900.md").write_text(
        "---\nid: COM-900\n---\nx\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    code = tmp_path / "src" / "thing.py"
    code.write_text(
        '@implements("COM-900.do_thing")\ndef do_thing():\n    pass\n',
        encoding="utf-8",
    )
    assert validate_links(repo_root=tmp_path, strict=True).exit_code == 0

    code.write_text("x = 1\n", encoding="utf-8")
    strict = validate_links(repo_root=tmp_path, strict=True)
    assert strict.exit_code != 0
    assert any(c.reason == "missing_function" for c in strict.cases)


@verifies("COM-562.import_openslo", note="fields, origin, update, manual, dry run.")
def test_openslo_import_creates_and_updates_metrics(tmp_path: Path):
    """COM-562.import_openslo: creates metrics elements, repeat updates them."""
    from src.ingestion.openslo_import import import_openslo
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    (tmp_path / "methodology.yaml").write_text(
        SAMPLE_METHODOLOGY_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    storage = FilesystemStorage(tmp_path)
    # Same title as an imported objective: import must still leave it alone.
    storage.write_element(
        Element(
            id="GAU-900",
            aspect="metrics",
            element_type="gauge",
            title="avail",
            content="manual",
            status=ElementStatus.DRAFT,
            attributes={"metric_name": "manual_metric", "target": "1"},
        )
    )
    manual = storage.read_element("GAU-900")

    def description(avail_indicator: str, avail_target: str) -> str:
        return "---\n".join(
            f"apiVersion: openslo/v1\nkind: SLO\nmetadata:\n  name: {name}\n"
            f"spec:\n  service: s\n  indicatorRef: {indicator}\n"
            f"  objectives:\n    - target: {target}\n"
            for name, indicator, target in (
                ("avail", avail_indicator, avail_target),
                ("latency", "latency-ind", "0.95"),
            )
        )

    def metrics_ids() -> set[str]:
        return {s.id for s in storage.list_aspect("metrics")}

    def assert_gauge(element_id, title, indicator, target) -> None:
        gauge = storage.read_element(element_id)
        assert (gauge.aspect, gauge.element_type) == ("metrics", "gauge")
        assert gauge.title == title
        assert gauge.attributes["metric_name"] == indicator
        assert gauge.attributes["target"] == target
        assert gauge.provenance.source == f"openslo:{slo}:{title}"

    slo = tmp_path / "slo.yaml"
    slo.write_text(description("ind", "0.999"), encoding="utf-8")

    preview = import_openslo(storage, slo, dry_run=True)
    assert preview.would_create == ["avail", "latency"]
    assert preview.created == preview.updated == []
    assert metrics_ids() == {"GAU-900"}

    first = import_openslo(storage, slo)
    assert len(first.created) == 2
    assert metrics_ids() == {"GAU-900", *first.created}
    avail_id, latency_id = first.created
    assert_gauge(avail_id, "avail", "ind", "0.999")
    assert_gauge(latency_id, "latency", "latency-ind", "0.95")

    slo.write_text(description("ind-v2", "0.9995"), encoding="utf-8")
    second = import_openslo(storage, slo)
    assert second.created == []
    assert second.updated == first.created
    assert metrics_ids() == {"GAU-900", *first.created}
    assert_gauge(avail_id, "avail", "ind-v2", "0.9995")
    assert_gauge(latency_id, "latency", "latency-ind", "0.95")
    assert storage.read_element("GAU-900") == manual


# ======================================================================
# COM-859: content language setting
# ======================================================================


@verifies("COM-859", note="MOD-005.resolve_content_language default.")
def test_content_language_defaults_to_english(monkeypatch):
    """"""
    from src.methodology.content_language import resolve_content_language

    monkeypatch.delenv("SPEC_EDITOR__CONTENT_LANGUAGE", raising=False)
    assert resolve_content_language() == "en"


@verifies("COM-859", note="the set language wins over the default.")
def test_content_language_follows_setting(monkeypatch):
    """"""
    from src.methodology.content_language import resolve_content_language

    monkeypatch.setenv("SPEC_EDITOR__CONTENT_LANGUAGE", "ru")
    assert resolve_content_language() == "ru"


# ======================================================================
# COM-1156: kpi element type
# ======================================================================


@verifies("COM-1156.declare_kpi_type", note="kpi sits in `metrics`.")
def test_kpi_type_declared_in_waterfall_metrics():
    """"""
    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    assert get_aspect(method, "metrics") is not None
    kpi = get_element_type(method, "metrics", "kpi")
    assert kpi is not None
    names = {a.name for a in kpi.attributes}
    assert {
        "formula",
        "window",
        "unit",
        "target",
        "direction",
        "tolerance",
        "owner_role",
        "review_every",
    } <= names


@verifies("COM-1156.lint_kpi_formula", note="unknown measure is an error.")
def test_kpi_formula_lint_flags_undeclared_measure():
    """"""
    from src.mcp.kpi import lint_kpi_formula
    from src.storage.models import Element

    def make(formula: str) -> Element:
        return Element(
            aspect="metrics",
            element_type="kpi",
            id="KPI-900",
            title="t",
            attributes={"formula": formula},
        )

    assert lint_kpi_formula(make("ratio(count(bug), cost_usd()) [24h]")) == []
    errors = lint_kpi_formula(make("mystery(x) [7d]"))
    assert len(errors) == 1 and "mystery" in errors[0]


@verifies("COM-1156.propose_starting_kpis", note="template provenance.")
def test_kpi_templates_propose_starting_elements():
    """"""
    from src.mcp.kpi import propose_starting_kpis

    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    proposals = propose_starting_kpis(method)
    assert proposals
    assert all(p.attributes["template"] for p in proposals)
    assert proposals[0].id == "KPI-001"


# ======================================================================
# COM-1193 / COM-1194: kernel completion, once-per-process warning, incident
# ======================================================================


def _project_methodology_without_kpi(tmp_path: Path) -> Path:
    path = tmp_path / "methodology.yaml"
    _write_yaml(path, MINIMAL_METHODOLOGY)
    return path


def test_kernel_attributes_complete_existing_source_type_without_replacing_declarations(
    tmp_path: Path,
):
    """Source approval remains writable with an older project methodology."""
    from src.config.methodology import add_missing_kernel_items

    path = tmp_path / "methodology.yaml"
    _write_yaml(
        path,
        {
            "name": "older-project",
            "version": "1",
            "aspects": [
                {
                    "name": "sources",
                    "title": "Sources",
                    "element_types": [
                        {
                            "name": "source",
                            "title": "Project source",
                            "attributes": [
                                {
                                    "name": "priority",
                                    "type": "number",
                                    "title": "Project priority",
                                },
                            ],
                        }
                    ],
                }
            ],
        },
    )
    method = load_methodology(path)
    source = get_element_type(method, "sources", "source")
    attrs = {attr.name: attr for attr in source.attributes}
    assert attrs["owner_approved"].type == "boolean"
    assert attrs["approved_by"].type == "object"
    assert attrs["priority"].type == "number"
    assert attrs["priority"].title == "Project priority"
    assert source.title == "Project source"
    assert add_missing_kernel_items(method, path) == []
    assert len(attrs) == len(source.attributes)


@verifies("COM-1193", note="the loader adds the kernel's `kpi` type.")
def test_kernel_item_added_completes_project_methodology(tmp_path: Path):
    """"""
    meth = load_methodology(_project_methodology_without_kpi(tmp_path))
    assert get_element_type(meth, "metrics", "kpi") is not None


@verifies("COM-1193", note="declared items are never redefined.")
def test_kernel_item_added_keeps_declared_items(tmp_path: Path):
    """"""
    meth = load_methodology(_project_methodology_without_kpi(tmp_path))
    feature = get_element_type(meth, "features", "feature")
    assert feature is not None and feature.title == "Feature"


@verifies("COM-1193", note="write_element can accept a `kpi` element.")
def test_kernel_item_added_write_kpi(tmp_path: Path):
    """"""
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    (tmp_path / "project.yaml").write_text("key: kernel-write-kpi\n", encoding="utf-8")
    path = _project_methodology_without_kpi(tmp_path)
    meth = load_methodology(path)
    metrics = get_aspect(meth, "metrics")
    assert metrics is not None
    assert "kpi" in {et.name for et in metrics.element_types}

    storage = shared_storage(tmp_path)
    storage.write_element(
        Element(
            id="KPI-001",
            aspect="metrics",
            element_type="kpi",
            title="Latency KPI",
            attributes={"target": 100},
        ),
        dedupe_by_title=False,
    )
    written = storage.read_element("KPI-001")
    assert written is not None
    assert written.aspect == "metrics"
    assert written.element_type == "kpi"
    assert written.title == "Latency KPI"


@verifies(
    "COM-1193", note="one journal entry per added item, only with project manifest."
)
def test_kernel_item_added_journalled_once(tmp_path: Path):
    """"""
    from src.journal import reset_journal_cache
    from src.journal.reader import JournalReader

    reset_journal_cache()
    proj = tmp_path / "with_manifest"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: kernel-journal-once\n", encoding="utf-8")
    path = _project_methodology_without_kpi(proj)

    meth = load_methodology(path)
    first_events = list(
        JournalReader(proj).iter_events(kinds=["methodology/kernel-item-added"])
    )
    assert first_events
    assert any(
        e.payload.get("methodology") == meth.name
        and e.payload.get("aspect") == "metrics"
        and e.payload.get("item") == "aspect"
        for e in first_events
    )
    first_keys = [
        (e.payload.get("methodology"), e.payload.get("aspect"), e.payload.get("item"))
        for e in first_events
    ]
    assert len(first_keys) == len(set(first_keys))

    load_methodology(path)
    second_events = list(
        JournalReader(proj).iter_events(kinds=["methodology/kernel-item-added"])
    )
    assert len(second_events) == len(first_events)

    no_manifest = tmp_path / "no_manifest"
    no_manifest.mkdir()
    no_manifest_path = _project_methodology_without_kpi(no_manifest)
    load_methodology(no_manifest_path)
    assert (
        list(
            JournalReader(no_manifest).iter_events(
                kinds=["methodology/kernel-item-added"]
            )
        )
        == []
    )


@verifies("COM-1194", note="the warning is emitted once per process.")
def test_kernel_warning_once(tmp_path: Path, monkeypatch, caplog):
    """"""
    from src.config import methodology as m

    monkeypatch.setattr(m, "_KERNEL_WARNED", set())
    monkeypatch.delenv("SPEC_EDITOR_KERNEL_WARNED", raising=False)
    meth = Methodology(name="x", version="1", description="")
    path = tmp_path / "methodology.yaml"
    with caplog.at_level("WARNING", logger=m.logger.name):
        m.report_missing_kernel_item(meth, path, ["aspect 'a'"])
        m.report_missing_kernel_item(meth, path, ["aspect 'a'"])
        m.report_missing_kernel_item(meth, path, ["aspect 'b'"])
    warnings = [r for r in caplog.records if "missing kernel" in r.getMessage()]
    assert len(warnings) == 1
    monkeypatch.delenv("SPEC_EDITOR_KERNEL_WARNED", raising=False)


@verifies("COM-1194", note="a missing host attribute is an incident.")
def test_kernel_item_incident_for_needed_item(tmp_path: Path, monkeypatch):
    """"""
    import src.tracing as tracing
    from src.config import methodology as m

    events: list[tuple] = []
    monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: events.append(a))
    monkeypatch.setattr(m, "_KERNEL_WARNED", set())
    monkeypatch.setenv("SPEC_EDITOR_KERNEL_WARNED", "1")
    meth = Methodology(name="x", version="1", description="")
    m.report_missing_kernel_item(
        meth, tmp_path / "methodology.yaml", ["host attribute 'foo'"]
    )
    assert events and events[0][0] == "incident/kernel-item-missing"


def _decision_records(aspects_dir: Path) -> list[str]:
    """Every element file under ``aspects_dir`` that is a decision record:
    it sits in a ``decisions`` folder, names the aspect ``decisions`` or the
    type ``decision``, or carries a ``DEC-`` id. Deleted copies are skipped."""
    found: list[str] = []
    for path in sorted(aspects_dir.rglob("*.md")):
        rel = path.relative_to(aspects_dir)
        if rel.parts[0] == "_deleted":
            continue
        text = path.read_text(encoding="utf-8")
        meta: dict = {}
        if text.startswith("---"):
            head = text.split("---", 2)
            if len(head) == 3:
                meta = yaml.safe_load(head[1]) or {}
        element_type = str(meta.get("element_type") or "")
        if (
            "decisions" in rel.parts[:-1]
            or meta.get("aspect") == "decisions"
            or element_type.rsplit(".", 1)[-1] == "decision"
            or str(meta.get("id") or path.stem).startswith("DEC-")
        ):
            found.append(str(path))
    return found


@verifies("REQ-140", note="no decisions aspect, no decision type, no DEC")
def test_decisions_aspect_removed():
    """REQ-140: no ``decisions`` aspect, no ``decision`` type and no ``DEC-``
    element in the kernel and waterfall methodologies; no decision record in
    the project model or the bundled example models; no ``decision`` command."""
    from click.testing import CliRunner

    from src.cli.commands import cli

    root = Path(__file__).resolve().parent.parent
    models = [root / "aspects", *sorted((root / "data" / "examples").glob("*/aspects"))]
    for aspects_dir in models:
        if aspects_dir.is_dir():
            assert not (aspects_dir / "decisions").exists(), aspects_dir
            assert _decision_records(aspects_dir) == [], aspects_dir

    for path in (SAMPLE_METHODOLOGY_PATH, data_path("methodologies/_kernel.yaml")):
        name = path.name
        method = load_methodology(path)
        assert get_aspect(method, "decisions") is None, name
        assert all(
            t.name != "decision" for a in method.aspects for t in a.element_types
        ), name
        text = path.read_text(encoding="utf-8")
        assert "DEC-" not in text, name
    assert "decision" not in cli.commands
    for subcmd in ("list", "show"):
        result = CliRunner().invoke(cli, ["decision", subcmd])
        assert result.exit_code != 0
        assert "No such command" in result.output


def test_validate_links_nested_element(tmp_path: Path):
    """COM-561: an element nested under its parent exists for validate_links."""
    from src.link_drift import validate_links

    nested = tmp_path / "aspects" / "modules" / "MOD-001"
    nested.mkdir(parents=True)
    (nested / "COM-901.md").write_text(
        "---\nid: COM-901\naspect: modules\ntitle: t\nstatus: draft\n---\nx\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "t.py").write_text(
        '@implements("COM-901.do")\ndef do():\n    pass\n', encoding="utf-8"
    )
    report = validate_links(repo_root=tmp_path, strict=True)
    assert not any(c.reason == "deleted_element" for c in report.cases)


def test_validate_links_non_python_scope(tmp_path: Path):
    """COM-561/COM-1055: a comment marker in a non-Python file is scanned."""
    from src.link_drift import scan_implements_markers

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text(
        "// @implements COM-902\nexport function f() {}\n", encoding="utf-8"
    )
    assert "COM-902" in scan_implements_markers(tmp_path / "src")


@verifies("COM-1313", note="one row per (name, language), distinct labels.")
def test_methodology_versions_listed_per_language():
    """"""
    from src.config.methodology import MethodologyManager
    from src.config.methodology_catalog import list_methodology_versions

    entries = list_methodology_versions(MethodologyManager())
    keys = [(e.title, e.language) for e in entries if e.error is None]
    assert len(keys) == len(set(keys))
    labels = [e.label for e in entries if e.error is None]
    assert len(labels) == len(set(labels))
    assert ("lean", "en") in keys and ("lean", "ru") in keys


def test_methodology_versions_load_chosen_language():
    from src.config.methodology import MethodologyManager
    from src.config.methodology_catalog import load_methodology_version

    ru = load_methodology_version(MethodologyManager(), "lean", "ru")
    assert "ru" in ru.tags


def _strip_translatable(node):
    """Structure of a methodology with title/description/when_absent/tags removed."""
    if isinstance(node, dict):
        return {
            k: _strip_translatable(v)
            for k, v in node.items()
            if k not in ("title", "description", "when_absent", "tags")
        }
    if isinstance(node, list):
        return [_strip_translatable(v) for v in node]
    return node


@verifies("REQ-280", note="match methodology records by name across translations.")
def _align_named_records(en, tr):
    """"""
    if all(isinstance(item, dict) and "name" in item for item in en + tr):
        return (
            sorted(en, key=lambda item: item["name"]),
            sorted(tr, key=lambda item: item["name"]),
        )
    return en, tr


def _structure_diffs(en, tr, path="$"):
    """Paths where the structures differ (title/description/tags ignored)."""
    if isinstance(en, dict) and isinstance(tr, dict):
        out = []
        for k in sorted(set(en) | set(tr), key=str):
            if k in ("title", "description", "when_absent", "tags"):
                continue
            if k not in tr:
                out.append(f"{path}.{k}: missing in translation")
            elif k not in en:
                out.append(f"{path}.{k}: absent in waterfall.yaml")
            else:
                out += _structure_diffs(en[k], tr[k], f"{path}.{k}")
        return out
    if isinstance(en, list) and isinstance(tr, list) and len(en) == len(tr):
        en, tr = _align_named_records(en, tr)
        return [
            d
            for i, (a, b) in enumerate(zip(en, tr))
            for d in _structure_diffs(a, b, f"{path}[{i}]")
        ]
    return [] if en == tr else [f"{path}: {en!r} != {tr!r}"]


_TOKEN_RE = __import__("re").compile(r"`[^`]+`|\{[^{}]*\}|%\([^)]*\)s")


def _token_diffs(en, tr, path="$"):
    """Paths where backticked / {placeholder} tokens of text fields differ."""
    out = []
    if isinstance(en, dict) and isinstance(tr, dict):
        for k in en:
            if k not in tr:
                continue
            if (
                k in ("title", "description", "when_absent")
                and isinstance(en[k], str)
                and isinstance(tr[k], str)
            ):
                if sorted(_TOKEN_RE.findall(en[k])) != sorted(_TOKEN_RE.findall(tr[k])):
                    out.append(f"{path}.{k}: technical tokens changed")
            else:
                out += _token_diffs(en[k], tr[k], f"{path}.{k}")
    elif isinstance(en, list) and isinstance(tr, list):
        en, tr = _align_named_records(en, tr)
        for i, (a, b) in enumerate(zip(en, tr)):
            out += _token_diffs(a, b, f"{path}[{i}]")
    return out


@pytest.mark.parametrize("lang", ["ru", "fr", "es", "pt", "de", "id", "ko", "tr", "zh"])
@verifies(
    "COM-1313",
    "COM-2095.declare_engine_attributes",
    note="translations differ from English only in",
)
def test_translation_structure(lang):
    """
    title, description and tags; tokens intact; file loads."""
    from src.config.methodology import (
        _is_language_layer,
        load_methodology,
        merge_language_layer,
    )

    wf_path = MethodologyManager().find("waterfall")
    if wf_path is None:
        pytest.skip("waterfall methodology pack not installed")
    root = wf_path.parent
    path = root / f"waterfall-{lang}.yaml"
    if not path.exists():
        pytest.skip(f"{path.name} not delivered")
    en = yaml.safe_load((root / "waterfall.yaml").read_text(encoding="utf-8"))
    raw_tr = yaml.safe_load(path.read_text(encoding="utf-8"))
    tr = merge_language_layer(en, raw_tr) if _is_language_layer(raw_tr) else raw_tr
    diffs = [f"{path.name} {d}" for d in _structure_diffs(en, tr)]
    diffs += [f"{path.name} {d}" for d in _token_diffs(en, tr)]
    assert not diffs, "\n".join(diffs)
    load_methodology(path)


def test_translation_structure_names_file_and_path_on_new_key():
    """Fixture: base methodology gains a key the translation lacks."""
    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    en = yaml.safe_load(wf.read_text(encoding="utf-8"))
    tr = yaml.safe_load(wf.read_text(encoding="utf-8"))
    en["aspects"] = en.get("aspects", {})
    en["new_key"] = {"x": 1}
    diffs = [f"waterfall-ru.yaml {d}" for d in _structure_diffs(en, tr)]
    assert diffs == ["waterfall-ru.yaml $.new_key: missing in translation"]


@verifies("REQ-280", note="reordering preserves checks of each named record.")
def test_translation_structure_reordered_records_still_checks_values_and_tokens():
    """"""
    en = [
        {"name": "a", "type": "string", "title": "Use `a`"},
        {"name": "b", "type": "number", "title": "Use `b`"},
    ]
    tr = [dict(record) for record in reversed(en)]
    assert _structure_diffs(en, tr) == []
    assert _token_diffs(en, tr) == []

    tr[0]["type"] = "string"
    tr[0]["title"] = "Use `changed`"
    assert _structure_diffs(en, tr) == ["$[1].type: 'number' != 'string'"]
    assert _token_diffs(en, tr) == ["$[1].title: technical tokens changed"]


@verifies("COM-1313", note="init picks the locale's version and records the file.")
def test_init_methodology_language_from_locale(tmp_path):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init
    from src.config.methodology_catalog import locale_language

    assert locale_language("ru_RU.UTF-8") == "ru"
    assert locale_language("de_DE.UTF-8") == "de"
    assert locale_language("xx_XX.UTF-8") == "en"
    res = CliRunner().invoke(
        init, ["--path", str(tmp_path), "--non-interactive", "--language", "ru"]
    )
    assert res.exit_code == 0, res.output
    local = yaml.safe_load((tmp_path / "local.yaml").read_text(encoding="utf-8"))
    assert local["methodology_file"] == "software-ru.yaml"


@verifies("COM-1742.seed_starting_kpis", note="starting_kpis per zone.")
def test_seed_starting_kpis_cover_role_zones():
    """"""
    from src.mcp.kpi import seed_starting_kpis

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    seeded = seed_starting_kpis(load_methodology(wf))
    assert {t["owner_role"] for t in seeded} == {
        "devops",
        "tester",
        "delivery-coordinator",
        "analysis-coordinator",
        "duty-coordinator",
    }
    assert all(
        t["formula"] and t["window"] and "target" in t and "tolerance" in t
        for t in seeded
    )


@verifies("COM-1743", note="propose_starting_kpis skips present templates.")
def test_propose_starting_kpis_is_idempotent():
    """"""
    from src.mcp.kpi import propose_starting_kpis

    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    first = propose_starting_kpis(method)
    again = propose_starting_kpis(
        method, {p.id for p in first}, {p.attributes["template"] for p in first}
    )
    assert first and again == []


@verifies("COM-1743.propose_starting_kpis", note="real CLI and model storage.")
def test_propose_starting_kpis_command_persists_drafts_once(tmp_path, monkeypatch):
    """"""
    from click.testing import CliRunner

    import src.tracing as tracing
    from src.cli.commands_init import propose_starting_kpis_command
    from src.journal.reader import JournalReader
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    (tmp_path / "project.yaml").write_text("key: kpi-test\n")
    (tmp_path / "methodology.yaml").write_text(SAMPLE_METHODOLOGY_PATH.read_text())
    storage = shared_storage(tmp_path)
    storage.write_element(
        Element(
            id="KPI-001",
            aspect="metrics",
            element_type="kpi",
            title="Owner KPI",
            attributes={"target": 42},
        ),
        dedupe_by_title=False,
    )
    runner = CliRunner()
    from src.config.methodology import MethodologyManager

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack not installed")
    first = runner.invoke(propose_starting_kpis_command, ["--path", str(tmp_path)])
    assert first.exit_code == 0, first.output
    assert "Proposed 19" in first.output
    proposed = [
        storage.read_element(e.id) for e in storage.list_all() if e.id != "KPI-001"
    ]
    assert len(proposed) == 19
    assert all(
        e.status == ElementStatus.DRAFT
        and e.attributes["template"].startswith("start-")
        for e in proposed
    )
    assert {e.attributes["owner_role"] for e in proposed} == {
        "devops",
        "tester",
        "delivery-coordinator",
        "analysis-coordinator",
        "duty-coordinator",
    }
    assert storage.read_element("KPI-001").attributes["target"] == 42
    second = runner.invoke(propose_starting_kpis_command, ["--path", str(tmp_path)])
    assert second.exit_code == 0, second.output
    assert "Proposed 0" in second.output
    assert len(storage.list_all()) == 20
    assert len(list(JournalReader(tmp_path).iter_events(kinds=["kpi/proposed"]))) == 1


# ======================================================================
# Core package metadata (REQ-280, REQ-281)
# ======================================================================

_ROOT = Path(__file__).resolve().parent.parent


def _pyproject() -> dict:
    import tomllib

    return tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


@verifies("REQ-280")
def test_declared_range_is_capped_and_matches_classifiers():
    """"""
    project = _pyproject()["project"]
    spec = project["requires-python"]
    assert ">=3.11" in spec and "<3." in spec
    upper = int(spec.split("<3.")[1].split(",")[0])
    versions = sorted(
        int(c.rsplit("3.", 1)[1])
        for c in project["classifiers"]
        if c.startswith("Programming Language :: Python :: 3.")
    )
    assert versions == list(range(11, upper))


@verifies("REQ-281")
def test_core_dependencies_lack_embedding():
    """"""
    project = _pyproject()["project"]
    core = " ".join(project["dependencies"]).lower()
    assert "fastembed" not in core and "onnxruntime" not in core
    extra = " ".join(project["optional-dependencies"]["embeddings"]).lower()
    assert "fastembed" in extra and "onnxruntime" in extra


@verifies("REQ-280")
def test_ci_wheel_install_matrix():
    """"""
    ci = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = ci.split("wheel-install:")[1].split("\n  test:")[0]
    assert '"3.11"' in job and '"3.14"' in job
    assert "spec-editor" in job and "--version" in job and "*.whl" in job


# ======================================================================
# COM-2096: upgrade_project_methodology
# ======================================================================


def _stale_project(tmp_path: Path) -> Path:
    """A project whose methodology.yaml lacks `observation` and has its own change."""
    from src.config.methodology import upgrade_project_methodology  # noqa: F401

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    raw = yaml.safe_load(wf.read_text(encoding="utf-8"))
    for aspect in raw["aspects"]:
        for et in aspect["element_types"]:
            et["attributes"] = [
                a for a in et.get("attributes", []) if a["name"] != "observation"
            ]
    raw["aspects"][0]["element_types"][0]["attributes"].append(
        {"name": "my_extra", "type": "string", "title": "Project own"}
    )
    _write_yaml(tmp_path / "methodology.yaml", raw)
    return tmp_path


def test_upgrade_project_methodology(tmp_path):
    from src.config.methodology import upgrade_project_methodology

    project = _stale_project(tmp_path)
    merged = upgrade_project_methodology(project, data_path("methodologies"), "en")
    assert merged and all(attr == "observation" for _, _, attr in merged)
    assert ("modules", "component", "observation") in merged
    method = load_methodology(project / "methodology.yaml")
    et = get_element_type(method, "modules", "component")
    assert "observation" in {a.name for a in et.attributes}
    first = method.aspects[0].element_types[0]
    assert "my_extra" in {a.name for a in first.attributes}
    before = (project / "methodology.yaml").read_text(encoding="utf-8")
    assert upgrade_project_methodology(project, data_path("methodologies"), "en") == []
    assert (project / "methodology.yaml").read_text(encoding="utf-8") == before


@pytest.mark.asyncio
@pytest.mark.usefixtures("identified_tool_caller")
@verifies(
    "COM-2096",
    note="upgraded methodology declares observation on every template element type that carries it and updating a requirement's observation.text succeeds.",
)
async def test_upgrade_then_write_observation(tmp_path):
    from src.agents.tools import write_element_tool
    from src.config.methodology import upgrade_project_methodology
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    project = _stale_project(tmp_path)
    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    template = load_methodology(wf)
    expected_types = {
        (aspect.name, et.name)
        for aspect in template.aspects
        for et in aspect.element_types
        if "observation" in {a.name for a in et.attributes}
    }
    assert expected_types
    assert ("non_functional", "requirement") in expected_types

    before_method = load_methodology(project / "methodology.yaml")
    for aspect_name, et_name in expected_types:
        et = get_element_type(before_method, aspect_name, et_name)
        assert "observation" not in {a.name for a in et.attributes}

    upgrade_project_methodology(project, data_path("methodologies"))
    method = load_methodology(project / "methodology.yaml")
    for aspect_name, et_name in expected_types:
        et = get_element_type(method, aspect_name, et_name)
        assert "observation" in {a.name for a in et.attributes}, (
            f"{aspect_name}.{et_name} missing observation after upgrade"
        )

    storage = FilesystemStorage(project)
    initial_obs = {
        "text": "Initial observation",
        "source": "SRC-001",
        "added_at": "2026-11-01T00:00:00+00:00",
    }
    storage.write_element(
        Element(
            id="REQ-001",
            aspect="non_functional",
            element_type="requirement",
            title="R",
            status=ElementStatus.DRAFT,
            attributes={"observation": initial_obs},
        )
    )
    updated_obs = {**initial_obs, "text": "Changed"}
    res = await write_element_tool(
        storage,
        method,
        aspect="non_functional",
        element_type="requirement",
        title="R",
        id="REQ-001",
        intent="update",
        attributes={"observation": updated_obs},
    )
    assert res.get("status") != "error", res
    stored = storage.read_element("REQ-001")
    assert stored.attributes["observation"] == updated_obs
    assert stored.attributes["observation"]["text"] == "Changed"


_UNUSUAL = (
    "# project header comment   \n"
    "name: 'waterfall'\n"
    "aspects:\n"
    '  - name: "modules"   # trailing comment\n'
    "    title: >-\n"
    "      Modules\n"
    "      folded\n"
    "    element_types:\n"
    "      -   name: 'component'\n"
    '          title: "Comp\\tonent"\n'
    "          attributes:\n"
    "              # keep me\n"
    "              - {name: my_flow, type: string}\n"
    '              - name: "my_quoted"\n'
    "                title: |\n"
    "                    literal\n"
    "                      indented\n"
    "                type: 'string'\n"
    "\n"
    "\n"
    "# trailing file comment"
)


def _strip_observation_blocks_text(text: str) -> str:
    """Remove `observation` attribute entries as raw text without re-serialising."""
    from src.config.methodology import _content_end, _node_get, _node_items, _scalar

    lines = text.splitlines(keepends=True)
    root = yaml.compose(text)
    spans: list[tuple[int, int]] = []
    for aspect in _node_items(_node_get(root, "aspects")):
        for et in _node_items(_node_get(aspect, "element_types")):
            attrs = _node_get(et, "attributes")
            items = _node_items(attrs)
            if not items or getattr(attrs, "flow_style", False):
                continue
            remaining = [
                item
                for item in items
                if _scalar(_node_get(item, "name")) != "observation"
            ]
            if not remaining or len(remaining) == len(items):
                continue
            for item in items:
                if _scalar(_node_get(item, "name")) == "observation":
                    start = item.start_mark.line
                    end = _content_end(lines, item.end_mark.line, start)
                    spans.append((start, end))
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    return "".join(lines)


@verifies(
    "COM-2096",
    note="unusual quoting, folding and comments stay byte-identical while missing attribute blocks are added with an add-only diff.",
)
def test_upgrade_preserves_lines(tmp_path):
    """"""
    import difflib

    from src.config.methodology import upgrade_project_methodology

    target = tmp_path / "methodology.yaml"
    original = _UNUSUAL.encode("utf-8")
    target.write_bytes(original)
    before_bytes = original.splitlines(keepends=True)
    before_text = original.decode("utf-8").splitlines()

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack not installed")
    merged = upgrade_project_methodology(tmp_path, data_path("methodologies"), "en")
    assert ("modules", "component", "observation") in merged
    assert ("modules", "component", "interface") in merged

    after_raw = target.read_bytes()
    after_bytes = after_raw.splitlines(keepends=True)
    it = iter(after_bytes)
    assert all(
        line in it for line in before_bytes
    )  # every original line byte-identical
    assert len(after_bytes) > len(before_bytes)

    parsed = yaml.safe_load(after_raw)
    comp = next(
        et for et in parsed["aspects"][0]["element_types"] if et["name"] == "component"
    )
    attr_names = {a["name"] for a in comp["attributes"]}
    assert {"my_flow", "my_quoted", "observation", "interface"} <= attr_names

    after_text = after_raw.decode("utf-8").splitlines()
    diff = [
        d
        for d in difflib.unified_diff(before_text, after_text, lineterm="", n=0)
        if d[:1] in "+-" and not d.startswith(("+++", "---"))
    ]
    assert diff
    assert all(d.startswith("+") for d in diff), diff
    assert any("name: observation" in d for d in diff)


@pytest.mark.asyncio
@pytest.mark.usefixtures("identified_tool_caller")
@verifies(
    "COM-2096",
    note="on a copy of this project's methodology.yaml the line diff has no removed lines, get_methodology declares observation, and updating REQ-055 observation.text succeeds.",
)
@verifies(
    "COM-2817.pass_core_tests",
    "COM-2817",
    note="a tree without its own methodology.yaml copies the shipped template.",
)
async def test_upgrade_diff_added_only(tmp_path):
    """"""
    import difflib
    import shutil

    from src.agents.tools import get_methodology_tool, write_element_tool
    from src.config.methodology import upgrade_project_methodology
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack not installed")
    source = _ROOT / "methodology.yaml"
    if not source.is_file():  # exported/core-only tree has no project methodology.yaml
        source = SAMPLE_METHODOLOGY_PATH

    direct_dir = tmp_path / "direct"
    direct_dir.mkdir()
    target = direct_dir / "methodology.yaml"
    shutil.copyfile(source, target)
    before = target.read_text(encoding="utf-8").splitlines()
    direct_merged = upgrade_project_methodology(direct_dir, data_path("methodologies"))
    after = target.read_text(encoding="utf-8").splitlines()
    diff = [
        d
        for d in difflib.unified_diff(before, after, lineterm="", n=0)
        if d[:1] in "+-" and not d.startswith(("+++", "---"))
    ]
    assert not [d for d in diff if d.startswith("-")], diff

    # When the project's methodology.yaml already carries `observation`, also
    # exercise an actual merge by textually removing `observation` blocks from
    # a copy of the same file and verifying the add-only diff restores them.
    if ("non_functional", "requirement", "observation") not in direct_merged:
        stale_dir = tmp_path / "stale"
        stale_dir.mkdir()
        stale_target = stale_dir / "methodology.yaml"
        stale_text = _strip_observation_blocks_text(source.read_text(encoding="utf-8"))
        stale_target.write_text(stale_text, encoding="utf-8")
        stale_before = stale_text.splitlines()
        stale_merged = upgrade_project_methodology(
            stale_dir, data_path("methodologies")
        )
        assert ("non_functional", "requirement", "observation") in stale_merged
        stale_after = stale_target.read_text(encoding="utf-8").splitlines()
        stale_diff = [
            d
            for d in difflib.unified_diff(stale_before, stale_after, lineterm="", n=0)
            if d[:1] in "+-" and not d.startswith(("+++", "---"))
        ]
        assert not [d for d in stale_diff if d.startswith("-")], stale_diff
        assert any(d.startswith("+") and "observation" in d for d in stale_diff), (
            stale_diff
        )
        target = stale_target
        project_dir = stale_dir
    else:
        assert any(d.startswith("+") and "observation" in d for d in diff), diff
        project_dir = direct_dir

    method = load_methodology(target)
    doc = await get_methodology_tool(method)
    nf_aspect = next(a for a in doc["aspects"] if a["name"] == "non_functional")
    req_type = next(
        et for et in nf_aspect["element_types"] if et["name"] == "requirement"
    )
    assert "observation" in {a["name"] for a in req_type["attributes"]}

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    template = load_methodology(wf)
    template_obs_types = {
        (aspect.name, et.name)
        for aspect in template.aspects
        for et in aspect.element_types
        if "observation" in {a.name for a in et.attributes}
    }
    doc_attrs = {
        (a["name"], et["name"]): {attr["name"] for attr in et["attributes"]}
        for a in doc["aspects"]
        for et in a["element_types"]
    }
    for pair in template_obs_types:
        if pair in doc_attrs:
            assert "observation" in doc_attrs[pair], (
                f"get_methodology missing observation on {pair}"
            )

    storage = FilesystemStorage(project_dir)
    initial_obs = {
        "text": "Initial REQ-055 observation",
        "source": "SRC-BUG-110",
        "added_at": "2026-09-26T04:51:11.098Z",
    }
    storage.write_element(
        Element(
            id="REQ-055",
            aspect="non_functional",
            element_type="requirement",
            title="Single interface language on all screens of the new UI",
            status=ElementStatus.DRAFT,
            attributes={"observation": initial_obs},
        )
    )
    updated_obs = {**initial_obs, "text": "Updated REQ-055 observation"}
    res = await write_element_tool(
        storage,
        method,
        aspect="non_functional",
        element_type="requirement",
        title="Single interface language on all screens of the new UI",
        id="REQ-055",
        intent="update",
        attributes={"observation": updated_obs},
    )
    assert res.get("status") != "error", res
    stored = storage.read_element("REQ-055")
    assert stored.attributes["observation"] == updated_obs
    assert stored.attributes["observation"]["text"] == "Updated REQ-055 observation"


@verifies(
    "COM-2096", note="quoting, folding, comments and spacing stay byte-identical."
)
def test_upgrade_preserves_unusual_formatting_bytes(tmp_path):
    """"""
    from src.config.methodology import upgrade_project_methodology

    target = tmp_path / "methodology.yaml"
    original = _UNUSUAL.encode("utf-8")
    target.write_bytes(original)
    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack not installed")
    merged = upgrade_project_methodology(tmp_path, data_path("methodologies"), "en")
    assert ("modules", "component", "observation") in merged
    after = target.read_bytes()
    before_lines = original.splitlines(keepends=True)
    after_lines = after.splitlines(keepends=True)
    it = iter(after_lines)
    assert all(line in it for line in before_lines)
    assert len(after_lines) > len(before_lines)
    assert yaml.safe_load(after)["aspects"][0]["element_types"][0]["attributes"][0] == {
        "name": "my_flow",
        "type": "string",
    }
    before_text = target.read_text(encoding="utf-8")
    assert upgrade_project_methodology(tmp_path, data_path("methodologies"), "en") == []
    assert target.read_text(encoding="utf-8") == before_text


@pytest.mark.asyncio
@pytest.mark.usefixtures("identified_tool_caller")
@verifies(
    "COM-2096",
    note="observation.text updates through write_element on a copy of this project's methodology.yaml.",
)
@verifies(
    "COM-2817.pass_core_tests",
    "COM-2817",
    note="a tree without its own methodology.yaml copies the shipped template.",
)
async def test_upgrade_project_copy_then_update_observation_text(tmp_path):
    """"""
    import shutil

    from src.agents.tools import write_element_tool
    from src.config.methodology import upgrade_project_methodology
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack not installed")
    source = _ROOT / "methodology.yaml"
    if not source.is_file():  # the project model is not published
        source = SAMPLE_METHODOLOGY_PATH
    shutil.copyfile(source, tmp_path / "methodology.yaml")
    upgrade_project_methodology(tmp_path, data_path("methodologies"))
    method = load_methodology(tmp_path / "methodology.yaml")
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="M",
            status=ElementStatus.DRAFT,
        )
    )
    first = {
        "text": "First",
        "source": "SRC-001",
        "added_at": "2026-11-01T00:00:00+00:00",
    }
    second = {**first, "text": "Second"}
    for obs in (first, second):
        res = await write_element_tool(
            storage,
            method,
            aspect="modules",
            element_type="module",
            title="M",
            id="MOD-001",
            intent="update",
            attributes={"observation": obs},
        )
        assert res.get("status") != "error", res
    assert storage.read_element("MOD-001").attributes["observation"]["text"] == "Second"


@verifies("COM-2197.seed_duty_kpis", note="six duty kpis, no duplicates.")
def test_seed_duty_kpis(tmp_path, monkeypatch):
    """"""
    import src.tracing as tracing
    from src.mcp.kpi import seed_duty_kpis
    from src.storage.filesystem import shared_storage

    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    (tmp_path / "project.yaml").write_text("key: duty-kpi\n")
    (tmp_path / "methodology.yaml").write_text(SAMPLE_METHODOLOGY_PATH.read_text())
    first = seed_duty_kpis(tmp_path)
    assert len(first) == 6
    storage = shared_storage(tmp_path)
    kpis = [storage.read_element(e.id) for e in storage.list_all()]
    assert len(kpis) == 6
    assert {k.attributes["owner_role"] for k in kpis} == {"duty-coordinator"}
    assert all(
        k.attributes[a] not in (None, "")
        for k in kpis
        for a in ("formula", "window", "target", "tolerance")
    )
    targets = {k.attributes["template"]: k.attributes["target"] for k in kpis}
    assert targets["duty-plan-without-live-work"] == 30
    assert targets["duty-team-questions-unanswered"] == 0
    assert targets["duty-decision-agreement"] == 0.9
    assert targets["duty-false-findings-share"] == 0.1
    from src.mcp.kpi import lint_kpi_formula

    assert all(lint_kpi_formula(k) == [] for k in kpis)
    incident = next(
        k for k in kpis if k.attributes["template"] == "duty-incident-resolution"
    )
    assert incident.attributes["detection_target_ticks"] == 1
    assert incident.attributes["target"] == 30
    assert seed_duty_kpis(tmp_path) == []
    assert len(storage.list_all()) == 6


def _waterfall():
    return load_methodology(SAMPLE_METHODOLOGY_PATH)


@verifies("COM-2314")
def test_build_artifact_attributes():
    """"""
    et = get_element_type(_waterfall(), "implementation", "build_artifact")
    names = {a.name for a in et.attributes}
    assert {"build_command", "output", "tool", "inputs"} <= names


@verifies("COM-2316", "REQ-423")
def test_depends_on_targets():
    """"""
    m = _waterfall()
    rt = next(
        r for r in get_aspect(m, "modules").relationship_types if r.name == "depends_on"
    )
    assert {"modules", "implementation"} <= set(rt.target_aspects)
    src = next(
        r for r in get_aspect(m, "sources").relationship_types if r.name == "depends_on"
    )
    assert {
        "sources",
        "user_scenarios",
        "user_interface",
        "data_entities",
        "non_functional",
    } <= set(src.target_aspects)


@verifies("COM-2318")
def test_module_implements_entity():
    """"""
    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    m = load_methodology(wf)
    impl = next(
        r
        for r in get_aspect(m, "implementation").relationship_types
        if r.name == "implements"
    )
    assert "data_entities" not in impl.target_aspects
    alt = next(
        r
        for r in get_aspect(m, "modules").relationship_types
        if r.name == "operates_on"
    )
    assert alt.target_aspects == ["data_entities"]


def _bundled_methodologies():
    from src.config.methodology import load_kernel

    wf = MethodologyManager().find("waterfall")
    if wf is not None:
        paths = sorted(wf.parent.glob("waterfall*.yaml"))
    else:
        paths = sorted(data_path("methodologies").glob("lean*.yaml"))
    assert paths
    methodologies = [load_methodology(p) for p in paths]
    kernel = load_kernel()
    assert kernel is not None
    return [kernel, *methodologies]


def _waterfall_project(tmp_path: Path):
    from src.storage.filesystem import FilesystemStorage

    text = (SAMPLE_METHODOLOGY_PATH).read_text(encoding="utf-8")
    (tmp_path / "methodology.yaml").write_text(text, encoding="utf-8")
    return FilesystemStorage(tmp_path), load_methodology(tmp_path / "methodology.yaml")


@verifies("COM-1156.declare_kpi_type")
@pytest.mark.usefixtures("identified_tool_caller")
async def test_kpi_root_type(tmp_path: Path):
    """"""
    from src.agents.tools import write_element_tool
    from src.config.methodology import get_hierarchy, get_root_types

    storage, _ = _waterfall_project(tmp_path)
    for n, m in enumerate(_bundled_methodologies(), start=901):
        assert get_hierarchy(m, "metrics")["kpi"] is None
        assert "kpi" in get_root_types(m)
        kpi = get_element_type(m, "metrics", "kpi")
        assert kpi.has_declared_parent()
        assert kpi.parent is None
        kpi_id = f"KPI-{n}"
        result = await write_element_tool(
            storage,
            m,
            aspect="metrics",
            element_type="kpi",
            id=kpi_id,
            title=f"Daily cost {kpi_id} under {m.name}",
            attributes={"formula": "cost_usd(role) [24h]", "window": "24h"},
            intent="create",
        )
        assert result["status"] == "ok", (m.name, result)
        assert result["element_id"] == kpi_id
        assert storage.read_element(kpi_id).parent is None


@verifies("COM-1156.declare_kpi_type")
@pytest.mark.usefixtures("identified_tool_caller")
async def test_metrics_hierarchy_unchanged(tmp_path: Path):
    """"""
    from src.agents.tools import run_validate_tool
    from src.config.engine import MethodologyEngine
    from src.config.methodology import get_hierarchy
    from src.storage.models import Element

    expected = {
        "gauge": None,
        "event": "gauge",
        "dashboard": "event",
        "alert": "dashboard",
        "kpi": None,
    }
    for m in _bundled_methodologies():
        assert get_hierarchy(m, "metrics") == expected, m.name

    storage, methodology = _waterfall_project(tmp_path)
    chain = [
        ("gauge", "GAU-901", None),
        ("event", "EVE-901", "GAU-901"),
        ("dashboard", "DAS-901", "EVE-901"),
        ("alert", "ALE-901", "DAS-901"),
    ]
    for element_type, element_id, parent in chain:
        storage.write_element(
            Element(
                aspect="metrics",
                element_type=element_type,
                id=element_id,
                title=f"Existing {element_type}",
                parent=parent,
                derived_from=["SRC-1"],
            )
        )
    report = await run_validate_tool(storage, MethodologyEngine(methodology))
    ids = {element_id for _, element_id, _ in chain}
    assert [e for e in report["errors"] if e.get("element_id") in ids] == []


@verifies(
    "COM-1156.declare_kpi_type",
    note="kpi attributes and relationships in every bundled methodology.",
)
def test_kpi_attributes():
    """"""
    from src.config.methodology import get_relationship_type

    expected = {
        "formula",
        "window",
        "unit",
        "target",
        "direction",
        "tolerance",
        "owner_role",
        "review_every",
    }
    for m in _bundled_methodologies():
        kpi = get_element_type(m, "metrics", "kpi")
        assert kpi is not None
        assert expected <= {a.name for a in kpi.attributes}
        for rel in ("measures", "derived_from"):
            assert get_relationship_type(m, rel) is not None


@verifies(
    "COM-1156.lint_kpi_formula",
    note="undeclared measure is an error, declared ones pass.",
)
def test_kpi_lint_unknown_measure():
    """"""
    from src.mcp.kpi import lint_kpi_formula
    from src.storage.models import Element

    def make(formula: str) -> Element:
        return Element(
            aspect="metrics",
            element_type="kpi",
            id="KPI-901",
            title="t",
            attributes={"formula": formula},
        )

    for ok in (
        "cost_usd(role) [24h]",
        "stage_minutes(coding) [7d]",
        "ratio(count(bug, open), count(task, all)) [7d]",
        "median(stage_minutes(coding)) [7d]",
        "p90(stage_minutes(coding)) [1h]",
    ):
        assert lint_kpi_formula(make(ok)) == [], ok
    errors = lint_kpi_formula(make("ratio(foo(x), count(a, b)) [7d]"))
    assert len(errors) == 1 and "foo" in errors[0]


@verifies(
    "COM-2748.write_product_kpi", note="init, product kpis, validate --strict clean."
)
def test_product_kpi_strict_clean(tmp_path: Path):
    """@implements python -m pytest -q tests/test_methodology.py -k product_kpi_strict_clean"""
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config.methodology import load_methodology
    from src.mcp.kpi import (
        DUTY_ZONE_KPIS,
        propose_missing_starting_kpis,
        seed_duty_kpis,
        seed_starting_kpis,
        write_product_kpi,
    )
    from src.roles import self_improvement as si
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    project = tmp_path / "empty"
    project.mkdir()
    out = CliRunner().invoke(cli, ["init", "--path", str(project), "--non-interactive"])
    assert out.exit_code == 0, (out.output, out.exception)

    # Every kpi the product writes into a project: starting, duty and role zone ones.
    method = load_methodology(project / "methodology.yaml")
    method.kpi_templates = seed_starting_kpis(method)
    aspect_written = [e.id for e in propose_missing_starting_kpis(project, method)]
    aspect_written += [e.id for e in seed_duty_kpis(project)]
    role_written: list[str] = []
    for role, specs in {**si.ROLE_KPIS, "reengineer": si._GENERIC_KPIS}.items():
        role_written += si._ensure_kpi_elements(project, role, specs).values()
    role_written += si._ensure_kpi_elements(
        project, si.CODE_SIZE_ROLE, [{**s, "target": 1.0} for s, _ in si.CODE_SIZE_KPIS]
    ).values()

    storage = shared_storage(project)
    kpis = {s.id for s in storage.list_all() if s.element_type == "kpi"}
    assert len(aspect_written) >= 4 and set(aspect_written) <= kpis
    role_store = si._load_role_kpi_store(project)
    assert set(role_written) <= set(role_store)
    assert not (set(role_written) & kpis)
    for kid in role_written:
        assert role_store[kid].get("formula"), kid
    expected_count = (
        len(method.kpi_templates)
        + len(DUTY_ZONE_KPIS)
        + sum(len(specs) for specs in si.ROLE_KPIS.values())
        + len(si._GENERIC_KPIS)
        + len(si.CODE_SIZE_KPIS)
    )
    assert len(set(aspect_written) | set(role_written)) == expected_count
    for kpi_id in kpis:
        assert storage.read_element(kpi_id).attributes.get("formula"), kpi_id

    result = CliRunner().invoke(
        cli, ["validate", "--path", str(project), "--strict", "--json"]
    )
    report = json.loads(result.output.strip().splitlines()[-1])["model"]
    assert report["passed"] is True
    assert report["errors"] == [], report["errors"]
    assert not [w for w in report["warnings"] if "kpi_formula" in w["message"]]

    # An undeclared formula measure never reaches the project.
    bad = Element(
        aspect="metrics",
        element_type="kpi",
        id="KPI-999",
        title="Undeclared",
        attributes={"formula": "ratio(foo(x), count(a, b)) over 7d"},
    )
    with pytest.raises(ValueError, match="kpi_formula_undeclared_measure"):
        write_product_kpi(storage, bad)
    assert "KPI-999" not in {s.id for s in shared_storage(project).list_all()}


@verifies(
    "COM-2898.enforce_validate_strict",
    note="validate --strict exits non-zero on warnings in both text and --json modes and zero when clean.",
)
def test_validate_strict_warnings_consistent(tmp_path):
    """enforce_validate_strict behaves identically in text and --json modes."""
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.cli.commands_core import enforce_validate_strict
    from src.mcp.validator import ValidationReport
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    # Direct unit check of enforce_validate_strict
    clean_report = ValidationReport(passed=True)
    assert enforce_validate_strict(clean_report, strict=False) == 0
    assert enforce_validate_strict(clean_report, strict=True) == 0

    warn_report = ValidationReport(passed=True)
    warn_report.add_warning("EL-1", "title", "sample warning")
    assert enforce_validate_strict(warn_report, strict=False) == 0
    assert enforce_validate_strict(warn_report, strict=True) == 1

    err_report = ValidationReport(passed=False)
    err_report.add_error("EL-1", "title", "sample error")
    assert enforce_validate_strict(err_report, strict=False) == 1
    assert enforce_validate_strict(err_report, strict=True) == 1

    runner = CliRunner()

    # 1. Clean project (0 errors, 0 warnings): exits 0 in both text and --json modes with --strict
    import shutil

    clean_proj = tmp_path / "clean_proj"
    clean_proj.mkdir()
    shutil.copy(SAMPLE_METHODOLOGY_PATH, clean_proj / "methodology.yaml")
    (clean_proj / "aspects").mkdir()

    clean_text = runner.invoke(cli, ["validate", "--path", str(clean_proj), "--strict"])
    clean_json = runner.invoke(
        cli, ["validate", "--path", str(clean_proj), "--strict", "--json"]
    )
    clean_payload = json.loads(clean_json.output.strip().splitlines()[-1])["model"]
    assert clean_payload["errors"] == []
    assert clean_payload["warnings"] == []
    assert clean_text.exit_code == 0, clean_text.output
    assert clean_json.exit_code == 0, clean_json.output

    # 2. Projects with warnings only: exit 0 without --strict, non-zero with --strict
    #    identically in BOTH text and --json modes on every project.
    warn_proj_a = tmp_path / "warn_proj_a"
    warn_proj_a.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        warn_proj_a / "methodology.yaml",
    )
    storage = shared_storage(warn_proj_a)
    storage.write_element(
        Element(
            aspect="modules",
            element_type="module",
            id="MOD-001",
            title="Standalone module",
            derived_from=["SRC-1"],
        )
    )

    warn_proj_b = tmp_path / "warn_proj_b"
    warn_proj_b.mkdir()
    init_warn = runner.invoke(
        cli,
        [
            "init",
            "--path",
            str(warn_proj_b),
            "--methodology",
            "lean",
            "--non-interactive",
        ],
    )
    assert init_warn.exit_code == 0, init_warn.output
    shared_storage(warn_proj_b).write_element(
        Element(
            aspect="backlog",
            element_type="item",
            id="ITM-001",
            title="Initialized item",
            derived_from=["SRC-1"],
            attributes={"undeclared_flag": True},
        )
    )

    for proj in (warn_proj_a, warn_proj_b):
        non_strict_text = runner.invoke(cli, ["validate", "--path", str(proj)])
        non_strict_json = runner.invoke(
            cli, ["validate", "--path", str(proj), "--json"]
        )
        assert non_strict_text.exit_code == 0, non_strict_text.output
        assert non_strict_json.exit_code == 0, non_strict_json.output

        strict_text = runner.invoke(cli, ["validate", "--path", str(proj), "--strict"])
        strict_json = runner.invoke(
            cli, ["validate", "--path", str(proj), "--strict", "--json"]
        )
        warn_payload = json.loads(strict_json.output.strip().splitlines()[-1])["model"]
        assert warn_payload["errors"] == []
        assert len(warn_payload["warnings"]) >= 1
        assert strict_text.exit_code != 0, strict_text.output
        assert strict_json.exit_code != 0, strict_json.output
        assert strict_text.exit_code == strict_json.exit_code


@verifies("COM-2096")
def test_init_old_methodology_upgrade_sets_version(tmp_path, monkeypatch):
    from src.cli.commands_init import _offer_methodology_upgrade
    from src.config.methodology import upgrade_project_methodology

    wf = MethodologyManager().find("waterfall")
    if wf is None:
        pytest.skip("waterfall methodology pack not installed")
    template_raw = yaml.safe_load(wf.read_text(encoding="utf-8"))
    template_version = str(template_raw["version"])

    old_raw = yaml.safe_load(wf.read_text(encoding="utf-8"))
    old_raw["version"] = "1.0"
    for aspect in old_raw["aspects"]:
        aspect["element_types"] = [
            item
            for item in aspect["element_types"]
            if item["name"] not in {"screen", "field"}
        ]
    target = tmp_path / "methodology.yaml"
    header = "# project-local header comment\n"
    target.write_text(
        header + yaml.safe_dump(old_raw, sort_keys=False), encoding="utf-8"
    )
    before_lines = target.read_bytes().splitlines(keepends=True)
    other_before = [line for line in before_lines if not line.startswith(b"version:")]

    monkeypatch.setattr("src.cli.commands_init.click.confirm", lambda *a, **kw: True)
    _offer_methodology_upgrade(tmp_path, "en", ask=True)

    after_bytes = target.read_bytes()
    after_lines = after_bytes.splitlines(keepends=True)
    assert load_methodology(target).version == template_version
    assert yaml.safe_load(after_bytes)["version"] == template_version
    it = iter(after_lines)
    assert all(line in it for line in other_before)
    assert f"version: '{template_version}'\n".encode() in after_lines
    assert b"version: '1.0'\n" not in after_lines
    assert upgrade_project_methodology(tmp_path, data_path("methodologies"), "en") == []
    assert target.read_bytes() == after_bytes


@verifies("COM-1193")
def test_init_empty_folder_no_op_failed(tmp_path: Path, monkeypatch):
    """init on an empty folder skips project journalling for bundled templates and emits no op/failed."""
    from click.testing import CliRunner

    from src import tracing
    from src.cli.commands_init import init
    from src.journal import reset_journal_cache

    reset_journal_cache()
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    failed: list[tuple[str, dict]] = []
    orig_finish = tracing.finish_operation_event

    def _spy(event: str, *args, **kwargs):
        if event == "op/failed":
            failed.append((event, dict(kwargs)))
        return orig_finish(event, *args, **kwargs)

    monkeypatch.setattr(tracing, "finish_operation_event", _spy)

    res = CliRunner().invoke(
        init, ["--path", str(tmp_path), "--non-interactive", "--language", "en"]
    )
    assert res.exit_code == 0, res.output
    assert failed == []


@verifies("COM-3005")
def test_plan_lifecycle_table_loaded_and_extensible(tmp_path: Path):
    """Methodology declares all 11 plan lifecycle states as data and extends cleanly with custom steps."""
    from src.config.methodology import (
        PlanDeadlineKind,
        load_plan_lifecycle,
    )

    expected_states = {
        "analysis_applied",
        "coding",
        "deploy_to_test",
        "verify",
        "fix",
        "criteria_retarget",
        "reverify",
        "superseded",
        "tested",
        "released",
        "closed",
    }

    lifecycle = load_plan_lifecycle(SAMPLE_METHODOLOGY_PATH)
    assert set(lifecycle.states_by_name) == expected_states
    assert lifecycle.initial_state == "analysis_applied"

    for name in expected_states:
        state = lifecycle.get_state(name)
        assert state is not None
        assert state.owner_role.strip()
        assert state.deadline is not None
        if state.terminal:
            assert state.transitions == []
            assert state.deadline.kind == PlanDeadlineKind.NONE
        else:
            assert state.pending_action and state.pending_action.strip()
            assert state.transitions
            for tr in state.transitions:
                assert tr.to in expected_states
                assert tr.trigger_event.strip()

    # Extending the table with custom steps (hand_back_judge, code_review)
    # loads cleanly via methodology data with no engine rule changes.
    extended_data = {
        **MINIMAL_METHODOLOGY,
        "plan_lifecycle": {
            "states": [
                {
                    "name": "coding",
                    "title": "Coding",
                    "owner_role": "developer",
                    "pending_action": "complete_coding_tasks",
                    "deadline": {"kind": "journal_max"},
                    "transitions": [
                        {"to": "code_review", "trigger_event": "task/done"},
                        {"to": "fix", "trigger_event": "task/failed"},
                        {"to": "superseded", "trigger_event": "plan/superseded"},
                        {"to": "closed", "trigger_event": "plan/terminal"},
                    ],
                },
                {
                    "name": "code_review",
                    "title": "Code review",
                    "owner_role": "developer",
                    "pending_action": "review_code_diff",
                    "deadline": {"kind": "fixed", "seconds": 1800},
                    "transitions": [
                        {"to": "deploy_to_test", "trigger_event": "review/approved"},
                        {"to": "hand_back_judge", "trigger_event": "review/disputed"},
                        {"to": "fix", "trigger_event": "review/changes_requested"},
                    ],
                },
                {
                    "name": "hand_back_judge",
                    "title": "Hand-back judge",
                    "owner_role": "project_manager",
                    "pending_action": "judge_hand_back",
                    "deadline": {"kind": "fixed", "seconds": 900},
                    "transitions": [
                        {"to": "coding", "trigger_event": "judge/return_to_coder"},
                        {"to": "deploy_to_test", "trigger_event": "judge/accept"},
                    ],
                },
            ],
        },
    }
    ext_path = tmp_path / "methodology.yaml"
    _write_yaml(ext_path, extended_data)

    ext_lifecycle = load_plan_lifecycle(ext_path)
    assert expected_states.issubset(set(ext_lifecycle.states_by_name))
    assert "code_review" in ext_lifecycle.states_by_name
    assert "hand_back_judge" in ext_lifecycle.states_by_name
    assert ext_lifecycle.allows_transition("coding", "code_review", "task/done")
    assert ext_lifecycle.allows_transition(
        "code_review", "hand_back_judge", "review/disputed"
    )
    assert ext_lifecycle.allows_transition(
        "hand_back_judge", "coding", "judge/return_to_coder"
    )
    review_state = ext_lifecycle.get_state("code_review")
    assert review_state is not None
    assert review_state.deadline.kind == PlanDeadlineKind.FIXED
    assert review_state.deadline.seconds == 1800


@verifies("COM-3039")
def test_milestone_type_and_gate(tmp_path: Path):
    from src.config.methodology import (
        MILESTONE_KINDS,
        check_kernel,
        declare_milestone_type,
        evaluate_milestone_gate,
        get_hierarchy,
        get_relationship_type,
    )
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    kernel = load_methodology(data_path("methodologies/_kernel.yaml"))
    waterfall = load_methodology(SAMPLE_METHODOLOGY_PATH)
    assert check_kernel(kernel) == []
    assert check_kernel(waterfall) == []

    for method in (kernel, waterfall):
        milestone_et = get_element_type(method, "sources", "milestone")
        assert milestone_et is not None
        assert milestone_et.has_declared_parent()
        assert milestone_et.parent is None
        assert get_hierarchy(method, "sources") == {"source": None, "milestone": None}

        attrs = {a.name: a for a in milestone_et.attributes}
        assert "kind" in attrs
        assert attrs["kind"].required is True
        assert attrs["kind"].values == list(MILESTONE_KINDS)
        assert "target" in attrs

        includes_rt = get_relationship_type(method, "includes")
        assert includes_rt is not None
        assert includes_rt.source_aspects == ["sources"]
        assert {
            "sources",
            "modules",
            "non_functional",
            "implementation",
        }.issubset(set(includes_rt.target_aspects))
        assert includes_rt.cardinality == "many-to-many"

    # declare_milestone_type adds milestone and includes to a methodology lacking them
    minimal = Methodology(**MINIMAL_METHODOLOGY)
    gaps_before = check_kernel(minimal)
    assert any("sources" in g for g in gaps_before)
    declare_milestone_type(minimal)
    assert get_element_type(minimal, "sources", "milestone") is not None
    assert get_relationship_type(minimal, "includes") is not None
    # Idempotent
    declare_milestone_type(minimal)
    sources_aspect = get_aspect(minimal, "sources")
    assert sources_aspect is not None
    assert sum(1 for et in sources_aspect.element_types if et.name == "milestone") == 1
    assert (
        sum(1 for rt in sources_aspect.relationship_types if rt.name == "includes") == 1
    )

    # evaluate_milestone_gate: passes only when every included element is confirmed
    # and the milestone's own acceptance checks have passed.
    req_a = Element(
        aspect="non_functional",
        element_type="requirement",
        id="REQ-901",
        title="Requirement A",
        status=ElementStatus.CONFIRMED,
    )
    req_b = Element(
        aspect="modules",
        element_type="component",
        id="COM-901",
        title="Component B",
        status=ElementStatus.CONFIRMED,
    )
    milestone = Element(
        aspect="sources",
        element_type="milestone",
        id="M-1.0",
        title="Release 1.0",
        status=ElementStatus.REVIEWED,
        attributes={
            "kind": "release",
            "target": "2026-12-31",
            "acceptance": [{"id": "AC-1", "expected": "smoke check passes"}],
        },
        relationships={
            "includes": [
                RelationshipEntry(role="includes", target="REQ-901"),
                RelationshipEntry(role="includes", target="COM-901"),
            ]
        },
    )

    all_confirmed = {"REQ-901": req_a, "COM-901": req_b}

    # Passes when all included elements are confirmed and own checks pass
    ok = evaluate_milestone_gate(milestone, all_confirmed, own_checks_passed=True)
    assert ok.passed is True
    assert ok.included_total == 2
    assert ok.confirmed_ids == ["REQ-901", "COM-901"]
    assert ok.unconfirmed_ids == []
    assert ok.missing_ids == []
    assert ok.own_checks_passed is True
    assert ok.reasons == []

    # Passes with per-check mapping when all declared acceptance checks pass
    ok_map = evaluate_milestone_gate(
        milestone, all_confirmed, own_checks_passed={"AC-1": True}
    )
    assert ok_map.passed is True

    # Fails when own acceptance checks fail (even if all included elements are confirmed)
    own_fail = evaluate_milestone_gate(
        milestone, all_confirmed, own_checks_passed=False
    )
    assert own_fail.passed is False
    assert own_fail.own_checks_passed is False
    assert own_fail.failed_checks == ["AC-1"]

    # Fails when own acceptance check result is not passed in mapping or not recorded
    own_unrecorded = evaluate_milestone_gate(milestone, all_confirmed)
    assert own_unrecorded.passed is False
    assert own_unrecorded.failed_checks == ["AC-1"]

    # Fails when any included element is not confirmed
    unconfirmed = {
        "REQ-901": req_a,
        "COM-901": req_b.model_copy(update={"status": ElementStatus.TESTED}),
    }
    not_confirmed = evaluate_milestone_gate(
        milestone, unconfirmed, own_checks_passed=True
    )
    assert not_confirmed.passed is False
    assert not_confirmed.unconfirmed_ids == ["COM-901"]

    # Fails when any included element is missing
    missing_el = evaluate_milestone_gate(
        milestone, {"REQ-901": req_a}, own_checks_passed=True
    )
    assert missing_el.passed is False
    assert missing_el.missing_ids == ["COM-901"]

    # Validation rejects invalid milestone kind and accepts valid milestone
    (tmp_path / "methodology.yaml").write_text(
        SAMPLE_METHODOLOGY_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            aspect="sources",
            element_type="milestone",
            id="M-BAD",
            title="Bad kind milestone",
            status=ElementStatus.DRAFT,
            attributes={"kind": "invalid-kind"},
        )
    )
    bad_report = validate(storage, waterfall, fix=False)
    assert any(
        e.element_id == "M-BAD" and e.field == "attributes.kind"
        for e in bad_report.errors
    )


@verifies("REQ-516")
def test_milestone_m20_release_scope(tmp_path: Path):
    from src.config.methodology import (
        RELEASE_2_0_MILESTONE_ID,
        RELEASE_2_0_SCOPE,
        check_kernel,
        ensure_release_2_0_milestone,
        evaluate_milestone_gate,
    )
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    waterfall = load_methodology(SAMPLE_METHODOLOGY_PATH)
    assert check_kernel(waterfall) == []

    (tmp_path / "methodology.yaml").write_text(
        SAMPLE_METHODOLOGY_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    storage = FilesystemStorage(tmp_path)

    # Seed the release 2.0 scope elements so M-2.0 validates cleanly end-to-end
    src_anchor = Element(
        aspect="sources",
        element_type="source",
        id="SRC-1257",
        title="Release 2.0 milestone scope",
        status=ElementStatus.CONFIRMED,
    )
    storage.write_element(src_anchor)

    mod = Element(
        aspect="modules",
        element_type="module",
        id="MOD-005",
        title="Methodology Engine Module",
        status=ElementStatus.CONFIRMED,
        derived_from=["SRC-1257"],
        attributes={
            "acceptance": [{"id": "AC-1", "expected": "methodology validates cleanly"}],
            "estimate": {
                "size": "S",
                "novelty": "edit",
                "modules": ["MOD-005"],
                "risk": "low",
            },
        },
    )
    storage.write_element(mod)

    for group_name, ids in RELEASE_2_0_SCOPE.items():
        for eid in ids:
            is_req = eid.startswith("REQ-")
            el = Element(
                aspect="non_functional" if is_req else "modules",
                element_type="requirement" if is_req else "component",
                id=eid,
                title=f"Release 2.0 {group_name} ({eid})",
                status=ElementStatus.CONFIRMED,
                parent=None if is_req else "MOD-005",
                derived_from=["SRC-1257"],
                relationships=(
                    {
                        "applies_to": [
                            RelationshipEntry(role="applies_to", target="MOD-005")
                        ]
                    }
                    if is_req
                    else {}
                ),
                attributes={
                    "acceptance": [{"id": "AC-1", "expected": f"{eid} verified"}],
                    "estimate": {
                        "size": "S",
                        "novelty": "edit",
                        "modules": ["MOD-005"],
                        "risk": "low",
                    },
                },
            )
            storage.write_element(el)
            if not is_req:
                mod.children.append(eid)
    storage.write_element(mod)

    ensure_release_2_0_milestone(storage)
    m20 = storage.read_element(RELEASE_2_0_MILESTONE_ID)
    assert m20 is not None
    assert m20.id == "M-2.0"
    assert m20.aspect == "sources"
    assert m20.element_type == "milestone"
    assert m20.attributes.get("kind") == "release"
    assert m20.attributes.get("target")

    included_targets = {entry.target for entry in m20.relationships.get("includes", [])}
    assert set(RELEASE_2_0_SCOPE.keys()) == {
        "full_test_suite",
        "screencasts_and_gallery",
        "native_core_benchmark",
        "vscode_extension",
        "final_checks",
    }
    for group_name, ids in RELEASE_2_0_SCOPE.items():
        assert set(ids).issubset(included_targets), (
            f"M-2.0 is missing {group_name} scope elements: {set(ids) - included_targets}"
        )

    report = validate(storage, waterfall, fix=False)
    m20_errors = [e for e in report.errors if e.element_id == "M-2.0"]
    m20_warnings = [w for w in report.warnings if w.element_id == "M-2.0"]
    assert m20_errors == []
    assert m20_warnings == []

    gate_ok = evaluate_milestone_gate(m20, storage, own_checks_passed=True)
    assert gate_ok.passed is True
    assert gate_ok.included_total == len(included_targets)

    # Demoting one included element blocks the milestone gate
    one_id = RELEASE_2_0_SCOPE["full_test_suite"][0]
    one_el = storage.read_element(one_id)
    assert one_el is not None
    one_el.status = ElementStatus.REVIEWED
    storage.write_element(one_el, actor="human:owner")
    gate_blocked = evaluate_milestone_gate(m20, storage, own_checks_passed=True)
    assert gate_blocked.passed is False
    assert one_id in gate_blocked.unconfirmed_ids

    # When running against a project checkout that carries a live model on disk,
    # validate its M-2.0 milestone element as well if present.
    repo_root = Path(__file__).resolve().parent.parent
    live_m20_path = repo_root / "aspects" / "sources" / "M-2.0.md"
    if live_m20_path.is_file():
        live_storage = FilesystemStorage(repo_root)
        live_m20 = live_storage.read_element("M-2.0")
        assert live_m20 is not None
        assert live_m20.aspect == "sources"
        assert live_m20.element_type == "milestone"
        assert live_m20.attributes.get("kind") == "release"
        live_includes = {
            entry.target for entry in live_m20.relationships.get("includes", [])
        }
        for ids in RELEASE_2_0_SCOPE.values():
            assert set(ids).issubset(live_includes)


@verifies(
    "COM-3042",
    "COM-3042.merge_language_layer",
    note="merge_language_layer and load_methodology overlay path-keyed texts onto base structure with English fallback",
)
def test_merge_language_layer_and_english_fallback(tmp_path: Path):
    """Loading a path-keyed language layer merges texts onto base structure with English fallback."""
    import shutil

    import yaml

    from src.config.languages import methodology_filename
    from src.config.methodology import (
        MethodologyManager,
        get_aspect,
        get_element_type,
        get_relationship_type,
        load_methodology,
        merge_language_layer,
    )
    from src.config.methodology_catalog import describe_catalog

    repo_root = Path(__file__).resolve().parent.parent
    en_src = repo_root / "data" / "methodologies" / methodology_filename("en")
    en_dst = tmp_path / methodology_filename("en")
    shutil.copy2(en_src, en_dst)

    base_raw = yaml.safe_load(en_dst.read_text(encoding="utf-8"))
    base_snapshot = yaml.safe_load(en_dst.read_text(encoding="utf-8"))

    layer_data = {
        "base": methodology_filename("en"),
        "language": "de",
        "texts": {
            "description": "Deutsche Methodikbeschreibung",
            "common_attributes.operations.title": "Elementoperationen",
            "aspects.sources.title": "Quellanforderungen",
            "aspects.sources.description": "Beschreibung der Quellanforderungen",
            "aspects.sources.element_types.source.title": "Quellanforderung",
            "aspects.sources.element_types.source.attributes.source_file.title": "Name der Quelldatei",
            "aspects.sources.relationship_types.depends_on.title": "Haengt ab von",
        },
    }

    # 1. Direct merge_language_layer check (pure, non-mutating, rejects structural paths)
    merged_raw = merge_language_layer(base_raw, layer_data)
    assert base_raw == base_snapshot
    assert merged_raw["description"] == "Deutsche Methodikbeschreibung"
    assert "de" in merged_raw["tags"]

    with pytest.raises(ValueError, match="non-text field"):
        merge_language_layer(
            base_raw,
            {
                "texts": {
                    "aspects.sources.relationship_types.depends_on.cardinality": "1-to-1"
                }
            },
        )

    # 2. End-to-end load_methodology check with English fallback for omitted paths
    de_path = tmp_path / methodology_filename("de")
    de_path.write_text(
        yaml.safe_dump(layer_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    en_method = load_methodology(en_dst)
    de_method = load_methodology(de_path)

    # Translated texts were merged
    assert de_method.description == "Deutsche Methodikbeschreibung"
    assert "de" in de_method.tags
    de_ops = next(a for a in de_method.common_attributes if a.name == "operations")
    assert de_ops.title == "Elementoperationen"

    de_sources = get_aspect(de_method, "sources")
    assert de_sources is not None
    assert de_sources.title == "Quellanforderungen"
    assert de_sources.description == "Beschreibung der Quellanforderungen"

    de_source_et = get_element_type(de_method, "sources", "source")
    assert de_source_et is not None
    assert de_source_et.title == "Quellanforderung"
    de_sf_attr = next(a for a in de_source_et.attributes if a.name == "source_file")
    assert de_sf_attr.title == "Name der Quelldatei"

    de_consists = get_relationship_type(de_method, "depends_on")
    assert de_consists is not None
    assert de_consists.title == "Haengt ab von"

    # Omitted texts fall back to English from the single base structure file
    en_risk = next(a for a in en_method.common_attributes if a.name == "risk_level")
    de_risk = next(a for a in de_method.common_attributes if a.name == "risk_level")
    assert de_risk.title == en_risk.title

    en_modules = get_aspect(en_method, "modules")
    de_modules = get_aspect(de_method, "modules")
    assert en_modules is not None and de_modules is not None
    assert de_modules.title == en_modules.title
    assert de_modules.description == en_modules.description

    en_mod_et = get_element_type(en_method, "modules", "module")
    de_mod_et = get_element_type(de_method, "modules", "module")
    assert en_mod_et is not None and de_mod_et is not None
    assert de_mod_et.title == en_mod_et.title

    en_prio = next(
        a
        for a in get_element_type(en_method, "sources", "source").attributes
        if a.name == "priority"
    )
    de_prio = next(a for a in de_source_et.attributes if a.name == "priority")
    assert de_prio.title == en_prio.title

    en_dep = get_relationship_type(en_method, "depends_on")
    de_dep = get_relationship_type(de_method, "depends_on")
    assert en_dep is not None and de_dep is not None
    assert de_dep.title == "Haengt ab von"

    # Structure and kernel items match base
    assert [a.name for a in de_method.aspects] == [a.name for a in en_method.aspects]
    assert (
        de_consists.cardinality
        == get_relationship_type(en_method, "depends_on").cardinality
    )

    # MethodologyManager.load and describe_catalog both work seamlessly on the layer
    manager = MethodologyManager(tmp_path)
    loaded_via_mgr = manager.load("software-de")
    assert loaded_via_mgr.description == "Deutsche Methodikbeschreibung"

    entries = {e.name: e for e in describe_catalog(manager)}
    assert "software-de" in entries
    assert entries["software-de"].error is None
    assert entries["software-de"].language == "de"
    assert entries["software-de"].description == "Deutsche Methodikbeschreibung"


@verifies(
    "COM-3043",
    "COM-3043.migrate_methodology_translations",
    note="migrate_methodology_translations converts the nine bundled translations to text layers with identical merged output",
)
def test_migrate_nine_translations_merged_equals_current(tmp_path: Path):
    """Migrating full translations to path-keyed text layers preserves merged methodologies."""
    import shutil

    from src.config.languages import SUPPORTED_LANGUAGES, methodology_filename
    from src.config.methodology import (
        _HUMAN_TEXT_FIELDS,
        _is_language_layer,
        load_methodology,
        merge_language_layer,
        migrate_methodology_translations,
    )
    from src.config.translation_parity import methodology_differences

    repo_root = Path(__file__).resolve().parent.parent
    bundled_dir = repo_root / "data" / "methodologies"
    en_name = methodology_filename("en")
    en_path = bundled_dir / en_name
    en_raw = yaml.safe_load(en_path.read_text(encoding="utf-8"))
    non_en = [lang for lang in SUPPORTED_LANGUAGES if lang != "en"]
    assert len(non_en) == 9

    # 1. Verify the nine bundled translations are already migrated path-keyed text layers
    for lang in non_en:
        path = bundled_dir / methodology_filename(lang)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert _is_language_layer(raw), f"{path.name} must be a path-keyed text layer"
        assert "aspects" not in raw
        assert raw.get("base") == en_name
        assert raw.get("language") == lang
        texts = raw.get("texts")
        assert isinstance(texts, dict) and texts
        for key, val in texts.items():
            assert key.rsplit(".", 1)[-1] in _HUMAN_TEXT_FIELDS, (lang, key)
            assert isinstance(val, str), (lang, key)
        assert methodology_differences(en_path, path) == [], lang

    # 2. Construct full pre-migration copies in tmp_path and run migrate_methodology_translations
    shutil.copy2(en_path, tmp_path / en_name)
    before: dict[str, dict] = {}
    for lang in non_en:
        bundled_raw = yaml.safe_load(
            (bundled_dir / methodology_filename(lang)).read_text(encoding="utf-8")
        )
        full_copy = merge_language_layer(en_raw, bundled_raw)
        dst = tmp_path / methodology_filename(lang)
        dst.write_text(
            yaml.safe_dump(full_copy, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        assert not _is_language_layer(yaml.safe_load(dst.read_text(encoding="utf-8")))
        before[lang] = load_methodology(dst).model_dump()

    migrated = migrate_methodology_translations(tmp_path)
    assert [p.name for p in migrated] == [methodology_filename(lang) for lang in non_en]

    for lang in non_en:
        dst = tmp_path / methodology_filename(lang)
        migrated_raw = yaml.safe_load(dst.read_text(encoding="utf-8"))
        assert _is_language_layer(migrated_raw), lang
        assert "aspects" not in migrated_raw, lang
        after = load_methodology(dst).model_dump()
        assert after == before[lang], f"merged output changed for {lang}"
        assert methodology_differences(tmp_path / en_name, dst) == [], lang

    # 3. Migration is idempotent once files are text layers
    assert migrate_methodology_translations(tmp_path) == []


@verifies(
    "COM-3046",
    "COM-3046.declare_source_kind",
    "COM-3046.default_source_kind",
    note="kernel declares source kind enum and write_element_tool defaults kind at creation time",
)
def test_source_kind_kernel_and_filing_default(tmp_path: Path):
    import asyncio

    from src.agents.tools import (
        default_source_kind,
        set_tool_caller,
        system_caller,
        write_element_tool,
    )
    from src.config._data_path import data_path
    from src.config.methodology import (
        SOURCE_KINDS,
        AspectDef,
        AttributeDef,
        ElementTypeDef,
        check_kernel,
        declare_source_kind,
    )
    from src.journal.context import run_context
    from src.storage.filesystem import FilesystemStorage

    # 1. Kernel (and optional waterfall) declare kind on sources.source with allowed values.
    check_paths = [data_path("methodologies") / "_kernel.yaml"]
    wf = MethodologyManager().find("waterfall")
    if wf is not None:
        check_paths.append(wf)
    for m_path in check_paths:
        m = load_methodology(m_path)
        source_et = get_element_type(m, "sources", "source")
        assert source_et is not None
        kind_attr = next((a for a in source_et.attributes if a.name == "kind"), None)
        assert kind_attr is not None
        assert kind_attr.values == list(SOURCE_KINDS)
        assert list(SOURCE_KINDS) == ["feature", "bug", "technical", "check"]
        assert check_kernel(m) == []

    # 2. declare_source_kind repairs a minimal methodology missing kind or values, idempotently.
    minimal = Methodology(
        name="minimal-source-kind",
        version="1.0",
        description="Minimal methodology for source kind declaration test",
        aspects=[
            AspectDef(
                name="sources",
                title="Sources",
                element_types=[
                    ElementTypeDef(
                        name="source",
                        title="Source",
                        attributes=[
                            AttributeDef(
                                name="kind",
                                type="string",
                                values=["feature"],
                                title="Partial kind",
                            )
                        ],
                    )
                ],
            )
        ],
    )
    gaps = check_kernel(minimal)
    assert any("attribute 'kind' is missing values" in g for g in gaps)
    declare_source_kind(minimal)
    declare_source_kind(minimal)  # idempotent
    source_et = get_element_type(minimal, "sources", "source")
    assert source_et is not None
    kind_attr = next(a for a in source_et.attributes if a.name == "kind")
    assert kind_attr.values == ["feature", "bug", "technical", "check"]

    # 3. Filing defaults via write_element_tool + default_source_kind.
    waterfall = load_methodology(SAMPLE_METHODOLOGY_PATH)
    storage = FilesystemStorage(tmp_path)

    # Operator filing (via authenticated human:operator claim) -> technical
    set_tool_caller("operator-cli", str(tmp_path))
    try:
        res_op = asyncio.run(
            write_element_tool(
                storage,
                waterfall,
                aspect="sources",
                element_type="source",
                title="Operator maintenance task",
                intent="create",
                from_actor="human:operator",
            )
        )
    finally:
        set_tool_caller("", "")
    assert res_op["status"] == "ok", res_op
    assert storage.read_element(res_op["element_id"]).attributes["kind"] == "technical"

    # System / agent filing -> technical
    with system_caller(tmp_path), run_context(agent="system:duty"):
        res_sys = asyncio.run(
            write_element_tool(
                storage,
                waterfall,
                aspect="sources",
                element_type="source",
                title="System telemetry cleanup",
                intent="create",
            )
        )
    assert res_sys["status"] == "ok", res_sys
    assert storage.read_element(res_sys["element_id"]).attributes["kind"] == "technical"

    # Consistency / health check filing -> check
    with system_caller(tmp_path), run_context(agent="system:consistency"):
        res_chk = asyncio.run(
            write_element_tool(
                storage,
                waterfall,
                aspect="sources",
                element_type="source",
                title="Model consistency finding",
                intent="create",
                attributes={"detected_by": "health_check"},
            )
        )
    assert res_chk["status"] == "ok", res_chk
    assert storage.read_element(res_chk["element_id"]).attributes["kind"] == "check"

    # Bug filing -> bug
    with system_caller(tmp_path):
        res_bug = asyncio.run(
            write_element_tool(
                storage,
                waterfall,
                aspect="sources",
                element_type="source",
                id="SRC-BUG-9001",
                title="Crash on startup",
                intent="create",
            )
        )
    assert res_bug["status"] == "ok", res_bug
    assert storage.read_element("SRC-BUG-9001").attributes["kind"] == "bug"

    # Owner / explicit feature filing -> feature (and explicit kind wins over actor)
    with system_caller(tmp_path), run_context(agent="system:duty"):
        res_explicit = asyncio.run(
            write_element_tool(
                storage,
                waterfall,
                aspect="sources",
                element_type="source",
                title="Owner requested feature",
                intent="create",
                attributes={"kind": "feature"},
            )
        )
    assert res_explicit["status"] == "ok", res_explicit
    assert (
        storage.read_element(res_explicit["element_id"]).attributes["kind"] == "feature"
    )
    assert default_source_kind(actor="human:owner") == "feature"
    assert default_source_kind(tags=["bug"]) == "bug"
    assert default_source_kind(tags=["check"]) == "check"


@verifies("COM-3048")
def test_waterfall_required_cross_aspect_links():
    from src.config.methodology import (
        RelationshipTypeDef,
        get_required_cross_aspect_relationships,
    )

    default_rt = RelationshipTypeDef(
        name="rel",
        title="Rel",
        source_aspects=["a"],
        target_aspects=["b"],
    )
    assert default_rt.required is False
    assert default_rt.accepts_code_binding is False

    expected: dict[str, list[tuple[str, bool]]] = {
        "sources": [],
        "modules": [("implements", True)],
        "user_scenarios": [("interacts_with", True)],
        "user_interface": [("interacts_with", True)],
        "data_entities": [("implemented_by", True)],
        "non_functional": [("applies_to", False)],
        "implementation": [("implements", True)],
        "metrics": [("measures", False)],
    }

    for name in ("waterfall", "waterfall-ru"):
        wf_path = MethodologyManager().find(name)
        if wf_path is None:
            pytest.skip("waterfall methodology pack not installed")
        filename = wf_path.name
        m = load_methodology(wf_path)
        aspect_names = [a.name for a in m.aspects]
        assert set(aspect_names) == set(expected), filename
        for aspect_name, exp_rels in expected.items():
            reqs = get_required_cross_aspect_relationships(m, aspect_name)
            actual = [(rt.name, rt.accepts_code_binding) for rt in reqs]
            assert actual == exp_rels, (
                f"{filename} / {aspect_name}: {actual} != {exp_rels}"
            )
            for rt in reqs:
                assert rt.required is True
                assert any(t != aspect_name for t in rt.target_aspects)


@verifies("COM-3181")
def test_archimate_methodology_and_kernel(tmp_path):
    from src.config.methodology import check_kernel
    from src.config.methodology_catalog import describe_catalog
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage

    path = MethodologyManager().find("archimate")
    if path is None:
        pytest.skip("archimate methodology pack not installed")
    assert path.is_file()

    m = load_methodology(path)
    assert m.name == "archimate"
    assert m.version == "3.2"
    assert m.unknown_fields == ()
    assert check_kernel(m) == []

    # Discoverable in the methodology catalog with no load error.
    entries = describe_catalog(MethodologyManager())
    entry = next((e for e in entries if e.name == "archimate"), None)
    assert entry is not None
    assert entry.error is None
    assert entry.language == "en"
    assert entry.title == "archimate"

    aspect_names = {a.name for a in m.aspects}
    for expected in (
        "motivation",
        "strategy",
        "business",
        "application",
        "technology",
        "sources",
        "implementation",
        "metrics",
    ):
        assert expected in aspect_names

    # Recognisable ArchiMate 3.2 business types, BPMN 2.0 detail, and RACI.
    business = get_aspect(m, "business")
    assert business is not None
    biz_types = {et.name for et in business.element_types}
    for et_name in (
        "business_actor",
        "business_role",
        "business_process",
        "business_activity",
        "business_gateway",
        "business_event",
        "business_service",
        "business_object",
    ):
        assert et_name in biz_types

    biz_rels = {rt.name for rt in business.relationship_types}
    for rel_name in (
        "assignment",
        "realization",
        "serving",
        "triggering",
        "flow",
        "access",
    ):
        assert rel_name in biz_rels

    activity = get_element_type(m, "business", "business_activity")
    assert activity is not None
    activity_attrs = {a.name for a in activity.attributes}
    assert "bpmn_task_kind" in activity_attrs
    assert "raci" in activity_attrs

    assert len(m.roles) > 0
    assert len(m.kpi_templates) > 0
    assert m.requirement_form is not None
    assert len(m.requirement_form.allowed_parents) > 0

    # Clean validate on a fresh project using archimate.yaml.
    (tmp_path / "methodology.yaml").write_text(
        path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    report = validate(storage, m, fix=False)
    assert report.errors == []
    assert not any("kernel" in w.message.lower() for w in report.warnings)


@verifies("COM-3182")
def test_archimate_demo_project_valid():
    import re

    from src.config.methodology import check_kernel
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage

    demo_dir = data_path("examples") / "archimate_demo"
    assert demo_dir.is_dir()
    assert (data_path("examples") / "bookstore").is_dir()

    method_path = demo_dir / "methodology.yaml"
    assert method_path.is_file()
    m = load_methodology(method_path)
    assert m.name == "archimate"
    assert m.version == "3.2"
    assert m.unknown_fields == ()
    assert check_kernel(m) == []

    storage = FilesystemStorage(demo_dir)
    elements = [storage.read_element(s.id) for s in storage.list_all()]
    by_type: dict[tuple[str, str], list] = {}
    for el in elements:
        by_type.setdefault((el.aspect, el.element_type), []).append(el)

    goals = by_type.get(("motivation", "goal"), [])
    capabilities = by_type.get(("strategy", "capability"), [])
    processes = by_type.get(("business", "business_process"), [])
    activities = by_type.get(("business", "business_activity"), [])
    roles = by_type.get(("business", "business_role"), [])
    actors = by_type.get(("business", "business_actor"), [])
    apps = by_type.get(("application", "application_component"), [])

    assert len(goals) >= 2
    assert len(capabilities) >= 3
    assert 2 <= len(processes) <= 3
    assert len(activities) >= 6
    assert any("internal_role" in r.tags for r in roles)
    assert any("counterparty_role" in r.tags for r in roles)
    assert any("org_unit" in a.tags for a in actors)
    assert any("position" in a.tags for a in actors)
    assert len(apps) >= 3

    # No real personal data (emails, phone numbers, SSNs) in demo project files.
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\+?\d[\d\s\-()]{8,}\d")
    for md_file in sorted(demo_dir.rglob("*.md")):
        text = md_file.read_text(encoding="utf-8")
        assert not email_re.search(text), f"unexpected email in {md_file}"
        assert not phone_re.search(text), f"unexpected phone number in {md_file}"

    report = validate(storage, m, fix=False)
    assert report.errors == []
    assert not any("kernel" in w.message.lower() for w in report.warnings)
    assert not any("attribute_undeclared" in w.message for w in report.warnings)


@verifies("COM-3203")
def test_oss_methodology_manager_and_spec_packs(tmp_path: Path):
    import importlib.util

    from src.config.methodology import (
        COMMERCIAL_SPEC_PACK_METHODOLOGIES,
        OSS_DEFAULT_METHODOLOGY,
        resolve_oss_methodology_bundle,
    )

    core_dir = tmp_path / "methodologies"
    core_dir.mkdir()
    kernel_src = (
        Path(__file__).resolve().parents[1] / "data" / "methodologies" / "_kernel.yaml"
    )
    software_src = (
        Path(__file__).resolve().parents[1] / "data" / "methodologies" / "software.yaml"
    )
    (core_dir / "_kernel.yaml").write_text(
        kernel_src.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (core_dir / "software.yaml").write_text(
        software_src.read_text(encoding="utf-8"), encoding="utf-8"
    )

    packs_dir = tmp_path / "spec_packs"
    packs_dir.mkdir()
    for pack_name in COMMERCIAL_SPEC_PACK_METHODOLOGIES:
        pack_dir = packs_dir / pack_name
        pack_dir.mkdir()
        (pack_dir / "methodology.yaml").write_text(
            software_src.read_text(encoding="utf-8").replace(
                "name: software", f"name: {pack_name}", 1
            ),
            encoding="utf-8",
        )

    mgr = MethodologyManager(methodologies_dir=core_dir, modules_dirs=[packs_dir])
    assert mgr.get_default().name == OSS_DEFAULT_METHODOLOGY == "software"
    assert set(COMMERCIAL_SPEC_PACK_METHODOLOGIES) == {
        "waterfall",
        "archimate",
        "1c",
        "trlc",
    }

    bundle = resolve_oss_methodology_bundle(
        methodologies_dir=core_dir,
        modules_dirs=[packs_dir],
    )
    assert bundle["kernel"] == core_dir / "_kernel.yaml"
    assert bundle["default_methodology"] == "software"
    assert bundle["default_path"] == core_dir / "software.yaml"
    assert set(bundle["spec_packs"].keys()) == set(COMMERCIAL_SPEC_PACK_METHODOLOGIES)
    for pack_name, pack_path in bundle["spec_packs"].items():
        assert mgr.is_module_path(pack_path)
        assert mgr.load(pack_name).name == pack_name

    # Without modules_dirs, heavyweight Spec-Packs are not discovered in the OSS core dir;
    # "waterfall" resolves as a backwards-compatible alias to software.yaml.
    oss_only = resolve_oss_methodology_bundle(methodologies_dir=core_dir)
    assert oss_only["spec_packs"] == {}
    oss_mgr = MethodologyManager(methodologies_dir=core_dir)
    assert oss_mgr.get_default().name == "software"
    assert oss_mgr.list_available() == ["software"]
    assert oss_mgr.find("waterfall") == core_dir / "software.yaml"

    # Wheel data checks require _kernel.yaml and the software default (not waterfall.yaml).
    check_path = (
        Path(__file__).resolve().parents[1] / "scripts" / "check_wheel_frontend.py"
    )
    spec = importlib.util.spec_from_file_location("check_wheel_frontend", check_path)
    check_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_mod)
    assert "data/methodologies/_kernel.yaml" in check_mod.REQUIRED_DATA_FILES
    assert "data/methodologies/software.yaml" in check_mod.REQUIRED_DATA_FILES
    assert "data/methodologies/lean.yaml" in check_mod.REQUIRED_DATA_FILES
    assert "data/methodologies/waterfall.yaml" not in check_mod.REQUIRED_DATA_FILES


@verifies("COM-3202", "COM-3202.ship_oss_lean_methodology")
def test_oss_lean_default_methodology(tmp_path: Path):
    """OSS ships _kernel.yaml and software.yaml (8 aspects) as DEFAULT_METHODOLOGY with a complete kernel."""
    from src.agents.constants import DEFAULT_METHODOLOGY
    from src.config.methodology import (
        MethodologyManager,
        check_kernel,
        load_methodology,
    )

    methodologies_dir = Path(__file__).resolve().parents[1] / "data" / "methodologies"
    kernel_path = methodologies_dir / "_kernel.yaml"
    software_path = methodologies_dir / "software.yaml"

    assert DEFAULT_METHODOLOGY == "software"
    assert kernel_path.is_file()
    assert software_path.is_file()

    software_methodology = load_methodology(software_path)
    assert software_methodology.name == DEFAULT_METHODOLOGY
    assert len(software_methodology.aspects) == 8
    assert check_kernel(software_methodology) == []

    oss_dir = tmp_path / "methodologies"
    oss_dir.mkdir()
    (oss_dir / "_kernel.yaml").write_text(
        kernel_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (oss_dir / "software.yaml").write_text(
        software_path.read_text(encoding="utf-8"), encoding="utf-8"
    )

    oss_mgr = MethodologyManager(methodologies_dir=oss_dir)
    assert oss_mgr.list_available() == [DEFAULT_METHODOLOGY]
    assert oss_mgr.get_default().name == DEFAULT_METHODOLOGY
    assert oss_mgr.find("waterfall") == oss_dir / "software.yaml"
