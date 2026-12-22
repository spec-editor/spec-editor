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
        ".mts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".astro",
        ".md",
        ".mdx",
        ".css",
        ".html",
        ".yaml",
        ".rs",
        ".go",
        ".java",
        ".cs",
    }
)

#: Non-Python code suffixes handled by ``scan_multilang_bindings`` (COM-3158).
_MULTILANG_SUFFIXES = frozenset(
    {
        ".ts",
        ".tsx",
        ".mts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".rs",
        ".go",
        ".java",
        ".cs",
    }
)

#: Suffixes where JSX/HTML ``data-spec-id`` attributes may appear.
_JSX_SUFFIXES = frozenset(
    {
        "",
        ".ts",
        ".tsx",
        ".mts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".astro",
        ".html",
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
    r'|(?<![A-Za-z0-9_])r#+"[\s\S]*?"#+|@"(?:""|[^"])*"'
    r'|"(?:\\[\s\S]|[^"\\\n])*"|\'(?:\\[\s\S]|[^\'\\\n])*\'|`(?:\\[\s\S]|[^`\\])*`'
    r"|(?<=[\n(,=:;!&|?\[{>])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/[a-zA-Z]*"
)
_QUOTED_ID_RE = re.compile(rf"""["']({_ID})["']""")
_MULTILANG_CALL_RE = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/|<!--[\s\S]*?-->)"
    r'|(?P<string>(?<![A-Za-z0-9_])r#+"[\s\S]*?"#+|@"(?:""|[^"])*"'
    r'|"(?:\\[\s\S]|[^"\\\n])*"|(?<![A-Za-z0-9_<])\'(?:\\[\s\S]|[^\'\\\n])*\'|`(?:\\[\s\S]|[^`\\])*`)'
    r"|(?P<regex>(?<=[\n(,=:;!&|?\[{>])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/[a-zA-Z]*)"
    r"|(?P<jsx>" + rf"""data-spec-id\s*=\s*["'](?P<jsx_id>{_ID})["']""" + r")"
    r"|(?P<module>\b(?:implements_module!|implementsModule|ImplementsModule)\s*\(\s*(?P<module_args>[^)]*)\))"
    r"|(?P<decorator>(?:@implementsDecorator|@implements|@Implements|#\[implements|\[Implements|\bimplementsElement|\.implements)\s*\(\s*(?P<decorator_args>[^)]*)\))"
)

_DEF_RE = re.compile(
    r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:def|class|function\*?|const|interface|type|enum|namespace)\s+([A-Za-z_]\w*)"
)
_RUST_DEF_RE = re.compile(
    r"^(\s*)(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const)\s+)*"
    r'(?:extern\s+"[^"]+"\s+)?'
    r"(?:fn|struct|enum|trait|mod|type|const|static)\s+([A-Za-z_]\w*)"
)
_RUST_IMPL_RE = re.compile(
    r"^(\s*)impl(?:<[^>]*>)?\s+(?:[A-Za-z_]\w*(?:<[^>]*>)?\s+for\s+)?([A-Za-z_]\w*)"
)
_GO_DEF_RE = re.compile(r"^(\s*)(?:func\s+(?:\([^)]*\)\s*)?|type\s+)([A-Za-z_]\w*)")
_GO_TOP_VAR_RE = re.compile(r"^()(?:var|const)\s+([A-Za-z_]\w*)")
_OOP_TYPE_RE = re.compile(
    r"^(\s*)(?:(?:public|private|protected|internal|export|default|abstract|sealed|final|static|partial|readonly)\s+)*"
    r"(?:class|interface|enum|record|struct|namespace)\s+([A-Za-z_]\w*)"
)
_OOP_METHOD_RE = re.compile(
    r"^(\s*)(?:(?:public|private|protected|internal|static|final|abstract|virtual|override|async|synchronized|native|readonly|extern|new)\s+)+"
    r"(?:[\w<>\[\].,?]+\s+)+([A-Za-z_]\w*)\s*\("
)
_TS_METHOD_RE = re.compile(
    r"^(\s*)(?:(?:public|private|protected|static|async|abstract|override|readonly)\s+)+"
    r"([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\("
)
_DEF_PATTERNS = (
    _DEF_RE,
    _RUST_DEF_RE,
    _RUST_IMPL_RE,
    _GO_DEF_RE,
    _GO_TOP_VAR_RE,
    _OOP_TYPE_RE,
    _OOP_METHOD_RE,
    _TS_METHOD_RE,
)
_ATTR_LINE_RE = re.compile(r"^\[.*\]$")
_MODULE_DECL_RE = re.compile(
    r"^\s*(?:[\w:.]+\s*(?:\.|::)\s*)?(?:implements_module!|implementsModule|ImplementsModule)\s*\("
)


def _match_def(line: str) -> tuple[int, str] | None:
    """Return ``(indent, symbol_name)`` if ``line`` declares a symbol."""
    for pattern in _DEF_PATTERNS:
        m = pattern.match(line)
        if m:
            return len(m.group(1)), m.group(2)
    return None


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


@implements("COM-3158", "COM-3161", "COM-3164", "MOD-005.scan_multilang_bindings")
def scan_multilang_bindings(text: str, path: str = "") -> list[Marker]:
    """Scan annotations, wrappers, comments, and JSX ``data-spec-id`` for non-Python code.

    Ignores string literals and data files (anything outside code/markup suffixes).
    """
    suffix = Path(path).suffix.lower() if path else ""
    in_jsx = suffix in _JSX_SUFFIXES
    in_multilang = suffix in _MULTILANG_SUFFIXES
    if not in_jsx and not in_multilang:
        return []
    found: list[Marker] = []
    for match in _MULTILANG_CALL_RE.finditer(text):
        kind = match.lastgroup
        if kind in ("comment", "string", "regex"):
            continue
        line = text.count("\n", 0, match.start()) + 1
        if kind == "jsx" and in_jsx:
            eid = match.group("jsx_id")
            if eid and not eid.startswith("SRC-"):
                found.append(Marker(eid, line, "jsx"))
        elif kind == "module" and in_multilang:
            args = match.group("module_args") or ""
            found.extend(
                Marker(eid, line, "module")
                for eid in _QUOTED_ID_RE.findall(args)
                if not eid.startswith("SRC-")
            )
        elif kind == "decorator" and in_multilang:
            args = match.group("decorator_args") or ""
            found.extend(
                Marker(eid, line, "decorator")
                for eid in _QUOTED_ID_RE.findall(args)
                if not eid.startswith("SRC-")
            )
    if in_multilang:
        found.extend(scan_comment_markers(text))
    return sorted(found, key=lambda marker: marker.line)


@implements("COM-546", "COM-2564", "COM-2632", "COM-3158", "COM-3161", "COM-3164")
def scan_markers(
    text: str, path: str = "", *, tree: ast.Module | None | object = _UNPARSED
) -> list[Marker]:
    """Read executable declarations and JSX bindings for persistent elements.

    A python file without a marker token is not parsed; a caller that also
    resolves the markers' symbols passes its ``parse_tree`` result as
    ``tree`` so the file is parsed once.

    """
    if Path(path).suffix != ".py":
        return scan_multilang_bindings(text, path)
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


@implements("COM-2587", "COM-3158", "COM-3161", "COM-3164")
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
    if indent == 0 and _MODULE_DECL_RE.match(marker_line):
        return None

    own = _match_def(marker_line)
    if own is not None:
        return own[1]

    for next_index in range(line, len(lines)):
        nxt = lines[next_index]
        stripped = nxt.strip()
        if (
            not stripped
            or stripped.startswith(("#", "//", "/*", "*", "@"))
            or _ATTR_LINE_RE.match(stripped)
        ):
            continue
        m = _match_def(nxt)
        if m is not None and m[0] <= indent:
            return m[1]
        break

    for prev in range(line - 2, -1, -1):
        m = _match_def(lines[prev])
        if m is not None and m[0] < indent:
            return m[1]
    return None
