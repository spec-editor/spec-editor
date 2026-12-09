"""``create_provider_for_role``: the project's ``local.yaml: llm:`` block wins
over built-in default agents; a project-configured agent still wins."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config.settings import ProviderNotConfiguredError
from src.providers import create_provider_for_role


def _project(tmp_path: Path, *, llm: str | None, agents_yaml: str | None) -> Path:
    (tmp_path / "methodology.yaml").write_text(
        "name: t\nversion: '1.0'\n", encoding="utf-8"
    )
    if llm is not None:
        (tmp_path / "local.yaml").write_text(llm, encoding="utf-8")
    if agents_yaml is not None:
        (tmp_path / "agents.yaml").write_text(agents_yaml, encoding="utf-8")
    return tmp_path


def test_default_agent_does_not_override_project_llm(tmp_path: Path) -> None:
    """No agents.yaml → the registry's built-in project-mgr (source=default)
    must not decide the provider; the project's llm block does."""
    proj = _project(
        tmp_path,
        llm="llm:\n  provider: fake\n  model: project-model\n",
        agents_yaml=None,
    )
    provider = create_provider_for_role(proj, "project-manager")
    assert str(getattr(provider, "model", "")).endswith("project-model")


def test_project_configured_agent_wins(tmp_path: Path) -> None:
    """A v2 agents.yaml that binds the role to its own route is honoured."""
    agents = (
        "version: 2\n"
        "agents:\n"
        "  pm:\n"
        "    role: project-manager\n"
        "    llm:\n"
        "      provider: fake\n"
        "      model: agent-model\n"
    )
    proj = _project(
        tmp_path,
        llm="llm:\n  provider: fake\n  model: project-model\n",
        agents_yaml=agents,
    )
    provider = create_provider_for_role(proj, "project-manager")
    assert str(getattr(provider, "model", "")).endswith("agent-model")


def test_unknown_role_falls_back_to_project_provider(tmp_path: Path) -> None:
    proj = _project(
        tmp_path,
        llm="llm:\n  provider: fake\n  model: project-model\n",
        agents_yaml=None,
    )
    provider = create_provider_for_role(proj, "no-such-role")
    assert str(getattr(provider, "model", "")).endswith("project-model")


@pytest.mark.parametrize("role", ["project-manager", "coding"])
def test_default_agents_require_llm_block_in_local_yaml(
    tmp_path: Path, role: str
) -> None:
    """COM-133: a provider absent from local.yaml is a configuration error,
    not an ambient key in the environment."""
    proj = _project(tmp_path, llm=None, agents_yaml=None)
    with pytest.raises(ProviderNotConfiguredError):
        create_provider_for_role(proj, role)
