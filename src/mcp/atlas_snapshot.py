"""HostSnapshot v2: the atlas model snapshot content and its per-revision gzip cache."""

import gzip
import json
import re
import time
from pathlib import Path
from typing import Any

from src.config.methodology import export_effective_methodology
from src.extensions import get_extension
from src.extensions.registry import has_extension
from src.mcp.runtime_tools import query_runtime
from src.storage.relationships import compute_suspect_state
from src.tracing import implements, implements_module

implements_module("COM-1522")


SCHEMA_PATH = Path(__file__).resolve().parent / "snapshot.schema.json"


@implements("COM-1617.pin_snapshot_version")
def _schema_version() -> int:
    """The inner snapshot schemaVersion const of the bundled plugin schema (never kept by hand)."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema["$defs"]["Snapshot"]["properties"]["schemaVersion"]["const"]


SCHEMA_VERSION = _schema_version()


@implements("COM-1585")
def _relationship_fields() -> tuple[str, ...]:
    """The plugin contract Relationship field names (never written by hand a second time)."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return tuple(schema["$defs"]["Relationship"]["properties"])


RELATIONSHIP_FIELDS = _relationship_fields()


def _contract_relationship(**values: Any) -> dict:
    """A relationship record holding exactly contract fields; an unknown key raises."""
    unknown = set(values) - set(RELATIONSHIP_FIELDS)
    if unknown:
        raise ValueError(f"not plugin contract Relationship fields: {sorted(unknown)}")
    return values


@implements("COM-1664", "COM-1617.pin_snapshot_version")
def check_bundle_version(plugin_dir: Path, schema_path: Path = SCHEMA_PATH) -> int:
    """Copy guard: the schema const must equal the version PROVENANCE.md declares.

    Reads the const from the crates schema (or the given schema file); a schema pinning
    no const raises ValueError, never KeyError. Runs before any deletion or extraction.



    """
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    const = (
        schema.get("$defs", {})
        .get("Snapshot", {})
        .get("properties", {})
        .get("schemaVersion", {})
        .get("const")
    )
    if const is None:
        raise ValueError("plugin docs schema pins no schemaVersion")
    m = re.search(
        r"Accepted snapshot schemaVersion: (\d+)",
        (plugin_dir / "PROVENANCE.md").read_text(encoding="utf-8"),
    )
    declared = int(m.group(1)) if m else None
    if declared != const:
        raise ValueError(
            f"atlas bundle version mismatch: schema const {const}, declared accepted {declared}"
        )
    return const


def _projection_keys() -> frozenset[str]:
    """ProjectionInputs.properties of the exported schema (never kept by hand)."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return frozenset(schema["$defs"]["ProjectionInputs"]["properties"])


def _projection(attributes: dict, keys: frozenset[str]) -> dict:
    """Schema-allowed attributes; primaryKey/foreignKey from ``er``, else the snake_case pair."""
    out = {k: v for k, v in attributes.items() if k in keys}
    er = attributes.get("er")
    er = er if isinstance(er, dict) else {}
    for camel, snake in (("primaryKey", "primary_key"), ("foreignKey", "foreign_key")):
        value = er.get(camel, er.get(snake, attributes.get(snake)))
        if camel in keys and value is not None:
            out[camel] = value
    return out


_OPERATION_EVENT_LIMIT = 2000


@implements("COM-1587.emit_code_locations")
def _code_locations(project_path: Path, known: set[str]) -> list[dict]:
    """Where each element is implemented, from the held code index (never a rescan)."""
    delivery = get_extension("delivery")
    try:
        from src.code_index.bindings import held_index

        # The marker scan is validated against file stats, so a file written since the
        # delivery index was last refreshed (it follows commits) still places its element.
        index = {k: list(v) for k, v in held_index(project_path).items()}
        roots = {}
        if has_extension("delivery"):
            state = delivery.code_bindings_index(project_path)
            roots = state.roots
            merged = {k: list(v) for k, v in state.index.items()}
            for element_id, found in index.items():
                known_paths = [a.rel_path for a in merged.get(element_id, [])]
                merged.setdefault(element_id, []).extend(
                    b
                    for b in found
                    if not any(
                        b.rel_path == p or b.rel_path.endswith("/" + p)
                        for p in known_paths
                    )
                )
            index = merged
    except Exception:
        return []
    out: list[dict] = []
    availability_cache: dict[tuple[str, str], str] = {}
    for element_id in sorted(index):
        if element_id not in known:
            continue
        for ann in index.get(element_id, []) or []:
            cache_key = (ann.repo_label, ann.rel_path)
            availability = availability_cache.get(cache_key)
            if availability is None:
                availability = (
                    "present"
                    if (
                        Path(roots.get(ann.repo_label, project_path)) / ann.rel_path
                    ).is_file()
                    else "missing"
                )
                availability_cache[cache_key] = availability
            out.append(
                {
                    "elementId": element_id,
                    "path": ann.rel_path,
                    "line": ann.line,
                    "symbol": ann.symbol,
                    "repoLabel": ann.repo_label,
                    "confirmed": ann.confirmed,
                    "availability": availability,
                }
            )
    return out


@implements("REQ-233")
def _operation_events(project_path: Path, known: set[str]) -> list[dict]:
    """The newest run-time operation events of elements in the model, for the traces representation."""
    result = query_runtime(project_path, limit=_OPERATION_EVENT_LIMIT)
    return [
        {
            "elementId": e["element_id"],
            "operation": e.get("operation"),
            "event": e.get("event"),
            "level": e.get("level"),
            "outcome": e.get("outcome"),
            "runId": e.get("run_id"),
            "ts": e.get("ts"),
        }
        for e in result.get("events", [])
        if e.get("element_id") in known
    ]


_SNAKE_KEYS = {
    "elementTypes": "element_types",
    "relationshipTypes": "relationship_types",
    "sourceAspects": "source_aspects",
    "targetAspects": "target_aspects",
    "defaultDiagram": "default_diagram",
    "commonAttributes": "common_attributes",
}


def _contract_methodology(value: Any) -> Any:
    """The effective methodology with the viz-core EffectiveMethodology (snake_case) keys."""
    if isinstance(value, dict):
        return {
            _SNAKE_KEYS.get(k, k): _contract_methodology(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_contract_methodology(v) for v in value]
    return value


@implements("COM-1586.emit_capture_info")
def emit_capture_info(started: float, locations: list[dict]) -> dict:
    """The plugin contract CaptureInfo of this build."""
    return {
        "durationMs": (time.perf_counter() - started) * 1000,
        "files": len({loc["path"] for loc in locations}),
        "parallelWorkers": 1,
        "consistency": "consistent",
        "operationReferences": "none",
        "sourceKind": "spec-editor",
    }


@implements("COM-1522.build_snapshot_content", "COM-1585", "REQ-233")
def build_snapshot_content(storage: Any, methodology: Any, project_path: Path) -> dict:
    """Build the HostSnapshot v2 dict of one consistent storage revision."""
    revision = storage.model_revision()
    summaries = storage.list_all()
    if storage.model_revision() != revision:  # a write raced the read
        revision = storage.model_revision()
        summaries = storage.list_all()
    ids = {s.id for s in summaries}
    # The held code index may be cold (a one-off scan); it is not part of the measured build.
    locations = _code_locations(project_path, ids)
    operation_events = _operation_events(project_path, ids)
    t0 = time.perf_counter()

    effective = export_effective_methodology(methodology)
    counts: dict[str, int] = {}
    for s in summaries:
        counts[s.aspect] = counts.get(s.aspect, 0) + 1
    aspects = [
        {
            "id": a["name"],
            "title": a.get("title", a["name"]),
            "elementTypes": [et["name"] for et in a.get("elementTypes", [])],
            "elementCount": counts.get(a["name"], 0),
            "kernelAdded": a.get("kernelAdded", False),
            "defaultDiagram": a.get("defaultDiagram"),
        }
        for a in effective["aspects"]
    ]

    projection_keys = _projection_keys()
    elements: list[dict] = []
    relationships: list[dict] = []
    diagnostics: list[dict] = []
    version_map = {s.id: s.content_hash for s in summaries}
    for s in summaries:
        elements.append(
            {
                "id": s.id,
                "aspect": s.aspect,
                "elementType": s.element_type,
                "title": s.title,
                "status": getattr(s.status, "value", s.status),
                "parent": s.parent,
                "children": list(s.children),
                "tags": list(s.tags),
                "sourcePath": getattr(s, "source_path", None) or "",
                "projection": _projection(s.attributes, projection_keys),
            }
        )
        for rel_type, entries in s.relationships.items():
            for n, entry in enumerate(entries):
                unresolved = entry.target not in ids
                record = _contract_relationship(
                    id=entry.record_id or f"{s.id}:{rel_type}:{entry.target}:{n}",
                    source=s.id,
                    target=entry.target,
                    relationshipType=rel_type,
                    origin="relationship",
                    # viz-core rejects records whose flag disagrees with loaded targets.
                    unresolved=unresolved,
                )
                if entry.role:
                    record["role"] = entry.role
                state = compute_suspect_state(
                    entry,
                    source_id=s.id,
                    target_id=entry.target,
                    version_map=version_map,
                )
                if state["suspect"]:
                    record["metadata"] = state
                relationships.append(record)
                if unresolved:
                    diagnostics.append(
                        {
                            "code": "dangling_relationship",
                            "sourcePath": getattr(s, "source_path", None) or "",
                            "message": f"{s.id} -> {entry.target} ({rel_type}) has no target",
                        }
                    )

    return {
        "schemaVersion": SCHEMA_VERSION,
        "projectName": project_path.name,
        "sourcePath": str(project_path / "source"),
        "revision": revision,
        "methodologyName": effective["name"],
        "methodology": _contract_methodology(effective),
        "aspects": aspects,
        "elements": elements,
        "relationships": relationships,
        "codeLocations": locations,
        "operationEvents": operation_events,
        "diagnostics": diagnostics,
        "capture": emit_capture_info(t0, locations),
    }


def validate_snapshot(content: dict) -> None:
    """Raise ``ValueError`` naming the element id and field path of each schema violation."""
    import jsonschema

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(
        {**schema["$defs"]["Snapshot"], "$defs": schema["$defs"]}
    )
    lines = []
    for err in sorted(
        validator.iter_errors(content), key=lambda e: list(map(str, e.absolute_path))
    ):
        path = list(err.absolute_path)
        element_id = ""
        if len(path) > 1 and path[0] == "elements" and isinstance(path[1], int):
            element_id = str(content["elements"][path[1]].get("id", ""))
        field = ".".join(str(p) for p in path) or "<root>"
        lines.append(f"{element_id or '-'}: {field}: {err.message}")
    if lines:
        raise ValueError("snapshot violates snapshot.schema.json:\n" + "\n".join(lines))


#: project path -> (revision, gzip bytes)
_CACHE: dict[str, tuple[str, bytes]] = {}


def snapshot_bytes(
    storage: Any, methodology: Any, project_path: Path
) -> tuple[str, bytes]:
    """``(revision, gzip body)``, rebuilt only when the storage revision changed."""
    key = str(project_path)
    revision = storage.model_revision()
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == revision:
        return cached
    content = build_snapshot_content(storage, methodology, project_path)
    body = gzip.compress(
        json.dumps(content, separators=(",", ":")).encode("utf-8"), compresslevel=1
    )
    _CACHE[key] = (content["revision"], body)
    return _CACHE[key]


@implements("COM-1523")
def build_element_detail(storage: Any, element_id: str) -> dict:
    """Lazy detail of one element: attributes, front matter, provenance, text."""
    element = storage.read_element(element_id)  # KeyError when absent
    dump = element.model_dump(mode="json")
    text = dump.pop("content", "")
    return {
        "id": element.id,
        "attributes": dump.pop("attributes", {}),
        "provenance": dump.pop("provenance", None),
        "frontMatter": dump,
        "text": text,
    }
