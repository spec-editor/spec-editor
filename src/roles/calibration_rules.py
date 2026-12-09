"""Versioned calibration-hint rule set for the analyst prompt.




The rule set lives in ``data/calibration_rules.yaml``; rule texts are never
duplicated in code. Every change (and every rollback, as a separate change)
creates a new version, keeps the previous ones, and is logged with its
version, reason and time.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from src.config._data_path import data_path
from src.tracing import implements_module

implements_module("COM-298", "COM-299")


__all__ = ["apply_change", "build_hints_block", "build_analyst_prompt", "rollback"]

ACTIVE = "active"


def default_path() -> Path:
    return data_path("calibration_rules.yaml")


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    data = data or {}
    return {
        "current": int(data.get("current", 0)),
        "versions": list(data.get("versions") or []),
        "log": list(data.get("log") or []),
    }


def _save(path: Path, data: dict[str, Any]) -> None:
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def _rules_of(data: dict[str, Any], version: int) -> list[dict[str, Any]]:
    for v in data["versions"]:
        if v["version"] == version:
            return list(v["rules"])
    return []


def _commit(
    path: Path,
    data: dict[str, Any],
    rules: list[dict[str, Any]],
    entry: dict[str, Any],
    now: datetime,
) -> int:
    version = max((v["version"] for v in data["versions"]), default=0) + 1
    data["versions"].append({"version": version, "rules": rules})
    data["current"] = version
    data["log"].append({"version": version, "at": now.isoformat(), **entry})
    _save(path, data)
    return version


def apply_change(
    rules: Sequence[dict[str, Any]],
    *,
    task_class: str,
    divergence: str,
    now: datetime,
    path: Path | None = None,
) -> int:
    """Publish ``rules`` (``{id, text, status}``) as a new version; return it."""
    path = path or default_path()
    data = _load(path)
    entry = {
        "action": "change",
        "reason": {"task_class": task_class, "divergence": divergence},
    }
    return _commit(path, data, [dict(r) for r in rules], entry, now)


def rollback(
    to_version: int,
    *,
    reason: str,
    now: datetime,
    path: Path | None = None,
) -> int:
    """Roll back to ``to_version`` as a separate, logged change; return the new version."""
    path = path or default_path()
    data = _load(path)
    if not any(v["version"] == to_version for v in data["versions"]):
        raise ValueError(f"unknown rule-set version: {to_version}")
    entry = {"action": "rollback", "rolled_back_to": to_version, "reason": reason}
    return _commit(path, data, _rules_of(data, to_version), entry, now)


def build_hints_block(path: Path | None = None) -> str:
    """The hints block from the current version's active rules; ``""`` if none."""
    data = _load(path or default_path())
    active = [
        r for r in _rules_of(data, data["current"]) if r.get("status", ACTIVE) == ACTIVE
    ]
    if not active:
        return ""
    lines = sorted(f"- {r['text']}" for r in active)
    return "Estimate calibration hints:\n" + "\n".join(lines)


def build_analyst_prompt(base_prompt: str, path: Path | None = None) -> str:
    """``base_prompt`` plus the hints block; unchanged when the set is empty."""
    block = build_hints_block(path)
    return f"{base_prompt}\n\n{block}" if block else base_prompt
