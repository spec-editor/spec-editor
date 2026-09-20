"""Agent tools (function calling): read, write, validation, metrics."""

import contextvars
from pathlib import Path
from typing import Any, Callable

from src.config.methodology import Methodology, get_aspect, get_element_type
from src.mcp.metrics import MetricsReport, compute_metrics
from src.mcp.validator import ValidationReport, validate
from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.storage.adapter import StorageAdapter
from src.storage.models import (
    Element,
    ElementStatus,
    Provenance,
    RelationshipEntry,
)

# ── Auth context ────────────────────────────────────────────────────

# Set by MCP server or other callers to identify the current user.
# Agents set this to their agent ID (e.g. "agent_1").
_tool_caller: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_tool_caller", default=""
)
# Project path context — set by MCP server for auth resolution.
_tool_project_path: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_tool_project_path", default=""
)


def set_tool_caller(caller: str, project_path: str = "") -> None:
    """Set the current tool caller identity for auth checks."""
    _tool_caller.set(caller)
    if project_path:
        _tool_project_path.set(project_path)


def _check_auth(storage: Any, resource: str, action: str) -> bool:
    """Check if the current caller can perform an action on a resource.

    Uses AuthProvider if configured. Returns True if:
    - No caller is set (backward compat — no auth check)
    - Auth backend is noop (allow all)
    - Permission is explicitly granted

    Args:
        storage: StorageAdapter (for finding project path)
        resource: Element ID or "*" for global actions
        action: "read", "write", "delete", "admin"
    """
    caller = _tool_caller.get("")
    if not caller:
        return True  # No caller set — allow (backward compat)

    project_path = _tool_project_path.get("")
    if not project_path:
        # Try to extract from storage
        if hasattr(storage, "_aspects_path"):
            pp = Path(storage._aspects_path).parent
            project_path = str(pp)

    if not project_path:
        return True  # Can't determine project — allow

    try:
        from src.auth import create_auth_provider
        auth = create_auth_provider(project_path)
        return auth.check(caller, resource, action)
    except Exception:
        return True  # Auth failure — allow (fail-open for backward compat)




# ======================================================================
# Read-only tools
# ======================================================================


async def read_element(
    storage: StorageAdapter, element_id: str, deep: bool = False
) -> dict:
    """Read full contents of a specification element by ID.

    If deep=True, also returns the element's children, parent, and
    relationship targets — providing full context in one call.
    """
    try:
        element = storage.read_element(element_id)
        result = element.model_dump()

        if deep:
            # Expand children
            if element.children:
                children_data = []
                for child_id in element.children:
                    try:
                        child = storage.read_element(child_id)
                        children_data.append(
                            child.model_dump(exclude={"children", "relationships"})
                        )
                    except KeyError:
                        children_data.append({"id": child_id, "error": "not found"})
                result["_children"] = children_data

            # Expand relationship targets (one level deep)
            if element.relationships:
                related_data: dict[str, list[dict]] = {}
                for rel_type, entries in element.relationships.items():
                    targets = []
                    for entry in entries:
                        try:
                            target = storage.read_element(entry.target)
                            targets.append(
                                {
                                    "id": target.id,
                                    "title": target.title,
                                    "aspect": target.aspect,
                                    "element_type": target.element_type,
                                }
                            )
                        except KeyError:
                            targets.append({"id": entry.target, "error": "not found"})
                    related_data[rel_type] = targets
                result["_related"] = related_data

            # Expand parent
            if element.parent:
                try:
                    parent = storage.read_element(element.parent)
                    result["_parent"] = {
                        "id": parent.id,
                        "title": parent.title,
                        "aspect": parent.aspect,
                    }
                except KeyError:
                    result["_parent"] = {"id": element.parent, "error": "not found"}

        return result
    except KeyError:
        return {"error": f"Element with ID '{element_id}' not found"}


async def list_aspect(
    storage: StorageAdapter, aspect_name: str, offset: int = 0, limit: int = 0
) -> dict:
    """Get a list of all elements of a given aspect (short form).

    Args:
        aspect_name: Aspect name
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
    """
    elements = storage.list_aspect(aspect_name, offset=offset, limit=limit)
    total = storage.count_aspect(aspect_name)
    return {
        "aspect": aspect_name,
        "total": total,
        "count": len(elements),
        "elements": [e.model_dump() for e in elements],
    }


async def list_all_elements(
    storage: StorageAdapter, offset: int = 0, limit: int = 0
) -> dict:
    """Get a list of all project elements (short form).

    Args:
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
    """
    # Refresh index to pick up disk changes from external tools (reengineer CLI etc.)
    # — cheap fingerprint check, only rebuilds when the aspects tree actually changed.
    storage.refresh_if_changed()
    elements = storage.list_all(offset=offset, limit=limit)
    total = storage.count_all()
    return {"total": total, "elements": [e.model_dump() for e in elements]}


async def search_elements(
    storage: StorageAdapter, query: str, offset: int = 0, limit: int = 0
) -> dict:
    """Full-text search across elements by ID, title, and content.

    Args:
        query: Search string
        offset: Number of results to skip (0 = start)
        limit: Max results to return (0 = all)
    """
    all_results = storage.search(query)
    found = len(all_results)
    if offset or limit:
        if offset:
            sliced = all_results[offset:]
        else:
            sliced = all_results
        if limit:
            sliced = sliced[:limit]
        elements = [r.model_dump() for r in sliced]
    else:
        elements = [r.model_dump() for r in all_results]
    return {
        "query": query,
        "found": found,
        "elements": elements,
    }


async def find_related(storage: StorageAdapter, element_id: str) -> dict:
    """Find all elements related to the specified one."""
    related = storage.find_related(element_id)
    return {
        "element_id": element_id,
        "related_count": len(related),
        "related": [r.model_dump() for r in related],
    }


async def get_methodology_tool(methodology: Methodology) -> dict:
    """Get the description of the current methodology."""
    return {
        "name": methodology.name,
        "version": methodology.version,
        "description": methodology.description,
        "aspects": [
            {
                "name": a.name,
                "title": a.title,
                "default_diagram": a.default_diagram,
                "element_types": [
                    {
                        "name": et.name,
                        "title": et.title,
                        # Declared parent + attributes (methodology is the
                        # single source of truth): the web editing form
                        # builds its fields from these.
                        "parent": et.parent,
                        "attributes": [
                            {"name": attr.name, "type": attr.type, "title": attr.title}
                            for attr in (et.attributes or [])
                        ],
                    }
                    for et in a.element_types
                ],
                "relationship_types": [
                    {
                        "name": rt.name,
                        "title": rt.title,
                        "source_aspects": rt.source_aspects,
                        "target_aspects": rt.target_aspects,
                        "cardinality": rt.cardinality,
                    }
                    for rt in a.relationship_types
                ],
            }
            for a in methodology.aspects
        ],
        "roles": [
            {
                "name": r.name,
                "title": r.title,
                "skills": list(r.skills or []),
                "aspects": list(r.aspects or []),
                "analysis": bool(getattr(r, "analysis", False)),
            }
            for r in (getattr(methodology, "roles", None) or [])
        ],
    }


async def run_validate_tool(storage: StorageAdapter, methodology: Methodology) -> dict:
    """Run MCP validation."""
    report: ValidationReport = validate(storage, methodology, fix=True)
    return report.model_dump()


async def run_metrics_tool(storage: StorageAdapter) -> dict:
    """Compute specification connectivity metrics."""
    report: MetricsReport = compute_metrics(storage)
    return report.model_dump()


def _generate_id(storage: StorageAdapter, prefix: str) -> str:
    """Generate next available ID with given prefix (e.g., SRC-001, SRC-002)."""
    existing = storage.list_all()
    nums = [
        int(e.id.split("-")[-1])
        for e in existing
        if e.id.startswith(f"{prefix}-") and e.id.split("-")[-1].isdigit()
    ]
    next_num = max(nums) + 1 if nums else 1
    return f"{prefix}-{next_num:03d}"


def _get_provider_for_project(project_path: str = ""):
    """Create an LLM provider for a project.

    Precedence:
      1. local.yaml's ``agents:`` block (or legacy top-level ``agent_1:``) —
         via :meth:`AgentsConfig.from_yaml`.
      2. local.yaml's top-level ``llm: {provider, model, temperature?,
         max_tokens?}`` block — the documented default route (see
         ``local.example.yaml``) — honored only when (1) has no explicit
         ``agent_1`` config of its own, so an explicit ``agents:`` block
         always wins.
      3. Env vars (``SPEC_EDITOR__AGENT_1__*``) / hardcoded gpt-4o default.
    """
    import os
    from pathlib import Path

    import yaml

    from src.config.settings import AgentConfig, AgentsConfig, create_provider

    if project_path:
        local_yaml = Path(project_path) / "local.yaml"
        if local_yaml.exists():
            raw: dict = {}
            try:
                loaded = yaml.safe_load(local_yaml.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}

            agents_data = raw.get("agents", raw)
            has_agent_1 = isinstance(agents_data, dict) and isinstance(
                agents_data.get("agent_1"), dict
            )
            if has_agent_1:
                try:
                    agents_config = AgentsConfig.from_yaml(local_yaml)
                    return create_provider(agents_config.agent_1)
                except Exception:
                    pass

            # No explicit agents.agent_1 config — honor the documented
            # default route (top-level llm:) before falling any further.
            llm_block = raw.get("llm")
            if (
                isinstance(llm_block, dict)
                and llm_block.get("provider")
                and llm_block.get("model")
            ):
                try:
                    return create_provider(
                        AgentConfig(
                            provider=str(llm_block["provider"]),
                            model=str(llm_block["model"]),
                            temperature=float(llm_block.get("temperature", 0.7)),
                            max_tokens=int(llm_block.get("max_tokens", 4096)),
                        )
                    )
                except Exception:
                    pass

    # Fall back to env vars
    agents_config = AgentsConfig(
        agent_1=AgentConfig(
            provider=os.environ.get("SPEC_EDITOR__AGENT_1__PROVIDER", "openai"),
            model=os.environ.get("SPEC_EDITOR__AGENT_1__MODEL", "gpt-4o"),
            temperature=float(os.environ.get("SPEC_EDITOR__AGENT_1__TEMPERATURE", "0.7")),
            max_tokens=int(os.environ.get("SPEC_EDITOR__AGENT_1__MAX_TOKENS", "4096")),
        ),
    )
    return create_provider(agents_config.agent_1)


async def capture_requirement_tool(
    storage: StorageAdapter,
    text: str,
    title: str = "",
    project_path: str = "",
) -> dict:
    """Capture a requirement from user input, with full preprocessing pipeline.

    Pipeline:
      1. Spam filter (RequirementClassifier)
      2. Fact extraction (FactExtractor → title, description, aspect, priority)
      3. Dedup check (DiffEngine)
      4. Create SRC element with extracted data
    """
    from src.ingestion.analyzer import DiffEngine
    from src.ingestion.preprocessor import (
        ExtractedFact,
        FactExtractor,
        RequirementClassifier,
    )
    from src.providers.base import Message, MessageRole
    from src.storage.models import Element, ElementStatus

    # ── Resolve project path ──
    pp = project_path or str(getattr(storage, "_project_path", ""))

    # ── Phase 1: Spam filter (async — avoid nested asyncio.run) ──
    provider = None
    classification = None
    try:
        provider = _get_provider_for_project(pp)
        from src.ingestion.preprocessor import _CLASSIFY_PROMPT

        messages = [
            Message(role=MessageRole.SYSTEM, content="You are a requirements analyser."),
            Message(role=MessageRole.USER, content=_CLASSIFY_PROMPT.format(text=text)),
        ]
        response = await provider.complete(messages=messages)
        classification = RequirementClassifier._parse_response(response.content or "")
    except Exception:
        classification = None  # LLM unavailable → assume it's a requirement

    if classification is not None and not classification.is_requirement:
        return {
            "status": "skipped",
            "reason": "spam",
            "detail": classification.reasoning[:200],
        }

    # ── Phase 2: Fact extraction (async) ──
    try:
        from src.ingestion.preprocessor import _EXTRACT_PROMPT

        messages = [
            Message(role=MessageRole.SYSTEM, content="You are a requirements extractor."),
            Message(role=MessageRole.USER, content=_EXTRACT_PROMPT.format(text=text)),
        ]
        response = await provider.complete(messages=messages)
        fact = FactExtractor._parse_response(response.content or "", source_text=text)
    except Exception:
        fact = ExtractedFact(
            title=title or text[:80].replace("\n", " ").strip(),
            description=text,
            aspect="modules",
            priority="medium",
        )

    # ── Phase 3: Dedup check ──
    try:
        diff_engine = DiffEngine(storage)
        diff = diff_engine.analyze(fact.title, fact.description)
    except Exception:
        diff = None

    if diff is not None and diff.is_duplicate:
        return {
            "status": "skipped",
            "reason": "duplicate",
            "matched_id": diff.matched_id,
            "matched_title": diff.matched_title,
        }

    # ── Phase 4: Create SRC element ──
    short_title = fact.title or title or text[:80].replace("\n", " ").strip()
    el_id = _generate_id(storage, "SRC")

    element = Element(
        id=el_id,
        aspect="sources",
        element_type="source",
        title=short_title,
        content=fact.description or text,
        status=ElementStatus.DRAFT,
        tags=["copilot-chat", "auto-captured"],
    )
    storage.write_element(element)
    return {
        "status": "ok",
        "element_id": el_id,
        "title": short_title,
        "aspect": fact.aspect,
        "priority": fact.priority,
        "message": f"Requirement captured as {el_id}",
    }


# ======================================================================
# Write tools (Agent 1 and Agent 2 only)
# ======================================================================


async def _check_parent_cycle(
    storage: StorageAdapter, new_element_id: str, proposed_parent_id: str
) -> bool:
    """Check if setting parent=proposed_parent_id for new_element_id creates a cycle.

    Walks up the parent chain from proposed_parent_id and returns True
    if new_element_id appears in the ancestor chain (i.e., cycle detected).

    This is O(depth) — walks at most the depth of the tree.
    """
    visited: set[str] = set()
    current_id: str | None = proposed_parent_id

    while current_id and current_id not in visited:
        if current_id == new_element_id:
            return True  # CYCLE: new element would be its own ancestor
        visited.add(current_id)
        try:
            current_el = storage.read_element(current_id)
            current_id = current_el.parent or None
        except Exception:
            break  # element not found — stop walking

    return False


def _coerce_attribute_value(value: Any, type_: str) -> tuple[Any, str | None]:
    """Coerce/validate a single attribute value against its declared type.

    Returns ``(coerced_value, None)`` on success, or ``(None, error_message)``
    on a type mismatch that can't be coerced. ``value is None`` (explicit
    clear) is always allowed and passed through unchanged.
    """
    if value is None:
        return None, None

    if type_ == "number":
        if isinstance(value, bool):
            return None, "expected number, got boolean"
        if isinstance(value, (int, float)):
            return value, None
        if isinstance(value, str):
            try:
                num = float(value)
            except ValueError:
                return None, f"expected number, got non-numeric string {value!r}"
            return (int(num) if num.is_integer() else num), None
        return None, f"expected number, got {type(value).__name__}"

    if type_ == "boolean":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true", None
        return None, f"expected boolean, got {value!r}"

    if type_ == "object":
        if isinstance(value, dict):
            return value, None
        return None, f"expected object, got {type(value).__name__}"

    if type_ == "list":
        if isinstance(value, list):
            return value, None
        return None, f"expected list, got {type(value).__name__}"

    # "string" (default) — accept any JSON scalar and coerce to str.
    if isinstance(value, str):
        return value, None
    if isinstance(value, (dict, list)):
        return None, f"expected string, got {type(value).__name__}"
    return str(value), None


async def write_element_tool(
    storage: StorageAdapter,
    methodology: Methodology,
    aspect: str = "",
    element_type: str = "",
    title: str = "",
    id: str = "",
    content: str = "",
    parent: str | None = None,
    children: list[str] | None = None,
    relationships: dict | None = None,
    tags: list[str] | None = None,
    status: str = "draft",
    provenance_source: str | None = None,
    derived_from: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict:
    """Create a new or update an existing specification element.

    For UPDATES (id already exists): only id is required. Other fields
    are inherited from the existing element if not provided.
    For CREATES (new id): aspect, element_type, title are required.

    Auth: checks write permission via AuthProvider if configured.
    """
    # ── Auth check ──
    if not _check_auth(storage, id or "new", "write"):
        return {"status": "error", "element_id": id, "message": "Access denied: insufficient permissions to write elements"}

    # For updates, inherit missing fields from existing element
    is_update = storage.exists(id) if id else False
    if is_update:
        try:
            existing = storage.read_element(id)
            if not aspect:
                aspect = existing.aspect
            if not element_type:
                element_type = existing.element_type
            if not title:
                title = existing.title
        except Exception:
            pass

    # Auto-generate ID if not provided
    if not id:
        # Build prefix from element_type (e.g. module -> MOD, entity -> ENT)
        words = element_type.replace("_", " ").replace("-", " ").split()
        pfx = "".join(w[0] for w in words).upper()
        if len(pfx) < 2:
            pfx = element_type[:3].upper()
        existing = storage.list_all()
        nums = [
            int(e.id.split("-")[-1])
            for e in existing
            if e.id.startswith(f"{pfx}-") and e.id.split("-")[-1].isdigit()
        ]
        next_num = max(nums) + 1 if nums else 1
        id = f"{pfx}-{next_num:03d}"
    # Validate aspect and element_type against methodology
    aspect_def = get_aspect(methodology, aspect)
    if aspect_def is None:
        valid_aspects = [a.name for a in methodology.aspects]
        return {
            "status": "error",
            "element_id": id,
            "message": f"Unknown aspect '{aspect}'. Valid aspects: {', '.join(valid_aspects)}",
        }
    valid_types = [et.name for et in aspect_def.element_types]
    if element_type not in valid_types:
        return {
            "status": "error",
            "element_id": id,
            "message": f"Unknown element_type '{element_type}' in aspect '{aspect}'. Valid types: {', '.join(valid_types)}",
        }

    # ── Validate + coerce attributes against the methodology ──
    coerced_attributes: dict[str, Any] = {}
    if attributes:
        et_def_for_attrs = get_element_type(methodology, aspect, element_type)
        declared = {a.name: a for a in (et_def_for_attrs.attributes if et_def_for_attrs else [])}
        unknown = sorted(k for k in attributes if k not in declared)
        if unknown:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Unknown attribute(s) {unknown} for element_type '{element_type}' "
                    f"in aspect '{aspect}'. Declared attributes: {sorted(declared)}"
                ),
            }
        for key, value in attributes.items():
            coerced, err = _coerce_attribute_value(value, declared[key].type)
            if err:
                return {
                    "status": "error",
                    "element_id": id,
                    "message": f"Attribute '{key}': {err}",
                }
            coerced_attributes[key] = coerced

    # ── Validate parent via methodology hierarchy ──
    from src.config.methodology import get_hierarchy

    hierarchy = get_hierarchy(methodology, aspect)
    if hierarchy:
        expected_parent_type = hierarchy.get(element_type)
        if expected_parent_type and not parent:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Element type '{element_type}' in aspect '{aspect}' "
                    f"MUST have a parent of type '{expected_parent_type}'. "
                    f"Add parent='ID' to write_element."
                ),
            }
        # Validate parent type (soft warning, not error — agent might reference
        # a parent from a different aspect or a not-yet-created element)
        if parent and expected_parent_type:
            try:
                parent_el = storage.read_element(parent)
                parent_el_type = parent_el.element_type
                if parent_el_type != expected_parent_type:
                    # Special case: same type can be nested (section→section, module→module)
                    if parent_el_type != element_type:
                        return {
                            "status": "error",
                            "element_id": id,
                            "message": (
                                f"Element '{id}' (type '{element_type}') should have "
                                f"parent of type '{expected_parent_type}', but "
                                f"'{parent}' is type '{parent_el_type}'. "
                                f"Hierarchy: {hierarchy}"
                            ),
                        }
            except Exception:
                pass  # parent not found yet — OK, might be created later

    # ── Cycle detection ──
    if parent:
        cycled = await _check_parent_cycle(storage, id, parent)
        if cycled:
            return {
                "status": "error",
                "element_id": id,
                "message": (
                    f"Cycle detected: setting parent='{parent}' for '{id}' "
                    f"would create a loop through ancestors. "
                    f"Choose a different parent or leave empty."
                ),
            }

    try:
        # For updates: inherit existing fields not explicitly provided
        if is_update and id:
            try:
                existing = storage.read_element(id)
                if children is None and existing.children:
                    children = existing.children
                if not relationships and existing.relationships:
                    relationships = {
                        k: [e.model_dump() if hasattr(e, 'model_dump') else e for e in v]
                        for k, v in existing.relationships.items()
                    }
                if tags is None and existing.tags:
                    tags = existing.tags
                if not content and existing.content:
                    content = existing.content
                if derived_from is None and existing.derived_from:
                    derived_from = existing.derived_from
                # Same rule as tags: omitted (None) inherits, an explicit {}
                # clears. Before 1.4 an update without `attributes` silently
                # wiped the declared attributes (found by the web editor, 9.6).
                if attributes is None and existing.attributes:
                    coerced_attributes = dict(existing.attributes)
            except Exception:
                pass

        rel_entries: dict[str, list[RelationshipEntry]] = {}
        if relationships:
            for rel_type, entries in relationships.items():
                if isinstance(entries, list):
                    rel_entries[rel_type] = [
                        RelationshipEntry(**e) if isinstance(e, dict) else e
                        for e in entries
                    ]

        prov = None
        if provenance_source:
            prov = Provenance(source=provenance_source)

        element = Element(
            aspect=aspect,
            element_type=element_type,
            id=id,
            title=title,
            content=content,
            parent=parent,
            children=children or [],
            relationships=rel_entries,
            tags=tags or [],
            status=ElementStatus(status),
            provenance=prov,
            derived_from=derived_from or [],
            attributes=coerced_attributes,
        )
        storage.write_element(element)

        # Auto-update parent's children list + add consists_of relationship
        if parent:
            try:
                parent_el = storage.read_element(parent)
                if id not in (parent_el.children or []):
                    parent_el.children = (parent_el.children or []) + [id]
                # Add consists_of relationship if same aspect
                if element.aspect == parent_el.aspect:
                    rels = parent_el.relationships or {}
                    entry = RelationshipEntry(role="consists_of", target=id)
                    existing = rels.get("consists_of", [])
                    if not any(e.target == id for e in existing):
                        rels["consists_of"] = existing + [entry]
                    parent_el.relationships = rels
                storage.write_element(parent_el)
            except Exception:
                pass  # parent may not exist yet

        return {"status": "ok", "element_id": id, "message": f"Element '{id}' written"}
    except Exception as exc:
        return {"status": "error", "element_id": id, "message": str(exc)}


async def delete_element_tool(
    storage: StorageAdapter, element_id: str, force: bool = False
) -> dict:
    """Delete a specification element by ID.

    If SPEC_EDITOR__RESTRICT_SOURCE_DELETION=true (default), SRC-*
    elements are protected from deletion by AI agents. Pass force=True
    to bypass (VSCode UI uses this).

    Auth: checks delete permission via AuthProvider if configured.
    Before deletion, saves a copy to aspects/_deleted/ for audit.
    """
    # ── Auth check ──
    if not _check_auth(storage, element_id, "delete"):
        return {"status": "error", "element_id": element_id, "message": "Access denied: insufficient permissions to delete elements"}

    from src.config import Settings

    if not force:
        try:
            settings = Settings()
            if settings.restrict_source_deletion and element_id.startswith("SRC-"):
                return {
                    "status": "error",
                    "element_id": element_id,
                    "message": (
                        "SRC elements are protected from deletion by agents. "
                        "Set 'restrictSourceDeletion' to false in VSCode settings "
                        "to allow deletion, or use the VSCode UI to delete."
                    ),
                }
        except Exception:
            pass  # Settings not available in test — fall through
    try:
        # Save a copy for audit
        try:
            element = storage.read_element(element_id)
            if hasattr(storage, "_aspects_path"):
                archive_dir = storage._aspects_path / "_deleted"
                archive_dir.mkdir(parents=True, exist_ok=True)
                import json
                import time

                ts = int(time.time())
                archive = archive_dir / f"{element_id}_{ts}.json"
                archive.write_text(element.model_dump_json(indent=2))
        except Exception:
            pass  # archive — best effort

        storage.delete_element(element_id)
        return {
            "status": "ok",
            "element_id": element_id,
            "message": f"Element '{element_id}' deleted",
        }
    except KeyError:
        return {
            "status": "error",
            "element_id": element_id,
            "message": "Element not found",
        }


async def add_relationship_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
    role: str = "relates_to",
    methodology: Methodology | None = None,
) -> dict:
    """Add a relationship between two elements."""
    try:
        element = storage.read_element(source_id)

        # Validate target exists
        if not storage.exists(target_id):
            return {
                "status": "error",
                "message": f"Target element '{target_id}' not found. Create it first with write_element.",
            }

        # Validate relationship type against methodology
        if methodology:
            from src.config.methodology import get_aspect, get_relationship_type

            aspect_def = get_aspect(methodology, element.aspect)
            if aspect_def:
                valid_rels = {rt.name for rt in aspect_def.relationship_types}
                if rel_type not in valid_rels:
                    global_rel = get_relationship_type(methodology, rel_type)
                    if global_rel is None:
                        return {
                            "status": "error",
                            "message": (
                                f"Relationship type '{rel_type}' is unknown for aspect "
                                f"'{element.aspect}' and not global. "
                                f"Valid types: {', '.join(sorted(valid_rels))}"
                            ),
                        }

        entry = RelationshipEntry(role=role, target=target_id)
        if rel_type not in element.relationships:
            element.relationships[rel_type] = []
        if any(e.target == target_id for e in element.relationships[rel_type]):
            return {"status": "ok", "message": "Relationship already exists"}
        element.relationships[rel_type].append(entry)
        storage.write_element(element)
        return {
            "status": "ok",
            "message": f"Relationship {rel_type} -> {target_id} added",
        }
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}
    except FileNotFoundError as exc:
        return {
            "status": "error",
            "message": f"Element '{source_id}' file missing (index stale?): {exc}",
        }


async def remove_relationship_tool(
    storage: StorageAdapter,
    source_id: str,
    rel_type: str,
    target_id: str,
) -> dict:
    """Remove a relationship between elements."""
    try:
        element = storage.read_element(source_id)
        if rel_type in element.relationships:
            element.relationships[rel_type] = [
                e for e in element.relationships[rel_type] if e.target != target_id
            ]
            if not element.relationships[rel_type]:
                del element.relationships[rel_type]
            storage.write_element(element)
        return {
            "status": "ok",
            "message": f"Relationship {rel_type} -> {target_id} removed",
        }
    except KeyError:
        return {"status": "error", "message": f"Element '{source_id}' not found"}






async def request_clarification(question: str) -> dict:
    """Request clarification from the customer."""
    return {
        "status": "ok",
        "declaration": "clarification_request",
        "question": question,
    }


def _resolve_module(storage: StorageAdapter, element_id: str) -> str:
    """Resolve which module (modules aspect) an element belongs to.

    Walks relationships, parent chain, and derived_from to find the
    nearest element in the ``modules`` aspect.  Falls back to the first
    non-``sources`` aspect if no module is found.
    """
    # ── BFS through spec connections ──
    visited: set[str] = {element_id}
    queue: list[str] = [element_id]
    while queue:
        current_id = queue.pop(0)
        try:
            current = storage.read_element(current_id)
        except Exception:
            continue

        # Check relationships for module targets
        for entries in (current.relationships or {}).values():
            for entry in entries:
                if entry.target in visited:
                    continue
                visited.add(entry.target)
                try:
                    target = storage.read_element(entry.target)
                    if target.aspect == "modules":
                        return target.id
                    queue.append(entry.target)
                except Exception:
                    pass

        # Walk parent
        if current.parent and current.parent not in visited:
            visited.add(current.parent)
            queue.append(current.parent)

        # Walk derived_from
        for src_id in (current.derived_from or []):
            if src_id not in visited:
                visited.add(src_id)
                queue.append(src_id)

    # ── Fallback: first non-sources aspect ──
    aspects: set[str] = set()
    for e in storage.list_all():
        if e.aspect and e.aspect != "sources":
            aspects.add(e.aspect)
    return sorted(aspects)[0] if aspects else "?"








# ======================================================================
# Delegation tools (src.agents.delegation) — agent-facing wrappers around
# DelegationService; see delegation.py's module docstring for the full
# decompose/select/delegate/accept protocol these implement.
# Kept out of the server-mediated-only write tools on purpose — those
# must never reach an agent (see docs/PLUGINS.md).
# ======================================================================


















# ======================================================================
# ToolDef — JSON Schema for function calling
# ======================================================================


RO_TOOLS: list[ToolDef] = [
    ToolDef(
        name="read_element",
        description="[Spec] Read an element by ID. Use deep=true to also get children, parent, and relationship targets in one call. Returns aspect, element_type, title, status, parent, children, relationships, content.",
        parameters=_params(
            {
                "element_id": {"type": "string", "description": "Element ID"},
                "deep": {
                    "type": "boolean",
                    "description": "If true, also returns children, parent, and relationship targets (full context in one call)",
                },
            },
            ["element_id"],
        ),
    ),
    ToolDef(
        name="list_aspect",
        description="[Spec] List all elements of an aspect with optional pagination (REQ-003).",
        parameters=_params(
            {
                "aspect_name": {"type": "string", "description": "Aspect name"},
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
            },
            ["aspect_name"],
        ),
    ),
    ToolDef(
        name="list_all_elements",
        description="[Spec] List all project elements with optional pagination (REQ-003).",
        parameters=_params(
            {
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
            },
        ),
    ),
    ToolDef(
        name="search_elements",
        description="[Spec] Full-text search by ID, title, and content with optional pagination (REQ-003).",
        parameters=_params(
            {
                "query": {"type": "string", "description": "Search query"},
                "offset": {
                    "type": "integer",
                    "description": "Number of results to skip (default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (default 0 = all)",
                },
            },
            ["query"],
        ),
    ),
    ToolDef(
        name="find_related",
        description="[Spec] Find elements related to the specified one.",
        parameters=_params(
            {"element_id": {"type": "string", "description": "Element ID"}},
            ["element_id"],
        ),
    ),
    ToolDef(
        name="get_methodology",
        description="[Spec] Get the methodology description.",
        parameters=_params({}),
    ),
    ToolDef(
        name="run_validate",
        description="[Spec] Run MCP specification validation.",
        parameters=_params({}),
    ),
    ToolDef(
        name="run_metrics",
        description="[Spec] Compute connectivity metrics.",
        parameters=_params({}),
    ),
    # get_context_for_file/gates_pending: both schema AND handler are
    # plugin-owned — a plugin's own register_mcp_tool_schemas() adds them
    # back (readonly=True) when installed, so tools/list genuinely shows
    # no plugin-owned tools without a plugin installed (see
    # docs/PLUGINS.md).
]

from src.agents.tools_code import CODE_RO_TOOLS, add_code_tools_handlers  # noqa: E402
from src.agents.tools_questions import (
    QUESTIONS_RO_TOOLS,
    QUESTIONS_RW_TOOLS,
    add_question_tools_handlers,
)

RO_TOOLS.extend(CODE_RO_TOOLS)
RO_TOOLS.extend(QUESTIONS_RO_TOOLS)

RW_TOOLS: list[ToolDef] = [
    ToolDef(
        name="write_element",
        description="Create or update an element.",
        parameters=_params(
            {
                "aspect": {"type": "string", "description": "Aspect name"},
                "element_type": {"type": "string", "description": "Element type"},
                "id": {"type": "string", "description": "Unique ID"},
                "title": {"type": "string", "description": "Element title"},
                "content": {"type": "string", "description": "Markdown description"},
                "parent": {
                    "type": "string",
                    "description": "Parent ID (optional)",
                },
                "children": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Child element IDs",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tags",
                },
                "status": {
                    "type": "string",
                    "description": "draft, reviewed, confirmed, deprecated",
                },
                "provenance_source": {
                    "type": "string",
                    "description": "Source file of the requirement (for traceability)",
                },
                "derived_from": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "IDs of source requirements (SRC-*) from which the element is derived",
                },
                "attributes": {
                    "type": "object",
                    "description": (
                        "Type-specific attributes declared by the methodology "
                        "for this element type; see get_methodology"
                    ),
                },
            },
            ["aspect", "element_type", "id", "title", "derived_from"],
        ),
    ),
    ToolDef(
        name="delete_element",
        description="Delete an element by ID. Pass force=true to bypass SRC protection.",
        parameters=_params(
            {
                "element_id": {"type": "string", "description": "Element ID"},
                "force": {
                    "type": "boolean",
                    "description": "Bypass SRC deletion protection (VSCode UI uses this)",
                },
            },
            ["element_id"],
        ),
    ),
    ToolDef(
        name="add_relationship",
        description="Add a relationship between elements.",
        parameters=_params(
            {
                "source_id": {"type": "string", "description": "Source element ID"},
                "rel_type": {"type": "string", "description": "Relationship type"},
                "target_id": {"type": "string", "description": "Target element ID"},
                "role": {"type": "string", "description": "Role in the relationship"},
            },
            ["source_id", "rel_type", "target_id"],
        ),
    ),
    ToolDef(
        name="remove_relationship",
        description="Remove a relationship.",
        parameters=_params(
            {
                "source_id": {"type": "string"},
                "rel_type": {"type": "string"},
                "target_id": {"type": "string"},
            },
            ["source_id", "rel_type", "target_id"],
        ),
    ),
    ToolDef(
        name="request_clarification",
        description="Request clarification from a person.",
        parameters=_params({"question": {"type": "string"}}, ["question"]),
    ),
    # report_complete/escalate/cleanup_fixed_bugs/notify_analysts_confirmed/
    # fix_bugs_parallel/set_log_config: both schema AND handler are
    # plugin-owned — see docs/PLUGINS.md.
]

RW_TOOLS.extend(QUESTIONS_RW_TOOLS)

# plan_change/select_assignee/delegate_task/accept_result/compose_team
# (manager/delegation tools) and run_cycle/run_log_analysis/ingest_bugs/
# update_spec_from_bugs (cycle tools) are plugin-owned, schema and
# handler both — see docs/PLUGINS.md. What used to be DELEGATION_TOOLS/
# CYCLE_TOOLS module-level lists here no longer exist; a plugin supplies
# their schemas via register_mcp_tool_schemas().


def get_tool_definitions(writable: bool = False) -> list[ToolDef]:
    """Get ToolDefs. writable=True — all tools, otherwise only read-only."""
    if writable:
        return RO_TOOLS + RW_TOOLS
    return RO_TOOLS


# Handler dicts: tool name -> async callable


def build_read_only_handlers(
    storage: StorageAdapter,
    methodology: Methodology,
    source_dir: str | None = None,
    spawner: Callable | None = None,
    agent_for_compact=None,
    srs_template_path: str = "srs_template.yaml",
) -> dict[str, Callable]:
    """Build a handler dict for read-only tools."""
    sd = source_dir or ""
    handlers = {
        "read_element": lambda element_id, deep=False: read_element(
            storage, element_id, deep
        ),
        "list_aspect": lambda aspect_name, offset=0, limit=0: list_aspect(
            storage, aspect_name, offset=offset, limit=limit
        ),
        "list_all_elements": lambda offset=0, limit=0: list_all_elements(
            storage, offset=offset, limit=limit
        ),
        "search_elements": lambda query, offset=0, limit=0: search_elements(
            storage, query, offset=offset, limit=limit
        ),
        "find_related": lambda element_id: find_related(storage, element_id),
        "get_methodology": lambda **__: get_methodology_tool(methodology),
        "run_validate": lambda **__: run_validate_tool(storage, methodology),
        "run_metrics": lambda **__: run_metrics_tool(storage),
    }
    add_question_tools_handlers(handlers, sd)
    add_code_tools_handlers(
        handlers,
        storage,
        methodology,
        sd,
        spawner,
        agent_for_compact,
        srs_template_path,
    )

    # Plugin-provided handlers for the RO_TOOLS/CODE_RO_TOOLS entries
    # whose implementation is plugin-owned — only these (read-only, or
    # already write-capable-in-read-only-mode, e.g.
    # verify_implements/annotate_code) names, never a plugin's true
    # WRITE tools (plan_change, fix_bugs_parallel, ...), which must stay
    # absent from a read-only handler set.
    _RO_PLUGIN_TOOL_NAMES = (
        "get_context_for_file",
        "gates_pending",
        "request_helper",
        "search_code",
        "get_file_tree",
        "read_lints",
        "verify_implements",
        "verify_traceability",
        "annotate_code",
        "search_symbol",
        "search_semantic",
    )
    try:
        from pathlib import Path

        from src.hooks import get_plugins

        pp = str(Path(sd).parent) if sd else ""
        for plugin in get_plugins():
            try:
                extra = plugin.register_mcp_tools(storage, pp)
            except Exception:
                continue
            for name in _RO_PLUGIN_TOOL_NAMES:
                if name in (extra or {}):
                    handlers[name] = extra[name]
    except ImportError:
        pass

    return handlers


def build_all_handlers(
    storage: StorageAdapter,
    methodology: Methodology,
    source_dir: str | None = None,
    spawner: Callable | None = None,
    agent_for_compact=None,
    srs_template_path: str = "srs_template.yaml",
    ci_threshold: float = 0.7,
) -> dict[str, Callable]:
    """Build a handler dict for all tools (read + write).

    A set of write-capable manager tools (``plan_change``,
    ``select_assignee``, ``delegate_task``, ``accept_result``,
    ``compose_team``, ``escalate``, ``report_complete``,
    ``cleanup_fixed_bugs``, ``notify_analysts_confirmed``,
    ``fix_bugs_parallel``, ``set_log_config``, ``gates_pending``) is
    plugin-owned — they are no longer wired here; a plugin registers
    them (when installed) via the generic
    ``plugin.register_mcp_tools(storage, pp)`` call below.
    """
    _sd = source_dir or ""

    handlers = build_read_only_handlers(
        storage, methodology, source_dir, spawner, agent_for_compact, srs_template_path
    )
    handlers.update(
        {
            "write_element": lambda **kw: write_element_tool(
                storage, methodology, **kw
            ),
            "delete_element": lambda element_id, force=False: delete_element_tool(
                storage, element_id, force
            ),
            "add_relationship": lambda **kw: add_relationship_tool(
                storage, **kw, methodology=methodology
            ),
            "remove_relationship": lambda **kw: remove_relationship_tool(storage, **kw),
            "request_clarification": lambda question: request_clarification(question),
        }
    )
    add_question_tools_handlers(handlers, _sd)

    # Plugin-provided tools (discovered via hooks — cycle tools and
    # manager tools such as plan_change/select_assignee/delegate_task/
    # accept_result/compose_team/escalate/report_complete/
    # cleanup_fixed_bugs/notify_analysts_confirmed/fix_bugs_parallel/
    # set_log_config/gates_pending; see docs/PLUGINS.md).
    # Derive project path from source_dir: source_dir is typically
    #   "{project_path}/source", so parent is the project root.
    try:
        from pathlib import Path

        from src.hooks import get_plugins

        pp = str(Path(_sd).parent) if _sd else ""
        for plugin in get_plugins():
            try:
                extra = plugin.register_mcp_tools(storage, pp)
                if extra:
                    handlers.update(extra)
            except Exception:
                pass
    except ImportError:
        pass

    return handlers
