from __future__ import annotations

import shutil
from pathlib import Path

from src.agents.reengineer_coverage import (
    propose_starting_rules,
    validate_reengineer_pass,
)
from src.config.methodology import load_methodology
from src.delegation.skill_md import build_reengineer_skill_text, load_skill_md
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_sample_project(tmp_path: Path) -> tuple[Path, FilesystemStorage, object]:
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True)
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project_dir / "methodology.yaml",
    )
    methodology = load_methodology(project_dir / "methodology.yaml")
    storage = FilesystemStorage(project_dir)
    return project_dir, storage, methodology


def _make_layered_fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample-app"
    (repo / "src" / "api").mkdir(parents=True)
    (repo / "src" / "services").mkdir(parents=True)
    (repo / "src" / "storage").mkdir(parents=True)
    (repo / "src" / "llm").mkdir(parents=True)

    (repo / "src" / "api" / "routes.py").write_text(
        "def get_orders():\n    return []\n",
        encoding="utf-8",
    )
    (repo / "src" / "services" / "orders.py").write_text(
        "def create_order(item: str) -> dict:\n    return {'item': item}\n",
        encoding="utf-8",
    )
    (repo / "src" / "storage" / "db.py").write_text(
        "class OrderStore:\n    pass\n",
        encoding="utf-8",
    )
    (repo / "src" / "llm" / "gateway.py").write_text(
        "def complete(prompt: str) -> str:\n    return prompt\n",
        encoding="utf-8",
    )
    return repo


@verifies("COM-3025")
def test_reengineer_proposes_starting_rules(tmp_path: Path) -> None:
    repo = _make_layered_fixture_repo(tmp_path)
    _, storage, methodology = _make_sample_project(tmp_path)

    in_memory = propose_starting_rules(repo)
    assert len(in_memory) == 3
    titles = {el.title.lower() for el in in_memory}
    assert any("layer" in t and "boundaries" in t for t in titles)
    assert any("data-access" in t for t in titles)
    assert any("gateway" in t and "llm" in t for t in titles)

    for el in in_memory:
        assert isinstance(el, Element)
        assert el.aspect == "sources"
        assert el.element_type == "source"
        assert el.status == ElementStatus.DRAFT
        assert el.attributes["owner_approved"] is False
        assert "architecture-rule" in el.tags
        assert "rule-proposal" in el.tags
        assert el.attributes["files"]

    persisted = propose_starting_rules(repo, storage=storage)
    assert len(persisted) == 3
    written_ids = [el.id for el in persisted]
    assert all(eid.startswith("SRC-") for eid in written_ids)
    for el in persisted:
        assert el.status == ElementStatus.DRAFT
        assert el.attributes["owner_approved"] is False

    # Re-running against the same storage deduplicates proposals by title.
    persisted_again = propose_starting_rules(repo, storage=storage)
    assert [el.id for el in persisted_again] == written_ids

    # Proposed rules pass strict methodology validation.
    assert validate_reengineer_pass(storage, methodology, written_ids) == []

    # Reengineer skill text instructs emitting unapproved starting rule proposals.
    skill = load_skill_md(REPO_ROOT / "data" / "skills" / "reengineer" / "SKILL.md")
    rendered = build_reengineer_skill_text(skill.prompt, methodology)
    lowered = rendered.lower()
    assert "starting architecture rule proposals" in lowered
    assert "owner_approved=false" in lowered
    assert "never auto-approve" in lowered
    assert "data-access" in lowered
    assert "gateway to the llm" in lowered


@verifies("COM-3025")
def test_reengineer_proposes_no_starting_rules_for_unstructured_repo(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "minimal-repo"
    repo.mkdir()
    (repo / "hello.py").write_text("print('hello')\n", encoding="utf-8")

    assert propose_starting_rules(repo) == []


@verifies("COM-3025")
def test_validate_reengineer_pass_rejects_invalid_proposed_rules(
    tmp_path: Path,
) -> None:
    _, storage, methodology = _make_sample_project(tmp_path)

    approved_rule = Element(
        id="",
        aspect="sources",
        element_type="source",
        title="Starting architecture rule: auto-approved invalid proposal",
        status=ElementStatus.DRAFT,
        tags=["architecture-rule", "rule-proposal"],
        attributes={"owner_approved": True, "kind": "technical"},
        content="Should be rejected because owner_approved is true.",
    )
    res_approved = storage.write_element(
        approved_rule, id_prefix="SRC", intent="create"
    )
    errors_approved = validate_reengineer_pass(
        storage, methodology, [res_approved.element_id]
    )
    assert any("owner_approved" in err for err in errors_approved)

    bad_attr_rule = Element(
        id="",
        aspect="sources",
        element_type="source",
        title="Starting architecture rule: invalid attribute value proposal",
        status=ElementStatus.DRAFT,
        tags=["architecture-rule", "rule-proposal"],
        attributes={
            "owner_approved": False,
            "risk_class": "INVALID",
        },
        content="Should be rejected because risk_class is outside the methodology enum.",
    )
    res_bad_attr = storage.write_element(
        bad_attr_rule, id_prefix="SRC", intent="create"
    )
    errors_bad_attr = validate_reengineer_pass(
        storage, methodology, [res_bad_attr.element_id]
    )
    assert any("attribute_value" in err for err in errors_bad_attr)

    bad_type_rule = Element(
        id="",
        aspect="sources",
        element_type="architecture_rule",
        title="Starting architecture rule: undeclared element type",
        status=ElementStatus.DRAFT,
        tags=["architecture-rule", "rule-proposal"],
        attributes={"owner_approved": False},
        content="Should be rejected because architecture_rule is not a declared source type.",
    )
    res_bad_type = storage.write_element(
        bad_type_rule, id_prefix="SRC", intent="create"
    )
    errors_bad_type = validate_reengineer_pass(
        storage, methodology, [res_bad_type.element_id]
    )
    assert any("Unknown element type" in err for err in errors_bad_type)
