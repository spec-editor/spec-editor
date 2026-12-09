"""The runtime environment that will run a candidate's server.

SRC-BUG-1407: a promotion switched the server to a revision that required
``ladybug>=0.22`` while the runtime venv kept ``real_ladybug`` 0.15.3; the
release check had only run where a CI runner installs the project's
dependencies, so the graph storage could not open on the live server.

Both checks run in the runtime interpreter itself (``python``, by default the
one running this process — the interpreter the server is launched with), never
in a runner that installs dependencies of its own. Each returns ``""`` when the
candidate may go on, else why not.



"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-2241", "COM-2242")


#: Lists each declared requirement the interpreter it runs in does not meet.
_UNMET_REQUIREMENTS = r"""
import json, sys
from importlib import metadata
try:
    from packaging.requirements import Requirement
except ImportError:
    Requirement = None
unmet = []
for spec in json.loads(sys.argv[1]):
    if Requirement is None:
        name, specifier, marker = spec.split(";")[0].split("[")[0], None, None
        for sep in "<>=!~ ":
            name = name.split(sep)[0]
    else:
        req = Requirement(spec)
        name, specifier, marker = req.name, req.specifier, req.marker
    if marker is not None and not marker.evaluate():
        continue
    try:
        version = metadata.version(name)
    except metadata.PackageNotFoundError:
        unmet.append(spec)
        continue
    if specifier and not specifier.contains(version, prereleases=True):
        unmet.append(spec)
print(json.dumps(unmet))
"""

#: Opens every storage backend of the tree on ``sys.argv[1]``; one error (or null) each.
_OPEN_BACKENDS = r"""
import json, sys
from pathlib import Path
errors = {}
project = Path(sys.argv[1])
try:
    from src.storage.filesystem import FilesystemStorage
    storage = FilesystemStorage(project)
    storage.list_all()
    errors["element_store"] = None
except Exception as exc:
    storage = None
    errors["element_store"] = f"{type(exc).__name__}: {exc}"
try:
    if storage is None:
        raise RuntimeError("the element store did not open")
    from src.storage.graph_storage import GraphStorage
    GraphStorage(project).close()
    errors["graph_storage"] = None
except Exception as exc:
    errors["graph_storage"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(errors))
"""

#: The module whose presence makes a tree carry storage backends to open.
_GRAPH_STORAGE_MODULE = Path("src") / "storage" / "graph_storage.py"


def declared_dependencies(tree: str | Path) -> list[str]:
    """The ``[project].dependencies`` of ``tree``'s pyproject.toml ([] without one)."""
    pyproject = Path(tree) / "pyproject.toml"
    if not pyproject.is_file():
        return []
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return [str(spec) for spec in data.get("project", {}).get("dependencies", [])]


def _child_env(
    env: Mapping[str, str] | None, *, pythonpath: str = ""
) -> dict[str, str]:
    full = dict(os.environ if env is None else env)
    if pythonpath:
        full["PYTHONPATH"] = os.pathsep.join(
            p for p in (pythonpath, full.get("PYTHONPATH", "")) if p
        )
    return full


def unmet_dependencies(
    specs: list[str],
    *,
    python: str = sys.executable,
    run: Callable[..., Any] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """The requirements of ``specs`` that ``python``'s environment does not meet."""
    if not specs:
        return []
    with tempfile.TemporaryDirectory(prefix="runtime-deps-") as cwd:
        done = run(
            [python, "-c", _UNMET_REQUIREMENTS, json.dumps(specs)],
            cwd=cwd,
            env=_child_env(env),
            capture_output=True,
            text=True,
            timeout=120,
        )
    if done.returncode != 0:
        raise RuntimeError(
            f"cannot list the packages of {python}: {done.stderr.strip()[-300:]}"
        )
    return list(json.loads(done.stdout.strip().splitlines()[-1]))


def _install_command(python: str, specs: list[str]) -> list[str]:
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", python, *specs]
    return [python, "-m", "pip", "install", *specs]


@implements("COM-2241.sync_runtime_dependencies")
def sync_runtime_dependencies(
    tree: str | Path,
    *,
    python: str = sys.executable,
    run: Callable[..., Any] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> str:
    """Install the candidate's changed dependencies into the runtime environment.

    Every requirement ``tree`` declares that ``python``'s environment does not
    meet is installed into that environment; ``""`` when none is left unmet,
    else a refusal naming each package still missing — the server must not
    restart on that environment.


    """
    try:
        unmet = unmet_dependencies(
            declared_dependencies(tree), python=python, run=run, env=env
        )
    except Exception as exc:  # noqa: BLE001 - an unreadable environment refuses
        return f"runtime environment {python}: {exc}"
    if not unmet:
        return ""
    install_error = ""
    try:
        done = run(
            _install_command(python, unmet),
            env=_child_env(env),
            capture_output=True,
            text=True,
            timeout=900,
        )
        if done.returncode != 0:
            install_error = (done.stderr or done.stdout or "").strip()[-300:]
        unmet = unmet_dependencies(unmet, python=python, run=run, env=env)
    except Exception as exc:  # noqa: BLE001 - a failed install refuses
        install_error = install_error or f"{type(exc).__name__}: {exc}"
    if not unmet:
        return ""
    detail = (
        f"runtime environment {python} lacks declared dependencies: {', '.join(unmet)}"
    )
    return f"{detail} (install failed: {install_error})" if install_error else detail


@implements("COM-2242.check_backends_open")
def check_backends_open(
    tree: str | Path,
    *,
    python: str = sys.executable,
    run: Callable[..., Any] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> str:
    """Open every storage backend of ``tree`` in the runtime environment.

    ``tree``'s own storage code is imported by ``python`` over an empty
    project; ``""`` when the element store and the graph storage both open, else
    a failure naming each backend that did not and its error. A tree with no
    graph storage module has no backends to open.


    """
    tree = Path(tree)
    if not (tree / _GRAPH_STORAGE_MODULE).is_file():
        return ""
    with tempfile.TemporaryDirectory(prefix="runtime-backends-") as tmp:
        project = Path(tmp) / "project"
        project.mkdir()
        try:
            done = run(
                [python, "-c", _OPEN_BACKENDS, str(project)],
                cwd=tmp,
                env=_child_env(env, pythonpath=str(tree)),
                capture_output=True,
                text=True,
                timeout=300,
            )
        except Exception as exc:  # noqa: BLE001 - a check that cannot run fails
            return f"storage backends of {tree} not checked in {python}: {exc}"
    try:
        errors = json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        tail = (done.stderr or "").strip()[-300:]
        return f"storage backends of {tree} did not open in {python}: exit {done.returncode}: {tail}"
    failed = [f"{name}: {error}" for name, error in errors.items() if error]
    if not failed:
        return ""
    return (
        f"storage backends do not open in runtime environment {python}: "
        + "; ".join(failed)
    )
