"""Detector of a shell command that changes the project's shared environment.

Stdlib only, so the Codex PreToolUse hook (run as a bare script) can load it.

environment, layered over the project's shared ``.venv``, and every command
run in the workspace (the coder's, the pipeline's, and any process they
start) is directed into it; a direct install aimed at the shared ``.venv`` is
refused with a journalled message.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from contextvars import ContextVar
from pathlib import Path

from src.tracing import implements, implements_module

implements_module(
    "COM-2031", "COM-2032", note="guard_shared_venv -- a coder workspace has its own"
)

#: The own environment of the coder workspace this context runs in.
workspace_environment: ContextVar[Path | None] = ContextVar(
    "workspace_environment", default=None
)
#: ``pyvenv.cfg`` key naming the shared environment a workspace one overlays.
WORKSPACE_ENV_KEY = "spec-editor-shared-env"
REFUSAL_EVENT = "code/shared-env-refused"


SAFE_FORM = (
    "set UV_PROJECT_ENVIRONMENT, pass --python, or set VIRTUAL_ENV to a "
    "temporary directory outside the project's .venv "
    "(e.g. UV_PROJECT_ENVIRONMENT=$(mktemp -d) uv sync --frozen)"
)

_SEPARATORS = re.compile(r"&&|\|\||[;|\n]")
_ENV_ASSIGN = re.compile(r"([A-Za-z_]\w*)=(.*)")
_INSTALL = (["install"], ["uninstall"])


def _is_temp(value: str) -> bool:
    value = value.strip("\"'")
    return bool(value) and ".venv" not in value


@implements("COM-2032", note="a temporary target counts only when the installer")
def _changes_env(words: list[str]) -> tuple[bool, bool, tuple[str, ...], bool]:
    """(changes the environment, it names its own temporary target, the
    variables that really move where it writes, ``--python`` really does).

    really writes there -- ``uv sync`` and ``uv venv`` follow
    UV_PROJECT_ENVIRONMENT, ``uv pip`` follows VIRTUAL_ENV and ``--python``,
    pip follows only ``--python`` or its own interpreter's path.
    """
    if not words:
        return False, False, (), False
    head, rest = words[0].rsplit("/", 1)[-1], words[1:]
    if head == "uv":
        if rest[:1] == ["sync"]:
            return True, False, ("UV_PROJECT_ENVIRONMENT",), False
        if rest[:1] == ["venv"]:
            own = any(not w.startswith("-") for w in rest[1:])
            return True, own, ("UV_PROJECT_ENVIRONMENT",), False
        if rest[:1] == ["pip"] and rest[1:2] in _INSTALL:
            return True, False, ("VIRTUAL_ENV",), True
        return False, False, (), False
    own_interpreter = "/" in words[0] and _is_temp(words[0])
    if re.fullmatch(r"pip[\d.]*", head):
        return rest[:1] in _INSTALL, own_interpreter, (), True
    if re.fullmatch(r"python[\d.]*", head) and rest[:2] == ["-m", "pip"]:
        return rest[2:3] in _INSTALL, own_interpreter, (), True
    return False, False, (), False


@implements("COM-2031", "COM-2032")
def shared_env_change(command: str) -> str:
    """The offending part of ``command`` when it would replace or empty the
    project's ``.venv`` (uv sync, uv venv, pip / uv pip install or uninstall
    with no temporary target), else ``""``.


    """
    exported: dict[str, str] = {}
    for segment in _SEPARATORS.split(command or ""):
        try:
            words = shlex.split(segment, posix=True)
        except ValueError:
            words = segment.split()
        if words[:1] == ["export"]:
            words = words[1:]
        env: dict[str, str] = {}
        while words and (m := _ENV_ASSIGN.fullmatch(words[0])):
            env[m.group(1)] = m.group(2)
            words = words[1:]
        if not words:  # a bare assignment applies to the commands after it
            exported.update(env)
            continue
        if words[0] == "env":
            words = words[1:]
            while words and (m := _ENV_ASSIGN.fullmatch(words[0])):
                env[m.group(1)] = m.group(2)
                words = words[1:]
        changes, own_path, target_vars, python_counts = _changes_env(words)
        if not changes:
            continue
        env = {**exported, **env}
        if own_path or any(_is_temp(env.get(v, "")) for v in target_vars):
            continue
        if not python_counts:
            return segment.strip()
        python = next(
            (
                w.split("=", 1)[1]
                if "=" in w
                else (words[i + 1] if i + 1 < len(words) else "")
                for i, w in enumerate(words)
                if w == "--python" or w.startswith("--python=")
            ),
            "",
        )
        if _is_temp(python):
            continue
        return segment.strip()
    return ""


def shared_env_message(offending: str) -> str:
    return f"command {offending!r} would change the shared project environment; safe form: {SAFE_FORM}"


@implements("COM-2032")
def journal_shared_env_refusal(project: str | Path, command: str, message: str) -> None:
    """Journal that ``command`` was refused for changing the shared environment."""
    from src.journal.writer import JournalWriter

    JournalWriter(Path(project)).append(
        REFUSAL_EVENT,
        {"command": command, "message": message},
        elements=["COM-2032"],
    )


def _site_packages(venv: Path) -> list[Path]:
    return sorted(venv.glob("lib/python*/site-packages"))


@implements("COM-2032")
def make_workspace_env(shared: Path, target: Path) -> Path | None:
    """guard_shared_venv: the workspace's own environment at ``target``.

    It uses the shared environment's interpreter and sees its installed
    packages (a ``.pth`` adds the shared site-packages after its own), but an
    install, an uninstall or a ``uv sync`` run with it writes only under
    ``target``: its scripts are copies whose interpreter is ``target``'s and
    its ``sys.prefix`` is ``target``, so an installer leaves a package found
    in the shared site-packages where it is. ``None`` when ``shared`` is no
    virtual environment.
    """
    spellings = {os.fsencode(shared), os.fsencode(os.path.realpath(shared))}
    shared = Path(os.path.realpath(shared))
    config = shared / "pyvenv.cfg"
    if not config.is_file():
        return None
    target.mkdir(parents=True)
    new = os.fsencode(target)
    (target / "pyvenv.cfg").write_text(
        "".join(
            line
            for line in config.read_text().splitlines(keepends=True)
            if not line.startswith(WORKSPACE_ENV_KEY)
        ).rstrip("\n")
        + f"\n{WORKSPACE_ENV_KEY} = {shared}\n"
    )
    (target / "bin").mkdir()
    for source in sorted((shared / "bin").iterdir()):
        copy = target / "bin" / source.name
        if source.is_symlink():  # the interpreter: same base python
            link = os.readlink(source)
            copy.symlink_to(
                link if not link.startswith(str(shared)) else os.path.realpath(source)
            )
            continue
        if not source.is_file():
            continue
        data = source.read_bytes()
        if data.startswith(b"#!") or any(old in data[:4096] for old in spellings):
            for old in sorted(spellings, key=len, reverse=True):
                data = data.replace(old, new)
            copy.write_bytes(data)
            shutil.copymode(source, copy)
        else:  # a binary: a copy, so an install that replaces it stays here
            shutil.copy2(source, copy)
    for lib in ("lib64",):
        if (shared / lib).is_symlink():
            (target / lib).symlink_to(os.readlink(shared / lib))
    for packages in _site_packages(shared):
        own = target / packages.relative_to(shared)
        own.mkdir(parents=True)
        (own / "_spec_editor_shared_env.pth").write_text(
            f"import site; site.addsitedir({str(packages)!r})\n"
        )
    return target


@implements("COM-2032")
def find_workspace_env(cwd: str | Path | None) -> Path | None:
    """The workspace environment of the coder workspace ``cwd`` lies in."""
    if cwd is None:
        return workspace_environment.get()
    for directory in (Path(os.path.abspath(cwd)), *Path(os.path.abspath(cwd)).parents):
        config = directory / ".venv" / "pyvenv.cfg"
        try:
            if not config.is_symlink() and WORKSPACE_ENV_KEY in config.read_text():
                return directory / ".venv"
        except OSError:
            continue
    return workspace_environment.get()


@implements("COM-2032")
def route_to_workspace_env(env: dict[str, str], venv: Path | None) -> dict[str, str]:
    """``env`` with every installer and interpreter directed into ``venv``.

    The workspace environment's ``bin`` leads ``PATH``, the ``bin`` of any
    other virtual environment is dropped from it, and ``VIRTUAL_ENV`` and
    ``UV_PROJECT_ENVIRONMENT`` name ``venv``; ``env`` is returned as it is
    when there is no workspace environment.
    """
    if venv is None:
        return env
    own = str(venv / "bin")
    path = [
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and entry != own and not (Path(entry).parent / "pyvenv.cfg").is_file()
    ]
    routed = {k: v for k, v in env.items() if k not in ("PYTHONHOME", "CONDA_PREFIX")}
    routed.update(
        PATH=os.pathsep.join([own, *path]),
        VIRTUAL_ENV=str(venv),
        UV_PROJECT_ENVIRONMENT=str(venv),
    )
    return routed
