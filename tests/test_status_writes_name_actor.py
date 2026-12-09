"""Every status-changing ``write_element`` call in src/ and in any installed
directory plugin's src/ names an actor (COM-702).



"""

import ast
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-702", "COM-609", note="(the test names no private plugin)")


ROOT = Path(__file__).resolve().parent.parent
SCAN = [ROOT / "src", *sorted((ROOT / "plugins").glob("*/src"))]
NAMED = ("actor", "status_provenance")


def _sets_status(call: ast.Call) -> bool:
    """A call whose own arguments set a status (``update={"status": ...}``)."""
    for node in ast.walk(call):
        if isinstance(node, ast.Constant) and node.value == "status":
            return True
    return False


def _names_actor(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "actor":
            return True
        if kw.arg is None and "status_provenance" in ast.dump(kw.value):
            return True
    return False


def test_status_writes_name_actor():
    checked = 0
    missing = []
    for base in SCAN:
        for path in base.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write_element"
                    and _sets_status(node)
                ):
                    checked += 1
                    if not _names_actor(node):
                        missing.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert checked >= 1
    assert not missing, f"status writes without an actor: {missing}"
