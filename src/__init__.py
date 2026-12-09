"""Spec Editor — automated requirements engineering system with AI agents."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path as _Path

try:
    __version__ = _pkg_version("spec-editor")
except PackageNotFoundError:
    # Source checkout without an installed distribution: fall back to the VERSION file.
    try:
        __version__ = (
            (_Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
        )
    except OSError:
        __version__ = "0.0.0"

from src.legacy_db import install as _install_legacy_guard

_install_legacy_guard()
