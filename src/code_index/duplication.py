"""Whole-codebase and model duplication detector (COM-3066).

Detects duplication groups of two kinds:
1. ``code_block``: copied code blocks between files (defaulting to >= 8
   significant lines, excluding tests and migrations), marking copies whose
   behavior diverges (e.g. different literals/constants) as conflicts.
2. ``model_rule``: active model elements stating the same rule, marking
   groups with conflicting thresholds or polarity as conflicts.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from src.agents.evidence.ignored_paths import is_ignored
from src.code_index.markers import code_file_types, scan_markers
from src.storage.code_locations import (
    ATTRIBUTE as CODE_LOCATIONS_ATTRIBUTE,
)
from src.storage.code_locations import (
    _path as _code_location_path,
)
from src.storage.code_locations import (
    _split_provenance_source,
)
from src.tracing import implements, implements_module

implements_module("COM-3066")

_EXCLUDED_DIRS = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "spec",
        "specs",
        "e2e",
        "migrations",
        "migration",
        "alembic",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
        ".git",
        ".spec-editor",
        "__pycache__",
        "aspects",
    }
)

_INACTIVE_STATUSES = frozenset({"deprecated", "rejected", "retired", "archived"})

_STOP_WORDS = frozenset(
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
        "has",
        "have",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "with",
    }
)

_NEGATIVE_MARKERS = frozenset(
    {
        "never",
        "forbid",
        "forbidden",
        "prohibit",
        "prohibited",
        "disallow",
        "disallowed",
        "reject",
        "rejected",
        "deny",
        "denied",
        "block",
        "blocked",
        "disable",
        "disabled",
        "cannot",
        "must not",
        "shall not",
        "do not",
        "not allowed",
    }
)

_POSITIVE_MARKERS = frozenset(
    {
        "always",
        "allow",
        "allowed",
        "permit",
        "permitted",
        "accept",
        "accepted",
        "enable",
        "enabled",
        "require",
        "required",
        "must",
        "shall",
    }
)

_STRING_RE = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_WORD_RE = re.compile(r"[a-z0-9]+")


def _is_excluded_path(rel_path: Path) -> bool:
    """Return True for test files, migration files, and ignored directories."""
    if is_ignored(rel_path):
        return True
    parts_lower = [p.lower() for p in rel_path.parts]
    if any(p in _EXCLUDED_DIRS for p in parts_lower[:-1]):
        return True
    name = rel_path.name.lower()
    stem = rel_path.stem.lower()
    if name == "conftest.py":
        return True
    if name.startswith("test_") or stem.endswith("_test"):
        return True
    if ".test." in name or ".spec." in name:
        return True
    if "migration" in name or "migrations" in parts_lower:
        return True
    return False


def _is_comment_only(stripped: str) -> bool:
    if not stripped:
        return True
    if stripped.startswith(("#", "//", "/*", "*/", "*", "--")):
        return True
    if stripped in ('"""', "'''"):
        return True
    return False


def _extract_significant_lines(text: str) -> list[tuple[int, str, str]]:
    """Return ``(lineno, exact_norm, shape_norm)`` for each significant line."""
    result: list[tuple[int, str, str]] = []
    in_block_comment = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if in_block_comment:
            if "*/" in stripped:
                in_block_comment = False
            continue
        if stripped.startswith("/*") and "*/" not in stripped:
            in_block_comment = True
            continue
        if _is_comment_only(stripped):
            continue
        exact_norm = re.sub(r"\s+", " ", stripped)
        shape_norm = _NUMBER_RE.sub("<NUM>", _STRING_RE.sub("<STR>", exact_norm))
        result.append((lineno, exact_norm, shape_norm))
    return result


def _collect_source_files(root: Path) -> list[tuple[str, Path]]:
    """Walk ``root`` returning ``(rel_posix, abs_path)`` for scannable code files."""
    resolved = root.resolve()
    if not resolved.exists():
        return []
    allowed_types = code_file_types(resolved)
    collected: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved):
        directory = Path(dirpath)
        rel_dir = directory.relative_to(resolved)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d.lower() not in _EXCLUDED_DIRS and not is_ignored(rel_dir / d)
        )
        for name in sorted(filenames):
            path = directory / name
            if path.suffix.lower() not in allowed_types:
                continue
            rel = path.relative_to(resolved)
            if _is_excluded_path(rel):
                continue
            if path.is_file():
                collected.append((rel.as_posix(), path))
    return collected


def _stable_group_id(kind: str, key_material: str) -> str:
    digest = hashlib.sha256(f"{kind}:{key_material}".encode()).hexdigest()[:12]
    prefix = "code" if kind == "code_block" else "rule"
    return f"dup-{prefix}-{digest}"


def _element_file_paths(el: Any) -> set[str]:
    """Extract normalized relative file paths referenced by a model element."""
    return {p["file"] for p in _element_places(el)}


def _element_places(el: Any) -> list[dict[str, Any]]:
    """Extract ``{file, start_line, end_line}`` places from an element."""
    places: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()

    def _add(raw_loc: str) -> None:
        split = _split_provenance_source(raw_loc)
        if split is not None:
            path_part, line_part = split
            line_num = int(line_part) if str(line_part).isdigit() else 1
        else:
            path_part = raw_loc
            line_num = 1
        norm = path_part.strip().replace("\\", "/").lstrip("./")
        if not norm:
            return
        key = (norm, line_num, line_num)
        if key not in seen:
            seen.add(key)
            places.append({"file": norm, "start_line": line_num, "end_line": line_num})

    prov = getattr(el, "provenance", None)
    if prov is not None:
        sources = getattr(prov, "sources", None) or []
        if isinstance(sources, list):
            for s in sources:
                if isinstance(s, str) and s.strip():
                    _add(s)
        src = getattr(prov, "source", None)
        if isinstance(src, str) and src.strip():
            _add(src)
        elif isinstance(prov, dict):
            if isinstance(prov.get("source"), str):
                _add(prov["source"])
            if isinstance(prov.get("sources"), list):
                for s in prov["sources"]:
                    if isinstance(s, str):
                        _add(s)

    attrs = getattr(el, "attributes", None) or {}
    raw_locs = attrs.get(CODE_LOCATIONS_ATTRIBUTE)
    if isinstance(raw_locs, list):
        for entry in raw_locs:
            raw = _code_location_path(entry)
            if raw:
                _add(raw)

    return sorted(places, key=lambda p: (p["file"], p["start_line"], p["end_line"]))


def _detect_code_blocks(
    files: list[tuple[str, Path]],
    min_lines: int,
    file_to_elements: dict[str, set[str]],
) -> tuple[list[dict[str, Any]], int, set[tuple[str, int]], dict[str, int]]:
    """Find exact and conflicting near-duplicate blocks of >= ``min_lines`` lines."""
    file_lines: dict[str, list[tuple[int, str, str]]] = {}
    total_sig_lines = 0
    file_sig_counts: dict[str, int] = {}

    for rel, path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        sig = _extract_significant_lines(text)
        file_lines[rel] = sig
        count = len(sig)
        total_sig_lines += count
        file_sig_counts[rel] = count

    # Index shape-normalized windows of size ``min_lines``.
    # Exact duplicates also share the same shape-normalized window, so one pass
    # catches both exact copies (conflict=False) and literal-divergent copies
    # (conflict=True).
    shape_index: dict[tuple[str, ...], dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for rel, sig in file_lines.items():
        n = len(sig)
        if n < min_lines:
            continue
        shapes = [item[2] for item in sig]
        for start in range(0, n - min_lines + 1):
            window = tuple(shapes[start : start + min_lines])
            positions = shape_index[window][rel]
            # Collapse immediately overlapping identical windows inside one file
            # (e.g. 4000 identical lines) to keep indexing O(N).
            if not positions or start > positions[-1] + 1:
                positions.append(start)
            else:
                positions[-1] = start if len(positions) > 1 else positions[-1]

    # Collect multi-file matches and extend them maximally across the file set.
    raw_groups: list[dict[str, Any]] = []
    covered_ranges: set[tuple[tuple[str, int, int], ...]] = set()

    for window, per_file in shape_index.items():
        if len(per_file) < 2:
            continue
        # For each file, take the first occurrence of this window and extend
        # forward while all participating files continue to match in shape.
        sorted_files = sorted(per_file.keys())
        starts = {rel: per_file[rel][0] for rel in sorted_files}
        span = min_lines
        while True:
            next_shapes: set[str] = set()
            can_extend = True
            for rel in sorted_files:
                idx = starts[rel] + span
                sig = file_lines[rel]
                if idx >= len(sig):
                    can_extend = False
                    break
                next_shapes.add(sig[idx][2])
            if not can_extend or len(next_shapes) != 1:
                break
            span += 1

        places: list[dict[str, Any]] = []
        exact_snippets: set[tuple[str, ...]] = set()
        for rel in sorted_files:
            sig = file_lines[rel]
            s_idx = starts[rel]
            e_idx = s_idx + span - 1
            start_line = sig[s_idx][0]
            end_line = sig[e_idx][0]
            places.append({"file": rel, "start_line": start_line, "end_line": end_line})
            exact_snippets.add(tuple(item[1] for item in sig[s_idx : e_idx + 1]))

        range_sig = tuple((p["file"], p["start_line"], p["end_line"]) for p in places)
        if range_sig in covered_ranges:
            continue
        # Skip sub-blocks completely contained within an already recorded larger block
        # on the exact same set of files.
        is_subblock = False
        for existing in covered_ranges:
            if len(existing) == len(range_sig) and all(
                ex[0] == cur[0] and ex[1] <= cur[1] and ex[2] >= cur[2]
                for ex, cur in zip(existing, range_sig)
            ):
                is_subblock = True
                break
        if is_subblock:
            continue
        covered_ranges.add(range_sig)

        conflict = len(exact_snippets) > 1
        linked_elements: set[str] = set()
        for rel in sorted_files:
            linked_elements.update(file_to_elements.get(rel, set()))

        first_line = file_lines[sorted_files[0]][starts[sorted_files[0]]][1]
        key_material = "\n".join(window) + "|" + ",".join(sorted_files)
        raw_groups.append(
            {
                "group_id": _stable_group_id("code_block", key_material),
                "kind": "code_block",
                "title": first_line[:120],
                "conflict": conflict,
                "elements": sorted(linked_elements),
                "places": places,
                "line_count": span,
            }
        )

    # Track unique duplicated significant lines per file.
    duplicated_line_keys: set[tuple[str, int]] = set()
    for group in raw_groups:
        for place in group["places"]:
            rel = place["file"]
            for lineno, _, _ in file_lines.get(rel, []):
                if place["start_line"] <= lineno <= place["end_line"]:
                    duplicated_line_keys.add((rel, lineno))

    raw_groups.sort(key=lambda g: (g["group_id"], g["title"]))
    return raw_groups, total_sig_lines, duplicated_line_keys, file_sig_counts


def _tokenize_rule(text: str) -> set[str]:
    words = _WORD_RE.findall((text or "").lower())
    return {w for w in words if len(w) > 1 and w not in _STOP_WORDS}


def _extract_numbers(text: str) -> set[str]:
    return set(_NUMBER_RE.findall(text or ""))


def _rule_polarity(text: str) -> set[str]:
    lowered = f" {(text or '').lower()} "
    pol: set[str] = set()
    for marker in _NEGATIVE_MARKERS:
        if f" {marker} " in lowered or re.search(rf"\b{re.escape(marker)}\b", lowered):
            pol.add("negative")
            break
    if "negative" not in pol:
        for marker in _POSITIVE_MARKERS:
            if re.search(rf"\b{re.escape(marker)}\b", lowered):
                pol.add("positive")
                break
    return pol


def _rules_conflict(elements: list[Any]) -> bool:
    """Return True when duplicate model rules state conflicting behavior."""
    number_sets = [
        _extract_numbers(f"{getattr(el, 'title', '')} {getattr(el, 'content', '')}")
        for el in elements
    ]
    non_empty_nums = [ns for ns in number_sets if ns]
    if len(non_empty_nums) >= 2 and any(
        ns != non_empty_nums[0] for ns in non_empty_nums[1:]
    ):
        return True

    polarities: set[str] = set()
    for el in elements:
        polarities.update(
            _rule_polarity(f"{getattr(el, 'title', '')} {getattr(el, 'content', '')}")
        )
    if "positive" in polarities and "negative" in polarities:
        return True
    return False


def _detect_model_rules(storage: Any) -> list[dict[str, Any]]:
    """Detect active model elements stating the same rule."""
    if storage is None or not hasattr(storage, "list_all"):
        return []

    active: list[Any] = []
    for summary in storage.list_all():
        aspect = getattr(summary, "aspect", "")
        if aspect == "sources":
            continue
        status = str(getattr(summary, "status", "") or "").lower()
        if "." in status:
            status = status.rsplit(".", 1)[-1]
        if status in _INACTIVE_STATUSES:
            continue
        el = (
            storage.read_element(summary.id)
            if hasattr(storage, "read_element")
            else summary
        )
        if el is not None:
            active.append(el)

    if len(active) < 2:
        return []

    title_norms: list[str] = []
    title_tokens: list[set[str]] = []
    full_tokens: list[set[str]] = []
    for el in active:
        title = str(getattr(el, "title", "") or "")
        content = str(getattr(el, "content", "") or "")
        title_norms.append(re.sub(r"\s+", " ", title.strip().lower()))
        title_tokens.append(_tokenize_rule(title))
        full_tokens.append(_tokenize_rule(f"{title} {content}"))

    parent = list(range(len(active)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            same = False
            if title_norms[i] and title_norms[i] == title_norms[j]:
                same = True
            else:
                ti, tj = title_tokens[i], title_tokens[j]
                if len(ti) >= 3 and len(tj) >= 3:
                    t_jaccard = len(ti & tj) / len(ti | tj)
                    if t_jaccard >= 0.65:
                        same = True
                if not same:
                    fi, fj = full_tokens[i], full_tokens[j]
                    if len(fi) >= 4 and len(fj) >= 4:
                        # Strip numeric tokens when checking rule similarity so
                        # conflicting thresholds on the same rule still group together.
                        fi_alpha = {w for w in fi if not w.isdigit()}
                        fj_alpha = {w for w in fj if not w.isdigit()}
                        if fi_alpha and fj_alpha:
                            f_jaccard = len(fi_alpha & fj_alpha) / len(
                                fi_alpha | fj_alpha
                            )
                            if f_jaccard >= 0.55:
                                same = True
            if same:
                union(i, j)

    clusters: dict[int, list[Any]] = defaultdict(list)
    for idx, el in enumerate(active):
        clusters[find(idx)].append(el)

    groups: list[dict[str, Any]] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda e: str(getattr(e, "id", "")))
        el_ids = [str(getattr(e, "id", "")) for e in members]
        places: list[dict[str, Any]] = []
        seen_places: set[tuple[str, int, int]] = set()
        for el in members:
            for p in _element_places(el):
                key = (p["file"], p["start_line"], p["end_line"])
                if key not in seen_places:
                    seen_places.add(key)
                    places.append(p)
        places.sort(key=lambda p: (p["file"], p["start_line"], p["end_line"]))
        title = str(getattr(members[0], "title", "") or el_ids[0])
        groups.append(
            {
                "group_id": _stable_group_id("model_rule", ",".join(el_ids)),
                "kind": "model_rule",
                "title": title,
                "conflict": _rules_conflict(members),
                "elements": el_ids,
                "places": places,
            }
        )

    groups.sort(key=lambda g: g["group_id"])
    return groups


def _module_key_for_file(rel: str) -> str:
    parts = Path(rel).parts
    if len(parts) > 1:
        return parts[0]
    return "root"


@implements("COM-3066")
def scan_duplications(
    project_path: Path,
    storage: Any,
    *,
    min_lines: int = 8,
    code_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan ``project_path`` (or ``code_dir``) and ``storage`` for duplications.

    Detects:
    - Copied code blocks of ``min_lines`` or more significant lines between
      non-test, non-migration files (``kind == "code_block"``).
    - Active model elements stating the same rule (``kind == "model_rule"``).
    - Conflicts where copies behave differently (``conflict == True``).
    """
    root = Path(code_dir) if code_dir is not None else Path(project_path)
    files = _collect_source_files(root)

    file_to_elements: dict[str, set[str]] = defaultdict(set)
    if storage is not None and hasattr(storage, "list_all"):
        for summary in storage.list_all():
            el = (
                storage.read_element(summary.id)
                if hasattr(storage, "read_element")
                else summary
            )
            if el is None:
                continue
            for rel in _element_file_paths(el):
                file_to_elements[rel].add(str(getattr(el, "id", "")))

    for rel, path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for marker in scan_markers(text, str(path)):
            if marker.form in ("module", "decorator", "jsx"):
                base_id = marker.element_id.split(".", 1)[0]
                if base_id:
                    file_to_elements[rel].add(base_id)

    code_groups, total_sig_lines, dup_line_keys, file_sig_counts = _detect_code_blocks(
        files, max(1, int(min_lines)), file_to_elements
    )
    model_groups = _detect_model_rules(storage)
    groups = [*code_groups, *model_groups]

    duplicated_lines = len(dup_line_keys)
    code_duplication_share = (
        round(duplicated_lines / total_sig_lines, 4) if total_sig_lines > 0 else 0.0
    )
    duplicated_rules_count = len(groups)
    conflicts_count = sum(1 for g in groups if g.get("conflict"))

    # Per-module metrics breakdown.
    mod_total_lines: dict[str, int] = defaultdict(int)
    for rel, count in file_sig_counts.items():
        mod_total_lines[_module_key_for_file(rel)] += count

    mod_dup_lines: dict[str, int] = defaultdict(int)
    for rel, _lineno in dup_line_keys:
        mod_dup_lines[_module_key_for_file(rel)] += 1

    mod_rules: dict[str, set[str]] = defaultdict(set)
    mod_conflicts: dict[str, set[str]] = defaultdict(set)
    for g in groups:
        gid = g["group_id"]
        mods = {_module_key_for_file(p["file"]) for p in g.get("places", [])}
        if not mods:
            mods = {"model"}
        for m in mods:
            mod_rules[m].add(gid)
            if g.get("conflict"):
                mod_conflicts[m].add(gid)

    all_mods = sorted(set(mod_total_lines) | set(mod_rules))
    by_module: dict[str, dict[str, Any]] = {}
    for mod in all_mods:
        tot = mod_total_lines.get(mod, 0)
        dup = mod_dup_lines.get(mod, 0)
        by_module[mod] = {
            "code_duplication_share": round(dup / tot, 4) if tot > 0 else 0.0,
            "duplicated_rules_count": len(mod_rules.get(mod, set())),
            "conflicts_count": len(mod_conflicts.get(mod, set())),
        }

    return {
        "groups": groups,
        "summary": {
            "code_duplication_share": code_duplication_share,
            "duplicated_lines": duplicated_lines,
            "total_significant_lines": total_sig_lines,
            "duplicated_rules_count": duplicated_rules_count,
            "conflicts_count": conflicts_count,
            "groups_count": len(groups),
            "files_scanned": len(files),
            "by_module": by_module,
        },
    }
