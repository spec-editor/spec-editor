"""The shared settings model: value and origin of each setting, validated writes.






One model behind the CLI Settings configurator and the web System screen.
:func:`read_setting_origin` reports a setting's current value and where it
comes from (``default``, ``local.yaml`` or ``runtime``); :func:`apply_setting`
validates a change, writes it to ``local.yaml``, journals it and names the
process that must restart for it to take effect. A refused change names the
reason and leaves ``local.yaml`` unchanged.
"""

from __future__ import annotations

import os
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.config.layered_settings import (
    read_project_settings,
    write_project_settings,
)
from src.tracing import implements_module

implements_module(
    "COM-2552",
    "COM-2552.read_setting_origin",
    "COM-2552.apply_setting",
    "COM-3111",
    "REQ-158",
)


DEFAULT = "default"
LOCAL = "local.yaml"
RUNTIME = "runtime"

GATE_MODES = ("blocking", "advisory", "off")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
#: Roles listed for model, effort and slots even when local.yaml names none
#: (``roles.<role>.llm`` and ``delivery.workers.<role>.count`` share the names).
ROLES = (
    "coding",
    "analyst",
    "analyst-validator",
    "analysis-coordinator",
    "delivery-coordinator",
    "judge",
    "tester",
    "devops",
    "refactor",
    "reengineer",
)
#: Gates listed for their mode even when local.yaml names none.
GATES = (
    "analysis_input",
    "analysis_coverage",
    "analysis_evidence",
    "coder_done",
    "server_release_check",
)
#: Providers listed for accounts and MCP setup (``account setup --provider``).
PROVIDERS = (
    "claude-code",
    "codex",
    "chatgpt-subscription",
    "gemini-subscription",
    "litellm",
    "ollama",
)
#: Display order of the groups of the Settings sub-menu.
GROUPS = (
    "ports",
    "models",
    "slots",
    "promotion",
    "gates",
    "storage",
    "accounts",
    "mcp",
)
ARCHIVE_RETENTION_MONTHS_SETTING = "journal.archive.retention_months"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class SettingRefusedError(ValueError):
    """A change was refused; the message is the reason, ``local.yaml`` is unchanged."""


@dataclass(frozen=True)
class SettingSpec:
    """One setting: its dotted ``local.yaml`` path, default, validator, restart process."""

    path: str
    group: str
    default: Any
    validate: Callable[[Any], Any]
    restart: str = ""  # process that applies the value only after a restart
    env: str = ""  # environment variable that overrides the file (origin runtime)


def _port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise SettingRefusedError(f"{value!r} is not a port number") from None
    if not 1 <= port <= 65535:
        raise SettingRefusedError(f"port {port} is outside 1-65535")
    return port


def _port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SettingRefusedError(f"port {port} is already in use")


def _positive_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SettingRefusedError(f"{value!r} is not a number") from None
    if number <= 0:
        raise SettingRefusedError("the value must be positive")
    return number


def _slots(value: Any) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise SettingRefusedError(f"{value!r} is not a whole number") from None
    if count < 0:
        raise SettingRefusedError("slots cannot be negative")
    return count


def _one_of(allowed: tuple[str, ...]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if str(value) not in allowed:
            raise SettingRefusedError(f"{value!r} is not one of: {', '.join(allowed)}")
        return str(value)

    return check


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SettingRefusedError("the value must be a non-empty string")
    return value.strip()


def _optional_positive_int(value: Any) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise SettingRefusedError(f"{value!r} is not a whole number of months")
    try:
        months = int(value)
    except (TypeError, ValueError):
        raise SettingRefusedError(
            f"{value!r} is not a whole number of months"
        ) from None
    if months < 1:
        raise SettingRefusedError("retention months must be at least 1")
    return months


_FIXED = {
    s.path: s
    for s in (
        SettingSpec("server.port", "ports", 3080, _port, "ui", "SPEC_EDITOR_UI_PORT"),
        SettingSpec("mcp.port", "ports", 8001, _port, "mcp", "SPEC_EDITOR_MCP_PORT"),
        SettingSpec(
            "delivery.blue_promotion.min_interval_minutes",
            "promotion",
            10.0,
            _positive_number,
        ),
        SettingSpec(
            ARCHIVE_RETENTION_MONTHS_SETTING,
            "storage",
            None,
            _optional_positive_int,
        ),
    )
}

#: Per-role / per-name settings: ``prefix.<name>.suffix`` with a shared spec.
_PATTERNS: tuple[tuple[re.Pattern[str], SettingSpec], ...] = (
    (
        re.compile(r"^roles\.([^.]+)\.llm\.model$"),
        SettingSpec("roles.{}.llm.model", "models", None, _name),
    ),
    (
        re.compile(r"^roles\.([^.]+)\.llm\.effort$"),
        SettingSpec("roles.{}.llm.effort", "models", None, _one_of(EFFORTS)),
    ),
    (
        re.compile(r"^delivery\.workers\.([^.]+)\.count$"),
        SettingSpec("delivery.workers.{}.count", "slots", None, _slots),
    ),
    (
        re.compile(r"^gates\.([^.]+)\.mode$"),
        SettingSpec("gates.{}.mode", "gates", "blocking", _one_of(GATE_MODES)),
    ),
)


def spec_for(path: str) -> SettingSpec:
    """The spec of a dotted setting path; unknown settings are refused."""
    if path in _FIXED:
        return _FIXED[path]
    for pattern, spec in _PATTERNS:
        m = pattern.match(path)
        if m:
            if not _NAME.match(m.group(1)):
                break
            return SettingSpec(
                path, spec.group, spec.default, spec.validate, spec.restart, spec.env
            )
    raise SettingRefusedError(f"unknown setting {path!r}")


def _dig(data: dict[str, Any], path: str) -> Any:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def read_setting_origin(
    project_path: str | Path,
    path: str,
    *,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Current value of a setting and its origin: default, local.yaml or runtime."""
    spec = spec_for(path)
    environ = os.environ if env is None else env
    if spec.env and spec.env in environ:
        return {"path": path, "value": environ[spec.env], "origin": RUNTIME}
    value = _dig(read_project_settings(project_path), path)
    if value is not None:
        return {"path": path, "value": value, "origin": LOCAL}
    return {"path": path, "value": spec.default, "origin": DEFAULT}


def _leaf_paths(node: Any, prefix: str = "") -> list[str]:
    if not isinstance(node, dict):
        return [prefix] if prefix else []
    return [
        p for k, v in node.items() for p in _leaf_paths(v, f"{prefix}.{k}".lstrip("."))
    ]


def list_settings(
    project_path: str | Path, group: str | None = None
) -> list[dict[str, Any]]:
    """Value and origin of every fixed setting, model, effort and slots per role,
    the mode of every gate, and every known setting present in local.yaml;
    ordered by :data:`GROUPS`."""
    paths = list(_FIXED)
    paths += [f"roles.{r}.llm.{k}" for k in ("model", "effort") for r in ROLES]
    paths += [f"delivery.workers.{r}.count" for r in ROLES]
    paths += [f"gates.{g}.mode" for g in GATES]
    for leaf in _leaf_paths(read_project_settings(project_path)):
        try:
            spec_for(leaf)
        except SettingRefusedError:
            continue
        if leaf not in paths:
            paths.append(leaf)
    rows = [
        {**read_setting_origin(project_path, p), "group": spec_for(p).group}
        for p in paths
    ]
    rows.sort(key=lambda r: GROUPS.index(r["group"]))
    return [r for r in rows if group in (None, r["group"])]


def apply_setting(project_path: str | Path, path: str, value: Any) -> dict[str, Any]:
    """Validate a change, write it to local.yaml, journal it; name the restart.

    Raises :class:`SettingRefusedError` (reason in the message) and leaves
    ``local.yaml`` unchanged when the change is refused.
    """
    spec = spec_for(path)
    checked = spec.validate(value)
    if spec.group == "ports" and checked != _dig(
        read_project_settings(project_path), path
    ):
        _port_free(checked)
    data = read_project_settings(project_path)
    previous = _dig(data, path)
    node = data
    parts = path.split(".")
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    node[parts[-1]] = checked
    write_project_settings(project_path, data)
    _journal(project_path, path, previous, checked)
    return {
        "path": path,
        "value": checked,
        "previous": previous,
        "origin": LOCAL,
        "applied": not spec.restart,
        "restart": spec.restart,
    }


def _journal(project_path: str | Path, path: str, old: Any, new: Any) -> None:
    try:
        from src.journal import get_journal

        writer = get_journal(project_path)
        if writer is not None:
            writer.append("settings/changed", {"path": path, "old": old, "new": new})
    except Exception:  # bookkeeping must never fail a write
        pass


__all__ = [
    "ARCHIVE_RETENTION_MONTHS_SETTING",
    "GATES",
    "GROUPS",
    "PROVIDERS",
    "ROLES",
    "SettingRefusedError",
    "SettingSpec",
    "apply_setting",
    "list_settings",
    "read_setting_origin",
    "spec_for",
]
