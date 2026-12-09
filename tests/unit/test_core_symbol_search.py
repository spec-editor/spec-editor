"""Core symbol search finds functions in a Python and a TypeScript fixture."""

import asyncio
from pathlib import Path

import pytest

from src.code_index import symbol_search
from src.tracing import implements_module, verifies

implements_module("COM-2825")


@pytest.fixture(autouse=True)
def _fresh_cache():
    symbol_search._clear_symbol_cache()
    yield
    symbol_search._clear_symbol_cache()


def _find(code_dir: Path, query: str) -> dict:
    return asyncio.run(symbol_search.search_symbol_tool(str(code_dir), query))


@verifies("COM-2825")
def test_finds_function_in_python_fixture(tmp_path: Path):
    """"""
    (tmp_path / "shop.py").write_text(
        "def process_payment(order):\n    return order\n", encoding="utf-8"
    )
    result = _find(tmp_path, "process_payment")
    assert [
        (s["name"], s["kind"], s["file"], s["line"], s["language"])
        for s in result["symbols"]
    ] == [("process_payment", "function", "shop.py", 1, "python")]


@verifies("COM-2825")
def test_finds_function_in_typescript_fixture(tmp_path: Path):
    """"""
    (tmp_path / "cart.ts").write_text(
        "export function addToCart(item: string): string {\n  return item;\n}\n",
        encoding="utf-8",
    )
    result = _find(tmp_path, "addToCart")
    assert [
        (s["name"], s["file"], s["line"], s["language"]) for s in result["symbols"]
    ] == [("addToCart", "cart.ts", 1, "typescript")]
