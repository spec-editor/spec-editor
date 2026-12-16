"""Tests for MethodologyEngine (CA-005 / MOD-005)."""

from pathlib import Path

import pytest
import yaml

from src.config.engine import MethodologyEngine
from src.config.methodology import Methodology, load_methodology
from src.storage.models import Element, ElementStatus
from src.tracing import verifies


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
            "relationship_types": [
                {
                    "name": "depends_on",
                    "title": "Depends on",
                    "source_aspects": ["features"],
                    "target_aspects": ["features"],
                    "cardinality": "many-to-many",
                }
            ],
        }
    ],
    "skills": ["analyst"],
}

WATERFALL_SNIPPET = {
    "name": "waterfall",
    "version": "1.0",
    "description": "Waterfall methodology",
    "aspects": [
        {
            "name": "modules",
            "title": "Modules",
            "description": "Modules",
            "element_types": [
                {"name": "module", "title": "Module", "attributes": []},
                {"name": "component", "title": "Component", "attributes": []},
            ],
            "relationship_types": [
                {
                    "name": "consists_of",
                    "title": "Consists of",
                    "source_aspects": ["modules"],
                    "target_aspects": ["modules"],
                    "cardinality": "1-to-many",
                }
            ],
        },
        {
            "name": "data_entities",
            "title": "Data Entities",
            "description": "Data model",
            "element_types": [
                {"name": "entity", "title": "Entity", "attributes": []},
                {"name": "field", "title": "Field", "attributes": []},
            ],
            "relationship_types": [
                {
                    "name": "consists_of",
                    "title": "Consists of",
                    "source_aspects": ["data_entities"],
                    "target_aspects": ["data_entities"],
                    "cardinality": "1-to-many",
                },
                {
                    "name": "references",
                    "title": "References",
                    "source_aspects": ["data_entities"],
                    "target_aspects": ["data_entities"],
                    "cardinality": "many-to-many",
                },
            ],
        },
    ],
    "skills": ["system_analyst"],
}


# ======================================================================
# Test fixtures
# ======================================================================


@pytest.fixture
def minimal_yaml(tmp_path: Path) -> Path:
    path = tmp_path / "minimal.yaml"
    _write_yaml(path, MINIMAL_METHODOLOGY)
    return path


@pytest.fixture
def waterfall_yaml(tmp_path: Path) -> Path:
    path = tmp_path / "waterfall.yaml"
    _write_yaml(path, WATERFALL_SNIPPET)
    return path


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """Create a fake project directory with methodology.yaml."""
    _write_yaml(tmp_path / "methodology.yaml", MINIMAL_METHODOLOGY)
    return tmp_path


# ======================================================================
# Construction
# ======================================================================


class TestMethodologyEngineConstruction:
    def test_from_path(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert engine.name == "minimal"
        assert engine.version == "1.0"

    def test_from_project(self, project_dir: Path):
        engine = MethodologyEngine.from_project(project_dir)
        assert engine.name == "minimal"
        assert engine.version == "1.0"

    def test_from_path_missing_raises(self):
        with pytest.raises(FileNotFoundError):
            MethodologyEngine.from_path(Path("/nonexistent/methodology.yaml"))

    def test_direct_construction(self, minimal_yaml: Path):
        methodology = load_methodology(minimal_yaml)
        engine = MethodologyEngine(methodology)
        assert engine.name == "minimal"

    def test_from_project_no_methodology_yaml(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError):
            MethodologyEngine.from_project(tmp_path / "empty_dir")


# ======================================================================
# Introspection properties
# ======================================================================


class TestMethodologyEngineIntrospection:
    def test_name(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert engine.name == "minimal"

    def test_version(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert engine.version == "1.0"

    def test_description(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert engine.description == "Minimal methodology for testing"

    @verifies(
        "REQ-376", note="only aspects declared by the current kernel join features."
    )
    def test_aspects(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        aspects = engine.aspects

        assert {a.name for a in aspects} == {
            "features",
            "sources",
            "implementation",
            "metrics",
        }
        assert aspects[0].name == "features"

    def test_skills(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert engine.skills == ["analyst"]

    def test_methodology_property(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        assert isinstance(engine.methodology, Methodology)
        assert engine.methodology.name == "minimal"


# ======================================================================
# Aspect / element type / relationship queries
# ======================================================================


class TestMethodologyEngineQueries:
    def test_get_aspect_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        aspect = engine.get_aspect("modules")
        assert aspect is not None
        assert aspect.title == "Modules"

    def test_get_aspect_not_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        assert engine.get_aspect("nonexistent") is None

    def test_list_aspect_names(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        names = engine.list_aspect_names()
        assert "modules" in names
        assert "data_entities" in names

    def test_get_element_type_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        et = engine.get_element_type("modules", "module")
        assert et is not None
        assert et.title == "Module"

    def test_get_element_type_not_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        assert engine.get_element_type("modules", "nonexistent") is None

    def test_get_element_type_wrong_aspect(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        assert engine.get_element_type("nonexistent", "module") is None

    def test_get_relationship_type_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        rt = engine.get_relationship_type("references")
        assert rt is not None
        assert rt.title == "References"

    def test_get_relationship_type_not_found(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        assert engine.get_relationship_type("nonexistent") is None

    def test_get_hierarchy(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        hierarchy = engine.get_hierarchy("modules")
        assert hierarchy["module"] is None
        assert hierarchy["component"] == "module"

    def test_get_hierarchy_unknown_aspect(self, waterfall_yaml: Path):
        engine = MethodologyEngine.from_path(waterfall_yaml)
        assert engine.get_hierarchy("unknown") == {}


# ======================================================================
# Format
# ======================================================================


class TestMethodologyEngineFormat:
    def test_format_contains_name(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        text = engine.format()
        assert "minimal" in text

    def test_format_contains_aspects(self, minimal_yaml: Path):
        engine = MethodologyEngine.from_path(minimal_yaml)
        text = engine.format()
        assert "features" in text
        assert "Feature" in text


# ======================================================================
# Validation
# ======================================================================


class TestMethodologyEngineValidation:
    def test_validate_with_empty_storage(self, waterfall_yaml: Path, tmp_path: Path):
        """Validation on an empty storage should pass (no elements to check)."""
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        engine = MethodologyEngine.from_path(waterfall_yaml)
        report = engine.validate(storage, fix=False)
        assert report.passed is True

    def test_validate_with_valid_element(self, waterfall_yaml: Path, tmp_path: Path):
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Test Module",
                status=ElementStatus.DRAFT,
            )
        )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        report = engine.validate(storage, fix=False)
        assert report.passed is True

    def test_validate_with_broken_reference(self, waterfall_yaml: Path, tmp_path: Path):
        """Element references a nonexistent parent."""
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module A",
                status=ElementStatus.DRAFT,
                parent="NONEXISTENT",
            )
        )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        report = engine.validate(storage, fix=True)
        assert report.fixed > 0

    def test_validate_detects_unknown_aspect(
        self, waterfall_yaml: Path, tmp_path: Path
    ):
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="unknown_aspect",
                element_type="module",
                title="Bad Element",
                status=ElementStatus.DRAFT,
            )
        )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        report = engine.validate(storage, fix=False)
        assert report.passed is False

    def test_validate_detects_unknown_element_type(
        self, waterfall_yaml: Path, tmp_path: Path
    ):
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="nonexistent_type",
                title="Bad Element",
                status=ElementStatus.DRAFT,
            )
        )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        report = engine.validate(storage, fix=False)
        assert report.passed is False
        assert any("nonexistent_type" in e.message for e in report.errors)


# ======================================================================
# Metrics
# ======================================================================


class TestMethodologyEngineMetrics:
    def test_metrics_empty_storage(self, waterfall_yaml: Path, tmp_path: Path):
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        engine = MethodologyEngine.from_path(waterfall_yaml)
        metrics = engine.compute_metrics(storage)
        assert metrics.total_elements == 0
        assert metrics.connectivity_index == 0.0

    def test_metrics_with_elements(self, waterfall_yaml: Path, tmp_path: Path):
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Module A",
                status=ElementStatus.DRAFT,
            )
        )
        storage.write_element(
            Element(
                id="MOD-002",
                aspect="modules",
                element_type="component",
                title="Component B",
                status=ElementStatus.REVIEWED,
                parent="MOD-001",
            )
        )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        metrics = engine.compute_metrics(storage)
        assert metrics.total_elements == 2
        assert metrics.total_relationships >= 1
        assert metrics.aspects.get("modules", 0) == 2

    @verifies("MOD-005", note="unlinked deprecated is no orphan, confirmed is.")
    def test_methodology_engine_metrics_orphan_excludes_deprecated(
        self, waterfall_yaml: Path, tmp_path: Path
    ):
        """"""
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        for eid, status in (
            ("MOD-001", ElementStatus.DEPRECATED),
            ("MOD-002", ElementStatus.CONFIRMED),
        ):
            storage.write_element(
                Element(
                    id=eid,
                    aspect="modules",
                    element_type="module",
                    title=eid,
                    status=status,
                )
            )
        engine = MethodologyEngine.from_path(waterfall_yaml)
        metrics = engine.compute_metrics(storage)
        assert metrics.orphan_element_ids == ["MOD-002"]
        assert metrics.orphan_elements == 1

    def test_metrics_valid_types(self, waterfall_yaml: Path, tmp_path: Path):
        """Ensure metrics returns correct types for all fields."""
        from src.storage.filesystem import FilesystemStorage

        storage = FilesystemStorage(tmp_path)
        engine = MethodologyEngine.from_path(waterfall_yaml)
        metrics = engine.compute_metrics(storage)
        assert isinstance(metrics.total_elements, int)
        assert isinstance(metrics.connectivity_index, float)
        assert isinstance(metrics.orphan_elements, int)
        assert isinstance(metrics.coverage_ratio, float)
        assert isinstance(metrics.aspects, dict)
        assert isinstance(metrics.by_status, dict)


@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
@pytest.mark.parametrize(
    "target_status", [None, ElementStatus.DEPRECATED], ids=["missing", "deprecated"]
)
@verifies(
    "COM-2143.report_traceability_findings",
    note="name each inactive link and its severity.",
)
def test_traceability_dangling_target(tmp_path, required, target_status):
    """"""
    from src.config.methodology import RelationshipTypeDef
    from src.storage.filesystem import FilesystemStorage

    methodology = load_methodology(
        Path(__file__).resolve().parent.parent
        / "data"
        / "methodologies"
        / "waterfall.yaml"
    )
    methodology = methodology.model_copy(deep=True)
    methodology.aspects[-1].relationship_types.append(
        RelationshipTypeDef(
            name="depends_on",
            title="Dependency",
            source_aspects=["modules"],
            target_aspects=["modules"],
            required=required,
        )
    )
    source = Element(
        id="MOD-1",
        aspect="modules",
        element_type="module",
        title="T",
        status=ElementStatus.REVIEWED,
        derived_from=["SRC-1"],
        relationships={"depends_on": [{"role": "dep", "target": "MOD-404"}]},
    )
    storage = FilesystemStorage(tmp_path)
    storage.write_element(source)
    if target_status is not None:
        storage.write_element(
            Element(
                id="MOD-404",
                aspect="modules",
                element_type="module",
                title="Retired target",
                status=target_status,
            )
        )
    report = MethodologyEngine(methodology).validate(storage, fix=False)
    hits = [
        e
        for e in report.errors + report.warnings
        if e.message.startswith("traceability_inactive_target")
    ]
    assert [h.element_id for h in hits] == ["MOD-1"]
    assert hits[0].field == "relationships.depends_on" and "MOD-404" in hits[0].message
    assert "MOD-1" in hits[0].message and "depends_on" in hits[0].message
    assert hits[0].severity == ("error" if required else "warning")


@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
@pytest.mark.parametrize(
    "fields, kind, link",
    [
        pytest.param(
            {
                "id": "STP-1",
                "aspect": "user_scenarios",
                "element_type": "step",
                "parent": "DSC-1",
                "relationships": {"next_step": [{"role": "next", "target": "STP-2"}]},
            },
            "traceability_cross_process_next_step",
            "next_step",
            id="traceability_cross_process_next_step",
        ),
        pytest.param(
            {"derived_from": []},
            "traceability_no_relationship",
            "relationships",
            id="traceability_isolated_element",
        ),
        pytest.param(
            {
                "derived_from": [],
                "relationships": {"depends_on": [{"role": "dep", "target": "MOD-2"}]},
            },
            "traceability_no_derived_from",
            "derived_from",
            id="traceability_missing_derived_from",
        ),
        pytest.param(
            {
                "id": "SCN-1",
                "aspect": "user_scenarios",
                "element_type": "high_level_scenario",
            },
            "traceability_scenario_no_interacts_with",
            "interacts_with",
            id="traceability_scenario_interacts_with",
        ),
        pytest.param(
            {"id": "NFR-1", "aspect": "non_functional", "element_type": "requirement"},
            "traceability_nfr_no_applies_to",
            "applies_to",
            id="traceability_nfr_applies_to_severity",
        ),
    ],
)
@verifies("COM-2143", "COM-2143.report_traceability_findings")
def test_traceability_findings(tmp_path, fields, kind, link, required):
    """Each COM-2143 acceptance selection checks its finding, element, link and severity."""
    from src.config.methodology import RelationshipTypeDef
    from src.storage.filesystem import FilesystemStorage

    methodology = load_methodology(
        Path(__file__).resolve().parent.parent
        / "data"
        / "methodologies"
        / "waterfall.yaml"
    ).model_copy(deep=True)
    values = {
        "id": "MOD-1",
        "aspect": "modules",
        "element_type": "module",
        "title": "Traceability subject",
        "status": ElementStatus.REVIEWED,
        "derived_from": ["SRC-1"],
    }
    values.update(fields)
    source = Element(**values)
    for aspect in methodology.aspects:
        for rt in aspect.relationship_types:
            rt.required = False
    methodology.aspects[-1].relationship_types.append(
        RelationshipTypeDef(
            name="depends_on" if link == "relationships" else link,
            title="Traceability link",
            source_aspects=[source.aspect],
            target_aspects=[source.aspect],
            required=required,
        )
    )
    targets = [
        Element(
            id="STP-2",
            aspect="user_scenarios",
            element_type="step",
            title="Other process step",
            parent="DSC-2",
            derived_from=["SRC-1"],
        ),
        Element(
            id="MOD-2",
            aspect="modules",
            element_type="module",
            title="Dependency",
            derived_from=["SRC-1"],
        ),
    ]
    storage = FilesystemStorage(tmp_path)
    for element in [source, *targets]:
        storage.write_element(element)
    report = MethodologyEngine(methodology).validate(storage, fix=False)
    hits = [
        entry
        for entry in report.errors + report.warnings
        if entry.element_id == source.id and entry.message.startswith(f"{kind}:")
    ]
    assert len(hits) == 1
    assert source.id in hits[0].message
    assert hits[0].field == (
        link if link in {"relationships", "derived_from"} else f"relationships.{link}"
    )
    assert hits[0].severity == ("error" if required else "warning")
    assert ("relationship" if link == "relationships" else link) in hits[0].message
    if link == "next_step":
        assert "STP-2" in hits[0].message
        assert "DSC-1" in hits[0].message and "DSC-2" in hits[0].message


@pytest.mark.parametrize(
    "fields, kinds",
    [
        pytest.param(
            {"status": ElementStatus.DEPRECATED},
            ("traceability_",),
            id="deprecated",
        ),
        pytest.param(
            {
                "status": ElementStatus.DEPRECATED,
                "aspect": "non_functional",
                "element_type": "requirement",
                "relationships": {
                    "applies_to": [{"role": "scope", "target": "MOD-404"}]
                },
            },
            ("traceability_",),
            id="deprecated_dangling",
        ),
        pytest.param(
            {"id": "SRC-9", "aspect": "sources", "element_type": "source"},
            ("traceability_no_derived_from",),
            id="source",
        ),
    ],
)
@verifies("COM-2143.report_traceability_findings")
def test_traceability_isolated_element_skips_deprecated_and_sources(
    tmp_path, fields, kinds
):
    """Deprecated elements get no finding; sources need no derived_from."""
    from src.storage.filesystem import FilesystemStorage

    methodology = load_methodology(
        Path(__file__).resolve().parent.parent
        / "data"
        / "methodologies"
        / "waterfall.yaml"
    )
    values = {
        "id": "MOD-1",
        "aspect": "modules",
        "element_type": "module",
        "title": "Quiet",
        "status": ElementStatus.REVIEWED,
        "derived_from": [],
    }
    values.update(fields)
    storage = FilesystemStorage(tmp_path)
    storage.write_element(Element(**values))
    report = MethodologyEngine(methodology).validate(storage, fix=False)
    assert not [
        e for e in report.errors + report.warnings if e.message.startswith(kinds)
    ]


@verifies("COM-2237", "MOD-005.update_metrics_incrementally")
def test_incremental_metrics_update():
    """After one element changes, only it is re-read and the report equals a full recompute.

    A call with no change answers from the held report; with nothing held the
    whole model is read.



    """
    import src.agents.tools as agent_tools
    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage

    def _el(eid: str, **fields) -> Element:
        return Element(
            id=eid,
            aspect="modules",
            element_type="module",
            title=eid,
            status=ElementStatus.REVIEWED,
            **fields,
        )

    def _reads(storage, monkeypatch) -> list[str]:
        seen: list[str] = []
        original = storage.read_element

        def counting(eid):
            seen.append(eid)
            return original(eid)

        monkeypatch.setattr(storage, "read_element", counting)
        return seen

    # tmp_path is unique, so the module-level held state starts empty for it.
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))
        for n in range(1, 5):
            storage.write_element(_el(f"MOD-{n}"))

        mp = pytest.MonkeyPatch()
        try:
            # Nothing held: a full recompute reads every element.
            seen = _reads(storage, mp)
            metrics.compute_metrics(storage)
            assert sorted(seen) == ["MOD-1", "MOD-2", "MOD-3", "MOD-4"]

            # No change: nothing is re-read.
            seen.clear()
            metrics.compute_metrics(storage)
            assert seen == []

            # One element changes: only it is re-read, and the report equals
            # a full recompute of the same model.
            storage.write_element(_el("MOD-2", attributes={"note": "changed"}))
            seen.clear()
            incremental = metrics.compute_metrics(storage).model_dump()
            assert seen == ["MOD-2"]
            metrics._HELD_ELEMENTS.clear()
            assert incremental == metrics.compute_metrics(storage).model_dump()

            # run_metrics: a call with no change answers from the held report.
            agent_tools._METRICS_MEMO.clear()
            calls: list[int] = []
            real = agent_tools.compute_metrics

            def counting_compute(*args, **kwargs):
                calls.append(1)
                return real(*args, **kwargs)

            mp.setattr(agent_tools, "compute_metrics", counting_compute)
            first = agent_tools._memoized_metrics(storage, None)
            second = agent_tools._memoized_metrics(storage, None)
            assert second is first
            assert len(calls) == 1  # nothing held -> one full compute
        finally:
            mp.undo()


@verifies("COM-2237", "MOD-005.update_metrics_incrementally")
def test_metrics_unchanged_answers_from_held():
    """A call with no change since the held report parses no element."""
    import tempfile

    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))
        for n in range(1, 4):
            storage.write_element(
                Element(
                    id=f"MOD-{n}",
                    aspect="modules",
                    element_type="module",
                    title=f"MOD-{n}",
                    status=ElementStatus.REVIEWED,
                )
            )
        first = metrics.compute_metrics(storage).model_dump()

        seen: list[str] = []
        original = storage.read_element

        def counting(eid):
            seen.append(eid)
            return original(eid)

        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(storage, "read_element", counting)
            second = metrics.compute_metrics(storage).model_dump()
        finally:
            mp.undo()
        assert seen == []
        assert second == first


@verifies("COM-2237", "REQ-099", "MOD-005.update_metrics_incrementally")
def test_metrics_after_change_answers_within_wait():
    """A call after a change never waits for a whole slow recompute.

    It waits at most ``_METRICS_WAIT_S``, answers from the held report, and the
    refresh then replaces the held report for the next call.




    """
    import tempfile
    import time

    import src.agents.tools as agent_tools
    from src.storage.filesystem import FilesystemStorage

    def _el(n: int) -> Element:
        return Element(
            id=f"MOD-{n}",
            aspect="modules",
            element_type="module",
            title=f"MOD-{n}",
            status=ElementStatus.REVIEWED,
        )

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))
        for n in range(1, 4):
            storage.write_element(_el(n))
        held = agent_tools._memoized_metrics(storage, None)  # nothing held: computed

        real = agent_tools.compute_metrics

        def slow(*args, **kwargs):
            time.sleep(0.6)
            return real(*args, **kwargs)

        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(agent_tools, "compute_metrics", slow)
            mp.setattr(agent_tools, "_METRICS_WAIT_S", 0.1)
            storage.write_element(_el(4))
            started = time.monotonic()
            answer = agent_tools._memoized_metrics(storage, None)
            assert time.monotonic() - started < 0.5
            assert answer is held

            key = (str(Path(tmp).resolve()), "")
            agent_tools._METRICS_REFRESH[key].result(timeout=10)
            assert agent_tools._memoized_metrics(storage, None).total_elements == 4
        finally:
            mp.undo()


@verifies("COM-2237", "REQ-099", "MOD-005.update_metrics_incrementally")
def test_metrics_after_change_budget():
    """On 1964 elements, metrics right after one change answer within 2 s (REQ-099 AC-5).

    The held per-element contributions are not dropped by the change.




    """
    import tempfile
    import time

    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage

    def _el(n: int, **fields) -> Element:
        return Element(
            id=f"MOD-{n}",
            aspect="modules",
            element_type="module",
            title=f"MOD-{n}",
            status=ElementStatus.REVIEWED,
            **fields,
        )

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))
        for n in range(1, 1965):
            storage.write_element(_el(n))
        metrics.compute_metrics(storage)  # nothing held -> full compute
        key = str(Path(tmp).resolve())
        assert len(metrics._HELD_ELEMENTS[key]) == 1964

        storage.write_element(_el(7, attributes={"note": "changed"}))
        started = time.monotonic()
        report = metrics.compute_metrics(storage)
        elapsed = time.monotonic() - started

        assert elapsed < 2.0, f"metrics after one change took {elapsed:.2f} s"
        assert report.total_elements == 1964
        # The change did not drop the held report: every element is still held.
        assert len(metrics._HELD_ELEMENTS[key]) == 1964


@verifies("COM-2237", "MOD-005.update_metrics_incrementally")
def test_run_metrics_live_p95(tmp_path, loopback_listener):
    """p95 of run_metrics over 10 calls to a running server is at most 2 s.

    The test starts the server on its own isolated project, so a clean install
    measures it without any server already running.
    """
    import json
    import math
    import time
    import urllib.error
    import urllib.request

    from src.storage.filesystem import FilesystemStorage
    from tests.installation_isolation import allocate_worker_port, start_mcp_http

    (tmp_path / "project.yaml").write_text(
        "key: metrics-p95\nid: metrics-p95\nname: Metrics p95\n"
    )
    methodology = Path(__file__).resolve().parents[1] / "data" / "methodology.yaml"
    (tmp_path / "methodology.yaml").write_text(methodology.read_text())
    storage = FilesystemStorage(tmp_path)
    for n in range(1, 201):
        storage.write_element(
            Element(
                id=f"MOD-{n}", aspect="modules", element_type="module", title=f"M{n}"
            )
        )
    port = allocate_worker_port()
    base = f"http://127.0.0.1:{port}"

    def call(req_id: int) -> float:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": "run_metrics", "arguments": {}},
            }
        ).encode()
        request = urllib.request.Request(
            f"{base}/mcp",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Project-Key": "metrics-p95",
            },
        )
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=60) as resp:
            payload = json.loads(resp.read())
        elapsed = time.monotonic() - started
        assert "error" not in payload, payload["error"]
        text = payload["result"]["content"][0]["text"]
        assert json.loads(text)["total_elements"] == 200, text[:300]
        return elapsed

    server = start_mcp_http(tmp_path, port)
    try:
        deadline = time.monotonic() + 60
        while True:
            assert server.poll() is None, "the MCP server exited during start-up"
            try:
                with urllib.request.urlopen(f"{base}/capabilities", timeout=2):
                    break
            except (urllib.error.URLError, OSError):
                assert time.monotonic() < deadline, "the MCP server did not answer"
                time.sleep(0.2)
        durations = sorted(call(n) for n in range(1, 11))
    finally:
        server.kill()
        server.wait(timeout=30)

    p95 = durations[math.ceil(0.95 * len(durations)) - 1]
    assert p95 <= 2.0, f"run_metrics p95 {p95:.2f} s over 10 calls: {durations}"


@pytest.mark.parametrize(
    "unproven",
    [
        {"level": "stand"},
        {"code_fingerprint": "old"},
        {"element_id": "COM-9981"},
        {"outcome": "empty"},
    ],
)
@verifies(
    "COM-2398",
    "COM-2553.derive_live_evidence",
    note="passing criteria never confirms a live claim.",
)
def test_tested_before_confirmed(minimal_yaml, tmp_path, monkeypatch, unproven):
    """Passing criteria is tested; only a live ok mark after the promotion confirms."""
    from src import tracing
    from src.journal.models import JournalEvent
    from src.services import observation_marks

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "live.py").write_text(
        "from src.tracing import implements\n\n\n"
        '@implements("COM-9980.deliver")\ndef deliver():\n    pass\n'
    )
    marks: list[dict] = []
    monkeypatch.setattr(
        observation_marks, "read_observation_marks", lambda *a, **k: marks
    )
    monkeypatch.setattr(tracing, "current_code_fingerprint", lambda address: "fp")
    engine = MethodologyEngine.from_path(minimal_yaml)
    element = Element(
        id="COM-9980",
        aspect="modules",
        element_type="component",
        title="Live operation",
        status=ElementStatus.REVIEWED,
    )

    def settle(criteria_passed=True, **evidence):
        return engine.settle_element_status(
            element,
            criteria_passed=criteria_passed,
            project_path=tmp_path,
            **evidence,
        )

    assert settle(criteria_passed=False) == ElementStatus.REVIEWED
    assert settle() == ElementStatus.TESTED
    element.attributes["tested_at"] = "2026-01-01T00:00:00+00:00"
    promotion = JournalEvent(
        seq=10,
        ts="2026-01-01T00:01:00+00:00",
        kind="delivery/blue-promoted",
        payload={"revision": "shipped", "element_ids": [element.id]},
    )
    live = {
        "element_id": element.id,
        "operation": "deliver",
        "outcome": "ok",
        "code_fingerprint": "fp",
        "level": "live",
    }
    assert settle(promotion=promotion) == ElementStatus.TESTED
    marks[:] = [{**live, **unproven}]
    assert settle(promotion=promotion) == ElementStatus.TESTED
    marks[:] = [live]
    assert settle() == ElementStatus.TESTED  # no shipping promotion yet
    assert settle(promotion=promotion) == ElementStatus.CONFIRMED


@verifies(
    "COM-2398", note='"seen working" consumers count only confirmed, never tested.'
)
def test_tested_confirmed_consumers():
    """"""
    from src.services.source_cleanup import is_fixed_defect

    def bug(status):
        return Element(
            id="SRC-BUG-1",
            aspect="sources",
            element_type="bug",
            title="b",
            status=status,
            attributes={"phase": "released"},
        )

    assert is_fixed_defect(bug(ElementStatus.CONFIRMED))
    assert not is_fixed_defect(bug(ElementStatus.TESTED))


@verifies("COM-2237", "MOD-005.update_metrics_incrementally")
def test_coverage_ratio_counts_tested():
    """coverage_ratio counts reviewed, tested and confirmed elements, not drafts."""
    import tempfile

    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))
        for n, status in enumerate(
            (
                ElementStatus.REVIEWED,
                ElementStatus.TESTED,
                ElementStatus.CONFIRMED,
                ElementStatus.DRAFT,
            ),
            start=1,
        ):
            storage.write_element(
                Element(
                    id=f"MOD-{n}",
                    aspect="modules",
                    element_type="module",
                    title=f"m{n}",
                    status=status,
                )
            )
        report = metrics.compute_metrics(storage)
    assert report.by_status.get("tested") == 1
    assert report.coverage_ratio == 0.75


@verifies("COM-2237", "MOD-005.compute_metrics")
def test_coverage_ratio_counts_tested_delta_and_trend():
    """One reviewed, one tested and one confirmed of three: coverage_ratio 1.0.

    The delta and the trend (coverage_ratio of successive reports) count the
    tested element too.
    """
    import tempfile

    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage

    with tempfile.TemporaryDirectory() as tmp:
        storage = FilesystemStorage(Path(tmp))

        def put(n, status):
            storage.write_element(
                Element(
                    id=f"MOD-{n}",
                    aspect="modules",
                    element_type="module",
                    title=f"m{n}",
                    status=status,
                ),
                actor="tester",
                run_id="run-coverage-trend",
            )

        put(1, ElementStatus.REVIEWED)
        put(2, ElementStatus.DRAFT)
        put(3, ElementStatus.DRAFT)
        start = metrics.compute_metrics(storage)
        put(2, ElementStatus.TESTED)
        with_tested = metrics.compute_metrics(storage)
        put(3, ElementStatus.CONFIRMED)
        final = metrics.compute_metrics(storage)

    assert final.total_elements == 3
    assert final.by_status == {"reviewed": 1, "tested": 1, "confirmed": 1}
    assert final.coverage_ratio == 1.0
    # Delta: the tested element alone moves the figure by one third.
    third = pytest.approx(1 / 3, abs=1e-3)
    assert metrics.compute_delta(start, with_tested)["coverage_ratio"] == third
    assert metrics.compute_delta(with_tested, final)["coverage_ratio"] == third
    assert metrics.compute_delta(start, final)["coverage_ratio"] == 0.6667
    # Trend: the figure rises at each step, the tested step included.
    trend = [r.coverage_ratio for r in (start, with_tested, final)]
    assert trend == [0.3333, 0.6667, 1.0]


@verifies("COM-2237", note="update only changed elements and their link sources.")
def test_incremental_metrics_contributions(tmp_path, monkeypatch):
    """"""
    from src.mcp import metrics
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import RelationshipEntry, content_fingerprint

    storage = FilesystemStorage(tmp_path / "model")
    source = Element(
        id="MOD-1",
        aspect="modules",
        element_type="module",
        title="source",
        status=ElementStatus.REVIEWED,
    )
    target = Element(
        id="REQ-1",
        aspect="requirements",
        element_type="requirement",
        title="target",
        status=ElementStatus.REVIEWED,
    )
    unrelated = source.model_copy(update={"id": "MOD-2", "title": "unrelated"})
    source.relationships = {
        "depends_on": [
            RelationshipEntry(
                role="depends_on",
                target=target.id,
                linked_at="2026-01-01T00:00:00Z",
                source_version=content_fingerprint(source),
                target_version=content_fingerprint(target),
            )
        ]
    }
    for element in (target, source, unrelated):
        storage.write_element(element)
    seen = []
    real = metrics._element_contribution

    def contribution(element, *args):
        seen.append(element.id)
        return real(element, *args)

    monkeypatch.setattr(metrics, "_element_contribution", contribution)
    assert metrics.compute_metrics(storage).cross_aspect_relationships == 1
    assert sorted(seen) == ["MOD-1", "MOD-2", "REQ-1"]
    seen.clear()
    metrics.compute_metrics(storage)
    assert seen == []

    unrelated.status = ElementStatus.DRAFT
    storage.write_element(unrelated, actor="test", run_id="metrics-test")
    assert metrics.compute_metrics(storage).coverage_ratio == 0.6667
    assert seen == ["MOD-2"]
    seen.clear()

    target.title = "changed target"
    target.status = ElementStatus.TESTED
    storage.write_element(target, actor="test", run_id="metrics-test")
    assert metrics.compute_metrics(storage).suspect_element_ids == ["MOD-1"]
    assert sorted(seen) == ["MOD-1", "REQ-1"]
    seen.clear()

    before_hash = content_fingerprint(source)
    source.relationships = {"depends_on": []}
    assert content_fingerprint(source) == before_hash
    storage.write_element(source)
    changed = metrics.compute_metrics(storage)
    assert changed.total_relationships == 0
    assert changed.relationships_by_type == {"depends_on": 0}
    assert changed.suspect_element_ids == []
    assert seen == ["MOD-1"]
    seen.clear()

    storage.delete_element("MOD-2")
    incremental = metrics.compute_metrics(storage)
    assert incremental.total_elements == 2
    assert incremental.coverage_ratio == 1.0
    assert "draft" not in incremental.by_status
    assert seen == []
    key = str((tmp_path / "model").resolve())
    metrics._HELD_ELEMENTS.pop(key)
    metrics._HELD_MODEL_CONTRIBUTIONS.pop(key)
    assert metrics.compute_metrics(storage).model_dump() == incremental.model_dump()


@verifies("COM-2237", note="age alone does not recompute unchanged static figures.")
def test_metrics_unchanged_answers_from_held_after_age(tmp_path, monkeypatch):
    """"""
    import time

    import src.agents.tools as agent_tools
    from src.storage.filesystem import FilesystemStorage

    storage = FilesystemStorage(tmp_path / "model")
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="m1",
            status=ElementStatus.TESTED,
        )
    )
    first = agent_tools._memoized_metrics(storage, None)
    key = (str((tmp_path / "model").resolve()), "")
    fingerprint, _, _ = agent_tools._METRICS_MEMO[key]
    agent_tools._METRICS_MEMO[key] = (fingerprint, time.monotonic() - 60, first)

    def unexpected(*args, **kwargs):
        pytest.fail("an unchanged report must be returned directly")

    monkeypatch.setattr(agent_tools, "_refresh_metrics", unexpected)
    assert agent_tools._memoized_metrics(storage, None) is first


@verifies("COM-2237", note="a new live operation invalidates the held report.")
def test_metrics_runtime_invalidates_held(tmp_path):
    """"""
    from datetime import UTC, datetime

    import src.agents.tools as agent_tools
    from src.journal.store import append_op_event
    from src.storage.filesystem import FilesystemStorage

    storage = FilesystemStorage(tmp_path / "model")
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="m1",
            attributes={"operations": [{"name": "run"}]},
        )
    )
    before = agent_tools._memoized_metrics(storage, "HOST-test")
    assert before.all_aspects.verified_run_ratio == 0.0
    append_op_event(
        tmp_path / "model",
        {
            "ts": datetime.now(UTC).isoformat(),
            "element_id": "MOD-1.run",
            "operation": "run",
            "event": "op/done",
            "level": "info",
            "message": "run",
            "run_id": "r",
            "outcome": "ok",
            "host": "HOST-test",
            "origin": "live",
        },
    )
    agent_tools._memoized_metrics(storage, "HOST-test")
    key = (str((tmp_path / "model").resolve()), "HOST-test")
    after = agent_tools._METRICS_REFRESH[key].result(timeout=10)
    assert after.all_aspects.verified_run_ratio == 1.0


@verifies(
    "REQ-409",
    "REQ-409.hold_screen_load_budget",
    note="warm run_metrics avoids ElementSummary JSON serialization and op_events WAL-churn waits.",
)
def test_memoized_metrics_skips_model_dump_json_and_wal_wait(tmp_path, monkeypatch):
    """Warm run_metrics_tool calls neither serialize ElementSummary to JSON nor
    block on concurrent op_events.db-wal writes."""
    import asyncio
    import math
    import threading
    import time
    from datetime import UTC, datetime

    import src.agents.tools as agent_tools
    from src.journal.store import append_op_event
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import ElementSummary

    model_dir = tmp_path / "model"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "project.yaml").write_text("key: test\n", encoding="utf-8")
    storage = FilesystemStorage(model_dir)
    for i in range(1, 25):
        storage.write_element(
            Element(
                id=f"MOD-{i}",
                aspect="modules",
                element_type="module",
                title=f"m{i}",
                status=ElementStatus.REVIEWED,
                attributes={"operations": [{"name": "run"}]} if i == 1 else {},
            )
        )

    def forbid_model_dump_json(self, *args, **kwargs):
        pytest.fail("run_metrics must not call ElementSummary.model_dump_json")

    monkeypatch.setattr(ElementSummary, "model_dump_json", forbid_model_dump_json)

    initial = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
    assert initial["total_elements"] == 24
    assert initial["all_aspects"]["verified_run_ratio"] == 0.0

    real_compute = agent_tools.compute_metrics
    refresh_started = threading.Event()
    release_refresh = threading.Event()

    def held_compute(*args, **kwargs):
        refresh_started.set()
        release_refresh.wait(timeout=10.0)
        return real_compute(*args, **kwargs)

    monkeypatch.setattr(agent_tools, "compute_metrics", held_compute)
    monkeypatch.setattr(agent_tools, "_METRICS_WAIT_S", 1.5)

    try:
        samples: list[float] = []
        for n in range(10):
            append_op_event(
                model_dir,
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "element_id": "MOD-1.run",
                    "operation": "run",
                    "event": "op/done",
                    "level": "info",
                    "message": f"run-{n}",
                    "run_id": f"r-{n}",
                    "outcome": "ok",
                    "host": "HOST-test",
                    "origin": "live",
                },
            )
            t0 = time.perf_counter()
            warm = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
            samples.append(time.perf_counter() - t0)
            assert warm["total_elements"] == 24

        assert refresh_started.wait(timeout=5.0)
        ranked = sorted(samples)
        p95 = ranked[math.ceil(0.95 * len(ranked)) - 1]
        assert p95 < 0.2, samples
    finally:
        release_refresh.set()

    key = (str(model_dir.resolve()), "HOST-test")
    agent_tools._METRICS_REFRESH[key].result(timeout=10.0)
    refreshed = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
    assert refreshed["all_aspects"]["verified_run_ratio"] == 1.0


@verifies(
    "REQ-409",
    "REQ-409.hold_screen_load_budget",
    note="warm run_metrics reuses the model summary hash without scanning storage.list_all.",
)
def test_run_metrics_reuses_model_hash_without_scanning_list_all(tmp_path, monkeypatch):
    """Warm run_metrics_tool skips storage.list_all while summary_generation is unchanged."""
    import asyncio

    import src.agents.tools as agent_tools
    from src.storage.filesystem import FilesystemStorage

    storage = FilesystemStorage(tmp_path / "model")
    for i in range(1, 10):
        storage.write_element(
            Element(
                id=f"MOD-{i}",
                aspect="modules",
                element_type="module",
                title=f"m{i}",
                status=ElementStatus.REVIEWED,
            )
        )

    first = asyncio.run(agent_tools.run_metrics_tool(storage, None))
    assert first["total_elements"] == 9

    calls = 0
    orig_summary_rev = agent_tools.summary_revision

    def counting_summary_rev(summary):
        nonlocal calls
        calls += 1
        return orig_summary_rev(summary)

    monkeypatch.setattr(agent_tools, "summary_revision", counting_summary_rev)

    warm = asyncio.run(agent_tools.run_metrics_tool(storage, None))
    assert warm["total_elements"] == 9
    assert calls == 0

    storage.write_element(
        Element(
            id="MOD-10",
            aspect="modules",
            element_type="module",
            title="m10",
            status=ElementStatus.REVIEWED,
        )
    )
    updated = asyncio.run(agent_tools.run_metrics_tool(storage, None))
    assert updated["total_elements"] == 10
    assert calls == 10


@verifies(
    "REQ-409",
    "REQ-409.hold_screen_load_budget",
    note="warm run_metrics uses cached_events_stamp without merging event lists and pre-dumps off-thread.",
)
def test_run_metrics_uses_stamp_and_predumps_off_request_thread(tmp_path, monkeypatch):
    """Warm run_metrics_tool avoids seq_cache.heapq.merge and never calls MetricsReport.model_dump on the request thread."""
    import asyncio
    import heapq
    import threading
    from datetime import UTC, datetime

    import src.agents.tools as agent_tools
    from src.journal import seq_cache
    from src.journal.store import append_op_event
    from src.journal.writer import JournalWriter
    from src.mcp.metrics import MetricsReport
    from src.storage.filesystem import FilesystemStorage

    model_dir = tmp_path / "model"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "project.yaml").write_text("key: test\n", encoding="utf-8")
    storage = FilesystemStorage(model_dir)
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="m1",
            status=ElementStatus.REVIEWED,
            attributes={"operations": [{"name": "run"}]},
        )
    )
    writer = JournalWriter(model_dir)
    writer.append("task/verify", {"failed_ac": []}, elements=["MOD-1"])
    writer.append("code/changed", {"commit": "abc", "files": []})

    dump_threads: list[int] = []
    real_dump = MetricsReport.model_dump

    def tracking_dump(self, *args, **kwargs):
        dump_threads.append(threading.get_ident())
        return real_dump(self, *args, **kwargs)

    monkeypatch.setattr(MetricsReport, "model_dump", tracking_dump)

    main_tid = threading.get_ident()
    first = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
    assert first["total_elements"] == 1
    assert dump_threads and all(tid != main_tid for tid in dump_threads)

    merge_calls = 0
    real_merge = heapq.merge

    def counting_merge(*args, **kwargs):
        nonlocal merge_calls
        merge_calls += 1
        return real_merge(*args, **kwargs)

    monkeypatch.setattr(seq_cache.heapq, "merge", counting_merge)
    writer.append("engine/rule-ran", {"rule": "r"})
    append_op_event(
        model_dir,
        {
            "ts": datetime.now(UTC).isoformat(),
            "element_id": "MOD-1.run",
            "operation": "run",
            "event": "op/done",
            "level": "info",
            "message": "ok",
            "run_id": "r-1",
            "outcome": "ok",
            "host": "HOST-test",
            "origin": "live",
        },
    )

    dump_threads.clear()
    warm = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
    assert warm["total_elements"] == 1
    assert merge_calls == 0

    key = (seq_cache._resolved(model_dir), "HOST-test")
    agent_tools._METRICS_REFRESH[key].result(timeout=10.0)
    refreshed = asyncio.run(agent_tools.run_metrics_tool(storage, "HOST-test"))
    assert refreshed["all_aspects"]["verified_run_ratio"] == 1.0
    assert all(tid != main_tid for tid in dump_threads)
