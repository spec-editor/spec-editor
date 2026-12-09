"""Deterministic part of the manager policy as a versioned artifact.

Versions live in ``manager_policy/versions/<n>.json`` (the files
COM-351.simulate_day reads); which one is active and which are rejected is
kept in ``manager_policy/state.json``. No operation calls a model.


"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-412")


ORIGINS = ("operator", "reflection")
ACTIVE = "active"
CANDIDATE = "candidate"
REJECTED = "rejected"


class PolicyVersionError(ValueError):
    """Unknown version or invalid origin."""


def _root(project_path: str | Path) -> Path:
    return Path(project_path) / "manager_policy"


def _versions_dir(project_path: str | Path) -> Path:
    return _root(project_path) / "versions"


def _numbers(project_path: str | Path) -> list[int]:
    d = _versions_dir(project_path)
    if not d.is_dir():
        return []
    return sorted(int(p.stem) for p in d.glob("*.json") if p.stem.isdigit())


def read_state(project_path: str | Path) -> dict[str, Any]:
    path = _root(project_path) / "state.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def write_state(project_path: str | Path, state: dict[str, Any]) -> None:
    _root(project_path).mkdir(parents=True, exist_ok=True)
    (_root(project_path) / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


@implements("COM-412")
def get_active(project_path: str | Path) -> int | None:
    """Number of the active version; the first version is active until one is activated."""
    active = read_state(project_path).get("active")
    if active is not None:
        return int(active)
    numbers = _numbers(project_path)
    return numbers[0] if numbers else None


@implements("COM-412")
def create_candidate(
    project_path: str | Path, rules: list[dict[str, Any]], origin: str
) -> int:
    """Store ``rules`` as a new immutable version with the next number.

    Never changes the active version (the very first version becomes the
    baseline active one only because there is nothing active yet).


    """
    if origin not in ORIGINS:
        raise PolicyVersionError(f"origin must be one of {ORIGINS}, got {origin!r}")
    d = _versions_dir(project_path)
    d.mkdir(parents=True, exist_ok=True)
    numbers = _numbers(project_path)
    number = (numbers[-1] if numbers else 0) + 1
    record = {"number": number, "origin": origin, "rules": list(rules)}
    # "x": an existing version file is never overwritten.
    with open(d / f"{number}.json", "x", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    return number


@implements("COM-412")
def read_version(project_path: str | Path, version: int) -> dict[str, Any]:
    """Return the version's rules, number, origin and status."""
    path = _versions_dir(project_path) / f"{version}.json"
    if not path.is_file():
        raise PolicyVersionError(f"policy version {version} does not exist")
    record = json.loads(path.read_text(encoding="utf-8"))
    if version == get_active(project_path):
        status = ACTIVE
    elif version in read_state(project_path).get("rejected", []):
        status = REJECTED
    else:
        status = CANDIDATE
    return {
        "number": version,
        "origin": record.get("origin"),
        "rules": list(record.get("rules", [])),
        "status": status,
    }


@implements("COM-412")
def diff_versions(project_path: str | Path, a: int, b: int) -> dict[str, list[str]]:
    """Rule ids added, removed and changed going from version ``a`` to ``b``."""
    old = {r.get("id"): r for r in read_version(project_path, a)["rules"]}
    new = {r.get("id"): r for r in read_version(project_path, b)["rules"]}
    return {
        "added": sorted(k for k in new if k not in old),
        "removed": sorted(k for k in old if k not in new),
        "changed": sorted(k for k in new if k in old and new[k] != old[k]),
    }
