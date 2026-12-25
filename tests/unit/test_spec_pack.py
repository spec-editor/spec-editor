"""Unit tests for Spec-Pack manifest schema, validation, and installation."""

from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.agents.org_governance_dsl import load_org_governance
from src.cli.commands import cli
from src.config.methodology import MethodologyManager
from src.config.requirements_module import load_requirements_module
from src.config.spec_pack import (
    PACK_MANIFEST_FILENAME,
    SpecPackConflictError,
    SpecPackManifest,
    SpecPackValidationError,
    check_spec_pack_conflicts,
    compute_spec_pack_checksum,
    install_remote_spec_pack,
    install_spec_pack,
    install_spec_pack_from_registry,
    list_installed_spec_packs,
    list_spec_packs,
    load_spec_pack_manifest,
    remove_spec_pack,
    validate_spec_pack,
    verify_spec_pack_checksum,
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


def _build_pack_archive(pack_dir: Path, archive_path: Path) -> str:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        tf.add(pack_dir, arcname=pack_dir.name)
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


@verifies("COM-3225")
def test_pack_list_installed_packs_and_binding(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    _write_sample_pack(catalog_dir, name="sample-pack")
    project = tmp_path / "project"
    project.mkdir()
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    other_project = tmp_path / "other_project"
    other_project.mkdir()

    runner = CliRunner()

    # Empty project reports no installed packs.
    assert list_spec_packs(project) == []
    empty_text = runner.invoke(cli, ["pack", "list", "-p", str(project)])
    assert empty_text.exit_code == 0, empty_text.output
    assert "No Spec-Packs installed." in empty_text.output
    empty_json = runner.invoke(cli, ["pack", "list", "-p", str(project), "--json"])
    assert empty_json.exit_code == 0, empty_json.output
    assert json.loads(empty_json.output) == []

    # Install pack and verify inventory & active binding.
    install_spec_pack("sample-pack", project, catalog_dirs=[catalog_dir])
    records = list_spec_packs(project)
    assert len(records) == 1
    rec = records[0]
    assert rec.pack_name == "sample-pack"
    assert rec.version == "1.0.0"
    assert rec.source == "sample-pack"
    assert rec.active_binding is True
    assert rec.project_path == str(project.resolve())
    assert len(rec.installed_files) >= 4

    text_res = runner.invoke(cli, ["pack", "list", "-p", str(project)])
    assert text_res.exit_code == 0, text_res.output
    assert "sample-pack" in text_res.output
    assert "1.0.0" in text_res.output
    assert "binding=active" in text_res.output

    json_res = runner.invoke(cli, ["pack", "list", "-p", str(project), "--json"])
    assert json_res.exit_code == 0, json_res.output
    payload = json.loads(json_res.output)
    assert len(payload) == 1
    assert payload[0]["pack_name"] == "sample-pack"
    assert payload[0]["version"] == "1.0.0"
    assert payload[0]["source"] == "sample-pack"
    assert payload[0]["active_binding"] is True

    # Multi-project isolation: second project has no installed packs.
    assert list_spec_packs(other_project) == []


@verifies("COM-3225")
def test_pack_remove_clean_uninstall_and_conflict_check(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    _write_sample_pack(catalog_dir, name="sample-pack-a")
    _write_sample_pack(catalog_dir, name="sample-pack-b")
    project = tmp_path / "project"
    project.mkdir()
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    runner = CliRunner()

    # Removing an uninstalled pack fails cleanly.
    with pytest.raises(FileNotFoundError):
        remove_spec_pack("missing-pack", project)

    # Both packs share skills/sample-domain-skill/SKILL.md -> conflict on remove.
    res_a = install_spec_pack("sample-pack-a", project, catalog_dirs=[catalog_dir])
    res_b = install_spec_pack(
        "sample-pack-b", project, catalog_dirs=[catalog_dir], allow_conflicts=True
    )
    shared_skill = Path(res_a.skill_path)
    assert shared_skill == Path(res_b.skill_path)
    assert shared_skill.is_file()

    with pytest.raises(SpecPackConflictError) as exc_info:
        remove_spec_pack("sample-pack-a", project)
    assert "sample-pack-b" in str(exc_info.value)
    assert shared_skill.is_file()
    assert Path(res_a.catalog_module_path).is_file()
    assert len(list_spec_packs(project)) == 2

    cli_conflict = runner.invoke(
        cli, ["pack", "remove", "sample-pack-a", "-p", str(project)]
    )
    assert cli_conflict.exit_code != 0
    assert "conflicts" in cli_conflict.output.lower()

    # Forced removal deletes pack A's exclusive files but preserves shared skill.
    forced = remove_spec_pack("sample-pack-a", project, force=True)
    assert forced.pack_name == "sample-pack-a"
    assert forced.conflicts
    assert not Path(res_a.catalog_module_path).exists()
    assert shared_skill.is_file()
    assert [r.pack_name for r in list_spec_packs(project)] == ["sample-pack-b"]

    # Clean removal of last pack via CLI leaves no dangling files or metadata.
    cli_rm = runner.invoke(
        cli, ["pack", "remove", "sample-pack-b", "-p", str(project), "--json"]
    )
    assert cli_rm.exit_code == 0, cli_rm.output
    rm_payload = json.loads(cli_rm.output)
    assert rm_payload["pack_name"] == "sample-pack-b"
    assert not shared_skill.exists()
    assert not Path(res_b.catalog_module_path).exists()
    assert not Path(res_b.governance_gate_path).exists()
    assert list_spec_packs(project) == []
    assert not (project / "packs").exists()
    assert not (project / "modules").exists()
    assert not (project / "skills").exists()
    assert not (project / "governance").exists()


@verifies("COM-3226")
def test_remote_registry_pack_install_checksum_and_local_fallback(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    pack_dir = _write_sample_pack(catalog_dir, name="sample-pack")
    registry_dir = tmp_path / "registry"
    archive_path = registry_dir / "archives" / "sample-pack-1.0.0.tar.gz"
    sha256 = _build_pack_archive(pack_dir, archive_path)
    index_path = registry_dir / "index.json"
    index_path.write_text(
        json.dumps(
            {
                "packs": {
                    "sample-pack": {
                        "1.0.0": {
                            "url": "archives/sample-pack-1.0.0.tar.gz",
                            "sha256": sha256,
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    registry_url = registry_dir.as_uri()
    store_dir = tmp_path / "store"

    # Valid remote install fetches, verifies checksum/version, stores, and installs.
    project = tmp_path / "project_remote"
    project.mkdir()
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    result = install_remote_spec_pack(
        "sample-pack",
        project,
        registry_url=registry_url,
        version="1.0.0",
        pack_store_dir=store_dir,
    )
    assert result.pack_name == "sample-pack"
    assert result.version == "1.0.0"
    assert (store_dir / "sample-pack-1.0.0" / PACK_MANIFEST_FILENAME).is_file()
    records = list_spec_packs(project)
    assert len(records) == 1
    assert records[0].registry_url == registry_url
    assert records[0].checksum_sha256 == sha256
    assert records[0].source == f"registry:{registry_url}"

    # CLI remote install works end-to-end.
    runner = CliRunner()
    project_cli = tmp_path / "project_cli"
    project_cli.mkdir()
    (project_cli / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    cli_res = runner.invoke(
        cli,
        [
            "pack",
            "install",
            "sample-pack",
            "--registry",
            registry_url,
            "--version",
            "1.0.0",
            "-p",
            str(project_cli),
            "--json",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_payload = json.loads(cli_res.output)
    assert cli_payload["pack_name"] == "sample-pack"
    assert cli_payload["version"] == "1.0.0"

    # Tampered checksum is rejected before writing project files.
    bad_checksum_dir = tmp_path / "registry_bad_checksum"
    bad_archive = bad_checksum_dir / "archives" / "sample-pack-1.0.0.tar.gz"
    _build_pack_archive(pack_dir, bad_archive)
    (bad_checksum_dir / "index.json").write_text(
        json.dumps(
            {
                "packs": {
                    "sample-pack": {
                        "1.0.0": {
                            "url": "archives/sample-pack-1.0.0.tar.gz",
                            "sha256": "0" * 64,
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    clean_project = tmp_path / "project_clean"
    clean_project.mkdir()
    (clean_project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        install_remote_spec_pack(
            "sample-pack",
            clean_project,
            registry_url=bad_checksum_dir.as_uri(),
            version="1.0.0",
        )
    assert [p.name for p in clean_project.iterdir()] == ["methodology.yaml"]

    # Version mismatch is rejected before writing project files.
    bad_version_dir = tmp_path / "registry_bad_version"
    bad_v_archive = bad_version_dir / "archives" / "sample-pack-2.0.0.tar.gz"
    bad_v_sha = _build_pack_archive(pack_dir, bad_v_archive)
    (bad_version_dir / "index.json").write_text(
        json.dumps(
            {
                "packs": {
                    "sample-pack": {
                        "2.0.0": {
                            "url": "archives/sample-pack-2.0.0.tar.gz",
                            "sha256": bad_v_sha,
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Version mismatch"):
        install_remote_spec_pack(
            "sample-pack",
            clean_project,
            registry_url=bad_version_dir.as_uri(),
            version="2.0.0",
        )
    assert [p.name for p in clean_project.iterdir()] == ["methodology.yaml"]

    # Malformed registry metadata is rejected before writing project files.
    malformed_dir = tmp_path / "registry_malformed"
    malformed_dir.mkdir(parents=True)
    (malformed_dir / "index.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed"):
        install_remote_spec_pack(
            "sample-pack",
            clean_project,
            registry_url=malformed_dir.as_uri(),
        )
    assert [p.name for p in clean_project.iterdir()] == ["methodology.yaml"]

    # Local-catalog install remains intact.
    local_res = runner.invoke(
        cli,
        [
            "pack",
            "install",
            "sample-pack",
            "--catalog-dir",
            str(catalog_dir),
            "-p",
            str(clean_project),
            "--json",
        ],
    )
    assert local_res.exit_code == 0, local_res.output
    assert json.loads(local_res.output)["pack_name"] == "sample-pack"
    assert list_spec_packs(clean_project)[0].source == "sample-pack"


@verifies("COM-3227")
def test_spec_pack_cli_lifecycle_and_multi_project_isolation(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    pack_dir = _write_sample_pack(catalog_dir, name="sample-pack")
    registry_dir = tmp_path / "registry"
    archive_path = registry_dir / "archives" / "sample-pack-1.0.0.tar.gz"
    sha256 = _build_pack_archive(pack_dir, archive_path)
    (registry_dir / "index.json").write_text(
        json.dumps(
            {
                "packs": {
                    "sample-pack": {
                        "1.0.0": {
                            "url": "archives/sample-pack-1.0.0.tar.gz",
                            "sha256": sha256,
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    registry_url = registry_dir.as_uri()

    project_a = tmp_path / "project_a"
    project_b = tmp_path / "project_b"
    project_a.mkdir()
    project_b.mkdir()
    (project_a / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    (project_b / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    runner = CliRunner()

    # Remote registry install via CLI into project A.
    install_a = runner.invoke(
        cli,
        [
            "pack",
            "install",
            "sample-pack",
            "--registry",
            registry_url,
            "-p",
            str(project_a),
            "--json",
        ],
    )
    assert install_a.exit_code == 0, install_a.output
    assert json.loads(install_a.output)["pack_name"] == "sample-pack"

    # API list_installed_spec_packs returns metadata only for project A.
    listed_a = list_installed_spec_packs(project_a)
    assert len(listed_a) == 1
    assert listed_a[0]["pack_name"] == "sample-pack"
    assert listed_a[0]["version"] == "1.0.0"
    assert listed_a[0]["source"] == f"registry:{registry_url}"
    assert listed_a[0]["active_binding"] is True
    assert list_installed_spec_packs(project_b) == []

    # Local CLI pack list confirms multi-project isolation.
    cli_list_b = runner.invoke(cli, ["pack", "list", "-p", str(project_b), "--json"])
    assert cli_list_b.exit_code == 0, cli_list_b.output
    assert json.loads(cli_list_b.output) == []

    # Direct remote helper installs cleanly into project B.
    res_b = install_spec_pack_from_registry(
        "sample-pack", project_b, registry_url=registry_url
    )
    assert res_b.pack_name == "sample-pack"
    assert len(list_installed_spec_packs(project_b)) == 1

    # Removing from project A leaves project B intact.
    rm_a = runner.invoke(
        cli, ["pack", "remove", "sample-pack", "-p", str(project_a), "--json"]
    )
    assert rm_a.exit_code == 0, rm_a.output
    assert list_installed_spec_packs(project_a) == []
    assert not (project_a / "packs").exists()
    assert len(list_installed_spec_packs(project_b)) == 1
    assert Path(res_b.catalog_module_path).is_file()


@verifies("COM-3228")
def test_spec_pack_checksum_and_conflict_validation(tmp_path: Path):
    catalog_dir = tmp_path / "catalog"
    pack_dir = _write_sample_pack(catalog_dir, name="sample-pack")
    other_pack_dir = _write_sample_pack(catalog_dir, name="sample-pack-conflict")

    # Matching checksum succeeds.
    good_checksum = compute_spec_pack_checksum(pack_dir)
    verify_spec_pack_checksum(pack_dir, good_checksum)
    bundle = validate_spec_pack(pack_dir, expected_checksum=good_checksum)
    assert bundle.manifest.name == "sample-pack"

    # Tampered pack fails checksum validation with actionable SpecPackValidationError.
    with pytest.raises(SpecPackValidationError) as bad_exc:
        validate_spec_pack(pack_dir, expected_checksum="f" * 64)
    assert "sample-pack" in str(bad_exc.value)
    assert "checksum mismatch" in str(bad_exc.value).lower()

    (pack_dir / "overlays" / "methodology.yaml").write_text(
        _METHODOLOGY_YAML + "\n# tampered\n", encoding="utf-8"
    )
    with pytest.raises(SpecPackValidationError) as tamper_exc:
        verify_spec_pack_checksum(pack_dir, good_checksum)
    assert "sample-pack" in str(tamper_exc.value)
    assert "checksum mismatch" in str(tamper_exc.value).lower()

    # Restore valid content and test conflict detection without mutating project state.
    (pack_dir / "overlays" / "methodology.yaml").write_text(
        _METHODOLOGY_YAML, encoding="utf-8"
    )
    project = tmp_path / "project"
    project.mkdir()
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    first = install_spec_pack("sample-pack", project, catalog_dirs=[catalog_dir])
    original_overlay = Path(first.methodology_overlay_path).read_text(encoding="utf-8")

    # Duplicate pack name rejected without mutating project files.
    with pytest.raises(SpecPackValidationError) as dup_exc:
        check_spec_pack_conflicts(bundle, project)
    assert "sample-pack" in str(dup_exc.value)
    assert "already installed" in str(dup_exc.value).lower()

    with pytest.raises(SpecPackValidationError):
        install_spec_pack("sample-pack", project, catalog_dirs=[catalog_dir])
    assert (
        Path(first.methodology_overlay_path).read_text(encoding="utf-8")
        == original_overlay
    )

    # Colliding skill path from another pack rejected without mutating project files.
    conflict_bundle = validate_spec_pack(other_pack_dir)
    with pytest.raises(SpecPackValidationError) as path_exc:
        check_spec_pack_conflicts(conflict_bundle, project)
    assert "sample-pack-conflict" in str(path_exc.value)
    assert "sample-pack" in str(path_exc.value)
    assert "conflicts with installed pack" in str(path_exc.value).lower()

    with pytest.raises(SpecPackValidationError):
        install_spec_pack("sample-pack-conflict", project, catalog_dirs=[catalog_dir])
    assert [r.pack_name for r in list_spec_packs(project)] == ["sample-pack"]
    assert not (project / "modules" / "sample-pack-conflict").exists()

    # Missing pack raises FileNotFoundError cleanly.
    with pytest.raises(FileNotFoundError):
        install_spec_pack("does-not-exist", project, catalog_dirs=[catalog_dir])
