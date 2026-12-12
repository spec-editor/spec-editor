"""Coverage of a reengineer run: what the code holds versus what is modelled.

The one definition of the coverage counters, further passes and end reasons,
in the public core; the core-only run reports them (COM-2815, COM-384).

"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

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
    "COM-2897",
    "COM-2902",
    "COM-2903",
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
_CODE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".java", ".go", ".kt", ".cs"}
_ENTITY = re.compile(
    r"^class\s+\w+\((?:[\w.]*(?:Base|Model|Entity|Document)[\w.]*)[,)]|^\s*@Entity\b"
    # Mongoose/Sequelize models and WatermelonDB-style ``extends Model`` classes
    # (not the one right under an @Entity decorator, which is already counted).
    r"|\bmongoose\.model\(|\bsequelize\.define\("
    r"|(?<!\)\n)^(?:export\s+)?(?:default\s+)?class\s+\w+\s+extends\s+Model\b",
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
_ROUTE = re.compile(
    r"@\w+\.(?:get|post|put|delete|patch|route)\(|@(?:Get|Post|Put|Delete|Patch)Mapping?\(|"
    r"@(?:Get|Post|Put|Delete|Patch)\(|"
    # Express: app.get('/x', ...) / router.post('/y', ...)
    r"(?<![@\w.])(?:app|router|server)\.(?:get|post|put|delete|patch)\(\s*['\"`]/"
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
    note="the screen definition the scenario step uses too.",
    read_only=True,
)
def found_items(code_dir: str | Path) -> dict[str, list[str]]:
    """The items the code at ``code_dir`` holds per counter (one path per occurrence).

    Dot folders are skipped except CI.
    Screens, server routes and entities of Expo/React Native, Next.js app
    router and Express/Node trees count alongside NestJS and Flask ones.
    """
    from src.cli.reengineer_scope import is_expo_project, is_screen_file

    root = Path(code_dir)
    items: dict[str, list[str]] = {key: [] for key in _MODELLED_TYPES}
    is_expo = is_expo_project(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        in_workflows = rel.parts[:2] == (".github", "workflows")
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and (
                not d.startswith(".")
                or (d == ".github" and not rel.parts)
                or (rel.parts == (".github",) and d == "workflows")
            )
        ]
        for name in filenames:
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
        subs = (
            [
                d
                for d in base.iterdir()
                if d.is_dir()
                and d.name not in _SKIP_DIRS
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
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
        ]
        for name in filenames:
            rel = rel_dir / name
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


@implements(
    "COM-2308",
    "COM-2897",
    note="compare the same found paths against provenance; cap modelled at found.",
)
def coverage(
    code_dir: str | Path, elements: list[Any], methodology: Any = None
) -> dict[str, dict[str, int]]:
    """"""
    items = found_items(code_dir)
    found = {key: len(paths) for key, paths in items.items()}
    return {
        "found": found,
        "modelled": cap_coverage_counts(
            found, modelled_counts(elements, methodology, items)
        ),
    }


def shortfall(cov: dict[str, dict[str, int]]) -> dict[str, int]:
    """Counters whose modelled count is below the found count, with the gap."""
    return {
        key: found - cov["modelled"].get(key, 0)
        for key, found in cov["found"].items()
        if cov["modelled"].get(key, 0) < found
    }


def finished_phases(requested: list[str], cov: dict[str, dict[str, int]]) -> list[str]:
    """Requested phases whose counters all reached the found counts."""
    gap = shortfall(cov)
    return [
        p
        for p in requested
        if p not in PHASE_COUNTERS or not any(c in gap for c in PHASE_COUNTERS[p])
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


@implements("COM-2656", "COM-2903")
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
) -> str:
    """Why passes stop after ``attempt``, or ``""`` while another pass is due.

    Passes go on until coverage meets the found counts, a pass leaves every
    short counter as the pass before it left it (the reason names them), or
    the stated pass budget is spent. With coverage met and ``unnamed_share``,
    passes go on while unnamed non-test source files remain and each pass
    lowers ``unnamed_share``. With coverage met and a ``threshold``,
    passes go on while the ``(index, orphans)`` of the core metrics report
    miss it and each connectivity pass (``previous_connectivity`` is the
    value before it) makes progress; such an end names connectivity.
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
        if not unmet:
            return (
                "coverage met" if threshold is None else "coverage and connectivity met"
            )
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
    root = Path(code_dir)
    parts: dict[str, dict[str, set[str]]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
        ]
        for name in filenames:
            rel = Path(dirpath, name).relative_to(root)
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
    root = Path(code_dir)
    scopes: list[dict[str, str]] = []
    for rel in _BACKEND_ROOTS:
        base = root / rel
        if not base.is_dir():
            continue
        subs = sorted(
            d
            for d in base.iterdir()
            if d.is_dir()
            and d.name not in _SKIP_DIRS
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


@implements("COM-2747", note="strict validation of the elements the run wrote.")
def validate_reengineer_pass(
    storage: Any, methodology: Any, written_ids: Any
) -> list[str]:
    """

    Returns one message per error of the project's validation on a written
    element; warnings do not block completion. The caller passes the errors to
    the next pass as its task and does not report complete while any remain.
    """
    from src.mcp.validator import validate

    written = set(written_ids)
    if not written:
        return []
    report = validate(storage, methodology, fix=False)
    return [
        f"{finding.element_id}: {finding.message}"
        for finding in report.errors
        if finding.element_id in written
    ]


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
