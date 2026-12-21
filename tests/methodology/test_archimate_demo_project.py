"""Deterministic validation tests for the ArchiMate 3.2 fictional organisation demo project."""

from __future__ import annotations

import re
from pathlib import Path

from src.config._data_path import data_path
from src.config.methodology import check_kernel, load_methodology
from src.mcp.validator import validate
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies

implements_module("COM-3182")

DEMO_DIR: Path = data_path("examples") / "archimate_demo"


def _load_demo():
    methodology = load_methodology(DEMO_DIR / "methodology.yaml")
    storage = FilesystemStorage(DEMO_DIR)
    elements = {s.id: storage.read_element(s.id) for s in storage.list_all()}
    return methodology, storage, elements


@verifies("COM-3182")
def test_archimate_demo_project_structure_and_kernel():
    assert DEMO_DIR.is_dir()
    assert (data_path("examples") / "bookstore").is_dir()
    assert (DEMO_DIR / "methodology.yaml").is_file()
    assert (DEMO_DIR / "README.md").is_file()

    methodology, storage, elements = _load_demo()
    assert methodology.name == "archimate"
    assert methodology.version == "3.2"
    assert methodology.unknown_fields == ()
    assert check_kernel(methodology) == []
    assert len(elements) > 0

    report = validate(storage, methodology, fix=False)
    assert report.errors == []
    assert not any("kernel" in w.message.lower() for w in report.warnings)
    assert not any("attribute_undeclared" in w.message for w in report.warnings)


@verifies("COM-3182")
def test_archimate_demo_project_layers_and_raci():
    _, _, elements = _load_demo()

    goals = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("motivation", "goal")
    ]
    capabilities = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("strategy", "capability")
    ]
    processes = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("business", "business_process")
    ]
    activities = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("business", "business_activity")
    ]
    gateways = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("business", "business_gateway")
    ]
    roles = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("business", "business_role")
    ]
    actors = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("business", "business_actor")
    ]
    apps = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("application", "application_component")
    ]
    app_services = [
        e
        for e in elements.values()
        if (e.aspect, e.element_type) == ("application", "application_service")
    ]

    assert len(goals) >= 2
    assert len(capabilities) >= 3
    assert 2 <= len(processes) <= 3
    assert len(activities) >= 6
    assert len(gateways) >= 1
    assert any("internal_role" in r.tags for r in roles)
    assert any("counterparty_role" in r.tags for r in roles)
    assert any("org_unit" in a.tags for a in actors)
    assert any("position" in a.tags for a in actors)
    assert len(apps) >= 3
    assert len(app_services) >= 3

    # Verify cross-layer chain: capabilities -> goals, processes -> capabilities,
    # application services -> processes, applications -> application services.
    goal_ids = {g.id for g in goals}
    cap_ids = {c.id for c in capabilities}
    proc_ids = {p.id for p in processes}
    asrv_ids = {s.id for s in app_services}

    assert any(
        rel.target in goal_ids
        for c in capabilities
        for rel in c.relationships.get("realization", [])
    )
    assert any(
        rel.target in cap_ids
        for p in processes
        for rel in p.relationships.get("realization", [])
    )
    assert any(
        rel.target in proc_ids
        for s in app_services
        for rel in s.relationships.get("serving", [])
    )
    assert any(
        rel.target in asrv_ids
        for a in apps
        for rel in a.relationships.get("realization", [])
    )

    # Verify RACI governance on activities and role -> activity assignment links.
    activity_ids = {a.id for a in activities}
    role_ids = {r.id for r in roles}
    for act in activities:
        assert act.parent in proc_ids
        raci = act.attributes.get("raci")
        assert isinstance(raci, dict)
        assert {"R", "A"}.issubset(raci.keys())
        assert all(v in role_ids for v in raci.values())

    raci_links = [
        rel
        for r in roles
        for rel in r.relationships.get("assignment", [])
        if rel.target in activity_ids
    ]
    assert raci_links
    assert {"R", "A", "C", "I"}.issubset({rel.role for rel in raci_links})


@verifies("COM-3182")
def test_archimate_demo_project_has_no_personal_data():
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\+?\d[\d\s\-()]{8,}\d")
    ssn_re = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

    md_files = sorted(DEMO_DIR.rglob("*.md"))
    assert md_files
    for md_file in md_files:
        text = md_file.read_text(encoding="utf-8")
        assert not email_re.search(text), f"email found in {md_file}"
        assert not phone_re.search(text), f"phone number found in {md_file}"
        assert not ssn_re.search(text), f"SSN-like pattern found in {md_file}"
