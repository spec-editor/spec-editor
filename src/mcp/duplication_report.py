"""Read-only duplication report builder for MCP tool ``duplication_report``.

Aggregates persisted duplication findings and time-series metrics history (when
present), computes project-level and per-module duplication numbers (copy share,
multi-place rule count, conflict count), normalizes duplication groups, and
renders the formatted text report.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from pathlib import Path
from typing import Any

from src.code_index.bindings import refresh_held_index
from src.code_index.markers import code_file_types, resolve_code_roots
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module

implements_module("CON-215")

_TEST_OR_MIGRATION_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|e2e|specs?|migrations?|alembic)(?:/|$)"
    r"|(?:^|/)(?:test_[^/]+|conftest\.py|[^/]+\.(?:test|spec)\.[^/]+)$",
    re.IGNORECASE,
)
_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".mjs", ".rs"})
_WORD_RE = re.compile(r"[a-z0-9]+")
_NEGATION_TOKENS = frozenset(
    {
        "not",
        "never",
        "no",
        "without",
        "forbid",
        "forbidden",
        "refuse",
        "deny",
        "mustnt",
        "cannot",
    }
)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "this",
        "to",
        "with",
        "when",
    }
)


def _norm_rel(raw: str) -> str:
    cleaned = str(raw or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _format_pct(share: float) -> str:
    pct = max(0.0, float(share)) * 100.0
    txt = f"{pct:.1f}".rstrip("0").rstrip(".")
    return f"{txt or '0'}%"


def _is_significant_line(line: str) -> bool:
    s = line.strip()
    if not s or len(s) < 3:
        return False
    if s.startswith(("#", "//", "/*", "*", "*/", '"""', "'''")):
        return False
    if s in ("{", "}", "};", ");", ")", "]", "else:", "try:", "finally:", "pass"):
        return False
    return True


def _collect_source_files(root: Path) -> list[tuple[str, Path]]:
    from src.link_drift import _walk_pruned

    allowed = code_file_types(root) & _CODE_SUFFIXES
    seen: set[str] = set()
    files: list[tuple[str, Path]] = []
    for code_root in resolve_code_roots(root):
        base = root if code_root.is_relative_to(root) else code_root
        for path in _walk_pruned(code_root):
            if path.suffix not in allowed:
                continue
            rel = _norm_rel(path.relative_to(base).as_posix())
            if not rel or rel in seen or _TEST_OR_MIGRATION_RE.search(rel):
                continue
            seen.add(rel)
            files.append((rel, path))
    files.sort(key=lambda item: item[0])
    return files


def _try_import(module_name: str) -> Any | None:
    try:
        return importlib.import_module(module_name)
    except Exception:
        return None


def _read_json_candidates(root: Path, rel_paths: tuple[str, ...]) -> Any | None:
    for rel in rel_paths:
        candidate = root / rel
        if candidate.is_file():
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except Exception:
                continue
    return None


def _load_persisted_findings(root: Path) -> tuple[bool, list[dict[str, Any]]]:
    store_mod = _try_import("src.code_index.duplication_store")
    if store_mod is not None:
        has_fn = getattr(store_mod, "has_persisted_findings", None)
        store_present = bool(has_fn(root)) if callable(has_fn) else None
        if store_present is not False:
            for fn_name in (
                "load_duplication_findings",
                "list_duplication_findings",
                "read_duplication_findings",
                "get_duplication_findings",
            ):
                fn = getattr(store_mod, fn_name, None)
                if callable(fn):
                    try:
                        raw = fn(root)
                        if isinstance(raw, list) and (raw or store_present is True):
                            return True, [dict(x) for x in raw if isinstance(x, dict)]
                        if isinstance(raw, dict):
                            items = (
                                raw.get("findings")
                                if isinstance(raw.get("findings"), list)
                                else raw.get("groups")
                            )
                            if isinstance(items, list) and (
                                items or store_present is True
                            ):
                                return True, [
                                    dict(x) for x in items if isinstance(x, dict)
                                ]
                    except Exception:
                        pass
    disk = _read_json_candidates(
        root,
        (
            ".spec-editor/duplication_findings.json",
            ".spec-editor/duplication/findings.json",
            "runtime/duplication_findings.json",
        ),
    )
    if isinstance(disk, list):
        return True, [dict(x) for x in disk if isinstance(x, dict)]
    if isinstance(disk, dict):
        items = (
            disk.get("findings")
            if isinstance(disk.get("findings"), list)
            else disk.get("groups")
        )
        if isinstance(items, list):
            return True, [dict(x) for x in items if isinstance(x, dict)]
    return False, []


def _load_metrics_history(root: Path) -> list[dict[str, Any]]:
    store_mod = _try_import("src.code_index.duplication_store")
    if store_mod is not None:
        for fn_name in (
            "load_duplication_metrics_history",
            "read_duplication_metrics_history",
            "list_duplication_metrics_history",
            "get_duplication_metrics_history",
            "duplication_metrics_history",
        ):
            fn = getattr(store_mod, fn_name, None)
            if callable(fn):
                try:
                    raw = fn(root)
                    if isinstance(raw, list) and raw:
                        return [dict(x) for x in raw if isinstance(x, dict)]
                    if (
                        isinstance(raw, dict)
                        and isinstance(raw.get("history"), list)
                        and raw["history"]
                    ):
                        return [dict(x) for x in raw["history"] if isinstance(x, dict)]
                except Exception:
                    pass
    disk = _read_json_candidates(
        root,
        (
            ".spec-editor/duplication_metrics.json",
            ".spec-editor/duplication_history.json",
            ".spec-editor/duplication/metrics_history.json",
            "runtime/duplication_metrics.json",
        ),
    )
    if isinstance(disk, list):
        return [dict(x) for x in disk if isinstance(x, dict)]
    if isinstance(disk, dict) and isinstance(disk.get("history"), list):
        return [dict(x) for x in disk["history"] if isinstance(x, dict)]

    try:
        from src.mcp.journal_tools import journal_query

        res = journal_query(
            root,
            kinds=[
                "duplication/metrics",
                "duplication/metrics-history",
                "delivery/duplication-metrics",
            ],
            order="asc",
            limit=200,
        )
        events = res.get("events") if isinstance(res, dict) else None
        if isinstance(events, list) and events:
            out: list[dict[str, Any]] = []
            for ev in events:
                if not isinstance(ev, dict):
                    continue
                payload = ev.get("payload")
                entry = dict(payload) if isinstance(payload, dict) else {}
                if "ts" not in entry and isinstance(ev.get("ts"), str):
                    entry["ts"] = ev["ts"]
                out.append(entry)
            return out
    except Exception:
        pass
    return []


def _rule_tokens(text: str) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    words = _WORD_RE.findall(text.lower())
    core = frozenset(
        w
        for w in words
        if w not in _STOPWORDS and w not in _NEGATION_TOKENS and not w.isdigit()
    )
    negs = frozenset(w for w in words if w in _NEGATION_TOKENS)
    nums = frozenset(_NUMBER_RE.findall(text))
    return core, negs, nums


def _lightweight_detect(
    root: Path,
    elements: list[Any],
    marker_index: dict[str, list[Any]],
    source_files: list[tuple[str, Path]],
    file_sig_lines: dict[str, list[tuple[int, str]]],
    *,
    min_lines: int = 8,
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    file_to_elements: dict[str, set[str]] = {}
    element_to_places: dict[str, list[dict[str, Any]]] = {}
    for key, bindings in marker_index.items():
        base_id = key.split(".", 1)[0]
        for b in bindings:
            rel = _norm_rel(b.rel_path)
            if _TEST_OR_MIGRATION_RE.search(rel):
                continue
            file_to_elements.setdefault(rel, set()).add(base_id)
            element_to_places.setdefault(base_id, []).append(
                {
                    "path": rel,
                    "start_line": int(b.line),
                    "end_line": int(b.line),
                    "symbol": str(b.symbol or ""),
                    "element_id": base_id,
                }
            )

    # 1. Exact copied code blocks (>= min_lines significant lines across distinct files)
    if len(source_files) <= 200:
        windows: dict[tuple[str, ...], list[tuple[str, int, int, str]]] = {}
        for rel, _ in source_files:
            sig = file_sig_lines.get(rel, [])
            if len(sig) < min_lines:
                continue
            norm_lines = [line.strip() for _, line in sig]
            for idx in range(len(sig) - min_lines + 1):
                win = tuple(norm_lines[idx : idx + min_lines])
                start_ln = sig[idx][0]
                end_ln = sig[idx + min_lines - 1][0]
                after = (
                    norm_lines[idx + min_lines] if idx + min_lines < len(sig) else ""
                )
                windows.setdefault(win, []).append((rel, start_ln, end_ln, after))

        seen_pair_spans: set[tuple[str, ...]] = set()
        for win, occs in windows.items():
            distinct_files = {o[0] for o in occs}
            if len(distinct_files) < 2:
                continue
            by_file: dict[str, tuple[str, int, int, str]] = {}
            for occ in occs:
                by_file.setdefault(occ[0], occ)
            file_key = tuple(sorted(by_file))
            if file_key in seen_pair_spans:
                continue
            seen_pair_spans.add(file_key)
            digest = hashlib.sha1("\n".join(win).encode("utf-8")).hexdigest()[:10]
            places = [
                {"path": f, "start_line": s, "end_line": e}
                for f, (_, s, e, _) in sorted(by_file.items())
            ]
            linked = sorted(
                {eid for f in by_file for eid in file_to_elements.get(f, ())}
            )
            tail_variants = {o[3] for o in by_file.values() if o[3]}
            conflict = len(tail_variants) > 1
            groups.append(
                {
                    "id": f"DUP-CODE-{digest}",
                    "kind": "code_block",
                    "title": f"Copied block ({win[0][:48]})",
                    "conflict": conflict,
                    "elements": linked,
                    "code_places": places,
                }
            )

    # 2. Duplicate active model rules
    active_rules = [
        el
        for el in elements
        if getattr(el, "status", "") != "deprecated"
        and getattr(el, "aspect", "") != "sources"
    ]
    if len(active_rules) <= 300:
        paired: set[str] = set()
        tokenized = [
            (
                el,
                _rule_tokens(
                    f"{getattr(el, 'title', '')} {getattr(el, 'content', '')}"
                ),
            )
            for el in active_rules
        ]
        for i, (el_a, (core_a, neg_a, num_a)) in enumerate(tokenized):
            if el_a.id in paired or len(core_a) < 3:
                continue
            cluster = [el_a]
            negs = [neg_a]
            nums = [num_a]
            for j in range(i + 1, len(tokenized)):
                el_b, (core_b, neg_b, num_b) = tokenized[j]
                if el_b.id in paired or len(core_b) < 3:
                    continue
                union = len(core_a | core_b)
                sim = len(core_a & core_b) / union if union else 0.0
                if sim >= 0.65:
                    cluster.append(el_b)
                    negs.append(neg_b)
                    nums.append(num_b)
            if len(cluster) >= 2:
                ids = sorted(c.id for c in cluster)
                paired.update(ids)
                conflict = len({bool(n) for n in negs}) > 1 or (
                    len({n for n in nums if n}) > 1
                )
                places = [p for eid in ids for p in element_to_places.get(eid, [])]
                digest = hashlib.sha1(",".join(ids).encode("utf-8")).hexdigest()[:10]
                groups.append(
                    {
                        "id": f"DUP-RULE-{digest}",
                        "kind": "model_rule",
                        "title": getattr(cluster[0], "title", ids[0]) or ids[0],
                        "conflict": conflict,
                        "elements": ids,
                        "code_places": places,
                    }
                )
    return groups


def _normalize_place(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, str):
        part = raw.strip()
        if not part:
            return None
        if ":" in part:
            path_part, span = part.rsplit(":", 1)
            nums = [int(x) for x in re.findall(r"\d+", span)]
            start = nums[0] if nums else 1
            end = nums[1] if len(nums) > 1 else start
            return {
                "path": _norm_rel(path_part),
                "start_line": start,
                "end_line": max(start, end),
                "lines": max(1, max(start, end) - start + 1),
            }
        return {"path": _norm_rel(part), "start_line": 1, "end_line": 1, "lines": 1}
    if not isinstance(raw, dict):
        return None
    path = _norm_rel(raw.get("path") or raw.get("file_path") or raw.get("file") or "")
    if not path:
        return None
    start = int(raw.get("start_line") or raw.get("startLine") or raw.get("line") or 1)
    end = int(raw.get("end_line") or raw.get("endLine") or start)
    if end < start:
        end = start
    lines = int(raw.get("lines") or max(1, end - start + 1))
    out: dict[str, Any] = dict(raw)
    out.update(
        {
            "path": path,
            "start_line": start,
            "end_line": end,
            "lines": lines,
        }
    )
    return out


def _first_list(raw: dict[str, Any], keys: tuple[str, ...]) -> list[Any]:
    for key in keys:
        val = raw.get(key)
        if isinstance(val, list):
            return val
    return []


def _normalize_group(raw: dict[str, Any], index: int) -> dict[str, Any]:
    raw_elements = _first_list(raw, ("elements", "linked_elements", "element_ids"))
    elements = list(dict.fromkeys(str(e) for e in raw_elements if e))
    raw_places = _first_list(raw, ("code_places", "places", "locations", "copies"))
    places = [p for p in (_normalize_place(x) for x in raw_places) if p is not None]
    for p in places:
        eid = p.get("element_id")
        if isinstance(eid, str) and eid and eid not in elements:
            elements.append(eid)

    kind = str(
        raw.get("kind")
        or ("model_rule" if len(elements) >= 2 and not places else "code_block")
    )
    conflict = bool(
        raw.get("conflict")
        or raw.get("is_conflict")
        or raw.get("has_conflict")
        or raw.get("conflict_status") == "conflict"
    )
    gid = str(
        raw.get("id")
        or raw.get("finding_id")
        or raw.get("group_id")
        or f"DUP-{index + 1:03d}"
    )
    title = str(
        raw.get("title")
        or raw.get("rule")
        or raw.get("summary")
        or (elements[0] if elements else gid)
    )
    out = dict(raw)
    out.update(
        {
            "id": gid,
            "kind": kind,
            "title": title,
            "conflict": conflict,
            "conflict_status": "conflict" if conflict else "consistent",
            "elements": elements,
            "linked_elements": elements,
            "code_places": places,
            "places": places,
        }
    )
    return out


def _merged_span_count(
    spans: list[tuple[int, int]], sig_line_numbers: set[int] | None
) -> int:
    if not spans:
        return 0
    ordered = sorted((max(1, s), max(s, e)) for s, e in spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe + 1:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    if sig_line_numbers is not None:
        return sum(1 for ln in sig_line_numbers if any(s <= ln <= e for s, e in merged))
    return sum(e - s + 1 for s, e in merged)


def _is_multi_place_rule_group(group: dict[str, Any]) -> bool:
    if group.get("kind") in ("model_rule", "rule"):
        return True
    elements = group.get("elements") or []
    places = group.get("code_places") or []
    return bool(elements) and (len(places) >= 2 or len(elements) >= 2)


@implements("CON-215")
def format_duplication_text_report(report: dict[str, Any]) -> str:
    """Format project/module duplication numbers and groups into a plain-text report."""
    proj = report.get("project") or {}
    lines = [
        "Duplication Report",
        (
            f"Project: {_format_pct(float(proj.get('copy_share', 0.0)))} copy share "
            f"({int(proj.get('copied_lines', 0))}/{int(proj.get('total_lines', 0))} lines) · "
            f"{int(proj.get('multi_place_rule_count', 0))} multi-place rules · "
            f"{int(proj.get('conflict_count', 0))} conflicts"
        ),
    ]
    modules = report.get("modules") or []
    lines.append("")
    lines.append("Modules:")
    if modules:
        for mod in modules:
            mid = mod.get("module_id") or ""
            title = mod.get("title") or ""
            header = f"{mid} ({title})" if title else str(mid)
            lines.append(
                f"- {header}: {_format_pct(float(mod.get('copy_share', 0.0)))} copy share · "
                f"{int(mod.get('multi_place_rule_count', 0))} multi-place rules · "
                f"{int(mod.get('conflict_count', 0))} conflicts"
            )
    else:
        lines.append("- none")

    groups = report.get("groups") or []
    lines.append("")
    lines.append(f"Groups ({len(groups)}):")
    if groups:
        for grp in groups:
            els = ", ".join(grp.get("elements") or []) or "none"
            places_str = (
                ", ".join(
                    f"{p['path']}:{p['start_line']}-{p['end_line']}"
                    for p in (grp.get("code_places") or [])
                )
                or "none"
            )
            lines.append(
                f"- [{grp['id']}] {grp['title']} | kind: {grp['kind']} | "
                f"status: {grp['conflict_status']} | elements: {els} | places: {places_str}"
            )
    else:
        lines.append("- none")
    return "\n".join(lines)


@implements("CON-215", "CON-215.duplication_report")
def build_duplication_report(
    project_path: str | Path,
    *,
    storage: Any = None,
    module_id: str = "",
) -> dict[str, Any]:
    """Build project-level and per-module duplication metrics, groups, history, and text report."""
    root = Path(project_path).resolve()
    if not root.is_dir():
        return {"error": f"Project directory not found: {project_path}"}

    store = storage
    if store is None:
        try:
            store = shared_storage(root)
        except Exception:
            store = None

    summaries: list[Any] = []
    if store is not None and hasattr(store, "list_all"):
        try:
            summaries = list(store.list_all())
        except Exception:
            summaries = []

    elements_by_id: dict[str, Any] = {}
    for s in summaries:
        eid = getattr(s, "id", None)
        if eid:
            elements_by_id[eid] = s

    source_files = _collect_source_files(root)
    file_sig_lines: dict[str, list[tuple[int, str]]] = {}
    for rel, path in source_files:
        try:
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        file_sig_lines[rel] = [
            (lineno, line)
            for lineno, line in enumerate(raw_text.splitlines(), start=1)
            if _is_significant_line(line)
        ]

    try:
        marker_index = refresh_held_index(root)
    except Exception:
        marker_index = {}

    has_persisted, raw_groups = _load_persisted_findings(root)
    if not has_persisted:
        dup_mod = _try_import("src.code_index.duplication")
        scan_fn = getattr(dup_mod, "scan_duplications", None) if dup_mod else None
        if callable(scan_fn) and len(source_files) <= 200:
            try:
                scanned = scan_fn(root, store)
                if isinstance(scanned, dict):
                    cand = (
                        scanned.get("groups")
                        if isinstance(scanned.get("groups"), list)
                        else scanned.get("findings")
                    )
                    if isinstance(cand, list):
                        raw_groups = [dict(x) for x in cand if isinstance(x, dict)]
                        has_persisted = True
            except Exception:
                pass
        if not has_persisted:
            full_elements = []
            if (
                len(summaries) <= 300
                and store is not None
                and hasattr(store, "read_element")
            ):
                for s in summaries:
                    el = store.read_element(s.id)
                    if el is not None:
                        full_elements.append(el)
            else:
                full_elements = summaries
            raw_groups = _lightweight_detect(
                root, full_elements, marker_index, source_files, file_sig_lines
            )

    groups = [_normalize_group(g, idx) for idx, g in enumerate(raw_groups)]

    # Map elements and files to enclosing modules (aspect == "modules", element_type == "module")
    modules_by_id: dict[str, Any] = {
        eid: el
        for eid, el in elements_by_id.items()
        if getattr(el, "aspect", "") in ("", "modules")
        and (
            getattr(el, "element_type", "") == "module"
            or (not getattr(el, "element_type", "") and eid.startswith("MOD-"))
        )
        and str(getattr(el, "status", "")) != "deprecated"
    }

    def _enclosing_module(eid: str) -> str | None:
        seen: set[str] = set()
        cur: str | None = eid
        while cur and cur not in seen:
            seen.add(cur)
            if cur in modules_by_id:
                return cur
            el = elements_by_id.get(cur)
            cur = getattr(el, "parent", None) if el is not None else None
        return None

    element_modules: dict[str, set[str]] = {}
    for eid, el in elements_by_id.items():
        mod = _enclosing_module(eid)
        if mod:
            element_modules.setdefault(eid, set()).add(mod)
        attrs = getattr(el, "attributes", None) or {}
        est = attrs.get("estimate") if isinstance(attrs, dict) else None
        if isinstance(est, dict) and isinstance(est.get("modules"), list):
            for m in est["modules"]:
                if m in modules_by_id:
                    element_modules.setdefault(eid, set()).add(m)
        rels = getattr(el, "relationships", None) or {}
        if isinstance(rels, dict):
            for rel_list in rels.values():
                for r in rel_list or []:
                    target = (
                        r.get("target")
                        if isinstance(r, dict)
                        else getattr(r, "target", None)
                    )
                    if isinstance(target, str):
                        tmod = _enclosing_module(target)
                        if tmod:
                            element_modules.setdefault(eid, set()).add(tmod)

    file_modules: dict[str, set[str]] = {}
    for key, bindings in marker_index.items():
        base_id = key.split(".", 1)[0]
        mods = element_modules.get(base_id, set())
        if not mods:
            continue
        for b in bindings:
            rel = _norm_rel(b.rel_path)
            if not _TEST_OR_MIGRATION_RE.search(rel):
                file_modules.setdefault(rel, set()).update(mods)

    for grp in groups:
        g_mods = {m for eid in grp["elements"] for m in element_modules.get(eid, ())}
        for p in grp["code_places"]:
            if g_mods:
                file_modules.setdefault(p["path"], set()).update(g_mods)
            else:
                g_mods.update(file_modules.get(p["path"], ()))
        grp["modules"] = sorted(g_mods)

    def _compute_metrics(
        scoped_groups: list[dict[str, Any]],
        scoped_files: set[str] | None,
    ) -> dict[str, Any]:
        spans_by_file: dict[str, list[tuple[int, int]]] = {}
        for grp in scoped_groups:
            if grp["kind"] not in ("code_block", "code") and not grp["code_places"]:
                continue
            if len(grp["code_places"]) < 2 and grp["kind"] not in (
                "code_block",
                "code",
            ):
                continue
            for p in grp["code_places"]:
                path = p["path"]
                if scoped_files is not None and path not in scoped_files:
                    continue
                if _TEST_OR_MIGRATION_RE.search(path):
                    continue
                spans_by_file.setdefault(path, []).append(
                    (int(p["start_line"]), int(p["end_line"]))
                )

        if scoped_files is None:
            relevant_files = set(file_sig_lines.keys()) | set(spans_by_file.keys())
        else:
            relevant_files = set(scoped_files)

        total_lines = 0
        copied_lines = 0
        for fpath in relevant_files:
            sig = file_sig_lines.get(fpath)
            sig_nums = {ln for ln, _ in sig} if sig is not None else None
            c_lines = _merged_span_count(spans_by_file.get(fpath, []), sig_nums)
            f_total = len(sig) if sig is not None else c_lines
            total_lines += max(f_total, c_lines)
            copied_lines += c_lines

        copy_share = round(copied_lines / total_lines, 4) if total_lines > 0 else 0.0
        multi_place = sum(1 for grp in scoped_groups if _is_multi_place_rule_group(grp))
        conflicts = sum(1 for grp in scoped_groups if grp.get("conflict"))
        return {
            "copy_share": copy_share,
            "copied_lines": copied_lines,
            "total_lines": total_lines,
            "multi_place_rule_count": multi_place,
            "conflict_count": conflicts,
        }

    project_metrics = _compute_metrics(groups, None)

    module_entries: list[dict[str, Any]] = []
    for mid in sorted(modules_by_id):
        if module_id and mid != module_id:
            continue
        mod_el = modules_by_id[mid]
        m_files = {f for f, mods in file_modules.items() if mid in mods}
        m_groups = [g for g in groups if mid in (g.get("modules") or ())]
        m_metrics = _compute_metrics(m_groups, m_files)
        module_entries.append(
            {
                "module_id": mid,
                "title": getattr(mod_el, "title", "") or "",
                **m_metrics,
            }
        )

    visible_groups = (
        [g for g in groups if module_id in (g.get("modules") or ())]
        if module_id
        else groups
    )
    history = _load_metrics_history(root)

    report: dict[str, Any] = {
        "project": project_metrics,
        "modules": module_entries,
        "groups": visible_groups,
        "findings": visible_groups,
        "history": history,
    }
    report["text_report"] = format_duplication_text_report(report)
    return report


@implements("COM-2974", "COM-2974.impact_report_tool")
def impact_report_tool(
    project_path: str,
    since: str = "HEAD",
    *,
    storage: Any = None,
) -> dict[str, Any]:
    """Read-only MCP tool exposing the shared impact_report helper."""
    from src.code_index.impact import impact_report

    return impact_report(project_path, since=since or "HEAD", storage=storage)


@implements("COM-3066", "COM-3067", "COM-3068")
def duplication_scan_tool(
    project_path: str,
    min_lines: int = 8,
    code_dir: str = "",
    *,
    storage: Any = None,
) -> dict[str, Any]:
    """On-demand MCP tool scanning code and model duplications, upserting findings and recording metrics."""
    from src.code_index.duplication import scan_duplications
    from src.code_index.duplication_store import (
        record_duplication_metrics,
        upsert_duplication_findings,
    )

    root = Path(project_path).resolve()
    if not root.is_dir():
        return {"error": f"Project directory not found: {project_path}"}
    store = storage
    if store is None:
        store = shared_storage(root)
    scan = scan_duplications(
        root,
        store,
        min_lines=int(min_lines or 8),
        code_dir=Path(code_dir) if code_dir else None,
    )
    findings = upsert_duplication_findings(root, scan["groups"])
    snapshot = record_duplication_metrics(root, scan["summary"])
    return {
        "groups": scan["groups"],
        "findings": findings,
        "summary": scan["summary"],
        "metrics_snapshot": snapshot,
    }


@implements("CON-215", "CON-215.duplication_report", "COM-3067", "COM-3068")
def duplication_report_tool(
    project_path: str,
    module_id: str = "",
    *,
    storage: Any = None,
) -> dict[str, Any]:
    """Read-only MCP tool returning project/module duplication metrics, groups, and text report."""
    return build_duplication_report(project_path, module_id=module_id, storage=storage)
