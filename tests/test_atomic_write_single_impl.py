"""Locks in COM-523: one atomic-write helper in ``src/storage``, used everywhere.



Guards against a second ``mkstemp`` + ``os.replace`` pair growing back next
to ``src/storage/atomic_write.py``, and against a caller writing its own
temp-file-then-replace block instead of calling the shared helper.
"""

from __future__ import annotations

import ast
from pathlib import Path

from src.tracing import implements_module, verifies

implements_module("COM-523")


SRC = Path(__file__).resolve().parent.parent / "src"

# Call sites COM-523 names explicitly as using the shared helper.
REQUIRED_CALLERS = [
    "src/storage/filesystem.py",
    "src/storage/content_store.py",
    "src/journal/index.py",
]

ATOMIC_WRITE_MODULE = SRC / "storage" / "atomic_write.py"


def _iter_src_py_files() -> list[Path]:
    return [p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts]


def _calls_mkstemp_and_replace(tree: ast.AST) -> bool:
    """True if a module both calls ``tempfile.mkstemp`` and ``os.replace``."""
    calls_mkstemp = False
    calls_replace = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        )
        if name == "mkstemp":
            calls_mkstemp = True
        elif (
            name == "replace"
            and isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "os"
        ):
            calls_replace = True
    return calls_mkstemp and calls_replace


def test_only_atomic_write_module_implements_mkstemp_plus_replace() -> None:
    offenders = []
    for path in _iter_src_py_files():
        if path == ATOMIC_WRITE_MODULE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _calls_mkstemp_and_replace(tree):
            offenders.append(str(path.relative_to(SRC.parent)))

    assert offenders == [], (
        "Found mkstemp()+os.replace() outside src/storage/atomic_write.py: "
        f"{offenders}. Use src.storage.atomic_write.atomic_write instead of "
        "a bespoke temp-file-then-replace block (COM-523)."
    )


@verifies("REQ-376", note="COM-2136: projection snapshots use SQL transactions.")
def test_required_callers_use_the_shared_atomic_write_helper() -> None:
    root = SRC.parent
    missing = []
    for rel in REQUIRED_CALLERS:
        text = (root / rel).read_text(encoding="utf-8")
        if "from src.storage.atomic_write import" not in text:
            missing.append(rel)

    assert missing == [], (
        f"Expected these files to import the shared atomic_write helper: {missing}"
    )

    cache = (SRC / "journal/projections/cache.py").read_text(encoding="utf-8")
    assert "INSERT OR REPLACE INTO journal_projections" in cache
