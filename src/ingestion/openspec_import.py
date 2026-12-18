"""Import OpenSpec capability specs and pending changes into model elements."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, Provenance, RelationshipEntry
from src.tracing import implements, implements_module

implements_module("COM-3103", "COM-3104")

_PURPOSE_HEADING_RE = re.compile(r"^##\s+Purpose\s*$", re.IGNORECASE)
_H2_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_REQ_HEADING_RE = re.compile(r"^###\s+Requirement:\s*(.+?)\s*$")
_H3_HEADING_RE = re.compile(r"^###\s+(.+?)\s*$")
_SCENARIO_HEADING_RE = re.compile(r"^####\s+Scenario:\s*(.+?)\s*$")
_H4_HEADING_RE = re.compile(r"^####\s+(.+?)\s*$")
_DELTA_HEADING_RE = re.compile(
    r"^##\s+(ADDED|MODIFIED|REMOVED)\s+Requirements\s*$", re.IGNORECASE
)
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass
class OpenSpecScenario:
    """One ``#### Scenario: <name>`` block inside a requirement."""

    name: str
    text: str
    line: int


@dataclass
class OpenSpecRequirement:
    """One ``### Requirement: <name>`` block inside a capability spec."""

    capability: str
    name: str
    text: str
    line: int
    scenarios: list[OpenSpecScenario] = field(default_factory=list)


@dataclass
class OpenSpecCapability:
    """One ``openspec/specs/<capability>/spec.md`` file."""

    name: str
    purpose: str
    purpose_line: int
    spec_path: Path
    requirements: list[OpenSpecRequirement] = field(default_factory=list)


@dataclass
class OpenSpecImportReport:
    """Summary of one ``import_openspec`` call."""

    capabilities_read: int = 0
    requirements_read: int = 0
    scenarios_read: int = 0
    created: list[str] = field(default_factory=list)
    created_capabilities: list[str] = field(default_factory=list)
    created_requirements: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    unchanged_capabilities: list[str] = field(default_factory=list)
    disappeared: list[str] = field(default_factory=list)
    change_sources: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    would_create: list[str] = field(default_factory=list)
    imported_by_key: dict[tuple[str, str], str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report for structured CLI ``--json`` output."""
        return {
            "capabilities_read": self.capabilities_read,
            "requirements_read": self.requirements_read,
            "scenarios_read": self.scenarios_read,
            "created": list(self.created),
            "created_capabilities": list(self.created_capabilities),
            "created_requirements": list(self.created_requirements),
            "updated": list(self.updated),
            "unchanged": list(self.unchanged),
            "unchanged_capabilities": list(self.unchanged_capabilities),
            "disappeared": list(self.disappeared),
            "change_sources": list(self.change_sources),
            "skipped": list(self.skipped),
            "would_create": list(self.would_create),
        }


def _relative_origin_path(path: Path, openspec_dir: Path) -> str:
    """Render ``path`` relative to ``openspec_dir.parent`` using POSIX slashes."""
    try:
        return path.relative_to(openspec_dir.parent).as_posix()
    except ValueError:
        return path.as_posix()


def _capability_symbol(capability: str) -> str:
    return f"openspec:capability:{capability}"


def _requirement_symbol(capability: str, req_name: str) -> str:
    return f"openspec:requirement:{capability}:{req_name}"


def _change_symbol(change_name: str) -> str:
    return f"openspec:change:{change_name}"


def _parse_capability_spec(capability: str, spec_path: Path) -> OpenSpecCapability:
    """Parse ``openspec/specs/<capability>/spec.md`` into structured blocks."""
    raw = spec_path.read_text(encoding="utf-8")
    lines = raw.splitlines()

    purpose_lines: list[str] = []
    purpose_line = 1
    in_purpose = False
    in_fence = False

    requirements: list[OpenSpecRequirement] = []
    current_req: OpenSpecRequirement | None = None
    current_req_lines: list[str] = []
    current_scenario: OpenSpecScenario | None = None
    current_scenario_lines: list[str] = []

    def _flush_scenario() -> None:
        nonlocal current_scenario, current_scenario_lines
        if current_scenario is not None and current_req is not None:
            current_scenario.text = "\n".join(current_scenario_lines).strip()
            current_req.scenarios.append(current_scenario)
        current_scenario = None
        current_scenario_lines = []

    def _flush_requirement() -> None:
        nonlocal current_req, current_req_lines
        _flush_scenario()
        if current_req is not None:
            current_req.text = "\n".join(current_req_lines).strip()
            requirements.append(current_req)
        current_req = None
        current_req_lines = []

    for line_no, line in enumerate(lines, start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            if current_scenario is not None:
                current_scenario_lines.append(line)
            elif current_req is not None:
                current_req_lines.append(line)
            elif in_purpose:
                purpose_lines.append(line)
            continue

        if not in_fence:
            if _PURPOSE_HEADING_RE.match(line):
                _flush_requirement()
                in_purpose = True
                purpose_line = line_no
                continue

            req_match = _REQ_HEADING_RE.match(line)
            if req_match:
                in_purpose = False
                _flush_requirement()
                current_req = OpenSpecRequirement(
                    capability=capability,
                    name=req_match.group(1).strip(),
                    text="",
                    line=line_no,
                )
                continue

            scen_match = _SCENARIO_HEADING_RE.match(line)
            if scen_match and current_req is not None:
                _flush_scenario()
                current_scenario = OpenSpecScenario(
                    name=scen_match.group(1).strip(),
                    text="",
                    line=line_no,
                )
                continue

            if _H2_HEADING_RE.match(line):
                in_purpose = False
                _flush_requirement()
                continue

            if _H3_HEADING_RE.match(line):
                in_purpose = False
                _flush_requirement()
                continue

            if _H4_HEADING_RE.match(line) and current_req is not None:
                _flush_scenario()
                continue

        if current_scenario is not None:
            current_scenario_lines.append(line)
        elif current_req is not None:
            current_req_lines.append(line)
        elif in_purpose:
            purpose_lines.append(line)

    _flush_requirement()

    return OpenSpecCapability(
        name=capability,
        purpose="\n".join(purpose_lines).strip(),
        purpose_line=purpose_line,
        spec_path=spec_path,
        requirements=requirements,
    )


def _build_criteria(
    req: OpenSpecRequirement, rel_spec_path: str
) -> list[dict[str, Any]]:
    criteria: list[dict[str, Any]] = []
    for idx, scenario in enumerate(req.scenarios, start=1):
        criteria.append(
            {
                "id": f"AC-{idx}",
                "title": scenario.name,
                "expected": scenario.text or scenario.name,
                "source": f"{rel_spec_path}:{scenario.line}",
            }
        )
    return criteria


def _normalized_criteria(raw: Any) -> list[tuple[str, str, str]]:
    if not isinstance(raw, list):
        return []
    result: list[tuple[str, str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            result.append(
                (
                    str(item.get("id") or "").strip(),
                    str(item.get("title") or "").strip(),
                    str(item.get("expected") or "").strip(),
                )
            )
    return result


def _load_existing_openspec_elements(
    storage: FilesystemStorage,
) -> tuple[dict[str, Element], dict[tuple[str, str], Element]]:
    existing_caps: dict[str, Element] = {}
    existing_reqs: dict[tuple[str, str], Element] = {}
    cap_prefix = "openspec:capability:"
    req_prefix = "openspec:requirement:"

    for summary in storage.list_aspect("modules"):
        full = storage.read_element(summary.id)
        symbol = full.provenance.symbol if full.provenance else ""
        if symbol.startswith(cap_prefix):
            existing_caps[symbol[len(cap_prefix) :]] = full
        elif symbol.startswith(req_prefix):
            rest = symbol[len(req_prefix) :]
            if ":" in rest:
                cap_name, req_name = rest.split(":", 1)
                existing_reqs[(cap_name, req_name)] = full

    return existing_caps, existing_reqs


@implements("COM-3103")
def import_openspec(
    storage: FilesystemStorage, openspec_dir: Path, *, dry_run: bool = False
) -> OpenSpecImportReport:
    """Import OpenSpec capability specs and pending changes into model elements."""
    openspec_dir = Path(openspec_dir)
    if not openspec_dir.is_dir():
        raise ValueError(f"{openspec_dir} is not a directory")

    specs_dir = openspec_dir / "specs"
    changes_dir = openspec_dir / "changes"
    if not specs_dir.is_dir() and not changes_dir.is_dir():
        raise ValueError(
            f"{openspec_dir} is not an OpenSpec folder (expected specs/ or changes/)"
        )

    existing_caps, existing_reqs = _load_existing_openspec_elements(storage)
    report = OpenSpecImportReport()
    seen_req_keys: set[tuple[str, str]] = set()

    if specs_dir.is_dir():
        for entry in sorted(specs_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            spec_path = entry / "spec.md"
            if not spec_path.is_file():
                report.skipped.append(
                    {
                        "path": _relative_origin_path(entry, openspec_dir),
                        "reason": "missing spec.md",
                    }
                )
                continue
            try:
                cap = _parse_capability_spec(entry.name, spec_path)
            except (OSError, UnicodeDecodeError) as exc:
                report.skipped.append(
                    {
                        "path": _relative_origin_path(spec_path, openspec_dir),
                        "reason": f"unreadable spec.md: {exc}",
                    }
                )
                continue

            if not cap.purpose and not cap.requirements:
                report.skipped.append(
                    {
                        "path": _relative_origin_path(spec_path, openspec_dir),
                        "reason": "empty spec.md",
                    }
                )
                continue

            report.capabilities_read += 1
            rel_spec_path = _relative_origin_path(spec_path, openspec_dir)
            cap_provenance = Provenance(
                source=f"{rel_spec_path}:{cap.purpose_line}",
                symbol=_capability_symbol(cap.name),
            )

            existing_cap = existing_caps.get(cap.name)
            cap_id: str | None = existing_cap.id if existing_cap else None

            if existing_cap is not None:
                cap_changed = (
                    existing_cap.title != cap.name
                    or existing_cap.content.strip() != cap.purpose.strip()
                )
                if cap_changed:
                    if not dry_run:
                        updated_cap = existing_cap.model_copy(
                            update={
                                "title": cap.name,
                                "content": cap.purpose,
                                "provenance": cap_provenance,
                            }
                        )
                        storage.write_element(
                            updated_cap,
                            dedupe_by_title=False,
                            replace_provenance=True,
                        )
                    report.updated.append(existing_cap.id)
                else:
                    report.unchanged_capabilities.append(existing_cap.id)
            else:
                if dry_run:
                    report.would_create.append(cap.name)
                else:
                    cap_el = Element(
                        aspect="modules",
                        element_type="module",
                        id="",
                        title=cap.name,
                        content=cap.purpose,
                        status=ElementStatus.DRAFT,
                        provenance=cap_provenance,
                    )
                    storage.write_element(
                        cap_el, id_prefix="MOD", dedupe_by_title=False
                    )
                    cap_id = cap_el.id
                    report.created.append(cap_el.id)
                    report.created_capabilities.append(cap_el.id)

            for req in cap.requirements:
                report.requirements_read += 1
                report.scenarios_read += len(req.scenarios)
                req_key = (cap.name, req.name)
                seen_req_keys.add(req_key)

                criteria = _build_criteria(req, rel_spec_path)
                req_provenance = Provenance(
                    source=f"{rel_spec_path}:{req.line}",
                    symbol=_requirement_symbol(cap.name, req.name),
                )
                existing_req = existing_reqs.get(req_key)

                if existing_req is not None:
                    report.imported_by_key[req_key] = existing_req.id
                    req_changed = (
                        existing_req.title != req.name
                        or existing_req.content.strip() != req.text.strip()
                        or (cap_id is not None and existing_req.parent != cap_id)
                        or _normalized_criteria(
                            existing_req.attributes.get("acceptance")
                        )
                        != _normalized_criteria(criteria)
                    )
                    if req_changed:
                        if not dry_run:
                            new_attrs = dict(existing_req.attributes)
                            new_attrs["acceptance"] = criteria
                            updated_req = existing_req.model_copy(
                                update={
                                    "title": req.name,
                                    "content": req.text,
                                    "parent": cap_id or existing_req.parent,
                                    "provenance": req_provenance,
                                    "attributes": new_attrs,
                                }
                            )
                            storage.write_element(
                                updated_req,
                                dedupe_by_title=False,
                                replace_provenance=True,
                            )
                        report.updated.append(existing_req.id)
                    else:
                        report.unchanged.append(existing_req.id)
                else:
                    if dry_run:
                        report.would_create.append(req.name)
                    else:
                        req_el = Element(
                            aspect="modules",
                            element_type="component",
                            id="",
                            title=req.name,
                            content=req.text,
                            status=ElementStatus.DRAFT,
                            parent=cap_id,
                            provenance=req_provenance,
                            attributes={"acceptance": criteria} if criteria else {},
                        )
                        storage.write_element(
                            req_el, id_prefix="COM", dedupe_by_title=False
                        )
                        report.created.append(req_el.id)
                        report.created_requirements.append(req_el.id)
                        report.imported_by_key[req_key] = req_el.id

    for req_key, existing_req in existing_reqs.items():
        if req_key not in seen_req_keys:
            report.disappeared.append(existing_req.id)

    report.change_sources = import_openspec_changes(
        storage, openspec_dir, report.imported_by_key, dry_run=dry_run
    )

    return report


def _parse_delta_spec(
    raw: str, capability: str | None
) -> tuple[list[tuple[str, str]], list[tuple[str | None, str, str]]]:
    """Parse ``## ADDED/MODIFIED/REMOVED Requirements`` sections from a delta file.

    Returns ``(sections, requirement_refs)`` where each section is
    ``(heading_line, body_text)`` and each requirement ref is
    ``(capability, delta_kind, req_name)``.
    """
    sections: list[tuple[str, str]] = []
    req_refs: list[tuple[str | None, str, str]] = []
    in_fence = False
    current_heading: str | None = None
    current_kind: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_heading, current_kind, current_lines
        if current_heading is not None:
            sections.append((current_heading, "\n".join(current_lines).strip()))
        current_heading = None
        current_kind = None
        current_lines = []

    for line in raw.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            if current_heading is not None:
                current_lines.append(line)
            continue

        if not in_fence:
            delta_match = _DELTA_HEADING_RE.match(line)
            if delta_match:
                _flush()
                current_kind = delta_match.group(1).upper()
                current_heading = f"## {current_kind} Requirements"
                continue
            if _H2_HEADING_RE.match(line):
                _flush()
                continue
            if current_kind is not None:
                req_match = _REQ_HEADING_RE.match(line)
                if req_match:
                    req_refs.append(
                        (capability, current_kind, req_match.group(1).strip())
                    )

        if current_heading is not None:
            current_lines.append(line)

    _flush()
    return sections, req_refs


def _collect_change_delta_files(change_dir: Path) -> list[tuple[str | None, Path]]:
    """Collect ``(capability, path)`` delta spec files inside a change folder."""
    delta_files: list[tuple[str | None, Path]] = []
    change_specs = change_dir / "specs"
    if change_specs.is_dir():
        for cap_dir in sorted(change_specs.iterdir(), key=lambda p: p.name):
            if not cap_dir.is_dir():
                continue
            spec_file = cap_dir / "spec.md"
            if spec_file.is_file():
                delta_files.append((cap_dir.name, spec_file))

    for md_file in sorted(change_dir.glob("*.md"), key=lambda p: p.name):
        if md_file.name.lower() in {"proposal.md", "tasks.md", "design.md"}:
            continue
        delta_files.append((None, md_file))

    return delta_files


def _resolve_affected_elements(
    req_refs: list[tuple[str | None, str, str]],
    imported_by_key: dict[tuple[str, str], str],
) -> list[str]:
    affected: list[str] = []
    seen: set[str] = set()
    for cap_name, _kind, req_name in req_refs:
        eid: str | None = None
        if cap_name is not None:
            eid = imported_by_key.get((cap_name, req_name))
        if eid is None:
            for (_c, r_name), candidate_id in imported_by_key.items():
                if r_name == req_name:
                    eid = candidate_id
                    break
        if eid and eid not in seen:
            seen.add(eid)
            affected.append(eid)
    return affected


def _load_existing_openspec_changes(
    storage: FilesystemStorage,
) -> dict[str, Element]:
    existing: dict[str, Element] = {}
    prefix = "openspec:change:"
    for summary in storage.list_aspect("sources"):
        if summary.element_type != "source":
            continue
        full = storage.read_element(summary.id)
        symbol = full.provenance.symbol if full.provenance else ""
        if symbol.startswith(prefix):
            existing[symbol[len(prefix) :]] = full
    return existing


@implements("COM-3104")
def import_openspec_changes(
    storage: FilesystemStorage,
    openspec_dir: Path,
    imported_by_key: dict[tuple[str, str], str],
    *,
    dry_run: bool = False,
) -> list[str]:
    """Import pending change folders under ``openspec/changes/<name>/`` as sources."""
    openspec_dir = Path(openspec_dir)
    changes_dir = openspec_dir / "changes"
    if not changes_dir.is_dir():
        return []

    existing_changes = _load_existing_openspec_changes(storage)
    touched: list[str] = []

    for change_dir in sorted(changes_dir.iterdir(), key=lambda p: p.name):
        if not change_dir.is_dir() or change_dir.name == "archive":
            continue

        change_name = change_dir.name
        proposal_path = change_dir / "proposal.md"
        tasks_path = change_dir / "tasks.md"
        proposal_text = (
            proposal_path.read_text(encoding="utf-8").strip()
            if proposal_path.is_file()
            else ""
        )
        tasks_text = (
            tasks_path.read_text(encoding="utf-8").strip()
            if tasks_path.is_file()
            else ""
        )

        delta_blocks: list[str] = []
        all_req_refs: list[tuple[str | None, str, str]] = []
        for cap_name, delta_path in _collect_change_delta_files(change_dir):
            raw_delta = delta_path.read_text(encoding="utf-8")
            sections, req_refs = _parse_delta_spec(raw_delta, cap_name)
            all_req_refs.extend(req_refs)
            for heading, body in sections:
                label = f"{heading} ({cap_name})" if cap_name else heading
                delta_blocks.append(f"{label}\n\n{body}".strip())

        if not proposal_text and not tasks_text and not delta_blocks:
            continue

        affected_ids = _resolve_affected_elements(all_req_refs, imported_by_key)
        rel_change_dir = _relative_origin_path(change_dir, openspec_dir)

        content_parts: list[str] = []
        if proposal_text:
            content_parts.append(proposal_text)
        if tasks_text:
            content_parts.append(f"## Tasks\n\n{tasks_text}")
        if delta_blocks:
            content_parts.append("\n\n".join(delta_blocks))
        if affected_ids:
            bullets = "\n".join(f"- {eid}" for eid in affected_ids)
            content_parts.append(f"## Affected Elements\n\n{bullets}")

        content = "\n\n".join(content_parts).strip()
        title = f"OpenSpec change: {change_name}"
        provenance = Provenance(
            source=rel_change_dir,
            symbol=_change_symbol(change_name),
        )
        relationships: dict[str, list[RelationshipEntry]] = (
            {
                "affects": [
                    RelationshipEntry(role="affects", target=eid)
                    for eid in affected_ids
                ]
            }
            if affected_ids
            else {}
        )

        existing = existing_changes.get(change_name)
        if existing is not None:
            existing_affects = [
                entry.target for entry in existing.relationships.get("affects", [])
            ]
            changed = (
                existing.title != title
                or existing.content.strip() != content
                or existing_affects != affected_ids
            )
            if not changed:
                continue
            if not dry_run:
                updated_rels = dict(existing.relationships)
                if affected_ids:
                    updated_rels["affects"] = relationships["affects"]
                else:
                    updated_rels.pop("affects", None)
                updated_source = existing.model_copy(
                    update={
                        "title": title,
                        "content": content,
                        "provenance": provenance,
                        "relationships": updated_rels,
                        "attributes": {
                            **existing.attributes,
                            "source_file": rel_change_dir,
                        },
                    }
                )
                storage.write_element(
                    updated_source,
                    dedupe_by_title=False,
                    replace_provenance=True,
                )
            touched.append(existing.id)
        else:
            if dry_run:
                touched.append(change_name)
            else:
                source_el = Element(
                    aspect="sources",
                    element_type="source",
                    id="",
                    title=title,
                    content=content,
                    status=ElementStatus.DRAFT,
                    provenance=provenance,
                    relationships=relationships,
                    attributes={"source_file": rel_change_dir},
                )
                storage.write_element(
                    source_el, id_prefix="SRC", dedupe_by_title=False
                )
                touched.append(source_el.id)

    return touched
