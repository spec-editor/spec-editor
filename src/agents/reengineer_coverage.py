"""Coverage of a reengineer run: what the code holds versus what is modelled.

The one definition of the coverage counters, further passes and end reasons,
in the public core; the core-only run reports them (COM-2815, COM-384).

"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.storage.models import Element

implements_module(
    "COM-1702",
    "COM-2294",
    "COM-2307",
    "COM-2308",
    "COM-2309",
    "COM-2655",
    "COM-2656",
    "COM-2657",
    "COM-2780",
    "COM-2781",
    "COM-2787",
    "COM-2897",
    "COM-2902",
    "COM-2903",
    "COM-2985",
    "COM-2992",
    "COM-2993",
    "COM-2994",
    "COM-3025",
    "COM-384.classify_module_ownership",
    "COM-2815.run_reengineer_in_process",
    "COM-2780.keep_element_titles",
    note="accepted types are declared only in this table.; shared by coverage and the user-scenario step.; stated in every reengineer prompt.; the one pass ceiling of a",
)


_SKIP_DIRS = {
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".venv",
    "venv",
    ".git",
    ".vscode-test",
    "egg-info",
}
_CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".java",
    ".go",
    ".kt",
    ".cs",
    ".sql",
}
_SQL_IDENT = r'(?:"[^"\n]+"|`[^`\n]+`|\[[^\]\n]+\]|\w+)'
_ENTITY = re.compile(
    r"^class\s+\w+\((?:[\w.]*(?:Base|Model|Entity|Document)[\w.]*)[,)]|^\s*@Entity\b"
    # Mongoose/Sequelize models and WatermelonDB-style ``extends Model`` classes
    # (not the one right under an @Entity decorator, which is already counted).
    r"|\bmongoose\.model\(|\bsequelize\.define\("
    r"|(?<!\)\n)^(?:export\s+)?(?:default\s+)?class\s+\w+\s+extends\s+Model\b"
    # SQL tables created in migration files or embedded SQL statements.
    rf"|(?i:\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:{_SQL_IDENT}\.)?{_SQL_IDENT}\s*(?:\(|AS\b))",
    re.M,
)
# A decorator and the class it decorates are one declaration, so the first
# alternative swallows the pair and the rest only match standalone markers.
_CONTROLLER = re.compile(
    r"@Controller\b(?:\((?:[^()]|\([^()]*\))*\))?\s*(?:export\s+)?(?:default\s+)?"
    r"(?:abstract\s+)?class\s+\w+"
    r"|\bclass\s+\w*Controller\b|@Controller\b|\bAPIRouter\(|\bBlueprint\("
    r"|\bexpress\.Router\(|=\s*Router\("
)
_NODE_PATH_CHECK = (
    r"(?:"
    r"(?:[\w.]*(?i:path(?:name)?|url))\s*===?\s*['\"`]/[^'\"`]*['\"`]"
    r"|(?:[\w.]*(?i:path(?:name)?|url))\.startsWith\(\s*['\"`]/[^'\"`]*['\"`]\s*\)"
    r"|(?:[\w.]*(?i:path(?:name)?|url))\.match\(\s*/\^?\\/[^/\n]+/"
    r"|/\^?\\/[^/\n]+/[a-z]*\.test\(\s*[\w.]*(?i:path(?:name)?|url)\s*\)"
    r")"
)
_NODE_METHOD_CHECK = r"(?:[\w.]*(?i:method)\s*===?\s*['\"`](?i:GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)['\"`])"
_ROUTE = re.compile(
    r"@\w+\.(?:get|post|put|delete|patch|route)\(|@(?:Get|Post|Put|Delete|Patch)Mapping?\(|"
    r"@(?:Get|Post|Put|Delete|Patch)\(|"
    # Express: app.get('/x', ...) / router.post('/y', ...)
    r"(?<![@\w.])(?:app|router|server)\.(?:get|post|put|delete|patch)\(\s*['\"`]/|"
    # Plain Node HTTP server: request path and method comparison
    rf"{_NODE_PATH_CHECK}\s*&&\s*{_NODE_METHOD_CHECK}|"
    rf"{_NODE_METHOD_CHECK}\s*&&\s*{_NODE_PATH_CHECK}"
)
_FRONT_HANDLER = {"route.ts", "route.js", "route.tsx"}
_EXPO_SCREEN_DIR = (
    "app"  # expo-router: each file under app/ except _layout and +special ones
)
_SCREEN_DIRS = {"screens", "pages", "views"}
_SCREEN_SUFFIXES = {".tsx", ".jsx", ".vue", ".svelte"}
_SOURCE_SUFFIXES = _CODE_SUFFIXES | _SCREEN_SUFFIXES
_TEST_DIRS = {"tests", "test", "__tests__", "__mocks__"}
_CI_NAMES = {
    ".gitlab-ci.yml",
    "jenkinsfile",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
}

#: Screens use model facts, independently of element types.
_MODELLED_TYPES = {
    "backend_feature_folders": ("module", "component"),
    "entities": ("entity",),
    "controllers": ("api_endpoint", "controller"),
    "routes": ("api_endpoint",),
    "frontend_route_handlers": ("screen", "route", "api_endpoint"),
    "screens": (),
    "ci_files": ("build_artifact",),
}
#: A build artifact credits ci_files only when it models a CI workflow file.
_CI_MARKERS = (
    ".github/workflows/",
    ".gitlab-ci.yml",
    "jenkinsfile",
    "azure-pipelines",
    "bitbucket-pipelines",
)
#: Backend source roots, first one holding code folders wins.
_BACKEND_ROOTS = (
    "src",
    "backend/src",
    "backend/app",
    "backend",
    "server/src",
    "server",
    "app",
    "api",
    "lib",
    ".",
)
#: Phase -> the counters it must bring to the found count.
PHASE_COUNTERS = {
    "structure": ("backend_feature_folders", "entities"),
    "devops": ("ci_files",),
    "api": ("controllers", "routes", "frontend_route_handlers"),
    "ui": ("screens",),
}
_ITEM_LIMIT = 10
_LABEL_LIMIT = 120


@implements(
    "COM-2655.find_stack_items",
    "COM-2308",
    "COM-2781",
    note="the screen definition the scenario step uses too.",
    read_only=True,
)
def found_items(code_dir: str | Path) -> dict[str, list[str]]:
    """The items the code at ``code_dir`` holds per counter (one path per occurrence).

    Dot folders are skipped except CI.
    Screens, server routes and entities of Expo/React Native, Next.js app
    router and Express/Node trees count alongside NestJS and Flask ones.
    """
    from src.cli.reengineer_scope import (
        SPEC_EDITOR_SKIPPED_DIRS,
        is_expo_project,
        is_screen_file,
        is_spec_editor_path,
    )

    root = Path(code_dir)
    items: dict[str, list[str]] = {key: [] for key in _MODELLED_TYPES}
    is_expo = is_expo_project(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        in_workflows = rel.parts[:2] == (".github", "workflows")
        is_root = not rel.parts
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and not (is_root and d in SPEC_EDITOR_SKIPPED_DIRS)
            and (
                not d.startswith(".")
                or (d == ".github" and not rel.parts)
                or (rel.parts == (".github",) and d == "workflows")
            )
        ]
        for name in filenames:
            if is_spec_editor_path(rel / name):
                continue
            suffix = Path(name).suffix
            relpath = str(rel / name)
            is_test = ".test." in name or ".spec." in name or "__tests__" in rel.parts
            if (
                in_workflows
                and suffix in {".yml", ".yaml"}
                or name.lower() in _CI_NAMES
            ):
                items["ci_files"].append(relpath)
            if name in _FRONT_HANDLER:
                items["frontend_route_handlers"].append(relpath)
            if is_test:
                continue
            if is_screen_file(rel / name, is_expo):
                items["screens"].append(relpath)
            if suffix not in _CODE_SUFFIXES:
                continue
            try:
                text = (Path(dirpath) / name).read_text(errors="ignore")
            except OSError:
                continue
            for key, pattern in (
                ("entities", _ENTITY),
                ("controllers", _CONTROLLER),
                ("routes", _ROUTE),
            ):
                items[key] += [relpath] * len(pattern.findall(text))
    for base in (root / rel for rel in _BACKEND_ROOTS):
        is_root = base == root
        subs = (
            [
                d
                for d in base.iterdir()
                if d.is_dir()
                and d.name not in _SKIP_DIRS
                and not (is_root and d.name in SPEC_EDITOR_SKIPPED_DIRS)
                and not d.name.startswith(".")
                and any(f.suffix in _CODE_SUFFIXES for f in d.rglob("*") if f.is_file())
            ]
            if base.is_dir()
            else []
        )
        if subs:
            items["backend_feature_folders"] = [str(d.relative_to(root)) for d in subs]
            break
    return items


@implements("COM-2655.find_stack_items", read_only=True)
def found_counts(code_dir: str | Path) -> dict[str, int]:
    """Count what the code at ``code_dir`` holds, dot folders skipped except CI."""
    return {key: len(items) for key, items in found_items(code_dir).items()}


def _field(element: Any, key: str) -> str:
    value = getattr(element, key, None)
    if value is None and isinstance(element, dict):
        value = element.get(key)
    return str(value or "")


@implements("COM-2308", note="a workflow file, with read evidence when recorded.")
def _models_ci_file(element: Any) -> bool:
    """

    A Docker image is not a CI file, even when its text names the workflow building it.
    """
    if re.search(r"\b(docker|container) image\b", _field(element, "title"), re.I):
        return False
    provenance = (
        element.get("provenance")
        if isinstance(element, dict)
        else getattr(element, "provenance", None)
    )
    if provenance is not None:
        confidence = (
            provenance.get("confidence", 0)
            if isinstance(provenance, dict)
            else provenance.confidence
        )
        if confidence <= 0.5:
            return False
    text = (
        f"{_field(element, 'title')} {_field(element, 'content')} "
        f"{_field(element, 'provenance')} {' '.join(_sources(element))}"
    ).lower()
    return any(marker in text for marker in _CI_MARKERS)


SCREEN_DEFINITION = (
    "A screen models a screen file, or is a part in the interface hierarchy "
    "consisting of widgets and reached from navigation, or has a title naming a screen."
)

KEEP_TITLES_RULE = (
    "Never rename an existing element only to earn a coverage credit: keep its title. "
    "A rename needs a reason found in the code."
)


def _value(element: Any, key: str, default: Any = None) -> Any:
    return (
        element.get(key, default)
        if isinstance(element, dict)
        else getattr(element, key, default)
    )


@implements(
    "COM-2308",
    "COM-2902",
    note="provenance is evidence regardless of element type.",
)
def _sources(element: Any) -> list[str]:
    """Every provenance path recorded on ``element`` (primary ``source`` plus ``sources``)."""
    paths: list[str] = []

    def _add(raw: Any) -> None:
        entry = str(raw or "").strip()
        if entry and entry not in paths:
            paths.append(entry)

    prov = _value(element, "provenance")
    if isinstance(prov, str):
        _add(prov)
    elif prov is not None:
        _add(_value(prov, "source", ""))
        for item in _value(prov, "sources", None) or ():
            _add(item)
    _add(_value(element, "provenance_source", ""))
    for item in _value(element, "provenance_sources", None) or ():
        _add(item)
    return paths


def _normalize_source_path(
    source: str | Path, code_dir: str | Path | None = None
) -> str:
    cleaned = str(source or "").strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r":\d+(?:[-:]\d+)?$", "", cleaned).replace("\\", "/")
    if code_dir is not None:
        raw_root = str(code_dir).replace("\\", "/").rstrip("/")
        if raw_root:
            if cleaned == raw_root:
                return ""
            if cleaned.startswith(raw_root + "/"):
                cleaned = cleaned[len(raw_root) + 1 :]
        if cleaned.startswith("/"):
            try:
                resolved_root = Path(code_dir).resolve().as_posix().rstrip("/")
                resolved_path = Path(cleaned).resolve().as_posix()
                if resolved_path == resolved_root:
                    return ""
                if resolved_path.startswith(resolved_root + "/"):
                    cleaned = resolved_path[len(resolved_root) + 1 :]
            except OSError:
                pass
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return re.sub(r"/+", "/", cleaned).rstrip("/")


def _source_path_matches(recorded: str, target: str) -> bool:
    if not recorded or not target:
        return False
    if recorded == target:
        return True
    if recorded.startswith("/") != target.startswith("/"):
        abs_path, rel_path = (
            (recorded, target) if recorded.startswith("/") else (target, recorded)
        )
        return abs_path.endswith("/" + rel_path)
    return False


@implements("COM-2902.find_elements_for_file", "COM-2902", read_only=True)
def find_elements_for_file(
    file_path: str | Path,
    elements: list[Any],
    code_dir: str | Path | None = None,
) -> list[Any]:
    """Return all elements whose provenance names ``file_path`` (with or without line numbers)."""
    target = _normalize_source_path(file_path, code_dir=code_dir)
    if not target:
        return []
    return [
        element
        for element in elements
        if any(
            _source_path_matches(_normalize_source_path(src, code_dir=code_dir), target)
            for src in _sources(element)
        )
    ]


def _is_test_source(rel: Path) -> bool:
    """Whether ``rel`` (relative to the code root) is a test file."""
    name, stem = rel.name, rel.stem
    if any(part in _TEST_DIRS for part in rel.parts[:-1]):
        return True
    return (
        ".test." in name
        or ".spec." in name
        or name == "conftest.py"
        or name.startswith("test_")
        or stem.endswith("_test")
        or stem.endswith("_spec")
    )


@implements("COM-2903.unnamed_source_files", "COM-2903", "COM-2821", read_only=True)
def unnamed_source_files(
    code_dir: str | Path,
    elements: list[Any],
    limit: int = _ITEM_LIMIT,
) -> dict[str, Any]:
    """Scan non-test source files in ``code_dir`` and report those no element names.

    Compares non-test source files against every provenance path recorded on
    ``elements`` (both ``provenance.source`` and ``provenance.sources``).
    Returns ``total``, ``named``, ``unnamed``, ``share`` (0.0..1.0), ``largest``
    (up to ``limit`` entries ordered by size descending, then path ascending),
    and ``unnamed_files`` (all unnamed paths in the same order).
    """
    root = Path(code_dir)
    if not root.is_dir():
        return {
            "total": 0,
            "named": 0,
            "unnamed": 0,
            "share": 0.0,
            "largest": [],
            "unnamed_files": [],
        }
    resolved_root = root.resolve()
    recorded_set = {
        norm
        for element in elements
        for src in _sources(element)
        if (norm := _normalize_source_path(src, code_dir=root))
    }
    recorded_abs = [r for r in recorded_set if r.startswith("/")]
    total = 0
    unnamed: list[tuple[str, int]] = []
    from src.cli.reengineer_scope import SPEC_EDITOR_SKIPPED_DIRS, is_spec_editor_path

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        is_root = not rel_dir.parts
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and not (is_root and d in SPEC_EDITOR_SKIPPED_DIRS)
            and not d.startswith(".")
        ]
        for name in filenames:
            rel = rel_dir / name
            if is_spec_editor_path(rel):
                continue
            if rel.suffix not in _SOURCE_SUFFIXES or _is_test_source(rel):
                continue
            file_path = Path(dirpath) / name
            if file_path.resolve() != resolved_root / rel:
                continue
            total += 1
            relpath = rel.as_posix()
            if relpath in recorded_set or any(
                r.endswith("/" + relpath) for r in recorded_abs
            ):
                continue
            try:
                size = file_path.stat().st_size
            except OSError:
                size = 0
            unnamed.append((relpath, size))
    unnamed.sort(key=lambda pair: (-pair[1], pair[0]))
    count = len(unnamed)
    named = total - count
    share = (count / total) if total else 0.0
    return {
        "total": total,
        "named": named,
        "unnamed": count,
        "share": share,
        "largest": [
            {"path": path, "size": size} for path, size in unnamed[: max(0, limit)]
        ],
        "unnamed_files": [path for path, _ in unnamed],
    }


REENGINEER_QUALITY_KIND = "reengineer/quality"
REENGINEER_QUALITY_HISTORY_REL = Path(".spec-editor") / "reengineer_quality.json"
_CODE_REF_LINE_RE = re.compile(r"^(.*?):(\d+)(?:-(\d+))?(?::\d+)?$")


def _status_str(element: Any) -> str:
    raw = _value(element, "status", "")
    return str(getattr(raw, "value", raw) or "").strip().lower()


def _is_screen_element(element: Any, elements: list[Any]) -> bool:
    etype = _field(element, "element_type")
    if etype == "screen":
        return True
    if _field(element, "aspect") == "user_interface" and etype not in (
        "widget",
        "control",
    ):
        return _is_screen(element, elements)
    return False


def _file_line_count(path: Path, cache: dict[Path, int | None]) -> int | None:
    if path not in cache:
        if not path.is_file():
            cache[path] = None
        else:
            try:
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    cache[path] = sum(1 for _ in handle)
            except OSError:
                cache[path] = None
    return cache[path]


def _has_valid_code_ref(
    element: Any, root: Path, line_counts: dict[Path, int | None]
) -> bool:
    """True when at least one provenance reference names an existing file and line."""
    for raw in _sources(element):
        match = _CODE_REF_LINE_RE.match(raw.strip())
        if not match:
            continue
        path_part = match.group(1).strip()
        if not path_part:
            continue
        line_start = int(match.group(2))
        line_end = int(match.group(3)) if match.group(3) else line_start
        if line_start < 1 or line_end < line_start:
            continue
        norm = _normalize_source_path(path_part, code_dir=root)
        if not norm:
            continue
        candidate = Path(norm) if norm.startswith("/") else (root / norm)
        total_lines = _file_line_count(candidate, line_counts)
        if total_lines is not None and line_end <= total_lines:
            return True
    return False


def _recent_code_commits_named(
    root: Path,
    recorded_set: set[str],
    recorded_abs: list[str],
    limit: int = 20,
) -> dict[str, Any]:
    """Share of the last ``limit`` code-changing git commits whose changed files the model names."""
    if limit <= 0 or not root.is_dir():
        return {"named": 0, "total": 0, "share": 0.0}
    try:
        inside = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
            return {"named": 0, "total": 0, "share": 0.0}
        prefix_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-prefix"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        prefix = prefix_proc.stdout.strip() if prefix_proc.returncode == 0 else ""
        log_proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                "--name-only",
                "--pretty=format:COMMIT:%H",
                "-n",
                str(max(limit * 10, 200)),
                "--",
                ".",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"named": 0, "total": 0, "share": 0.0}
    if log_proc.returncode != 0:
        return {"named": 0, "total": 0, "share": 0.0}

    from src.cli.reengineer_scope import SPEC_EDITOR_SKIPPED_DIRS, is_spec_editor_path

    commits: list[list[str]] = []
    current: list[str] | None = None
    for raw_line in log_proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("COMMIT:"):
            if current:
                commits.append(current)
                if len(commits) >= limit:
                    break
            current = []
            continue
        if current is None:
            continue
        relpath = line.replace("\\", "/")
        if prefix:
            if not relpath.startswith(prefix):
                continue
            relpath = relpath[len(prefix) :]
        rel = Path(relpath)
        if not rel.parts:
            continue
        if (
            rel.parts[0] in SPEC_EDITOR_SKIPPED_DIRS
            or any(
                part in _SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]
            )
            or is_spec_editor_path(rel)
            or rel.suffix not in _SOURCE_SUFFIXES
            or _is_test_source(rel)
        ):
            continue
        current.append(rel.as_posix())
    if current and len(commits) < limit:
        commits.append(current)

    total = len(commits)
    named = sum(
        1
        for changed in commits
        if any(
            path in recorded_set or any(r.endswith("/" + path) for r in recorded_abs)
            for path in changed
        )
    )
    return {
        "named": named,
        "total": total,
        "share": (named / total) if total else 0.0,
    }


def _link_share(linked: int, total: int) -> dict[str, Any]:
    return {
        "linked": linked,
        "total": total,
        "share": (linked / total) if total else 0.0,
    }


@implements("COM-2992.compute_reengineer_quality", "COM-2992", read_only=True)
def compute_reengineer_quality(
    code_dir: str | Path,
    elements: list[Any],
    *,
    commit_limit: int = 20,
) -> dict[str, Any]:
    """Compute E1 model quality metrics for a reengineered model against ``code_dir``.

    Excludes ``sources`` elements and deprecated elements. All link checks treat
    relationships and parent/children edges as undirected within the model graph.
    """
    root = Path(code_dir)
    model_elements = [
        e
        for e in elements
        if _field(e, "id")
        and _field(e, "aspect") != "sources"
        and not _field(e, "id").startswith("SRC-")
        and _status_str(e) != "deprecated"
    ]
    by_id = {_field(e, "id"): e for e in model_elements}
    adj: dict[str, set[str]] = {eid: set() for eid in by_id}

    for element in model_elements:
        eid = _field(element, "id")
        parent = _field(element, "parent")
        if parent and parent in by_id and parent != eid:
            adj[eid].add(parent)
            adj[parent].add(eid)
        for child in _value(element, "children", None) or ():
            cid = str(child or "")
            if cid and cid in by_id and cid != eid:
                adj[eid].add(cid)
                adj[cid].add(eid)
        for target in _link_targets(element):
            if target in by_id and target != eid:
                adj[eid].add(target)
                adj[target].add(eid)

    elements_without_any_link = sum(1 for nbrs in adj.values() if not nbrs)

    visited: set[str] = set()
    component_sizes: list[int] = []
    for eid in by_id:
        if eid in visited:
            continue
        size = 0
        queue = deque([eid])
        visited.add(eid)
        while queue:
            cur = queue.popleft()
            size += 1
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        component_sizes.append(size)

    total_elements = len(model_elements)
    graph_components = len(component_sizes)
    largest_component_size = max(component_sizes) if component_sizes else 0
    largest_component_share = (
        largest_component_size / total_elements if total_elements else 0.0
    )

    non_fields = [e for e in model_elements if _field(e, "element_type") != "field"]
    non_field_linked = sum(
        1
        for e in non_fields
        if any(
            _field(by_id[nbr], "aspect") != _field(e, "aspect")
            for nbr in adj[_field(e, "id")]
        )
    )

    step_ids = {
        _field(e, "id") for e in model_elements if _field(e, "element_type") == "step"
    }
    screen_ids = {
        _field(e, "id") for e in model_elements if _is_screen_element(e, model_elements)
    }
    endpoint_ids = {
        _field(e, "id")
        for e in model_elements
        if _field(e, "element_type") == "api_endpoint"
    }
    module_ids = {
        _field(e, "id") for e in model_elements if _field(e, "element_type") == "module"
    }
    module_aspect_ids = {
        _field(e, "id")
        for e in model_elements
        if _field(e, "element_type") in ("module", "component")
    }
    entity_ids = {
        _field(e, "id") for e in model_elements if _field(e, "element_type") == "entity"
    }

    steps_linked = sum(1 for sid in step_ids if adj[sid] & (screen_ids | endpoint_ids))
    screens_linked = sum(1 for sid in screen_ids if adj[sid] & endpoint_ids)
    endpoints_to_mod = sum(1 for eid in endpoint_ids if adj[eid] & module_aspect_ids)
    endpoints_to_ent = sum(1 for eid in endpoint_ids if adj[eid] & entity_ids)
    modules_to_ent = sum(1 for mid in module_ids if adj[mid] & entity_ids)

    line_counts: dict[Path, int | None] = {}
    valid_refs = sum(
        1 for e in model_elements if _has_valid_code_ref(e, root, line_counts)
    )

    unnamed = unnamed_source_files(root, model_elements)
    src_total = unnamed["total"]
    src_named = unnamed["named"]
    source_files_named = {
        "named": src_named,
        "total": src_total,
        "unnamed": unnamed["unnamed"],
        "share": (src_named / src_total) if src_total else 0.0,
        "largest_unnamed": unnamed["largest"],
    }

    recorded_set = {
        norm
        for element in model_elements
        for src in _sources(element)
        if (norm := _normalize_source_path(src, code_dir=root))
    }
    recorded_abs = [r for r in recorded_set if r.startswith("/")]
    recent_commits_named = _recent_code_commits_named(
        root, recorded_set, recorded_abs, limit=commit_limit
    )

    return {
        "total_elements": total_elements,
        "elements_without_any_link": elements_without_any_link,
        "graph_components": graph_components,
        "largest_component_size": largest_component_size,
        "largest_component_share": largest_component_share,
        "non_field_cross_aspect": _link_share(non_field_linked, len(non_fields)),
        "steps_to_screen_or_endpoint": _link_share(steps_linked, len(step_ids)),
        "screens_to_endpoint": _link_share(screens_linked, len(screen_ids)),
        "endpoints_to_module": _link_share(endpoints_to_mod, len(endpoint_ids)),
        "endpoints_to_entity": _link_share(endpoints_to_ent, len(endpoint_ids)),
        "modules_to_entity": _link_share(modules_to_ent, len(module_ids)),
        "valid_code_refs": {
            "valid": valid_refs,
            "total": total_elements,
            "share": (valid_refs / total_elements) if total_elements else 0.0,
        },
        "source_files_named": source_files_named,
        "recent_commits_named": recent_commits_named,
    }


def _fmt_ratio(count: int, total: int, share: float) -> str:
    return f"{count} of {total} ({share * 100:.0f}%)"


def _fmt_int_delta(delta: int) -> str:
    return f"{delta:+d}" if delta else "0"


def _fmt_share_delta(delta: float) -> str:
    pct = round(delta * 100)
    return f"{pct:+d}%" if pct else "0%"


def _fmt_ratio_delta(count_delta: int, share_delta: float) -> str:
    return f" ({_fmt_int_delta(count_delta)}, {_fmt_share_delta(share_delta)})"


def _quality_snapshot(quality: dict[str, Any]) -> dict[str, Any]:
    """Serializable E1 quality metrics snapshot shared by journal and history storage."""
    sfn = quality["source_files_named"]
    return {
        "total_elements": int(quality["total_elements"]),
        "elements_without_any_link": int(quality["elements_without_any_link"]),
        "graph_components": int(quality["graph_components"]),
        "largest_component_size": int(quality["largest_component_size"]),
        "largest_component_share": float(quality["largest_component_share"]),
        "non_field_cross_aspect": dict(quality["non_field_cross_aspect"]),
        "steps_to_screen_or_endpoint": dict(quality["steps_to_screen_or_endpoint"]),
        "screens_to_endpoint": dict(quality["screens_to_endpoint"]),
        "endpoints_to_module": dict(quality["endpoints_to_module"]),
        "endpoints_to_entity": dict(quality["endpoints_to_entity"]),
        "modules_to_entity": dict(quality["modules_to_entity"]),
        "valid_code_refs": dict(quality["valid_code_refs"]),
        "source_files_named": {
            "named": int(sfn["named"]),
            "total": int(sfn["total"]),
            "unnamed": int(sfn["unnamed"]),
            "share": float(sfn["share"]),
        },
        "recent_commits_named": dict(quality["recent_commits_named"]),
    }


def _diff_ratio(
    previous: dict[str, Any],
    current: dict[str, Any],
    count_key: str,
) -> dict[str, Any]:
    return {
        count_key: int(current[count_key]) - int(previous[count_key]),
        "total": int(current["total"]) - int(previous["total"]),
        "share": float(current["share"]) - float(previous["share"]),
    }


def _diff_reengineer_quality(
    previous: dict[str, Any],
    current: dict[str, Any],
) -> dict[str, Any]:
    """Compute per-metric differences (current minus previous) for all E1 metrics."""
    prev_sfn = previous["source_files_named"]
    curr_sfn = current["source_files_named"]
    return {
        "total_elements": int(current["total_elements"])
        - int(previous["total_elements"]),
        "elements_without_any_link": int(current["elements_without_any_link"])
        - int(previous["elements_without_any_link"]),
        "graph_components": int(current["graph_components"])
        - int(previous["graph_components"]),
        "largest_component_size": int(current["largest_component_size"])
        - int(previous["largest_component_size"]),
        "largest_component_share": float(current["largest_component_share"])
        - float(previous["largest_component_share"]),
        "non_field_cross_aspect": _diff_ratio(
            previous["non_field_cross_aspect"],
            current["non_field_cross_aspect"],
            "linked",
        ),
        "steps_to_screen_or_endpoint": _diff_ratio(
            previous["steps_to_screen_or_endpoint"],
            current["steps_to_screen_or_endpoint"],
            "linked",
        ),
        "screens_to_endpoint": _diff_ratio(
            previous["screens_to_endpoint"],
            current["screens_to_endpoint"],
            "linked",
        ),
        "endpoints_to_module": _diff_ratio(
            previous["endpoints_to_module"],
            current["endpoints_to_module"],
            "linked",
        ),
        "endpoints_to_entity": _diff_ratio(
            previous["endpoints_to_entity"],
            current["endpoints_to_entity"],
            "linked",
        ),
        "modules_to_entity": _diff_ratio(
            previous["modules_to_entity"],
            current["modules_to_entity"],
            "linked",
        ),
        "valid_code_refs": _diff_ratio(
            previous["valid_code_refs"],
            current["valid_code_refs"],
            "valid",
        ),
        "source_files_named": {
            "named": int(curr_sfn["named"]) - int(prev_sfn["named"]),
            "total": int(curr_sfn["total"]) - int(prev_sfn["total"]),
            "unnamed": int(curr_sfn["unnamed"]) - int(prev_sfn["unnamed"]),
            "share": float(curr_sfn["share"]) - float(prev_sfn["share"]),
        },
        "recent_commits_named": _diff_ratio(
            previous["recent_commits_named"],
            current["recent_commits_named"],
            "named",
        ),
    }


@implements("COM-2993.record_and_diff_reengineer_quality", "COM-2993")
def record_and_diff_reengineer_quality(
    project_path: str | Path,
    quality: dict[str, Any],
) -> dict[str, Any]:
    """Store E1 quality metrics with the project and compute differences against the previous run.

    Persists snapshots to ``<project>/.spec-editor/reengineer_quality.json``.
    On the first run, ``previous`` and ``diff`` are ``None``. On subsequent runs,
    ``diff`` maps every E1 metric to its difference (current minus previous).
    """
    root = Path(project_path).resolve()
    history_path = root / REENGINEER_QUALITY_HISTORY_REL
    current = _quality_snapshot(quality)

    previous: dict[str, Any] | None = None
    runs: list[dict[str, Any]] = []
    if history_path.is_file():
        try:
            raw = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                prev_candidate = raw.get("latest")
                if isinstance(prev_candidate, dict):
                    previous = prev_candidate
                raw_runs = raw.get("runs")
                if isinstance(raw_runs, list):
                    runs = [item for item in raw_runs if isinstance(item, dict)]
        except (OSError, ValueError, TypeError):
            previous = None
            runs = []

    diff: dict[str, Any] | None = None
    if previous is not None:
        try:
            diff = _diff_reengineer_quality(previous, current)
        except (KeyError, TypeError, ValueError):
            previous = None
            diff = None

    recorded_at = datetime.now(UTC).isoformat()
    runs.append({"recorded_at": recorded_at, "metrics": current})
    stored = {
        "latest": current,
        "recorded_at": recorded_at,
        "runs": runs,
    }
    if root.is_dir():
        try:
            history_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = history_path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(stored, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, history_path)
        except OSError:
            pass

    return {
        "path": str(history_path),
        "current": current,
        "previous": previous,
        "diff": diff,
    }


@implements("COM-2992", "COM-2993")
def format_reengineer_quality_lines(
    quality: dict[str, Any],
    *,
    include_orphans: bool = True,
    indent: str = "  ",
    diff: dict[str, Any] | None = None,
) -> list[str]:
    """Render all E1 quality metrics as human-readable summary lines, with optional diffs."""
    lines: list[str] = []
    if include_orphans:
        orphan_delta = (
            f" ({_fmt_int_delta(diff['elements_without_any_link'])})"
            if diff is not None
            else ""
        )
        lines.append(
            f"{indent}elements without any link: "
            f"{quality['elements_without_any_link']}{orphan_delta}"
        )
    comp_delta = ""
    if diff is not None:
        comp_delta = (
            f" ({_fmt_int_delta(diff['graph_components'])}, "
            f"largest {_fmt_share_delta(diff['largest_component_share'])})"
        )
    lines.append(
        f"{indent}graph components: {quality['graph_components']} "
        f"(largest: {quality['largest_component_share'] * 100:.0f}%, "
        f"{quality['largest_component_size']} of {quality['total_elements']})"
        f"{comp_delta}"
    )

    def _ratio_line(label: str, key: str, count_key: str) -> str:
        item = quality[key]
        suffix = (
            _fmt_ratio_delta(diff[key][count_key], diff[key]["share"])
            if diff is not None
            else ""
        )
        return (
            f"{indent}{label}: "
            f"{_fmt_ratio(item[count_key], item['total'], item['share'])}{suffix}"
        )

    lines.append(
        _ratio_line(
            "non-field elements linked to another aspect",
            "non_field_cross_aspect",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "steps linked to screen or endpoint",
            "steps_to_screen_or_endpoint",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "screens linked to endpoint",
            "screens_to_endpoint",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "endpoints linked to module",
            "endpoints_to_module",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "endpoints linked to entity",
            "endpoints_to_entity",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "modules linked to entity",
            "modules_to_entity",
            "linked",
        )
    )
    lines.append(
        _ratio_line(
            "valid code references",
            "valid_code_refs",
            "valid",
        )
    )
    lines.append(
        _ratio_line(
            "source files named by model",
            "source_files_named",
            "named",
        )
    )
    lines.append(
        _ratio_line(
            "recent code commits named by model",
            "recent_commits_named",
            "named",
        )
    )
    return lines


@implements("COM-2992")
def journal_reengineer_quality(
    project_path: str | Path,
    quality: dict[str, Any],
) -> dict[str, Any]:
    """Record one ``reengineer/quality`` journal event containing all E1 metrics."""
    from src.journal.writer import JournalWriter

    payload = _quality_snapshot(quality)
    root = Path(project_path).resolve()
    if root.is_dir():
        try:
            JournalWriter(root).append(
                REENGINEER_QUALITY_KIND,
                payload,
                agent="reengineer",
            )
        except (FileNotFoundError, ValueError, OSError):
            pass
    return payload


def _path_matches(source: str, path: str) -> bool:
    source = re.sub(r":\d+(?:[-:]\d+)?$", "", source).replace("\\", "/")
    return source == path or source.endswith("/" + path)


@implements("COM-2308", note="screen identity comes from facts, never type names.")
def _is_screen(element: Any, elements: list[Any]) -> bool:
    """"""
    if re.search(
        r"\b(screen|page|\u044d\u043a\u0440\u0430\u043d|\u0441\u0442\u0440\u0430\u043d\u0438\u0446\u0430)\b",
        _field(element, "title"),
        re.I,
    ):
        return True
    eid = _field(element, "id")
    children = [e for e in elements if _field(e, "parent") == eid and eid]
    composed = (_value(element, "relationships", {}) or {}).get("consists_of", [])
    targets = {_field(e, "target") for e in composed}
    widgets = any(
        _field(e, "element_type") == "widget"
        and (e in children or _field(e, "id") in targets)
        for e in elements
    )
    reached = any(
        eid
        and eid
        in {
            _field(r, "target")
            for r in (_value(e, "relationships", {}) or {}).get("navigates_to", [])
        }
        for e in elements
    )
    return bool(_field(element, "parent") and widgets and reached)


def _models_handler_file(element: Any) -> bool:
    text = (
        f"{_field(element, 'title')} {_field(element, 'content')} "
        f"{_field(element, 'provenance')} {' '.join(_sources(element))}"
    ).lower()
    return any(h in text for h in _FRONT_HANDLER)


@implements(
    "COM-2308",
    "COM-2788.credit_by_provenance",
    "COM-2902",
    note="credit provenance paths first, then accepted types and screen facts.; a found route handler or CI workflow file",
    silent=True,
)
def modelled_counts(
    elements: list[Any],
    methodology: Any = None,
    items: dict[str, list[str]] | None = None,
) -> dict[str, int]:
    """

    is credited when any element, whatever its type, records that path as provenance.
    """
    table = dict(_MODELLED_TYPES)
    modules = {
        _field(e, "id") for e in elements if _field(e, "element_type") == "module"
    }
    counts = dict.fromkeys(_MODELLED_TYPES, 0)
    # Count each found occurrence once, even if several elements cite its file.
    for key, paths in (items or {}).items():
        counts[key] = sum(
            any(_path_matches(src, path) for e in elements for src in _sources(e))
            for path in paths
        )
    for element in elements:
        sources = _sources(element)
        # A feature folder is not a file: provenance naming a file records no folder,
        # so only the folder's own path replaces the type table for that counter.
        has_source = bool(sources) and items is not None
        if has_source and any(
            _path_matches(src, path)
            for src in sources
            for path in (items or {}).get("backend_feature_folders", [])
        ):
            continue
        etype = _field(element, "element_type")
        # An element citing a found screen file is already counted by its path.
        if not any(
            _path_matches(src, path)
            for src in sources
            for path in (items or {}).get("screens", [])
        ) and _is_screen(element, elements):
            counts["screens"] += 1
        for key, types in table.items():
            if has_source and key != "backend_feature_folders":
                continue
            if (
                etype in types
                and (key != "ci_files" or _models_ci_file(element))
                and (key != "frontend_route_handlers" or _models_handler_file(element))
                and (
                    key != "backend_feature_folders"
                    or etype != "component"
                    or _field(element, "parent") in modules
                )
            ):
                counts[key] += 1
    return counts


@implements("COM-2897.cap_coverage_counts", "COM-2897")
def cap_coverage_counts(
    found: dict[str, int], modelled: dict[str, int]
) -> dict[str, int]:
    """Cap every coverage counter's modelled count at its found count."""
    return {key: min(count, found.get(key, 0)) for key, count in modelled.items()}


_STACK_COUNTERS = (
    "entities",
    "controllers",
    "routes",
    "frontend_route_handlers",
    "screens",
)


@implements(
    "COM-2308",
    "COM-2897",
    "COM-2985",
    note="compare the same found paths against provenance; cap modelled at found.",
)
def coverage(
    code_dir: str | Path, elements: list[Any], methodology: Any = None
) -> dict[str, Any]:
    """"""
    items = found_items(code_dir)
    found = {key: len(paths) for key, paths in items.items()}
    return {
        "found": found,
        "modelled": cap_coverage_counts(
            found, modelled_counts(elements, methodology, items)
        ),
        "stack_recognised": any(found.get(key, 0) > 0 for key in _STACK_COUNTERS),
    }


@implements("COM-2985.format_coverage_line", "COM-2985")
def format_coverage_line(cov: Any) -> str:
    """Format a coverage dict for the CLI coverage line, or report an unrecognised stack."""
    if not isinstance(cov, dict):
        return ""
    found = cov.get("found") or {}
    if not isinstance(found, dict) or not found:
        return ""
    stack_recognised = cov.get("stack_recognised")
    if stack_recognised is False or (
        stack_recognised is None and not any(found.values())
    ):
        return "unrecognised stack"
    modelled = cov.get("modelled") or {}
    return ", ".join(f"{key} {modelled.get(key, 0)}/{found[key]}" for key in found)


def shortfall(cov: dict[str, dict[str, int]]) -> dict[str, int]:
    """Counters whose modelled count is below the found count, with the gap."""
    return {
        key: found - cov["modelled"].get(key, 0)
        for key, found in cov["found"].items()
        if cov["modelled"].get(key, 0) < found
    }


_PHASE_WRITTEN_TYPES = {
    "devops": ("build_artifact",),
    "api": ("api_endpoint",),
}


@implements("COM-1702")
def finished_phases(
    requested: list[str],
    cov: dict[str, dict[str, int]],
    elements: list[Any] | None = None,
) -> list[str]:
    """Requested phases whose counters all reached the found counts, plus
    devops/api when build_artifact/api_endpoint elements were written."""
    gap = shortfall(cov)
    written_types = {_field(e, "element_type") for e in elements} if elements else set()
    return [
        p
        for p in requested
        if p not in PHASE_COUNTERS
        or not any(c in gap for c in PHASE_COUNTERS[p])
        or any(t in written_types for t in _PHASE_WRITTEN_TYPES.get(p, ()))
    ]


# reengineer run; the core-only run and the plugin route both default to it.
MAX_PASSES = 10


@implements("COM-2294", note="``added`` elements came from the passes so far;")
def pass_budget(found: dict[str, int], added: int, ceiling: int) -> int:
    """Passes still worth taking: counted items (``found``) over the yield per pass.


    without a yield the first pass is the only one granted, and the result is
    never above the configured ``ceiling``.
    """
    items = sum(found.values())
    if items <= 0:
        return 1
    if added <= 0:
        return 1
    return max(1, min(ceiling, -(-items // added)))


@implements("COM-2656")
def connectivity_gap(
    connectivity: tuple[float, int] | None, threshold: float | None
) -> str:
    """The unmet connectivity criteria of ``(index, orphans)``, "" when both are met.

    Without a threshold the run has no connectivity criterion.
    """
    if threshold is None or connectivity is None:
        return ""
    index, orphans = connectivity
    unmet = []
    if index < threshold:
        unmet.append(f"connectivity index {index:g} below threshold {threshold:g}")
    if orphans:
        unmet.append(f"{orphans} orphan elements")
    return "; ".join(unmet)


@implements("COM-2656")
def connectivity_progress(
    before: tuple[float, int], after: tuple[float, int], threshold: float
) -> bool:
    """Whether a connectivity pass raised an index below the threshold or lowered the orphans (E2)."""
    return (before[0] < threshold and after[0] > before[0]) or after[1] < before[1]


_QUALITY_LOWER_IS_BETTER = (
    "unlinked_elements",
    "graph_components",
)
_QUALITY_HIGHER_IS_BETTER = (
    "largest_component_share",
    "non_field_cross_aspect_share",
    "steps_linked_to_screen_or_endpoint",
    "screens_linked_to_endpoint",
    "endpoints_linked_to_module",
    "endpoints_linked_to_entity",
    "modules_linked_to_entity",
    "code_ref_valid_share",
    "source_files_named_share",
    "recent_commits_named_share",
)
_CODE_REF_RE = re.compile(r"^(.*?):(\d+)(?:[-:](\d+))?$")


def _unwrap_quality(metrics: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(metrics, dict):
        return {}
    nested = metrics.get("metrics")
    if isinstance(nested, dict):
        return nested
    return metrics


def _valid_code_ref(
    source: str,
    code_root: Path,
    line_counts: dict[Path, int | None],
) -> bool:
    match = _CODE_REF_RE.match(source.strip())
    if not match:
        return False
    raw_path, start_raw, end_raw = match.groups()
    start_line = int(start_raw)
    end_line = int(end_raw) if end_raw else start_line
    if start_line < 1 or end_line < start_line:
        return False
    norm = _normalize_source_path(raw_path, code_dir=code_root)
    if not norm:
        return False
    candidate = Path(norm) if norm.startswith("/") else code_root / norm
    if candidate not in line_counts:
        if not candidate.is_file():
            line_counts[candidate] = None
        else:
            try:
                line_counts[candidate] = len(
                    candidate.read_text(encoding="utf-8", errors="ignore").splitlines()
                )
            except OSError:
                line_counts[candidate] = None
    total_lines = line_counts[candidate]
    return total_lines is not None and end_line <= total_lines


def _recent_commits_named_share(
    code_root: Path,
    recorded_set: set[str],
    recorded_abs: list[str],
    limit: int = 20,
) -> float | None:
    result = _recent_code_commits_named(
        code_root, recorded_set, recorded_abs, limit=limit
    )
    if result["total"] <= 0:
        return None
    return float(result["share"])


@implements("COM-2994", read_only=True)
def reengineer_quality_metrics(
    code_dir: str | Path,
    elements: list[Any],
) -> dict[str, Any]:
    """Compute the E1 model quality metrics used for quality-gap passes (E4)."""
    root = Path(code_dir)
    active = [
        e
        for e in elements
        if _field(e, "aspect") != "sources" and _status_value(e) != "deprecated"
    ]
    by_id = {_field(e, "id"): e for e in active if _field(e, "id")}
    neighbors: dict[str, set[str]] = {eid: set() for eid in by_id}
    for eid, element in by_id.items():
        parent = _field(element, "parent")
        if parent and parent in by_id:
            neighbors[eid].add(parent)
            neighbors[parent].add(eid)
        for target in _link_targets(element):
            if target in by_id and target != eid:
                neighbors[eid].add(target)
                neighbors[target].add(eid)

    unlinked_ids = sorted(eid for eid, adj in neighbors.items() if not adj)

    visited: set[str] = set()
    components: list[int] = []
    for eid in by_id:
        if eid in visited:
            continue
        size = 0
        queue: deque[str] = deque([eid])
        visited.add(eid)
        while queue:
            cur = queue.popleft()
            size += 1
            for nxt in neighbors[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        components.append(size)

    graph_components = len(components)
    largest_component_share = (
        max(components) / len(by_id) if by_id and components else None
    )

    non_fields = [
        eid for eid, el in by_id.items() if _field(el, "element_type") != "field"
    ]
    non_field_cross = sum(
        1
        for eid in non_fields
        if any(
            _field(by_id[nb], "aspect") != _field(by_id[eid], "aspect")
            for nb in neighbors[eid]
        )
    )
    non_field_cross_aspect_share = (
        non_field_cross / len(non_fields) if non_fields else None
    )

    def _share_linked_to(
        source_type: str, target_types: tuple[str, ...]
    ) -> tuple[float | None, list[str], int]:
        src_ids = sorted(
            eid
            for eid, el in by_id.items()
            if _field(el, "element_type") == source_type
        )
        if not src_ids:
            return None, [], 0
        missing = [
            eid
            for eid in src_ids
            if not any(
                _field(by_id[nb], "element_type") in target_types
                for nb in neighbors[eid]
            )
        ]
        return (len(src_ids) - len(missing)) / len(src_ids), missing, len(src_ids)

    steps_share, steps_missing, step_count = _share_linked_to(
        "step", ("screen", "api_endpoint")
    )
    screens_share, screens_missing, screen_count = _share_linked_to(
        "screen", ("api_endpoint",)
    )
    ep_mod_share, ep_mod_missing, ep_count = _share_linked_to(
        "api_endpoint", ("module",)
    )
    ep_ent_share, ep_ent_missing, _ = _share_linked_to("api_endpoint", ("entity",))
    mod_ent_share, mod_ent_missing, mod_count = _share_linked_to("module", ("entity",))
    entity_count = sum(
        1 for el in by_id.values() if _field(el, "element_type") == "entity"
    )

    line_counts: dict[Path, int | None] = {}
    invalid_code_ref_ids = sorted(
        eid
        for eid, el in by_id.items()
        if not any(_valid_code_ref(src, root, line_counts) for src in _sources(el))
    )
    code_ref_valid_share = (
        (len(by_id) - len(invalid_code_ref_ids)) / len(by_id) if by_id else None
    )

    unnamed_report = unnamed_source_files(root, active)
    source_files_named_share = (
        unnamed_report["named"] / unnamed_report["total"]
        if unnamed_report["total"] > 0
        else None
    )

    recorded_set = {
        norm
        for el in active
        for src in _sources(el)
        if (norm := _normalize_source_path(src, code_dir=root))
    }
    recorded_abs = [r for r in recorded_set if r.startswith("/")]
    commits_share = _recent_commits_named_share(root, recorded_set, recorded_abs)

    aspects = {_field(el, "aspect") for el in by_id.values() if _field(el, "aspect")}
    return {
        "unlinked_elements": len(unlinked_ids),
        "graph_components": graph_components,
        "largest_component_share": largest_component_share,
        "non_field_cross_aspect_share": non_field_cross_aspect_share,
        "steps_linked_to_screen_or_endpoint": steps_share,
        "screens_linked_to_endpoint": screens_share,
        "endpoints_linked_to_module": ep_mod_share,
        "endpoints_linked_to_entity": ep_ent_share,
        "modules_linked_to_entity": mod_ent_share,
        "code_ref_valid_share": code_ref_valid_share,
        "source_files_named_share": source_files_named_share,
        "recent_commits_named_share": commits_share,
        "details": {
            "unlinked_ids": unlinked_ids,
            "steps_without_screen_or_endpoint": steps_missing,
            "screens_without_endpoint": screens_missing,
            "endpoints_without_module": ep_mod_missing,
            "endpoints_without_entity": ep_ent_missing,
            "modules_without_entity": mod_ent_missing,
            "invalid_code_ref_ids": invalid_code_ref_ids,
            "unnamed_source_files": unnamed_report,
            "has_multiple_aspects": len(aspects) > 1,
            "entity_count": entity_count,
            "module_count": mod_count,
            "endpoint_count": ep_count,
            "screen_count": screen_count,
            "step_count": step_count,
        },
    }


@implements("COM-2994.quality_metrics_progress", "COM-2994", read_only=True)
def quality_metrics_progress(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> bool:
    """Whether any E1 quality metric improved from ``before`` to ``after`` (E4)."""
    prev = _unwrap_quality(before)
    curr = _unwrap_quality(after)
    if not prev or not curr:
        return False
    for key in _QUALITY_LOWER_IS_BETTER:
        b = prev.get(key)
        a = curr.get(key)
        if b is not None and a is not None and a < b:
            return True
    for key in _QUALITY_HIGHER_IS_BETTER:
        b = prev.get(key)
        a = curr.get(key)
        if a is None:
            continue
        if b is None:
            if a > 0:
                return True
            continue
        if a > b + 1e-9:
            return True
    return False


def _format_id_list(ids: list[str], limit: int) -> str:
    cap = max(0, limit)
    shown = list(ids[:cap])
    if len(ids) > cap:
        shown.append(f"+{len(ids) - cap} more")
    return ", ".join(shown)


def _quality_gap_items(
    quality: dict[str, Any] | None, limit: int = _ITEM_LIMIT
) -> list[tuple[str, str]]:
    """Return ``(short_label, prompt_line)`` pairs for each unmet E1 quality gap."""
    metrics = _unwrap_quality(quality)
    if not metrics:
        return []
    raw_details = quality.get("details") if isinstance(quality, dict) else None
    details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
    has_multiple_aspects = details.get("has_multiple_aspects", True)
    entity_count = details.get("entity_count")

    gaps: list[tuple[str, str]] = []

    def _add_share_gap(
        key: str,
        label: str,
        detail_key: str | None = None,
        *,
        enabled: bool = True,
    ) -> None:
        if not enabled:
            return
        val = metrics.get(key)
        if val is None or val >= 1.0 - 1e-9:
            return
        pct = f"{val * 100:.1f}%"
        missing = list(details.get(detail_key) or []) if detail_key else []
        extra = f" (missing on: {_format_id_list(missing, limit)})" if missing else ""
        gaps.append((f"{label} {pct}", f"  - {label}: {pct}{extra}\n"))

    _add_share_gap(
        "endpoints_linked_to_entity",
        "endpoints linked to an entity",
        "endpoints_without_entity",
    )
    _add_share_gap(
        "endpoints_linked_to_module",
        "endpoints linked to a module",
        "endpoints_without_module",
    )
    _add_share_gap(
        "screens_linked_to_endpoint",
        "screens linked to an endpoint",
        "screens_without_endpoint",
    )
    _add_share_gap(
        "steps_linked_to_screen_or_endpoint",
        "steps linked to a screen or endpoint",
        "steps_without_screen_or_endpoint",
    )
    _add_share_gap(
        "modules_linked_to_entity",
        "modules linked to an entity",
        "modules_without_entity",
        enabled=entity_count is None or entity_count > 0,
    )
    _add_share_gap(
        "non_field_cross_aspect_share",
        "non-field elements linked to another aspect",
        enabled=has_multiple_aspects,
    )

    unlinked = metrics.get("unlinked_elements")
    if has_multiple_aspects and isinstance(unlinked, (int, float)) and unlinked > 0:
        unlinked_ids = list(details.get("unlinked_ids") or [])
        extra = f" ({_format_id_list(unlinked_ids, limit)})" if unlinked_ids else ""
        gaps.append(
            (
                f"{int(unlinked)} elements without any link",
                f"  - elements without any link: {int(unlinked)}{extra}\n",
            )
        )

    components = metrics.get("graph_components")
    largest_share = metrics.get("largest_component_share")
    if has_multiple_aspects and (
        (isinstance(components, (int, float)) and components > 1)
        or (largest_share is not None and largest_share < 1.0 - 1e-9)
    ):
        share_text = (
            f" (largest component {largest_share * 100:.1f}%)"
            if largest_share is not None
            else ""
        )
        comp_count = int(components) if isinstance(components, (int, float)) else 0
        gaps.append(
            (
                f"{comp_count} graph components{share_text}",
                f"  - graph components: {comp_count}{share_text}\n",
            )
        )

    _add_share_gap(
        "code_ref_valid_share",
        "elements with valid code reference (file:line)",
        "invalid_code_ref_ids",
        enabled=has_multiple_aspects,
    )

    sf_share = metrics.get("source_files_named_share")
    if sf_share is not None and sf_share < 1.0 - 1e-9:
        pct = f"{sf_share * 100:.1f}%"
        unnamed_report = details.get("unnamed_source_files") or {}
        unnamed_paths = [
            item["path"] if isinstance(item, dict) else str(item)
            for item in (unnamed_report.get("largest") or [])
        ]
        extra = (
            f" (unnamed: {_format_id_list(unnamed_paths, limit)})"
            if unnamed_paths
            else ""
        )
        gaps.append(
            (
                f"source files named {pct}",
                f"  - source files named by the model: {pct}{extra}\n",
            )
        )

    _add_share_gap(
        "recent_commits_named_share",
        "recent code-changing commits named by the model",
        enabled=has_multiple_aspects,
    )
    return gaps


def _quality_gap_summary(quality: dict[str, Any] | None) -> str:
    return "; ".join(label for label, _ in _quality_gap_items(quality))


@implements("COM-2994.build_quality_gap_pass_task", "COM-2994", read_only=True)
def build_quality_gap_pass_task(
    quality: dict[str, Any],
    limit: int = _ITEM_LIMIT,
) -> str:
    """Build the repeated-run pass task naming the current E1 quality-metric gaps (E4).

    Returns ``""`` when no E1 quality-metric gap remains.
    """
    gaps = _quality_gap_items(quality, limit=limit)
    if not gaps:
        return ""
    return (
        "\n\nQuality-gap pass: the current model has the following E1 quality-metric gaps:\n"
        + "".join(line for _, line in gaps)
        + "Close these gaps by adding the missing relationships, valid code references "
        "(file:line), or missing elements supported by the code. "
        "Delete nothing: keep every existing element and relationship."
    )


@implements("COM-2656", "COM-2903", "COM-2994")
def end_reason(
    gap: dict[str, int],
    attempt: int,
    budget: int,
    previous: dict[str, int] | None = None,
    connectivity: tuple[float, int] | None = None,
    threshold: float | None = None,
    previous_connectivity: tuple[float, int] | None = None,
    unnamed_share: float | None = None,
    previous_unnamed_share: float | None = None,
    quality_metrics: dict[str, Any] | None = None,
    previous_quality_metrics: dict[str, Any] | None = None,
) -> str:
    """Why passes stop after ``attempt``, or ``""`` while another pass is due.

    Passes go on until coverage meets the found counts, a pass leaves every
    short counter as the pass before it left it (the reason names them), or
    the stated pass budget is spent. With coverage met and ``unnamed_share``,
    passes go on while unnamed non-test source files remain and each pass
    lowers ``unnamed_share``. With coverage met and a ``threshold``,
    passes go on while the ``(index, orphans)`` of the core metrics report
    miss it and each connectivity pass (``previous_connectivity`` is the
    value before it) makes progress; such an end names connectivity. With
    coverage met and ``quality_metrics`` on a repeated run, passes go on while
    E1 quality-metric gaps remain and each pass improves at least one E1
    metric, stopping when none move or the pass budget is spent.
    """
    if not gap:
        if unnamed_share is not None and unnamed_share > 0:
            unmet_unnamed = f"{unnamed_share * 100:.1f}% unnamed source files"
            if (
                previous_unnamed_share is not None
                and unnamed_share >= previous_unnamed_share
            ):
                return f"unnamed source files: no progress, {unmet_unnamed}"
            if attempt >= budget:
                return (
                    f"unnamed source files: pass budget of {budget} spent, "
                    f"{unmet_unnamed}"
                )
            return ""
        unmet = connectivity_gap(connectivity, threshold)
        if unmet:
            if (
                previous_connectivity is not None
                and connectivity is not None
                and threshold is not None
                and not connectivity_progress(
                    previous_connectivity, connectivity, threshold
                )
            ):
                return f"connectivity: no progress, {unmet}"
            if attempt >= budget:
                return f"connectivity: pass budget of {budget} spent, {unmet}"
            return ""
        unmet_quality = _quality_gap_summary(quality_metrics)
        if unmet_quality:
            if (
                previous_quality_metrics is not None
                and quality_metrics is not None
                and not quality_metrics_progress(
                    previous_quality_metrics, quality_metrics
                )
            ):
                return f"quality metrics: no progress, {unmet_quality}"
            if attempt >= budget:
                return (
                    f"quality metrics: pass budget of {budget} spent, {unmet_quality}"
                )
            return ""
        return "coverage met" if threshold is None else "coverage and connectivity met"
    # A counter the pass closed moved too, so the whole shortfall must be equal.
    if previous == gap:
        return f"no progress: {', '.join(sorted(gap))} did not move"
    if attempt >= budget:
        return f"pass budget of {budget} spent"
    return ""


_WEAKEST_KINDS = 3


@implements("COM-2903.build_unnamed_files_pass_task", "COM-2903", read_only=True)
def build_unnamed_files_pass_task(
    report: dict[str, Any],
    limit: int = _ITEM_LIMIT,
) -> str:
    """Build the repeated-run pass task for unnamed non-test source files (E2).

    Names the share of non-test source files that no element names and lists the
    largest unnamed files first, instructing the pass to model or merge them
    without deleting existing elements. Returns ``""`` when no unnamed files remain.
    """
    unnamed_count = int(report.get("unnamed", 0) or 0)
    total = int(report.get("total", 0) or 0)
    if unnamed_count <= 0 or total <= 0:
        return ""
    share = float(report.get("share", unnamed_count / total) or 0.0)
    cap = max(0, limit)
    largest = list(report.get("largest") or [])[:cap]
    lines = [
        f"  - {item['path']} ({item['size']} bytes)\n"
        if isinstance(item, dict) and "size" in item
        else f"  - {item['path'] if isinstance(item, dict) else item}\n"
        for item in largest
    ]
    remaining = unnamed_count - len(lines)
    if remaining > 0:
        lines.append(f"  - +{remaining} more\n")
    return (
        f"\n\nUnnamed source files pass: {unnamed_count} of {total} non-test source "
        f"files ({share * 100:.1f}%) are not named by any element.\n"
        "Largest unnamed source files (by size descending):\n"
        + "".join(lines)
        + "Model these unnamed source files by merging them into existing elements "
        "(recording every source file each element is built from) or adding missing "
        "elements. Delete nothing: keep every existing element and relationship."
    )


@implements("COM-2824.build_connectivity_pass_task", read_only=True)
def build_connectivity_pass_task(
    report: Any, elements: list[Any], threshold: float
) -> str:
    """The task of a connectivity pass: the gaps to close, adding only (E3).

    Names the orphan elements of the core metrics ``report`` and the kinds of
    elements with the fewest relationships to other aspects per element.
    """
    aspect_of = {_field(e, "id"): _field(e, "aspect") for e in elements}
    kinds: dict[str, list[int]] = {}
    outer: dict[str, int] = dict.fromkeys(aspect_of, 0)
    for element in elements:
        eid = _field(element, "id")
        for target in _link_targets(element):
            if target in aspect_of and aspect_of[target] != aspect_of[eid]:
                outer[eid] += 1
                outer[target] += 1
    for element in elements:
        if _field(element, "aspect") == "sources":
            continue
        kind = f"{_field(element, 'aspect')}/{_field(element, 'element_type')}"
        kinds.setdefault(kind, []).append(outer[_field(element, "id")])
    weakest = sorted(kinds.items(), key=lambda kv: (sum(kv[1]) / len(kv[1]), kv[0]))
    orphans = list(report.orphan_element_ids)
    shown = orphans[:_ITEM_LIMIT] + (
        [f"+{len(orphans) - _ITEM_LIMIT} more"] if len(orphans) > _ITEM_LIMIT else []
    )
    return (
        f"\n\nConnectivity pass: the connectivity index is {report.connectivity_index:g} "
        f"(threshold {threshold:g}) and {report.orphan_elements} elements are orphans.\n"
        f"Orphan elements (no parent, child or relationship): {', '.join(shown) or 'none'}.\n"
        "Kinds with the fewest relationships to other aspects (per element):\n"
        + "".join(
            f"  - {kind}: {sum(counts) / len(counts):.2f} over {len(counts)} elements\n"
            for kind, counts in weakest[:_WEAKEST_KINDS]
        )
        + "Add the relationships the code supports, and the elements still missing. "
        "Delete nothing: keep every existing element and relationship."
    )


@implements(
    "COM-1704",
    "COM-2294",
    note="the phases are skipped only once they reached coverage.",
)
def incremental_rerun(
    code_dir: str, project_path: str | Path, storage: Any, methodology: Any
) -> int:
    """For a deep run: the implementation elements of earlier runs when only the
    behaviour phase is left to do, else 0.

    """
    project = str(project_path)
    if not (code_dir == project or code_dir.startswith(project + "/src")):
        return 0
    elements = storage.list_all()
    count = sum(1 for e in elements if e.aspect == "implementation")
    if count <= 5:
        return 0
    try:
        read = [storage.read_element(e.id) for e in elements]
        gap = shortfall(coverage(code_dir, read, methodology))
    except Exception:  # coverage cannot be measured: the element count decides
        return count
    return 0 if gap else count


@implements("COM-1704", "COM-2294")
def pass_is_last(ended: str, written: int, invalid: list[str]) -> bool:
    """Whether no further pass follows: nothing was written, or an end reason
    holds and no validation error is left to fix.

    """
    return written == 0 or bool(ended and not invalid)


@implements("COM-2294")
def shortfall_note(
    code_dir: str | Path, elements: list[Any], gap: dict[str, int]
) -> str:
    """The part of a further pass's prompt naming what is still short; "" if nothing is."""
    if not gap:
        return ""
    return (
        f"\n\nCoverage is still short (found in code minus modelled): {gap}.\n"
        f"Items found in the code that no element is credited for:\n"
        + "".join(
            f"  - {key}: {', '.join(items) or 'none listed'}\n"
            for key, items in uncredited_items(code_dir, elements, gap).items()
        )
    )


@implements("COM-2747")
def validation_note(invalid: list[str]) -> str:
    """The validation errors as the next pass's task; "" without errors."""
    if not invalid:
        return ""
    return (
        f"\n\nStrict validation of the elements this run wrote reports "
        f"{len(invalid)} errors. Fix these; do not rewrite other elements:\n"
        + "".join(f"  - {m}\n" for m in invalid)
    )


@implements("COM-1704")
def partial_reason(
    gap: dict[str, int], invalid: list[str], passes: int, ended: str
) -> str:
    """Why an ended run is partial, or "" when it is complete."""
    reason = ""
    if gap:
        reason = f"coverage short after {passes} passes ({ended or 'no writes'}): {gap}"
    if invalid:
        reason = f"{reason} {len(invalid)} strict validation errors".strip()
    return reason


@implements("COM-2294", "COM-2902")
def uncredited_items(
    code_dir: str | Path,
    elements: list[Any],
    gap: dict[str, int],
    limit: int = _ITEM_LIMIT,
) -> dict[str, list[str]]:
    """Per short counter, code items no element names (path or folder), bounded in length.

    Each list holds at most ``limit`` labels of at most 120 characters, then a
    ``+N more`` entry.
    """
    text = "\n".join(
        f"{_field(e, 'title')} {_field(e, 'content')} {_field(e, 'provenance_source')}"
        f" {_field(e, 'provenance')} {' '.join(_sources(e))}"
        for e in elements
    ).lower()
    found = found_items(code_dir)
    result: dict[str, list[str]] = {}
    for key in gap:
        labels = [
            label
            for label in dict.fromkeys(found.get(key, []))
            if label.lower() not in text
        ]
        shown = [label[:_LABEL_LIMIT] for label in labels[:limit]]
        if len(labels) > limit:
            shown.append(f"+{len(labels) - limit} more")
        result[key] = shown
    return result


#: Folder and file names that say where code sits, never what it does for the user.
_LAYER_NAMES = {
    "app",
    "src",
    "server",
    "client",
    "public",
    "scripts",
    "lib",
    "libs",
    "components",
    "utils",
    "util",
    "helpers",
    "routes",
    "router",
    "controllers",
    "models",
    "entities",
    "screens",
    "pages",
    "views",
    "api",
    "services",
    "hooks",
    "assets",
    "styles",
    "config",
    "types",
    "store",
    "navigation",
    "backend",
    "frontend",
    "web",
    "mobile",
    "common",
    "shared",
    "core",
    "index",
    "main",
    "layout",
    "page",
    "route",
    "db",
    "middleware",
    "schemas",
    "dto",
    "tabs",
    "test",
    "tests",
}
_ROLE_SUFFIX = re.compile(
    r"(?:screen|page|controller|service|model|router|routes?|api|view)$"
)


def _feature_key(rel: Path) -> str:
    """The functional name a file serves: its stem or nearest folder that is not a layer."""
    for part in [rel.stem, *reversed(rel.parent.parts)]:
        word = re.sub(r"[\[\]()+_.]", "", part).lower()
        word = _ROLE_SUFFIX.sub("", word) or word
        if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        if word and word not in _LAYER_NAMES and not word.startswith("layout"):
            return word
    return ""


@implements("COM-2657.derive_functional_modules", read_only=True)
def derive_functional_modules(code_dir: str | Path) -> list[dict[str, Any]]:
    """Functional parts of the application, each with its responsibility.

    A module is the feature its screens, routes, controllers and entities
    serve (``items`` for ``routes/items.ts``, ``models/Item.ts`` and
    ``app/items.tsx``), never a top-level folder such as ``app`` or ``server``.
    """
    from src.cli.reengineer_scope import SPEC_EDITOR_SKIPPED_DIRS, is_spec_editor_path

    root = Path(code_dir)
    parts: dict[str, dict[str, set[str]]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        is_root = not rel_dir.parts
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and not (is_root and d in SPEC_EDITOR_SKIPPED_DIRS)
            and not d.startswith(".")
        ]
        for name in filenames:
            rel = Path(dirpath, name).relative_to(root)
            if is_spec_editor_path(rel):
                continue
            if ".test." in name or ".spec." in name or "__tests__" in rel.parts:
                continue
            kinds: set[str] = set()
            if (
                rel.suffix in _SCREEN_SUFFIXES
                and (
                    _SCREEN_DIRS & set(rel.parts)
                    or _EXPO_SCREEN_DIR in rel.parts
                    or rel.stem.endswith("Screen")
                )
                and rel.stem[:1] not in {"_", "+"}
                and rel.stem != "layout"
            ):
                kinds.add("screens")
            if rel.suffix in _CODE_SUFFIXES:
                try:
                    text = (root / rel).read_text(errors="ignore")
                except OSError:
                    continue
                for kind, pattern in (
                    ("entities", _ENTITY),
                    ("routes", _ROUTE),
                    ("controllers", _CONTROLLER),
                ):
                    if pattern.search(text):
                        kinds.add(kind)
            key = _feature_key(rel) if kinds else ""
            if key:
                for kind in kinds:
                    parts.setdefault(key, {}).setdefault(kind, set()).add(str(rel))
    return [
        {
            "name": key.replace("-", " ").title(),
            "responsibility": f"{key.replace('-', ' ')}: "
            + "; ".join(
                f"{kind} in {', '.join(sorted(files))}"
                for kind, files in sorted(found.items())
            ),
            "files": sorted({f for files in found.values() for f in files}),
        }
        for key, found in sorted(parts.items())
    ]


@implements("COM-2312", note="a single-folder task is not split.")
def split_scopes(code_dir: str | Path) -> list[dict[str, str]]:
    """One scope per backend feature folder and per frontend area; [] if not splittable."""
    from src.cli.reengineer_scope import SPEC_EDITOR_SKIPPED_DIRS

    root = Path(code_dir)
    scopes: list[dict[str, str]] = []
    for rel in _BACKEND_ROOTS:
        base = root / rel
        if not base.is_dir():
            continue
        is_root = base == root
        subs = sorted(
            d
            for d in base.iterdir()
            if d.is_dir()
            and d.name not in _SKIP_DIRS
            and not (is_root and d.name in SPEC_EDITOR_SKIPPED_DIRS)
            and not d.name.startswith(".")
            and any(f.suffix in _CODE_SUFFIXES for f in d.rglob("*") if f.is_file())
        )
        if subs:
            scopes += [
                {"kind": "backend", "path": str(d.relative_to(root))} for d in subs
            ]
            break
    for rel in ("frontend", "web", "client", "packages/frontend"):
        base = root / rel
        if base.is_dir():
            areas = sorted(
                d
                for d in base.iterdir()
                if d.is_dir()
                and d.name not in _SKIP_DIRS
                and not d.name.startswith(".")
            )
            scopes += [
                {"kind": "frontend", "path": str(d.relative_to(root))} for d in areas
            ]
    return scopes if len(scopes) > 1 else []


def _link_targets(element: Any) -> list[str]:
    rels = getattr(element, "relationships", None)
    if rels is None and isinstance(element, dict):
        rels = element.get("relationships")
    targets: list[str] = []
    for entries in (rels or {}).values():
        for entry in entries or []:
            target = (
                entry.get("target")
                if isinstance(entry, dict)
                else getattr(entry, "target", None)
            )
            if target:
                targets.append(str(target))
    return targets


@implements("COM-2319", note="a link counts in either direction: from the")
def unattached_api_endpoints(elements: list[Any]) -> list[str]:
    """Ids of api_endpoint elements with neither a parent nor a link.


    endpoint to its module or endpoint section, or from one of them to it.
    """
    linked = {t for element in elements for t in _link_targets(element)}
    return sorted(
        _field(e, "id")
        for e in elements
        if _field(e, "element_type") == "api_endpoint"
        and not _field(e, "parent")
        and not _link_targets(e)
        and _field(e, "id") not in linked
    )


@implements("COM-2747")
def ensure_reengineer_source(
    storage: Any, methodology: Any, code_dir: str | Path
) -> str | None:
    """Return the source element id for a reengineer run over ``code_dir``, creating it once."""
    from src.agents.open_core_analysis import auto_start_suppressed
    from src.config.methodology import get_aspect
    from src.storage.models import Element, ElementStatus

    if methodology is None:
        return None
    aspect_def = get_aspect(methodology, "sources")
    if aspect_def is None or not aspect_def.element_types:
        return None
    type_names = [et.name for et in aspect_def.element_types]
    source_type = "source" if "source" in type_names else type_names[0]
    root = Path(code_dir).resolve()
    title = f"Reengineer: {root.name or str(root)}"
    for summary in storage.list_aspect("sources"):
        if summary.title.strip().lower() == title.strip().lower():
            return summary.id
    with auto_start_suppressed():
        res = storage.write_element(
            Element(
                id="",
                aspect="sources",
                element_type=source_type,
                title=title,
                content=f"Source codebase for reengineer run: {root}",
                status=ElementStatus.CONFIRMED,
            ),
            id_prefix="SRC",
            intent="create",
            dedupe_by_title=True,
        )
    return res.element_id


_LAYER_DIR_ROLES: dict[str, str] = {
    "ui": "presentation",
    "web": "presentation",
    "frontend": "presentation",
    "views": "presentation",
    "pages": "presentation",
    "screens": "presentation",
    "components": "presentation",
    "api": "interface",
    "routes": "interface",
    "routers": "interface",
    "controllers": "interface",
    "handlers": "interface",
    "endpoints": "interface",
    "http": "interface",
    "mcp": "interface",
    "cli": "interface",
    "service": "application",
    "services": "application",
    "domain": "application",
    "core": "application",
    "usecases": "application",
    "use_cases": "application",
    "application": "application",
    "agents": "application",
    "workflows": "application",
    "business": "application",
    "storage": "data",
    "db": "data",
    "database": "data",
    "data": "data",
    "data_access": "data",
    "persistence": "data",
    "repositories": "data",
    "repository": "data",
    "repo": "data",
    "dao": "data",
    "store": "data",
    "llm": "gateway",
    "ai": "gateway",
    "gateway": "gateway",
    "gateways": "gateway",
    "providers": "gateway",
    "integrations": "gateway",
}
_DATA_ACCESS_DIRS = frozenset(
    name for name, role in _LAYER_DIR_ROLES.items() if role == "data"
)
_DATA_ACCESS_STEMS = frozenset(
    {
        "storage",
        "db",
        "database",
        "data_access",
        "repository",
        "store",
        "persistence",
        "dao",
    }
)
_DATA_ACCESS_STEM_SUFFIXES = ("_storage", "_repository", "_repo", "_dao", "_store")
_LLM_GATEWAY_DIRS = frozenset({"llm", "ai"})
_LLM_CONTENT_RE = re.compile(
    r"\b(?:openai|anthropic|litellm|google\.genai|genai|provider\.complete|llm_gateway|complete\s*\()",
    re.IGNORECASE,
)
_RULE_PROPOSAL_TAGS = ("architecture-rule", "rule-proposal")
_METHODOLOGY_ATTR_WARNING_PREFIXES = (
    "attribute_undeclared:",
    "attribute_type:",
    "attribute_value:",
)


def _discover_starting_rule_structure(root: Path) -> dict[str, Any]:
    """Scan ``root`` for architectural layers, data-access layer, and LLM gateway."""
    from src.cli.reengineer_scope import SPEC_EDITOR_SKIPPED_DIRS, is_spec_editor_path

    layers: dict[str, set[str]] = {}
    data_access_paths: set[str] = set()
    llm_gateway_paths: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        is_root = not rel_dir.parts
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and d not in _TEST_DIRS
            and not d.startswith(".")
            and not (is_root and d in SPEC_EDITOR_SKIPPED_DIRS)
        ]
        code_files = []
        for name in filenames:
            rel_file = rel_dir / name
            if is_spec_editor_path(rel_file):
                continue
            lower_name = name.lower()
            if (
                ".test." in lower_name
                or ".spec." in lower_name
                or lower_name.startswith("test_")
                or lower_name.endswith("_test.py")
            ):
                continue
            if Path(name).suffix in _SOURCE_SUFFIXES:
                code_files.append((name, rel_file))
        if not code_files:
            continue

        rel_parts_lower = [part.lower() for part in rel_dir.parts]
        for idx, part in enumerate(rel_parts_lower):
            role = _LAYER_DIR_ROLES.get(part)
            if role:
                layer_path = Path(*rel_dir.parts[: idx + 1]).as_posix()
                layers.setdefault(role, set()).add(layer_path)
                if part in _DATA_ACCESS_DIRS:
                    data_access_paths.add(layer_path)
                if part in _LLM_GATEWAY_DIRS:
                    llm_gateway_paths.add(layer_path)

        for name, rel_file in code_files:
            stem = Path(name).stem.lower()
            rel_posix = rel_file.as_posix()
            if stem in _DATA_ACCESS_STEMS or stem.endswith(_DATA_ACCESS_STEM_SUFFIXES):
                data_access_paths.add(rel_posix)
            is_llm_named = "llm" in stem or any(
                p in _LLM_GATEWAY_DIRS for p in rel_parts_lower
            )
            is_gateway_named = "gateway" in stem or "gateway" in rel_parts_lower
            if is_llm_named:
                llm_gateway_paths.add(rel_posix)
            elif is_gateway_named:
                try:
                    text = (Path(dirpath) / name).read_text(errors="ignore")
                except OSError:
                    text = ""
                if _LLM_CONTENT_RE.search(text):
                    llm_gateway_paths.add(rel_posix)

    return {
        "layers": {role: sorted(paths) for role, paths in sorted(layers.items())},
        "data_access": sorted(data_access_paths),
        "llm_gateway": sorted(llm_gateway_paths),
    }


@implements("COM-3025")
def propose_starting_rules(
    code_dir: str | Path, *, storage: Any = None
) -> list[Element]:
    """Propose draft starting architecture rules from the structure discovered in ``code_dir``.

    Inspects the repository for architectural layers, a single data-access layer,
    and a single LLM gateway, returning draft ``sources.source`` proposals with
    ``owner_approved`` set to ``False`` for owner approval. When ``storage`` is
    provided, each proposal is persisted via ``storage.write_element``.
    """
    from src.agents.open_core_analysis import auto_start_suppressed
    from src.storage.models import Element, ElementStatus

    root = Path(code_dir)
    if not root.is_dir():
        return []

    structure = _discover_starting_rule_structure(root)
    drafts: list[Element] = []

    layers: dict[str, list[str]] = structure["layers"]
    if len(layers) >= 2:
        layer_files = sorted({p for paths in layers.values() for p in paths})
        layer_summary = "; ".join(
            f"{role} ({', '.join(paths)})" for role, paths in layers.items()
        )
        drafts.append(
            Element(
                id="",
                aspect="sources",
                element_type="source",
                title="Starting architecture rule: preserve layer boundaries",
                status=ElementStatus.DRAFT,
                tags=list(_RULE_PROPOSAL_TAGS),
                attributes={
                    "owner_approved": False,
                    "kind": "technical",
                    "files": layer_files,
                    "detected_by": "reengineer",
                    "author_kind": "agent",
                },
                content=(
                    "Proposed starting architecture rule (draft, awaiting owner approval).\n\n"
                    f"Discovered layers: {layer_summary}.\n"
                    "Dependencies should flow along the discovered layer boundaries without "
                    "upward cycles or cross-layer shortcuts."
                ),
            )
        )

    data_access: list[str] = structure["data_access"]
    if data_access:
        drafts.append(
            Element(
                id="",
                aspect="sources",
                element_type="source",
                title="Starting architecture rule: one data-access layer",
                status=ElementStatus.DRAFT,
                tags=list(_RULE_PROPOSAL_TAGS),
                attributes={
                    "owner_approved": False,
                    "kind": "technical",
                    "files": data_access,
                    "detected_by": "reengineer",
                    "author_kind": "agent",
                },
                content=(
                    "Proposed starting architecture rule (draft, awaiting owner approval).\n\n"
                    f"Discovered data-access layer: {', '.join(data_access)}.\n"
                    "All persistent state reads and writes must go through this single "
                    "data-access layer rather than accessing storage directly from other layers."
                ),
            )
        )

    llm_gateway: list[str] = structure["llm_gateway"]
    if llm_gateway:
        drafts.append(
            Element(
                id="",
                aspect="sources",
                element_type="source",
                title="Starting architecture rule: one gateway to the LLM",
                status=ElementStatus.DRAFT,
                tags=list(_RULE_PROPOSAL_TAGS),
                attributes={
                    "owner_approved": False,
                    "kind": "technical",
                    "files": llm_gateway,
                    "detected_by": "reengineer",
                    "author_kind": "agent",
                },
                content=(
                    "Proposed starting architecture rule (draft, awaiting owner approval).\n\n"
                    f"Discovered LLM gateway: {', '.join(llm_gateway)}.\n"
                    "All LLM provider calls and model selection must go through this single "
                    "gateway rather than calling provider SDKs directly."
                ),
            )
        )

    if storage is None:
        return [
            draft.model_copy(update={"id": f"SRC-RULE-{idx}"})
            for idx, draft in enumerate(drafts, start=1)
        ]

    persisted: list[Element] = []
    with auto_start_suppressed():
        for draft in drafts:
            res = storage.write_element(
                draft,
                id_prefix="SRC",
                intent="create",
                dedupe_by_title=True,
            )
            persisted.append(storage.read_element(res.element_id))
    return persisted


@implements(
    "COM-2747",
    "COM-3025",
    note="strict validation of the elements the run wrote, including proposed rules.",
)
def validate_reengineer_pass(
    storage: Any, methodology: Any, written_ids: Any
) -> list[str]:
    """

    Returns one message per error of the project's validation on a written
    element; warnings do not block completion except methodology attribute
    violations on proposed architecture rules. The caller passes the errors to
    the next pass as its task and does not report complete while any remain.
    """
    from src.mcp.validator import validate

    written = set(written_ids)
    if not written:
        return []
    report = validate(storage, methodology, fix=False)
    errors = [
        f"{finding.element_id}: {finding.message}"
        for finding in report.errors
        if finding.element_id in written
    ]

    proposed_rule_ids: set[str] = set()
    for eid in sorted(written):
        try:
            el = storage.read_element(eid)
        except Exception:
            continue
        tags = set(getattr(el, "tags", None) or ())
        is_proposed_rule = "rule-proposal" in tags or (
            getattr(el, "aspect", "") == "sources" and "architecture-rule" in tags
        )
        if not is_proposed_rule:
            continue
        proposed_rule_ids.add(eid)
        attrs = getattr(el, "attributes", None) or {}
        if attrs.get("owner_approved") is not False:
            errors.append(
                f"{eid}: proposed architecture rule must set owner_approved to false"
            )

    if proposed_rule_ids:
        for finding in report.warnings:
            if finding.element_id in proposed_rule_ids and finding.message.startswith(
                _METHODOLOGY_ATTR_WARNING_PREFIXES
            ):
                errors.append(f"{finding.element_id}: {finding.message}")

    return errors


@implements("COM-2294", note="uncovered counted items and a valid CLI next command.")
def remaining_report(
    cov: dict[str, dict[str, int]], code_dir: str, project: str, deep: bool
) -> dict[str, Any]:
    """

    The next command is the top-level ``spec-editor reengineer`` for the same
    code directory and project, with ``--deep`` when the run was not deep.
    """
    gap = shortfall(cov)
    remaining = sum(gap.values())
    report: dict[str, Any] = {"remaining_items": remaining, "remaining": gap}
    if remaining:
        flag = "" if deep else " --deep"
        report["next"] = (
            f"spec-editor reengineer{flag} {shlex.quote(code_dir)} -p {shlex.quote(project)}"
        )
    return report


def _status_value(element: Any) -> str:
    raw = _value(element, "status", "")
    if hasattr(raw, "value"):
        return str(raw.value)
    return str(raw or "").strip().lower()


def _recorded_files_missing(element: Any, code_dir: str | Path) -> list[str]:
    """Normalized provenance paths of ``element`` when all of them are gone from ``code_dir``."""
    root = Path(code_dir)
    if not root.is_dir():
        return []
    norm_paths: list[str] = []
    for src in _sources(element):
        norm = _normalize_source_path(src, code_dir=root)
        if norm and norm not in norm_paths:
            norm_paths.append(norm)
    if not norm_paths:
        return []
    for norm in norm_paths:
        candidate = Path(norm) if norm.startswith("/") else root / norm
        if candidate.exists():
            return []
    return norm_paths


def _append_reengineer_change_note(
    base_content: str, details: list[str], reason: str, evidence: str
) -> str:
    entry = (
        f"Reengineer change ({'; '.join(details)}):\n"
        f"- Reason: {reason}\n"
        f"- Evidence: {evidence}"
    )
    if entry in base_content:
        return base_content
    if not base_content.strip():
        return entry
    return f"{base_content.rstrip()}\n\n{entry}"


@implements("COM-2780", "COM-2787", read_only=True)
def find_existing_element_for_reengineer(
    storage: Any,
    *,
    element_id: str = "",
    aspect: str = "",
    title: str = "",
) -> Any | None:
    """Resolve an existing element by id, or by same-aspect title for create-merge."""
    if storage is None:
        return None
    cleaned_id = str(element_id or "").strip()
    if cleaned_id:
        try:
            if storage.exists(cleaned_id):
                return storage.read_element(cleaned_id)
        except Exception:
            return None
        return None
    cleaned_title = str(title or "").strip().lower()
    cleaned_aspect = str(aspect or "").strip()
    if not cleaned_title or not cleaned_aspect:
        return None
    try:
        summaries = (
            storage.list_aspect(cleaned_aspect)
            if hasattr(storage, "list_aspect")
            else storage.list_all()
        )
    except Exception:
        return None
    for summary in summaries:
        if (
            _field(summary, "aspect") == cleaned_aspect
            and _field(summary, "title").strip().lower() == cleaned_title
            and _status_value(summary) != "deprecated"
        ):
            try:
                return storage.read_element(summary.id)
            except Exception:
                return None
    return None


@implements(
    "COM-2780",
    "COM-2780.keep_element_titles",
    "COM-2787",
    note="shared reengineer write-change guard across MCP, worker and open-core paths.",
)
def guard_reengineer_write(
    *,
    existing: Any | None,
    requested_status: str | None = None,
    title: str = "",
    content: str = "",
    provenance_source: str | None = None,
    provenance_sources: list[str] | None = None,
    change_reason: str = "",
    change_evidence: str = "",
    code_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Enforce COM-2787 and COM-2780 rules on every reengineer write.

    - New elements are always stored as ``reviewed``.
    - Existing ``confirmed`` elements keep ``confirmed`` unless contradicted
      with a recorded reason and code evidence.
    - Existing elements whose recorded code files are gone cannot be
      repurposed; they must be retired as ``deprecated``.
    - Any change to an existing element's status, title or meaning requires
      a reason and code evidence, and records both in the element content.
    """
    from src.providers.mcp_access import REENGINEER_STATUS_REVIEWED
    from src.storage.models import ElementStatus

    if existing is None:
        return {
            "ok": True,
            "status": REENGINEER_STATUS_REVIEWED,
            "content": content,
            "changed_fields": [],
            "reason": "",
            "evidence": "",
        }

    eid = _field(existing, "id")
    old_status = _status_value(existing) or ElementStatus.DRAFT.value
    old_title = _field(existing, "title")
    old_content = _field(existing, "content")
    req_status = str(requested_status or "").strip().lower()

    if not req_status:
        target_status = old_status
    elif req_status in (ElementStatus.CONFIRMED.value, ElementStatus.TESTED.value):
        if old_status == req_status:
            target_status = old_status
        elif old_status == ElementStatus.CONFIRMED.value:
            target_status = ElementStatus.CONFIRMED.value
        else:
            target_status = REENGINEER_STATUS_REVIEWED
    else:
        target_status = req_status

    if code_dir is not None:
        missing = _recorded_files_missing(existing, code_dir)
        if missing and target_status != ElementStatus.DEPRECATED.value:
            return {
                "ok": False,
                "error": (
                    f"Refused to repurpose element '{eid}' whose recorded source "
                    f"file(s) ({', '.join(missing)}) were removed from code; "
                    "retire it as deprecated and create a new element for new code"
                ),
            }

    status_changed = target_status != old_status
    title_changed = bool(title.strip()) and title.strip() != old_title.strip()
    content_changed = bool(content.strip()) and content.strip() != old_content.strip()
    changed_fields = [
        name
        for name, changed in (
            ("status", status_changed),
            ("title", title_changed),
            ("content", content_changed),
        )
        if changed
    ]

    if not changed_fields:
        return {
            "ok": True,
            "status": target_status,
            "content": content,
            "changed_fields": [],
            "reason": "",
            "evidence": "",
        }

    reason = str(change_reason or "").strip()
    incoming_sources: list[str] = []
    for raw in (provenance_source, *(provenance_sources or ())):
        entry = str(raw or "").strip()
        if entry and entry not in incoming_sources:
            incoming_sources.append(entry)
    evidence = str(change_evidence or "").strip() or ", ".join(incoming_sources)

    if not reason:
        if old_status == ElementStatus.CONFIRMED.value and status_changed:
            return {
                "ok": False,
                "error": (
                    f"Refused to change confirmed element '{eid}' status from "
                    f"'{old_status}' to '{target_status}' without a recorded "
                    "contradiction reason and code evidence"
                ),
            }
        return {
            "ok": False,
            "error": (
                f"Refused to change existing element '{eid}' "
                f"({', '.join(changed_fields)}) without a recorded change_reason "
                "and code evidence"
            ),
        }

    if not evidence:
        return {
            "ok": False,
            "error": (
                f"Refused to change existing element '{eid}' "
                f"({', '.join(changed_fields)}) without code evidence"
            ),
        }

    details: list[str] = []
    if status_changed:
        details.append(f"status {old_status} -> {target_status}")
    if title_changed:
        details.append(f"title {old_title!r} -> {title.strip()!r}")
    if content_changed:
        details.append("meaning updated")

    base_content = content if content.strip() else old_content
    updated_content = _append_reengineer_change_note(
        base_content, details, reason, evidence
    )
    return {
        "ok": True,
        "status": target_status,
        "content": updated_content,
        "changed_fields": changed_fields,
        "reason": reason,
        "evidence": evidence,
    }


@implements(
    "COM-2780",
    "COM-2780.keep_element_titles",
    note="retire elements whose recorded code files were removed instead of repurposing.",
)
def retire_removed_code_elements(
    storage: Any,
    code_dir: str | Path,
    *,
    actor: str = "agent:reengineer",
) -> list[dict[str, Any]]:
    """Retire existing model elements whose recorded source files no longer exist in ``code_dir``.

    Marks each such element ``deprecated`` with the removal reason and missing
    file paths recorded in its content. Retires children before parents so
    parent deprecation does not trip live-child guards.
    """
    from src.journal.context import status_provenance
    from src.storage.models import DeprecateWithLiveChildrenError, ElementStatus

    root = Path(code_dir)
    if not root.is_dir():
        return []

    summaries = list(storage.list_all())
    parent_by_id = {s.id: _field(s, "parent") for s in summaries}

    def _depth(eid: str) -> int:
        depth = 0
        seen: set[str] = set()
        cur = parent_by_id.get(eid, "")
        while cur and cur not in seen:
            seen.add(cur)
            depth += 1
            cur = parent_by_id.get(cur, "")
        return depth

    candidates: list[tuple[Any, list[str]]] = []
    for summary in summaries:
        if summary.aspect == "sources":
            continue
        if _status_value(summary) == ElementStatus.DEPRECATED.value:
            continue
        try:
            el = storage.read_element(summary.id)
        except Exception:
            continue
        missing = _recorded_files_missing(el, root)
        if missing:
            candidates.append((el, missing))

    candidates.sort(key=lambda pair: (-_depth(pair[0].id), pair[0].id))

    retired: list[dict[str, Any]] = []
    write_prov = status_provenance(default_actor=actor)
    for el, missing in candidates:
        evidence = ", ".join(missing)
        reason = f"Source file(s) removed from code: {evidence}"
        guard = guard_reengineer_write(
            existing=el,
            requested_status=ElementStatus.DEPRECATED.value,
            change_reason=reason,
            change_evidence=evidence,
            code_dir=root,
        )
        if not guard["ok"]:
            continue
        updated = el.model_copy(
            update={
                "status": ElementStatus.DEPRECATED,
                "content": guard["content"],
            }
        )
        try:
            storage.write_element(
                updated,
                intent="update",
                actor=write_prov["actor"],
                run_id=write_prov["run_id"],
            )
        except DeprecateWithLiveChildrenError:
            continue
        retired.append(
            {
                "element_id": el.id,
                "title": el.title,
                "missing_sources": missing,
                "reason": reason,
                "evidence": evidence,
            }
        )
    return retired
