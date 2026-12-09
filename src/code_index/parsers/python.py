"""Python code parser: extraction of @implements annotations."""

import ast
from pathlib import Path

from pydantic import BaseModel, Field

from src.code_index.markers import resolve_marker_symbol, scan_markers
from src.tracing import implements_module

implements_module("COM-2825")


class CodeAnnotation(BaseModel):
    """@implements annotation in code."""

    req_id: str = ""
    symbol: str = ""  # function/class name
    line: int = 0
    file_path: str = ""


class CodeSymbol(BaseModel):
    """Code symbol: class, function, method."""

    name: str = ""
    kind: str = ""  # class, function, method, route
    line: int = 0
    decorators: list[str] = Field(default_factory=list)
    docstring: str = ""


def parse_python(file_path: Path) -> tuple[list[CodeAnnotation], list[CodeSymbol]]:
    """Extract @implements annotations and symbols from a Python file."""
    if not file_path.exists():
        return [], []

    text = file_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    annotations: list[CodeAnnotation] = []
    symbols: list[CodeSymbol] = []

    for node in ast.walk(tree):
        # Classes
        if isinstance(node, ast.ClassDef):
            sym = CodeSymbol(
                name=node.name,
                kind="class",
                line=node.lineno,
                decorators=_get_decorators(node),
            )
            symbols.append(sym)
            _extract_annotations(node, sym.name, file_path, annotations)

        # Functions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sym = CodeSymbol(
                name=node.name,
                kind="function",
                line=node.lineno,
                decorators=_get_decorators(node),
            )
            symbols.append(sym)
            _extract_annotations(node, sym.name, file_path, annotations)

    # comment-form markers (`# @implements ID`) outside any docstring
    seen = {(a.req_id, a.symbol) for a in annotations}
    for marker in scan_markers(text, str(file_path)):
        if marker.form != "comment":
            continue
        symbol = resolve_marker_symbol(text, marker.line) or ""
        if (marker.element_id, symbol) not in seen:
            seen.add((marker.element_id, symbol))
            annotations.append(
                CodeAnnotation(
                    req_id=marker.element_id,
                    symbol=symbol,
                    line=marker.line,
                    file_path=str(file_path),
                )
            )

    return annotations, symbols


def _get_decorators(node: ast.AST) -> list[str]:
    """Get decorator names."""
    result = []
    if hasattr(node, "decorator_list"):
        for d in node.decorator_list:
            if isinstance(d, ast.Call):
                if isinstance(d.func, ast.Name):
                    result.append(d.func.id)
            elif isinstance(d, ast.Name):
                result.append(d.id)
    return result


def _extract_annotations(
    node, symbol_name: str, file_path: Path, result: list[CodeAnnotation]
) -> None:
    if hasattr(node, "decorator_list"):
        for d in node.decorator_list:
            if (
                isinstance(d, ast.Call)
                and isinstance(d.func, ast.Name)
                and d.func.id == "implements"
            ):
                for arg in d.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        result.append(
                            CodeAnnotation(
                                req_id=arg.value,
                                symbol=symbol_name,
                                line=node.lineno,
                                file_path=str(file_path),
                            )
                        )

    # Search for @implements in docstring
    doc = ast.get_docstring(node)
    if doc:
        for marker in scan_markers(doc):
            result.append(
                CodeAnnotation(
                    req_id=marker.element_id,
                    symbol=symbol_name,
                    line=node.lineno,
                    file_path=str(file_path),
                )
            )
