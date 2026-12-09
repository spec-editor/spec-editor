"""Update the installed spec-editor to the version the release check found.

One path serves ``spec-editor update`` and the web update. Only the spec-editor
package is asked for, in the environment it is installed in. The new version is
imported by a separate process before it counts; otherwise the previous one is
kept or restored.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

from packaging.version import InvalidVersion, Version

import src
from src.config.project_registry import registry_home
from src.services.release_check import read_release_status
from src.tracing import implements, implements_module

implements_module("COM-2853")

PACKAGE = "spec-editor"
STEP_TIMEOUT_S = 900.0
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
#: Run by a new process: the version the freshly installed package reports.
_VERIFY_CODE = "import src, src.main; print(src.__version__)"


@dataclass(frozen=True)
class Install:
    """How spec-editor is installed.

    ``kind`` is "pip", "uv", "pipx", "uv-tool", "repository" or "unknown".
    """

    kind: str
    location: Path  # the environment an update writes into
    python: str = sys.executable
    root: Path | None = None  # the working tree of a repository install
    editable: bool = True


@dataclass(frozen=True)
class UpdateResult:
    status: str  # "updated", "current", "refused" or "failed"
    message: str
    output: str = ""
    commands: tuple[str, ...] = ()


def detect_install() -> Install:
    """The kind of the running installation, as recorded by its installer."""
    prefix = Path(sys.prefix)
    direct: dict = {}
    installer = ""
    with contextlib.suppress(PackageNotFoundError, ValueError):
        dist = distribution(PACKAGE)
        installer = (dist.read_text("INSTALLER") or "").strip()
        direct = json.loads(dist.read_text("direct_url.json") or "{}")
    checkout = Path(src.__file__).resolve().parents[1]
    if (checkout / ".git").exists() and (checkout / "pyproject.toml").is_file():
        return Install("repository", prefix, root=checkout)
    if "dir_info" in direct:
        root = Path(url2pathname(urlparse(direct["url"]).path))
        if (root / ".git").exists():
            editable = bool(direct["dir_info"].get("editable"))
            return Install("repository", prefix, root=root, editable=editable)
    if direct:  # a direct URL: neither the index nor a working tree to move
        return Install("unknown", prefix)
    if (prefix / "pipx_metadata.json").is_file():
        return Install("pipx", prefix)
    if (prefix / "uv-receipt.toml").is_file():
        return Install("uv-tool", prefix)
    return Install(installer if installer in ("pip", "uv") else "unknown", prefix)


def in_container() -> bool:
    return (
        Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or bool(os.environ.get("container"))  # noqa: SIM112 -- podman, systemd
        or bool(os.environ.get("KUBERNETES_SERVICE_HOST"))
    )


def manual_commands(install: Install, version: str) -> tuple[str, ...]:
    """The commands a user runs to make the same update by hand."""
    exact = f"{PACKAGE}=={version}"
    if install.kind == "repository":
        git = ["git", "-C", str(install.root)]
        steps = [
            [*git, "fetch", "--tags"],
            [*git, "merge", "--ff-only", f"v{version}"],
            _install_command(install, *_tree_target(install)),
        ]
    elif install.kind == "pipx":
        steps = [["pipx", "runpip", install.location.name, "install", exact]]
    elif install.kind == "uv-tool":
        steps = [["uv", "tool", "install", "--force", exact]]
    else:
        steps = [_install_command(install, exact)]
    return tuple(shlex.join(step) for step in steps)


def update_blocker(install: Install, project_path: str | Path | None) -> str | None:
    """Why a self-update cannot work here, else None."""
    if in_container():
        return "Spec Editor runs in a container; update its image."
    if install.kind == "unknown":
        return "the way Spec Editor was installed is not recognised."
    targets = [install.location]
    if install.root is not None:
        targets += [install.root, install.root / ".git"]
    for target in targets:
        if not os.access(target, os.W_OK):
            return f"no write access to {target}."
    if project_path is not None:
        for host in server_hosts(Path(project_path)):
            if host not in LOCAL_HOSTS:
                return f"a server of this project is bound to {host}, not localhost."
    return None


def server_hosts(project: Path) -> list[str]:
    """The ``--host`` of every running MCP server of ``project`` that names one."""
    hosts = []
    for kind, proc in project_servers(project):
        if kind != "mcp":
            continue
        with contextlib.suppress(Exception):
            args = proc.cmdline()
            for i, arg in enumerate(args):
                if arg == "--host":
                    hosts += args[i + 1 : i + 2]
                elif arg.startswith("--host="):
                    hosts.append(arg.partition("=")[2])
    return hosts


def project_servers(project: Path) -> list[tuple[str, Any]]:
    """``(kind, psutil process)`` of the running servers of ``project``."""
    try:
        from src.cli.commands_updown import _discover

        return [(kind, proc) for kind, proc, _ in _discover(project)]
    except Exception:  # noqa: BLE001 -- processes that cannot be listed
        return []


@implements("COM-2853.apply_update")
def apply_update(
    version: str,
    *,
    project_path: str | Path | None = None,
    install: Install | None = None,
) -> UpdateResult:
    """Move the installation to ``version``, the one the release check found."""
    status = read_release_status(project_path)
    if not status.newer or version != status.newer:
        return UpdateResult(
            "refused", f"{version} is not the newer version the release check found."
        )
    install = install or detect_install()
    commands = manual_commands(install, version)
    reason = update_blocker(install, project_path)
    if reason:
        return UpdateResult("refused", f"Cannot update: {reason}", commands=commands)
    with _single_update() as alone:
        if not alone:
            return UpdateResult("refused", "Another update is already running.")
        log: list[str] = []
        if install.kind == "repository":
            return _update_tree(install, version, status.installed, commands, log)
        return _update_package(install, version, status.installed, commands, log)


def _update_package(
    install: Install,
    version: str,
    previous: str,
    commands: tuple[str, ...],
    log: list[str],
) -> UpdateResult:
    installed = _run(_install_command(install, f"{PACKAGE}=={version}"), log)
    if installed and _reports(install, version, log):
        return _updated(version, log)
    # A failed install usually changes nothing: reinstall only what no longer works.
    kept = _reports(install, previous, log) or (
        _run(_install_command(install, f"{PACKAGE}=={previous}"), log)
        and _reports(install, previous, log)
    )
    return _failed(version, previous, kept, commands, log)


def _update_tree(
    install: Install,
    version: str,
    previous: str,
    commands: tuple[str, ...],
    log: list[str],
) -> UpdateResult:
    git = ["git", "-C", str(install.root)]
    changes: list[str] = []
    if not _run([*git, "status", "--porcelain"], changes):
        log += changes
        return _failed(version, previous, True, commands, log)
    if changes[-1].partition("\n")[2].strip():
        return UpdateResult(
            "refused",
            f"{install.root} has local changes; commit or stash them, then run:",
            output=changes[-1],
            commands=commands,
        )
    head: list[str] = []
    if not (
        _run([*git, "rev-parse", "HEAD"], head)
        and _run([*git, "fetch", "--tags"], log)
        and _run([*git, "merge", "--ff-only", f"refs/tags/v{version}"], log)
    ):
        return _failed(version, previous, True, commands, log)
    commit = head[0].strip().splitlines()[-1]
    reinstall = _install_command(install, *_tree_target(install))
    if _run(reinstall, log) and _reports(install, version, log):
        return _updated(version, log)
    restored = (
        _run([*git, "reset", "--keep", commit], log)
        and _run(reinstall, log)
        and _reports(install, previous, log)
    )
    return _failed(version, previous, restored, commands, log)


def _updated(version: str, log: list[str]) -> UpdateResult:
    return UpdateResult(
        "updated", f"spec-editor is now {version}.", output="\n".join(log)
    )


def _failed(
    version: str,
    previous: str,
    kept: bool,
    commands: tuple[str, ...],
    log: list[str],
) -> UpdateResult:
    state = (
        f"spec-editor {previous} stays installed."
        if kept
        else f"spec-editor {previous} could not be restored; reinstall it by hand."
    )
    return UpdateResult(
        "failed",
        f"The update to {version} failed. {state}",
        output="\n".join(log),
        commands=commands,
    )


def _tree_target(install: Install) -> list[str]:
    root = str(install.root)
    return ["-e", root] if install.editable else [root]


def _install_command(install: Install, *target: str) -> list[str]:
    """Install ``target`` into the environment of ``install.python``."""
    no_pip = install.python == sys.executable and not importlib.util.find_spec("pip")
    if install.kind in ("uv", "uv-tool") or no_pip:
        uv = shutil.which("uv") or "uv"
        fresh = ["--refresh-package", PACKAGE]
        return [uv, "pip", "install", "--python", install.python, *fresh, *target]
    pip = [install.python, "-m", "pip", "install", "--disable-pip-version-check"]
    return [*pip, *target]


def _reports(install: Install, version: str, log: list[str]) -> bool:
    """True when a new process imports the package and it reports ``version``."""
    output: list[str] = []
    ok = _run([install.python, "-P", "-c", _VERIFY_CODE], output)
    log += output
    if not ok:
        return False
    try:
        return Version(output[-1].strip().splitlines()[-1]) == Version(version)
    except (InvalidVersion, IndexError):
        return False


def _run(command: list[str], log: list[str]) -> bool:
    """Run one step outside any project folder; append its command and output."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    try:
        with tempfile.TemporaryDirectory() as cwd:
            done = subprocess.run(  # noqa: S603 — our own argv
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=STEP_TIMEOUT_S,
                check=False,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        log.append(f"$ {shlex.join(command)}\n{exc}")
        return False
    log.append(f"$ {shlex.join(command)}\n{done.stdout}")
    return done.returncode == 0


@contextlib.contextmanager
def _single_update() -> Iterator[bool]:
    """False when another process of this machine is updating right now."""
    path = registry_home() / "self_update.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        if sys.platform != "win32":
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True  # released when the file closes
