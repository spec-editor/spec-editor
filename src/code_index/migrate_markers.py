"""Explicit source-marker migration (COM-2554); never run during startup."""

from __future__ import annotations

import ast
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import cast

import frontmatter

from src.storage.atomic_write import atomic_write_text
from src.tracing import emit_op_event, implements

# The explicit migration also accepts compact source ids such as F65.
_ID = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+(?:\.[A-Za-z_]\w*)?"
_MARKER = re.compile(
    rf"@implements\s+({_ID}(?:[ \t]*,[ \t]*{_ID})*)(?![\w-]|\.\w)"
    r"((?:(?!@implements\s+|\"\"\"|''')[^\r\n])*)"
)
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
_Owner = ast.Module | _Definition
_REMOVED = "\x00"  # stands in for a removed marker until its line is cleaned up
_LITERAL = re.compile(r"([A-Za-z]*)(\"\"\"|'''|\"|')(.*)\2", re.DOTALL)


@implements("COM-2567", "COM-2567.remove_marker_line", silent=True)
def _drop_marker_lines(text: str) -> str:
    """Delete each line the removed markers left empty, indentation included."""
    kept = []
    for line in text.splitlines(keepends=True):
        cleaned = line.replace(_REMOVED, "")
        if _REMOVED in line and not cleaned.strip():
            continue
        kept.append(cleaned)
    return "".join(kept)


@implements("COM-2554")
def rewrite_markers(
    source: str, path: str, resolve: Callable[[str], list[str]] | None = None
) -> str:
    """Convert actual docstrings/comments, preserving ordinary string literals.

    `resolve` maps a marker id to the ids that may become decorator arguments:
    the elements derived from a source, the id itself when it is in the model,
    and nothing for an id absent from the model (it stays in the note). None
    keeps every id as written.
    """
    tree = ast.parse(source, filename=path)
    tracing_module = Path(path).as_posix() == "src/tracing.py"
    marker_primitives = {"implements", "implements_module", "verifies"}
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def position(row: int, column: int) -> int:
        return offsets[row - 1] + column

    def ast_position(row: int, column: int) -> int:
        # AST columns are UTF-8 byte offsets, tokenize columns are characters.
        return position(
            row, len(lines[row - 1].encode("utf-8")[:column].decode("utf-8"))
        )

    definitions: list[_Definition] = [
        node for node in ast.walk(tree) if isinstance(node, _DEFINITIONS)
    ]
    marks: dict[_Owner, list[tuple[str, str]]] = defaultdict(list)
    edits: list[tuple[int, int, str]] = []

    def strip_markers(text: str, owner: _Owner) -> str:
        def replace(match: re.Match) -> str:
            note = match[2].strip().lstrip(":—–- ").strip()
            absent = []
            found = re.findall(_ID, match[1])
            for element_id in found:
                resolved = [element_id] if resolve is None else resolve(element_id)
                if not resolved:
                    absent.append(element_id)
                for resolved_id in resolved:
                    marks[owner].append((resolved_id, note))
            if not absent:
                return _REMOVED
            # Never a decorator argument; the id survives as plain prose.
            text = f"not in model: {', '.join(absent)}"
            if len(absent) == len(found):
                return f"{text}{' -- ' + note if note else ''}"
            last_id, last_note = marks[owner][-1]
            marks[owner][-1] = (last_id, "; ".join(filter(None, [last_note, text])))
            return _REMOVED

        return _MARKER.sub(replace, text)

    for owner in [tree, *definitions]:
        if not ast.get_docstring(owner, clean=False):
            continue
        doc = owner.body[0]
        start = ast_position(doc.lineno, doc.col_offset)
        end = ast_position(cast(int, doc.end_lineno), cast(int, doc.end_col_offset))
        literal = source[start:end]
        # Match only within this real docstring, never an example assigned to a variable.
        rewritten = _drop_marker_lines(strip_markers(literal, owner))
        quoted = _LITERAL.fullmatch(rewritten)
        if quoted and rewritten != literal and not quoted[3].strip():
            # No text is left: the docstring loses its empty lines too.
            rewritten = quoted[1] + quoted[2] * 2
        if rewritten != literal:
            edits.append((start, end, rewritten))

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT or not _MARKER.search(token.string):
            continue
        row, col = token.start
        owner = tree
        # A standalone marker immediately above a definition belongs to it.
        if not lines[row - 1][:col].strip():
            following = [
                node
                for node in definitions
                if node.lineno > row
                and node.col_offset == col
                and all(
                    not line.strip() or line.lstrip().startswith(("#", "@"))
                    for line in lines[row : node.lineno - 1]
                )
            ]
            if following:
                owner = min(following, key=lambda node: node.lineno)
        if owner is tree:
            enclosing = [
                node
                for node in definitions
                if node.lineno <= row <= cast(int, node.end_lineno)
            ]
            if enclosing:
                owner = max(enclosing, key=lambda node: (node.col_offset, node.lineno))
        stripped = strip_markers(token.string, owner).replace(_REMOVED, "")
        start, end = position(*token.start), position(*token.end)
        # Keep other comment text; an empty comment has no remaining purpose.
        if stripped.strip() == "#":
            stripped = ""
            if not lines[row - 1][:col].strip():
                # A standalone comment goes with its whole line, newline included.
                start, end = offsets[row - 1], offsets[row]
        edits.append((start, end, stripped))

    if not edits:
        return source
    # The marker primitives declare themselves at module level: a decorator
    # cannot call itself before its own definition has executed.
    if tracing_module:
        bootstrap_end = max(
            cast(int, node.end_lineno)
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in marker_primitives
        )
        for owner in list(marks):
            if not isinstance(owner, ast.Module) and owner.lineno <= bootstrap_end:
                marks[tree].extend(marks.pop(owner))
    imports: set[str] = set()
    for owner, declarations in marks.items():
        ids = list(dict.fromkeys(element_id for element_id, _ in declarations))
        notes = list(dict.fromkeys(note for _, note in declarations if note))
        is_test = "tests" in Path(path).parts or Path(path).name.startswith("test_")
        name = (
            "implements_module"
            if owner is tree
            else "verifies"
            if is_test
            else "implements"
        )
        imports.add(name)
        args = ", ".join(repr(element_id) for element_id in ids)
        if notes:
            args += f", note={'; '.join(notes)!r}"
        # The tracing infrastructure emits events itself. Wrapping its writer
        # or span factory would recurse through that same infrastructure.
        if tracing_module and owner is not tree:
            args += ", silent=True"
        call = f"{name}({args})"
        if isinstance(owner, ast.Module):
            continue  # module statement goes after imports, including __future__ imports
        existing = next(
            (
                decorator
                for decorator in owner.decorator_list
                if isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Name)
                and decorator.func.id in {"implements", "verifies"}
            ),
            None,
        )
        if existing is not None:
            existing_ids = [
                arg.value
                for arg in existing.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            ]
            ids = list(dict.fromkeys([*existing_ids, *ids]))
            keywords = []
            for keyword in existing.keywords:
                if keyword.arg == "note":
                    if not isinstance(keyword.value, ast.Constant):
                        raise ValueError(f"{path}: cannot merge a computed marker note")
                    if keyword.value.value:
                        notes.insert(0, cast(str, keyword.value.value))
                else:
                    keywords.append(cast(str, ast.get_source_segment(source, keyword)))
            parts = [repr(eid) for eid in ids]
            if notes:
                parts.append(f"note={'; '.join(dict.fromkeys(notes))!r}")
            call = f"{name}({', '.join([*parts, *keywords])})"
            edits.append(
                (
                    ast_position(existing.lineno, existing.col_offset),
                    ast_position(
                        cast(int, existing.end_lineno),
                        cast(int, existing.end_col_offset),
                    ),
                    call,
                )
            )
            continue
        indent = " " * owner.col_offset
        # Innermost decorator: property/classmethod/fixture retain their semantics.
        at = position(owner.lineno, 0)
        edits.append((at, at, f"{indent}@{call}\n"))

    imported = {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "src.tracing"
        for alias in node.names
    }
    missing = imports - imported
    if tracing_module:
        missing -= marker_primitives
    header = ""
    if missing:
        header += f"from src.tracing import {', '.join(sorted(missing))}\n"
    if tree in marks:
        ids = list(dict.fromkeys(eid for eid, _ in marks[tree]))
        notes = list(dict.fromkeys(note for _, note in marks[tree] if note))
        existing = next(
            (
                node.value
                for node in tree.body
                if isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "implements_module"
            ),
            None,
        )
        if existing is not None:
            if any(
                not isinstance(arg, ast.Constant) or not isinstance(arg.value, str)
                for arg in existing.args
            ):
                raise ValueError(f"{path}: cannot merge computed module marker ids")
            declared = [cast(ast.Constant, arg).value for arg in existing.args]
            ids = list(dict.fromkeys([*cast("list[str]", declared), *ids]))
            for keyword in existing.keywords:
                if keyword.arg == "note":
                    if not isinstance(keyword.value, ast.Constant):
                        raise ValueError(f"{path}: cannot merge a computed marker note")
                    if keyword.value.value:
                        notes.insert(0, cast(str, keyword.value.value))
        args = ", ".join(repr(eid) for eid in ids)
        if notes:
            args += f", note={'; '.join(dict.fromkeys(notes))!r}"
        call = f"implements_module({args})"
        if existing is not None:
            edits.append(
                (
                    ast_position(existing.lineno, existing.col_offset),
                    ast_position(
                        cast(int, existing.end_lineno),
                        cast(int, existing.end_col_offset),
                    ),
                    call,
                )
            )
        else:
            header += call + "\n"
    anchor = 0
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)) or (
            node is tree.body[0]
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            anchor = cast(int, node.end_lineno)
        else:
            break
    if tracing_module:
        anchor = max(
            cast(int, node.end_lineno)
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in marker_primitives
        )
    if header:
        at = offsets[anchor]
        prefix = "\n" if at and not source[:at].endswith("\n") else ""
        edits.append((at, at, prefix + header + "\n"))
    for start, end, replacement in sorted(
        edits, key=lambda edit: edit[:2], reverse=True
    ):
        source = source[:start] + replacement + source[end:]
    ast.parse(
        source, filename=path
    )  # refuse an invalid rewrite before any file is written
    return source


def _model_resolver(root: Path) -> Callable[[str], list[str]] | None:
    """Read the model without initializing storage or writing journal events."""
    if not (root / "aspects").is_dir():
        return None
    known = set()
    derived: dict[str, list[str]] = defaultdict(list)
    for path in sorted((root / "aspects").rglob("*.md")):
        metadata = frontmatter.load(path)
        element_id = cast(str, metadata.get("id", path.stem))
        known.add(element_id)
        if element_id.startswith("SRC-"):
            continue  # a source's own links never name a marker replacement
        for source_id in cast("list[str]", metadata.get("derived_from") or []):
            derived[source_id].append(element_id)

    def resolve(element_id: str) -> list[str]:
        base = element_id.split(".", 1)[0]
        if base.startswith("SRC-"):
            return sorted(derived.get(base, []))
        return [element_id] if base in known else []

    return resolve


def _package(rel: str) -> str:
    """The package a file lands with: its first directory below a source root."""
    parts = rel.split("/")
    base = 3 if parts[0] == "plugins" else 1
    return (
        "/".join(parts[: base + 1]) if len(parts) > base + 1 else "/".join(parts[:base])
    )


@implements("COM-609", "COM-2554", "COM-2569", silent=True)
def _working_copy(root: Path, copy: Path) -> None:
    """Copy the tree without build output and the project's live state.

    The root ``runtime`` directory holds the event stores, whose writer creates
    and deletes SQLite side files while the tree is being copied.
    """
    build_output = shutil.ignore_patterns(
        ".git", "node_modules", ".venv", "__pycache__", "target", "dist", ".next"
    )

    def ignore(folder: str, names: list[str]) -> set[str]:
        skipped = set(build_output(folder, names))
        if Path(folder) == root:
            skipped.update(("runtime", ".spec-editor"))
        return skipped

    shutil.copytree(root, copy, symlinks=True, ignore=ignore)


@implements("COM-2554", "COM-2569")
def _strict_import_and_collect(copy: Path) -> None:
    """Strict import of the server and execution loop, then the whole collection."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "SPEC_EDITOR_PLUGINS_PATH"
    }
    env.update(CI="1", SPEC_EDITOR_IMPLEMENTS_MODE="strict", PYTHONPATH=str(copy))
    for command in (
        [sys.executable, "-c", "import src.mcp.server, src.dispatcher"],
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
    ):
        result = subprocess.run(
            command, cwd=copy, env=env, capture_output=True, text=True, check=False
        )
        if result.returncode:
            raise ValueError((result.stdout + result.stderr)[-2000:])


_CI_LINT_PATHS = ("src", "tests", "plugins/atlas")


def _ci_lint_and_import(copy: Path) -> None:
    """The CI lint job over the CI paths, then strict import and collection."""
    paths = [path for path in _CI_LINT_PATHS if (copy / path).exists()]
    for command in (
        [sys.executable, "-m", "ruff", "check", *paths],
        [sys.executable, "-m", "ruff", "format", "--check", *paths],
    ):
        result = subprocess.run(
            command, cwd=copy, capture_output=True, text=True, check=False
        )
        if result.returncode:
            raise ValueError((result.stdout + result.stderr)[-2000:])
    _strict_import_and_collect(copy)


@implements("COM-2569.clean_whitespace_lines", "COM-2569")
def clean_whitespace_lines(
    project_path: str | Path,
    *,
    verify: Callable[[Path], None] = _ci_lint_and_import,
) -> list[str]:
    """One pass removing lines of only spaces in the CI lint paths.

    The pass runs in a separate copy of the tree; its changed files reach the
    real tree only when `verify` (default: ruff check and ruff format --check
    over the CI paths, strict import, test collection) passes on that copy.
    Return the relative paths changed, sorted.
    """
    root = Path(project_path).resolve()
    paths = [path for path in _CI_LINT_PATHS if (root / path).exists()]
    if not paths:
        return []
    with tempfile.TemporaryDirectory(prefix="clean-whitespace-") as scratch:
        copy = Path(scratch) / "tree"
        _working_copy(root, copy)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "--select",
                "W291,W293",
                "--fix",
                "--unsafe-fixes",
                "--isolated",
                "--no-cache",
                *paths,
            ],
            cwd=copy,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode not in (0, 1):
            raise ValueError((result.stdout + result.stderr)[-2000:])
        changed = []
        for path in paths:
            for cleaned in sorted((copy / path).rglob("*.py")):
                original = root / cleaned.relative_to(copy)
                if original.is_symlink() or not original.is_file():
                    continue
                if cleaned.read_bytes() != original.read_bytes():
                    changed.append((original, cleaned))
        if not changed:
            return []
        try:
            verify(copy)
        except ValueError as exc:
            raise ValueError(f"whitespace cleanup not landed: {exc}") from exc
        for original, cleaned in changed:
            original.write_bytes(cleaned.read_bytes())
    return sorted(original.relative_to(root).as_posix() for original, _ in changed)


_SKIPPED_DIRS = frozenset(
    {"node_modules", "build", "dist", "venv", "__pycache__", "site-packages"}
)


def _python_files(roots: list[Path]) -> list[Path]:
    """The ``*.py`` files under ``roots`` that the ignore files do not exclude.

    ripgrep lists them when it is installed; otherwise git lists the tracked
    and untracked-but-not-ignored files; outside a git work tree a walk skips
    hidden folders, virtual environments and build output. ripgrep is not a
    dependency of the package, so an install from PyPI works without it.
    """
    if shutil.which("rg"):
        result = subprocess.run(
            ["rg", "--files", "--null", "-g", "*.py", *(str(scope) for scope in roots)],
            capture_output=True,
            check=False,
        )
        if result.returncode not in (0, 1):
            raise ValueError(result.stderr.decode("utf-8", errors="replace"))
        return [
            Path(raw.decode("utf-8"))
            for raw in filter(None, result.stdout.split(b"\0"))
        ]
    found: list[Path] = []
    for scope in roots:
        listed = (
            subprocess.run(
                ["git", "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", "."],
                cwd=scope,
                capture_output=True,
                check=False,
            )
            if shutil.which("git")
            else None
        )
        if listed is not None and listed.returncode == 0:
            found.extend(
                scope / raw.decode("utf-8")
                for raw in filter(None, listed.stdout.split(b"\0"))
                if raw.endswith(b".py") and (scope / raw.decode("utf-8")).is_file()
            )
            continue
        for folder, dirs, files in os.walk(scope):
            dirs[:] = [
                d for d in dirs if not d.startswith(".") and d not in _SKIPPED_DIRS
            ]
            found.extend(Path(folder, name) for name in files if name.endswith(".py"))
    return found


_Change = tuple[Path, str, str, str, bytes]


def _read_change(
    path: Path, root: Path, resolve: Callable[[str], list[str]] | None
) -> _Change | None:
    """``(path, rel, rewritten, encoding, original)`` of a file to rewrite, else ``None``."""
    if path.is_symlink() or not path.is_file():
        return None
    original = path.read_bytes()
    encoding, _ = tokenize.detect_encoding(io.BytesIO(original).readline)
    source = original.decode(encoding)
    if not _MARKER.search(source):
        return None
    rel = path.relative_to(root).as_posix()
    rewritten = rewrite_markers(source, rel, resolve)
    return (path, rel, rewritten, encoding, original) if rewritten != source else None


@implements(
    "COM-2554", note="the files coder runs in flight hold; none without a plugin."
)
def _held_run_files(root: Path) -> dict[str, list[str]]:
    from src.extensions.registry import get_extension

    return get_extension("delivery").held_run_files(root) or {}


def _land(
    root: Path, changes: list[_Change], check: Callable[[Path], None] | None
) -> list[str]:
    """Land ``changes`` package by package; return the relative paths written."""
    packages: dict[str, list[_Change]] = defaultdict(list)
    for change in changes:
        packages[_package(change[1])].append(change)
    landed = []
    for package, members in sorted(packages.items()):
        if check is not None:
            with tempfile.TemporaryDirectory(prefix="migrate-markers-") as scratch:
                copy = Path(scratch) / "tree"
                _working_copy(root, copy)
                for _, rel, rewritten, encoding, _ in members:
                    atomic_write_text(copy / rel, rewritten, encoding=encoding)
                try:
                    check(copy)
                except ValueError as exc:
                    raise ValueError(f"package {package} not landed: {exc}") from exc
        for path, rel, _, _, original in members:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != original:
                raise ValueError(
                    f"package {package} not landed: {rel} changed during migration"
                )
        for path, rel, rewritten, encoding, _ in members:
            atomic_write_text(path, rewritten, encoding=encoding)
            landed.append(rel)
    if landed:
        emit_op_event(
            "code/markers-migrated",
            "info",
            "Source markers migrated",
            {"files": landed},
            element_id="COM-2554",
            operation="migrate_markers",
            delivery=True,
            project_path=root,
            outcome="ok",
            duration_ms=0.0,
        )
    return landed


@implements("COM-2554.migrate_markers", silent=True)
def migrate_markers(
    project_path: str | Path,
    *,
    dry_run: bool = False,
    emit=print,
    verify: Callable[[Path], None] | None = None,
    held: Callable[[Path], dict[str, list[str]]] | None = None,
    poll: float = 5.0,
) -> list[str]:
    """Preview or apply all Python marker rewrites in the three product roots.

    Only an applied migration emits an event; a preview writes no journal.
    Parse the entire selection first, so a syntax error cannot leave a partly
    migrated tree. Return relative paths in deterministic order in either mode.
    Packages land one at a time: each is written into a fresh copy of the tree
    and reaches the real files only when `verify` (default: strict import of
    the server and execution loop, then the whole test collection) passes on
    that copy. A tree without the product server has nothing to import and
    lands directly unless `verify` is given.
    Refuse a package if a source changed during verification, preserving the
    newer edits for a subsequent run.
    A file that a coder run in flight holds (`held`, default: the delivery
    plugin's report) is not rewritten under that run: the other files land
    first, then the command checks again every `poll` seconds and rewrites the
    file from its content once the run has ended, so the run keeps its edit.
    """
    root = Path(project_path).resolve()
    # Every installed plugin's sources, found by layout: the public tree names no plugin.
    candidates = [
        root / "src",
        *sorted((root / "plugins").glob("*/src")),
        root / "tests",
    ]
    roots = [scope for scope in candidates if scope.is_dir()]
    if not roots:
        return []
    # The listing honours ignore files and excludes virtual environments/build output.
    resolve = _model_resolver(root)
    changes = [
        change
        for path in sorted(_python_files(roots))
        if (change := _read_change(path, root, resolve)) is not None
    ]
    order = {change[1]: n for n, change in enumerate(changes)}
    if dry_run:
        for _, rel, _, _, _ in changes:
            emit(f"WOULD {rel}")
        return list(order)
    check = verify or (
        _strict_import_and_collect if (root / "src/mcp/server.py").is_file() else None
    )
    holders = held or _held_run_files
    landed: list[str] = []
    waited: set[str] = set()
    pending = changes
    while pending:
        runs = holders(root)
        ready = []
        for change in pending:
            if change[1] in runs:
                continue
            if change[1] in waited:  # rewrite what the ended run left in the file
                change = _read_change(change[0], root, resolve)
            if change is not None:
                ready.append(change)
        pending = [change for change in pending if change[1] in runs]
        for _, rel, _, _, _ in ready:
            emit(f"OK {rel}")
        for _, rel, _, _, _ in pending:
            if rel not in waited:
                waited.add(rel)
                emit(f"HELD {rel}: rewritten when run {', '.join(runs[rel])} ends")
        landed += _land(root, ready, check)
        if pending:
            time.sleep(poll)
    return sorted(landed, key=order.__getitem__)
