"""SRC-BUG-1792 gate: the model is reached only through the storage layer.

Outside ``src/storage`` no code may build a path into the ``aspects``
directory, call a file-specific storage member, or construct a
``FilesystemStorage``. Existing violations are listed per file in
``storage_boundary_baseline.json``; the list may only shrink.
"""

from __future__ import annotations

import ast
import json
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.tracing import implements, implements_module

implements_module("COM-2674", "COM-2122")

RULE_NAME = "access_layer"
#: The public tree scans its own code; an installed plugin runs the same scanner
#: over its own source from its own tests, with a baseline of its own.
SCANNED = ("src",)
EXCLUDED_PARTS = ("src/storage/", "/tests/", "/build/", "__pycache__")

#: Members of FilesystemStorage that expose the file layout or its freshness check.
FILE_MEMBERS = frozenset(
    {
        "current_revision",
        "refresh_if_changed",
        "get_element_path",
        "get_element_paths",
        "bound_model_fingerprint",
        "apply_with_revision",
        "_index",
        "_aspects_path",
        "_resolve_path",
        "_native_model",
        "_shared_storage_cache",
    }
)


def _is_aspects_literal(node: ast.AST) -> bool:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return False
    value = node.value.strip("/")
    return (
        value == "aspects" or value.startswith("aspects/") or "/aspects/" in node.value
    )


def violation_details(source: str) -> list[tuple[int, str, str]]:
    """Sorted ``(line, kind, detail)`` violations for one module's source."""
    found: list[tuple[int, str, str]] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        lineno = int(getattr(node, "lineno", 1))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_aspects_literal(node.right) or _is_aspects_literal(node.left):
                found.append((lineno, "aspects_path", "/"))
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name == "FilesystemStorage":
                found.append((lineno, "construct", "FilesystemStorage"))
            if name in {"join", "Path", "PurePath", "glob", "rglob", "iglob"} and any(
                _is_aspects_literal(arg) for arg in node.args
            ):
                found.append((lineno, "aspects_path", name))
        if isinstance(node, ast.Attribute) and node.attr in FILE_MEMBERS:
            found.append((lineno, "file_member", node.attr))
    found.sort()
    return found


def violations_in_source(source: str) -> Counter:
    """Counter of (kind, detail) for one module's source."""
    return Counter((kind, detail) for _, kind, detail in violation_details(source))


def scan(root: Path = ROOT, bases: tuple[str, ...] = SCANNED) -> dict[str, int]:
    """``"<path>::<kind>::<detail>" -> count`` over every scanned module."""
    out: dict[str, int] = {}
    for base in bases:
        for path in sorted((root / base).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if any(part in "/" + rel for part in EXCLUDED_PARTS):
                continue
            try:
                counts = violations_in_source(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            for (kind, detail), n in counts.items():
                out[f"{rel}::{kind}::{detail}"] = n
    return out


def _is_excluded(rel_path: str) -> bool:
    return any(part in "/" + rel_path.replace("\\", "/") for part in EXCLUDED_PARTS)


@implements("COM-2674", note="rule-format violations list for storage boundary CLI.")
def check_files(
    files: Iterable[str] | None = None,
    *,
    root: Path | None = None,
    rule: str = RULE_NAME,
) -> list[dict[str, object]]:
    """Return ``{file, line, rule}`` violations for ``files`` (or ``SCANNED`` under ``root``)."""
    base_root = Path.cwd() if root is None else Path(root)
    targets: list[tuple[str, Path]] = []
    if files:
        for raw in files:
            norm = raw.replace("\\", "/")
            if not norm.endswith(".py") or _is_excluded(norm):
                continue
            candidate = Path(raw)
            targets.append(
                (raw, candidate if candidate.is_absolute() else base_root / raw)
            )
    else:
        for base in SCANNED:
            base_dir = base_root / base
            if not base_dir.is_dir():
                continue
            for path in sorted(base_dir.rglob("*.py")):
                rel = path.relative_to(base_root).as_posix()
                if not _is_excluded(rel):
                    targets.append((rel, path))

    out: list[dict[str, object]] = []
    for label, path in targets:
        try:
            details = violation_details(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        out.extend(
            {"file": label, "line": lineno, "rule": rule} for lineno, _, _ in details
        )
    return out


@implements(
    "COM-2674", note="CLI entrypoint emitting COM-2004 JSON violations and exit code."
)
def main(argv: list[str] | None = None) -> int:
    """Print JSON list of ``{file, line, rule}`` violations; exit 1 when non-empty, 0 otherwise."""
    args = list(sys.argv[1:] if argv is None else argv)
    violations = check_files(args or None)
    print(json.dumps(violations))
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
