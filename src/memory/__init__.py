"""Layered agent memory (persona -> soul -> customer -> personal -> episodic -> task).

See ``docs/ARCHITECTURE.md`` ("Memory") for the design. :func:`create_memory_manager`
reads ``local.yaml``'s ``memory:`` block (``backend: file|none``, limits,
``episodic: true|false``) plus the project's agent registry policy
(``src.agents.registry.MemoryPolicy``), and wires up a
:class:`~src.memory.manager.MemoryManager` for one agent. It always appends a
:class:`~src.memory.role_memory.RoleMemoryProvider`, so every run this
factory builds a manager for gets its role's curated MEMORY snapshot glued
into the prompt at run start and episodic search over the run journal and
transcripts for the turns that follow (COM-053).

Returns ``None`` when memory is disabled (``backend: none``, or the
``SPEC_EDITOR_MEMORY=0`` env kill switch) — callers must treat that as
"behave exactly as before memory existed" (no system-prompt layers, no
extra tools).

It also resolves ``agent_key`` to a role name and loads that role's SOUL
identity file (:func:`src.roles.soul_loader.load_soul`), passing its text
into the built :class:`MemoryManager` as the run-start-frozen ``soul``
layer — separate from the MEMORY-snapshot layers the same manager also
assembles (COM-054). A role with no catalogued SOUL file (or more than
one) logs a warning and gets an empty ``soul`` layer rather than failing
construction — this factory is also used for synthetic/ad-hoc agent keys
that name no real role; the hard "every role must resolve" check is
:func:`src.roles.soul_loader.load_souls`, run at team/run bootstrap over
the actual role roster.


"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from src.config import get_logger
from src.memory.manager import MemoryManager
from src.tracing import implements_module

implements_module("COM-054")


if TYPE_CHECKING:
    from src.agents.registry import AgentRegistry

logger = get_logger(__name__)

__all__ = ["MemoryManager", "create_memory_manager", "resolve_agent_key"]


def resolve_agent_key(registry: AgentRegistry, role: str) -> str:
    """Resolve a queue ``role`` (e.g. ``"coding"``) to a registry agent key.

    Returns the key of the first agent whose ``role`` matches, else falls
    back to ``role`` itself (so callers without a matching ``agents.yaml``
    entry — or on the hardcoded-default registry — still get a stable,
    per-role personal memory namespace).
    """
    for agent in registry.list_agents():
        if agent.role == role:
            return agent.key
    return role


def _load_memory_config(project_path: str | Path) -> dict:
    path = Path(project_path) / "local.yaml"
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    config = data.get("memory") if isinstance(data, dict) else None
    return config if isinstance(config, dict) else {}


def create_memory_manager(
    project_path: str | Path,
    agent_key: str,
    *,
    registry: AgentRegistry | None = None,
) -> MemoryManager | None:
    """Build the :class:`MemoryManager` for ``agent_key``, or ``None`` if off.

    Memory is ON by default (``backend: file``). Disable it per-project
    with ``memory: {backend: none}`` in ``local.yaml``, or globally with
    the ``SPEC_EDITOR_MEMORY=0`` environment variable.
    """
    if os.environ.get("SPEC_EDITOR_MEMORY", "").strip() == "0":
        return None

    config = _load_memory_config(project_path)
    backend = config.get("backend", "file")
    if backend != "file":
        # "none" or any unrecognized backend fails safe to no memory.
        return None

    if registry is None:
        from src.agents.registry import AgentRegistry

        registry = AgentRegistry.load(project_path)

    from src.agents.registry import MemoryPolicy

    def policy_for(key: str) -> MemoryPolicy:
        agent = registry.get_agent(key)
        return agent.memory if agent is not None else MemoryPolicy()

    def role_for(key: str) -> str:
        agent = registry.get_agent(key)
        return agent.role if agent is not None and agent.role else key

    from src.roles.soul_loader import SoulAccessError, load_soul

    try:
        soul = load_soul(role_for(agent_key)).text
    except SoulAccessError:
        logger.warning(
            "soul_not_loaded", agent=agent_key, role=role_for(agent_key), exc_info=True
        )
        soul = ""

    from src.memory.file_provider import FileMemoryProvider

    providers: list = [
        FileMemoryProvider(
            project_path,
            customer_limit=int(config.get("customer_limit", 1500)),
            personal_limit=int(config.get("personal_limit", 2200)),
            policy_for=policy_for,
        )
    ]

    from src.memory.role_memory import RoleMemoryProvider

    # RoleMemoryProvider owns episodic recall; a second provider here would
    # refresh the same project index and duplicate every recalled prompt line.
    providers.append(RoleMemoryProvider(project_path, role_for=role_for))

    return MemoryManager(project_path, agent_key, providers, soul=soul)
