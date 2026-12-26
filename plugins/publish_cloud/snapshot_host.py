"""Read-only host adapter serving published snapshots to the real Spec Editor UI & Atlas plugin.

Avoids duplicating any frontend/Atlas rendering code on publish.spec-editor.com by
exposing the exact `GET /api/model/snapshot`, `GET /api/model/element/{id}`, and
read-only `POST /mcp` JSON-RPC contracts expected by `packages/frontend` and
`plugins/atlas/dist-plugin`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from src.tracing import implements_module

implements_module("COM-3234")

_REL_FIELDS = (
    "derived_from",
    "depends_on",
    "implements",
    "refines",
    "applies_to",
    "interacts_with",
    "measures",
    "violates",
    "references",
    "next_step",
    "triggers_on",
    "about",
    "includes",
    "covered_by",
)


def _extract_targets(value: Any) -> list[str]:
    targets: list[str] = []
    if isinstance(value, str) and value.strip():
        targets.append(value.strip())
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                targets.append(item.strip())
            elif isinstance(item, dict):
                tgt = item.get("target") or item.get("id")
                if isinstance(tgt, str) and tgt.strip():
                    targets.append(tgt.strip())
    return targets


_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    if not content.startswith("---"):
        return {}, content
    end = content.find("\n---", 3)
    if end == -1:
        return {}, content
    fm_text = content[3:end]
    body_start = end + 4
    if body_start < len(content) and content[body_start] == "\r":
        body_start += 1
    if body_start < len(content) and content[body_start] == "\n":
        body_start += 1
    body = content[body_start:]
    try:
        loaded = yaml.load(fm_text, Loader=_YAML_LOADER)
        meta = dict(loaded) if isinstance(loaded, dict) else {}
        return meta, body
    except Exception:
        return {}, body


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _parse_methodology(raw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    parsed: dict[str, Any] = {}
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = yaml.safe_load(raw)
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception:
            parsed = {}
    elif isinstance(raw, dict):
        parsed = raw

    raw_aspects = parsed.get("aspects")
    aspects_list: list[dict[str, Any]] = []
    if isinstance(raw_aspects, list):
        for item in raw_aspects:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("id") or "").strip().lower()
                if not name:
                    continue
                entry = _json_safe(dict(item))
                entry["name"] = name
                entry.setdefault("title", name.replace("_", " ").title())
                aspects_list.append(entry)
    elif isinstance(raw_aspects, dict):
        for k, v in raw_aspects.items():
            name = str(k).strip().lower()
            if not name:
                continue
            entry = _json_safe(dict(v)) if isinstance(v, dict) else {}
            entry["name"] = name
            entry.setdefault("title", name.replace("_", " ").title())
            aspects_list.append(entry)

    method = {
        "name": str(parsed.get("name") or "waterfall"),
        "version": str(parsed.get("version") or "1.0"),
        "description": str(parsed.get("description") or ""),
        "aspects": aspects_list,
        "common_attributes": _json_safe(parsed.get("common_attributes") or []),
        "roles": _json_safe(parsed.get("roles") or []),
    }
    return method, aspects_list


def _aspect_sort_key(name: str, order: list[str]) -> tuple[int, str]:
    if name == "sources":
        return (-1, name)
    if name == "implementation":
        return (1_000_000, name)
    if name in order:
        return (order.index(name), name)
    return (100_000, name)


def build_host_snapshot(
    snapshot_id: str,
    snapshot: dict[str, Any],
    snap_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build cached read-only HostSnapshot + MCP backing store from a published snapshot."""
    req_model = snapshot.get("requirements_model")
    raw_elements = req_model.get("elements") if isinstance(req_model, dict) else []
    if not isinstance(raw_elements, list):
        raw_elements = []

    methodology, method_aspects = _parse_methodology(
        req_model.get("methodology") if isinstance(req_model, dict) else None
    )
    method_aspect_map = {a["name"]: a for a in method_aspects}
    declared_order = [a["name"] for a in method_aspects]

    elements_by_id: dict[str, dict[str, Any]] = {}
    summary_by_id: dict[str, dict[str, Any]] = {}
    children_map: dict[str, list[str]] = {}
    aspect_counts: dict[str, int] = {}
    aspect_types: dict[str, list[str]] = {}
    raw_rels: list[tuple[str, str, str]] = []
    by_status: dict[str, int] = {}

    for entry in raw_elements:
        if not isinstance(entry, dict):
            continue
        rel_path = str(entry.get("path") or "entry").replace("\\", "/")
        parts = rel_path.split("/")
        if "_deleted" in parts:
            continue
        content = str(entry.get("content") or "")
        meta, body = _parse_frontmatter(content)
        safe_meta = _json_safe(meta)

        stem = Path(rel_path).stem
        eid = str(safe_meta.get("id") or entry.get("id") or stem).strip()
        if not eid or eid in elements_by_id:
            continue

        default_aspect = (
            parts[1]
            if len(parts) >= 3 and parts[0] == "aspects"
            else (parts[0] if len(parts) >= 2 else "model")
        )
        aspect = (
            str(safe_meta.get("aspect") or default_aspect).strip().lower() or "model"
        )
        if aspect in ("_deleted", "deleted"):
            continue
        element_type = (
            str(safe_meta.get("element_type") or "element").strip().lower() or "element"
        )
        title = str(safe_meta.get("title") or entry.get("title") or eid).strip()
        status = (
            str(safe_meta.get("status") or "reviewed").strip().lower() or "reviewed"
        )
        parent_raw = safe_meta.get("parent")
        parent = (
            str(parent_raw).strip()
            if isinstance(parent_raw, str) and parent_raw.strip()
            else None
        )
        tags = (
            [str(t) for t in safe_meta.get("tags", [])]
            if isinstance(safe_meta.get("tags"), list)
            else []
        )

        aspect_counts[aspect] = aspect_counts.get(aspect, 0) + 1
        by_status[status] = by_status.get(status, 0) + 1
        types_list = aspect_types.setdefault(aspect, [])
        if element_type not in types_list:
            types_list.append(element_type)

        projection: dict[str, Any] = {}
        for pkey in (
            "operations",
            "data_type",
            "required",
            "unique",
            "table_name",
            "change_request",
            "primary_key",
            "foreign_key",
            "primaryKey",
            "foreignKey",
            "er",
        ):
            pval = (
                safe_meta.get(pkey)
                if safe_meta.get(pkey) is not None
                else entry.get(pkey)
            )
            if pval is not None:
                projection[pkey] = _json_safe(pval)
        er_meta = (
            safe_meta.get("er")
            if isinstance(safe_meta.get("er"), dict)
            else entry.get("er")
        )
        if isinstance(er_meta, dict):
            for ek in ("primaryKey", "foreignKey"):
                if isinstance(er_meta.get(ek), bool):
                    projection[ek] = er_meta[ek]

        summary_by_id[eid] = {
            "id": eid,
            "aspect": aspect,
            "elementType": element_type,
            "title": title,
            "status": status,
            "parent": parent,
            "children": [],
            "tags": tags,
            "sourcePath": "",
            "projection": projection,
        }
        elements_by_id[eid] = {
            "id": eid,
            "aspect": aspect,
            "elementType": element_type,
            "title": title,
            "status": status,
            "parent": parent,
            "tags": tags,
            "frontMatter": safe_meta,
            "text": body,
            "path": rel_path,
            "outgoing": [],
            "incoming": [],
        }

        for rtype in _REL_FIELDS:
            for tgt in _extract_targets(safe_meta.get(rtype)):
                raw_rels.append((eid, rtype, tgt))
        rels_dict = safe_meta.get("relationships")
        if isinstance(rels_dict, dict):
            for rtype, rval in rels_dict.items():
                for tgt in _extract_targets(rval):
                    raw_rels.append((eid, str(rtype), tgt))

    # Populate same-aspect parent -> children
    for eid, s in summary_by_id.items():
        pid = s["parent"]
        if pid and pid in summary_by_id and summary_by_id[pid]["aspect"] == s["aspect"]:
            children_map.setdefault(pid, []).append(eid)
    for pid, kids in children_map.items():
        kids.sort()
        summary_by_id[pid]["children"] = kids

    # Build deduplicated relationship list matching live HostSnapshot schema
    known_ids = set(summary_by_id.keys())
    relationships: list[dict[str, Any]] = []
    seen_rels: set[tuple[str, str, str]] = set()
    linked_ids: set[str] = set()
    rel_idx_counter: dict[tuple[str, str, str], int] = {}

    for src, rtype, tgt in raw_rels:
        if tgt == src or rtype == "parent":
            continue
        key = (src, rtype, tgt)
        if key in seen_rels:
            continue
        seen_rels.add(key)
        idx = rel_idx_counter.get(key, 0)
        rel_idx_counter[key] = idx + 1
        unresolved = tgt not in known_ids
        rel_obj = {
            "id": f"{src}:{rtype}:{tgt}:{idx}",
            "source": src,
            "target": tgt,
            "relationshipType": rtype,
            "origin": "relationship",
            "unresolved": unresolved,
            "role": "relates_to",
        }
        relationships.append(rel_obj)
        if src in elements_by_id:
            elements_by_id[src]["outgoing"].append(
                {"type": rtype, "target": tgt, "unresolved": unresolved}
            )
            linked_ids.add(src)
        if tgt in elements_by_id:
            elements_by_id[tgt]["incoming"].append({"type": rtype, "source": src})
            linked_ids.add(tgt)

    # Order aspects using methodology order (matching Atlas UML 2.5.1 package diagram)
    all_aspect_names = sorted(
        set(aspect_counts.keys()) | set(method_aspect_map.keys()),
        key=lambda n: _aspect_sort_key(n, declared_order),
    )
    aspects_snapshot: list[dict[str, Any]] = []
    for name in all_aspect_names:
        count = aspect_counts.get(name, 0)
        if count == 0 and name not in method_aspect_map:
            continue
        m_entry = method_aspect_map.get(name, {})
        m_types = [
            str(t.get("name") or "")
            for t in (m_entry.get("element_types") or [])
            if isinstance(t, dict) and t.get("name")
        ]
        aspects_snapshot.append(
            {
                "id": name,
                "title": str(m_entry.get("title") or name.replace("_", " ").title()),
                "elementTypes": m_types or aspect_types.get(name, []),
                "elementCount": count,
                "kernelAdded": name == "sources",
                "defaultDiagram": str(m_entry.get("default_diagram") or "graph"),
            }
        )

    # Ensure methodology includes any aspect discovered in files so frontend tree shows it
    for a in aspects_snapshot:
        if a["id"] not in method_aspect_map:
            methodology["aspects"].append(
                {
                    "name": a["id"],
                    "title": a["title"],
                    "default_diagram": a["defaultDiagram"],
                    "element_types": [
                        {"name": t, "title": t.replace("_", " ").title()}
                        for t in a["elementTypes"]
                    ],
                }
            )

    repo_url = str((snap_meta or {}).get("repo_url") or snapshot.get("repo_url") or "")
    project_name = repo_url.rstrip("/").rsplit("/", 1)[-1] if repo_url else snapshot_id
    elements_list = sorted(summary_by_id.values(), key=lambda e: e["id"])
    revision = f"pub:{snapshot_id}"

    flat_snapshot = {
        "schemaVersion": 1,
        "projectName": project_name,
        "sourcePath": "",
        "revision": revision,
        "methodologyName": methodology["name"],
        "methodology": methodology,
        "aspects": aspects_snapshot,
        "elements": elements_list,
        "relationships": relationships,
        "codeLocations": [],
        "operationEvents": [],
        "diagnostics": [],
        "capture": {
            "sourceKind": "spec-editor",
            "durationMs": 0.0,
            "parallelWorkers": 1,
            "files": len(elements_list),
            "operationReferences": "none",
            "consistency": "consistent",
        },
    }

    tree_elements: list[dict[str, Any]] = []
    full_elements: list[dict[str, Any]] = []
    for s in elements_list:
        eid = s["id"]
        is_unlinked = eid not in linked_ids and not s["parent"] and not s["children"]
        tree_item = {
            "id": eid,
            "aspect": s["aspect"],
            "element_type": s["elementType"],
            "title": s["title"],
            "status": s["status"],
            "children": s["children"],
        }
        if s["parent"]:
            tree_item["parent"] = s["parent"]
        if is_unlinked:
            tree_item["is_unlinked"] = True
        tree_elements.append(tree_item)

        detail = elements_by_id[eid]
        full_item = dict(tree_item)
        full_item["tags"] = s["tags"]
        full_item["relationships"] = detail["outgoing"]
        full_elements.append(full_item)

    unlinked_count = sum(1 for e in tree_elements if e.get("is_unlinked"))

    return {
        "snapshot_id": snapshot_id,
        "project_name": project_name,
        "repo_url": repo_url,
        "flat_snapshot": flat_snapshot,
        "methodology": {**methodology, "project_name": project_name},
        "elements_by_id": elements_by_id,
        "summary_by_id": summary_by_id,
        "tree_elements": tree_elements,
        "full_elements": full_elements,
        "unlinked_count": unlinked_count,
        "by_status": by_status,
        "aspect_counts": aspect_counts,
    }


def _mcp_tool_ok(rpc_id: Any, data: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "isError": False,
        },
    }


def _mcp_tool_err(rpc_id: Any, code: str, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"error": code, "message": message}),
                }
            ],
            "isError": True,
        },
    }


def handle_readonly_mcp_rpc(
    host_data: dict[str, Any], rpc_body: dict[str, Any]
) -> dict[str, Any]:
    """Handle JSON-RPC 2.0 MCP calls against a read-only published snapshot."""
    rpc_id = rpc_body.get("id")
    method = str(rpc_body.get("method") or "")
    params = rpc_body.get("params") if isinstance(rpc_body.get("params"), dict) else {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "spec-editor-publish-readonly",
                    "version": "2.3.0",
                },
            },
        }
    if method == "notifications/initialized":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": []}}
    if method != "tools/call":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    tool = str(params.get("name") or "")
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}

    if tool == "get_methodology":
        return _mcp_tool_ok(rpc_id, host_data["methodology"])
    if tool == "get_project_info":
        return _mcp_tool_ok(
            rpc_id,
            {
                "project_key": host_data["snapshot_id"],
                "project_name": host_data["project_name"],
                "project_path": "",
                "repo_url": host_data["repo_url"],
                "read_only": True,
            },
        )
    if tool == "list_all_elements":
        fields = str(args.get("fields") or "")
        items = (
            host_data["tree_elements"]
            if fields == "tree"
            else host_data["full_elements"]
        )
        return _mcp_tool_ok(
            rpc_id,
            {
                "elements": items,
                "total": len(items),
                "unlinked_count": host_data["unlinked_count"],
                "suspect_count": 0,
                "next_offset": None,
            },
        )
    if tool in ("read_element", "load_card"):
        eid = str(args.get("element_id") or args.get("id") or "").strip()
        detail = host_data["elements_by_id"].get(eid)
        summary = host_data["summary_by_id"].get(eid)
        if detail is None or summary is None:
            return _mcp_tool_err(rpc_id, "not_found", f"Element not found: {eid}")
        return _mcp_tool_ok(
            rpc_id,
            {
                "id": eid,
                "title": detail["title"],
                "aspect": detail["aspect"],
                "element_type": detail["elementType"],
                "status": detail["status"],
                "parent": detail["parent"],
                "children": summary["children"],
                "tags": detail["tags"],
                "content": detail["text"],
                "body": detail["text"],
                "frontmatter": detail["frontMatter"],
                "relationships": detail["outgoing"],
                "outgoing_relationships": detail["outgoing"],
                "incoming_relationships": detail["incoming"],
                "read_only": True,
            },
        )
    if tool == "element_attributes":
        req_ids = args.get("element_ids")
        ids = req_ids if isinstance(req_ids, list) else []
        attrs: dict[str, Any] = {}
        for raw_id in ids:
            sid = str(raw_id)
            detail = host_data["elements_by_id"].get(sid)
            if detail is not None:
                attrs[sid] = detail["frontMatter"]
        return _mcp_tool_ok(rpc_id, {"attributes": attrs})
    if tool == "code_bindings":
        return _mcp_tool_ok(rpc_id, {"by_element": {}})
    if tool == "coverage_divergence":
        return _mcp_tool_ok(
            rpc_id,
            {"aspects": [], "summary": {}, "by_element": {}, "acceptance_counts": {}},
        )
    if tool == "get_metrics":
        return _mcp_tool_ok(
            rpc_id,
            {
                "total_elements": len(host_data["tree_elements"]),
                "by_status": host_data["by_status"],
                "by_aspect": host_data["aspect_counts"],
                "coverage_by_aspect": {},
            },
        )
    if tool == "validate_model":
        return _mcp_tool_ok(
            rpc_id, {"errors": [], "warnings": [], "summary": {"total": 0}}
        )
    if tool == "journal_query":
        return _mcp_tool_ok(rpc_id, {"events": [], "items": [], "truncated": False})
    if tool == "get_operation_log" or tool == "recent_events":
        return _mcp_tool_ok(rpc_id, {"events": [], "items": []})
    if tool in (
        "list_questions",
        "get_workspace_health",
        "get_delivery_status",
        "list_agents",
        "get_run_status",
        "get_inbox",
        "list_prepared_views",
        "list_releases",
        "duplication_report",
    ):
        return _mcp_tool_ok(
            rpc_id,
            {
                "items": [],
                "questions": [],
                "agents": [],
                "releases": [],
                "status": "read_only",
            },
        )

    return _mcp_tool_err(
        rpc_id,
        "read_only_snapshot",
        f"Published snapshots are read-only (tool: {tool}).",
    )
