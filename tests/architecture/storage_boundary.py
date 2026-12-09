"""SRC-BUG-1792 gate: the model is reached only through the storage layer.

Outside ``src/storage`` no code may build a path into the ``aspects``
directory, call a file-specific storage member, or construct a
``FilesystemStorage``. Existing violations are listed per file in
``storage_boundary_baseline.json``; the list may only shrink.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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


def violations_in_source(source: str) -> Counter:
    """Counter of (kind, detail) for one module's source."""
    found: Counter = Counter()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_aspects_literal(node.right) or _is_aspects_literal(node.left):
                found[("aspects_path", "/")] += 1
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name == "FilesystemStorage":
                found[("construct", "FilesystemStorage")] += 1
            if name in {"join", "Path", "PurePath", "glob", "rglob", "iglob"} and any(
                _is_aspects_literal(arg) for arg in node.args
            ):
                found[("aspects_path", name)] += 1
        if isinstance(node, ast.Attribute) and node.attr in FILE_MEMBERS:
            found[("file_member", node.attr)] += 1
    return found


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
