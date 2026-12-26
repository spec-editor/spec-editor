"""Deterministic evaluation of generated documentation against repository source code."""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("REQ-520")

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".bzr",
        ".venv",
        "venv",
        ".env",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".cache",
        ".next",
        ".nuxt",
        ".spec-editor",
        "dist",
        "build",
        "target",
        "coverage",
        "htmlcov",
        "site-packages",
        ".eggs",
    }
)

SOURCE_SUFFIXES: frozenset[str] = frozenset(
    {
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".cs",
        ".rb",
        ".php",
    }
)

_SKIP_HTML_TAGS: frozenset[str] = frozenset({"script", "style", "noscript", "head"})
_BLOCK_HTML_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "br",
        "hr",
        "tr",
        "td",
        "th",
        "pre",
        "blockquote",
        "section",
        "article",
        "header",
        "footer",
        "nav",
        "main",
    }
)

_BUILTIN_NAMES: frozenset[str] = frozenset(
    {
        "abs",
        "all",
        "any",
        "bool",
        "bytes",
        "callable",
        "chr",
        "classmethod",
        "dict",
        "dir",
        "enumerate",
        "eval",
        "exec",
        "filter",
        "float",
        "format",
        "frozenset",
        "getattr",
        "hasattr",
        "hash",
        "id",
        "input",
        "int",
        "isinstance",
        "issubclass",
        "iter",
        "len",
        "list",
        "map",
        "max",
        "min",
        "next",
        "object",
        "open",
        "ord",
        "pow",
        "print",
        "property",
        "range",
        "repr",
        "reversed",
        "round",
        "set",
        "setattr",
        "slice",
        "sorted",
        "staticmethod",
        "str",
        "sum",
        "super",
        "tuple",
        "type",
        "vars",
        "zip",
        "None",
        "True",
        "False",
        "Any",
        "Optional",
        "Union",
        "Callable",
        "Path",
        "Exception",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "AssertionError",
        "FileNotFoundError",
        "OSError",
        "console",
        "window",
        "document",
        "fetch",
        "JSON",
        "Math",
        "Object",
        "Array",
        "Promise",
        "String",
        "Number",
        "Boolean",
        "Error",
        "Map",
        "Set",
    }
)

_SPEC_ID_RE = re.compile(r"^[A-Z]{2,6}-\d+(?:\.\w+)?$")
_HTML_DETECT_RE = re.compile(
    r"<!doctype\s+html|<html\b|<body\b|<head\b|<div\b|<p\b|<h[1-6]\b|<code\b|<pre\b",
    re.IGNORECASE,
)

_EXT_PATTERN = "|".join(re.escape(s.lstrip(".")) for s in sorted(SOURCE_SUFFIXES))
_FILE_REF_RE = re.compile(
    rf"(?<![\w/\\:@])(?:\./)?((?:[A-Za-z0-9_.\-]+[/\\])*[A-Za-z0-9_.\-]+\.(?:{_EXT_PATTERN}))"
    r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?"
    r"(?![\w])"
)
_PAIRED_FILE_SYMBOL_RE = re.compile(
    rf"`?([A-Za-z_][A-Za-z0-9_]*)`?(?:\(\))?\s*\(\s*`?((?:\./)?(?:[A-Za-z0-9_.\-]+[/\\])*[A-Za-z0-9_.\-]+\.(?:{_EXT_PATTERN}))"
    r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?`?\s*\)"
)
_DOUBLE_COLON_REF_RE = re.compile(
    rf"`?((?:\./)?(?:[A-Za-z0-9_.\-]+[/\\])*[A-Za-z0-9_.\-]+\.(?:{_EXT_PATTERN}))::([A-Za-z_][A-Za-z0-9_]*)`?"
)
_FROM_IMPORT_RE = re.compile(
    r"\bfrom\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\s+import\s+([A-Za-z0-9_,\s*]+)"
)
_IMPORT_MOD_RE = re.compile(
    r"\bimport\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)"
)
_DEF_CLASS_RE = re.compile(r"\b(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTTED_MOD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
_CALL_BACKTICK_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(.*\)$")
_WORD_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")

_JS_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var|interface|type|enum)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_JS_DECL_RE = re.compile(
    r"^\s*(?:async\s+)?(?:function\*?|class)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_GO_SYM_RE = re.compile(
    r"^(?:func\s+(?:\([^)]*\)\s*)?|type\s+)([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_RUST_PUB_RE = re.compile(
    r"^\s*pub(?:\([^)]*\))?\s+(?:async\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_RUST_ANY_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_JAVA_PUB_RE = re.compile(
    r"^\s*public\s+(?:static\s+|final\s+|abstract\s+)*(?:class|interface|enum|record|struct)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)

_SNAPSHOT_SECTIONS: tuple[str, ...] = (
    "atlas_diagrams",
    "artifacts",
    "coverage",
    "traces",
)
_SKIP_DICT_KEYS: frozenset[str] = frozenset(
    {"path", "id", "schema_version", "bundle_sha256", "repo_url", "redactions"}
)


class _HTMLTextExtractor(HTMLParser):
    """Extract visible text from HTML, keeping <code> spans in backticks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._pre_depth = 0
        self._code_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_HTML_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t == "pre":
            self._pre_depth += 1
            self._parts.append("\n")
        elif t == "code":
            self._code_depth += 1
            if self._pre_depth == 0:
                self._parts.append("`")
        elif t in _BLOCK_HTML_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_HTML_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t == "pre":
            if self._pre_depth > 0:
                self._pre_depth -= 1
            self._parts.append("\n")
        elif t == "code":
            if self._code_depth > 0:
                self._code_depth -= 1
            if self._pre_depth == 0:
                self._parts.append("`")
        elif t in _BLOCK_HTML_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


@dataclass
class _RepoIndex:
    files: set[str] = field(default_factory=set)
    files_by_basename: dict[str, list[str]] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)
    top_packages: set[str] = field(default_factory=set)
    public_symbols_by_file: dict[str, set[str]] = field(default_factory=dict)
    all_symbols_by_file: dict[str, set[str]] = field(default_factory=dict)
    files_by_symbol: dict[str, set[str]] = field(default_factory=dict)


@dataclass
class _DocRefs:
    files: set[str] = field(default_factory=set)
    modules: set[str] = field(default_factory=set)
    paired_symbols: set[tuple[str, str]] = field(default_factory=set)
    module_symbols: set[tuple[str, str]] = field(default_factory=set)
    symbols: set[str] = field(default_factory=set)
    raw_words: set[str] = field(default_factory=set)


def _is_ignored_dir(name: str) -> bool:
    return name in IGNORED_DIRS or name.endswith(".egg-info")


def _path_has_ignored_dir(rel_posix: str) -> bool:
    parts = rel_posix.split("/")[:-1]
    return any(_is_ignored_dir(part) for part in parts)


def _normalize_ref_path(raw: str) -> str:
    cleaned = raw.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    return cleaned


def _python_module_names(rel_posix: str) -> list[str]:
    if not rel_posix.endswith((".py", ".pyi")):
        return []
    without_ext = rel_posix.rsplit(".", 1)[0]
    parts = [p for p in without_ext.split("/") if p]
    if not parts:
        return []
    names = [".".join(parts)]
    if parts[-1] == "__init__" and len(parts) > 1:
        names.append(".".join(parts[:-1]))
    return names


def _extract_python_symbols(content: str) -> tuple[set[str], set[str]]:
    public: set[str] = set()
    all_syms: set[str] = set()
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return public, all_syms

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            all_syms.add(node.name)
            if not node.name.startswith("_"):
                public.add(node.name)
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        all_syms.add(item.name)
                        all_syms.add(f"{node.name}.{item.name}")
    return public, all_syms


def _extract_source_symbols(suffix: str, content: str) -> tuple[set[str], set[str]]:
    if suffix in (".py", ".pyi"):
        return _extract_python_symbols(content)
    public: set[str] = set()
    all_syms: set[str] = set()
    if suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        for m in _JS_EXPORT_RE.finditer(content):
            name = m.group(1)
            all_syms.add(name)
            if not name.startswith("_"):
                public.add(name)
        for m in _JS_DECL_RE.finditer(content):
            all_syms.add(m.group(1))
    elif suffix == ".go":
        for m in _GO_SYM_RE.finditer(content):
            name = m.group(1)
            all_syms.add(name)
            if name and name[0].isupper():
                public.add(name)
    elif suffix == ".rs":
        for m in _RUST_PUB_RE.finditer(content):
            name = m.group(1)
            all_syms.add(name)
            if not name.startswith("_"):
                public.add(name)
        for m in _RUST_ANY_RE.finditer(content):
            all_syms.add(m.group(1))
    elif suffix in (".java", ".kt", ".cs"):
        for m in _JAVA_PUB_RE.finditer(content):
            name = m.group(1)
            all_syms.add(name)
            if not name.startswith("_"):
                public.add(name)
    return public, all_syms


def _scan_repository(repo_path: Path) -> _RepoIndex:
    index = _RepoIndex()
    for dirpath, dirnames, filenames in os.walk(repo_path):
        dirnames[:] = sorted(d for d in dirnames if not _is_ignored_dir(d))
        for filename in sorted(filenames):
            file_path = Path(dirpath) / filename
            suffix = file_path.suffix.lower()
            if suffix not in SOURCE_SUFFIXES:
                continue
            rel_posix = file_path.relative_to(repo_path).as_posix()
            index.files.add(rel_posix)
            index.files_by_basename.setdefault(filename, []).append(rel_posix)

            for mod_name in _python_module_names(rel_posix):
                index.modules[mod_name] = rel_posix
                index.top_packages.add(mod_name.split(".", 1)[0])

            try:
                content = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                index.public_symbols_by_file[rel_posix] = set()
                index.all_symbols_by_file[rel_posix] = set()
                continue

            public_syms, all_syms = _extract_source_symbols(suffix, content)
            index.public_symbols_by_file[rel_posix] = public_syms
            index.all_symbols_by_file[rel_posix] = all_syms
            for sym in all_syms:
                index.files_by_symbol.setdefault(sym, set()).add(rel_posix)

    for paths in index.files_by_basename.values():
        paths.sort()
    return index


def _extract_text_from_dict(doc: dict[str, Any]) -> str:
    chunks: list[str] = []
    has_snapshot_shape = "requirements_model" in doc or any(
        key in doc for key in _SNAPSHOT_SECTIONS
    )
    if has_snapshot_shape:
        req_model = doc.get("requirements_model")
        if isinstance(req_model, dict):
            elements = req_model.get("elements")
            if isinstance(elements, list):
                for item in elements:
                    if isinstance(item, dict) and isinstance(item.get("content"), str):
                        chunks.append(item["content"])
        for key in _SNAPSHOT_SECTIONS:
            entries = doc.get(key)
            if isinstance(entries, list):
                for item in entries:
                    if isinstance(item, dict) and isinstance(item.get("content"), str):
                        chunks.append(item["content"])
        return "\n\n".join(chunks)

    def _walk(value: Any) -> None:
        if isinstance(value, str):
            chunks.append(value)
        elif isinstance(value, list):
            for item in value:
                _walk(item)
        elif isinstance(value, dict):
            for key in sorted(value.keys(), key=str):
                if key in _SKIP_DICT_KEYS:
                    continue
                _walk(value[key])

    _walk(doc)
    return "\n\n".join(chunks)


def _html_to_text(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.get_text()


def _normalize_doc_input(doc: str | Path | dict[str, Any]) -> str:
    if isinstance(doc, dict):
        text = _extract_text_from_dict(doc)
        return _html_to_text(text) if _HTML_DETECT_RE.search(text) else text

    if isinstance(doc, Path):
        raw = doc.read_text(encoding="utf-8")
        suffix = doc.suffix.lower()
        if suffix == ".json":
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return _normalize_doc_input(parsed)
        if suffix in (".html", ".htm"):
            return _html_to_text(raw)
        return raw

    if isinstance(doc, str):
        stripped = doc.lstrip()
        if (
            "\n" not in doc
            and len(doc) < 1024
            and not stripped.startswith("<")
            and Path(doc).is_file()
        ):
            return _normalize_doc_input(Path(doc))
        if _HTML_DETECT_RE.search(doc):
            return _html_to_text(doc)
        return doc

    raise TypeError(f"Unsupported doc input type: {type(doc).__name__}")


def _is_candidate_symbol(name: str, index: _RepoIndex) -> bool:
    if len(name) < 3 or name in _BUILTIN_NAMES:
        return False
    if _SPEC_ID_RE.match(name):
        return False
    if name in index.files_by_symbol:
        return True
    if name.isupper() and "_" in name:
        return False
    return True


def _is_url_prefix(text: str, start: int) -> bool:
    prefix = text[max(0, start - 16) : start].lower()
    return "://" in prefix or prefix.endswith("mailto:")


def _extract_doc_refs(text: str, index: _RepoIndex) -> _DocRefs:
    refs = _DocRefs()

    for m in _PAIRED_FILE_SYMBOL_RE.finditer(text):
        sym = m.group(1)
        rel = _normalize_ref_path(m.group(2))
        if _path_has_ignored_dir(rel) or _is_url_prefix(text, m.start(2)):
            continue
        refs.files.add(rel)
        if sym not in _BUILTIN_NAMES and not _SPEC_ID_RE.match(sym):
            refs.paired_symbols.add((rel, sym))

    for m in _DOUBLE_COLON_REF_RE.finditer(text):
        rel = _normalize_ref_path(m.group(1))
        sym = m.group(2)
        if _path_has_ignored_dir(rel) or _is_url_prefix(text, m.start(1)):
            continue
        refs.files.add(rel)
        if sym not in _BUILTIN_NAMES and not _SPEC_ID_RE.match(sym):
            refs.paired_symbols.add((rel, sym))

    for m in _FILE_REF_RE.finditer(text):
        if _is_url_prefix(text, m.start(1)):
            continue
        rel = _normalize_ref_path(m.group(1))
        if _path_has_ignored_dir(rel):
            continue
        refs.files.add(rel)

    for m in _FROM_IMPORT_RE.finditer(text):
        mod_name = m.group(1)
        if mod_name in index.modules or mod_name.split(".", 1)[0] in index.top_packages:
            refs.modules.add(mod_name)
        for part in m.group(2).split(","):
            sym = part.strip().split(" as ")[0].strip()
            if _IDENT_RE.match(sym) and _is_candidate_symbol(sym, index):
                refs.module_symbols.add((mod_name, sym))

    for m in _IMPORT_MOD_RE.finditer(text):
        mod_name = m.group(1)
        if mod_name in index.modules or mod_name.split(".", 1)[0] in index.top_packages:
            refs.modules.add(mod_name)

    for m in _DEF_CLASS_RE.finditer(text):
        sym = m.group(1)
        if _is_candidate_symbol(sym, index):
            refs.symbols.add(sym)

    for m in _BACKTICK_RE.finditer(text):
        token = m.group(1).strip()
        if not token or " " in token:
            continue
        if token.startswith("-"):
            continue
        if any(token.lower().endswith(ext) for ext in SOURCE_SUFFIXES):
            continue
        call_match = _CALL_BACKTICK_RE.match(token)
        if call_match:
            sym = call_match.group(1)
            if _is_candidate_symbol(sym, index):
                refs.symbols.add(sym)
            continue
        if _DOTTED_MOD_RE.match(token):
            first = token.split(".", 1)[0]
            if token in index.modules or first in index.top_packages:
                refs.modules.add(token)
            elif token in index.files_by_symbol:
                refs.symbols.add(token)
            continue
        if _IDENT_RE.match(token) and _is_candidate_symbol(token, index):
            if (
                token in index.files_by_symbol
                or "_" in token
                or any(c.isupper() for c in token)
            ):
                refs.symbols.add(token)

    for m in _WORD_RE.finditer(text):
        refs.raw_words.add(m.group(1))

    return refs


def _resolve_file_ref(ref_path: str, index: _RepoIndex) -> list[str]:
    if ref_path in index.files:
        return [ref_path]
    if "/" not in ref_path:
        return list(index.files_by_basename.get(ref_path, []))
    return []


def _sort_key(entry: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry.get("kind") or ""),
        str(entry.get("path") or ""),
        str(entry.get("name") or ""),
    )


@implements("REQ-520")
def evaluate_documentation_against_code(
    doc: str | Path | dict[str, Any], repo_path: Path
) -> dict[str, Any]:
    """Evaluate generated documentation against repository source code.

    Returns a deterministic report with ``right``, ``wrong``, ``missing``,
    and ``counts``.
    """
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise ValueError(f"repo_path does not exist or is not a directory: {root}")

    index = _scan_repository(root)
    text = _normalize_doc_input(doc)
    refs = _extract_doc_refs(text, index)

    right: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    wrong: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    covered_files: set[str] = set()
    covered_symbols: set[tuple[str, str]] = set()

    def _add_right(kind: str, name: str, path: str | None, reason: str) -> None:
        right.setdefault(
            (kind, name, path),
            {"kind": kind, "name": name, "path": path, "reason": reason},
        )

    def _add_wrong(kind: str, name: str, path: str | None, reason: str) -> None:
        wrong.setdefault(
            (kind, name, path),
            {"kind": kind, "name": name, "path": path, "reason": reason},
        )

    for ref_file in sorted(refs.files):
        matched = _resolve_file_ref(ref_file, index)
        if matched:
            for resolved in matched:
                covered_files.add(resolved)
                _add_right(
                    "file", resolved, resolved, "Referenced file exists in repository"
                )
        else:
            _add_wrong(
                "file", ref_file, ref_file, "Referenced file not found in repository"
            )

    for mod_name in sorted(refs.modules):
        mod_file = index.modules.get(mod_name)
        if mod_file is not None:
            covered_files.add(mod_file)
            _add_right(
                "module", mod_name, mod_file, "Referenced module exists in repository"
            )
        else:
            _add_wrong(
                "module", mod_name, None, "Referenced module not found in repository"
            )

    checked_symbols: set[str] = set()

    for ref_file, sym in sorted(refs.paired_symbols):
        checked_symbols.add(sym)
        matched = _resolve_file_ref(ref_file, index)
        if not matched:
            _add_wrong(
                "symbol",
                sym,
                ref_file,
                f"Referenced file '{ref_file}' not found in repository",
            )
            continue
        found_in: list[str] = [
            p for p in matched if sym in index.all_symbols_by_file.get(p, set())
        ]
        if found_in:
            for p in found_in:
                covered_files.add(p)
                covered_symbols.add((p, sym))
                _add_right("symbol", sym, p, f"Referenced symbol verified in '{p}'")
        else:
            _add_wrong(
                "symbol",
                sym,
                matched[0],
                f"Symbol '{sym}' not found in '{matched[0]}'",
            )

    for mod_name, sym in sorted(refs.module_symbols):
        checked_symbols.add(sym)
        mod_file = index.modules.get(mod_name)
        if mod_file is None:
            _add_wrong(
                "symbol",
                sym,
                None,
                f"Referenced module '{mod_name}' not found in repository",
            )
            continue
        if sym in index.all_symbols_by_file.get(mod_file, set()):
            covered_files.add(mod_file)
            covered_symbols.add((mod_file, sym))
            _add_right(
                "symbol",
                sym,
                mod_file,
                f"Referenced symbol verified in '{mod_file}'",
            )
        else:
            _add_wrong(
                "symbol",
                sym,
                mod_file,
                f"Symbol '{sym}' not found in '{mod_file}'",
            )

    for sym in sorted(refs.symbols):
        if sym in checked_symbols:
            continue
        matched_files = sorted(index.files_by_symbol.get(sym, set()))
        if matched_files:
            for p in matched_files:
                covered_symbols.add((p, sym))
                _add_right("symbol", sym, p, f"Referenced symbol verified in '{p}'")
        else:
            _add_wrong("symbol", sym, None, "Referenced symbol not found in repository")

    for word in sorted(refs.raw_words):
        if word in checked_symbols or word in refs.symbols:
            continue
        matched_files = sorted(index.files_by_symbol.get(word, set()))
        if matched_files:
            for p in matched_files:
                if (p, word) not in covered_symbols:
                    covered_symbols.add((p, word))
                    _add_right(
                        "symbol", word, p, f"Documented symbol verified in '{p}'"
                    )

    missing_list: list[dict[str, Any]] = []
    for rel_file in sorted(index.files):
        if rel_file not in covered_files:
            entry: dict[str, Any] = {
                "kind": "file",
                "name": rel_file,
                "path": rel_file,
                "reason": "Repository file is not referenced in documentation",
            }
            mod_names = _python_module_names(rel_file)
            if mod_names:
                entry["module"] = mod_names[-1]
            missing_list.append(entry)
        for sym in sorted(index.public_symbols_by_file.get(rel_file, set())):
            if (rel_file, sym) not in covered_symbols:
                missing_list.append(
                    {
                        "kind": "symbol",
                        "name": sym,
                        "path": rel_file,
                        "reason": f"Public symbol '{sym}' in '{rel_file}' is absent from documentation",
                    }
                )

    right_list = sorted(right.values(), key=_sort_key)
    wrong_list = sorted(wrong.values(), key=_sort_key)
    missing_list.sort(key=_sort_key)

    return {
        "right": right_list,
        "wrong": wrong_list,
        "missing": missing_list,
        "counts": {
            "right": len(right_list),
            "wrong": len(wrong_list),
            "missing": len(missing_list),
        },
    }
