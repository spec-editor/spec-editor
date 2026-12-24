"""Installable Spec-Pack manifest schema, validation, and installation."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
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
INSTALLED_PACKS_FILENAME = "installed.json"

__all__ = [
    "INSTALLED_PACKS_FILENAME",
    "PACK_MANIFEST_FILENAME",
    "InstalledSpecPackRecord",
    "SpecPackBundle",
    "SpecPackConflictError",
    "SpecPackInstallResult",
    "SpecPackManifest",
    "SpecPackRemoveResult",
    "SpecPackValidationError",
    "SpecPackValidationResult",
    "check_spec_pack_conflicts",
    "compute_spec_pack_checksum",
    "install_remote_spec_pack",
    "install_spec_pack",
    "install_spec_pack_from_registry",
    "list_installed_spec_packs",
    "list_spec_packs",
    "load_spec_pack_manifest",
    "remove_spec_pack",
    "resolve_spec_pack_path",
    "validate_spec_pack",
    "verify_spec_pack_checksum",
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


@implements("COM-3225", "MOD-005")
class SpecPackConflictError(ValueError):
    """Raised when removing a Spec-Pack conflicts with another installed pack."""

    def __init__(self, pack_name: str, conflicts: list[str] | tuple[str, ...]):
        self.pack_name = pack_name
        self.conflicts: tuple[str, ...] = tuple(conflicts)
        message = (
            f"Cannot remove Spec-Pack '{pack_name}' due to conflicts: "
            + "; ".join(self.conflicts)
        )
        super().__init__(message)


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


@implements("COM-3225", "MOD-005")
class InstalledSpecPackRecord(BaseModel):
    """Metadata record for a Spec-Pack installed into a project."""

    pack_name: str
    version: str
    source: str
    project_path: str
    active_binding: bool = True
    methodology_overlay_path: str
    catalog_module_path: str
    skill_id: str
    skill_path: str
    governance_gate_path: str
    installed_files: list[str] = Field(default_factory=list)
    installed_at: str = ""
    checksum_sha256: str | None = None
    registry_url: str | None = None


@implements("COM-3225", "MOD-005")
class SpecPackRemoveResult(BaseModel):
    """Summary of files and bindings removed by :func:`remove_spec_pack`."""

    pack_name: str
    version: str
    project_path: str
    removed_files: list[str] = Field(default_factory=list)
    removed_dirs: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


def _installed_registry_path(project_path: Path) -> Path:
    return project_path.resolve() / "packs" / INSTALLED_PACKS_FILENAME


def _load_installed_registry(project_path: Path) -> dict[str, InstalledSpecPackRecord]:
    reg_path = _installed_registry_path(project_path)
    if not reg_path.is_file():
        return {}
    raw = json.loads(reg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Installed Spec-Pack registry must be a JSON object: {reg_path}")
    return {
        name: InstalledSpecPackRecord.model_validate(entry)
        for name, entry in raw.items()
    }


def _save_installed_registry(
    project_path: Path,
    records: dict[str, InstalledSpecPackRecord],
) -> None:
    reg_path = _installed_registry_path(project_path)
    if not records:
        if reg_path.is_file():
            reg_path.unlink()
        if reg_path.parent.is_dir() and not any(reg_path.parent.iterdir()):
            reg_path.parent.rmdir()
        return
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {name: records[name].model_dump() for name in sorted(records)}
    reg_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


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


@implements("COM-3228", "MOD-005")
def compute_spec_pack_checksum(pack_dir: str | Path) -> str:
    """Compute a deterministic SHA-256 digest over all files in a Spec-Pack directory."""
    resolved = Path(pack_dir).resolve()
    if not resolved.is_dir():
        raise SpecPackValidationError(
            [f"Spec-Pack directory not found for checksum verification: {resolved}"]
        )
    hasher = hashlib.sha256()
    for file_path in sorted(p for p in resolved.rglob("*") if p.is_file()):
        rel = file_path.relative_to(resolved).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(file_path.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


@implements("COM-3228", "MOD-005")
def verify_spec_pack_checksum(pack_dir: Path, expected_checksum: str) -> None:
    """Verify manifest schema and SHA-256 checksum integrity of a Spec-Pack directory."""
    resolved = Path(pack_dir).resolve()
    if not resolved.is_dir():
        raise SpecPackValidationError(
            [f"Spec-Pack directory not found for checksum verification: {resolved}"]
        )
    expected_norm = expected_checksum.strip().lower()
    if not expected_norm:
        raise SpecPackValidationError(
            [f"Expected checksum for Spec-Pack '{resolved.name}' must be non-empty"]
        )

    pack_name = resolved.name
    try:
        manifest, _ = load_spec_pack_manifest(resolved)
        pack_name = manifest.name
    except Exception as exc:
        raise SpecPackValidationError(
            [f"Invalid Spec-Pack manifest schema in '{resolved}': {exc}"]
        ) from exc

    actual = compute_spec_pack_checksum(resolved)
    if actual.lower() != expected_norm:
        raise SpecPackValidationError(
            [
                f"Checksum mismatch for Spec-Pack '{pack_name}': "
                f"expected {expected_norm}, got {actual}"
            ]
        )


@implements("COM-3228", "MOD-005")
def check_spec_pack_conflicts(bundle: SpecPackBundle, project_path: Path) -> None:
    """Reject duplicate pack names or colliding target paths owned by another installed pack."""
    target = Path(project_path).resolve()
    records = _load_installed_registry(target)
    pack_name = bundle.manifest.name
    conflicts: list[str] = []

    if pack_name in records:
        existing = records[pack_name]
        conflicts.append(
            f"Spec-Pack '{pack_name}' v{existing.version} is already installed in {target}"
        )

    proposed_paths = {
        (target / "modules" / pack_name / "methodology.yaml").resolve(),
        (target / "modules" / pack_name / "module.yaml").resolve(),
        (target / "skills" / bundle.skill_id / "SKILL.md").resolve(),
        (target / "governance" / f"{pack_name}.yaml").resolve(),
    }
    for other_name, other_rec in sorted(records.items()):
        if other_name == pack_name:
            continue
        other_paths = {Path(p).resolve() for p in other_rec.installed_files}
        for shared_path in sorted(proposed_paths & other_paths):
            conflicts.append(
                f"Target path '{shared_path}' for Spec-Pack '{pack_name}' "
                f"conflicts with installed pack '{other_name}'"
            )

    if conflicts:
        raise SpecPackValidationError(conflicts)


@implements("COM-3216", "COM-3228", "MOD-005")
def validate_spec_pack(
    path: str | Path,
    *,
    target_methodology: Methodology | Path | None = None,
    expected_checksum: str | None = None,
) -> SpecPackBundle:
    """Validate a ``pack.yaml`` bundle and parse all four bundled artifacts."""
    manifest, pack_dir = load_spec_pack_manifest(path)
    if expected_checksum is not None:
        verify_spec_pack_checksum(pack_dir, expected_checksum)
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


@implements("COM-3216", "COM-3225", "COM-3227", "COM-3228", "MOD-005")
def install_spec_pack(
    pack_source: str | Path,
    project_path: str | Path,
    *,
    catalog_dirs: Sequence[Path] | None = None,
    target_methodology: Methodology | Path | None = None,
    allow_conflicts: bool = False,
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
    if not allow_conflicts:
        check_spec_pack_conflicts(bundle, target)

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

    records = _load_installed_registry(target)
    records[pack_name] = InstalledSpecPackRecord(
        pack_name=pack_name,
        version=bundle.manifest.version,
        source=str(pack_source),
        project_path=str(target),
        active_binding=True,
        methodology_overlay_path=str(overlay_dest),
        catalog_module_path=str(catalog_dest),
        skill_id=bundle.skill_id,
        skill_path=str(skill_dest),
        governance_gate_path=str(governance_dest),
        installed_files=installed_files,
        installed_at=datetime.now(UTC).isoformat(),
    )
    _save_installed_registry(target, records)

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


@implements("COM-3225", "MOD-005")
def list_spec_packs(project_path: str | Path) -> list[InstalledSpecPackRecord]:
    """List Spec-Packs installed in ``project_path`` with version, source, and binding."""
    target = Path(project_path).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Target project directory not found: {target}")
    records = _load_installed_registry(target)
    return [records[name] for name in sorted(records)]


@implements("COM-3227", "MOD-005")
def list_installed_spec_packs(project_path: str | Path) -> list[dict[str, Any]]:
    """List installed Spec-Packs in ``project_path`` as plain metadata dictionaries."""
    return [record.model_dump() for record in list_spec_packs(project_path)]


@implements("COM-3225", "COM-3227", "MOD-005")
def remove_spec_pack(
    pack_name: str,
    project_path: str | Path,
    *,
    force: bool = False,
) -> SpecPackRemoveResult:
    """Cleanly uninstall a named Spec-Pack after running a conflict check."""
    target = Path(project_path).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Target project directory not found: {target}")

    records = _load_installed_registry(target)
    if pack_name not in records:
        raise FileNotFoundError(
            f"Spec-Pack '{pack_name}' is not installed in {target}"
        )

    record = records[pack_name]
    owned_paths = {Path(p).resolve() for p in record.installed_files}
    other_owned_paths: set[Path] = set()
    conflicts: list[str] = []

    for other_name, other_rec in sorted(records.items()):
        if other_name == pack_name:
            continue
        other_paths = {Path(p).resolve() for p in other_rec.installed_files}
        other_owned_paths.update(other_paths)
        shared = sorted(owned_paths & other_paths)
        for shared_path in shared:
            conflicts.append(
                f"File '{shared_path}' is also owned by installed pack '{other_name}'"
            )

    if conflicts and not force:
        raise SpecPackConflictError(pack_name, conflicts)

    removed_files: list[str] = []
    candidate_dirs: set[Path] = set()
    for raw_path in record.installed_files:
        file_path = Path(raw_path).resolve()
        try:
            file_path.relative_to(target)
        except ValueError:
            continue
        if file_path in other_owned_paths:
            continue
        if file_path.is_file() or file_path.is_symlink():
            file_path.unlink()
            removed_files.append(str(file_path))
            parent = file_path.parent
            while parent != target:
                candidate_dirs.add(parent)
                parent = parent.parent

    for extra_dir in (
        target / "modules" / pack_name,
        target / "skills" / record.skill_id,
        target / "modules",
        target / "skills",
        target / "governance",
    ):
        try:
            extra_dir.resolve().relative_to(target)
        except ValueError:
            continue
        candidate_dirs.add(extra_dir.resolve())

    removed_dirs: list[str] = []
    for d in sorted(candidate_dirs, key=lambda p: len(p.parts), reverse=True):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            removed_dirs.append(str(d))

    del records[pack_name]
    _save_installed_registry(target, records)

    return SpecPackRemoveResult(
        pack_name=pack_name,
        version=record.version,
        project_path=str(target),
        removed_files=removed_files,
        removed_dirs=removed_dirs,
        conflicts=conflicts,
    )


def _fetch_bytes(url: str) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("http", "https", "file"):
        with urllib.request.urlopen(url) as resp:  # noqa: S310
            return resp.read()
    local_path = Path(url)
    if local_path.is_file():
        return local_path.read_bytes()
    raise ValueError(f"Unsupported or unreadable registry URL: {url}")


def _extract_tar_safely(archive_bytes: bytes, dest_dir: Path) -> Path:
    dest_resolved = dest_dir.resolve()
    try:
        tf = tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:*")
    except tarfile.TarError as exc:
        raise ValueError(f"Failed to read Spec-Pack archive: {exc}") from exc

    with tf:
        members = tf.getmembers()
        for member in members:
            member_path = PurePosixPath(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise ValueError(
                    f"Unsafe path in Spec-Pack archive: '{member.name}'"
                )
            if member.issym() or member.islnk():
                raise ValueError(
                    f"Links are not permitted in Spec-Pack archive: '{member.name}'"
                )
            target_path = (dest_resolved / member.name).resolve()
            try:
                target_path.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(
                    f"Archive member escapes destination directory: '{member.name}'"
                ) from exc
        tf.extractall(path=dest_resolved, members=members)

    if (dest_resolved / PACK_MANIFEST_FILENAME).is_file():
        return dest_resolved
    subdirs = [p for p in dest_resolved.iterdir() if p.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / PACK_MANIFEST_FILENAME).is_file():
        return subdirs[0]
    raise ValueError(
        f"Spec-Pack archive does not contain a '{PACK_MANIFEST_FILENAME}' manifest"
    )


@implements("COM-3226", "COM-3227", "MOD-005")
def install_remote_spec_pack(
    pack_name: str,
    project_path: str | Path,
    *,
    registry_url: str | None = None,
    version: str | None = None,
    pack_store_dir: Path | None = None,
    target_methodology: Methodology | Path | None = None,
) -> SpecPackInstallResult:
    """Fetch, verify checksum/version, validate, and install a Spec-Pack from a registry."""
    target = Path(project_path).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Target project directory not found: {target}")

    effective_registry = (
        registry_url or os.environ.get("SPEC_EDITOR_PACK_REGISTRY") or ""
    ).strip()
    if not effective_registry:
        raise ValueError(
            "No Spec-Pack registry URL configured. "
            "Pass registry_url or set SPEC_EDITOR_PACK_REGISTRY."
        )

    if effective_registry.endswith(".json"):
        index_url = effective_registry
    else:
        index_url = f"{effective_registry.rstrip('/')}/index.json"

    raw_index = _fetch_bytes(index_url)
    try:
        index_data = json.loads(raw_index.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed Spec-Pack registry index: {exc}") from exc

    if not isinstance(index_data, dict) or not isinstance(
        index_data.get("packs"), dict
    ):
        raise ValueError(
            "Malformed Spec-Pack registry index: missing 'packs' mapping"
        )

    versions_map = index_data["packs"].get(pack_name)
    if not isinstance(versions_map, dict) or not versions_map:
        raise FileNotFoundError(
            f"Spec-Pack '{pack_name}' not found in registry '{effective_registry}'"
        )

    if version is not None:
        selected_version = version
        if selected_version not in versions_map:
            raise FileNotFoundError(
                f"Spec-Pack '{pack_name}' version '{selected_version}' "
                f"not found in registry '{effective_registry}'"
            )
    else:
        selected_version = sorted(versions_map.keys())[-1]

    entry = versions_map[selected_version]
    if not isinstance(entry, dict):
        raise ValueError(
            f"Malformed registry entry for Spec-Pack '{pack_name}' v{selected_version}"
        )

    archive_ref = entry.get("url")
    expected_sha256 = entry.get("sha256")
    if not isinstance(archive_ref, str) or not archive_ref.strip():
        raise ValueError(
            f"Malformed registry entry for '{pack_name}' v{selected_version}: missing 'url'"
        )
    if not isinstance(expected_sha256, str) or not expected_sha256.strip():
        raise ValueError(
            f"Malformed registry entry for '{pack_name}' v{selected_version}: missing 'sha256'"
        )

    archive_url = urllib.parse.urljoin(index_url, archive_ref.strip())
    archive_bytes = _fetch_bytes(archive_url)
    actual_sha256 = hashlib.sha256(archive_bytes).hexdigest()
    if actual_sha256.lower() != expected_sha256.strip().lower():
        raise SpecPackValidationError(
            [
                f"Checksum mismatch for Spec-Pack '{pack_name}' v{selected_version}: "
                f"expected {expected_sha256.strip()}, got {actual_sha256}"
            ]
        )

    effective_methodology: Methodology | Path | None = target_methodology
    if effective_methodology is None:
        candidate_methodology = target / "methodology.yaml"
        if candidate_methodology.is_file():
            effective_methodology = candidate_methodology

    with tempfile.TemporaryDirectory(prefix="spec-pack-") as tmp_dir:
        extracted_dir = _extract_tar_safely(archive_bytes, Path(tmp_dir))
        manifest, _ = load_spec_pack_manifest(extracted_dir)
        if manifest.version != selected_version:
            raise ValueError(
                f"Version mismatch for Spec-Pack '{pack_name}': "
                f"registry lists '{selected_version}', manifest declares '{manifest.version}'"
            )
        if manifest.name != pack_name:
            raise ValueError(
                f"Pack name mismatch: requested '{pack_name}', "
                f"manifest declares '{manifest.name}'"
            )

        validate_spec_pack(extracted_dir, target_methodology=effective_methodology)

        install_source = extracted_dir
        if pack_store_dir is not None:
            store_root = Path(pack_store_dir).resolve()
            store_root.mkdir(parents=True, exist_ok=True)
            stored_dir = store_root / f"{pack_name}-{selected_version}"
            if stored_dir.exists():
                shutil.rmtree(stored_dir)
            shutil.copytree(extracted_dir, stored_dir)
            install_source = stored_dir

        result = install_spec_pack(
            install_source,
            target,
            target_methodology=effective_methodology,
        )

    records = _load_installed_registry(target)
    if result.pack_name in records:
        records[result.pack_name] = records[result.pack_name].model_copy(
            update={
                "source": f"registry:{effective_registry}",
                "registry_url": effective_registry,
                "checksum_sha256": actual_sha256,
            }
        )
        _save_installed_registry(target, records)

    return result


@implements("COM-3227", "MOD-005")
def install_spec_pack_from_registry(
    pack_name: str,
    project_path: str | Path,
    *,
    registry_url: str,
    target_methodology: Methodology | Path | None = None,
) -> SpecPackInstallResult:
    """Install a Spec-Pack from a remote registry into ``project_path``."""
    return install_remote_spec_pack(
        pack_name,
        project_path,
        registry_url=registry_url,
        target_methodology=target_methodology,
    )
