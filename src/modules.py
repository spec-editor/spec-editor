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

SKILLS_MEMORY_POINT = "skills_memory"
STATIC_SKILLS_MEMORY_IMPL = "static"
GOVERNANCE_POINT = "governance"
BASIC_GOVERNANCE_IMPL = "basic"
PLACEMENT_POINT = "placement"
LOCAL_ONLY_PLACEMENT_IMPL = "local_only"
EXECUTION_POINT = "execution"
SOLO_EXECUTION_IMPL = "solo"
WIDGET_BRIDGE_POINT = "widget_bridge"
LOCAL_WIDGET_BRIDGE_IMPL = "local"
BUILTIN_MODULE_POINTS: dict[str, list[str]] = {
    SKILLS_MEMORY_POINT: [STATIC_SKILLS_MEMORY_IMPL],
    GOVERNANCE_POINT: [BASIC_GOVERNANCE_IMPL],
    PLACEMENT_POINT: [LOCAL_ONLY_PLACEMENT_IMPL],
    EXECUTION_POINT: [SOLO_EXECUTION_IMPL],
    WIDGET_BRIDGE_POINT: [LOCAL_WIDGET_BRIDGE_IMPL],
}
_BUILTIN_MODULE_DEFAULTS: dict[str, str] = {
    SKILLS_MEMORY_POINT: STATIC_SKILLS_MEMORY_IMPL,
    GOVERNANCE_POINT: BASIC_GOVERNANCE_IMPL,
    PLACEMENT_POINT: LOCAL_ONLY_PLACEMENT_IMPL,
    EXECUTION_POINT: SOLO_EXECUTION_IMPL,
    WIDGET_BRIDGE_POINT: LOCAL_WIDGET_BRIDGE_IMPL,
}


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


@implements("REQ-010", "COM-3206", "COM-3211", "COM-3213", "COM-3221", "COM-3223")
def resolve_module_choice(
    point: str, project_path: str | Path | None = None, *, local: dict | None = None
) -> str | None:
    """Return the implementation id chosen for ``point`` (or ``None``).

    Reads only ``modules.<point>``; old per-point keys (``memory.backend``
    etc.) are not read (REQ-010: no backward-compatible config paths).
    Defaults built-in module points (``skills_memory``, ``governance``,
    ``placement``, ``execution``, ``widget_bridge``) to their built-in modes.
    """
    data = local if local is not None else _load_local(project_path)
    modules = data.get("modules")
    if isinstance(modules, dict) and modules.get(point) is not None:
        return str(modules[point])
    return _BUILTIN_MODULE_DEFAULTS.get(point)


@implements("COM-3206")
def resolve_skills_memory_mode(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
) -> str:
    """Resolve and validate the active ``modules.skills_memory`` mode.

    Defaults to ``static`` so OSS mode serves static ``SKILL.md`` prompts
    without requiring any external plugin.
    """
    mode = (
        resolve_module_choice(SKILLS_MEMORY_POINT, project_path, local=local)
        or STATIC_SKILLS_MEMORY_IMPL
    )
    if mode == STATIC_SKILLS_MEMORY_IMPL:
        return STATIC_SKILLS_MEMORY_IMPL
    inventory = list_modules(plugins, project_path)
    available = inventory["points"].get(SKILLS_MEMORY_POINT, {}).get("available", [])
    if mode not in available:
        raise ModuleChoiceError(
            f"modules.{SKILLS_MEMORY_POINT}: implementation '{mode}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    return mode


@implements("COM-3211")
def resolve_governance_mode(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
) -> str:
    """Resolve and validate the active ``modules.governance`` mode.

    Defaults to ``basic`` so OSS and built-in profiles enforce the ``owner_approved``
    boolean gate without requiring external governance plugins or DSL sections.
    """
    mode = (
        resolve_module_choice(GOVERNANCE_POINT, project_path, local=local)
        or BASIC_GOVERNANCE_IMPL
    )
    if mode == BASIC_GOVERNANCE_IMPL:
        return BASIC_GOVERNANCE_IMPL
    inventory = list_modules(plugins, project_path)
    available = inventory["points"].get(GOVERNANCE_POINT, {}).get("available", [])
    if mode not in available:
        raise ModuleChoiceError(
            f"modules.{GOVERNANCE_POINT}: implementation '{mode}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    return mode


@implements("COM-3213")
def resolve_placement_mode(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
) -> str:
    """Resolve and validate the active ``modules.placement`` mode.

    Defaults to ``local_only`` so OSS and built-in profiles confine execution to the
    workstation or a single CI runner without requiring remote fleet plugins.
    """
    mode = (
        resolve_module_choice(PLACEMENT_POINT, project_path, local=local)
        or LOCAL_ONLY_PLACEMENT_IMPL
    )
    if mode == LOCAL_ONLY_PLACEMENT_IMPL:
        return LOCAL_ONLY_PLACEMENT_IMPL
    inventory = list_modules(plugins, project_path)
    available = inventory["points"].get(PLACEMENT_POINT, {}).get("available", [])
    if mode not in available:
        raise ModuleChoiceError(
            f"modules.{PLACEMENT_POINT}: implementation '{mode}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    return mode


@implements("COM-3213")
def resolve_local_placement_target(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
    ci: bool | None = None,
    runner_host: str | None = None,
) -> dict[str, object]:
    """Resolve the single local execution target under ``local_only`` placement.

    Confines execution to the developer workstation or a single CI runner
    without multi-host ``HOST-*`` remote offload: any host element declaring a
    remote ``address`` or remote ``transport`` is excluded and rejected.
    """
    import os

    from src.config.methodology import host_attr
    from src.storage.queries import iter_aspect_frontmatters

    mode = resolve_placement_mode(project_path, local=local, plugins=plugins)
    if mode != LOCAL_ONLY_PLACEMENT_IMPL:
        raise ModuleChoiceError(
            f"modules.{PLACEMENT_POINT}: local target confinement requires "
            f"'{LOCAL_ONLY_PLACEMENT_IMPL}', got '{mode}'"
        )

    addr_key = host_attr("address")
    transport_key = host_attr("transport")
    shared_key = host_attr("shared_tree")
    kind_key = host_attr("kind")

    def _meta_val(meta: dict, key: str) -> object:
        if key in meta:
            return meta[key]
        nested = meta.get("attributes")
        return nested.get(key) if isinstance(nested, dict) else None

    local_hosts: list[tuple[str, dict]] = []
    excluded_remote_hosts: list[str] = []
    if project_path is not None:
        for meta in iter_aspect_frontmatters(project_path, "implementation"):
            if meta.get("element_type") != "host" or not meta.get("id"):
                continue
            host_id = str(meta["id"])
            addr = str(_meta_val(meta, addr_key) or "").strip()
            transport = str(_meta_val(meta, transport_key) or "").strip()
            if addr or transport:
                excluded_remote_hosts.append(host_id)
            else:
                local_hosts.append((host_id, meta))

    explicit_runner = (
        runner_host.strip()
        if runner_host is not None
        else (os.environ.get("SPEC_EDITOR_HOST") or "").strip()
    ) or None
    if explicit_runner and explicit_runner in excluded_remote_hosts:
        raise ModuleChoiceError(
            f"modules.{PLACEMENT_POINT}: '{LOCAL_ONLY_PLACEMENT_IMPL}' forbids "
            f"remote offload to '{explicit_runner}'"
        )

    is_ci = (
        ci
        if ci is not None
        else str(os.environ.get("CI") or "").strip().lower() in ("1", "true", "yes")
    )
    target = "single_ci_runner" if (is_ci or runner_host is not None) else "workstation"

    selected_host = explicit_runner
    if selected_host is None:
        for host_id, meta in local_hosts:
            val = _meta_val(meta, shared_key)
            if val is True or str(val).strip().lower() in ("true", "yes", "1"):
                selected_host = host_id
                break
    if selected_host is None:
        for host_id, meta in local_hosts:
            if _meta_val(meta, kind_key) == "test":
                selected_host = host_id
                break
    if selected_host is None and local_hosts:
        selected_host = local_hosts[0][0]

    return {
        "mode": LOCAL_ONLY_PLACEMENT_IMPL,
        "target": target,
        "host": selected_host,
        "max_hosts": 1,
        "remote_offload": False,
        "excluded_remote_hosts": excluded_remote_hosts,
    }


@implements("COM-3221")
def resolve_execution_mode(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
) -> str:
    """Resolve and validate the active ``modules.execution`` mode.

    Defaults to ``solo`` so OSS and built-in profiles run the 1-shot
    human-in-the-loop CLI/IDE runner with zero Redis or daemons.
    """
    mode = (
        resolve_module_choice(EXECUTION_POINT, project_path, local=local)
        or SOLO_EXECUTION_IMPL
    )
    if mode == SOLO_EXECUTION_IMPL:
        return SOLO_EXECUTION_IMPL
    inventory = list_modules(plugins, project_path)
    available = inventory["points"].get(EXECUTION_POINT, {}).get("available", [])
    if mode not in available:
        raise ModuleChoiceError(
            f"modules.{EXECUTION_POINT}: implementation '{mode}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    return mode


@implements("COM-3223")
def resolve_widget_bridge_mode(
    project_path: str | Path | None = None,
    *,
    local: dict | None = None,
    plugins: list | None = None,
) -> str:
    """Resolve and validate the active ``modules.widget_bridge`` mode.

    Defaults to ``local`` so OSS and built-in profiles serve the local
    widget endpoint and tracker mirroring without commercial plugins.
    """
    mode = (
        resolve_module_choice(WIDGET_BRIDGE_POINT, project_path, local=local)
        or LOCAL_WIDGET_BRIDGE_IMPL
    )
    if mode == LOCAL_WIDGET_BRIDGE_IMPL:
        return LOCAL_WIDGET_BRIDGE_IMPL
    inventory = list_modules(plugins, project_path)
    available = inventory["points"].get(WIDGET_BRIDGE_POINT, {}).get("available", [])
    if mode not in available:
        raise ModuleChoiceError(
            f"modules.{WIDGET_BRIDGE_POINT}: implementation '{mode}' is not available; "
            f"available: {', '.join(sorted(available)) or '(none)'}"
        )
    return mode


@implements("COM-3206", "COM-3211", "COM-3213", "COM-3221", "COM-3223")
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
    for point, impls in BUILTIN_MODULE_POINTS.items():
        entry = points.setdefault(
            point, {"available": [], "active": None, "providers": {}}
        )
        for impl in impls:
            if impl not in entry["available"]:
                entry["available"].append(impl)
                entry["providers"][impl] = {"plugin": "core", "version": ""}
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


@implements("COM-3206", "COM-3211", "COM-3213", "COM-3221", "COM-3223")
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
