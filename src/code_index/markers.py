"""The single definition of the code-marker grammar.





Every reader of markers (the coverage index behind code_bindings, the
coverage/drift scan, the verifier's description-vs-code check,
verify_implements) goes through ``scan_markers``; nobody else owns a
marker pattern.

Recognised forms: implements decorators, implements_module statements,
verifies test decorators, and data-spec-id JSX attributes.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from src.tracing import implements, implements_module

implements_module("COM-1053", "MOD-005.scan_markers", "REQ-374")


#: The default configurable file-type list of the marker scan (COM-1055).
DEFAULT_FILE_TYPES = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".mjs",
        ".astro",
        ".md",
        ".mdx",
        ".css",
        ".html",
        ".yaml",
        ".rs",
    }
)


def _code_config(project_root: Path) -> dict:
    try:
        import os

        from src.config.layered_settings import LOCAL_FILE, _env_layer, _read_yaml

        env_code = _env_layer(dict(os.environ)).get("code")
        if isinstance(env_code, dict):
            return env_code
        code = _read_yaml(project_root / LOCAL_FILE).get("code")
    except Exception:
        return {}
    return code if isinstance(code, dict) else {}


@implements("COM-1055", "MOD-005.resolve_code_roots")
def resolve_code_roots(project_root: str | Path) -> list[Path]:
    """The only place that decides a project's code roots (COM-1055).




    The declared ``code.repos`` (each ``root`` joined with its ``paths``), else
    the project root; every scan prunes the ignored directories (the shared
    COM-267 list) before descending. An empty declared scope stays empty.
    A fixed ``src`` is never assumed.
    """
    from src.agents.evidence.ignored_paths import is_ignored

    root = Path(project_root).resolve()
    repos = _code_config(root).get("repos")
    if not repos:
        return [root]
    roots: list[Path] = []
    for entry in repos if isinstance(repos, list) else []:
        if not isinstance(entry, dict):
            continue
        repo_root = Path(str(entry.get("root") or "."))
        if not repo_root.is_absolute():
            repo_root = root / repo_root
        paths = entry.get("paths") or ["."]
        for sub in paths if isinstance(paths, list) else [paths]:
            if str(sub).startswith(":("):
                continue
            path = (repo_root / str(sub)).resolve()
            if path.is_relative_to(root) and is_ignored(path.relative_to(root)):
                continue
            if path.is_dir() and path not in roots:
                roots.append(path)
    return roots


@implements("MOD-005.resolve_code_repos")
def resolve_code_repos(project_root: str | Path) -> list[Path]:
    """The declared ``code.repos`` as git roots; the evidence scope.



    Each entry's ``root`` (relative to the project root), else the project
    root when nothing is declared. Callers that need a git root or the scope
    of evidence take it from here, not from the project path.
    """
    root = Path(project_root).resolve()
    repos = _code_config(root).get("repos")
    found: list[Path] = []
    for entry in repos if isinstance(repos, list) else []:
        if not isinstance(entry, dict):
            continue
        repo = Path(str(entry.get("root") or "."))
        repo = (repo if repo.is_absolute() else root / repo).resolve()
        if repo.is_dir() and repo not in found:
            found.append(repo)
    return found or [root]


def code_file_types(project_root: str | Path) -> frozenset[str]:
    """The default file-type list plus ``code.file_types`` of local.yaml."""
    extra = _code_config(Path(project_root).resolve()).get("file_types") or []
    return DEFAULT_FILE_TYPES | {
        e if e.startswith(".") else f".{e}" for e in extra if isinstance(e, str)
    }


_ID = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-\d+(?:\.[A-Za-z_]\w*)?"

_JSX_RE = re.compile(rf"""data-spec-id\s*=\s*["']({_ID})["']""")
_ID_RE = re.compile(_ID)
# Comment/docstring form: ``@implements ID[, ID ...]`` (a call form has "(" after the name).
_COMMENT_RE = re.compile(rf"@implements[ \t]+((?:{_ID})(?:[ \t]*,[ \t]*(?:{_ID}))*)")
# Quoted literals are consumed before looking for comments, so inline markers
# count without treating captions or ordinary string values as bindings.
_COMMENT_REGIONS = re.compile(
    r"(?P<comment>\#[^\n]*|//[^\n]*|/\*[\s\S]*?\*/|<!--[\s\S]*?-->"
    r'|"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\')'
    r'|"(?:\\[\s\S]|[^"\\])*"|\'(?:\\[\s\S]|[^\'\\])*\'|`(?:\\[\s\S]|[^`\\])*`'
)

_DEF_RE = re.compile(
    r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:def|class|function\*?|const|interface|type)\s+(\w+)"
)


@dataclass(frozen=True)
class Marker:
    element_id: str
    line: int  # 1-based
    form: str  # "decorator" | "module" | "verifies" | "jsx" | "comment"


_UNPARSED = object()

# Names a python marker call can carry; ``implements`` also covers
# ``implements_module``. A file holding neither cannot carry a marker.
_PY_MARKER_TOKENS = ("implements", "verifies")


@implements("COM-2632")
def has_marker_token(text: str) -> bool:
    """Whether python ``text`` may hold a marker call, so is worth parsing."""
    return any(token in text for token in _PY_MARKER_TOKENS)


@implements("COM-647", note="use comment/docstring regions, including inline comments.")
def scan_comment_markers(text: str) -> list[Marker]:
    """Comment/docstring ``@implements ID[, ID]`` markers (COM-647).

    Read next to :func:`scan_markers` by the coverage index, so an element named
    only by a comment-form marker is not reported as without ``@implements``.
    """
    found = []
    for region in _COMMENT_REGIONS.finditer(text):
        if region.lastgroup != "comment":
            continue
        for match in _COMMENT_RE.finditer(text, region.start(), region.end()):
            line = text.count("\n", 0, match.start()) + 1
            found += [
                Marker(i, line, "comment")
                for i in _ID_RE.findall(match.group(1))
                if not i.startswith("SRC-")
            ]
    return found


@implements("COM-546", "COM-2564", "COM-2632")
def scan_markers(
    text: str, path: str = "", *, tree: ast.Module | None | object = _UNPARSED
) -> list[Marker]:
    """Read executable declarations and JSX bindings for persistent elements.

    A python file without a marker token is not parsed; a caller that also
    resolves the markers' symbols passes its ``parse_tree`` result as
    ``tree`` so the file is parsed once.

    """
    if Path(path).suffix != ".py":
        return [
            Marker(match.group(1), text.count("\n", 0, match.start()) + 1, "jsx")
            for match in _JSX_RE.finditer(text)
            if not match.group(1).startswith("SRC-")
        ]
    if not has_marker_token(text):
        return []
    if tree is _UNPARSED:
        tree = _parsed(text)[0]
    if tree is None:
        return []
    module = cast(ast.Module, tree)
    found = []

    def add(call, form):
        if not isinstance(call, ast.Call):
            return
        name = (
            call.func.id
            if isinstance(call.func, ast.Name)
            else (call.func.attr if isinstance(call.func, ast.Attribute) else "")
        )
        expected = "implements_module" if form == "module" else None
        if (expected and name != expected) or (
            not expected and name not in {"implements", "verifies"}
        ):
            return
        marker_form = "verifies" if name == "verifies" else form
        for arg in call.args:
            if (
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and _ID_RE.fullmatch(arg.value)
                and not arg.value.startswith("SRC-")
            ):
                found.append(Marker(arg.value, call.lineno, marker_form))

    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                add(decorator, "decorator")
    for node in module.body:
        if isinstance(node, ast.Expr):
            add(node.value, "module")
    return sorted(found, key=lambda marker: marker.line)


def parse_tree(text: str) -> ast.Module | None:
    """The python tree of ``text``; None when it does not parse."""
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


# Operator hotfix 24.11 (SRC-BUG-1827): one parse and one decorator table per
# file; a scan of the code base took 371 s, now 14 s, with equal results.
# The text object parsed last, with its tree and lines. A scan reads a file
# once and resolves each of its markers with that same ``text`` object.
_LAST_PARSED: tuple[str, ast.Module | None, list[str]] | None = None


def _parsed(text: str) -> tuple[ast.Module | None, list[str]]:
    """``(parse_tree(text), text.splitlines())``, kept for the text parsed last.

    A caller that passes no ``tree`` used to parse and split the file again
    for every marker in it; the same ``text`` object now costs one parse.
    """
    global _LAST_PARSED
    last = _LAST_PARSED
    if last is not None and last[0] is text:
        return last[1], last[2]
    tree, lines = parse_tree(text), text.splitlines()
    _LAST_PARSED = (text, tree, lines)
    return tree, lines


def _decorator_ranges(tree: ast.Module) -> list[tuple[int, int, str]]:
    """``(first line, last line, definition name)`` of every decorator, in walk order.

    Built once and kept on the tree: walking the whole tree for each marker
    made a scan quadratic in the markers of a file.
    """
    ranges = getattr(tree, "_marker_decorator_ranges", None)
    if ranges is None:
        ranges = [
            (decorator.lineno, decorator.end_lineno, node.name)
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            for decorator in node.decorator_list
        ]
        tree._marker_decorator_ranges = ranges  # type: ignore[attr-defined]
    return ranges


@implements("COM-2587")
def resolve_marker_symbol(
    text: str,
    line: int,
    *,
    lines: list[str] | None = None,
    tree: ast.Module | None | object = _UNPARSED,
) -> str | None:
    """The symbol the marker at 1-based ``line`` binds to; None for module level.

    A marker above a definition (comment or decorator) binds to that
    definition; a marker inside a definition (docstring, trailing comment)
    binds to the innermost enclosing one. A caller resolving many markers of
    one file passes the ``parse_tree`` result as ``tree`` so the file is
    parsed once; without it, the same ``text`` object is parsed once too.
    """
    if tree is _UNPARSED:
        tree, kept_lines = _parsed(text)
        lines = kept_lines if lines is None else lines
    if tree is not None:
        module = cast(ast.Module, tree)
        for first, last, name in _decorator_ranges(module):
            if first <= line <= last:
                return name
        if any(
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "implements_module"
            and node.lineno <= line <= cast(int, node.end_lineno)
            for node in module.body
        ):
            return None
    lines = text.splitlines() if lines is None else lines
    if not 1 <= line <= len(lines):
        return None
    marker_line = lines[line - 1]
    indent = len(marker_line) - len(marker_line.lstrip())

    own = _DEF_RE.match(marker_line)
    if own:
        return own.group(2)

    for next_index in range(line, len(lines)):
        nxt = lines[next_index]
        stripped = nxt.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*", "@")):
            continue
        m = _DEF_RE.match(nxt)
        if m and len(m.group(1)) <= indent:
            return m.group(2)
        break

    for prev in range(line - 2, -1, -1):
        m = _DEF_RE.match(lines[prev])
        if m and len(m.group(1)) < indent:
            return m.group(2)
    return None
