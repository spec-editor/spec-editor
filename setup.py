"""Wheel packaging: ship the core under spec_editor and bundle only the matching .vsix."""

from __future__ import annotations

import ast
import io
import json
import re
import tokenize
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar
from zipfile import BadZipFile, ZipFile

from setuptools import find_namespace_packages, setup
from setuptools.command.build_py import build_py
from setuptools.dist import Distribution

_T = TypeVar("_T")

try:
    from src.tracing import implements, implements_module
except ImportError:

    def implements(*_args: object, **_kwargs: object) -> Callable[[_T], _T]:
        return lambda obj: obj

    def implements_module(*_args: object, **_kwargs: object) -> None:
        return None


implements_module("COM-2055", "REQ-514")

ROOT = Path(__file__).resolve().parent
VSIX_DIR = "packages/vscode-extension"

_RUNTIME_MODULE_STRINGS = frozenset(
    {
        "src.main",
        "src.channels.plugin",
        "src.storage.filesystem",
        "src.profiling",
        "src.storage",
        "src.journal",
        "src.mcp.server",
    }
)


def _release(version: str) -> str:
    # VS Code uses three numeric components: 2.0.0 is the VERSION 2.0 release.
    if re.fullmatch(r"\d+(\.\d+)*", version):
        while version.endswith(".0"):
            version = version[:-2]
    return version


@implements("COM-2055")
def _vsix_files() -> list[str]:
    release = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not release:
        return []
    version = _release(release)
    for vsix in sorted((ROOT / VSIX_DIR).glob("spec-editor-vscode-*.vsix")):
        if not vsix.is_file():
            continue
        try:
            with ZipFile(vsix) as archive:
                manifest = json.loads(archive.read("extension/package.json"))
            declared = manifest.get("version")
        except (OSError, BadZipFile, KeyError, ValueError, AttributeError):
            continue
        if isinstance(declared, str) and declared and _release(declared) == version:
            return [f"{VSIX_DIR}/{vsix.name}"]
    return []


@implements("REQ-514")
def rewrite_core_source(source: str) -> str:
    """Rewrite internal src imports and module references to spec_editor for wheel builds."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def char_pos(lineno: int, col: int) -> int:
        raw = lines[lineno - 1].encode("utf-8")[:col].decode("utf-8")
        return offsets[lineno - 1] + len(raw)

    logger_arg_ids = {
        id(call.args[0])
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "get_logger"
        and call.args
    }
    bare_pkg_ids: set[int] = set()
    for seq in ast.walk(tree):
        if isinstance(seq, (ast.List, ast.Tuple)):
            elts = seq.elts
            for idx, elt in enumerate(elts):
                if isinstance(elt, ast.Constant) and elt.value == "src":
                    prev_val = (
                        elts[idx - 1].value
                        if idx > 0 and isinstance(elts[idx - 1], ast.Constant)
                        else None
                    )
                    next_val = (
                        elts[idx + 1].value
                        if idx + 1 < len(elts)
                        and isinstance(elts[idx + 1], ast.Constant)
                        else None
                    )
                    if prev_val == "-m" or next_val == "src.main":
                        bare_pkg_ids.add(id(elt))

    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    edits: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module
            and (node.module == "src" or node.module.startswith("src."))
        ):
            start = (node.lineno, node.col_offset)
            seen_from = False
            for tok in tokens:
                if tok.start < start:
                    continue
                if tok.type == tokenize.NAME and tok.string == "from":
                    seen_from = True
                elif seen_from and tok.type == tokenize.NAME and tok.string == "src":
                    s = offsets[tok.start[0] - 1] + tok.start[1]
                    e = offsets[tok.end[0] - 1] + tok.end[1]
                    edits.append((s, e, "spec_editor"))
                    break
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "src" or alias.name.startswith("src."):
                    s = char_pos(alias.lineno, alias.col_offset)
                    replacement = (
                        "spec_editor as src"
                        if alias.name == "src" and alias.asname is None
                        else "spec_editor"
                    )
                    edits.append((s, s + 3, replacement))
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.end_lineno == node.lineno
            and node.end_col_offset is not None
            and id(node) not in logger_arg_ids
        ):
            s = char_pos(node.lineno, node.col_offset)
            e = char_pos(node.end_lineno, node.end_col_offset)
            literal = source[s:e]
            replaced = literal
            if node.value in _RUNTIME_MODULE_STRINGS:
                replaced = literal.replace("src.", "spec_editor.", 1)
            elif node.value == "src/mcp/server.py":
                replaced = literal.replace("src/", "spec_editor/", 1)
            elif node.value == "import src, src.main; print(src.__version__)":
                replaced = literal.replace(
                    "import src, src.main; print(src.__version__)",
                    "import spec_editor, spec_editor.main; print(spec_editor.__version__)",
                    1,
                )
            elif id(node) in bare_pkg_ids:
                replaced = literal.replace("src", "spec_editor", 1)
            if replaced != literal:
                edits.append((s, e, replaced))

    if not edits:
        return source
    out = source
    for s, e, replacement in sorted(set(edits), reverse=True):
        out = out[:s] + replacement + out[e:]
    ast.parse(out)
    return out


@implements("REQ-514")
class _CoreBuildPy(build_py):
    """Build wheel Python sources with internal src imports rewritten to spec_editor."""

    def run(self):
        super().run()
        if self.dry_run:
            return
        modified: list[str] = []
        for target in Path(self.build_lib).rglob("*.py"):
            text = target.read_text(encoding="utf-8")
            rewritten = rewrite_core_source(text)
            if rewritten != text:
                target.write_text(rewritten, encoding="utf-8")
                modified.append(str(target))
        if modified:
            self.byte_compile(modified)


@implements("REQ-514")
class _CoreDistribution(Distribution):
    """Populate spec_editor packages from src/ after pyproject.toml config parsing."""

    def parse_config_files(self, *args, **kwargs):
        super().parse_config_files(*args, **kwargs)
        if (ROOT / "spec_editor").is_dir() or not (ROOT / "src").is_dir():
            return
        subpackages = find_namespace_packages(
            where=str(ROOT / "src"),
            exclude=["plugins*", "plugins.*"],
        )
        core = ["spec_editor", *(f"spec_editor.{pkg}" for pkg in subpackages)]
        existing = [pkg for pkg in (self.packages or []) if pkg not in core]
        self.packages = [*core, *existing]
        self.package_dir = {**(self.package_dir or {}), "spec_editor": "src"}


@implements("REQ-514")
def _core_packaging_kwargs() -> dict[str, object]:
    if (ROOT / "spec_editor").is_dir() or not (ROOT / "src").is_dir():
        return {}
    return {
        "distclass": _CoreDistribution,
        "cmdclass": {"build_py": _CoreBuildPy},
    }


if __name__ == "__main__":
    setup(
        data_files=[("share/spec-editor", _vsix_files())],
        **_core_packaging_kwargs(),
    )
