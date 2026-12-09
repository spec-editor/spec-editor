"""Time placeholders ``{{now}}`` / ``{{today}}`` substituted on write."""

from __future__ import annotations

import re
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from src.tracing import implements, implements_module

implements_module("REQ-198", "REQ-199")


_PLACEHOLDER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")


def project_zone(project_path: str | Path | None) -> tzinfo:
    """The ``timezone`` of ``<project>/project.yaml`` (IANA name); UTC when unset."""
    if project_path:
        manifest = Path(project_path) / "project.yaml"
        if manifest.exists():
            data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
            name = data.get("timezone")
            if name:
                return ZoneInfo(str(name))
    return UTC


@implements("REQ-198", "REQ-199")
def substitute_time_placeholders(
    title: str,
    content: str,
    zone: tzinfo = UTC,
    now: datetime | None = None,
) -> tuple[str, str, list[dict], list[str]]:
    """Replace ``{{now}}`` and ``{{today}}`` in title and content.

    Returns ``(title, content, substitutions, unknown)``. ``{{now}}`` becomes
    ``YYYY-MM-DD HH:MM <zone>``, ``{{today}}`` ``YYYY-MM-DD``, both in ``zone``.
    Any other ``{{...}}`` is left untouched and listed in ``unknown``.



    """
    local = (now or datetime.now(UTC)).astimezone(zone)
    values = {
        "now": local.strftime("%Y-%m-%d %H:%M ") + (local.tzname() or "UTC"),
        "today": local.strftime("%Y-%m-%d"),
    }
    substitutions: list[dict] = []
    unknown: list[str] = []

    def _replace(match: re.Match) -> str:
        name = match.group(1)
        if name in values:
            substitutions.append({"placeholder": match.group(0), "value": values[name]})
            return values[name]
        unknown.append(match.group(0))
        return match.group(0)

    return (
        _PLACEHOLDER.sub(_replace, title or ""),
        _PLACEHOLDER.sub(_replace, content or ""),
        substitutions,
        unknown,
    )
