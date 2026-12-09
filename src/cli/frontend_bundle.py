"""Locate the built frontend that ``spec-editor ui`` serves."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import click

from src.tracing import implements, implements_module

implements_module("COM-1340", "COM-1341")


ENV_VAR = "SPEC_EDITOR_FRONTEND_DIR"

# Shipped inside the wheel (copied there by the release build from the
# frontend's static export), or present in a repository checkout.
_PACKAGED = Path(__file__).resolve().parent.parent / "ui" / "frontend_dist"
_CHECKOUT = Path(__file__).resolve().parents[2] / "packages" / "frontend" / "out"


def locate_frontend_bundle() -> Path | None:
    """First directory holding an ``index.html``: env override, wheel, checkout."""
    override = os.environ.get(ENV_VAR)
    candidates = [Path(override)] if override else []
    candidates += [_PACKAGED, _CHECKOUT]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


@implements("COM-1340", "COM-1341")
def _development_checkout() -> bool:
    """Require Git metadata and frontend sources before running npm."""
    frontend = _CHECKOUT.parent
    return (frontend.parent.parent / ".git").exists() and (
        frontend / "package.json"
    ).is_file()


def _checkout_revision(frontend: Path) -> str | None:
    """REQ-218: a pinned source tree names its own promoted snapshot."""
    marker = frontend.parent.parent / ".blue-revision.json"
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        revision = data.get("revision") if isinstance(data, dict) else None
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("missing revision")
        return revision
    except (OSError, ValueError) as exc:
        raise click.ClickException(
            f"Could not read frontend source revision: {exc}"
        ) from exc


def _export_revision(bundle: Path) -> str | None:
    """Read the build ID embedded by Next in its exported page."""
    match = re.search(
        r'"buildId"\s*:\s*"([^"]+)"',
        (bundle / "index.html").read_text(encoding="utf-8"),
    )
    return match.group(1) if match else None


def _run_export(frontend: Path) -> None:
    env = dict(os.environ)
    revision = _checkout_revision(frontend)
    if revision:
        env["SPEC_NEXT_BUILD_ID"] = revision
    try:
        # Revision snapshots exclude node_modules. Install their locked build
        # dependencies before exporting; the frontend links Playwright from e2e.
        if (frontend / "package-lock.json").is_file() and not (
            frontend / "node_modules"
        ).is_dir():
            e2e = frontend.parent / "e2e"
            # e2e links e2e-kit, whose prepare step compiles it with its own
            # dev dependencies, so install those first.
            kit = frontend.parent / "e2e-kit"
            if (kit / "package-lock.json").is_file() and not (
                kit / "node_modules"
            ).is_dir():
                subprocess.run(["npm", "ci"], cwd=kit, check=True, env=env)
            if (e2e / "package-lock.json").is_file() and not (
                e2e / "node_modules"
            ).is_dir():
                subprocess.run(["npm", "ci"], cwd=e2e, check=True, env=env)
            subprocess.run(["npm", "ci"], cwd=frontend, check=True, env=env)
        subprocess.run(["npm", "run", "export"], cwd=frontend, check=True, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise click.ClickException(
            f"Could not build the frontend bundle: {exc}"
        ) from exc


@contextmanager
def _export_lock(frontend: Path) -> Iterator[None]:
    """One export of the checkout at a time: two projects' ``spec-editor ui``
    starting together must not both rewrite ``out/`` (COM-2056)."""
    with open(frontend / ".export.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@implements("COM-1341")
def build_checkout_bundle() -> Path | None:
    """Export the checkout's frontend when it has sources but no ``index.html`` yet."""
    frontend = _CHECKOUT.parent
    if not _development_checkout() or shutil.which("npm") is None:
        return None
    with _export_lock(frontend):
        if not (_CHECKOUT / "index.html").is_file():
            _run_export(frontend)
    return _CHECKOUT if (_CHECKOUT / "index.html").is_file() else None


def _bundle_stale(bundle: Path, frontend: Path, revision: str | None) -> bool:
    sources = list((frontend / "src").rglob("*")) + list(
        (frontend / "public").rglob("*")
    )
    sources += [
        frontend / name
        for name in (
            "package.json",
            "package-lock.json",
            "next.config.js",
            "tsconfig.json",
        )
    ]
    built = (bundle / "index.html").stat().st_mtime
    wrong_revision = revision is not None and _export_revision(bundle) != revision
    return wrong_revision or any(
        f.stat().st_mtime > built for f in sources if f.is_file()
    )


@implements("COM-1340", "COM-1341", "REQ-218")
def ensure_fresh_bundle(bundle: Path) -> None:
    """Rebuild development exports; warn and serve an existing bundle on failure."""
    if bundle.resolve() != _CHECKOUT.resolve() or not _development_checkout():
        return
    frontend = _CHECKOUT.parent
    try:
        revision = _checkout_revision(frontend)
        if not _bundle_stale(bundle, frontend, revision):
            return
        if shutil.which("npm") is None:
            raise click.ClickException("Frontend bundle is stale; npm is unavailable.")
        with _export_lock(frontend):
            # Another process may have exported while this one waited for the lock.
            if not _bundle_stale(bundle, frontend, revision):
                return
            built = (bundle / "index.html").stat().st_mtime
            _run_export(frontend)
        if (
            not (bundle / "index.html").is_file()
            or (bundle / "index.html").stat().st_mtime <= built
        ):
            raise click.ClickException("Frontend export did not refresh index.html.")
        if revision is not None and _export_revision(bundle) != revision:
            raise click.ClickException(
                f"Frontend export does not name source revision {revision}."
            )
    except (click.ClickException, OSError) as exc:
        if not (bundle / "index.html").is_file():
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Warning: {exc} Serving the existing frontend bundle.", err=True)
