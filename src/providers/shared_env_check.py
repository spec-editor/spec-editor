"""Check that the project's shared ``.venv`` names only paths inside the project."""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-2794")

FOREIGN_ENVIRONMENT_KIND = "ops/foreign-environment"

_logger = get_logger(__name__)


def _interpreter(script: Path) -> str:
    """The Python interpreter an entry-point script names, else ``""``."""
    with script.open("rb") as stream:
        if stream.read(2) != b"#!":
            return ""
        first = stream.readline(4096).decode("utf-8", "replace").strip()
        second = stream.readline(4096).decode("utf-8", "replace").strip()
    words = first.split()
    path = words[0] if words else ""
    # pip and uv wrap a long or spaced interpreter path in a /bin/sh trampoline.
    if os.path.basename(path) == "sh" and second.startswith("'''exec' "):
        rest = second.removeprefix("'''exec' ")
        quote = rest[:1]
        path = rest[1:].split(quote)[0] if quote in "\"'" else rest.split()[0]
    return path if os.path.basename(path).startswith(("python", "pypy")) else ""


def _finder_paths(finder: Path) -> list[str]:
    """The paths of a setuptools editable finder's ``MAPPING`` and ``NAMESPACES``."""
    found: list[str] = []
    for node in ast.parse(finder.read_text(encoding="utf-8")).body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        if node.target.id == "MAPPING" and node.value is not None:
            found.extend(ast.literal_eval(node.value).values())
        elif node.target.id == "NAMESPACES" and node.value is not None:
            for paths in ast.literal_eval(node.value).values():
                found.extend(paths)
    return found


def _named_paths(venv: Path) -> list[tuple[Path, str]]:
    """Every (file, path) the environment's entry points and editable mapping name."""
    named: list[tuple[Path, str]] = []
    files: list[tuple[Path, str]] = [
        (p, "script") for p in venv.glob("bin/*") if not p.is_symlink()
    ]
    for site in venv.glob("lib/python*/site-packages"):
        files.extend((p, "pth") for p in site.glob("*.pth"))
        files.extend((p, "finder") for p in site.glob("__editable___*_finder.py"))
    for file, kind in sorted(files):
        if not file.is_file():
            continue
        try:
            if kind == "script":
                paths = [_interpreter(file)]
            elif kind == "finder":
                paths = _finder_paths(file)
            else:
                paths = [
                    os.path.join(file.parent, line.rstrip())
                    for line in file.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                    and not line.startswith(("#", "import ", "import\t"))
                ]
        except (OSError, ValueError, SyntaxError):
            _logger.warning("shared_env_file_unreadable", file=str(file), exc_info=True)
            continue
        named.extend((file, p) for p in paths if os.path.isabs(p))
    return named


def _inside(path: str, root: Path) -> bool:
    """True when ``path`` lies in the project, as written or with its directory resolved.

    The last component stays unresolved: ``.venv/bin/python`` links to the
    system interpreter and still names a path inside the project.
    """
    normal = os.path.normpath(path)
    parent, name = os.path.split(normal)
    resolved = os.path.join(os.path.realpath(parent), name)
    roots = (os.path.abspath(root), os.path.realpath(root))
    return any(
        candidate == base or candidate.startswith(base + os.sep)
        for candidate in (normal, resolved)
        for base in roots
    )


@implements("COM-2794.report_foreign_environment")
def report_foreign_environment(
    project_path: str | Path, *, run_id: str | None = None, ts: str | None = None
) -> list[dict[str, str]]:
    """Journal each file of the shared ``.venv`` that names a path outside the project.

    Returns the ``{"file", "path"}`` findings; with none, nothing is reported.

    """
    root = Path(project_path)
    findings = [
        {"file": str(file), "path": path}
        for file, path in _named_paths(root / ".venv")
        if not _inside(path, root)
    ]
    if not findings:
        return []
    message = (
        f"shared environment names {len(findings)} path(s) outside the project, "
        f"first: {findings[0]['file']} -> {findings[0]['path']}"
    )
    _logger.warning(FOREIGN_ENVIRONMENT_KIND, message=message, findings=findings)
    fields: dict[str, Any] = {"ts": ts} if ts else {}
    emit_op_event(
        FOREIGN_ENVIRONMENT_KIND,
        "error",
        message,
        {"findings": findings},
        project_path=str(root),
        run_id=run_id,
        element_id="COM-2794",
        delivery=True,
        operation="report_foreign_environment",
        **fields,
    )
    return findings
