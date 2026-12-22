"""Installable Spec-Pack manifest schema, validation, and installation."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.agents.org_governance_dsl import OrgGovernanceConfig, load_org_governance
from src.config._data_path import data_path
from src.config.requirements_module import (
    RequirementsModule,
    RequirementsModuleValidationError,
    load_requirements_module,
)
from src.delegation.skill_md import Skill, parse_skill_md
from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.config.methodology import Methodology

implements_module("COM-3216", "MOD-005")

PACK_MANIFEST_FILENAME = "pack.yaml"

__all__ = [
    "PACK_MANIFEST_FILENAME",
    "SpecPackBundle",
    "SpecPackInstallResult",
    "SpecPackManifest",
    "SpecPackValidationError",
    "SpecPackValidationResult",
    "install_spec_pack",
    "load_spec_pack_manifest",
    "resolve_spec_pack_path",
    "validate_spec_pack",
]


@implements("COM-3216")
class SpecPackValidationError(ValueError):
    """Raised when a Spec-Pack manifest or any bundled artifact fails validation."""

    def __init__(self, errors: list[str] | tuple[str, ...]):
        self.errors: tuple[str, ...] = tuple(errors)
        message = "Spec-Pack validation failed: " + "; ".join(self.errors)
        super().__init__(message)


def _validate_safe_relative_path(value: str, *, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty relative path")
    posix = PurePosixPath(stripped)
    if posix.is_absolute() or ".." in posix.parts:
        raise ValueError(f"{field_name} path '{stripped}' must be a safe relative path")
    return stripped


@implements("COM-3216")
class SpecPackManifest(BaseModel):
    """Schema for an installable ``pack.yaml`` Spec-Pack manifest."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    description: str = ""
    author: str = ""
    tags: list[str] = Field(default_factory=list)
    methodology_overlay: str
    catalog_subgraph: str
    domain_skill: str
    governance_gate: str

    @field_validator("name", "version")
    @classmethod
    def _non_empty_metadata(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string")
        return stripped

    @field_validator("methodology_overlay")
    @classmethod
    def _safe_methodology_overlay(cls, value: str) -> str:
        return _validate_safe_relative_path(value, field_name="methodology_overlay")

    @field_validator("catalog_subgraph")
    @classmethod
    def _safe_catalog_subgraph(cls, value: str) -> str:
        return _validate_safe_relative_path(value, field_name="catalog_subgraph")

    @field_validator("domain_skill")
    @classmethod
    def _safe_domain_skill(cls, value: str) -> str:
        return _validate_safe_relative_path(value, field_name="domain_skill")

    @field_validator("governance_gate")
    @classmethod
    def _safe_governance_gate(cls, value: str) -> str:
        return _validate_safe_relative_path(value, field_name="governance_gate")


@implements("COM-3216")
class SpecPackValidationResult(BaseModel):
    """Structured outcome of validating a Spec-Pack bundle."""

    valid: bool
    errors: list[str] = Field(default_factory=list)
    pack_name: str
    version: str


@implements("COM-3216")
class SpecPackBundle(BaseModel):
    """Validated Spec-Pack manifest and its parsed four bundled components."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    manifest: SpecPackManifest
    pack_dir: Path
    methodology_overlay_path: Path
    methodology_overlay: dict[str, Any]
    catalog_subgraph_path: Path
    catalog_module: RequirementsModule
    domain_skill_path: Path
    skill_id: str
    skill: Skill
    governance_gate_path: Path
    governance_config: OrgGovernanceConfig


@implements("COM-3216")
class SpecPackInstallResult(BaseModel):
    """Summary of files installed by :func:`install_spec_pack`."""

    pack_name: str
    version: str
    project_path: str
    methodology_overlay_path: str
    catalog_module_path: str
    skill_id: str
    skill_path: str
    governance_gate_path: str
    installed_files: list[str] = Field(default_factory=list)


def _resolve_manifest_file(path: Path) -> tuple[Path, Path]:
    if path.is_dir():
        candidate = path / PACK_MANIFEST_FILENAME
        if candidate.is_file():
            return candidate, path
        raise FileNotFoundError(
            f"Spec-Pack manifest '{PACK_MANIFEST_FILENAME}' not found in directory: {path}"
        )
    if not path.is_file():
        raise FileNotFoundError(f"Spec-Pack manifest not found: {path}")
    return path, path.parent


def _resolve_within_pack(pack_dir: Path, relative: str) -> Path:
    resolved_dir = pack_dir.resolve()
    candidate = (resolved_dir / relative).resolve()
    try:
        candidate.relative_to(resolved_dir)
    except ValueError as exc:
        raise ValueError(
            f"Spec-Pack path '{relative}' escapes package directory '{pack_dir}'"
        ) from exc
    return candidate


@implements("COM-3216")
def load_spec_pack_manifest(path: str | Path) -> tuple[SpecPackManifest, Path]:
    """Load and schema-validate a ``pack.yaml`` manifest file or directory."""
    manifest_file, pack_dir = _resolve_manifest_file(Path(path))
    with open(manifest_file, encoding="utf-8") as fh:
        raw = yaml.load(fh, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

    if not isinstance(raw, dict):
        raise ValueError(f"Spec-Pack manifest must be a YAML mapping: {manifest_file}")

    if (
        "version" in raw
        and raw["version"] is not None
        and not isinstance(raw["version"], str)
    ):
        raw = dict(raw)
        raw["version"] = str(raw["version"])

    manifest = SpecPackManifest.model_validate(raw)
    return manifest, pack_dir


@implements("COM-3216")
def resolve_spec_pack_path(
    pack_source: str | Path,
    *,
    project_path: Path | None = None,
    catalog_dirs: Sequence[Path] | None = None,
) -> Path:
    """Resolve a Spec-Pack name or path to its manifest file or directory."""
    candidate = Path(pack_source)
    if candidate.exists():
        return candidate

    search_roots: list[Path] = []
    if catalog_dirs:
        search_roots.extend(Path(d) for d in catalog_dirs)
    if project_path is not None:
        search_roots.append(Path(project_path) / "packs")
    search_roots.append(data_path("spec_packs"))
    plugins_dir = Path(__file__).resolve().parents[2] / "plugins"
    if plugins_dir.is_dir():
        for pdir in sorted(plugins_dir.iterdir()):
            candidate_packs = pdir / "spec_packs"
            if candidate_packs.is_dir():
                search_roots.append(candidate_packs)

    name = str(pack_source).strip()
    for root in search_roots:
        pack_dir = root / name
        if (pack_dir / PACK_MANIFEST_FILENAME).is_file():
            return pack_dir
        pack_file = root / f"{name}.yaml"
        if pack_file.is_file():
            return pack_file

    raise FileNotFoundError(
        f"Spec-Pack '{pack_source}' not found in {[str(r) for r in search_roots]}"
    )


@implements("COM-3216")
def validate_spec_pack(
    path: str | Path,
    *,
    target_methodology: Methodology | Path | None = None,
) -> SpecPackBundle:
    """Validate a ``pack.yaml`` bundle and parse all four bundled artifacts."""
    manifest, pack_dir = load_spec_pack_manifest(path)
    errors: list[str] = []

    overlay_path: Path | None = None
    overlay_data: dict[str, Any] = {}
    try:
        overlay_path = _resolve_within_pack(pack_dir, manifest.methodology_overlay)
        if not overlay_path.is_file():
            errors.append(
                f"methodology_overlay file not found: {manifest.methodology_overlay}"
            )
        else:
            loaded = yaml.load(
                overlay_path.read_text(encoding="utf-8"),
                Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
            )
            if not isinstance(loaded, dict) or not loaded:
                errors.append(
                    f"methodology_overlay '{manifest.methodology_overlay}' must be a non-empty YAML mapping"
                )
            else:
                overlay_data = loaded
    except Exception as exc:
        errors.append(f"methodology_overlay error: {exc}")

    catalog_path: Path | None = None
    catalog_module: RequirementsModule | None = None
    try:
        catalog_path = _resolve_within_pack(pack_dir, manifest.catalog_subgraph)
        if not catalog_path.is_file():
            errors.append(
                f"catalog_subgraph file not found: {manifest.catalog_subgraph}"
            )
        else:
            catalog_module = load_requirements_module(
                catalog_path,
                target_methodology=target_methodology,
            )
    except (RequirementsModuleValidationError, ValueError, FileNotFoundError) as exc:
        errors.append(f"catalog_subgraph error: {exc}")

    skill_path: Path | None = None
    skill: Skill | None = None
    skill_id = ""
    try:
        skill_path = _resolve_within_pack(pack_dir, manifest.domain_skill)
        if not skill_path.is_file():
            errors.append(f"domain_skill file not found: {manifest.domain_skill}")
        else:
            skill = parse_skill_md(skill_path.read_text(encoding="utf-8"))
            if not skill.name.strip():
                errors.append(
                    f"domain_skill '{manifest.domain_skill}' must declare a non-empty name"
                )
            if not skill.prompt.strip():
                errors.append(
                    f"domain_skill '{manifest.domain_skill}' must have a non-empty markdown body"
                )
            skill_id = skill.name.strip()
    except Exception as exc:
        errors.append(f"domain_skill error: {exc}")

    governance_path: Path | None = None
    governance_config: OrgGovernanceConfig | None = None
    try:
        governance_path = _resolve_within_pack(pack_dir, manifest.governance_gate)
        if not governance_path.is_file():
            errors.append(f"governance_gate file not found: {manifest.governance_gate}")
        else:
            governance_config = load_org_governance(
                governance_path.read_text(encoding="utf-8")
            )
    except Exception as exc:
        errors.append(f"governance_gate error: {exc}")

    if (
        errors
        or overlay_path is None
        or catalog_path is None
        or catalog_module is None
        or skill_path is None
        or skill is None
        or governance_path is None
        or governance_config is None
    ):
        raise SpecPackValidationError(errors)

    return SpecPackBundle(
        manifest=manifest,
        pack_dir=pack_dir.resolve(),
        methodology_overlay_path=overlay_path,
        methodology_overlay=overlay_data,
        catalog_subgraph_path=catalog_path,
        catalog_module=catalog_module,
        domain_skill_path=skill_path,
        skill_id=skill_id,
        skill=skill,
        governance_gate_path=governance_path,
        governance_config=governance_config,
    )


@implements("COM-3216", "MOD-005")
def install_spec_pack(
    pack_source: str | Path,
    project_path: str | Path,
    *,
    catalog_dirs: Sequence[Path] | None = None,
    target_methodology: Methodology | Path | None = None,
) -> SpecPackInstallResult:
    """Validate a Spec-Pack bundle and install all four parts into ``project_path``."""
    target = Path(project_path).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Target project directory not found: {target}")

    resolved_pack = resolve_spec_pack_path(
        pack_source,
        project_path=target,
        catalog_dirs=catalog_dirs,
    )

    effective_methodology = target_methodology
    if effective_methodology is None:
        candidate_methodology = target / "methodology.yaml"
        if candidate_methodology.is_file():
            effective_methodology = candidate_methodology

    bundle = validate_spec_pack(
        resolved_pack,
        target_methodology=effective_methodology,
    )

    pack_name = bundle.manifest.name
    module_dest_dir = target / "modules" / pack_name
    module_dest_dir.mkdir(parents=True, exist_ok=True)

    overlay_dest = module_dest_dir / "methodology.yaml"
    shutil.copy2(bundle.methodology_overlay_path, overlay_dest)

    catalog_dest = module_dest_dir / "module.yaml"
    shutil.copy2(bundle.catalog_subgraph_path, catalog_dest)

    installed_files = [str(overlay_dest), str(catalog_dest)]

    catalog_base_dir = bundle.catalog_subgraph_path.parent
    for ref in bundle.catalog_module.reference_code:
        if ref.content is not None:
            continue
        src_ref = (catalog_base_dir / ref.path).resolve()
        if src_ref.is_file():
            dst_ref = module_dest_dir / ref.path
            dst_ref.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_ref, dst_ref)
            installed_files.append(str(dst_ref))

    skill_dest_dir = target / "skills" / bundle.skill_id
    skill_dest_dir.mkdir(parents=True, exist_ok=True)
    skill_dest = skill_dest_dir / "SKILL.md"
    shutil.copy2(bundle.domain_skill_path, skill_dest)
    installed_files.append(str(skill_dest))

    governance_dest_dir = target / "governance"
    governance_dest_dir.mkdir(parents=True, exist_ok=True)
    governance_dest = governance_dest_dir / f"{pack_name}.yaml"
    shutil.copy2(bundle.governance_gate_path, governance_dest)
    installed_files.append(str(governance_dest))

    return SpecPackInstallResult(
        pack_name=pack_name,
        version=bundle.manifest.version,
        project_path=str(target),
        methodology_overlay_path=str(overlay_dest),
        catalog_module_path=str(catalog_dest),
        skill_id=bundle.skill_id,
        skill_path=str(skill_dest),
        governance_gate_path=str(governance_dest),
        installed_files=installed_files,
    )
