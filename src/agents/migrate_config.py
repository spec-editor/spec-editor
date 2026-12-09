"""One-off migration of a v1 ``agents.yaml`` to the v2 agent/team configuration."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from src.agents.registry import _is_v2
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-1737")


# v1 slots: the dialogue agents, with no v2 counterpart.
_V1_DIALOGUE_KEYS = ("agent_1", "agent_2", "orchestrator")
_V1_ONLY_KEYS = ("max_rounds", "max_time_minutes")
_V2_SECTIONS = ("teams", "agents", "llm_profiles", "roles")


@implements("COM-1737")
def migrate_agents_config(project_path: str | Path, *, dry_run: bool = False) -> str:
    """Back up a v1 ``agents.yaml``, then write it as v2 or remove it.

    Returns ``"none"`` (absent, empty or already v2), ``"converted"`` or ``"removed"``.
    The legacy dialogue agents are dropped; what remains is written as v2, and a file
    left without any v2 section is removed. Each applied migration is logged.


    """
    path = Path(project_path) / "agents.yaml"
    if not path.is_file():
        return "none"
    data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data or _is_v2(data):
        return "none"
    agents = data.get("agents")
    kept_agents = (
        {
            k: v
            for k, v in agents.items()
            if k not in _V1_DIALOGUE_KEYS and isinstance(v, dict) and v.get("role")
        }
        if isinstance(agents, dict)
        else {}
    )
    v2 = {k: data[k] for k in _V2_SECTIONS if data.get(k) and k != "agents"}
    if kept_agents:
        v2["agents"] = kept_agents
    outcome = "converted" if v2 else "removed"
    if dry_run:
        return outcome
    backup = path.with_name("agents.yaml.v1.bak")
    shutil.copy2(path, backup)
    if v2:
        out = {
            "version": 2,
            **{k: v for k, v in data.items() if k in _V1_ONLY_KEYS},
            **v2,
        }
        path.write_text(
            yaml.safe_dump(out, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
    else:
        path.unlink()
    emit_op_event(
        "config/migrated",
        "info",
        f"agents.yaml {outcome}; backup {backup.name}",
        {"file": str(path), "backup": str(backup), "result": outcome},
        element_id="COM-1737",
        operation="migrate_agents_config",
        outcome="ok",
    )
    return outcome
