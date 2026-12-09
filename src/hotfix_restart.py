"""Build hotfix: restart only the processes that load the changed modules.


processes found by :func:`discover_hotfix_processes` and restarted by
:func:`respawn_process` (:func:`restart_changed_processes`).
"""

from __future__ import annotations

import ast
import os
import subprocess
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-2542", note="func:`restart_hotfix_processes`, with the live")


# Interpreter options that take their value as the next argument.
_OPTIONS_WITH_VALUE = {"-W", "-X", "-Q", "--check-hash-based-pycs"}


@dataclass(frozen=True)
class HotfixProcess:
    """A running process and the modules it loads."""

    name: str
    pid: int
    modules: frozenset[str]


@implements("COM-2542")
def restart_hotfix_processes(
    processes: Iterable[HotfixProcess],
    changed_modules: Iterable[str],
    self_check_ok: bool,
    restart: Callable[[HotfixProcess], None],
    emit: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> list[str]:
    """Restart the processes loading ``changed_modules``; return their names.

    After a failed self-check nothing is restarted. Other processes keep running.
    Journals ``build/hotfix-restarted`` through ``emit`` when something restarted.


    """
    if not self_check_ok:
        return []
    changed = set(changed_modules)
    restarted = [p for p in processes if p.modules & changed]
    for proc in restarted:
        restart(proc)
    names = [p.name for p in restarted]
    if emit is not None and names:
        emit("build/hotfix-restarted", {"processes": names, "modules": sorted(changed)})
    return names


def file_modules(files: Iterable[str]) -> list[str]:
    """Dotted module names of the tree-relative ``.py`` paths in ``files``."""
    out = []
    for f in files:
        p = Path(f)
        if p.suffix == ".py":
            parts = p.with_suffix("").parts
            out.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return out


def _module_file(root: Path, name: str) -> Path | None:
    base = root.joinpath(*name.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def _direct_imports(name: str, path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_bytes())
    except (SyntaxError, ValueError):
        return []
    parts = name.split(".")
    package = parts if path.name == "__init__.py" else parts[:-1]
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - (node.level - 1)]
                base = ".".join([*anchor, base] if base else anchor)
            if base:
                found.append(base)
                found.extend(f"{base}.{a.name}" for a in node.names if a.name != "*")
    return found


def import_closure(
    root: Path, entry: str, cache: dict[str, list[str]] | None = None
) -> frozenset[str]:
    """Modules under ``root`` that importing ``entry`` loads, lazy imports included."""
    cache = {} if cache is None else cache
    seen: set[str] = set()
    stack = [entry]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        path = _module_file(root, name)
        if path is None:
            continue
        seen.add(name)
        parts = name.split(".")
        stack.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        if name not in cache:
            cache[name] = _direct_imports(name, path)
        stack.extend(cache[name])
    return frozenset(seen)


def _entry_module(
    cmdline: list[str], cwd: Path, environ: Mapping[str, str], root: Path
) -> str:
    """The module a Python command line runs from ``root``; "" when it does not."""
    import_roots = [
        cwd,
        *(Path(p) for p in environ.get("PYTHONPATH", "").split(os.pathsep) if p),
    ]
    module = ""
    args = iter(cmdline[1:])
    for arg in args:
        if arg == "-m" or (arg.startswith("-m") and not arg.startswith("--")):
            module = arg[2:] or next(args, "")
            break
        if arg == "-c":
            return ""
        if arg in _OPTIONS_WITH_VALUE:
            next(args, None)
            continue
        if arg.startswith("-"):
            continue
        script = (cwd / arg).resolve()
        if not script.is_relative_to(root) or script.suffix != ".py":
            return ""
        return ".".join(script.relative_to(root).with_suffix("").parts)
    return module if module and any(r.resolve() == root for r in import_roots) else ""


def discover_hotfix_processes(build_root: Path) -> list[HotfixProcess]:
    """Live Python processes that import from ``build_root``, with the modules they load.

    A process imports from the build when the build is its working directory
    or on its ``PYTHONPATH`` (``-m``), or its script lies in the build. Its
    modules are the import closure of that entry module. This process, and
    any process whose command line or environment cannot be read, is skipped.
    """
    import psutil

    root = build_root.resolve()
    cache: dict[str, list[str]] = {}
    found = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        if proc.pid == os.getpid() or not cmdline:
            continue
        if not Path(cmdline[0]).name.lower().startswith("python"):
            continue
        try:
            entry = _entry_module(cmdline, Path(proc.cwd()), proc.environ(), root)
        except (psutil.Error, OSError):
            continue
        if entry:
            found.append(
                HotfixProcess(entry, proc.pid, import_closure(root, entry, cache))
            )
    return found


@implements("COM-2881")
def respawn_process(proc: HotfixProcess, timeout: float = 10.0) -> None:
    """Stop ``proc`` and start its command line again in its cwd and environment."""
    import psutil

    live = psutil.Process(proc.pid)
    cmdline, cwd, environ = live.cmdline(), live.cwd(), live.environ()
    live.terminate()
    try:
        live.wait(timeout=timeout)
    except psutil.TimeoutExpired:
        live.kill()
        live.wait(timeout=timeout)
    child = subprocess.Popen(
        cmdline,
        cwd=cwd,
        env=environ,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    wait = getattr(child, "wait", None)
    if callable(wait):
        threading.Thread(target=wait, daemon=True).start()


@implements("COM-2542")
def restart_changed_processes(
    build_root: Path,
    changed_modules: Iterable[str],
    self_check_ok: bool,
    emit: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> list[str]:
    """Restart the live processes that load ``changed_modules`` from ``build_root``."""
    if not self_check_ok:
        return []
    return restart_hotfix_processes(
        discover_hotfix_processes(build_root),
        changed_modules,
        True,
        respawn_process,
        emit,
    )
