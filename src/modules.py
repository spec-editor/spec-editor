"""Module registry and alternative-implementation choice.




``local.yaml`` ``modules:`` is the single home of every choice of an
alternative implementation: ``modules.<point>: <implementation id>``.
The registry is filled from ``capabilities()`` of every discovered plugin,
which declares ``"points": {<point>: [<implementation id>, ...]}``. The core
names no specific plugin.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from src.tracing import implements, implements_module

implements_module("COM-1022", "COM-1023")


logger = logging.getLogger(__name__)


class ModuleChoiceError(RuntimeError):
    """A chosen implementation is missing or unavailable (stops the start)."""


def _load_local(project_path: str | Path | None) -> dict:
    path = Path(project_path or ".") / "local.yaml"
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


@implements("REQ-010")
def resolve_module_choice(
    point: str, project_path: str | Path | None = None, *, local: dict | None = None
) -> str | None:
    """Return the implementation id chosen for ``point`` (or ``None``).

    Reads only ``modules.<point>``; old per-point keys (``memory.backend``
    etc.) are not read (REQ-010: no backward-compatible config paths).


    """
    data = local if local is not None else _load_local(project_path)
    modules = data.get("modules")
    if isinstance(modules, dict) and modules.get(point) is not None:
        return str(modules[point])
    return None


def list_modules(
    plugins: list | None = None, project_path: str | Path | None = None
) -> dict:
    """Inventory of plugins and alternatives built from ``capabilities()``.

    Returns ``{"plugins": [{name, version, installed, enabled, points}],
    "points": {point: {"available": [ids], "active": id | None}}}``.
    """
    if plugins is None:
        from src.hooks import get_plugins

        plugins = get_plugins()
    local = _load_local(project_path)
    enabled_list = (
        local.get("modules", {}).get("enabled")
        if isinstance(local.get("modules"), dict)
        else None
    )

    out_plugins: list[dict] = []
    points: dict[str, dict] = {}
    for plugin in plugins:
        try:
            caps = plugin.capabilities() or {}
        except Exception:
            logger.warning("capabilities() failed for %r", plugin, exc_info=True)
            continue
        if not caps:
            continue
        declared = caps.get("points") or {}
        name = caps.get("name", type(plugin).__name__)
        out_plugins.append(
            {
                "name": name,
                "version": caps.get("version", ""),
                "installed": True,
                "enabled": enabled_list is None or name in enabled_list,
                "points": sorted(declared),
            }
        )
        for point, impls in declared.items():
            entry = points.setdefault(
                point, {"available": [], "active": None, "providers": {}}
            )
            for impl in impls:
                if impl not in entry["available"]:
                    entry["available"].append(impl)
                    entry["providers"][impl] = {
                        "plugin": name,
                        "version": caps.get("version", ""),
                    }
    for point, entry in points.items():
        entry["active"] = resolve_module_choice(point, local=local)
    return {"plugins": out_plugins, "points": points}


@implements("STE-059")
def default_module_choices(
    project_path: str | Path | None = None, plugins: list | None = None
) -> dict[str, str]:
    """Per point: the active choice, else the first available id (the default)."""
    return {
        point: entry["active"] or entry["available"][0]
        for point, entry in sorted(
            list_modules(plugins, project_path)["points"].items()
        )
        if entry["available"]
    }


@implements("COM-1025")
def modules_table(
    project_path: str | Path | None = None, plugins: list | None = None
) -> list[dict]:
    """Rows of the read-only Modules table: point, implementation, plugin, version."""
    rows: list[dict] = []
    for point, entry in sorted(list_modules(plugins, project_path)["points"].items()):
        impl = entry["active"]
        provider = entry["providers"].get(impl) or {}
        rows.append(
            {
                "point": point,
                "implementation": impl,
                "plugin": provider.get("plugin"),
                "version": provider.get("version"),
            }
        )
    return rows


def validate_module_choices(
    project_path: str | Path | None = None, plugins: list | None = None
) -> None:
    """Fail the start when a chosen implementation is missing/unavailable.

    Only points some plugin declares are checked; the message names the
    point and lists the available implementation ids.
    """
    inventory = list_modules(plugins, project_path)
    for point, entry in inventory["points"].items():
        active = entry["active"]
        if active is not None and active not in entry["available"]:
            raise ModuleChoiceError(
                f"modules.{point}: implementation '{active}' is not available; "
                f"available: {', '.join(sorted(entry['available'])) or '(none)'}"
            )


def _save_local(project_path: str | Path | None, data: dict) -> None:
    path = Path(project_path or ".") / "local.yaml"
    path.write_text(yaml.dump(data, allow_unicode=True, default_flow_style=False))


def set_module_choice(
    point: str,
    implementation: str,
    project_path: str | Path | None = None,
    plugins: list | None = None,
) -> None:
    """Write ``modules.<point>: <implementation>`` after checking it is available."""
    available = (
        list_modules(plugins, project_path)["points"]
        .get(point, {})
        .get("available", [])
    )
    if implementation not in available:
        raise ModuleChoiceError(
            f"modules.{point}: implementation '{implementation}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    data = _load_local(project_path)
    raw_modules = data.get("modules")
    modules = raw_modules if isinstance(raw_modules, dict) else {}
    modules[point] = implementation
    data["modules"] = modules
    _save_local(project_path, data)


def set_plugin_enabled(
    name: str,
    enabled: bool,
    project_path: str | Path | None = None,
    plugins: list | None = None,
) -> None:
    """Add/remove ``name`` in the ``modules.enabled`` list of local.yaml."""
    inventory = list_modules(plugins, project_path)["plugins"]
    names = [p["name"] for p in inventory]
    if name not in names:
        raise ModuleChoiceError(
            f"plugin '{name}' is not installed; available: {', '.join(sorted(names)) or '(none)'}"
        )
    current = [p["name"] for p in inventory if p["enabled"]]
    updated = (
        sorted(set(current) | {name}) if enabled else [n for n in current if n != name]
    )
    data = _load_local(project_path)
    raw_modules = data.get("modules")
    modules = raw_modules if isinstance(raw_modules, dict) else {}
    modules["enabled"] = updated
    data["modules"] = modules
    _save_local(project_path, data)
