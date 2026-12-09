"""CLI: ``spec-editor vscode install|status`` — the VS Code extension."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import click

from src.cli.options import (
    dry_run_option,
    installation_path_option,
    json_output_option,
)
from src.tracing import implements_module

implements_module("COM-600", "COM-599", "COM-1342", "COM-1343")


EXTENSION_ID = "spec-editor.spec-editor-vscode"
_ROOT = Path(__file__).resolve().parents[2]
_EXT_DIR = _ROOT / "packages" / "vscode-extension"
_MANUAL = "install the .vsix from the VS Code Extensions view (… > Install from VSIX…)"


def _code_args(extensions_dir: str | None) -> list[str]:
    return ["code", *(["--extensions-dir", extensions_dir] if extensions_dir else [])]


def installed_version(extensions_dir: str | None = None) -> str | None:
    """Version of the installed spec-editor extension, or None."""
    out = subprocess.run(
        [*_code_args(extensions_dir), "--list-extensions", "--show-versions"],
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    m = re.search(rf"^{re.escape(EXTENSION_ID)}@(\S+)$", out, re.M | re.I)
    return m.group(1) if m else None


def _vsix_version(path: Path) -> str | None:
    m = re.search(r"-(\d+\.\d+\.\d+\S*?)\.vsix$", path.name)
    return m.group(1) if m else None


def _normalize_release(version: str | None) -> str:
    """Normalize numeric versions so 2.0.0 and 2.0 compare equal."""
    if not version:
        return ""
    normalized = version.strip()
    if re.fullmatch(r"\d+(\.\d+)*", normalized):
        while normalized.endswith(".0"):
            normalized = normalized[:-2]
    return normalized


def _vsix_search_dirs() -> list[Path]:
    """Return deduplicated directories that may contain packaged .vsix files."""
    candidates = [
        _ROOT,
        _EXT_DIR,
        _ROOT / "dist",
        Path(sys.prefix) / "share" / "spec-editor",
    ]
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "spec-editor")
    seen: set[Path] = set()
    unique: list[Path] = []
    for candidate in candidates:
        resolved = candidate.resolve() if candidate.exists() else candidate
        if resolved not in seen:
            seen.add(resolved)
            unique.append(candidate)
    return unique


def _find_vsix() -> Path | None:
    from src import __version__

    found = sorted(
        p for d in _vsix_search_dirs() if d.is_dir() for p in d.glob("*.vsix")
    )
    release = _normalize_release(__version__)
    exact = [p for p in found if _normalize_release(_vsix_version(p)) == release]
    matches = exact or found[-1:]
    return matches[0] if matches else None


def install_vsix_file(
    path: Path, extensions_dir: str | None = None, dry_run: bool = False
) -> tuple[str, str | None]:
    """Install or upgrade ``path`` in VS Code; return ``(status, detail)``."""
    target = _vsix_version(path)
    current = installed_version(extensions_dir)
    if current and target and _normalize_release(current) == _normalize_release(target):
        return ("already_installed", current)
    cmd = [*_code_args(extensions_dir), "--install-extension", str(path)]
    if current:
        cmd.append("--force")
    if dry_run:
        return ("dry_run", " ".join(cmd))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        raise click.ClickException(
            f"code failed: {res.stderr.strip()}; manual path: {_MANUAL}"
        )
    return ("installed", installed_version(extensions_dir) or target)


@click.group(name="vscode")
def vscode_group() -> None:
    """Manage the spec-editor VS Code extension."""


@vscode_group.command(name="install")
@click.option(
    "--vsix", type=click.Path(exists=True, dir_okay=False), help="Install this .vsix"
)
@click.option("--build", is_flag=True, help="Build the .vsix first (dev checkout only)")
@click.option("--extensions-dir", help="Extensions directory passed to `code`")
@dry_run_option
@json_output_option
@installation_path_option
def vscode_install_cmd(
    vsix: str | None, build: bool, extensions_dir: str | None, dry_run: bool
) -> None:
    """Install the extension .vsix into VS Code."""
    if shutil.which("code") is None:
        raise click.ClickException(f"`code` not found on PATH; manual path: {_MANUAL}")
    if build:
        if not (_EXT_DIR / "package.json").is_file() or not (_ROOT / ".git").exists():
            raise click.ClickException("--build works only in a dev checkout")
        if not dry_run:
            subprocess.run(["npm", "run", "build"], cwd=_EXT_DIR, check=True)
            subprocess.run(
                ["npx", "vsce", "package", "--no-dependencies"],
                cwd=_EXT_DIR,
                check=True,
            )
    path = Path(vsix) if vsix else _find_vsix()
    if path is None:
        raise click.ClickException(f"no .vsix found; manual path: {_MANUAL}")
    if build and not vsix:
        path = max(
            _EXT_DIR.glob("*.vsix"), key=lambda p: p.stat().st_mtime, default=path
        )
    status, detail = install_vsix_file(
        path, extensions_dir=extensions_dir, dry_run=dry_run
    )
    if status == "already_installed":
        click.echo(f"spec-editor extension {detail} already installed; nothing to do")
        return
    if status == "dry_run":
        click.echo(f"would run: {detail}")
        return
    click.echo(f"Installed spec-editor extension {detail}")


@vscode_group.command(name="status")
@click.option("--extensions-dir", help="Extensions directory passed to `code`")
@json_output_option
@installation_path_option
def vscode_status_cmd(extensions_dir: str | None) -> None:
    """Show the installed extension version."""
    if shutil.which("code") is None:
        raise click.ClickException("`code` not found on PATH")
    v = installed_version(extensions_dir)
    click.echo(
        f"spec-editor extension: {v}" if v else "spec-editor extension: not installed"
    )
