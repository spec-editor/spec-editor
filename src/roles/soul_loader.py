"""SOUL loader — the canonical location of a role's identity file and its
at-run-start lookup.



Per COM-054, every role has exactly one SOUL file: the human-edited
description of its character, priorities and work style, substituted into
the role's prompt at run start separately from its MEMORY snapshot. The
canonical location is ``roles/<role>/SOUL.md`` under a search root — by
default the shipped catalog (:func:`default_soul_roots`, ``data/roles/``),
matching the ``data/skills/<skill-id>/SKILL.md`` layout the skills catalog
already uses.

:func:`find_soul_file` resolves this lookup strictly: it raises
:class:`SoulNotFoundError` when no root has a SOUL file for the role, and
:class:`SoulAmbiguousError` when more than one candidate exists (across
roots, or a stray case-variant such as ``Soul.md`` next to ``SOUL.md`` in
the same directory) — a run must never start with a role's identity
missing or picked ambiguously.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from src.config._data_path import data_path
from src.tracing import implements, implements_module

implements_module("COM-054")


__all__ = [
    "SoulAccessError",
    "SOUL_FILENAME",
    "SoulAmbiguousError",
    "SoulFile",
    "SoulNotFoundError",
    "default_soul_roots",
    "find_soul_file",
    "load_soul",
    "load_souls",
]

#: The file name a role's directory must contain to be loadable, matched
#: case-insensitively so a stray case-variant copy is caught as ambiguous
#: rather than silently ignored.
SOUL_FILENAME = "SOUL.md"


@implements("COM-054")
class SoulAccessError(Exception):
    """A role's SOUL identity file could not be read.

    Base of :class:`SoulNotFoundError` and :class:`SoulAmbiguousError`, the
    run-start SOUL lookup's two failure modes (COM-054). The skills-memory
    plugin re-exports this very class, so one ``except`` covers both.


    """


class SoulNotFoundError(SoulAccessError):
    """No SOUL file exists for a role at any configured root."""


class SoulAmbiguousError(SoulAccessError):
    """More than one SOUL file was found for a role."""


@dataclass(frozen=True)
class SoulFile:
    """One resolved SOUL file: the role it belongs to, its path and text."""

    role: str
    path: Path
    text: str


def default_soul_roots() -> tuple[Path, ...]:
    """The shipped roles catalog root — ``data/roles``."""
    return (data_path("roles"),)


def find_soul_file(role: str, roots: Sequence[Path] | None = None) -> Path:
    """Resolve the one SOUL file for ``role`` across ``roots``.

    ``roots`` defaults to :func:`default_soul_roots`. Raises
    :class:`SoulNotFoundError` if no root has a ``<root>/<role>/`` directory
    with a SOUL file, or :class:`SoulAmbiguousError` if more than one
    candidate is found.
    """
    search_roots = tuple(roots) if roots is not None else default_soul_roots()
    candidates: list[Path] = []
    for root in search_roots:
        role_dir = root / role
        if not role_dir.is_dir():
            continue
        candidates.extend(
            entry
            for entry in sorted(role_dir.iterdir())
            if entry.is_file() and entry.name.lower() == SOUL_FILENAME.lower()
        )

    if not candidates:
        expected = ", ".join(str(root / role / SOUL_FILENAME) for root in search_roots)
        raise SoulNotFoundError(
            f"no SOUL file for role {role!r}; expected one of: {expected}"
        )
    if len(candidates) > 1:
        found = ", ".join(str(path) for path in candidates)
        raise SoulAmbiguousError(
            f"multiple SOUL files found for role {role!r}: {found} — exactly one is required"
        )
    return candidates[0]


def load_soul(role: str, roots: Sequence[Path] | None = None) -> SoulFile:
    """Read the one SOUL file for ``role``; see :func:`find_soul_file`."""
    path = find_soul_file(role, roots)
    return SoulFile(role=role, path=path, text=path.read_text(encoding="utf-8"))


def load_souls(
    roles: Sequence[str], roots: Sequence[Path] | None = None
) -> dict[str, SoulFile]:
    """Load every role's SOUL at run start.

    Collects every role that has no SOUL file or more than one, and raises
    a single :class:`SoulAccessError` naming all of them, rather than
    stopping at the first — a run must see every identity problem at once,
    not one per retry.
    """
    loaded: dict[str, SoulFile] = {}
    problems: list[str] = []
    for role in roles:
        try:
            loaded[role] = load_soul(role, roots)
        except SoulAccessError as exc:
            problems.append(str(exc))
    if problems:
        raise SoulAccessError("; ".join(problems))
    return loaded
