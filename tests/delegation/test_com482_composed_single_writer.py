"""Tests for COM-482: one writer of ``agents.composed.yaml``, atomic and locked.

Both prior write points — the role store's ``save_composed_roles`` and the
agent registry's ``save_composed`` — go through the one atomic, locked
writer (:func:`~src.delegation.role_store.write_composed_file`), so two
concurrent writes (a role from one process, an agent from another) never
lose or interleave each other's section.
"""

from __future__ import annotations

import threading

import yaml

from src.agents.registry import AgentRegistry, AgentSpec, RegistryConfig
from src.delegation.role_spec import AttachedSkill, Author, RoleSpec
from src.delegation.role_store import composed_roles_path, save_composed_roles


def _role(name: str) -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose="model the physics of the domain",
        skills=(AttachedSkill(name="physics"),),
    )


def test_composed_roles_single_writer_and_concurrent(tmp_path) -> None:
    """A role write and an agent write racing concurrently keep both sections."""
    registry = AgentRegistry(RegistryConfig(), project_path=tmp_path)
    agent_spec = AgentSpec(
        key="thermal_agent", name="thermal_agent", role="thermal_modeller"
    )

    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def _write_role() -> None:
        try:
            barrier.wait(timeout=5)
            save_composed_roles(
                tmp_path, [_role("physics_modeller")], author=Author.HUMAN
            )
        except Exception as exc:  # pragma: no cover - surfaced via errors list
            errors.append(exc)

    def _write_agent() -> None:
        try:
            barrier.wait(timeout=5)
            registry.save_composed([agent_spec], origin="composer")
        except Exception as exc:  # pragma: no cover - surfaced via errors list
            errors.append(exc)

    threads = [
        threading.Thread(target=_write_role),
        threading.Thread(target=_write_agent),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors

    path = composed_roles_path(tmp_path)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert "physics_modeller" in (document.get("roles") or {})
    assert "thermal_agent" in (document.get("agents") or {})
