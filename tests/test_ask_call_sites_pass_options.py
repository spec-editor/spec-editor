""""""

import ast
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-1139", note="no ask call site can pass an empty options list.")


ROOT = Path(__file__).resolve().parent.parent
DIRS = [ROOT / "src", *sorted(ROOT.glob("plugins/*/src"))]


def test_no_ask_call_passes_empty_options():
    bad = []
    for base in DIRS:
        for path in base.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (
                    isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                ):
                    continue
                if (
                    node.func.attr != "ask"
                    or not any(k.arg in ("audience", "agent") for k in node.keywords)
                    and len(node.args) < 3
                ):
                    continue
                for k in node.keywords:
                    if k.arg == "options" and (
                        isinstance(k.value, ast.List)
                        and not k.value.elts
                        or isinstance(k.value, ast.Constant)
                        and k.value.value is None
                    ):
                        bad.append(f"{path}:{node.lineno}")
    assert not bad, bad
