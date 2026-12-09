"""Deterministic sweep of an element's description text against the
working tree — read-only, no LLM, no shell command.

An element's ``modules``/``implementation`` text (COM-441) names concrete
code locations: file paths and the function/method/class inside them. This
module extracts every such reference from a piece of text and checks it
still exists in the repository, so a stale reference (the code was renamed
or removed after the description was written) is caught as a defect of
the DESCRIPTION rather than silently passed as if the code still matched
it. It never edits anything — a defect is only reported, and text
scanning the file's own source is used to confirm the named symbol is
still present, never a code path's execution.

For an element flagged "no code change required" (COM-035's
``code_change_required: false``), the sweep is skipped entirely: there is
no code the description could describe.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from src.agents.evidence.ignored_paths import SOURCE_SUFFIXES, is_ignored

#: A path-shaped token: at least one "/" and a file extension, e.g.
#: ``src/foo/bar.py`` or ``packages/frontend/src/x.tsx``. Backticked or
#: bare, quoted or not — descriptions write these both ways.
_PATH_RE = re.compile(r"[`\"']?((?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]{1,5})[`\"']?")

#: The extensions a path-shaped token must end in to be read as a file. A
#: slash-and-dot token with any other tail is a field path, not a file:
#: ``task/failed.error`` (COM-213, COM-233) names the ``error`` field of a
#: failed task's record, and reporting it as a missing file failed verify of
#: MOD-022's components (COM-234, REQ-044) on a correct description.
_FILE_EXTENSIONS = frozenset(
    {
        "py", "pyi", "ts", "tsx", "js", "jsx", "mjs", "cjs", "rs", "kt", "kts",
        "go", "java", "rb", "sh", "sql", "css", "scss", "html", "svg", "png",
        "json", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "lock", "md",
        "txt", "log", "csv", "gradle",
    }
)

#: A named function/method/class right after the file path it lives in,
#: e.g. "src/foo.py:bar_baz", "src/foo.py's `Client.request`", or the
#: Russian "функция bar_baz" ("function") / "класс Client" ("class") /
#: "метод request" ("method") anywhere
#: in the text. Symbols are matched independently of paths -- a
#: description may name a symbol without repeating the file each time.
_SYMBOL_RE = re.compile(
    r"(function|method|class|функци[ияю]|класс|метод)\s+"
    r"`?([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)`?",
    re.IGNORECASE,
)


class DescriptionDefect(BaseModel):
    """One reference in an element's description that no longer matches
    the working tree."""

    kind: str  # "missing_path" | "missing_symbol"
    reference: str
    detail: str


#: Config directories of external agent clients. A path inside one
#: (``.cursor/mcp.json``, ``.codex/config.toml``) names a file the client
#: reads in the user's project or home, written by ``mcp install``, not code
#: in this working tree (COM-1322, COM-1325).
_CLIENT_CONFIG_DIRS = frozenset(
    {".cursor", ".vscode", ".codeium", ".windsurf", ".zed", ".idea", ".codex", ".gemini"}
)


def _extract_paths(text: str) -> list[str]:
    """@implements COM-1325 -- a client config file (``.cursor/mcp.json``,
    ``~/.codeium/windsurf/mcp_config.json``) is not a working-tree path."""
    seen: list[str] = []
    for match in _PATH_RE.finditer(text):
        path = match.group(1)
        # ``~/.codex/config.toml`` is a file in the user's home directory,
        # not in the working tree (COM-1322).
        if text.startswith("~/", match.start(1) - 2):
            continue
        if path.split("/", 1)[0] in _CLIENT_CONFIG_DIRS:
            continue
        if path.rsplit(".", 1)[-1].lower() not in _FILE_EXTENSIONS:
            continue
        if path not in seen:
            seen.append(path)
    return seen


#: A sentence that states a file is removed (Russian "файлы X и Y удаляются",
#: i.e. "files X and Y are deleted";
#: "X is deleted") or no longer present (Russian "в ядре не остаётся ни X, ни Y",
#: i.e. "neither X nor Y remains in the core";
#: "X no longer exists") or never written ("never creates or rewrites X";
#: Russian "никогда не создаёт X") or a made-up example ("a made-up file
#: (for example X) is rejected"): the file's absence is what the
#: description claims.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_REMOVAL_RE = re.compile(
    r"удал[яеёи]|\b(?:remov|delet)"
    r"|не\s+оста(?:[её]тся|ются|нется|нутся)|\bno\s+longer\s+(?:exist|remain)"
    r"|\bnever\s+(?:creat|writ|rewrit)|никогда\s+не\s+(?:созда|пиш|перезаписыва)"
    r"|\bmade[- ]up\b|\binvented\b|\bnon-?existent\b|выдуманн|несуществующ",
    re.IGNORECASE,
)


def _removed_paths(text: str) -> set[str]:
    """Paths named in a sentence that says they are removed.

    @implements COM-360 -- a removal requirement names the files it deletes;
    their absence from the working tree matches the description.

    @implements COM-470 -- "neither
    ``src/delivery/manager.py``, ни ``src/delivery/__init__.py``" claims
    those files are gone, so their absence is not a stale reference.

    @implements COM-1000 -- "never creates or rewrites ``.vscode/mcp.json``"
    names a workspace file the code must not write, not the code that
    defines the named function (``_ensureMcpJson``).

    @implements COM-247 -- "a made-up file (for example src/nowhere/x.py)
    is still rejected" names an example that must not exist, not code.
    """
    removed: set[str] = set()
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        if _REMOVAL_RE.search(sentence):
            removed.update(_extract_paths(sentence))
    return removed


#: Plain English words that follow "function"/"method"/"class" in a sentence
#: ABOUT the symbol rather than naming it: "the function exists in code",
#: "the method is called from the manager". A backticked word is always a name.
#: "Neither function calls an MCP tool" (COM-1100) uses ``calls`` as the verb.
_PROSE_WORDS = frozenset(
    {
        "exists", "exist", "is", "are", "was", "were", "has", "have", "does",
        "do", "that", "which", "of", "in", "for", "and", "or", "to", "with",
        "from", "it", "the", "a", "an",
        "calls", "call", "returns", "return", "uses", "use", "reads", "read",
        "writes", "write",
    }
)


def _extract_symbols(text: str) -> list[str]:
    """@implements COM-1137 -- "The function exists in code (…)" states that
    the already-named ``report_refused_status_write`` exists; ``exists`` is
    the sentence's verb, not a symbol the referenced file must contain.

    @implements COM-1298 -- "a UML class box", "the class type": a class
    name is CapWords, so a bare lowercase word after "class" is the noun the
    word qualifies, not a class the referenced file must define.
    """
    seen: list[str] = []
    for match in _SYMBOL_RE.finditer(text):
        keyword, symbol = match.group(1).lower(), match.group(2)
        if "`" not in match.group(0) and symbol.lower() in _PROSE_WORDS:
            continue
        if "`" not in match.group(0) and keyword in ("class", "класс") and symbol[0].islower():
            continue
        if symbol not in seen:
            seen.append(symbol)
    return seen


def _symbol_name(symbol: str) -> str:
    """The bare identifier a symbol reference resolves to -- for a
    dotted ``Class.method`` reference, the method name, which is what
    actually appears at a definition site."""
    return symbol.rsplit(".", 1)[-1]


def check_description_against_code(
    text: str,
    project_path: str | Path,
    *,
    code_change_required: bool | None = None,
) -> list[DescriptionDefect]:
    """Every stale file/symbol reference in ``text`` — empty when the
    description matches the working tree, or when
    ``code_change_required`` is explicitly ``False`` (COM-035: an element
    with no code change has nothing here to check against).
    """
    if code_change_required is False:
        return []

    root = Path(project_path)
    defects: list[DescriptionDefect] = []

    removed = _removed_paths(text)
    # A path inside a runtime/output directory on the shared ignore list
    # (``runtime/engine_cursor.json``, SRC-084) names state the running
    # system writes, not code in the working tree (COM-267, COM-643).
    existing_paths = [
        p for p in _extract_paths(text) if p not in removed and not is_ignored(p)
    ]
    present_sources = ""
    root_prefix = str(root.resolve()).lstrip("/") + "/"
    for path in existing_paths:
        # An absolute path into this repository ("/Users/.../spec-editor2/src/x.py")
        # is extracted without its leading "/"; it names a repository file, so
        # read it relative to the root (operator 2026-10-01, Q-1268).
        if path.startswith(root_prefix):
            path = path[len(root_prefix):]
        full = root / path
        if not full.is_file():
            # A description often names a file by its path inside the
            # package ("sidebar/Sidebar.tsx", "shell/selection.ts") rather
            # than from the repository root; that is a reference to an
            # existing file, not a stale one (WID-014 failed verify on it,
            # operator 2026-10-01).
            resolved = _resolve_partial_path(root, path)
            if resolved is not None:
                full = root / resolved
        if not full.is_file():
            defects.append(
                DescriptionDefect(
                    kind="missing_path",
                    reference=path,
                    detail=f"description names {path!r}, which does not exist in the working tree",
                )
            )
            continue
        try:
            present_sources += full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

    for symbol in _extract_symbols(text):
        name = _symbol_name(symbol)
        if not _symbol_referenced(name, existing_paths, root, present_sources):
            defects.append(
                DescriptionDefect(
                    kind="missing_symbol",
                    reference=symbol,
                    detail=f"description names {symbol!r}, which is not found in the referenced code",
                )
            )

    return defects


def _symbol_referenced(
    name: str, paths: list[str], root: Path, present_sources: str
) -> bool:
    """Whether ``name`` (a bare identifier) is defined/referenced
    somewhere the description already pointed at, or — when it named no
    path at all — anywhere in the repository."""
    pattern = re.compile(r"\b" + re.escape(name) + r"\b")
    if paths:
        return bool(pattern.search(present_sources))
    return any(pattern.search(_safe_read(root / p)) for p in _repo_source_files(root))


#: root -> (monotonic time, every non-ignored file path) for
#: :func:`_resolve_partial_path`; refreshed after a minute.
_FILE_LIST_CACHE: dict[str, tuple[float, list[str]]] = {}


def _resolve_partial_path(root: Path, path: str) -> str | None:
    """The repository-relative path of a file whose path ends with
    ``path`` (a path written relative to its package), or ``None``."""
    import time

    key = str(root.resolve())
    cached = _FILE_LIST_CACHE.get(key)
    if cached is None or time.monotonic() - cached[0] > 60:
        import os

        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            base = Path(dirpath).relative_to(root)
            # prune ignored directories (node_modules, .git, …) before descending
            dirnames[:] = [d for d in dirnames if not is_ignored(base / d)]
            for name in filenames:
                relative = base / name
                if not is_ignored(relative):
                    files.append(relative.as_posix())
        cached = (time.monotonic(), files)
        _FILE_LIST_CACHE[key] = cached
    # Strip a leading "./", not every leading dot: ".github/workflows/x.yml"
    # keeps its dot directory (REQ-243).
    suffix = "/" + path.removeprefix("./").lstrip("/")
    for relative in cached[1]:
        if relative.endswith(suffix):
            return relative
    return None


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


_SOURCE_SUFFIXES = SOURCE_SUFFIXES


def _repo_source_files(root: Path) -> list[Path]:
    """@implements COM-267 -- filtered by the one shared ignore list."""
    files: list[Path] = []
    for path in root.rglob("*"):
        if path.suffix not in _SOURCE_SUFFIXES:
            continue
        relative = path.relative_to(root)
        if is_ignored(relative):
            continue
        files.append(relative)
    return files


def format_defects(defects: list[DescriptionDefect]) -> str:
    """Every defect in one block, in discovery order."""
    return "; ".join(f"{d.kind}: {d.detail}" for d in defects)
