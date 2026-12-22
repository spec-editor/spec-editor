"""Unit tests for Spec-Pack manifest schema, validation, and installation."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.agents.org_governance_dsl import load_org_governance
from src.config.methodology import MethodologyManager
from src.config.requirements_module import load_requirements_module
from src.config.spec_pack import (
    PACK_MANIFEST_FILENAME,
    SpecPackManifest,
    SpecPackValidationError,
    install_spec_pack,
    load_spec_pack_manifest,
    validate_spec_pack,
)
from src.delegation.skill_md import load_skill_catalog
from src.tracing import verifies

_METHODOLOGY_YAML = """\
name: waterfall
version: "1.4"
modification: 2
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: component
        title: Component
  - name: data_entities
    title: Data Entities
    element_types:
      - name: entity
        title: Entity
"""

_GOVERNANCE_YAML = """\
org_governance:
  version: "1.0"
  org:
    circles:
      - id: sample-circle
        team_type: stream-aligned
        driver: "Validate sample domain pack"
    roles:
      - id: sample-owner
        circle: sample-circle
        purpose: "Approve sample pack changes"
        domains: ["aspects/**"]
    posts:
      - id: post-sample-human
        post_kind: human_owner
        role: sample-owner
        scope: oss_only
        authority_cap: approve_product
  guardrails:
    max_delegation_depth: 1
    enforce_chain_custody: true
    no_borrowed_authority: true
    rules:
      - id: g-sample-human-lock
        effect: require_human
        when:
          category: product
  routing:
    hit_policy: first
    rules:
      - id: r-sample-product
        match: { category: product }
        owner: human
        mode: escalate_owner
        never_auto: true
        escalate_to: sample-ladder
    fallback:
      id: r-sample-fallback
      owner: human
      mode: escalate_owner
      never_auto: true
      escalate_to: sample-ladder
  escalation:
    ladders:
      sample-ladder:
        tiers:
          - { level: 1, owner: human, max_attempts: 0, interrupting: true }
        daci:
          driver: sample-owner
          approver: human
          contributor: [analyst]
          informed: [sample-owner]
"""

_SKILL_MD = """\
---
name: sample-domain-skill
description: Sample domain review skill.
triggers:
  - sample review
metadata:
  tools:
    - read_element
  requires_owner_confirmation: false
---
Review sample domain components against the installed methodology overlay.
"""


def _write_sample_pack(base_dir: Path, name: str = "sample-pack") -> Path:
    pack_dir = base_dir / name
    (pack_dir / "overlays").mkdir(parents=True)
    (pack_dir / "catalog").mkdir(parents=True)
    (pack_dir / "skills").mkdir(parents=True)
    (pack_dir / "governance").mkdir(parents=True)

    (pack_dir / "overlays" / "methodology.yaml").write_text(
        _METHODOLOGY_YAML, encoding="utf-8"
    )
    (pack_dir / "catalog" / "module.yaml").write_text(
        yaml.safe_dump(
            {
                "id": f"{name}-mod",
                "name": "Sample Pack Module",
                "version": "1.0.0",
                "methodology": "waterfall",
                "methodology_modification": 2,
                "elements": [
                    {
                        "id": "COM-SP-1",
                        "aspect": "modules",
                        "element_type": "component",
                        "title": "Sample Component",
                        "content": "Component installed by sample pack.",
                    }
                ],
                "reference_code": [
                    {
                        "path": "src/sample.py",
                        "language": "python",
                        "content": "def sample() -> str:\n    return 'ok'\n",
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (pack_dir / "skills" / "SKILL.md").write_text(_SKILL_MD, encoding="utf-8")
    (pack_dir / "governance" / "gate.yaml").write_text(
        _GOVERNANCE_YAML, encoding="utf-8"
    )
    (pack_dir / PACK_MANIFEST_FILENAME).write_text(
        yaml.safe_dump(
            {
                "name": name,
                "version": "1.0.0",
                "description": "Synthetic sample spec pack",
                "author": "sample-author",
                "tags": ["sample"],
                "methodology_overlay": "overlays/methodology.yaml",
                "catalog_subgraph": "catalog/module.yaml",
                "domain_skill": "skills/SKILL.md",
                "governance_gate": "governance/gate.yaml",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return pack_dir


@verifies("COM-3216")
def test_manifest_rejects_unsafe_relative_paths():
    with pytest.raises(ValueError, match="safe relative path"):
        SpecPackManifest(
            name="bad-pack",
            version="1.0.0",
            methodology_overlay="../outside.yaml",
            catalog_subgraph="catalog/module.yaml",
            domain_skill="skills/SKILL.md",
            governance_gate="governance/gate.yaml",
        )

    with pytest.raises(ValueError, match="safe relative path"):
        SpecPackManifest(
            name="bad-pack",
            version="1.0.0",
            methodology_overlay="overlays/methodology.yaml",
            catalog_subgraph="/abs/module.yaml",
            domain_skill="skills/SKILL.md",
            governance_gate="governance/gate.yaml",
        )


@verifies("COM-3216")
def test_load_and_validate_spec_pack(tmp_path: Path):
    pack_dir = _write_sample_pack(tmp_path / "catalog")
    manifest, resolved_dir = load_spec_pack_manifest(pack_dir)
    assert manifest.name == "sample-pack"
    assert manifest.version == "1.0.0"
    assert resolved_dir == pack_dir

    bundle = validate_spec_pack(pack_dir)
    assert bundle.catalog_module.id == "sample-pack-mod"
    assert bundle.skill_id == "sample-domain-skill"
    assert "Review sample domain" in bundle.skill.prompt
    assert bundle.governance_config.version == "1.0"


@verifies("COM-3216")
def test_validate_spec_pack_aggregates_component_errors(tmp_path: Path):
    pack_dir = _write_sample_pack(tmp_path / "catalog")
    (pack_dir / "overlays" / "methodology.yaml").unlink()
    (pack_dir / "governance" / "gate.yaml").write_text(
        "org_governance:\n  version: '1.0'\n", encoding="utf-8"
    )
    (pack_dir / "skills" / "SKILL.md").write_text(
        "---\nname: empty-skill\n---\n", encoding="utf-8"
    )

    with pytest.raises(SpecPackValidationError) as exc_info:
        validate_spec_pack(pack_dir)

    joined = "\n".join(exc_info.value.errors)
    assert "methodology_overlay" in joined
    assert "governance_gate" in joined
    assert "domain_skill" in joined


@verifies("COM-3216")
def test_install_spec_pack_installs_all_four_parts(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    pack_dir = _write_sample_pack(catalog_dir, name="sample-pack")
    project = tmp_path / "project"
    project.mkdir()
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    result = install_spec_pack(
        "sample-pack",
        project,
        catalog_dirs=[catalog_dir],
    )
    assert result.pack_name == "sample-pack"
    assert result.version == "1.0.0"
    assert pack_dir.is_dir()

    mgr = MethodologyManager(modules_dirs=[project / "modules"])
    assert "sample-pack" in mgr.list_available()
    assert Path(result.methodology_overlay_path).is_file()

    installed_mod = load_requirements_module(Path(result.catalog_module_path))
    assert installed_mod.id == "sample-pack-mod"

    skills = load_skill_catalog([project / "skills"], [result.skill_id])
    assert result.skill_id in skills
    assert "Review sample domain" in skills[result.skill_id].prompt

    gov_text = Path(result.governance_gate_path).read_text(encoding="utf-8")
    gov_cfg = load_org_governance(gov_text)
    assert gov_cfg.version == "1.0"
