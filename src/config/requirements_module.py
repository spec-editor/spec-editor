"""Versioned requirements module package format bound to methodology and modification."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.config.methodology import Methodology

implements_module("COM-3079", "WID-168")

_MANIFEST_FILENAMES: tuple[str, ...] = ("module.yaml", "requirements_module.yaml")


@implements("COM-3079")
class RequirementsModuleValidationError(ValueError):
    """Raised when a requirements module fails validation against a target methodology."""

    def __init__(self, errors: list[str] | tuple[str, ...]):
        self.errors: tuple[str, ...] = tuple(errors)
        message = "Requirements module validation failed: " + "; ".join(self.errors)
        super().__init__(message)


@implements("COM-3079")
class RequirementsModuleElement(BaseModel):
    """Single model element shipped inside a requirements module package."""

    id: str
    aspect: str
    element_type: str
    title: str
    content: str = ""
    parent: str | None = None
    relationships: dict[str, list[str]] = Field(default_factory=dict)
    acceptance: list[dict[str, Any]] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("id", "aspect", "element_type", "title")
    @classmethod
    def _non_empty_str(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string")
        return stripped


@implements("COM-3079")
class RequirementsModuleReferenceCode(BaseModel):
    """Reference code artifact shipped alongside a module's model elements."""

    path: str
    language: str = ""
    content: str | None = None
    description: str = ""

    @field_validator("path")
    @classmethod
    def _safe_relative_path(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Reference code path must be non-empty")
        posix = PurePosixPath(stripped)
        if posix.is_absolute() or ".." in posix.parts:
            raise ValueError(
                f"Reference code path '{stripped}' must be a safe relative path"
            )
        return stripped


@implements("COM-3079", "WID-168")
class RequirementsModule(BaseModel):
    """Versioned requirements module package bound to one methodology and modification."""

    id: str
    name: str
    version: str
    methodology: str
    methodology_modification: int = Field(ge=1)
    description: str = ""
    author: str = ""
    price_usd: float = Field(default=0.0, ge=0.0)
    rating: float = Field(default=0.0, ge=0.0, le=5.0)
    tags: list[str] = Field(default_factory=list)
    elements: list[RequirementsModuleElement] = Field(min_length=1)
    reference_code: list[RequirementsModuleReferenceCode] = Field(min_length=1)

    @field_validator("id", "name", "version", "methodology")
    @classmethod
    def _non_empty_metadata(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string")
        return stripped

    @field_validator("methodology_modification", mode="before")
    @classmethod
    def _reject_bool_modification(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("methodology_modification must be a positive integer")
        return value

    @field_validator("rating", mode="before")
    @classmethod
    def _normalize_rating(cls, value: Any) -> Any:
        if value is None:
            return 0.0
        if isinstance(value, bool):
            raise ValueError("rating must be a number between 0 and 5")
        return value

    @model_validator(mode="after")
    def _check_unique_entries(self) -> RequirementsModule:
        elem_ids = [el.id for el in self.elements]
        dup_ids = sorted({eid for eid in elem_ids if elem_ids.count(eid) > 1})
        if dup_ids:
            raise ValueError(
                f"Duplicate element id(s) in module '{self.id}': {dup_ids}"
            )

        code_paths = [ref.path for ref in self.reference_code]
        dup_paths = sorted({p for p in code_paths if code_paths.count(p) > 1})
        if dup_paths:
            raise ValueError(
                f"Duplicate reference_code path(s) in module '{self.id}': {dup_paths}"
            )
        return self


@implements("COM-3079")
class RequirementsModuleValidationResult(BaseModel):
    """Structured result of validating a requirements module against a methodology."""

    valid: bool
    errors: list[str] = Field(default_factory=list)
    methodology_name: str
    methodology_modification: int


def _resolve_manifest_path(path: Path) -> tuple[Path, Path]:
    """Return ``(manifest_file, package_dir)`` for a module file or directory."""
    if path.is_dir():
        for filename in _MANIFEST_FILENAMES:
            candidate = path / filename
            if candidate.is_file():
                return candidate, path
        raise FileNotFoundError(
            f"Requirements module manifest not found in directory: {path}"
        )
    if not path.is_file():
        raise FileNotFoundError(f"Requirements module file not found: {path}")
    return path, path.parent


@implements("COM-3079", "COM-3079.validate_requirements_module")
def validate_requirements_module(
    module: RequirementsModule,
    target_methodology: Methodology,
    *,
    package_dir: Path | None = None,
) -> RequirementsModuleValidationResult:
    """Validate that a requirements module matches the target methodology and modification.

    Checks:
    1. Declared ``methodology`` matches ``target_methodology.name``.
    2. Declared ``methodology_modification`` matches ``target_methodology.modification``.
    3. Every element's aspect, element type, and outgoing relationship types exist in
       ``target_methodology``.
    4. Every reference code entry has inline content or an existing file under ``package_dir``.
    """
    errors: list[str] = []

    if module.methodology != target_methodology.name:
        errors.append(
            f"Module '{module.id}' declares methodology '{module.methodology}', "
            f"but target project uses '{target_methodology.name}'"
        )

    if module.methodology_modification != target_methodology.modification:
        errors.append(
            f"Module '{module.id}' declares methodology_modification "
            f"{module.methodology_modification}, but target project uses "
            f"modification {target_methodology.modification}"
        )

    aspect_map = {aspect.name: aspect for aspect in target_methodology.aspects}
    rel_map: dict[str, list[str]] = {}
    for aspect in target_methodology.aspects:
        for rel in aspect.relationship_types:
            existing = rel_map.setdefault(rel.name, [])
            for src_aspect in rel.source_aspects:
                if src_aspect not in existing:
                    existing.append(src_aspect)

    for elem in module.elements:
        aspect_def = aspect_map.get(elem.aspect)
        if aspect_def is None:
            errors.append(
                f"Element '{elem.id}' references unknown aspect '{elem.aspect}' "
                f"for methodology '{target_methodology.name}' "
                f"(modification {target_methodology.modification})"
            )
            continue
        known_types = {et.name for et in aspect_def.element_types}
        if elem.element_type not in known_types:
            errors.append(
                f"Element '{elem.id}' references unknown element_type "
                f"'{elem.element_type}' in aspect '{elem.aspect}'"
            )
        for rel_name in elem.relationships:
            if rel_name not in rel_map:
                errors.append(
                    f"Element '{elem.id}' uses unknown relationship type "
                    f"'{rel_name}' for methodology '{target_methodology.name}' "
                    f"(modification {target_methodology.modification})"
                )
            elif rel_map[rel_name] and elem.aspect not in rel_map[rel_name]:
                errors.append(
                    f"Element '{elem.id}' in aspect '{elem.aspect}' cannot originate "
                    f"relationship '{rel_name}' (allowed source aspects: "
                    f"{sorted(rel_map[rel_name])})"
                )

    for ref in module.reference_code:
        if ref.content is None:
            if package_dir is None:
                errors.append(
                    f"Reference code '{ref.path}' has no inline content and no "
                    "package directory was provided"
                )
            else:
                file_path = package_dir / ref.path
                if not file_path.is_file():
                    errors.append(
                        f"Reference code file '{ref.path}' not found in '{package_dir}'"
                    )

    return RequirementsModuleValidationResult(
        valid=not errors,
        errors=errors,
        methodology_name=target_methodology.name,
        methodology_modification=target_methodology.modification,
    )


@implements("COM-3079", "COM-3079.load_requirements_module")
def load_requirements_module(
    path: Path,
    target_methodology: Methodology | Path | None = None,
) -> RequirementsModule:
    """Load a versioned requirements module package and validate it against a methodology.

    Args:
        path: Path to a module manifest YAML file or a package directory containing
            ``module.yaml`` / ``requirements_module.yaml``.
        target_methodology: Optional target :class:`Methodology` (or path to its YAML)
            to validate compatibility against before returning the module.

    Raises:
        FileNotFoundError: Manifest or methodology file not found.
        ValueError / RequirementsModuleValidationError: Schema error or methodology /
            modification mismatch.
    """
    manifest_path, package_dir = _resolve_manifest_path(Path(path))

    with open(manifest_path, encoding="utf-8") as f:
        data = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

    if not isinstance(data, dict):
        raise ValueError(
            f"Requirements module manifest must be a YAML mapping: {manifest_path}"
        )

    if (
        "version" in data
        and data["version"] is not None
        and not isinstance(data["version"], str)
    ):
        data = dict(data)
        data["version"] = str(data["version"])

    module = RequirementsModule.model_validate(data)

    if target_methodology is not None:
        if isinstance(target_methodology, Path):
            from src.config.methodology import load_methodology

            methodology = load_methodology(target_methodology)
        else:
            methodology = target_methodology

        result = validate_requirements_module(
            module,
            methodology,
            package_dir=package_dir,
        )
        if not result.valid:
            raise RequirementsModuleValidationError(result.errors)

    for ref in module.reference_code:
        if ref.content is None:
            file_path = package_dir / ref.path
            if not file_path.is_file():
                raise RequirementsModuleValidationError(
                    [f"Reference code file '{ref.path}' not found in '{package_dir}'"]
                )
            ref.content = file_path.read_text(encoding="utf-8")

    return module
